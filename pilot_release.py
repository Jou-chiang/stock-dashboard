"""Read GitHub, validate a pinned batch and simulate publication in a disposable bare repo.

Approval is a reviewed tuple of main, producer runs and source fingerprints.
Rotate PREVIOUS and REPORT_SHA together only after independent release acceptance.
No remote write mode. Run from a clean prototype checkout with python -B pilot_release.py.
"""
from collections import Counter
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import export_ai_data as ai
from ai_data_policy import DATES, APPROVED, PILOT, ROOT

REPO = "Jou-chiang/stock-dashboard"
URL = f"https://github.com/{REPO}.git"
REF = "refs/heads/data/gemini-pilot"
MAIN = "dfae7c80e377ffb52cc6d4cebb7c84f4d152948f"
RUNS = {"fetch_prices": 48819075621, "fetch_pool_scores": 48917505591}
SOURCES = {
    "prices.json": "56e2bbaaa66eb393f40624c03856b5c4c142c938a48cd51ae27f7ae0817e56fd",
    "pool_scores.json": "b25a4a17ce8e04db1d2c43489b5aace09973ebca6e703e36d58a0c8eee393dc3",
    "history_data.csv": "326d93abdfac59022b6554079186694ebca251da8cf80659059e17aa1f05e9ec",
    "tdcc_data.json": "6901caf0c93566a01fb644f8898c146ef9d38c5aa148cfec679d74c8d4e5497d",
    "research_theses.json": "6381e614c54a40bd464558263ab8c918a15ee09a37f442d0e066a144d518289f",
    "stocks.json": "858a8be72e05731ae21a6ab624111a54c8e6fc5f2f6cf47415072c047fd243cc",
    "pool.json": "090894bbe05addacec1c7f3abed645a70f713839a069bed901a4ab29112eb6b5",
}
PREVIOUS = "a5ecb366f79be422efa08d2c21ef4fffef970d42"
REPORT_SHA = "2288910942a339b4f091359928d9930ddd9f195385b0781e18b151a8f4ce00b8"
CODES = tuple(APPROVED) + tuple(PILOT)
FILES = {f"ai_data/{code}.json" for code in (*CODES, "quality")}
LIMITS = ("歷史快照。A.is_realtime 僅為來源當時標記，無法確認最新交易日。日 K 為未還原價格。"
          "B 日期為比對末筆日 K 推定。集保過期判定以產生當日為準。研究假設未驗證，不作確認估值。缺少資料不得推估。")
PRIVATE = re.compile(r"個人成本|持股成本|持股數量|私人帳|個人資產|帳號|憑證|@|api.key|password|token|secret|cash|quantity|portfolio|account|ghp_|docs.google|sheets.google|private.key|bearer |目標價|研報摘要", re.I)


def require(ok, reason):
    if not ok:
        raise ValueError("BLOCK " + reason)


def digest(raw):
    return sha256(raw).hexdigest()


def parse(raw):
    obj = json.loads(raw, object_pairs_hook=ai.unique)
    ai.encode(obj)  # reject non-finite values
    return obj


def git(root, *args, raw=None):
    return subprocess.run(["git", "-C", root, *args], input=raw, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90).stdout


def rev(root, *args, raw=None):
    return git(root, *args, raw=raw).decode().strip()


class RateLimit(Exception):
    """GitHub primary rate limit with an explicit retry time."""


def get(url):
    service = "GitHub API" if url.startswith("https://api.github.com/") else "GitHub Raw"
    try:
        response = urlopen(Request(url, headers={"User-Agent": "stock-dashboard-pilot"}), timeout=45)
    except HTTPError as exc:
        if (service == "GitHub API" and exc.code in (403, 429)
                and exc.headers.get("X-RateLimit-Remaining") == "0"):
            reset = int(exc.headers.get("X-RateLimit-Reset", "0"))
            if 0 < reset - time.time() <= 3600:
                raise RateLimit(reset) from None
        limit = " rate limited" if exc.headers.get("X-RateLimit-Remaining") == "0" else ""
        raise ValueError(f"BLOCK {service} HTTP {exc.code}{limit}") from None
    with response:
        require(response.status == 200 and response.url == url, "unexpected HTTP response")
        return response.read()


def check_heads():
    refs = rev(ROOT, "ls-remote", URL, "refs/heads/main", REF)
    require(set(refs.splitlines()) == {MAIN + "\trefs/heads/main", PREVIOUS + "\t" + REF},
            "approval update required for main or previous release, restart review")
    for workflow, approved in RUNS.items():
        url = f"https://api.github.com/repos/{REPO}/actions/workflows/{workflow}.yml/runs?branch=main&per_page=1"
        run = parse(get(url))["workflow_runs"][0]
        require(run["id"] == approved and run["run_attempt"] == 1,
                f"producer {workflow} approval update required (new run or attempt)")
        require(run["head_branch"] == "main"
                and run["status"] == "completed" and run["conclusion"] == "success",
                f"producer {workflow} failed or pending")


def sync(root):
    check_heads()
    for name, expected in SOURCES.items():
        raw = get(f"https://raw.githubusercontent.com/{REPO}/{MAIN}/{name}")
        require(digest(raw) == expected, "source mismatch " + name)
        (root / name).write_bytes(raw)


def read_tree(repo, commit):
    entries = rev(repo, "ls-tree", "-r", commit).splitlines()
    require(len(entries) == len(FILES) and all(
        row.startswith("100644 blob ") and row.split("\t")[1] in FILES for row in entries),
        "unexpected release tree")
    return {Path(f).stem: git(repo, "show", commit + ":" + f) for f in FILES}


def verify(batch, expected_sha):
    require(set(batch) == {*CODES, "quality"} and digest(batch["quality"]) == expected_sha,
            "batch scope or quality fingerprint")
    report = parse(batch["quality"])
    require(set(report["stocks"]) == set(CODES) and report["unsupported"] ==
            {"0050": {"type": "ETF", "reason": "no_approved_source"}}, "universe")
    for code, raw in batch.items():
        require(not PRIVATE.search(raw.decode()), "private content")
        if code != "quality":
            require(digest(raw) == report["stocks"][code]["sha256"]
                    and parse(raw)["code"] == code, "stock fingerprint or identity")
    return report


def grade(q):
    require(not q["future_dates"] and not any("_future_" in flag for flag in q["flags"])
            and not {"C_observation_mismatch", "B_unaligned", "daily_after_market_date",
                     "A_price_missing"}.intersection(q["flags"]), "source conflict")
    return "PARTIAL" if q["flags"] or any(v is not False for v in q["stale"].values()) else "PASS"


def inspect(old, doc, today):
    ai.check_progress(old, doc)
    for key, field in (("daily", "trading_date"), ("C", "observation_date")):
        before, after = old[key][field], doc[key][field]
        if before and after:
            fmt = "%Y%m%d" if key == "C" else "%Y-%m-%d"
            require((datetime.strptime(after, fmt) - datetime.strptime(before, fmt)).days <= 14,
                    "history jump")
    for key in "ABCD":
        a, b = old[key]["updated"], doc[key]["updated"]
        if a and b:
            fmt = DATES[key + ".updated"]
            delta = datetime.strptime(b, fmt) - datetime.strptime(a, fmt)
            require(delta.days <= (90 if key == "D" else 14), "update jump")
            if key in "AB" and doc[key]["data"]:
                require(b != a or old[key]["data"] == doc[key]["data"], "undated revision")
    a, k, b, c, d = [doc[key] for key in ("A", "daily", "B", "C", "D")]
    if old["B"]["ma60"] is not None:
        require(b["ma60"] is not None, "MA60 lost")
    if a["data"]:
        require(a["data"]["price"] > 0 and a["updated"], "invalid quote")
    for bar in k["data"] or []:
        require(0 < bar["low"] <= min(bar["open"], bar["close"])
                <= max(bar["open"], bar["close"]) <= bar["high"] and bar["volume"] >= 0,
                "invalid OHLCV")
    r = d["data"]
    require(d["confirmed_valuation"] is None and d["event_verified"] is None, "valuation")
    if r:
        forecast = r["consensus_forecast"]
        require(r["status"] == "draft" and forecast["verification_status"] == "unverified"
                and not r["event_flags"] and r["verified_at"] is None, "research status")
        hidden = [*r["thesis_points"].values(), *r["catalysts"], r["last_report_note"],
                  *(h["note"] for h in r["history"]),
                  *(row[key] for row in r["broker_reports"] for key in ("broker", "rating", "target_price"))]
        require(all(v is None for v in hidden), "unmasked research")
        for group, field in (("broker_reports", "report_date"), ("history", "date"), ("sources", "date")):
            prior_rows = (old["D"]["data"] or {}).get(group, [])
            rows = r.get(group, [])
            require(len(rows) >= len(prior_rows), "research history lost")
            for before, after in zip(prior_rows, rows):
                require(not before[field] or (after[field] or "") >= before[field],
                        "research date regression")
            for row in rows:
                require(not row[field] or row[field] <= today.isoformat(), "future research")
    q = ai.quality(doc, today)
    if "D_forecast_after_file" in q["flags"]:
        require(d == old["D"], "new research date conflict")
    q.update(sha256=digest(ai.encode(doc)), price_updated=a["updated"] if a["data"] else None,
             quote_trading_date=a["trading_date"], last_daily_trade=k["trading_date"],
             score_updated=b["updated"], score_date_basis=b["date_basis"],
             tdcc_observed=c["observation_date"], research_file_updated=d["updated"],
             forecast_as_of=d["forecast_as_of"],
             forecast_verification=r["consensus_forecast"]["verification_status"] if r else None)
    q["gate"] = grade(q)
    return q


def prepare(root, previous, today, engine, *, review=None):
    prior = verify(previous, REPORT_SHA)
    pins = SOURCES if review is None else review["sources"]
    require(set(pins) == set(SOURCES) and all(pins[k] == v for k, v in SOURCES.items()
                                             if k != "prices.json"), "unexpected source scope")
    for name, expected in pins.items():
        require(digest((root / name).read_bytes()) == expected, "staged input changed")
    require(re.fullmatch("[0-9a-f]{40}", engine) and prior["as_of"] <= today.isoformat()
            and prior["market_date"] is None, "version or date regression")
    for name, key, rows in (("pool_scores.json", "total", "scores"),
                            ("tdcc_data.json", "total_stocks", "data")):
        source = parse((root / name).read_bytes())
        require(source[key] == len(source[rows]) > 0, "partial source")
    scores = parse((root / "pool_scores.json").read_bytes())
    require(all(row["updated"] == scores["updated"] for row in scores["scores"]
                if row["code"] in CODES), "partial scores")
    require(not (root / ".ai_pilot").exists(), "use fresh staging")
    ai.export_safe(root, today, pilot=True)
    out = root / ".ai_pilot/public"
    require({f.name for f in out.iterdir()} == {Path(f).name for f in FILES},
            "staging scope")
    batch = {f.stem: f.read_bytes() for f in out.iterdir()}
    report = verify(batch, digest(batch["quality"]))
    require(set(report) == {"as_of", "market_date", "stocks", "unsupported"}
            and report["as_of"] == today.isoformat() and report["market_date"] is None,
            "unexpected quality metadata")
    for doc in ai.build(root, pilot=True):
        code = doc["code"]
        require(ai.encode(doc) == batch[code], "source divergence")
        q = inspect(parse(previous[code]), doc, today)
        expected = dict(ai.quality(doc, today), sha256=digest(batch[code]))
        require(report["stocks"][code] == expected, "quality divergence")
        report["stocks"][code] = q
    counts = Counter(q["gate"] for q in report["stocks"].values())
    report.update(generated_date=today.isoformat(), timezone="Asia/Taipei",
                  source_commit=MAIN, engine_commit=engine, previous_release=PREVIOUS,
                  snapshot_type="historical_only", freshness="unknown", limitations=LIMITS,
                  counts={k: counts[k] for k in ("PASS", "PARTIAL", "BLOCK")})
    if review is not None:
        report.update(source_commit=review["output"], source_review=review,
                      publication_allowed=False)
    batch["quality"] = ai.encode(report)
    verify(batch, digest(batch["quality"]))
    return batch


def meaning(report):
    # Keep stock hashes and semantic transitions, ignore clock and build metadata.
    return {key: report[key] for key in ("market_date", "snapshot_type", "freshness",
                                        "limitations", "unsupported", "counts")} | {
        "stocks": {code: {k: v for k, v in q.items()
                          if k not in ("calendar_age_days", "forecast_age_days")}
                   for code, q in report["stocks"].items()}}


def simulate(repo, root, today, engine, recheck):
    """repo is a disposable local bare mirror. CAS is the only ref write."""
    require(rev(repo, "rev-parse", "--is-bare-repository") == "true"
            and rev(repo, "rev-parse", REF) == PREVIOUS, "previous release unavailable")
    previous = read_tree(repo, PREVIOUS)
    batch = prepare(root, previous, today, engine)
    report = parse(batch["quality"])
    print("dry-run", report["counts"], "quality", digest(batch["quality"]))
    if meaning(report) == meaning(parse(previous["quality"])):
        recheck()
        require(rev(repo, "rev-parse", REF) == PREVIOUS, "concurrent change")
        return PREVIOUS
    entries = []
    for code, raw in sorted(batch.items()):
        blob = rev(repo, "hash-object", "-w", "--stdin", raw=raw)
        entries.append(f"100644 blob {blob}\t{code}.json\n")
    folder = rev(repo, "mktree", raw="".join(entries).encode())
    tree = rev(repo, "mktree", raw=f"040000 tree {folder}\tai_data\n".encode())
    commit = rev(repo, "-c", "user.name=Pilot simulation", "-c",
                 "user.email=noreply@users.noreply.github.com", "commit-tree", tree,
                 "-p", PREVIOUS, "-m", "Validate historical pilot snapshot")
    require(read_tree(repo, commit) == batch, "commit readback")
    recheck()
    git(repo, "update-ref", REF, commit, PREVIOUS)
    return commit


def fetch_previous(repo):
    git(repo, "fetch", "--no-tags", URL, REF + ":" + REF)
    require(rev(repo, "rev-parse", REF) == PREVIOUS, "unexpected previous release")


def main():
    require(not rev(ROOT, "status", "--porcelain", "--untracked-files=no"), "dirty engine")
    engine = rev(ROOT, "rev-parse", "HEAD")
    for name in ("pilot_release.py", "ai_data_policy.py", "export_ai_data.py"):
        require(git(ROOT, "show", engine + ":" + name) == (ROOT / name).read_bytes(),
                "unversioned engine")
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "mirror.git"
        sync(root)
        git(root, "init", "--bare", "-q", str(repo))
        fetch_previous(repo)
        today = datetime.now(ZoneInfo("Asia/Taipei")).date()
        result = simulate(repo, root, today, engine, check_heads)
        print("source", MAIN, "engine", engine, "baseline", PREVIOUS)
        print("NO CHANGE" if result == PREVIOUS else "LOCAL SIMULATION ONLY", result)


if __name__ == "__main__":
    try:
        try:
            main()
        except RateLimit as limit:
            delay = max(1, int(limit.args[0] - time.time()) + 3)
            require(delay <= 30, "API quota exhausted, retry later")
            time.sleep(delay)
            main()
    except Exception as exc:
        # Avoid logging arbitrary upstream values.
        reason = str(exc) if str(exc).startswith("BLOCK ") else "BLOCK " + type(exc).__name__
        if isinstance(exc, subprocess.CalledProcessError):
            reason = f"BLOCK Git {exc.cmd[3]} exit {exc.returncode}"
        print("::error::" + reason)
        raise SystemExit(reason) from None
