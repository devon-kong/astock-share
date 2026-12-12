#!/usr/bin/env python3
"""Replay explicit Stock Connect closures into an isolated market archive."""
import argparse
import calendar
from collections import Counter
from contextlib import closing
from datetime import date
from io import BytesIO
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stock_market.pipeline import snapshot
from stock_market.sources import CHANNELS, ROOT, archive


MONTHS = {m: i for i, m in enumerate(calendar.month_abbr) if m}
LABELS = {"Northbound Trading": "NORTH", "Southbound Trading": "SOUTH"}


def pdf_closures(data, year):
    import pdfplumber

    found = set()
    with pdfplumber.open(BytesIO(data)) as pdf:
        title = pdf.pages[0].extract_text().splitlines()[0]
        if str(year) not in title or "Trading Calendar" not in title:
            raise ValueError("Stock Connect calendar title/year mismatch")
        for page in pdf.pages:
            for table in page.extract_tables():
                month = None
                both_exchanges = False
                for row in table:
                    label = (row[0] or "").strip()
                    if label in MONTHS:
                        month = MONTHS[label]
                        day_columns = {i: date(year, month, int(s)) for i, s in enumerate(row[1:], 1)
                                       if re.fullmatch(r"[0-9]{1,2}", s or "")}
                        weekdays = False
                        both_exchanges = False
                    elif month and label == "":
                        weekdays = all((row[i] or "").strip() == calendar.day_abbr[d.weekday()]
                                       for i, d in day_columns.items())
                    elif month and "Shanghai" in label and "Shenzhen" in label:
                        both_exchanges = True
                    elif month and weekdays and label in LABELS:
                        for i, day in day_columns.items():
                            if (row[i] or "").strip() == "Closed":
                                found.add(("SH_" + LABELS[label], day.isoformat()))
                                if both_exchanges:
                                    found.add(("SZ_" + LABELS[label], day.isoformat()))
    if not found:
        raise ValueError("No explicit closure cells parsed")
    return found


def newsletter_closures(data, metadata):
    # The early HKEX calendars are graphical. Replay the manually reviewed
    # Southbound-only legend cells against the exact published PDF bytes.
    import pdfplumber

    if sha256(data).hexdigest() != metadata["sha256"]:
        raise ValueError("Reviewed HKEX newsletter hash mismatch")
    with pdfplumber.open(BytesIO(data)) as pdf:
        if metadata["heading"] not in pdf.pages[metadata["page"]].extract_text():
            raise ValueError("Reviewed HKEX newsletter page mismatch")
    return {("SH_NORTH", date.fromisoformat(d).isoformat()) for d in metadata["dates"]}


def sse_closures(data, config):
    from bs4 import BeautifulSoup

    text = re.sub(r"\s", "", BeautifulSoup(data, "html.parser").get_text())
    result = set()
    for entry in config:
        prefix = entry["quote"]
        if prefix not in text:
            raise ValueError("The original notice does not contain the pinned closure clause")
        result.update(("SH_SOUTH", date.fromisoformat(day).isoformat()) for day in entry["dates"])
    return result


def hkex_december_2016(data):
    from bs4 import BeautifulSoup

    page = BeautifulSoup(data, "html.parser")
    if not re.search(r"请选择年月份\s*-\s*2016\s*年\s*12\s*月", page.get_text(" ", strip=True)):
        raise ValueError("HKEX archive month mismatch")
    markers = {"SBSH.png": "SH_SOUTH", "SBSZ.png": "SZ_SOUTH", "NBSH.png": "SH_NORTH", "NBSZ.png": "SZ_NORTH"}
    result = set()
    for cell in page.select("td.holiday"):
        day = date(2016, 12, int(cell.select_one("div.day").get_text(strip=True))).isoformat()
        result.update((markers[name], day) for img in cell.select("div.notes img")
                      if (name := img["src"].rsplit("/", 1)[-1]) in markers)
    return result


def locate(db, scope, day):
    if day < CHANNELS[scope][2]:
        return False
    row = db.execute("SELECT session FROM calendar_day WHERE calendar_code=? AND day=?", (scope, day)).fetchone()
    if row:
        return False
    if db.execute("SELECT 1 FROM connect_daily WHERE channel=? AND trade_date=?", (scope, day)).fetchone():
        raise ValueError(f"{day} {scope}: closure conflicts with recorded trading amounts")
    for exchange in ("SSE" if scope.startswith("SH") else "SZSE", "XHKG"):
        row = db.execute("SELECT session FROM calendar_day WHERE calendar_code=? AND day=?", (exchange, day)).fetchone()
        if row is None or row[0] not in ("full", "half"):
            return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="Market DB in the isolated archive root")
    parser.add_argument("--originals", type=Path, required=True, help="Directory of matched .pdf or .html and .url originals")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    path = args.db.resolve()
    if path != (ROOT / "data" / "market.sqlite").resolve():
        raise ValueError("The explicit DB must match VRA_MARKET_ROOT")
    records = []
    for file in sorted([*args.originals.glob("*.pdf"), *args.originals.glob("*.html")]):
        url = file.with_suffix(".url").read_text().strip()
        body = file.read_bytes()
        host = urlparse(url).hostname
        if file.suffix == ".pdf" and host == "www.hkex.com.hk":
            metadata = file.with_suffix(".json")
            if metadata.is_file() and "/Newsletter/" in url:
                found = newsletter_closures(body, json.loads(metadata.read_bytes()))
            else:
                found = pdf_closures(body, int(file.name[:4]))
        elif file.suffix == ".html" and host == "www.hkex.com.hk":
            found = hkex_december_2016(body)
        elif file.suffix == ".html" and host in ("www.sse.com.cn", "big5.sse.com.cn"):
            found = sse_closures(body, json.loads(file.with_suffix(".json").read_bytes()))
        else:
            raise ValueError("Unrecognized calendar evidence source")
        records.append((url, body, found))
    mode = "rw" if args.apply else "ro"
    with closing(sqlite3.connect(path.as_uri() + f"?mode={mode}", uri=True)) as db, db:
        if args.apply:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
        recorded = set()
        for url, body, found in records:
            selected = sorted((scope, day) for scope, day in found
                              if (scope, day) not in recorded and locate(db, scope, day))
            recorded.update(selected)
            if not selected or not args.apply:
                continue
            _, src = archive("exchange-connect-calendar-original", url, body)
            proof = json.dumps(dict(closures=selected, original=dict(path=src.path, sha256=src.digest)),
                               sort_keys=True, separators=(",", ":")).encode()
            _, sr = archive("exchange-connect-calendar-closure", url, proof)
            sid = snapshot(db, sr)
            db.executemany("INSERT INTO calendar_day VALUES(?,?,'closed','交易所通道日历明确休市',?)",
                           ((scope, day, sid) for scope, day in selected))
        print(json.dumps({"applied": args.apply, "count": len(recorded),
                          "counts": Counter(day[:4] for _, day in recorded),
                          "keys": sorted(recorded)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
