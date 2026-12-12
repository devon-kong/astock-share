"""Read exchange originals and audit dated security rosters."""

from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from decimal import Decimal, InvalidOperation
from functools import partial
from io import BytesIO
from urllib.parse import parse_qs, urlencode, urlsplit
from warnings import catch_warnings, filterwarnings
from zipfile import BadZipFile
import re

import openpyxl

from .exchange_replay import captures
from .hs_breadth_source import SZSE_HEADER
from .sources import BOARDS, from_cny, join_scopes, pack, parse_bse_daily, parse_sse_daily

SZSE_REPORT = "https://www.szse.cn/api/report/ShowReport"
INSERT_COVERAGE = "INSERT INTO coverage VALUES(" + ",".join(["?"] * 22) + ")"


def szse_request_url(day):
    return SZSE_REPORT + "?" + urlencode({
        "SHOWTYPE": "xlsx", "CATALOGID": "1815_stock", "TABKEY": "tab1", "txtBeginDate": day,
    })


def workbooks(body):
    with catch_warnings():
        filterwarnings("ignore", "Workbook contains no default style")
        return openpyxl.load_workbook(BytesIO(body), read_only=True)


def dated_values(book):
    sheet = book.active
    sheet.reset_dimensions()
    return iter(sheet.values)


def shenzhen_aggregate(body, day):
    scopes = {"主板A股": "SZSE_MAIN_A", "创业板A股": "SZSE_GEM", "创业板": "SZSE_GEM",
              "中小板": "SZSE_SME_A", "中小企业板": "SZSE_SME_A", "中小板A股": "SZSE_SME_A"}
    with closing(workbooks(body)) as book:
        rows = dated_values(book)
        header = next(rows)
        columns = [header.index(name) for name in ("成交金额(元)", "总市值(元)", "流通市值(元)", "数量(只)")]
        data = {}
        for row in rows:
            scope = scopes.get(str(row[0]).strip())
            if scope is None:
                continue
            if scope in data:
                raise ValueError(f"Duplicate SZSE board on {day}: {scope}")
            data[scope] = pack([row[index] for index in columns], 1)
    components = ["SZSE_MAIN_A", "SZSE_GEM"]
    if day <= BOARDS["SZSE_SME_A"][3]:
        components.append("SZSE_SME_A")
    return join_scopes(data, components)


def original_anchor(job, root, open_file):
    day, scope, listed, turnover, refs = job
    try:
        if len(refs) != 1 or listed is None or turnover is None or turnover <= 0:
            raise ValueError("missing/unpaired official exchange metrics")
        ref, = refs
        provider, url, path, digest = ref
        params = parse_qs(urlsplit(url).query)
        body = open_file(path, digest)
        if scope == "SSE_A" and provider == "SSE":
            checked = parse_sse_daily(body, day)[scope]
        elif scope == "BSE_TOTAL" and provider == "BSE":
            checked = parse_bse_daily(body, day)
        elif scope == "SZSE_A" and provider == "SZSE-day-xlsx":
            pair = captures(root, "SZSE", day)
            checked = pair[0][scope]
            if not any((record.path, record.digest) == (path, digest) for record, _ in pair[1]):
                raise ValueError("official workbook differs from archive pointer")
            refs = [(record.provider, record.url, record.path, record.digest) for record, _ in pair[1]]
        elif scope == "SZSE_A" and provider == "SZSE" and params.get("txtQueryDate") == [day]:
            checked = shenzhen_aggregate(body, day)
        else:
            raise ValueError("official exchange identity or business date differs")
        if (checked["listed_count"], checked["turnover"]) != (listed, turnover):
            raise ValueError("official exchange archive differs from the market database")
        return day, scope, listed, turnover, refs, None
    except (OSError, ValueError, KeyError, TypeError, BadZipFile, StopIteration) as e:
        return day, scope, None, None, refs, f"official_exchange_daily: {e}"


def anchors(source, root, sessions, open_file):
    by_key = {}
    for day, scope, metric, value, *ref in source.execute("""
        SELECT trade_date, scope_id, metric, value, provider, source_url, raw_path, sha256
        FROM market_daily JOIN source_snapshot USING(snapshot_id)
        WHERE scope_id IN ('SSE_A', 'SZSE_A', 'BSE_TOTAL')
          AND metric IN ('turnover','listed_count') AND trade_date BETWEEN ? AND ?
    """, (sessions["SSE"][0], sessions["SSE"][-1])):
        metrics, refs = by_key.setdefault((day, scope), ({}, set()))
        metrics[metric] = value
        refs.add(tuple(ref))
    jobs = [(day, scope, metrics.get("listed_count"), metrics.get("turnover"), list(refs))
            for (day, scope), (metrics, refs) in sorted(by_key.items())]

    # Aggregate workbooks have only a few rows. Process batches to avoid sharing the public archive connection.
    with ProcessPoolExecutor(4) as pool:
        checked = pool.map(partial(original_anchor, root=root, open_file=open_file), jobs, chunksize=20)
        return {(day, scope): (listed, turnover, refs, error)
                for day, scope, listed, turnover, refs, error in checked}


def decimal(value):
    if value is None or str(value).strip() in ("", "--", "-"):
        return None
    try:
        result = Decimal(str(value).replace(",", ""))
    except InvalidOperation as exc:
        raise ValueError("Invalid security number in SZSE workbook") from exc
    if not result.is_finite():
        raise ValueError("Nonfinite security value in SZSE workbook")
    return result


def shenzhen_securities(body, day):
    records = {}
    with closing(workbooks(body)) as book:
        rows = dated_values(book)
        header = next(rows)
        columns = [header.index(field) for field in SZSE_HEADER]
        for row in rows:
            observed, code, name, prior, close, volume, amount = (row[i] for i in columns)
            if observed != day or not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
                raise ValueError("SZSE listed date or code mismatch")
            if not code.startswith(("00", "30")):
                continue
            if code in records or not isinstance(name, str) or not name.strip():
                raise ValueError("SZSE duplicate code or missing dated name")
            volume, amount = decimal(volume), decimal(amount)
            if volume is None or amount is None or min(volume, amount) < 0 or bool(volume) != bool(amount):
                raise ValueError(f"SZSE missing or contradictory trading amount: {code}")
            prior, close = decimal(prior), decimal(close)
            if volume and (close is None or close <= 0):
                raise ValueError(f"Missing SZSE closing price: {code}")
            change = float(100 * (close - prior) / prior) if volume and prior and prior > 0 else None
            records[code] = (int(bool(volume)), from_cny(close) if volume else None, from_cny(amount * 10_000),
                             from_cny(prior) if volume and prior and prior > 0 else None, change, name.strip())
    return records


def shenzhen_original(job, open_file):
    day, ref, listed, turnover = job
    try:
        if listed is None or turnover is None:
            raise ValueError("independent daily exchange aggregates missing")
        records = shenzhen_securities(open_file(ref[2], ref[3]), day)
        amount = sum(r[2] for r in records.values())
        if len(records) != listed or abs(amount - turnover) > listed * 10_000:
            raise ValueError("per-security file failed same-day exchange count or turnover check")
        return day, ref, records, None
    except (OSError, ValueError, KeyError, TypeError, BadZipFile, StopIteration) as e:
        return day, ref, {}, f"official_szse_security_file: {e}"


def shenzhen_workbooks(source, output, root, sessions, official, open_file):
    ledger = dict(source.execute("""
        SELECT substr(raw_path, -15, 10), sha256
        FROM source_snapshot WHERE provider = 'SZSE-security-daily' AND raw_path LIKE '%.xlsx'
    """))
    dates = set(sessions["SZSE"])
    jobs = [
        (day, ("SZSE-security-daily", szse_request_url(day),
               str(path.relative_to(root)), ledger.get(day) or file_sha(path)), *official[(day, "SZSE_A")][:2])
        for path in sorted((root/"data/raw/hs-breadth/szse").glob("*.xlsx"))
        if (day := path.stem) in dates
    ]
    return apply_shenzhen_workbooks(output, jobs, open_file)


def apply_shenzhen_workbooks(output, jobs, open_file):
    errors = {}
    sql = """UPDATE roster SET traded=?,close_minor=?,amount_minor=?,prior_close_minor=?,
             return_pct=?,security_name=? WHERE trade_date=? AND symbol=?"""
    with ProcessPoolExecutor(4) as pool:
        for day, ref, rows, error in pool.map(partial(shenzhen_original, open_file=open_file), jobs, chunksize=3):
            if error is not None:
                errors[day] = error
                continue
            output.execute("INSERT OR IGNORE INTO evidence VALUES(?,?,?,?,?,?)",
                           (day, "SZSE_A", "exchange_security_file", *ref[1:]))
            before = dict(output.execute(
                "SELECT substr(symbol,3),list_date FROM roster WHERE trade_date=? AND scope_id='SZSE_A'", (day,)))
            if rows.keys() != before.keys():
                errors[day] = ("independent SZSE stock list differs from dated PIT membership "
                               f"(official-only {sorted(rows.keys()-before.keys())}, "
                               f"PIT-only {sorted(before.keys()-rows.keys())})")
                continue
            batch = [(*fields[:4], None if day == before[code] or fields[-1].startswith("N") else fields[4],
                      fields[-1], day, "sz"+code) for code, fields in rows.items()]
            output.executemany(sql, batch)
            errors[day] = None
    return errors

def file_sha(path):
    from hashlib import file_digest

    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def write_coverage(source, output, official, aggregates, exact_bse, official_sz, sessions):
    comparison = {
        (day, scope): (traded, up, down, flat)
        for day, scope, traded, up, down, flat in source.execute("""
            SELECT trade_date, scope_id, max(value) FILTER(WHERE metric='unclassified_count') +
                   sum(value) FILTER(WHERE metric IN ('up_count','down_count','flat_count')),
                   max(value) FILTER(WHERE metric='up_count'), max(value) FILTER(WHERE metric='down_count'),
                   max(value) FILTER(WHERE metric='flat_count')
            FROM market_daily JOIN source_snapshot USING(snapshot_id)
            WHERE provider IN ('SZSE-security-daily','BSE-breadth-reconciliation')
              AND trade_date BETWEEN ? AND ? AND scope_id IN ('SZSE_A','BSE_TOTAL')
            GROUP BY trade_date, scope_id
        """, (sessions["SSE"][0], sessions["SSE"][-1]))
    }
    for venue, days in sessions.items():
        scope = {"SSE": "SSE_A", "SZSE": "SZSE_A", "BSE": "BSE_TOTAL"}[venue]
        for day in days:
            key = (day, scope)
            listed, total, refs, error = official.get(key, (None, None, [], "official_exchange_daily_missing"))
            output.executemany("INSERT OR IGNORE INTO evidence VALUES(?,?,?,?,?,?)",
                               ((day, scope, "exchange_daily", url, path, sha) for _, url, path, sha in refs))
            rows, traded, suspended, unknown, industry, comparable, amount, up, down, flat = aggregates[key]
            checked_traded, checked_up, checked_down, checked_flat = comparison.get(key, (None, None, None, None))
            reasons = [error] if error else []
            exact = False
            level = "pit_candidate"
            if scope == "BSE_TOTAL":
                checked_traded, bse_error = exact_bse[day]
                exact = bse_error is None
                if bse_error is not None:
                    reasons.append(bse_error)
                level = "exchange_traded_and_turnover" if exact else "bse_candidate"
            elif scope == "SZSE_A" and day in official_sz and official_sz[day] is None:
                exact, level, checked_traded = True, "exchange_security_file", traded
                checked_up, checked_down, checked_flat = up, down, flat
            if listed is not None and rows != listed:
                reasons.append("listed_count_mismatch")
            if unknown:
                reasons.append("unknown_trade_state")
            if checked_traded is not None and traded != checked_traded:
                reasons.append("traded_count_mismatch")
                exact = False
            if total is not None and not exact and abs(amount-total) * 200 > total:
                reasons.append("turnover_diff_over_half_percent")
            if not exact and scope == "SZSE_A" and day in official_sz and official_sz[day]:
                reasons.append(official_sz[day])
            if not exact and not reasons:
                level = "exchange_aggregate_only"
                reasons.append("no_independent_daily_traded_security_list")
            output.execute(INSERT_COVERAGE, (
                day, scope, int(exact), level, rows, traded, suspended, unknown, industry, comparable, amount,
                listed, checked_traded, total, "; ".join(reasons) or None, up, down, flat, traded-comparable,
                checked_up, checked_down, checked_flat,
            ))
