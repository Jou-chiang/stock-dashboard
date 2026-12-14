"""Review a single price-only child of the approved main. No ref writes or publication.

Request a run by ID. After independently establishing provenance, reviewers may
commit an exact {"receipt_sha256": "..."} in price_approval.json on the engine
branch. A receipt binds the entire evidence record, never just the output SHA.
Manual acceptance cannot repair failed checks or establish automatic provenance.
"""
import json
import os
from datetime import datetime
from hashlib import sha1
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

import pilot_release as p
from pilot_release import require

API_TOKEN = os.environ.pop("GITHUB_TOKEN", None)
WORKFLOW = ".github/workflows/fetch_prices.yml"
PRODUCER = {
    WORKFLOW: "4b046487e744fc02b1d98b24972353cede664b165a77c3ebfd780b590b84a90b",
    "fetch_prices.py": "2ff3b8506407d014bebca7528d1d1ffe6aaae20597b04edac5f1e057c0ef8e35",
    "export_sheets_csv.py": "062433463f61f59e69277573cd6897694810411e8bd8778bcdc5f16a305ec370",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def api(path):
    headers = {"Accept": "application/vnd.github+json"}
    if API_TOKEN:
        headers["Authorization"] = "Bearer " + API_TOKEN
    request = Request(f"https://api.github.com/repos/{p.REPO}/{path}", headers=headers)
    with build_opener(NoRedirect).open(request, timeout=25) as response:
        require(response.status == 200, "API unavailable")
        return p.parse(response.read())


def heads():
    refs = p.rev(p.ROOT, "ls-remote", p.URL, "refs/heads/main", p.REF)
    mapping = {name: sha for sha, name in (row.split() for row in refs.splitlines())}
    require(mapping.get(p.REF) == p.PREVIOUS, "baseline moved")
    output = mapping["refs/heads/main"]
    require(re.fullmatch("[a-f0-9]{40}", output) and output != p.MAIN, "no new version")
    return output


def check_run(run, requested):
    expected = dict(id=requested, workflow_id=248220495, path=WORKFLOW, run_attempt=1,
                    head_sha=p.MAIN, head_branch="main", event="schedule",
                    status="completed", conclusion="success")
    require(all(run.get(k) == v for k, v in expected.items())
            and run["repository"]["full_name"] == run["head_repository"]["full_name"] == p.REPO,
            "unapproved producer, attempt or base")


def live(requested, output):
    require(heads() == output, "main changed during review")
    run = api("actions/workflows/fetch_prices.yml/runs?branch=main&per_page=1")["workflow_runs"][0]
    check_run(run, requested)
    pool = api("actions/workflows/fetch_pool_scores.yml/runs?branch=main&per_page=1")["workflow_runs"][0]
    require(pool["id"] == p.RUNS["fetch_pool_scores"] and pool["run_attempt"] == 1
            and pool["status"] == "completed" and pool["conclusion"] == "success",
            "scores approval changed")
    return run


def tree(commit):
    sha = commit["tree"]["sha"]
    result = api("git/trees/" + sha)
    require(result["sha"] == sha and result["truncated"] is False, "incomplete tree")
    return {row["path"]: (row["mode"], row["type"], row["sha"]) for row in result["tree"]}


def check_diff(before, after):
    # Compare root trees including subtree hashes so nested additions cannot hide.
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    require(changed == {"prices.json"} and before["prices.json"][:2] ==
            after["prices.json"][:2] == ("100644", "blob"), "unapproved tree change")


def prices(raw):
    obj = p.parse(raw)
    require(set(obj) == {"updated", "prices"}, "unexpected quote metadata")
    rows = {}
    for row in obj["prices"]:
        code = row["id"]
        require(set(row) == {"id", "price", "reference", "is_realtime"}
                and re.fullmatch("[0-9]{4}", code) and code not in rows
                and type(row["price"]) in (int, float) and row["price"] > 0
                and row["reference"] is None and row["is_realtime"] is True, "quote schema")
        rows[code] = row["price"]
    return datetime.strptime(obj["updated"], "%Y-%m-%d %H:%M"), rows


def compare(old, new):
    start, before = prices(old)
    end, after = prices(new)
    require(start < end and before.keys() == after.keys(), "date regression or coverage change")
    return {k for k in after if after[k] != before[k]}


def collect(root, requested, output):
    run = live(requested, output)
    commit = api("git/commits/" + output)
    require(commit["sha"] == output and [x["sha"] for x in commit["parents"]] == [p.MAIN],
            "not a direct child of approved main")
    stamp = commit["committer"]["date"]
    require(run["run_started_at"] <= stamp <= run["updated_at"]
            and commit["committer"]["name"] == "github-actions[bot]"
            and commit["message"].startswith("auto: prices & sheets CSV "), "producer mismatch")
    parent = api("git/commits/" + p.MAIN)
    require(parent["sha"] == p.MAIN, "base mismatch")
    before, after = tree(parent), tree(commit)
    check_diff(before, after)

    def raw(sha, name):
        return p.get(f"https://raw.githubusercontent.com/{p.REPO}/{sha}/{name}")

    for name, expected in PRODUCER.items():
        require(p.digest(raw(p.MAIN, name)) == expected, "unreviewed producer version")
    old = raw(p.MAIN, "prices.json")
    require(p.digest(old) == p.SOURCES["prices.json"], "unapproved old prices")
    pins = {}
    for name, expected in p.SOURCES.items():
        data = raw(output, name)
        # Bind Raw bytes to Git's blob identity, then record SHA-256 separately.
        blob = sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        require(after[name] == ("100644", "blob", blob), "Raw/tree mismatch")
        pins[name] = p.digest(data)
        if name == "prices.json":
            changes = compare(old, data)
        else:
            require(pins[name] == expected, "non-price input changed")
        (root / name).write_bytes(data)
    review = dict(base=p.MAIN, output=output, run=requested, attempt=1, workflow=248220495,
                  producer=PRODUCER, sources=pins, previous=p.PREVIOUS, previous_sha256=p.REPORT_SHA)
    return review, changes


def decision(review, approval):
    receipt = p.digest(json.dumps(review, sort_keys=True, separators=(",", ":")).encode())
    if approval is None:
        return receipt, "pending_manual_review"
    require(approval == {"receipt_sha256": receipt}, "manual approval mismatch")
    return receipt, "receipt_match_only"


def main(requested):
    engine = p.rev(p.ROOT, "rev-parse", "HEAD")
    require(not p.rev(p.ROOT, "status", "--porcelain", "--untracked-files=no"), "dirty checkout")
    output = heads()
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        review, changes = collect(root, requested, output)
        approval = None
        if p.rev(p.ROOT, "ls-tree", engine, "price_approval.json"):
            approval = p.parse(p.git(p.ROOT, "show", engine + ":price_approval.json"))
        receipt, status = decision(review, approval)
        review.update(receipt=receipt, status=status)
        repo = root / "baseline.git"
        p.git(root, "init", "-q", "--bare", str(repo))
        p.fetch_previous(repo)
        previous = p.read_tree(repo, p.PREVIOUS)
        today = datetime.now(ZoneInfo("Asia/Taipei")).date()
        batch = p.prepare(root, previous, today, engine, review=review)
        report = p.parse(batch["quality"])
        with TemporaryDirectory() as repeat:
            copy = Path(repeat)
            for name in p.SOURCES:
                (copy / name).write_bytes((root / name).read_bytes())
            require(p.prepare(copy, previous, today, engine, review=review) == batch,
                    "non-repeatable candidate")
        changed = set()
        for code in p.CODES:
            old, new = p.parse(previous[code]), p.parse(batch[code])
            require(all(old[key] == new[key] for key in ("B", "daily", "C", "D")),
                    "non-price module drift")
            q = report["stocks"][code]
            require(q["quote_trading_date"] is None and report["market_date"] is None
                    and report["freshness"] == "unknown", "unconfirmed market date")
            require(q["price_updated"] == (new["A"]["updated"] if new["A"]["data"] else None),
                    "price update mismatch")
            if new["A"]["data"] and new["A"]["data"]["price"] != old["A"]["data"]["price"]:
                changed.add(code)
            require(report["stocks"][code]["gate"] == "PARTIAL", "unexpected freshness")
        require(changed == changes.intersection(p.CODES) and changed and
                p.meaning(report) != p.meaning(p.parse(previous["quality"])), "price delta mismatch")
        if requested == 49316037541:
            require(changed == set("2330 2303 2317 2382 6213 1216 7769 2881".split())
                    and len(changes) == 201, "unexpected live regression")
        live(requested, output)
        print("source", output, "receipt", receipt, status)
        print("price changes", len(changes), "pilot", sorted(changed), "quality", report["counts"])
        print("ISOLATED CANDIDATE ONLY - PUBLICATION BLOCKED")


if __name__ == "__main__":
    try:
        main(int(sys.argv[1]))
    except Exception as exc:
        reason = str(exc) if str(exc).startswith("BLOCK ") else "BLOCK " + type(exc).__name__
        if isinstance(exc, p.HTTPError):
            reason += f" HTTP {exc.code}"
        raise SystemExit("::error::" + reason) from None
