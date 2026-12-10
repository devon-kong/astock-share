"""Lossless bodies and URL pointers in a public-archive-only SQLite catalog.

Paths in old manifests are logical names; the compressed representation is never
an evidence path. The content hash is over the original bytes, not the codec.
"""
import argparse
from contextlib import closing
from hashlib import sha256
from pathlib import Path, PurePosixPath
import os
import re
import sqlite3
import tempfile
import threading
import zlib

CATALOG = 'data/raw-objects.sqlite3'
KEY = re.compile(r'data/raw/[A-Za-z0-9_.-]+/[0-9a-f]{64}\.(raw|ref)\Z')
# Small, explicitly selected name rosters and commonly-read domestic index originals.
# The calendar backfill families, stock histories and other bulk providers stay packed.
HOT_PROVIDERS = frozenset({
    'daily-structure-industry', 'BSE-breadth-official', 'daily-structure-index',
    'CNI-index', 'Eastmoney-index', 'SZSE-index', 'Sina-index', 'Sina-index-close', 'Tencent-index',
})
LOCAL = threading.local()
INIT = threading.Lock()
SCHEMA = '''
CREATE TABLE IF NOT EXISTS body (
    sha TEXT PRIMARY KEY, size INTEGER NOT NULL, codec INTEGER NOT NULL, bytes BLOB NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS entry (
    path TEXT PRIMARY KEY, sha TEXT NOT NULL REFERENCES body(sha)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ref_version (
    path TEXT NOT NULL, sha TEXT NOT NULL REFERENCES body(sha), PRIMARY KEY(path,sha)
) WITHOUT ROWID;
'''


def relative(root, path):
    path = Path(path)
    if path.is_absolute():
        path = path.relative_to(root)
    # Prior releases used native separators on Windows in their manifests.
    name = path.as_posix().replace('\\', '/')
    parts = PurePosixPath(name).parts
    if not parts or name.startswith('/') or '..' in parts or ':' in name:
        raise ValueError('Invalid archive path')
    return PurePosixPath(name).as_posix()


def managed(name):
    return bool(KEY.fullmatch(name)) and name.split('/')[2] not in {'.', '..'}


def atomic_bytes(path, data, *, durable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as output:
            output.write(data)
            if durable:
                output.flush()
                os.fsync(output.fileno())
        os.replace(temporary, path)
        if durable and os.name != 'nt':
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        Path(temporary).unlink(missing_ok=True)


def catalog_path(root):
    db = root / CATALOG
    if db.is_symlink() or db.parent.is_symlink():
        raise ValueError('Symlinked public archive catalog')
    return db


def writer(root):
    filename = catalog_path(root)
    filename.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(filename, timeout=30)
    try:
        db.execute('PRAGMA foreign_keys=ON')
        if db.execute('PRAGMA user_version').fetchone()[0] == 0:
            with INIT:
                db.execute('PRAGMA journal_mode=WAL')
                db.executescript(SCHEMA + 'PRAGMA user_version=1;')
        check_version(db)
        return db
    except BaseException:
        db.close()
        raise


def check_version(db):
    if db.execute('PRAGMA user_version').fetchone()[0] != 1:
        raise ValueError('Unsupported public archive format')


def connection(root, writable=False):
    key = (root, writable)
    attr = 'write' if writable else 'read'
    current = getattr(LOCAL, attr, None)
    if current is not None and current[0] == key:
        return current[1]
    f = catalog_path(root)
    if not writable and not f.is_file():
        return None
    db = writer(root) if writable else sqlite3.connect(f.as_uri()+'?mode=ro', uri=True, timeout=30)
    try:
        check_version(db)
    except BaseException:
        db.close()
        raise
    if current is not None:
        current[1].close()
    setattr(LOCAL, attr, (key, db))
    return db


def put(db, name, data):
    digest = sha256(data).hexdigest()
    if not managed(name) or (name.endswith('.raw') and Path(name).stem != digest):
        raise ValueError(f'Public archive path/hash mismatch: {name}')
    if not db.execute('SELECT 1 FROM body WHERE sha=?', (digest,)).fetchone():
        packed = zlib.compress(data, 3)
        codec = int(len(packed) < len(data))
        db.execute('INSERT OR IGNORE INTO body VALUES(?,?,?,?)', (digest, len(data), codec, packed if codec else data))
    if name.endswith('.ref'):
        db.execute('INSERT OR IGNORE INTO ref_version VALUES(?,?)', (name, digest))
    db.execute('INSERT INTO entry VALUES(?,?) ON CONFLICT(path) DO UPDATE SET sha=excluded.sha '
               'WHERE entry.sha<>excluded.sha', (name, digest))
    return digest


def unpack(row, maximum=None):
    digest, size, codec, body = row
    if size < 0 or (maximum is not None and size > maximum):
        raise ValueError('Archive body exceeds size limit')
    if codec == 1:
        stream = zlib.decompressobj()
        data = stream.decompress(body, size+1)
        if not stream.eof or stream.unused_data:
            raise ValueError('Corrupt compressed archive body')
    elif codec == 0:
        data = body
    else:
        raise ValueError('Unknown archive codec')
    if len(data) != size or sha256(data).hexdigest() != digest:
        raise ValueError('Corrupt archive body')
    return data


def row_for(db, name):
    return db.execute('SELECT b.sha,b.size,b.codec,b.bytes FROM entry e JOIN body b USING(sha) WHERE e.path=?',
                      (name,)).fetchone()


def checked_path(root, name):
    file = root / name
    if file.is_symlink() or any(p.is_symlink() for p in file.parents if p != root and root in p.parents):
        raise ValueError(f'Symlinked archive path: {name}')
    return file


def lookup(root, path):
    name = relative(root, path)
    file = checked_path(root, name)
    if file.is_file():
        try:
            return file.read_bytes()
        except FileNotFoundError:
            pass
    if managed(name) and (db := connection(root)) is not None:
        row = row_for(db, name)
        if row is not None:
            if name.endswith('.raw') and Path(name).stem != row[0]:
                raise ValueError('Archive name/hash mismatch')
            return unpack(row)
    # A concurrent verified migration can have removed the loose body between stat and open.
    raise FileNotFoundError(file)


def glob_raw(root, folder):
    """Enumerate historical .raw members, including unreferenced capture versions."""
    prefix = relative(root, folder) + '/'
    files = {p.name for p in (root / prefix).glob('*.raw')}
    if (db := connection(root)) is not None:
        files.update(Path(name).name for (name,) in db.execute(
            'SELECT path FROM entry WHERE path>=? AND path<?', (prefix, prefix[:-1]+'0'))
                     if name.endswith('.raw'))
    return [root / prefix / name for name in sorted(files)]


def write_capture(root, path, body, pointer, ref):
    name = relative(root, path)
    if os.environ.get('VRA_PUBLIC_ARCHIVE_LOOSE') == '1' or not managed(name):
        if not path.is_file():
            atomic_bytes(path, body)
        if pointer is not None:
            atomic_bytes(pointer, ref)
        return
    if name.split('/')[2] in HOT_PROVIDERS:
        path = checked_path(root, name)
        if not path.is_file():
            atomic_bytes(path, body, durable=True)
        if pointer is not None:
            key = relative(root, pointer)
            pointer = checked_path(root, key)
            if managed(key):
                # Preserve the pointer history even though lookups are loose-first.
                db = connection(root, writable=True)
                with db:
                    if pointer.is_file():
                        put(db, key, pointer.read_bytes())
                    put(db, key, ref)
            atomic_bytes(pointer, ref, durable=True)
        return
    # Loose legacy pointers take precedence, including on installations which ran
    # an old writer after a restore. Leave dated and manually named refs loose.
    packed_ref = pointer is not None and managed(relative(root, pointer)) and not pointer.exists()
    db = connection(root, writable=True)
    with db:
        if not path.is_file():
            put(db, name, body)
        if packed_ref:
            put(db, relative(root, pointer), ref)
    if pointer is not None and not packed_ref:
        atomic_bytes(pointer, ref)


def loose_entries(root):
    raw = root / 'data/raw'
    if not raw.exists():
        return
    if raw.is_symlink() or raw.parent.is_symlink():
        raise ValueError('Symlinked public archive')
    for folder in raw.iterdir():
        if folder.is_symlink():
            raise ValueError('Symlinked provider directory')
        if folder.is_dir():
            for p in folder.iterdir():
                if managed(relative(root, p)):
                    if p.is_symlink() or not p.is_file():
                        raise ValueError(f'Unexpected managed entry {p.name}')
                    yield p


def pack(root, *, replace=False):
    """Bounded transactions. Delete only after independently reading the commit."""
    from itertools import islice

    count = 0
    files = (f for f in loose_entries(root) if f.parent.name not in HOT_PROVIDERS)
    with closing(writer(root)) as db, closing(sqlite3.connect(catalog_path(root).as_uri()+'?mode=ro', uri=True)) as verify:
        while batch := list(islice(files, 256)):
            expected = {}
            with db:
                for f in batch:
                    name = relative(root, f)
                    data = f.read_bytes()
                    expected[name] = put(db, name, data)
            for name, digest in expected.items():
                row = row_for(verify, name)
                data = unpack(row)
                if row[0] != digest or (root/name).read_bytes() != data:
                    raise ValueError(f'Changed while packing: {name}')
                if replace:
                    # Caller must stop all writers. No directory replacement and
                    # no journal deletion; a crash leaves the logical path readable.
                    (root/name).unlink()
                count += 1
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    return count


def checked_entry(root, name, row):
    if not managed(name) or (name.endswith('.raw') and Path(name).stem != row[0]):
        raise ValueError(f'Invalid catalog entry: {name}')
    return checked_path(root, name), unpack(row)


def warm(root):
    """Materialize only hot paths from old catalogs, without changing the catalog."""
    f = catalog_path(root)
    if not f.is_file():
        return []
    restored = []
    with closing(sqlite3.connect(f.as_uri()+'?mode=ro', uri=True)) as db:
        check_version(db)
        for provider in sorted(HOT_PROVIDERS):
            prefix = f'data/raw/{provider}/'
            for name, *row in db.execute('SELECT path,b.sha,size,codec,bytes FROM entry LEFT JOIN body b USING(sha) '
                                         'WHERE path>=? AND path<?', (prefix,prefix[:-1]+'0')):
                if row[0] is None:
                    raise ValueError(f'Missing hot archive body: {name}')
                file, data = checked_entry(root, name, row)
                if not file.exists():
                    atomic_bytes(file, data, durable=True)
                    restored.append(file)
                elif not file.is_file() or (name.endswith('.raw') and file.read_bytes() != data):
                    raise ValueError(f'Conflicting loose archive path: {name}')
    return restored


def verify_or_restore(root, *, restore=False):
    f = catalog_path(root)
    if not f.is_file():
        if restore:
            raise FileNotFoundError(f)
        return verify_loose(root, set())
    with closing(sqlite3.connect(f.as_uri()+'?mode=ro', uri=True)) as db:
        check_version(db)
        if db.execute('PRAGMA quick_check').fetchall() != [('ok',)] or db.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('Public archive catalog integrity failed')
        # Includes historical pointer versions and even orphaned catalog bodies.
        for row in db.execute('SELECT sha,size,codec,bytes FROM body WHERE sha NOT IN (SELECT sha FROM entry)'):
            unpack(row)
        if any(not managed(name) or not name.endswith('.ref') for name, in db.execute('SELECT DISTINCT path FROM ref_version')):
            raise ValueError('Invalid historical reference path')
        catalogued = set()
        for name, *row in db.execute('SELECT path,b.sha,size,codec,bytes FROM entry JOIN body b USING(sha)'):
            file, data = checked_entry(root, name, row)
            if file.exists():
                if not file.is_file() or (name.endswith('.raw') and file.read_bytes() != data):
                    raise ValueError(f'Conflicting loose archive path: {name}')
                # A loose pointer is authoritative in mixed mode and is not rolled back.
            elif restore:
                atomic_bytes(file, data, durable=True)
            catalogued.add(name)
    return len(catalogued) + (0 if restore else verify_loose(root, catalogued))


def verify_loose(root, catalogued):
    count = 0
    for p in loose_entries(root):
        if relative(root, p) not in catalogued:
            if p.suffix == '.raw' and sha256(p.read_bytes()).hexdigest() != p.stem:
                raise ValueError(f'Invalid loose archive body: {p}')
            count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('stage', 'pack', 'warm', 'verify', 'restore'))
    parser.add_argument('root', type=lambda s: Path(s).resolve(strict=True))
    parser.add_argument('--offline', action='store_true', help='confirm all writers are stopped')
    opts = parser.parse_args()
    if opts.command != 'verify' and not opts.offline:
        parser.error('stop all writers before staging, packing, warming or restoring')
    if not (opts.root/'data/raw').is_dir() and not catalog_path(opts.root).is_file():
        parser.error('root must be the public market directory')
    if opts.command == 'warm':
        count = len(warm(opts.root))
    elif opts.command in ('stage', 'pack'):
        count = pack(opts.root, replace=opts.command == 'pack')
    else:
        count = verify_or_restore(opts.root, restore=opts.command == 'restore')
    print(f'{opts.command}: {count} public archive entries')


if __name__ == '__main__':
    main()
