"""Offline export for three symbols or a bounded --pilot in a separate directory.

public/quality.json binds freshness metadata to the exact bytes of each file.
Consumers must verify hashes, check the as-of date and require a successful run.
No raw export or publishing mode.
"""
import csv
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from zoneinfo import ZoneInfo

from ai_data_policy import APPROVED, PILOT, ROOT, redact, schema, validate

CODES = tuple(APPROVED)
OHLCV = ("open", "high", "low", "close", "volume")


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Duplicate source key")
    return dict(pairs)


def module(source, updated, trading_date, data, **extra):
    block = dict(source=source, updated=updated, trading_date=trading_date,
                 data=data, **extra)
    block["missing"] = [key for key, value in block.items() if value is None]
    if isinstance(data, dict):
        block["missing"].extend("data." + k for k, v in data.items() if v is None)
    return block


def one(rows, key, code):
    matches = [row for row in rows if row[key] == code]
    if len(matches) > 1:
        raise ValueError("Duplicate stock " + code)
    return matches[0] if matches else None


def build(root=ROOT, pilot=False):
    def read(filename):
        return json.loads((root / filename).read_text(encoding="utf-8-sig"), object_pairs_hook=unique)

    a, b = read("prices.json"), read("pool_scores.json")
    c, d = read("tdcc_data.json"), read("research_theses.json")
    codes = CODES
    if pilot:
        listed = {s["id"] for s in read("stocks.json")} | {s["code"] for s in read("pool.json")}
        codes += tuple(PILOT)
        if not listed.issuperset(codes):
            raise ValueError("Pilot selection no longer on public lists")
    bars = {code: [] for code in codes}
    with (root / "history_data.csv").open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if row["code"] in bars:
                bar = {k: float(row[k]) if row[k] else None for k in OHLCV}
                bars[row["code"]].append(dict(date=row["date"], **bar))

    for code, daily in bars.items():
        quote = one(a["prices"], "id", code)
        score = one(b["scores"], "code", code)
        tdcc = c["data"].get(code)
        thesis = d["theses"].get(code)
        template = schema(code)
        hidden, absent = redact(thesis)
        for key, data in (("A", quote), ("B", score), ("C", tdcc), ("D", thesis),
                          ("daily", daily)):
            validate(data, template[key]["data"], key + ".data")
        for key, stamp in (("A", a.get("updated")), ("C", c.get("last_updated")),
                           ("D", d.get("last_updated"))):
            validate(stamp, template[key]["updated"], key + ".updated")
        validate(b.get("price_basis"), template["B"]["price_basis"], "B.price_basis")
        if len({bar["date"] for bar in daily}) != len(daily):
            raise ValueError("Duplicate daily date")
        if code in APPROVED and len(daily) < 120:
            raise ValueError("Expected 120 distinct daily bars")
        if any(value is None for bar in daily for value in bar.values()):
            raise ValueError("Incomplete daily bar")
        daily.sort(key=lambda row: row["date"])
        if tdcc is not None:
            weekly = tdcc["history"]
            dates = [row["date"] for row in weekly]
            if (not dates or None in dates or dates != sorted(set(dates))
                    or tdcc["latest"] != weekly[-1]):
                raise ValueError("Inconsistent TDCC history")
        last = daily[-1] if daily else {}
        # fetch_pool_scores.py takes the last CSV close and rounded volume.
        aligned = (daily and score and score.get("updated")
                   and score["price"] == last["close"]
                   and score["volume"] == round(last["volume"])
                   and last["date"] <= score["updated"])
        doc = {
            "code": code,
            "A": module("prices.json", a.get("updated"), None, quote,
                        timezone=None),
            "daily": module("history_data.csv", None, last.get("date"), daily or None,
                            dataset="FinMind TaiwanStockPrice",
                            price_basis="unadjusted", volume_unit="張"),
            "B": module("pool_scores.json", (score or {}).get("updated"),
                        last["date"] if aligned else None, score,
                        date_basis="inferred_from_last_csv_close_and_volume" if aligned else None,
                        price_basis=b.get("price_basis"),
                        ma60=((score or {}).get("metrics") or {}).get("ma60"),
                        institutional_date=None),
            "C": module("tdcc_data.json", c.get("last_updated"), None, tdcc,
                        observation_date=((tdcc or {}).get("latest") or {}).get("date"),
                        change_basis="相鄰觀測值，首筆變化為來源預設零，無前期可比"),
            "D": module("research_theses.json", d.get("last_updated"), None, thesis,
                        update_scope="file", event_verified=None,
                        forecast_as_of=((thesis or {}).get("consensus_forecast") or {}).get("as_of"),
                        confirmed_valuation=None, usage="僅供研究，禁止作為已確認估值或即時行情"),
        }
        if hidden or absent:
            block = doc["D"]
            missing = [k for k in block.pop("missing") if k not in hidden]
            block["redacted"] = hidden
            block["missing"] = missing + [k for k in absent if k not in missing]
        yield doc


def quality(doc, as_of, market_date=None):
    """Unknown freshness stays null without a trusted market date or source date."""
    def age(stamp):
        if not stamp:
            return None
        fmt = "%Y%m%d" if len(stamp) == 8 else "%Y-%m-%d"
        return (as_of - datetime.strptime(stamp[:10], fmt).date()).days

    def stale(stamp, limit):
        days = age(stamp)
        return days > limit if days is not None and days >= 0 and limit is not None else None

    limit = (as_of - market_date).days if market_date else None
    if limit is not None and limit < 0:
        raise ValueError("Future market date")
    thesis = doc["D"]["data"] or {}
    observations = {
        "A": (doc["A"]["updated"] if doc["A"]["data"] else None, limit),
        "daily": (doc["daily"]["trading_date"], limit),
        "B": (doc["B"]["trading_date"], limit),
        "C": (doc["C"]["observation_date"], 8),
        "D": (thesis.get("verified_at"), 60),
    }
    flags = []
    if doc["A"]["data"] and doc["A"]["data"]["price"] is None:
        flags.append("A_price_missing")
        observations["A"] = (None, limit)
    if doc["B"]["data"] and doc["B"]["ma60"] is None:
        flags.append("B_ma60_missing")
    if market_date and doc["daily"]["trading_date"] and doc["daily"]["trading_date"] > market_date.isoformat():
        flags.append("daily_after_market_date")
    if len(doc["daily"]["data"] or []) < 120:
        flags.append("insufficient_history")
    if doc["C"]["data"] and len(doc["C"]["data"]["history"]) < 30:
        flags.append("limited_weekly_history")
    if thesis and thesis.get("status") != "verified":
        flags.append("research_unverified")
    if doc["B"]["data"] and not doc["B"]["trading_date"]:
        flags.append("B_unaligned")
    if doc["C"]["observation_date"] and doc["C"]["updated"] != doc["C"]["observation_date"]:
        flags.append("C_observation_mismatch")
    forecast = doc["D"]["forecast_as_of"]
    if forecast and doc["D"]["updated"] and forecast > doc["D"]["updated"]:
        flags.append("D_forecast_after_file")
    for key in ("A", "B", "C", "D"):
        stamp = doc[key]["updated"]
        if stamp and age(stamp) < 0:
            flags.append(key + "_future_update")
    if forecast and age(forecast) < 0:
        flags.append("D_future_forecast")
    if not market_date:
        flags.append("market_date_unknown")
    for key, (stamp, threshold) in observations.items():
        if not doc[key]["data"]:
            flags.append(key + "_missing")
        elif stale(stamp, threshold):
            flags.append(key + "_stale")
        elif not stamp:
            flags.append(key + "_date_unknown")
    freshness = {k: stale(v, n) for k, (v, n) in observations.items()}
    if "C_observation_mismatch" in flags and freshness["C"] is False:
        freshness["C"] = None
    if "daily_after_market_date" in flags:
        freshness["daily"] = freshness["B"] = None
    if "research_unverified" in flags:
        freshness["D"] = None
    return {
        "flags": flags,
        "available": [k for k in observations if doc[k]["data"]],
        "observation_dates": {k: stamp for k, (stamp, _) in observations.items()},
        "daily_count": len(doc["daily"]["data"] or []),
        "future_dates": [k for k, (v, _) in observations.items() if v and age(v) < 0],
        "missing": {key: doc[key]["missing"] for key in observations},
        "calendar_age_days": {k: age(v) for k, (v, _) in observations.items()},
        "stale": freshness,
        "forecast_age_days": age(doc["D"]["forecast_as_of"]),
        "research_status": thesis.get("status"),
        "weekly_count": len((doc["C"]["data"] or {}).get("history", [])),
    }


def encode(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            + "\n").encode()


def check_progress(old, new):
    """Reject rollbacks and partial refreshes before replacing any candidate."""
    for key in ("A", "daily", "B", "C", "D"):
        a, b = old[key], new[key]
        if a["data"] and not b["data"]:
            raise ValueError(key + " source lost")
        for field in ("updated", "trading_date", "observation_date", "forecast_as_of"):
            if a.get(field) and (b.get(field) or "") < a[field]:
                raise ValueError(key + " date regression or conflict")
    for key, field in (("A", "price"), ("B", "score")):
        if ((old[key]["data"] or {}).get(field) is not None
                and (new[key]["data"] or {}).get(field) is None):
            raise ValueError(key + " value lost")
    def series(doc, key):
        data = doc[key]["data"]
        return (data or []) if key == "daily" else (data or {}).get("history", [])

    for doc_key in ("daily", "C"):
        before, after = series(old, doc_key), series(new, doc_key)
        if len(after) < len(before):
            raise ValueError(doc_key + " history shrank")
        if after:
            retained = {row["date"] for row in after}
            if any(row["date"] >= after[0]["date"] and row["date"] not in retained
                   for row in before):
                raise ValueError(doc_key + " internal gap")


def export_safe(root=ROOT, as_of=None, market_date=None, pilot=False):
    as_of = as_of or datetime.now(ZoneInfo("Asia/Taipei")).date()
    docs = list(build(root, pilot))
    base = root / (".ai_pilot" if pilot else ".ai_export")
    public = base / "public"
    for folder in (base, public):
        if folder.is_symlink():
            raise ValueError("Refusing redirected output directory")
    manifest = public / "quality.json"
    if manifest.is_symlink():
        raise ValueError("Refusing redirected manifest")
    prior = json.loads(manifest.read_bytes()) if manifest.exists() else None
    if prior and prior["as_of"] > as_of.isoformat():
        raise ValueError("Quality date regression")
    if prior and market_date and (prior.get("market_date") or "") > market_date.isoformat():
        raise ValueError("Market date regression")
    files, stocks = {}, {}
    for doc in docs:
        code = doc["code"]
        name = code + ".json"
        previous = public / name
        if previous.is_symlink():
            raise ValueError("Refusing redirected file")
        raw = previous.read_bytes() if previous.exists() else None
        if prior:
            digest = prior["stocks"][code]["sha256"]
            if not raw or sha256(raw).hexdigest() != digest:
                raise ValueError("Previous export incomplete or modified")
        if raw is not None:
            check_progress(json.loads(raw), doc)
        result = quality(doc, as_of, market_date)
        if result["future_dates"] or any("_future_" in f for f in result["flags"]):
            raise ValueError("Future source date")
        files[name] = encode(doc)
        result["sha256"] = sha256(files[name]).hexdigest()
        stocks[code] = result
    report = {"as_of": as_of.isoformat(),
              "market_date": market_date.isoformat() if market_date else None,
              "stocks": stocks}
    if pilot:
        # Coverage probe only. No ETF input is approved, so do not emit a quote.
        report["unsupported"] = {"0050": {"type": "ETF", "reason": "no_approved_source"}}
    # Write the manifest last. A failed command must never trigger publication.
    files["quality.json"] = encode(report)
    public.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        for name, raw in files.items():
            dest = public / name
            if dest.is_symlink():
                raise ValueError("Refusing redirected file")
            if dest.exists() and dest.read_bytes() == raw:
                continue
            staged = Path(tmp) / name
            staged.write_bytes(raw)
            staged.replace(dest)
    return report


if __name__ == "__main__":
    import argparse
    from datetime import date

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--market-date", type=date.fromisoformat,
                     help="Latest confirmed trading session YYYY-MM-DD")
    cli.add_argument("--pilot", action="store_true", help="Offline pilot in .ai_pilot/public")
    args = cli.parse_args()
    print(json.dumps(export_safe(market_date=args.market_date, pilot=args.pilot), ensure_ascii=False))
