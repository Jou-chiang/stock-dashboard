"""Exercise the real CLI twice. Never emit records or upload files."""
import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import export_ai_data as export


def check(ok, message):
    if not ok:
        raise ValueError(message)


def snapshot(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir()}


def verify(pilot):
    folder = ROOT / (".ai_pilot" if pilot else ".ai_export") / "public"
    check(not folder.exists(), "Expected clean output")
    args = [sys.executable, "-B", "export_ai_data.py"]
    if pilot:
        args.append("--pilot")
    today = datetime.now(ZoneInfo("Asia/Taipei")).date().isoformat()
    for attempt in range(2):
        run = subprocess.run(args, cwd=ROOT, capture_output=True)
        check(run.returncode == 0, "Exporter failed")
        files = snapshot(folder)
        if attempt:
            check(files == first, "Non-repeatable export")
        first = files
    codes = set(export.CODES) | (set(export.PILOT) if pilot else set())
    check(len(codes) == (12 if pilot else 3), "Unexpected scope")
    report = json.loads(files.pop("quality.json"))
    check(report == json.loads(run.stdout), "Quality report mismatch")
    check(report["as_of"] == today and report["market_date"] is None, "Invalid reference date")
    check(set(report["stocks"]) == codes, "Manifest scope mismatch")
    check(set(files) == {c + ".json" for c in codes}, "Unexpected files")
    for code in sorted(codes):
        raw = files[code + ".json"]
        doc = json.loads(raw, object_pairs_hook=export.unique)
        q = report["stocks"][code]
        check(doc["code"] == code and q["sha256"] == sha256(raw).hexdigest(), "Digest mismatch")
        check("market_date_unknown" in q["flags"], "Missing freshness warning")
        check(all(q["stale"][k] is None for k in ("A", "daily", "B")), "Untrusted freshness")
        for key in ("A", "daily", "B", "C", "D"):
            check(q["missing"][key] == doc[key]["missing"], "Incorrect missing fields")
        stamps = {
            "A": doc["A"]["updated"] if doc["A"]["data"] else None,
            "daily": doc["daily"]["trading_date"],
            "B": doc["B"]["trading_date"],
            "C": doc["C"]["observation_date"],
            "D": (doc["D"]["data"] or {}).get("verified_at"),
        }
        check(q["observation_dates"] == stamps, "Source timestamp mismatch")
        check(q["daily_count"] == len(doc["daily"]["data"] or []), "Daily count")
        check(q["weekly_count"] == len((doc["C"]["data"] or {}).get("history", [])), "TDCC count")
        d = doc["D"]
        check(d["confirmed_valuation"] is None and d["event_verified"] is None, "Unsafe claim")
        t = d["data"]
        if t:
            check(t["status"] == "draft" and
                  t["consensus_forecast"]["verification_status"] == "unverified", "Research status")
            hidden = [t["last_report_note"], *t["thesis_points"].values(), *t["catalysts"]]
            hidden.extend(r[k] for r in t["broker_reports"] for k in ("broker", "rating", "target_price"))
            hidden.extend(h["note"] for h in t["history"])
            check(all(v is None for v in hidden), "Unredacted content")
            check(not set(d["redacted"]).intersection(d["missing"]), "Redaction overlap")
    print(f"Validated {len(codes)} snapshots twice. Market freshness unknown. No publication.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pilot", action="store_true")
    verify(parser.parse_args().pilot)
