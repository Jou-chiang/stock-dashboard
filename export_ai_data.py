"""Offline export for three symbols or a bounded --pilot in a separate directory.

public/quality.json binds freshness metadata to the exact bytes of each file.
Consumers must verify hashes, check the as-of date and require a successful run.
No raw export or publishing mode.
"""
import csv
from datetime import datetime
import re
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
    yield from _build(root, pilot=pilot, review=False)


def _build(root, *, pilot, review):
    def read(filename):
        return json.loads((root / filename).read_text(encoding="utf-8-sig"), object_pairs_hook=unique)

    a, b = read("prices.json"), read("pool_scores.json")
    c, d = read("tdcc_data.json"), read("research_theses.json")
    codes = CODES
    if review:
        codes = tuple(s["code"] for s in read("pool.json"))
        if not codes or len(set(codes)) != len(codes) or not all(
                isinstance(x, str) and len(x) == 4 and x.isascii() and x.isdigit() for x in codes):
            raise ValueError("Invalid public pool")
    elif pilot:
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
        if review:
            # Reuse the reviewed field layout. Never trust a new issuer's free text.
            template = schema("6213")
            template["A"]["data"]["id"] = code
            template["B"]["data"]["code"] = code
            if score:
                score = dict(score, name=None, sector=None)
            if thesis is not None:
                # Presence and source date only. Never inherit valuation approval.
                as_of = (thesis.get("consensus_forecast") or {}).get("as_of")
                validate(as_of, None, "D.data.consensus_forecast.as_of")
                thesis = {"status": "draft" if thesis.get("status") == "draft" else "unverified",
                          "consensus_forecast": {"as_of": as_of}}
        else:
            template = schema(code)
        hidden, absent = ([], []) if review else redact(thesis)
        for key, data in (("A", quote), ("B", score), ("C", tdcc), ("D", thesis),
                          ("daily", daily)):
            if not (review and key == "D"):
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
        if score and "maturity" in score and (not aligned or last["date"] != score["updated"]):
            raise ValueError("Maturity and daily bar disagree")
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
                        institutional_date=(last["date"] if score and "maturity" in score
                                            and (score.get("criteria") or {}).get("s1") is not None else None)),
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
    tech = doc["B"]["data"] or {}
    if "maturity" in tech:
        if not tech["session_date"]:
            flags.append("B_session_unconfirmed")
        if not doc["B"]["institutional_date"]:
            flags.append("B_flows_missing")
        if any(v["stage"] == "candidate" for v in tech["maturity"].values()):
            if not market_date or tech["session_date"] != market_date.isoformat():
                flags.append("B_candidate_history_only")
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


def preview_pool(root=ROOT, *, as_of=None):
    """One compact readiness record per public symbol. Memory only, no release path."""
    today = as_of or datetime.now(ZoneInfo("Asia/Taipei")).date()
    for doc in _build(root, pilot=False, review=True):
        q = quality(doc, today)
        if q["future_dates"] or any("_future_" in flag for flag in q["flags"]):
            raise ValueError("Future source date")
        b = doc["B"]["data"] or {}
        if b and "maturity" not in b:
            q["flags"].append("B_maturity_unavailable")
        # Keep coverage distinct from authorization. No D prose, estimates or targets.
        if doc["D"]["data"]:
            q["flags"].append("D_text_and_valuation_withheld")
        yield dict(code=doc["code"], as_of=today.isoformat(), quality=q,
                   preview_only=True, realtime_allowed=False, market_date=None, freshness="unknown",
                   A=(doc["A"]["data"] or {}).get("price"),
                   B={k: b.get(k) for k in ("updated", "score_version", "score", "criteria", "strategy",
                      "price", "k", "d", "dif", "ma5", "ma20", "vol_ratio",
                      "maturity", "session_date", "risk", "risk_checks", "risk_reasons", "excluded",
                      "exclude_reasons")} if b and doc["B"]["trading_date"] else None,
                   ma60=doc["B"]["ma60"] if doc["B"]["trading_date"] else None,
                   C=(doc["C"]["data"] or {}).get("latest"),
                   D=doc["D"]["data"], research_file_date=doc["D"]["updated"])


def pool_text(root, commit, pins, *, as_of):
    """Closed-field summary for one pinned set of public inputs; never a live quote."""
    sources = {"pool.json", "stocks.json", "prices.json", "history_data.csv",
               "pool_scores.json", "tdcc_data.json", "research_theses.json"}

    def verify():
        if (not re.fullmatch("[0-9a-f]{40}", commit) or set(pins) != sources or
                any(sha256((root / f).read_bytes()).hexdigest() != pins[f] for f in sources)):
            raise ValueError("Source fingerprint mismatch")

    verify()
    lines = [
        f"市場歷史快照 {commit} 核對日 {as_of}。時效未知，交易基準日未知，不得當作即時訊號。"
        "各欄依來源日，- 表示缺失或無訊號。策略與成熟度僅研究假設，風控優先，D 不得作確認估值。"
        "排除 True、未知、過期或錯期不得判進場。若問題涉及最新狀態，須先另核實。",
        "來源 A prices.json 更新時間非成交日，K history_data.csv，B pool_scores.json，"
        "C tdcc_data.json，D research_theses.json。日K未還原。僅摘要，禁止補值。blocked 停用該模組。各股須讀至行尾代號。"
        "全池查詢須核對全部唯一代號與 END-MARKET 筆數，不完整須揭露。",
        "代號|A更新|A價|K日/筆數|B日/基準價|K/D/DIF|MA5/20/60|量比|五星|機會=階段~末次變動|"
        "風險/排除|風控理由|C日期/週數/千張占比%/散戶占比%|D檔日/狀態/預估日|品質|尾碼"
    ]

    def join(*values):
        return "/".join("-" if x is None else str(x) for x in values)

    header_count = len(lines)
    for r in preview_pool(root, as_of=as_of):
        q, b, c, d = r["quality"], r["B"] or {}, r["C"] or {}, r["D"] or {}
        if {"B_unaligned", "A_price_missing"}.intersection(q["flags"]):
            raise ValueError("Source conflict")
        dates = q["observation_dates"]
        stages = [f"{key}={v['stage'] or 'expired'}~{v['changes'][-1][0]}"
                  for key, v in (b.get("maturity") or {}).items()]
        flags = list(q["flags"])
        # Never pass through incomplete, undated, mismatched or stale TDCC values.
        if q["weekly_count"] < 30 or q["stale"]["C"] is not False or "C_observation_mismatch" in flags:
            c = {}
            flags.append("C_blocked")
        if "D_forecast_after_file" in flags:
            d = {}
            flags.append("D_blocked")
        for k, stale in q["stale"].items():
            if stale and k + "_stale" not in flags:
                flags.append(k + "_stale")
        if b and (not b.get("risk") or b.get("excluded") is None
                  or (b.get("risk_checks") or {}).get("blacklisted") != b.get("excluded")):
            raise ValueError("Inconsistent risk status")
        if b and b.get("score_version") != 3:
            raise ValueError("Requires current B schema")
        reasons = (b.get("exclude_reasons") or []) + (b.get("risk_reasons") or [])
        code = r["code"]
        lines.append("|".join([
            code, join(dates["A"]), join(r["A"]), join(dates["daily"], q["daily_count"]),
            join(dates["B"], b.get("price")), join(b.get("k"), b.get("d"), b.get("dif")),
            join(b.get("ma5"), b.get("ma20"), r["ma60"]), join(b.get("vol_ratio")),
            join(b.get("score")), ",".join(stages) or "-", join(b.get("risk"), b.get("excluded")),
            ",".join(reasons) or "-", join(dates["C"], q["weekly_count"], c.get("over1000_pct"), c.get("retail_pct")),
            join(r["research_file_date"], d.get("status"), (d.get("consensus_forecast") or {}).get("as_of")),
            ",".join(flags), code]))
    count = len(lines) - header_count
    if count != 148:
        raise ValueError("Expected reviewed 148-stock scope")
    verify()
    return "\n".join(lines + [f"END-MARKET {count} {commit}"])


def market_candidate(parent):
    """Only for the reviewed main job. Compare its working tree with its input commit."""
    import subprocess

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT)

    if git("rev-parse", "HEAD").decode().strip() != parent:
        raise ValueError("Wrong source revision")
    sources = ("pool.json", "stocks.json", "prices.json", "history_data.csv",
               "pool_scores.json", "tdcc_data.json", "research_theses.json")
    with tempfile.TemporaryDirectory() as tmp:
        old = Path(tmp)
        pins = {}
        for f in sources:
            original = git("show", parent + ":" + f)
            (old / f).write_bytes(original)
            current = (ROOT / f).read_bytes()
            if original != current and f not in ("history_data.csv", "pool_scores.json", "tdcc_data.json"):
                raise ValueError("Unexpected source change")
            pins[f] = sha256(current).hexdigest()
        for before, after in zip(_build(old, pilot=False, review=True),
                                 _build(ROOT, pilot=False, review=True), strict=True):
            if before["code"] != after["code"]:
                raise ValueError("Pool drift")
            check_progress(before, after)
    today = datetime.now(ZoneInfo("Asia/Taipei")).date()
    text = pool_text(ROOT, parent, pins, as_of=today)
    path = ROOT / "ABCD-148.txt"
    if path.exists():
        raw = git("show", parent + ":" + path.name).decode()
        previous = raw.splitlines()
        prior = previous[3:-1]
        rows = text.splitlines()[3:-1]
        for a, b in zip(prior, rows, strict=True):
            x, y = a.split("|"), b.split("|")
            if x[0] != y[0] or any(y[i].split("/")[0] < x[i].split("/")[0]
                                   for i in (1, 3, 4, 12, 13)):
                raise ValueError("Summary regressed")
        if prior == rows:
            # Retain only bytes reproducible by this formatter, including header and tail.
            version = previous[-1].split(" ")[-1]
            date = previous[0].split(" ")[3].split("。")[0]
            if (not re.fullmatch("[a-f0-9]{40}", version) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)
                    or date > today.isoformat()
                    or raw != text.replace(parent, version).replace("核對日 " + str(today), "核對日 " + date)):
                raise ValueError("Untrusted summary header")
            return  # No commits for a different clock or input parent alone.
    path.write_bytes(text.encode())


def drive_script(text):
    """Bundle the reviewed snapshot with the private-only entry points, never the legacy exporter."""
    source = (ROOT / "google_apps_script.js").read_text(encoding="utf-8")
    source = source[source.index("// M1 private handoff."):]
    if any(word in source for word in ("UrlFetchApp", "getOAuthToken", "setSharing", "addEditor", "addViewer")):
        raise ValueError("Unexpected network or sharing operation")
    digest = sha256(text.encode()).hexdigest()
    return (f'// 貼入未共用的私人帳本，核對資料版本後執行 m1Setup。\nconst M1_SHA = "{digest}";\n'
            + "const M1_MARKET = " + json.dumps(text, ensure_ascii=False) + ";\n" + source)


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
