"""Collect public Shenzhen per-security trading workbooks for the independent roster."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
from pathlib import Path
from threading import Lock, local
from time import monotonic, sleep

import requests

from .free_roster import read_local
from .free_roster_checks import SZSE_REPORT, szse_request_url
from .objects import atomic_bytes


@dataclass
class DownloadGate:
    pause_until: float = 0.0

    def __post_init__(self):
        self.lock = Lock()

    def wait(self):
        while True:
            with self.lock:
                wait = self.pause_until - monotonic()
                if wait <= 0:
                    self.pause_until = monotonic() + 0.5
                    return
            sleep(wait)

    def pause(self, seconds):
        with self.lock:
            self.pause_until = max(self.pause_until, monotonic() + seconds)


def retry_seconds(value):
    if value is None:
        return 30
    if value.isdigit():
        return max(1, int(value))
    try:
        return max(1, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return 30


def fetch(day, destination, gate, session):
    raw = destination/"raw"
    if list(raw.glob(f"{day}-*.xlsx")):
        return "cached"
    url = szse_request_url(day)
    error = "no response"
    for attempt in range(3):
        gate.wait()
        try:
            response = session.get(url, headers={"Referer": SZSE_REPORT, "User-Agent": "Mozilla/5.0"}, timeout=(6, 20))
            if response.status_code in (429, 503):
                gate.pause(retry_seconds(response.headers.get("Retry-After")))
            if response.status_code == 403:
                return "HTTP 403"
            response.raise_for_status()
            body = response.content
            if not body.startswith(b"PK\x03\x04"):
                raise ValueError("response is not an XLSX workbook")
            # Keep the authoritative source bytes even when the subsequent count audit finds a discrepancy.
            digest = sha256(body).hexdigest()
            atomic_bytes(raw/f"{day}-{digest}.xlsx", body)
            return "saved"
        except (requests.RequestException, ValueError) as exc:
            error = str(exc)
            if attempt < 2:
                sleep(0.5 * 2**attempt)
    return error


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--roster", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    original = args.out.resolve()
    original.mkdir(parents=True, exist_ok=True)
    with closing(read_local(args.roster)) as db:
        jobs = db.execute("""
            SELECT trade_date FROM coverage
            WHERE scope_id='SZSE_A' AND verified=0
            ORDER BY CASE WHEN trade_date IN ('2015-01-05','2015-07-08','2016-01-04','2024-06-13')
                 THEN 0 ELSE 1 END, trade_date
        """).fetchall()
    gate = DownloadGate()
    thread_state = local()

    def task(row):
        if not hasattr(thread_state, "session"):
            thread_state.session = requests.Session()
        day, = row
        return day, fetch(day, original, gate, thread_state.session)

    statuses = {}
    with ThreadPoolExecutor(4) as pool:
        for i, (day, status) in enumerate(pool.map(task, jobs), start=1):
            statuses[day] = status
            if i == 1 or i % 20 == 0 or i == len(jobs):
                atomic_bytes(original/"status.json", json.dumps(statuses, ensure_ascii=False).encode())
                print(f"SZSE: {i}/{len(jobs)} attempts, {sum(v in ('saved','cached') for v in statuses.values())} archives", flush=True)


if __name__ == "__main__":
    main()
