"""Body sharing only under the explicitly supplied MCP root.

Raw aliases remain normal files at their original names (no symlinks, no
reader dependency). Never call this from a research run or arbitrary out-dir.
"""
import argparse
from collections import defaultdict
import errno
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

SESSION = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
POOL = '.raw-bodies-v1'
FALLBACK = {errno.EXDEV, errno.EPERM, errno.EACCES, errno.ENOSYS, errno.EMLINK,
            errno.ENOTSUP, errno.EOPNOTSUPP, errno.EROFS, errno.EINVAL}


def regular(p: Path) -> os.stat_result:
    st = p.lstat()
    if not stat.S_ISREG(st.st_mode) or getattr(st, 'st_file_attributes', 0) & 0x400:
        raise ValueError('Expected a regular MCP raw file')
    return st


def directory(p: Path) -> None:
    st = p.lstat()
    if not stat.S_ISDIR(st.st_mode) or getattr(st, 'st_file_attributes', 0) & 0x400:
        raise ValueError('Unexpected MCP directory type')


def alias_scope(root: Path, alias: Path) -> None:
    parts = alias.relative_to(root).parts
    if root.name != 'mcp' or len(parts) != 3 or not SESSION.fullmatch(parts[0]) or parts[1] != 'raw':
        raise ValueError('Out-of-scope MCP raw path')
    for folder in (root, alias.parent.parent, alias.parent):
        directory(folder)


def hash_file(path: Path) -> str:
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def install(root: Path, alias: Path, data: bytes, digest: str, *, replace: bool = False) -> bool:
    """Return False on unsupported links; existing files are untouched on fallback."""
    alias_scope(root, alias)
    if not re.fullmatch(r'[0-9a-f]{64}', digest) or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('MCP body hash mismatch')
    pool = root / POOL
    temp: Path | None = None
    link: Path | None = None
    try:
        pool.mkdir(mode=0o700, exist_ok=True)
        directory(pool)
        shard = pool / digest[:2]
        shard.mkdir(mode=0o700, exist_ok=True)
        directory(shard)
        if shard.stat().st_dev != alias.parent.stat().st_dev:
            return False
        body = shard / digest
        try:
            regular(body)
        except FileNotFoundError:
            fd, tmp = tempfile.mkstemp(dir=shard, prefix='.body-')
            temp = Path(tmp)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if os.name != 'nt':
                temp.chmod(0o400)
            try:
                os.link(temp, body)
            except FileExistsError:
                pass
        body_st = regular(body)
        if body_st.st_size != len(data) or body.read_bytes() != data:
            raise ValueError('MCP body failed byte verification')
        if not replace:
            os.link(body, alias)
        else:
            old = regular(alias)
            if os.path.samestat(old, body_st):
                return True
            if old.st_nlink != 1 or alias.read_bytes() != data:
                return False  # unknown external inode owner or concurrently changed input
            candidate = alias.parent / ('.dedup-'+secrets.token_hex(12))
            os.link(body, candidate)
            link = candidate
            if regular(alias) != old or alias.read_bytes() != data:
                return False
            os.replace(link, alias)
        return True
    except OSError as exc:
        if exc.errno in FALLBACK:
            return False
        raise
    finally:
        for p in (temp, link):
            if p is not None:
                p.unlink(missing_ok=True)


def existing(root: Path):
    directory(root)
    for session in root.iterdir():
        if not SESSION.fullmatch(session.name) or session.is_symlink():
            continue
        raw = session/'raw'
        if session.is_dir() and raw.is_dir() and not raw.is_symlink():
            directory(session)
            directory(raw)
            for file in raw.iterdir():
                if not file.name.startswith('.'):
                    try:
                        regular(file)
                    except ValueError:
                        continue
                    yield file


def allocated_size(st: os.stat_result) -> int | None:
    blocks = getattr(st, 'st_blocks', None)
    return blocks * 512 if isinstance(blocks, int) and blocks >= 0 else None


def migrate(root: Path, *, apply: bool = False) -> dict[str, int | str | None]:
    if root.name != 'mcp':
        raise ValueError('Supply the exact MCP directory, not the data root')
    groups: dict[str, list[Path]] = defaultdict(list)
    seen: set[tuple[int, int]] = set()
    before = logical_before = potential = logical_potential = changed = retained = 0
    have_blocks = True
    for file in existing(root):
        groups[hash_file(file)].append(file)
    for digest, aliases in groups.items():
        unique = { (st.st_dev,st.st_ino):st for st in (regular(p) for p in aliases) }
        for k, st in unique.items():
            if k not in seen:
                logical_before += st.st_size
                blocks = allocated_size(st)
                have_blocks &= blocks is not None
                before += blocks or 0
        seen.update(unique)
        if len(unique) < 2:
            continue
        # A canonical pool inode may already exist on a partially migrated tree.
        # Exclude unknown external hardlinks from estimated savings.
        eligible = [st for st in unique.values() if st.st_nlink==1]
        sizes = [allocated_size(st) or 0 for st in eligible]
        lengths = [st.st_size for st in eligible]
        all_eligible = len(eligible)==len(unique)
        potential += sum(sizes) - (max(sizes,default=0) if all_eligible else 0)
        logical_potential += sum(lengths) - (max(lengths,default=0) if all_eligible else 0)
        if apply:
            for alias in aliases:
                st = regular(alias)
                if install(root,alias,alias.read_bytes(),digest,replace=True):
                    changed += int(not os.path.samestat(st,regular(alias)))
                else:
                    retained += 1
    return dict(files=sum(map(len,groups.values())), bodies=len(groups),
                measurement='allocated_blocks' if have_blocks else 'logical_inode_bytes',
                allocated_before=before if have_blocks else None, logical_before=logical_before,
                candidate_savings=potential if have_blocks else logical_potential, changed=changed, retained=retained)


def main() -> None:
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--apply-offline', action='store_true', help='confirm all MCP writers are stopped')
    args = parser.parse_args()
    print(json.dumps(migrate(args.root.absolute(), apply=args.apply_offline)))


if __name__ == '__main__':
    main()
