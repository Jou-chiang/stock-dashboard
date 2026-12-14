"""Immutable initial record and read-only rotation checks. No persistence API."""
from dataclasses import dataclass
from datetime import date
import read_gemini as reader
import price_review as remote
from read_gemini import p, require


@dataclass(frozen=True)
class Record:
    release: str
    quality: str
    source: str


INITIAL = Record(reader.ACCEPTED, reader.QUALITY_SHA, "77e10bd3567ab3d890677afcfe36a11c0c2c77ab")


def head():
    ref = remote.api("git/ref/heads/data/gemini-pilot")
    require(ref["ref"] == p.REF and ref["object"]["type"] == "commit", "release ref")
    return ref["object"]["sha"]


def readback(record, parent):
    require(head() == record.release, "unaccepted release HEAD")
    commit = remote.api("git/commits/" + record.release)
    require(commit["sha"] == record.release and [c["sha"] for c in commit["parents"]] == [parent],
            "release chain")
    tree = remote.api("git/trees/" + commit["tree"]["sha"] + "?recursive=1")
    require(tree["truncated"] is False and {e["path"] for e in tree["tree"]} == p.FILES | {"ai_data"}
            and all(e["mode"] == ("040000" if e["path"] == "ai_data" else "100644")
                    for e in tree["tree"]), "release scope")
    base = f"https://raw.githubusercontent.com/{p.REPO}/{record.release}/ai_data/"
    batch = {"quality": p.get(base + "quality.json")}
    require(p.digest(batch["quality"]) == record.quality, "release fingerprint")
    batch.update({code: p.get(base + code + ".json") for code in p.CODES})
    check(batch, record.quality, record.source, parent)
    require(head() == record.release, "release changed during download")
    return batch


def check(batch, digest, source, parent):
    report = p.verify(batch, digest)
    require(report["source_commit"] == source and report["previous_release"] == parent
            and report["market_date"] is None and report["snapshot_type"] == "historical_only"
            and report["freshness"] == "unknown" and report["as_of"] == report["generated_date"]
            and report["counts"] == {"PASS": 0, "PARTIAL": 12, "BLOCK": 0}, "release metadata")
    for code in p.CODES:
        doc = p.parse(batch[code])
        require(p.inspect(doc, doc, date.fromisoformat(report["as_of"])) == report["stocks"][code],
                "quality drift")
    return report


def baseline():
    return readback(INITIAL, p.PREVIOUS)


def compare(previous, batch, evidence, current):
    require(current == INITIAL.release, "concurrent release")
    old = check(previous, INITIAL.quality, INITIAL.source, p.PREVIOUS)
    new = check(batch, p.digest(batch["quality"]), evidence["output"], current)
    require(new["as_of"] >= old["as_of"], "assessment rollback")
    changed = []
    for code in p.CODES:
        p.ai.check_progress(p.parse(previous[code]), p.parse(batch[code]))
        if batch[code] != previous[code]:
            changed.append(code)
    require(evidence["evidence_matched"], "insufficient evidence")
    same_source = evidence["output"] == INITIAL.source
    require(same_source == evidence["replay"], "replay mismatch")
    if same_source:
        require(not changed, "same source with changed data")
        if p.meaning(old) == p.meaning(new):
            return "NO CHANGE", []
    else:
        require(evidence["base"] == INITIAL.source, "source chain")
    # Even a matching unsigned new run is never authorized for publication.
    return "NEEDS_APPROVAL", changed


def verify_rotation(candidate, expected):
    """Check an externally accepted successor. Return evidence only, never alter INITIAL."""
    require(candidate.release != INITIAL.release and candidate.quality == p.digest(expected["quality"]),
            "repeated or unbound release")
    previous = baseline_bytes_for_rotation()
    actual = readback(candidate, INITIAL.release)
    require(actual == expected, "remote differs from reviewed candidate")
    prior, new = (p.parse(b["quality"]) for b in (previous, actual))
    require(new["as_of"] >= prior["as_of"] and p.meaning(new) != p.meaning(prior), "stale rotation")
    if candidate.source != INITIAL.source:
        commit = remote.api("git/commits/" + candidate.source)
        require(commit["sha"] == candidate.source and
                [row["sha"] for row in commit["parents"]] == [INITIAL.source],
                "rotation source ancestry")
    else:
        require(all(previous[k] == actual[k] for k in p.CODES), "same source data mutation")
    for code in p.CODES:
        p.ai.check_progress(p.parse(previous[code]), p.parse(actual[code]))
    require(head() == candidate.release, "rotation conflict")
    return {"readback_verified": True, "trust_updated": False}


def baseline_bytes_for_rotation():
    base = f"https://raw.githubusercontent.com/{p.REPO}/{INITIAL.release}/ai_data/"
    previous = {k: p.get(base + k + ".json") for k in ("quality", *p.CODES)}
    check(previous, INITIAL.quality, INITIAL.source, p.PREVIOUS)
    return previous
