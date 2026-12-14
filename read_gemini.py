"""Read one verified release per request. Python 3.10+, standard library only."""
import argparse
from datetime import date, datetime
from zoneinfo import ZoneInfo
import sys
from urllib.error import HTTPError

import pilot_release as p
from pilot_release import require

# Independent trust anchor. Rotate the pair only after out-of-band acceptance.
ACCEPTED = "ff5ed74f5d9d5d86a76d57d26ec598a96c48c036"
QUALITY_SHA = "4886be138cee88b3206f48f1c17a8bca6134213bb3f4d97b8eaf7e88b34439e1"
REF_URL = f"https://api.github.com/repos/{p.REPO}/git/ref/heads/data/gemini-pilot"
MODULES = ("A", "daily", "B", "C", "D")


def resolve(get):
    ref = p.parse(get(REF_URL))
    require(ref["ref"] == p.REF and ref["object"]["type"] == "commit", "unexpected ref")
    sha = ref["object"]["sha"]
    require(sha == ACCEPTED, "HEAD has no accepted quality fingerprint")
    return sha


def load_quality(base, get):
    raw = get(base + "quality.json")
    require(p.digest(raw) == QUALITY_SHA, "untrusted quality")
    report = p.parse(raw)
    require(report["snapshot_type"] == "historical_only" and report["freshness"] == "unknown"
            and report["market_date"] is None, "unsupported freshness policy")
    require(report["counts"] == {"PARTIAL": 12, "PASS": 0, "BLOCK": 0}
            and set(report["stocks"]) == set(p.CODES)
            and report["unsupported"] == {"0050": {"type": "ETF", "reason": "no_approved_source"}},
            "unsupported release scope")
    for q in report["stocks"].values():
        require(q["gate"] == "PARTIAL" and "market_date_unknown" in q["flags"]
                and q["quote_trading_date"] is None and not q["future_dates"]
                and set(q["available"]) <= set(MODULES), "unsafe stock quality")
    return report


def policy(q):
    use = {}
    for key in MODULES:
        if key not in q["available"]:
            use[key] = "missing"
        elif key == "D":
            use[key] = "research_only"
        elif key == "B" and "B_unaligned" in q["flags"]:
            use[key] = "blocked"
        elif q["stale"][key] is True:
            use[key] = "stale_history_only"
        elif (key == "C" and "limited_weekly_history" in q["flags"]) or (
                key == "daily" and "insufficient_history" in q["flags"]):
            use[key] = "limited_history_only"
        else:
            use[key] = "history_only"
    return use


def read(codes, get=p.get, *, today=None):
    today = today or datetime.now(ZoneInfo("Asia/Taipei")).date()
    require(codes and all(isinstance(c, str) and c in (*p.CODES, "0050") for c in codes),
            "outside reviewed universe")
    sha = resolve(get)
    base = f"https://raw.githubusercontent.com/{p.REPO}/{sha}/ai_data/"
    report = load_quality(base, get)
    require(date.fromisoformat(report["as_of"]) <= today, "future quality")
    result = {k: report[k] for k in ("as_of", "snapshot_type", "freshness", "market_date",
                                     "limitations", "source_commit", "unsupported")}
    result.update(executed_on=today.isoformat(), release=sha, quality_url=base + "quality.json", quality_sha256=QUALITY_SHA,
                  realtime_allowed=False, stocks={})
    for code in dict.fromkeys(codes):
        if code in report["unsupported"]:
            continue
        q = report["stocks"][code]
        # Archive flags describe as_of only. Never promote a past assessment.
        stale = dict(q["stale"])
        if report["as_of"] != today.isoformat():
            stale = {k: True if v is True else None for k, v in stale.items()}
        use = policy(dict(q, stale=stale))
        url = base + code + ".json"
        raw = get(url)
        require(p.digest(raw) == q["sha256"], "stock fingerprint mismatch")
        doc = p.parse(raw)
        require(doc["code"] == code and set(doc) == {"code", *MODULES}, "stock identity")
        expected = p.ai.quality(doc, date.fromisoformat(report["as_of"]))
        require(all(q[k] == v for k, v in expected.items()), "quality and stock disagree")
        require(doc["A"]["trading_date"] is None and doc["D"]["confirmed_valuation"] is None,
                "unsupported interpretation")
        now = p.ai.quality(doc, today)
        stale = {k: True if now["stale"][k] or v else v for k, v in stale.items()}
        use = policy(dict(q, stale=stale))
        # Only the consumer view is transformed. Its bytes are not the signed-off Raw bytes.
        if doc["A"]["data"] is not None:
            doc["A"]["data"].pop("is_realtime", None)
        result["stocks"][code] = dict(url=url, quality=q, current_stale=stale, use=use,
                                      modules={k: doc[k] for k in MODULES if use[k] != "blocked"})
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("codes", nargs="+")
    try:
        data = read(parser.parse_args().codes)
    except HTTPError as exc:
        raise SystemExit(f"BLOCK HTTP {exc.code}, retry the whole request later") from None
    except Exception as exc:
        raise SystemExit(str(exc) if str(exc).startswith("BLOCK ") else
                         "BLOCK " + type(exc).__name__) from None
    sys.stdout.buffer.write(p.ai.encode(data))
