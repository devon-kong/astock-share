import errno
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import runpy
import sqlite3

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mcp_raw_store as mcp
import pytest
from common import finish
from stock_market import objects


def test_public_stage_pack_migrate_restore(tmp_path):
    root = tmp_path / 'source'
    body = b'original market bytes\0' * 512
    digest = hashlib.sha256(body).hexdigest()
    raw = root / 'data/raw/public' / (digest + '.raw')
    raw.parent.mkdir(parents=True)
    raw.write_bytes(body)
    reference = raw.with_name('a' * 64 + '.ref')
    reference.write_bytes(b'v1')
    dated = raw.with_name('2026-01-02.json')
    dated.write_bytes(b'no migration')
    db = sqlite3.connect(root / 'data/market.sqlite')
    quality = ('2026-01-02', 'ALL_A', 3, 2, 0, 0, 0, 0, 1, '2026-01-02T16:00:00+08:00')
    with db:
        db.executescript('''CREATE TABLE source_snapshot(sha256);
            CREATE TABLE index_daily(trade_date);
            CREATE TABLE sina_flow_quality (
                trade_date, scope_id, traded_count, price_differences, tencent_compared, tencent_differences,
                same_day_sides, side_amount_differences, valuation_snapshot_id, source_through,
                PRIMARY KEY(trade_date,scope_id)) WITHOUT ROWID;''')
        db.execute('INSERT INTO source_snapshot VALUES(?)', (digest,))
        db.execute('INSERT INTO sina_flow_quality VALUES(?,?,?,?,?,?,?,?,?,?)', quality)
    db.close()
    assert objects.pack(root) == 2 and raw.exists()
    assert objects.pack(root, replace=True) == 2 and not raw.exists()
    assert objects.pack(root, replace=True) == 0
    db = objects.connection(root, writable=True)
    with db:
        objects.put(db, reference.relative_to(root).as_posix(), b'v2')
    target = tmp_path / 'restored'
    script = Path(__file__).resolve().parents[5] / 'scripts/migrate-market.py'
    runpy.run_path(str(script))['migrate'](root / 'data', target)
    manifest = json.loads((target/'snapshot.json').read_bytes())
    assert manifest['tables']['sina_flow_quality'] == [1, quality[0], quality[0]]
    with sqlite3.connect(target/'data/market.sqlite') as migrated:
        assert migrated.execute('SELECT * FROM sina_flow_quality').fetchall() == [quality]
    assert set(manifest['sha256']) == {'market.sqlite','raw-objects.sqlite3','raw/public/2026-01-02.json'}
    for path, digest in manifest['sha256'].items():
        assert hashlib.sha256((target/'data'/path).read_bytes()).hexdigest() == digest
    assert objects.verify_or_restore(target, restore=True) == 2
    assert objects.verify_or_restore(target, restore=True) == 2
    assert (target / raw.relative_to(root)).read_bytes() == body
    assert (target / reference.relative_to(root)).read_bytes() == b'v2'
    assert (target / dated.relative_to(root)).read_bytes() == b'no migration'
    assert not raw.exists()


def test_hot_capture_old_catalog_and_warming(tmp_path):
    root = tmp_path / 'source'
    name = 'data/raw/CNI-index/'
    original = b'index original' * 100
    path = name + hashlib.sha256(original).hexdigest() + '.raw'
    pointer = name + 'a'*64 + '.ref'
    with objects.connection(root, writable=True) as db:
        objects.put(db, path, original)
        objects.put(db, pointer, b'old version')
    assert not (root/path).exists() and objects.lookup(root, path) == original
    with sqlite3.connect(root/'data/market.sqlite') as db:
        db.executescript('CREATE TABLE source_snapshot(sha256); CREATE TABLE index_daily(trade_date);')
    target = tmp_path/'migrated'
    script = Path(__file__).resolve().parents[5] / 'scripts/migrate-market.py'
    runpy.run_path(str(script))['migrate'](root/'data',target)
    hashes = json.loads((target/'snapshot.json').read_bytes())['sha256']
    assert hashes[path.removeprefix('data/')] == hashlib.sha256(original).hexdigest()
    assert (target/path).read_bytes() == original
    assert (target/pointer).read_bytes() == b'old version'
    assert not (root/path).exists() and not objects.warm(target)
    with sqlite3.connect(target/objects.CATALOG) as db:
        db.execute('DELETE FROM body WHERE sha=?', (hashlib.sha256(original).hexdigest(),))
    with pytest.raises(ValueError,match='Missing hot archive body'):
        objects.warm(target)
    # A newer loose pointer remains authoritative; an older catalog is still readable.
    objects.atomic_bytes(root/pointer, b'newer pointer')
    assert objects.warm(root) == [root/path]
    assert not objects.warm(root)
    assert (root/pointer).read_bytes() == b'newer pointer'
    new_body = b'new index original'
    new_path = root/name/(hashlib.sha256(new_body).hexdigest()+'.raw')
    objects.write_capture(root,new_path,new_body,root/pointer,b'latest pointer')
    assert new_path.is_file() and (root/pointer).read_bytes() == b'latest pointer'
    assert objects.pack(root,replace=True) == 0
    assert objects.verify_or_restore(root) == 3
    with objects.connection(root) as db:
        assert db.execute('SELECT count(*) FROM ref_version').fetchone() == (3,)
    new_path.write_bytes(b'corrupt')
    with pytest.raises(ValueError,match='Invalid loose archive body'):
        objects.verify_or_restore(root)


def test_finish_defers_exact_mcp_out_only(tmp_path, monkeypatch, capsys):
    mcp_out = tmp_path / 'mcp' / 'session'
    run_out = tmp_path / 'runs' / 'session'
    result = {'status':'ok', 'script':'fake', 'evidence':[{'raw_ref':'raw/proof.json'}]}
    monkeypatch.setenv('VRA_MCP_ENVELOPE_OUT', str(mcp_out))
    for root in (mcp_out,run_out):
        with pytest.raises(SystemExit) as exit_status:
            finish(result,str(root))
        assert exit_status.value.code == 0
        assert json.loads(capsys.readouterr().out) == result
    assert not (mcp_out/'fetch').exists()
    assert json.loads((run_out/'fetch/fake.json').read_bytes()) == result


def test_mcp_existing_new_and_link_fallback(tmp_path, monkeypatch):
    root = tmp_path / 'mcp'
    before = b'original response\n' * 25600
    digest = hashlib.sha256(before).hexdigest()
    a, b = (root / s / 'raw' / 'reply.txt' for s in ('one','two'))
    private = tmp_path / 'runs/run/raw/reply.txt'
    for p in (a, b, private):
        p.parent.mkdir(parents=True)
        p.write_bytes(before)
    metadata = a.parent.parent / 'envelope.json'
    metadata.write_bytes(b'{"raw_ref":"raw/reply.txt","fetched_at":"2026-01-02T00:00:00Z"}')
    original = metadata.read_bytes()
    private_stat = private.stat()
    def allocated():
        inodes = {(st.st_dev,st.st_ino):getattr(st,'st_blocks',0)*512 if hasattr(st,'st_blocks') else st.st_size for st in
                  (p.stat() for p in root.rglob('*') if p.is_file())}
        return sum(inodes.values())
    old = allocated()
    report = mcp.migrate(root)
    assert report['changed'] == 0
    with monkeypatch.context() as portable:
        portable.setattr(mcp,'allocated_size',lambda _st: None)
        report = mcp.migrate(root)
    assert report['measurement'] == 'logical_inode_bytes' and report['allocated_before'] is None
    assert report['logical_before'] == 2*len(before) and report['candidate_savings'] == len(before)
    assert mcp.migrate(root,apply=True)['changed'] == 2
    assert mcp.migrate(root,apply=True)['changed'] == 0
    assert allocated() < old
    assert a.samefile(b) and a.read_bytes() == b.read_bytes() == before
    assert metadata.read_bytes() == original and private.stat().st_ino == private_stat.st_ino
    paths = [b.with_name(f'new-{i}') for i in range(16)]
    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(lambda p: mcp.install(root,p,before,digest), paths))
    assert all(a.samefile(p) for p in paths)
    assert allocated() < old
    def unavailable(*args, **kwargs):
        raise OSError(errno.EXDEV, 'links blocked')
    monkeypatch.setattr(mcp.os,'link',unavailable)
    fallback = b.with_name('fallback')
    assert not mcp.install(root,fallback,before,digest)
    assert not fallback.exists()
    new_body = b'not in the pool'
    new_digest = hashlib.sha256(new_body).hexdigest()
    assert not mcp.install(root,fallback,new_body,new_digest)
    assert not fallback.exists()
    assert not (root/mcp.POOL/new_digest[:2]/new_digest).exists()
    assert not list((root/mcp.POOL/new_digest[:2]).iterdir())
    b.with_name('unduplicated').write_bytes(before)
    assert not mcp.install(root,b.with_name('unduplicated'),before,digest,replace=True)
    assert b.with_name('unduplicated').read_bytes() == before
    assert not b.with_name('unduplicated').samefile(a)
