"""Install the pinned public PIT asset on demand. No database updates or private inputs."""
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests

from .breadth import BREADTH_RELEASE, RELEASE_SHA
from .sources import ROOT

RELEASE_BYTES = 1_001_402_368


def verify(path, size, digest):
    if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
        raise ValueError('PIT file type or size mismatch; not replacing existing file')
    with path.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != digest:
            raise ValueError('PIT SHA-256 mismatch; not replacing existing file')


def destination(root):
    path = root / 'data/raw/breadth/ashare_pit.duckdb'
    if not path.resolve().is_relative_to(root) or any(p.is_symlink() for p in (path.parent, path.parent.parent, root / 'data')):
        raise ValueError('refusing symlink in PIT destination')
    return path


def read_range(get, start, end, size):
    headers = {'Range': f'bytes={start}-{end}', 'Accept-Encoding': 'identity'}
    for attempt in range(3):
        try:
            with get(BREADTH_RELEASE, headers=headers, stream=True, timeout=(15, 60)) as response:
                if response.status_code != 206 or response.headers.get('Content-Range') != f'bytes {start}-{end}/{size}':
                    raise ValueError(f'invalid public release range (HTTP {response.status_code})')
                block = bytearray()
                for piece in response.iter_content(chunk_size=1 << 20):
                    block.extend(piece)
                    if len(block) > end - start + 1:
                        raise ValueError('oversized PIT range')
                if len(block) != end - start + 1:
                    raise IOError('incomplete PIT range')
                return block
        except (requests.RequestException, IOError):
            if attempt == 2:
                raise


def install(path, *, size=RELEASE_BYTES, digest=RELEASE_SHA, get=requests.get, progress=None):
    if path.exists() or path.is_symlink():
        verify(path, size, digest)
        return 'already_verified'
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = NamedTemporaryFile(dir=path.parent, prefix='.pit-', delete=False)
    temp = Path(handle.name)
    try:
        count, checksum = 0, sha256()
        with handle as out:
            while count < size:
                end = min(count + (8 << 20), size) - 1
                block = read_range(get, count, end, size)
                checksum.update(block)
                out.write(block)
                count += len(block)
                if progress and (count % (128 << 20) == 0 or count == size):
                    progress(count, size)
            out.flush()
            os.fsync(out.fileno())
        if count != size or checksum.hexdigest() != digest:
            raise ValueError('incomplete PIT download or SHA-256 mismatch')
        try:
            os.link(temp, path)  # atomic, create-only publication on the same volume
        except FileExistsError:
            verify(path, size, digest)
            return 'already_verified'
        return 'installed'
    finally:
        temp.unlink(missing_ok=True)


if __name__ == '__main__':
    import sys

    try:
        status = install(destination(ROOT), progress=lambda n, total: print(f'PIT {n}/{total} bytes', file=sys.stderr, flush=True))
    except requests.RequestException as exc:
        raise SystemExit(f'public PIT download failed: {type(exc).__name__}') from None
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from None
    print(json.dumps(dict(status=status, sha256=RELEASE_SHA, bytes=RELEASE_BYTES)))
