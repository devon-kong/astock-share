"""Create an empty local archive and seed exchange calendars, never overwrite an existing DB."""
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .pipeline import calendar_dates, connect_db, seed
from .sources import CHANNELS, ROOT


def last_closed():
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    cutoff = (now.date() - timedelta(days=now.hour < 15)).isoformat()
    calendars = calendar_dates(cutoff)
    return max(day for day in calendars[0] if day <= cutoff), calendars


def initialize():
    target = ROOT / 'data/market.sqlite'
    if target.exists():
        return False
    day, calendars = last_closed()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        tmp = Path(folder) / 'market.sqlite'
        db = connect_db(tmp)
        try:
            db.executescript(Path(__file__).with_name('supplemental.sql').read_text())
            seed(db, {}, {k: [] for k in CHANNELS}, calendars, day, set(sorted(calendars[0])[-20:]))
        finally:
            db.close()
        os.link(tmp, target)  # atomic create-only publication
    return True


if __name__ == '__main__':
    initialize()
    print(last_closed()[0])
