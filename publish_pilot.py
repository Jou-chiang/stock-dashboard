"""One price batch only. Default is a disposable rehearsal.

Only an operator with explicit external authorization may select --publish and
confirm the reviewed pair on a terminal. A receipt is never consent. Use a
short-lived credential helper and server-side ref protections. No retry on push
or verification errors: inspect the remote ref before any recovery.
"""
import argparse
from datetime import datetime
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

import price_review as review
from price_review import p, require

RUN = 49316037541
RECEIPT = "b174718cb13b967a11ac8e944e80efe55ba8ee92c5f00c091408b84ec38ffb20"
BRANCH = "refs/heads/prototype/gemini-ai-data-v1"
TZ = ZoneInfo("Asia/Taipei")


def remote_head(ref):
    return p.rev(p.ROOT, "ls-remote", "--exit-code", p.URL, ref).split()[0]


def check_source(engine, output):
    require(remote_head(BRANCH) == engine, "engine moved")
    review.live(RUN, output)
    require(review.heads() == output, "source moved")


def raw_verify(commit, batch):
    downloaded = {}
    for code, expected in sorted(batch.items()):
        url = f"https://raw.githubusercontent.com/{p.REPO}/{commit}/ai_data/{code}.json"
        data = p.get(url)
        require(data == expected and p.digest(data) == p.digest(expected), "Raw mismatch " + code)
        downloaded[code] = data
    p.verify(downloaded, p.digest(batch["quality"]))


def build(root, repo, engine, as_of):
    output = review.heads()
    evidence, changes = review.collect(root, RUN, output)
    receipt, _ = review.decision(evidence, None)
    require(receipt == RECEIPT, "review evidence changed")
    evidence.update(receipt=receipt, status="evidence_matched_only")
    p.fetch_previous(repo)
    previous = p.read_tree(repo, p.PREVIOUS)
    p.verify(previous, p.REPORT_SHA)
    raw_verify(p.PREVIOUS, previous)
    batch = p.prepare(root, previous, as_of, engine, review=evidence)
    report = p.parse(batch["quality"])
    # Release authorization is external and cannot be inferred from a public file.
    del report["publication_allowed"]
    report["limitations"] += " A 更新時間為來源檔時間，無法證明交易日。B、日 K、集保與研究未隨本次股價更新。"
    require(report["snapshot_type"] == "historical_only" and report["freshness"] == "unknown"
            and report["market_date"] is None and report["counts"] ==
            {"PASS": 0, "PARTIAL": 12, "BLOCK": 0}, "snapshot policy")
    changed = set()
    today = datetime.now(TZ).date()
    require(as_of <= today, "future snapshot")
    for code in p.CODES:
        old, new = p.parse(previous[code]), p.parse(batch[code])
        require(all(old[k] == new[k] for k in ("daily", "B", "C", "D")), "module drift")
        a = new["A"]
        q = report["stocks"][code]
        require(q["gate"] == "PARTIAL" and a["updated"] == "2026-12-14 15:01"
                and q["price_updated"] == (a["updated"] if a["data"] else None)
                and q["quote_trading_date"] is None, "quote date conflict")
        current = p.inspect(old, new, today)
        require(all(q[k] == current[k] for k in ("flags", "stale", "gate")), "quality changed")
        if a["data"] and a["data"]["price"] != old["A"]["data"]["price"]:
            changed.add(code)
    require(changed == changes.intersection(p.CODES) ==
            set("1216 2303 2317 2330 2382 2881 6213 7769".split()), "batch mismatch")
    batch["quality"] = p.ai.encode(report)
    p.verify(batch, p.digest(batch["quality"]))
    return output, batch


def candidate(repo, batch, stamp):
    """Stable Git identity and timestamp tied to the frozen engine revision."""
    require(set(batch) == {*p.CODES, "quality"}, "unexpected files")
    rows = []
    for code, raw in sorted(batch.items()):
        blob = p.rev(repo, "hash-object", "-w", "--stdin", raw=raw)
        rows.append(f"100644 blob {blob}\t{code}.json\n")
    folder = p.rev(repo, "mktree", raw="".join(rows).encode())
    tree = p.rev(repo, "mktree", raw=f"040000 tree {folder}\tai_data\n".encode())
    identity = f"Gemini pilot data <noreply@users.noreply.github.com> {int(stamp)} +0000"
    body = (f"tree {tree}\nparent {p.PREVIOUS}\nauthor {identity}\ncommitter {identity}\n\n"
            f"Historical price snapshot from run {RUN}\n\nSource receipt: {RECEIPT}\n")
    commit = p.rev(repo, "hash-object", "-w", "-t", "commit", "--stdin", raw=body.encode())
    require(p.read_tree(repo, commit) == batch, "candidate tree mismatch")
    files = p.rev(repo, "diff", "--name-only", p.PREVIOUS, commit).splitlines()
    require(set(files) == p.FILES, "unexpected diff")
    return commit


def authorize(commit):
    require(not os.getenv("CI") and not os.getenv("GITHUB_ACTIONS") and sys.stdin.isatty(),
            "interactive operator required")
    answer = input("After external approval, enter PUBLISH followed by receipt and commit: ")
    require(answer == f"PUBLISH {RECEIPT} {commit}", "no exact confirmation")


def push_once(repo, commit):
    require(p.rev(repo, "show", "-s", "--format=%P", commit) == p.PREVIOUS,
            "not a single fast-forward")
    require(remote_head(p.REF) == p.PREVIOUS, "remote baseline moved")
    # Check the actual receive-pack advertisement too, including deletion/recreation
    # between ls-remote and push. Git's server then atomically checks that old ID.
    hooks = repo / "guard"
    hooks.mkdir()
    guard = hooks / "pre-push"
    guard.write_text(f"""#!/bin/sh
read -r localref new remote old || exit 1
[ "$new" = "{commit}" ] && [ "$remote" = "{p.REF}" ] && [ "$old" = "{p.PREVIOUS}" ] || exit 1
if read -r extra; then exit 1; fi
exit 0
""")
    guard.chmod(0o700)
    p.git(repo, "-c", f"core.hooksPath={hooks}", "-c", "push.followTags=false",
          "push", "--atomic", p.URL, f"{commit}:{p.REF}")


def deliver(repo, commit, batch, recheck):
    authorize(commit)
    recheck()
    require(p.read_tree(repo, commit) == batch, "candidate changed")
    print("Attempting single update. On any error inspect remote HEAD before recovery.", flush=True)
    push_once(repo, commit)
    require(remote_head(p.REF) == commit, "push outcome uncertain")
    raw_verify(commit, batch)
    require(remote_head(p.REF) == commit, "post-verification conflict")
    print("VERIFIED", commit)


def main(publish):
    engine = p.rev(p.ROOT, "rev-parse", "HEAD")
    require(not p.rev(p.ROOT, "status", "--porcelain"), "dirty checkout")
    stamp = int(p.rev(p.ROOT, "show", "-s", "--format=%ct", engine))
    as_of = datetime.fromtimestamp(stamp, TZ).date()
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "isolated.git"
        p.git(root, "init", "--bare", "-q", str(repo))
        output, batch = build(root, repo, engine, as_of)
        commit = candidate(repo, batch, stamp)
        check_source(engine, output)
        print("source", output, "as_of", as_of, "engine", engine)
        print("parent", p.PREVIOUS, "candidate", commit)
        for code, data in sorted(batch.items()):
            print(code, len(data), p.digest(data))
        if publish:
            deliver(repo, commit, batch, lambda: check_source(engine, output))
        else:
            print("DRY RUN ONLY")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--publish", action="store_true")
    args = cli.parse_args()
    try:
        main(args.publish)
    except Exception as exc:
        reason = str(exc) if str(exc).startswith("BLOCK ") else "BLOCK " + type(exc).__name__
        raise SystemExit(reason) from None
