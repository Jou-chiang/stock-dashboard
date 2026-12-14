"""Replay the accepted source, or inspect one direct descendant. No signing trust."""
from hashlib import sha1
import price_review as r
from price_review import p, require

PRICE = "fetch_prices"
POOL = "fetch_pool_scores"
WORKFLOWS = {PRICE: 248220495, POOL: 256740934}
SCORE_BASE = "8ffa7944904f2da3d76f1d419f0b2998a5694871"
SCORE_CODE = {
    ".github/workflows/fetch_pool_scores.yml": "fd5d6c201c8d4a864a31d175d8a32df59eb747d271b8e4e3ec23b5b842a67ce5",
    "fetch_pool_scores.py": "6e8e588e0f9819bc7703d80f36d30e5d51d6ec6f597b66381b5ebc1af7e8b847",
    "fetch_tdcc.py": "4ce42168f0ddd4759976b39de98307c2200ede61882437823abd292f058654d1",
    "screener_v2.py": "273339620dad02579fc4288dda65f97c6810b3dc6aa8bdce2424b7f215f7f455",
}


def observe():
    sha = r.api("git/ref/heads/main")["object"]["sha"]
    runs = {k: r.api(f"actions/workflows/{k}.yml/runs?branch=main&per_page=1")["workflow_runs"][0]
            for k in WORKFLOWS}
    return sha, runs


def identity(observation):
    sha, runs = observation
    fields = ("id", "head_sha", "workflow_id", "run_attempt", "conclusion", "status", "updated_at")
    return sha, {k: tuple(v[f] for f in fields) for k, v in runs.items()}


def check_run(name, run, base, expected):
    fields = dict(id=expected, workflow_id=WORKFLOWS[name], run_attempt=1, event="schedule",
                  path=f".github/workflows/{name}.yml", status="completed", conclusion="success",
                  head_branch="main", head_sha=base)
    require(all(run.get(k) == v for k, v in fields.items()) and
            run["repository"]["full_name"] == run["head_repository"]["full_name"] == p.REPO,
            "producer run or attempt mismatch")


def producer(before, after):
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    require(changed and all(k in before and k in after and
            before[k][:2] == after[k][:2] == ("100644", "blob") for k in changed), "tree type")
    if changed == {"prices.json"}:
        return PRICE, changed
    require(changed <= {"pool_scores.json", "history_data.csv", "tdcc_data.json"},
            "unreviewed path")
    return POOL, changed


def check_parent(commit, output, parent):
    require(commit["sha"] == output and [x["sha"] for x in commit["parents"]] == [parent],
            "rollback, merge or broken chain")


def download(sha, name, expected):
    raw = p.get(f"https://raw.githubusercontent.com/{p.REPO}/{sha}/{name}")
    require(p.digest(raw) == expected, "SHA-256 mismatch")
    return raw


def validate(root, old, observation):
    output, runs = observation
    replay = output == old["output"]
    parent = old["base"] if replay else old["output"]
    commit = r.api("git/commits/" + output)
    check_parent(commit, output, parent)
    base = r.api("git/commits/" + parent)
    require(base["sha"] == parent, "base mismatch")
    tree = r.tree(commit)
    name, changed = producer(r.tree(base), tree)
    if replay:
        require(name == PRICE and parent == p.MAIN, "unexpected historical source")
    expected = {PRICE: old["run"], POOL: p.RUNS[POOL]}
    starts = {PRICE: old["base"], POOL: SCORE_BASE}
    if not replay:
        require(runs[name]["id"] > expected[name], "producer replay")
        expected[name] = runs[name]["id"]
        starts[name] = parent
    for key in WORKFLOWS:
        check_run(key, runs[key], starts[key], expected[key])
    require(runs[name]["run_started_at"] <= commit["committer"]["date"] <= runs[name]["updated_at"]
            and commit["committer"]["name"] == "github-actions[bot]", "commit context")
    for path, pin in (r.PRODUCER | SCORE_CODE).items():
        download(parent, path, pin)
    pins = {}
    for path, pin in old["sources"].items():
        if not replay and path in changed:
            raw = p.get(f"https://raw.githubusercontent.com/{p.REPO}/{output}/{path}")
            previous = download(parent, path, pin)
            check_size(path, previous, raw)
        else:
            raw = download(output, path, pin)
        blob = sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
        require(tree[path] == ("100644", "blob", blob), "source tree mismatch")
        pins[path] = p.digest(raw)
        (root / path).write_bytes(raw)
    require(set(pins) == set(p.SOURCES), "incomplete inputs")
    if replay:
        prior = {k: v for k, v in old.items() if k not in ("receipt", "status")}
        require(r.decision(prior, None)[0] == old["receipt"] and old["producer"] == r.PRODUCER,
                "receipt mismatch")
    return dict(base=parent, output=output, workflow=name, run=expected[name], attempt=1,
                changes=sorted(changed), sources=pins, replay=replay, evidence_matched=True,
                trusted_signature=False, automatic_approval=False)


def check_size(path, previous, raw):
    if path == "prices.json":
        r.compare(previous, raw)
    elif path == "history_data.csv":
        import csv
        import io
        from collections import Counter
        def counts(data):
            return Counter(row["code"] for row in csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
        require(not counts(previous) - counts(raw), "daily shrink")
    else:
        a, b = map(p.parse, (previous, raw))
        if path == "tdcc_data.json":
            require(b["last_updated"] >= a["last_updated"] and len(b["data"]) == b["total_stocks"]
                    and all(k in b["data"] and len(b["data"][k]["history"]) >= len(v["history"])
                            for k, v in a["data"].items()), "TDCC loss")
        else:
            codes = {row["code"] for row in b["scores"]}
            require(b["updated"] >= a["updated"] and len(codes) == b["total"] == len(b["scores"])
                    and all(row["code"] in codes for row in a["scores"]), "score loss")
