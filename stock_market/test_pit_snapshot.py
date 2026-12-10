"""Run with the market Python: -m unittest stock_market.test_pit_snapshot."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from .pit_snapshot import BREADTH_RELEASE, destination, install


class Response:
    status_code = 206

    def __init__(self, data, content_range):
        self.data = data
        self.headers = {'Content-Range': content_range}

    def iter_content(self, chunk_size):
        yield self.data

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


class PublicSnapshotTest(unittest.TestCase):
    def test_install_verify_and_refuse_overwrite(self):
        data = b'synthetic public data'
        size = len(data)
        src = Mock(return_value=Response(data, f'bytes 0-{size-1}/{size}'))
        args = dict(size=size, digest=sha256(data).hexdigest(), get=src)
        with TemporaryDirectory() as root:
            path = Path(root) / 'raw/breadth/file'
            self.assertEqual(install(path, **args), 'installed')
            self.assertEqual(install(path, **args), 'already_verified')
            self.assertEqual(src.call_count, 1)
            self.assertEqual(src.call_args.args, (BREADTH_RELEASE,))
            path.write_bytes(b'x' * size)
            with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
                install(path, **args)
            self.assertEqual(path.read_bytes(), b'x' * size)
            self.assertEqual(src.call_count, 1)

    def test_range_boundaries_and_short_read_retry(self):
        chunk = 8 << 20
        first, last = b'a' * chunk, b'xyz'
        size = chunk + len(last)
        spans = [f'bytes 0-{chunk-1}/{size}', f'bytes {chunk}-{size-1}/{size}']
        get = Mock(side_effect=[Response(first, spans[0]), Response(b'x', spans[1]), Response(last, spans[1])])
        progress = Mock()
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'pit'
            self.assertEqual(install(path, size=size, digest=sha256(first + last).hexdigest(), get=get, progress=progress), 'installed')
            self.assertEqual([c.kwargs['headers']['Range'] for c in get.call_args_list],
                             [f'bytes=0-{chunk-1}', f'bytes={chunk}-{size-1}', f'bytes={chunk}-{size-1}'])
            self.assertEqual(sha256(path.read_bytes()).digest(), sha256(first + last).digest())
            progress.assert_called_once_with(size, size)

    def test_refuse_linked_destination(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / 'elsewhere').mkdir()
            (root / 'data').symlink_to(root / 'elsewhere', target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'symlink'):
                destination(root)

    def test_refuse_unverified_downloads_without_publishing(self):
        with TemporaryDirectory() as root:
            path = Path(root) / 'pit'
            for data, span in [(b'xx', 'bytes 0-1/2'), (b'x', 'bytes 0-1/2'),
                               (b'xxx', 'bytes 0-1/2'), (b'ok', 'bytes 1-2/3')]:
                with self.subTest(data=data, span=span), self.assertRaises((OSError, ValueError)):
                    install(path, size=2, digest=sha256(b'ok').hexdigest(), get=Mock(return_value=Response(data, span)))
                self.assertEqual(list(Path(root).iterdir()), [])
