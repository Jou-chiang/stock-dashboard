"""No clock-based market day inference. All evidence must refer to one venue."""
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from urllib.request import urlopen
from urllib.error import HTTPError
import json

TZ = ZoneInfo("Asia/Taipei")
ENDPOINTS = {
    "TWSE": "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
    "TPEx": "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
}


def timestamp(ts, unit):
    if type(ts) is not int or unit not in ("s", "ms", "us", "ns"):
        raise ValueError("invalid timestamp")
    scale = {"s": 1, "ms": 1000, "us": 10**6, "ns": 10**9}[unit]
    seconds, fraction = divmod(ts, scale)
    if not 946684800 <= seconds < 4102444800:
        raise ValueError("unexpected epoch or unit")
    return datetime.fromtimestamp(seconds, timezone.utc).replace(
        microsecond=fraction * 10**6 // scale).astimezone(TZ)


def verify(venue, acquired, *, snapshot_ns=None, trade_ns=None, calendar=None,
           official_day=None, suspended=False, delayed=False):
    """calendar maps local dates to open/holiday/typhoon; include all intervening days.

    official_day must come from the venue's final per-security traded record.
    Never infer a last trade from a query snapshot.
    """
    if venue not in ENDPOINTS or acquired.utcoffset() is None:
        raise ValueError("venue or time zone")
    acquired = acquired.astimezone(TZ)
    snap = timestamp(snapshot_ns, "ns") if snapshot_ns is not None else None
    trade = timestamp(trade_ns, "ns") if trade_ns is not None else None
    if (snap and snap > acquired) or (trade and trade > (snap or acquired)):
        raise ValueError("event order")
    result = dict(venue=venue, retrieved_at=acquired.isoformat(), snapshot_ns=snapshot_ns,
                  snapshot_time=snap.isoformat() if snap else None, trade_ns=trade_ns,
                  last_trade=trade.isoformat() if trade else None,
                  trading_date=None, freshness="unknown")
    if suspended or delayed or not (calendar and official_day and trade):
        return result
    if official_day > acquired.date() or trade.date() > official_day:
        raise ValueError("official date conflict")
    if calendar.get(official_day) in ("holiday", "typhoon"):
        raise ValueError("closed market conflict")
    if calendar.get(official_day) != "open" or trade.date() != official_day:
        return result
    result["trading_date"] = official_day.isoformat()
    for day in range(official_day.toordinal()+1, acquired.date().toordinal()+1):
        status = calendar.get(date.fromordinal(day))
        if status not in ("holiday", "typhoon"):
            return result
    result["freshness"] = "confirmed_close"
    return result


def probe(venue):
    """Reachability and date shape only. No approved calendar or price adapter yet."""
    url = ENDPOINTS[venue]
    try:
        with urlopen(url, timeout=10) as response:
            if response.url != url or response.status != 200:
                return "unknown:redirect_or_status"
            data = json.loads(response.read(8_000_000))
        if not isinstance(data, list) or not data or not all(
                isinstance(row, dict) and row.get("Date") for row in data):
            return "unknown:missing_date"
        return "unknown:date_present_no_calendar"
    except HTTPError as exc:
        return f"unknown:HTTP_{exc.code}"
    except (OSError, ValueError):
        return "unknown:network_or_format"
