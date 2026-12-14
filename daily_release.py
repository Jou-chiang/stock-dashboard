"""After-close shadow mode. Only GET requests and temporary local files."""
import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import market_dates as dates
import release_state as state
import source_evidence as source
from release_state import p, require


def reader_get(url):
    if url == state.reader.REF_URL:
        return p.ai.encode(state.remote.api("git/ref/heads/data/gemini-pilot"))
    return p.get(url)


def reader_check():
    view = state.reader.read(["2330", "2382", "7769", "0050"], get=reader_get)
    require(view["release"] == state.INITIAL.release and view["realtime_allowed"] is False
            and set(view["stocks"]) == {"2330", "2382", "7769"} and "0050" in view["unsupported"]
            and view["stocks"]["2382"]["quality"]["weekly_count"] == 26
            and view["stocks"]["2330"]["use"]["D"] == "research_only"
            and view["stocks"]["7769"]["quality"]["available"] == ["A"], "reader contract")
    for item in view["stocks"].values():
        require("is_realtime" not in item["modules"]["A"]["data"], "realtime leak")
        if view["executed_on"] != view["as_of"]:
            require(False not in item["current_stale"].values(), "old freshness")
    print("reader verified", view["release"], view["as_of"], view["executed_on"])


def generate(root, previous, evidence, today):
    old = p.parse(previous["quality"])
    for k in p.SOURCES:
        require(p.digest((root / k).read_bytes()) == evidence["sources"][k], "input modified")
    p.ai.export_safe(root, today, pilot=True)
    out = root / ".ai_pilot/public"
    batch = {k: (out / (k + ".json")).read_bytes() for k in ("quality", *p.CODES)}
    report = p.verify(batch, p.digest(batch["quality"]))
    for doc in p.ai.build(root, pilot=True):
        code = doc["code"]
        require(p.ai.encode(doc) == batch[code], "source divergence")
        report["stocks"][code] = p.inspect(p.parse(previous[code]), doc, today)
    report.update(generated_date=today.isoformat(), timezone="Asia/Taipei",
                  engine_commit=p.rev(p.ROOT, "rev-parse", "HEAD"),
                  source_commit=evidence["output"], previous_release=state.INITIAL.release,
                  source_review=evidence, snapshot_type="historical_only", freshness="unknown",
                  limitations=old["limitations"], publication_allowed=False,
                  counts={key: sum(q["gate"] == key for q in report["stocks"].values())
                          for key in ("PASS", "PARTIAL", "BLOCK")})
    batch["quality"] = p.ai.encode(report)
    return batch


def shadow():
    today = datetime.now(dates.TZ).date()
    previous = state.baseline()
    old = p.parse(previous["quality"])
    observation = source.observe()
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        evidence = source.validate(root, old["source_review"], observation)
        batch = generate(root, previous, evidence, today)
    probes = {venue: dates.probe(venue) for venue in dates.ENDPOINTS}
    # Current prices.json has no trade timestamp. A reachable API alone cannot upgrade it.
    for venue in probes:
        result = dates.verify(venue, datetime.now(dates.TZ))
        require(result["trading_date"] is None and result["freshness"] == "unknown",
                "unearned market date")
    # Recheck stable identity and execution status, not volatile API metadata.
    require(source.identity(source.observe()) == source.identity(observation), "upstream changed")
    decision, changes = state.compare(previous, batch, evidence, state.head())
    report = p.parse(batch["quality"])
    return dict(decision=decision, publication_allowed=False, baseline=state.INITIAL.release,
                assessed=old["as_of"], executed=today.isoformat(), source=evidence["output"],
                run=evidence["run"], replay=evidence["replay"], trusted_signature=False,
                candidate_quality=p.digest(batch["quality"]), counts=report["counts"],
                changed_stocks=changes, quality_changes=[k for k in p.CODES if
                    old["stocks"][k]["flags"] != report["stocks"][k]["flags"]],
                market_date=report["market_date"], freshness=report["freshness"], probes=probes,
                reason="accepted replay; no semantic change" if decision == "NO CHANGE"
                else "manual review required; automatic trust blocked")


if __name__ == "__main__":
    try:
        result = shadow()
    except Exception as exc:
        reason = str(exc) if str(exc).startswith("BLOCK ") else "BLOCK " + type(exc).__name__
        raise SystemExit("::error::" + reason) from None
    print("::notice::" + json.dumps(result, sort_keys=True))
    print(result["decision"])
