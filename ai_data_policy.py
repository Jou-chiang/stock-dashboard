"""Phase 8: only the three reviewed schemas, with per-path text approval."""
from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APPROVED = {
    "2330": ("safe/2330.json", "70e3c70c7cc762cdb5d4a2507a7b428b3a7589e4a280d6da29b605bc96f5460e"),
    "2303": ("safe/2303.json", "e5940a3ac7748b0a4cbc9168245da060ff7820c360633e5c475ddac27e335372"),
    "6213": ("6213.json", "4141a44e76e84b0943ce3a5dff965dbcbae2aa09da5d72670f39ea7d2313e6bd"),
}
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


def validate(value, template, path):
    """The pinned sample is a closed schema. Only numeric/boolean values and dates vary."""
    if value is None:
        return
    if path in DATES:
        parse_date(value, DATES[path])
        return
    if isinstance(template, dict) and isinstance(value, dict):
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
