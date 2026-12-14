"""Local prototype only. Research text is exported WITHOUT publication redaction.

Do not connect this script to GitHub Actions or publish its output automatically.
Run only in an isolated local copy. It writes ai_data/{code}.json, including 6213.
"""
import csv
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CODES = ("2330", "2303", "6213")
OHLCV = ("open", "high", "low", "close", "volume")
# Fail closed on schema additions, including nested fields.
PUBLIC = set("""
id price reference is_realtime action avg_vol5 blacklisted breakout buy_days
chg_pct code criteria d dea dealer_lots dif dist_ma20 exclude_reasons excluded
foreign_buy_days foreign_lots inst_reversal j k low_volume ma20 ma5 ma60
ma_divergence ma_gap metrics name net_buy_ratio pullback ret20 risk risk_checks
risk_reasons risk_score s1 s2 s3 s4 s5 score score_version sector strategies
strategy trust5_lots trust_buy_days trust_intensity trust_lots turnover20_wan
updated vol_ratio volume latest history date over1000_people over1000_pct
over1000_shares over400_pct retail_people retail_pct over1000_pct_chg
over1000_people_chg retail_pct_chg over400_pct_chg 2026_eps_range as_of base
bear broker broker_reports bull catalysts category consensus_forecast event_flags
last_report_note note overall_bias publisher rating report_date source_url sources
status stock_name target_pe_range target_price thesis_points title url
verification_status verified_at open high low close
""".split())


def check_public(value):
    if isinstance(value, dict):
        if value.keys() - PUBLIC:
            raise ValueError("Unreviewed input fields")
        for item in value.values():
            check_public(item)
    elif isinstance(value, list):
        for item in value:
            check_public(item)
    elif isinstance(value, str) and re.search(
        r"token|api[_ -]?key|password|secret|bearer |private key|持股數量|持股成本|現金餘額|憑證",
        value, re.I
    ):
        raise ValueError("Review potentially private text")


def module(source, updated, trading_date, data, **extra):
    check_public([updated, trading_date, data, *extra.values()])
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


def build(root=ROOT):
    def read(filename):
        return json.loads((root / filename).read_text(encoding="utf-8-sig"))

    a, b = read("prices.json"), read("pool_scores.json")
    c, d = read("tdcc_data.json"), read("research_theses.json")
    bars = {code: [] for code in CODES}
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
        daily.sort(key=lambda row: row["date"])
        last = daily[-1] if daily else {}
        # fetch_pool_scores.py takes the last CSV close and rounded volume.
        aligned = (score and last.get("close") is not None
                   and last.get("volume") is not None
                   and score["price"] == last["close"]
                   and score["volume"] == round(last["volume"])
                   and last["date"] <= score["updated"])
        yield {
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


if __name__ == "__main__":
    output = ROOT / "ai_data"
    files = {doc["code"]: json.dumps(doc, ensure_ascii=False, allow_nan=False,
                                    separators=(",", ":")) for doc in build()}
    output.mkdir(exist_ok=True)
    for code, body in files.items():
        path = output / (code + ".json")
        path.write_text(body + "\n", encoding="utf-8")
        print(path.name, path.stat().st_size)
