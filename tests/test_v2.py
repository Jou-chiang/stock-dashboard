import csv, collections, json, random, sys
import os
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
import screener_v2

# Optionally point at another isolated snapshot of the public pool and bars.
snapshot = sys.argv[1] if __name__=="__main__" and len(sys.argv)==2 else BASE_DIR
with open(os.path.join(snapshot, "pool.json"), encoding="utf-8-sig") as f:
    universe = {r["code"] for r in json.load(f)}
by = collections.defaultdict(list)
with open(os.path.join(snapshot, "history_data.csv"), encoding="utf-8-sig") as f:
    for r in csv.DictReader(f):
        try:
            if r["code"] not in universe:
                continue
            by[r["code"]].append({"date": r["date"], "open": float(r["open"]), "high": float(r["high"]),
                                  "low": float(r["low"]), "close": float(r["close"]), "volume": float(r["volume"])})
        except (KeyError, ValueError) as error:
            raise ValueError("Invalid historical input") from error

def holdout(history, evaluate):
    """Final 20 sessions. No reconstructed flow data. Signal t, enter t+1 open, exit t+5 close."""
    dates = sorted({r["date"] for rows in history.values() for r in rows})[-20:]
    events = collections.defaultdict(list)
    for rows in history.values():
        rows = sorted(rows, key=lambda r:r["date"])
        if len(rows)<80 or [r["date"] for r in rows[-20:]] != dates:
            continue
        for i in range(len(rows)-20, len(rows)-5):
            result = evaluate(rows[:i+1], [])
            if result["strategy"] in ("reversal", "launch", "breakout", "pullback") and rows[i+1]["open"]>0:
                events[result["strategy"]].append(100*(rows[i+5]["close"]/rows[i+1]["open"]-1))
    return events


if __name__ == "__main__":
    import statistics
    for tag, returns in holdout(by, screener_v2.evaluate).items():
        print("Holdout (overlapping stock-days, unadjusted, no fees)", tag, len(returns), statistics.median(returns))

    random.seed(1)
    cnt = collections.Counter(); samples = {}
    for code, rows in by.items():
        rows.sort(key=lambda r: r["date"])
        if len(rows) < 60:
            continue
        inst = []
        for r in rows[-13:]:
            for nm in ("Investment_Trust", "Foreign_Investor"):
                n = random.randint(-300, 600) * 1000
                inst.append({"date": r["date"], "name": nm, "buy": max(n, 0), "sell": max(-n, 0)})
        v = screener_v2.evaluate(rows, inst)
        cnt[v["strategy"]] += 1
        samples.setdefault(v["strategy"], (code, v["score"], v["risk"], v["action"], v["risk_reasons"]))
    print("Synthetic flows only, smoke test:", sum(cnt.values()), dict(cnt))
    for k, s in samples.items():
        print(k, s)
    v = screener_v2.evaluate(rows, [])
    print("no inst ok", v["score"], v["strategy"])
    for code in ("2313",):
        if code in by:
            rows = by[code]; v = screener_v2.evaluate(rows, [])
            print(code, v["score"], v["strategy"], v["metrics"]["dist_ma20"], v["exclude_reasons"])
