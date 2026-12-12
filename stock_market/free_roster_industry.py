"""Add the North Exchange industry memberships disclosed before each trading session."""

import argparse
from bisect import bisect_left
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
import json
import re
import shutil
import sqlite3
import tempfile

from bs4 import BeautifulSoup
import requests

from .free_roster import INSERT_EVIDENCE, checked_capture
from .objects import atomic_bytes

CAPCO = "https://www.capco.org.cn/dataFile/zsxfb/hyfl/hyfljg/"
SNAPSHOTS = (
    ("2024-02-08", "2023年上半年上市公司行业分类结果", "46318a4cc28644fc9504c761540dc241", 200),
    ("2024-04-03", "2023年下半年上市公司行业分类结果", "0ca8986fa29344898e01e24b27948051", 237),
    ("2024-09-30", "2024年上半年上市公司行业分类结果", "7ec325221eb64b409772b5527c7f16a5", 249),
)
COLUMNS = ("上市公司代码", "上市公司简称", "门类代码", "门类简称", "次类代码", "次类简称", "大类代码", "大类简称")
BSE_CODE = re.compile(r"(?:[48][0-9]{5}|920[0-9]{3})")
BSE_LINE = re.compile(r"(?m)^\s*(?:" + BSE_CODE.pattern + r")\b")


def attachment(metadata, day, title):
    prefix = b"export const allData = "
    if not metadata.startswith(prefix):
        raise ValueError("Unknown CAPCO official article format")
    article = json.loads(metadata[len(prefix):].strip().removesuffix(b";"))
    if article["date"] != day or article["title"] != title:
        raise ValueError("CAPCO publication date or title mismatch")
    links = BeautifulSoup(article["text"], "html.parser").select("a")
    href, = [a["href"] for a in links if "按股票代码排序" in a.get_text(strip=True)]
    url = href.replace("\\r", "").replace("\\n", "").strip()
    origin = urlsplit(url)
    if origin.scheme != "https" or origin.hostname != "sp.capco.org.cn" or not origin.path.endswith(".pdf"):
        raise ValueError("Unknown CAPCO official attachment location")
    return url


def extract(pdf, title, expected):
    import pymupdf

    records = {}
    with pymupdf.open(stream=BytesIO(pdf), filetype="pdf") as document:
        if title not in re.sub(r"\s", "", document[0].get_text()):
            raise ValueError("CAPCO attachment does not show the expected report title")
        for page in document:
            if not BSE_LINE.search(page.get_text(sort=True)):
                continue
            for table in page.find_tables().tables:
                headers, *rows = table.extract()
                if tuple(re.sub(r"\s", "", cell or "") for cell in headers) != COLUMNS:
                    raise ValueError("CAPCO industry table headers changed")
                for row in rows:
                    if not row[0] or not BSE_CODE.fullmatch(row[0].strip()):
                        continue
                    code, name, category, _, _, _, industry, label = [
                        re.sub(r"\s", "", cell or "") for cell in row
                    ]
                    if (code in records or not name or not label or not re.fullmatch(r"[A-S]", category)
                            or not re.fullmatch(r"[0-9]{2}", industry)):
                        raise ValueError(f"Duplicate or malformed CAPCO classification for {code}")
                    records[code] = category + industry + label, name
    if len(records) != expected:
        raise ValueError(f"CAPCO file listed {len(records)} BSE shares; expected {expected}")
    return records


def local_capture(directory, day, kind, url, suffix, root, session):
    files = list(directory.glob(f"{day}-{kind}-*.{suffix}"))
    if files:
        path, = files
        digest = path.stem.rsplit("-", 1)[-1]
        return (url, str(path.relative_to(root)), digest), checked_capture(root, path, digest)
    response = session.get(url, timeout=(8, 25))
    response.raise_for_status()
    body = response.content
    digest = sha256(body).hexdigest()
    path = directory/f"{day}-{kind}-{digest}.{suffix}"
    atomic_bytes(path, body)
    return (url, str(path.relative_to(root)), digest), body


def collect(directory, root):
    result = {}
    with requests.Session() as session:
        for day, title, identifier, count in SNAPSHOTS:
            metadata_ref, metadata = local_capture(directory, day, "notice", CAPCO+identifier+".js",
                                                   "js", root, session)
            pdf_url = attachment(metadata, day, title)
            pdf_ref, pdf = local_capture(directory, day, "industry", pdf_url, "pdf", root, session)
            result[day] = extract(pdf, title, count), (metadata_ref, pdf_ref)
    return result


def apply(db, snapshots):
    db.execute("""
        CREATE TABLE IF NOT EXISTS bse_industry_snapshot (
            published_on TEXT NOT NULL, symbol TEXT NOT NULL, industry TEXT NOT NULL, snapshot_name TEXT NOT NULL,
            PRIMARY KEY (published_on, symbol)
        ) WITHOUT ROWID
    """)
    dates = sorted(snapshots)
    for published, (entries, _) in snapshots.items():
        db.executemany("INSERT INTO bse_industry_snapshot VALUES(?, ?, ?, ?)", (
            (published, "bj"+code, industry, name) for code, (industry, name) in entries.items()))
    matched = 0
    for day, in db.execute("SELECT trade_date FROM coverage WHERE scope_id='BSE_TOTAL' ORDER BY trade_date").fetchall():
        # Release clock times are unavailable. Only earlier publication dates qualify.
        pos = bisect_left(dates, day)
        if not pos:
            continue
        published = dates[pos-1]
        definitions, refs = snapshots[published]
        symbols = {symbol for symbol, in db.execute(
            "SELECT symbol FROM roster WHERE trade_date=? AND scope_id='BSE_TOTAL'", (day,))}
        batch = [(industry, published, day, "bj"+code) for code, (industry, _) in definitions.items()
                 if "bj"+code in symbols]
        db.executemany("UPDATE roster SET industry=?,industry_as_of=? WHERE trade_date=? AND symbol=?", batch)
        db.execute("UPDATE coverage SET industry_count=? WHERE trade_date=? AND scope_id='BSE_TOTAL'", (len(batch), day))
        db.executemany(INSERT_EVIDENCE, ((day, "BSE_TOTAL", kind, *ref) for kind, ref in
                       zip(("capco_publication", "capco_industry_snapshot"), refs, strict=True)))
        matched += len(batch)
    return matched


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    baseline, archive, destination = (file.resolve() for file in (args.baseline, args.archive, args.out))
    if baseline == destination:
        raise ValueError("BSE industry enrichment requires a new roster version")
    archive.mkdir(parents=True, exist_ok=True)
    snapshots = collect(archive, Path.cwd().resolve())
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        stage = Path(directory)/"roster.sqlite"
        shutil.copyfile(baseline, stage)
        with closing(sqlite3.connect(stage)) as db, db:
            matches = apply(db, snapshots)
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("BSE industry roster failed SQLite integrity check")
        stage.replace(destination)
    print(f"{matches} BSE daily industry memberships verified against available CAPCO filings", flush=True)


if __name__ == "__main__":
    main()
