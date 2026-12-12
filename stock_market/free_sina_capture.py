"""Capture dated Sina money-flow pages for the 2015–2024 rebuild.

Only the staging directory is writable. Every page has a content-addressed
original and a request receipt; reruns check and reuse the exact saved response.
"""
import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gzip
from hashlib import sha256
from itertools import islice
import json
from pathlib import Path
import re
import threading
import time

import requests

from .objects import atomic_bytes
from .sina_incremental import BASE, HISTORY

ENDPOINT = BASE + 'ssl_qsfx_lscjfb'
PAGE_SIZE = 3000
STANDARD_SYMBOL = re.compile(r'(sh|sz|bj)[0-9]{6}\Z')


def page_url(symbol, page):
    if not STANDARD_SYMBOL.fullmatch(symbol) or page < 1:
        raise ValueError('invalid symbol or history page')
    params = dict(daima=symbol, num=PAGE_SIZE, page=page, sort='opendate', asc=0)
    return requests.Request('GET', ENDPOINT, params=params).prepare().url


def rows_from(body, previous=None):
    rows = json.loads(body)
    if rows is None:
        return []
    if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
        raise ValueError('invalid Sina history page size or shape')
    for row in rows:
        day = row['opendate']
        if datetime.fromisoformat(day).date().isoformat() != day or (previous and previous <= day):
            raise ValueError('Sina history date is invalid, unordered or repeated')
        previous = day
    return rows


class RateLimit:
    def __init__(self, rate):
        self.interval = 1 / rate
        self.next_at = 0.0
        self.lock = threading.Lock()

    def wait(self):
        while True:
            with self.lock:
                now = time.monotonic()
                delay = self.next_at - now
                if delay <= 0:
                    self.next_at = now + self.interval
                    return
            time.sleep(delay)

    def pause(self, delay):
        with self.lock:
            self.next_at = max(self.next_at, time.monotonic() + delay)


def receipt_path(root, symbol, page):
    return root / 'receipts' / symbol / f'{page}.json'


def original_path(root, digest):
    if not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise ValueError('invalid Sina SHA-256')
    return root / 'raw' / digest[:2] / (digest + '.json.gz')


def read_page(root, record, url):
    if record['url'] != url or record['provider'] != HISTORY:
        raise ValueError('unexpected Sina receipt provider or URL')
    if datetime.fromisoformat(record['fetched_at']).utcoffset() is None:
        raise ValueError('Sina receipt has no time zone')
    path = original_path(root, record['sha256'])
    if record['path'] != path.relative_to(root).as_posix():
        raise ValueError('unexpected Sina original path')
    body = gzip.decompress(path.read_bytes())
    if sha256(body).hexdigest() != record['sha256']:
        raise ValueError('Sina history original failed SHA-256 check')
    return body


class Capture:
    def __init__(self, root, rate):
        self.root = root
        self.rate = RateLimit(rate)
        self.local = threading.local()
        self.stopped = threading.Event()

    def fetch(self, url):
        if not hasattr(self.local, 'session'):
            self.local.session = requests.Session()
            self.local.session.trust_env = False
        for attempt in range(3):
            if self.stopped.is_set():
                raise RuntimeError('Sina capture paused after HTTP 403')
            self.rate.wait()
            if self.stopped.is_set():
                raise RuntimeError('Sina capture paused after HTTP 403')
            try:
                response = self.local.session.get(url, timeout=(8, 25), allow_redirects=False)
                if response.status_code == 403:
                    self.stopped.set()
                if response.status_code == 429:
                    retry_after = response.headers.get('Retry-After', '')
                    self.rate.pause(max(30, int(retry_after)) if retry_after.isdecimal() else 30)
                if response.status_code != 200:
                    raise requests.HTTPError(f'HTTP {response.status_code}', response=response)
                return response.content, datetime.now(timezone.utc).isoformat(timespec='seconds')
            except requests.RequestException as error:
                if attempt == 2 or self.stopped.is_set():
                    raise
                if error.response is not None and error.response.status_code not in (429, 500, 502, 503, 504):
                    raise
                time.sleep(1 + attempt)
        raise RuntimeError('Sina retries exhausted')

    def page(self, symbol, page, previous):
        url = page_url(symbol, page)
        receipt = receipt_path(self.root, symbol, page)
        if receipt.is_file():
            record = json.loads(receipt.read_bytes())
            return rows_from(read_page(self.root, record, url), previous)
        body, fetched = self.fetch(url)
        rows = rows_from(body, previous)
        digest = sha256(body).hexdigest()
        path = original_path(self.root, digest)
        if not path.is_file():
            atomic_bytes(path, gzip.compress(body, compresslevel=2, mtime=0))
        record = dict(sha256=digest, provider=HISTORY, url=url, path=path.relative_to(self.root).as_posix(),
                      fetched_at=fetched)
        atomic_bytes(receipt, json.dumps(record, separators=(',', ':')).encode())
        return rows

    def symbol(self, job):
        symbol, earliest = job
        previous = None
        try:
            for page in range(1, 9):
                rows = self.page(symbol, page, previous)
                if not rows or rows[-1]['opendate'] <= earliest:
                    return symbol, page, len(rows), None
                previous = rows[-1]['opendate']
            raise ValueError('Sina history exceeded eight pages')
        except (ValueError, RuntimeError, TypeError, KeyError, OSError, requests.RequestException) as error:
            return symbol, None, None, f'{type(error).__name__}: {error}'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--jobs', type=Path, required=True)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--rate', type=float, default=6)
    options = parser.parse_args()
    jobs = json.loads(options.jobs.read_bytes())
    if len(jobs) != len({symbol for symbol, _ in jobs}) or options.workers < 1 or options.rate <= 0:
        parser.error('jobs must be unique, with a positive worker count and request rate')
    capture = Capture(options.root, options.rate)
    failed, index = 0, 0
    with ThreadPoolExecutor(options.workers) as pool:
        pending = iter(jobs)
        work = deque(pool.submit(capture.symbol, job) for job in islice(pending, options.workers))
        while work and not capture.stopped.is_set():
            symbol, page, count, error = work.popleft().result()
            index += 1
            if error:
                failed += 1
                print(f'{symbol} {error}', flush=True)
            if index % 50 == 0 or index == len(jobs):
                print(f'{index}/{len(jobs)} {symbol} last_page={page} last_length={count} errors={failed}', flush=True)
            if (job := next(pending, None)) is not None:
                work.append(pool.submit(capture.symbol, job))
    if capture.stopped.is_set():
        print('HTTP 403: stopped requests to Sina', flush=True)
    summary = dict(processed=index, total=len(jobs), failed=failed, blocked=capture.stopped.is_set())
    atomic_bytes(options.root/'capture-summary.json', json.dumps(summary,separators=(',',':')).encode())
    return 2 if failed or index != len(jobs) else 0


if __name__ == '__main__':
    raise SystemExit(main())
