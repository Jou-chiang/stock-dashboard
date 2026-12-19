"""Closed schemas for the three fixtures and explicitly reviewed offline pilot."""
from datetime import datetime
from hashlib import sha256
import json
import math
import re
from pathlib import Path

from screener_v2 import validate_maturity

ROOT = Path(__file__).resolve().parent
APPROVED = {
    "2330": ("safe/2330.json", "70e3c70c7cc762cdb5d4a2507a7b428b3a7589e4a280d6da29b605bc96f5460e"),
    "2303": ("safe/2303.json", "e5940a3ac7748b0a4cbc9168245da060ff7820c360633e5c475ddac27e335372"),
    "6213": ("6213.json", "4141a44e76e84b0943ce3a5dff965dbcbae2aa09da5d72670f39ea7d2313e6bd"),
}
# Reviewed subset of stocks.json and pool.json. No portfolio-derived symbols.
# Values describe allowable identity, sector and research shape, never data defaults.
PILOT = {
    "2317": ("鴻海", "其他電子", "2330"),
    "2881": ("富邦金", "金融保險", "2330"),
    "1216": ("統一", "食品", "6213"),
    "2382": ("廣達", "電腦週邊", "6213"),
    "1477": ("聚陽", "紡織", "6213"),
    "1101": ("台泥", "水泥", "6213"),
    "7769": ("鴻勁", None, "6213"),
    "2456": ("奇力新", "被動元件", "6213"),
    "2888": ("新光金", "金融保險", "6213"),
}


def schema(code):
    if code in APPROVED:
        return approved(code)
    name, sector, shape = PILOT[code]
    template = approved(shape)
    template["A"]["data"]["id"] = code
    template["B"]["data"].update(code=code, name=name, sector=sector)
    if template["D"]["data"]:
        template["D"]["data"]["stock_name"] = name
    return template


# All other strings, including URLs, must match the reviewed value at that path.
DATES = {
    "A.updated": "%Y-%m-%d %H:%M",
    "B.updated": "%Y-%m-%d",
    "B.data.updated": "%Y-%m-%d",
    "daily.data[].date": "%Y-%m-%d",
    "C.updated": "%Y%m%d",
    "C.data.latest.date": "%Y%m%d",
    "C.data.history[].date": "%Y%m%d",
    "D.data.verified_at": "%Y-%m-%d",
    "D.updated": "%Y-%m-%d",
    "D.data.consensus_forecast.as_of": "%Y-%m-%d",
    "D.data.broker_reports[].report_date": "%Y-%m-%d",
    "D.data.history[].date": "%Y-%m-%d",
    "D.data.sources[].date": "%Y-%m-%d",
}


def approved(code):
    filename, digest = APPROVED[code]
    raw = (ROOT / "ai_data" / filename).read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("Reviewed schema fingerprint mismatch")
    return json.loads(raw)


def parse_date(value, fmt):
    try:
        parsed = datetime.strptime(value, fmt)
    except (TypeError, ValueError):
        raise ValueError("Invalid source date") from None
    if parsed.strftime(fmt) != value:
        raise ValueError("Non-canonical date")
    return parsed.date()


# Explicit vocabulary from screener_v2.py. Never accept arbitrary strategy prose.
TAGS = {"launch", "breakout", "pullback", "compression", "accumulation", "weakening"}
ENUMS = {
    "B.data.strategy": TAGS | {"watch", "excluded", "reversal"},
    "B.data.risk": {"low", "mid", "high"},
    "B.data.metrics.inst_reversal": {"strong", "warn", "notice"},
}
ACTIONS = {
    "低檔轉強觀察，尚未確認", "法人轉弱，需複查", "技術條件成立",
    "低檔反轉觀察：K 上穿 D、DIF 回升，等站回月線再評估",
    "法人轉弱，持有者檢查停利／停損，空手勿進", "高分高風險：禁止直接追價，等回測",
    "分數佳但乖離偏高，分批或等拉回", "可列入研究進場", "觀察名單", "排除／僅追蹤", "觀察",
}
REASONS = {
    "B.data.exclude_reasons": (
        "行情或均量不足",
        "空頭趨勢：跌破月線/季線且DIF<0", "流動性不足：20日均成交金額 [0-9]{1,4} 萬 < 2000 萬"),
    "B.data.risk_reasons": (
        "法人未對齊，籌碼不計分", "下行風險", "漲幅擴大",
        r"高乖離：距MA20 \+[0-9]{1,4}\.[0-9]%（等回測，勿追）",
        r"乖離偏高：距MA20 \+[0-9]{1,4}\.[0-9]%", r"20日漲幅 \+[0-9]{1,4}%，追價風險",
        "爆量長上影", "流動性偏低：均成交金額 [0-9]{1,5} 萬",
        "🔴 法人轉弱警報：投信連賣3日＋外資同步賣＋跌破MA20",
        "🟠 投信連買[0-9]{1,3}日後連賣[0-9]{1,3}日", "🟡 投信連買[0-9]{1,3}日後今日轉賣"),
}


def validate_signal(path, value):
    if path in ENUMS:
        ok = isinstance(value, str) and value in ENUMS[path]
    elif path == "B.data.strategies":
        ok = isinstance(value, list) and all(isinstance(v, str) and v in TAGS for v in value)
    elif path in REASONS:
        ok = isinstance(value, list) and all(
            isinstance(v, str) and any(re.fullmatch(rule, v) for rule in REASONS[path])
            for v in value)
    elif path == "B.data.action":
        ok = isinstance(value, str) and value in ACTIONS
        if isinstance(value, str) and value.startswith("不進主選股池："):
            ok = validate_signal("B.data.exclude_reasons", value.split("：", 1)[1].split("；"))
    else:
        return False
    if not ok:
        raise ValueError("Unapproved signal at " + path)
    return True


def validate(value, template, path):
    """The pinned sample is a closed schema. Only numeric/boolean values and dates vary."""
    if value is None:
        return
    if validate_signal(path, value):
        return
    if path in DATES:
        parse_date(value, DATES[path])
        return
    if isinstance(template, dict) and isinstance(value, dict):
        if path == "B.data":
            validate_maturity(value)
            value = {k: v for k, v in value.items() if k not in ("maturity", "session_date")}
        if value.keys() != template.keys():
            raise ValueError("Unexpected or missing keys at " + path)
        for key, item in value.items():
            validate(item, template[key], path + "." + key)
        return
    if isinstance(template, list) and isinstance(value, list):
        if path in ("daily.data", "C.data.history"):
            for item in value:
                validate(item, template[0], path + "[]")
        else:
            if len(value) != len(template):
                raise ValueError("Unreviewed list at " + path)
            for item, reviewed in zip(value, template):
                validate(item, reviewed, path + "[]")
        return
    if type(template) in (int, float) or path in ("A.data.reference", "B.data.metrics.ma60"):
        if type(value) in (int, float) and math.isfinite(value):
            return
    elif type(value) is type(template) and (isinstance(value, bool) or value == template):
        return
    raise ValueError("Unapproved value at " + path)


def redact(data):
    """Mutate only the in-memory source copy. Never pass through free text."""
    if data is None:
        return [], []
    hidden, absent = [], []

    def mask_group(entries, wildcard, numeric=False):
        changed = []
        for obj, key, path in entries:
            value = obj[key]
            if value is None:
                absent.append(path)
                continue
            if type(value) not in ((float, int) if numeric else (str,)):
                raise ValueError("Invalid redaction input")
            obj[key] = None
            changed.append(path)
        # Wildcards must never imply that an already-null sibling was redacted.
        if changed:
            hidden.extend([wildcard] if len(changed) == len(entries) else changed)

    points = data["thesis_points"]
    mask_group([(points, k, "data.thesis_points." + k) for k in points],
               "data.thesis_points.*")
    catalysts = data["catalysts"]
    mask_group([(catalysts, i, f"data.catalysts[{i}]") for i in range(len(catalysts))],
               "data.catalysts[*]")
    for key in ("broker", "rating", "target_price"):
        mask_group([(row, key, f"data.broker_reports[{i}].{key}")
                    for i, row in enumerate(data["broker_reports"])],
                   "data.broker_reports[*]." + key, key == "target_price")
    mask_group([(data, "last_report_note", "data.last_report_note")], "data.last_report_note")
    mask_group([(row, "note", f"data.history[{i}].note")
                for i, row in enumerate(data["history"])], "data.history[*].note")
    return hidden, absent
