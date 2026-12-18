"""
fetch_pool_scores.py
每天 17:00 由 GitHub Actions 自動執行。
1. 讀取 history_data.csv
2. 抓今日最新 1 天資料 append 進去（刪最舊一天維持 120 天）
3. 計算 KDJ / MA / 均量 / DIF / 投信連買
4. 輸出 pool_scores.json 供儀表板 B 讀取
"""

import os
import json
import time
import requests
import pandas as pd
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import screener_v2
from screener_v2 import validate_maturity

# ── 設定 ────────────────────────────────────────────────
POOL_FILE    = "pool.json"
HISTORY_FILE = "history_data.csv"
OUTPUT_FILE  = "pool_scores.json"
BACKUP_FILE  = "pool_scores_v1_backup.json"
FINMIND_URL  = "https://api.finmindtrade.com/api/v4/data"
SLEEP_SEC    = 0.8
KEEP_DAYS    = 120   # 從 60 改為 120，讓 EMA 有足夠暖機資料

# ── Token ────────────────────────────────────────────────
TOKEN = os.environ.get("FINMIND_TOKEN", "")
if not TOKEN:
    raise Exception("請設定 FINMIND_TOKEN 環境變數（GitHub Secrets）")

# ── 讀取股票池 ───────────────────────────────────────────
with open(POOL_FILE, "r", encoding="utf-8") as f:
    pool = json.load(f)

pool_map = {s["code"]: s for s in pool}
codes = [s["code"] for s in pool]

# 公開資料來源僅使用股票池及研究清單
extra_codes = []
if os.path.exists("research_theses.json"):
    try:
        with open("research_theses.json", "r", encoding="utf-8") as f:
            theses = json.load(f).get("theses", {})
            for c, t in theses.items():
                c = str(c).strip()
                if c and c not in pool_map and c not in extra_codes:
                    extra_codes.append(c)
                    pool_map[c] = {"code": c, "name": t.get("stock_name", c), "sector": t.get("category", "")}
    except Exception as e:
        print(f"⚠️ 讀取 research_theses.json 失敗: {e}")

print(f"股票池 {len(codes)} 支 + 補充追蹤 {len(extra_codes)} 支，開始更新...")

# ── 讀取歷史資料 ─────────────────────────────────────────
df_hist = pd.read_csv(HISTORY_FILE, dtype=str, encoding="utf-8-sig")
for col in ["open","high","low","close","volume"]:
    df_hist[col] = pd.to_numeric(df_hist[col], errors="coerce")
print(f"歷史資料：{len(df_hist)} 筆，{df_hist['code'].nunique()} 支")

# ── 抓今日資料 ───────────────────────────────────────────
started = datetime.now(ZoneInfo("Asia/Taipei"))
today = started.date().isoformat()
received_close = {}
previous = {}
if os.path.exists(OUTPUT_FILE):
    with open(OUTPUT_FILE, encoding="utf-8") as f:
        for row in json.load(f)["scores"]:
            validate_maturity(row)
            if row["code"] in previous:
                raise ValueError("重複前版代號")
            previous[row["code"]] = row

new_records = []
inst_data_map = {}

for i, code in enumerate(codes + extra_codes):
    info = pool_map.get(code, {})
    print(f"[{i+1}/{len(codes) + len(extra_codes)}] {code} {info.get('name','')}...", end=" ")

    # 若為新加入股票（歷史資料少於 20 筆），則自動抓取 120 日歷史資料進行初始化
    hist_count = len(df_hist[df_hist["code"] == code]) if not df_hist.empty else 0
    if hist_count < 20:
        start_fetch = (datetime.today() - timedelta(days=KEEP_DAYS + 25)).strftime("%Y-%m-%d")
    else:
        start_fetch = (datetime.today() - timedelta(days=5)).strftime("%Y-%m-%d")

    try:
        # B 板選股使用證交所未除權息原始價格 (TaiwanStockPrice)，維持既有排程與指標一致性
        r = requests.get(FINMIND_URL, params={
            "dataset":    "TaiwanStockPrice",
            "data_id":    code,
            "start_date": start_fetch,
            "token":      TOKEN,
        }, timeout=10)
        j = r.json()

        if j.get("status") != 200:
            raise Exception(j.get("msg", "API error"))

        data = j["data"]
        if not data:
            raise Exception("無資料")

        for row in data:
            new_records.append({
                "code":   code,
                "name":   info.get("name", code),
                "sector": info.get("sector", ""),
                "date":   row["date"],
                "open":   float(row["open"]),
                "high":   float(row["max"]),
                "low":    float(row["min"]),
                "close":  float(row["close"]),
                "volume": float(row["Trading_Volume"]) / 1000,
            })
        # Only a newly returned daily bar can establish this batch's price date.
        # The clock restricts eligibility; never label the cached last bar as today.
        latest = max(r["date"] for r in data)
        if started.hour >= 17 and latest == today and sum(r["date"] == latest for r in data) == 1:
            received_close[code] = latest
        print(f"✅", end=" ")

    except Exception as e:
        print(f"❌ {type(e).__name__}", end=" ")

    # 抓法人資料
    try:
        start_inst = (datetime.today() - timedelta(days=30)).strftime("%Y-%m-%d")
        r2 = requests.get(FINMIND_URL, params={
            "dataset":    "TaiwanStockInstitutionalInvestorsBuySell",
            "data_id":    code,
            "start_date": start_inst,
            "token":      TOKEN,
        }, timeout=10)
        j2 = r2.json()
        if j2.get("status") == 200 and j2["data"]:
            inst_data_map[code] = j2["data"]
            sample_names = list(set(r.get("name","") for r in j2["data"]))
            print(f"📊 法人：{sample_names}")
        else:
            print("")
    except Exception as e:
        print(f"⚠️ 法人資料失敗: {type(e).__name__}")

    time.sleep(SLEEP_SEC)

# ── 合併新舊資料 ─────────────────────────────────────────
df_new = pd.DataFrame(new_records)
df_all = pd.concat([df_hist, df_new], ignore_index=True)
df_all = df_all.drop_duplicates(subset=["code", "date"], keep="last")
df_all = df_all.sort_values(["code", "date"])

df_all = df_all.groupby("code").tail(KEEP_DAYS)
numeric = ["open", "high", "low", "close", "volume"]
if (df_all[numeric].isna().any().any() or (df_all[numeric[:-1]] <= 0).any().any()
        or (df_all["volume"] < 0).any() or df_all["date"].isna().any()):
    raise ValueError("行情缺漏，停止覆寫")
df_all.to_csv(HISTORY_FILE, index=False, encoding="utf-8-sig")
print(f"\n✅ history_data.csv 更新完成：{len(df_all)} 筆")

# ── 計算指標 ─────────────────────────────────────────────
def calc_kdj(prices, p=9):
    k, d = 50.0, 50.0
    for i in range(p-1, len(prices)):
        window = prices[i-p+1: i+1]
        hh = max(r["high"] for r in window)
        ll = min(r["low"]  for r in window)
        rsv = 50 if hh == ll else (prices[i]["close"] - ll) / (hh - ll) * 100
        k = k * (2/3) + rsv * (1/3)
        d = d * (2/3) + k * (1/3)
    return round(k, 1), round(d, 1), round(3*k - 2*d, 1)

def calc_ma(closes, n):
    if len(closes) < n:
        return None
    return round(sum(closes[-n:]) / n, 2)

def calc_avg_vol(volumes, n):
    if len(volumes) < n + 1:
        return None
    return round(sum(volumes[-(n+1):-1]) / n, 1)

def calc_dif(closes):
    """用 pandas ewm 計算 DIF = EMA12 - EMA26，120天資料讓 EMA 充分收斂"""
    if len(closes) < 26:
        return None
    s = pd.Series(closes)
    ema12 = s.ewm(span=12, adjust=False).mean()
    ema26 = s.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    return round(float(dif.iloc[-1]), 4)

def filter_inst_rows(inst_rows, keyword):
    return sorted(
        [r for r in inst_rows if keyword in str(r.get("name", ""))],
        key=lambda x: x["date"]
    )

def calc_inst_net_buy_ratio(inst_rows, last_volume_shares):
    rows = filter_inst_rows(inst_rows, "Investment_Trust")
    if not rows:
        rows = filter_inst_rows(inst_rows, "投信")
    if not rows or not last_volume_shares:
        return 0.0
    last = rows[-1]
    net_shares = float(last.get("buy", 0)) - float(last.get("sell", 0))
    if net_shares <= 0:
        return 0.0
    return round((net_shares / last_volume_shares) * 100, 2)

def calc_inst_net_lots(inst_rows, keyword1, keyword2=""):
    rows = filter_inst_rows(inst_rows, keyword1)
    if not rows and keyword2:
        rows = filter_inst_rows(inst_rows, keyword2)
    if not rows:
        return None
    return round(sum(float(r["buy"])-float(r["sell"]) for r in rows if r["date"] == rows[-1]["date"])/1000)

# ── 計算積分並輸出 ────────────────────────────────────────
scores = []

for code in codes:
    subset = df_all[df_all["code"] == code].sort_values("date")
    if len(subset) < 20:
        continue

    rows     = subset.to_dict("records")
    closes   = [r["close"]  for r in rows]
    volumes  = [r["volume"] for r in rows]

    last = rows[-1]
    prev = rows[-2] if len(rows) >= 2 else last

    k, d, j  = calc_kdj(rows)
    ma5      = calc_ma(closes, 5)
    ma20     = calc_ma(closes, 20)
    avg_vol5 = calc_avg_vol(volumes, 5)
    dif      = calc_dif(closes)   # 新增：用 120 天資料算 DIF

    price     = last["close"]
    chg_pct   = round((price - prev["close"]) / prev["close"] * 100, 2) if prev["close"] else 0
    ma_gap    = round(abs(ma5 - ma20) / ma20 * 100, 1) if ma5 and ma20 else 999
    vol_ratio = round(last["volume"] / avg_vol5, 2) if avg_vol5 else None

    inst_rows          = screener_v2.aligned_flows(rows, inst_data_map.get(code, []))
    last_volume_shares = last["volume"] * 1000
    net_buy_ratio      = calc_inst_net_buy_ratio(inst_rows, last_volume_shares)

    # 擴充：三大法人當日淨買超張數 (外資、投信、自營商)
    foreign_lots = calc_inst_net_lots(inst_rows, "Foreign_Investor", "外資")
    trust_lots   = calc_inst_net_lots(inst_rows, "Investment_Trust", "投信")
    dealer_lots  = calc_inst_net_lots([r for r in inst_rows if r["date"] == last["date"]], "Dealer", "自營商")

    v2 = screener_v2.evaluate(rows, inst_rows, previous=previous.get(code),
                              session_date=received_close.get(code))
    buy_days = v2["metrics"]["trust_buy_days"]
    foreign_buy_days = v2["metrics"]["foreign_buy_days"]
    risk_checks = {
        "low_volume": v2["metrics"]["turnover20_wan"] < screener_v2.MIN_TURNOVER_WARN,
        "ma_divergence": ma_gap > 15,
        "blacklisted": v2["excluded"],
    }
    if not inst_rows:
        net_buy_ratio = None
        foreign_lots = trust_lots = dealer_lots = None

    score = v2["score"]

    info = pool_map.get(code, {})

    scores.append({
        "code":             code,
        "name":             info.get("name", code),
        "sector":           info.get("sector", ""),
        "price":            price,
        "chg_pct":          chg_pct,
        "k":                k,
        "d":                d,
        "j":                j,
        "ma5":              ma5,
        "ma20":             ma20,
        "ma_gap":           ma_gap,
        "volume":           round(last["volume"]),
        "avg_vol5":         avg_vol5,
        "vol_ratio":        vol_ratio,
        "buy_days":         buy_days,
        "net_buy_ratio":    net_buy_ratio,
        "foreign_buy_days": foreign_buy_days,
        "foreign_lots":     foreign_lots,
        "trust_lots":       trust_lots,
        "dealer_lots":      dealer_lots,
        "dif":              dif,
        "risk_checks":      risk_checks,
        "score":            score,
        "criteria":         v2["criteria"],
        "strategy":         v2["strategy"],
        "strategies":       v2["strategies"],
        "risk":             v2["risk"],
        "risk_score":       v2["risk_score"],
        "risk_reasons":     v2["risk_reasons"],
        "action":           v2["action"],
        "excluded":         v2["excluded"],
        "exclude_reasons":  v2["exclude_reasons"],
        "metrics":          v2["metrics"],
        "maturity":         v2["maturity"],
        "session_date":     v2["session_date"],
        "score_version":    3,
        "updated":          v2["updated"],
    })
    validate_maturity(scores[-1])

scores.sort(key=lambda x: (-x["score"], x["risk_score"]))

output = {
    "updated": today,
    "total":   len(scores),
    "score_version": 3,
    "price_basis": "unadjusted",
    "scores":  scores,
}

# 修改前先備份舊版（僅作 backup，前台不提供切換）；只備份 V1，避免之後被 V2 覆蓋
if os.path.exists(OUTPUT_FILE) and not os.path.exists(BACKUP_FILE):
    import shutil
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
            if json.load(f).get("score_version", 1) == 1:
                shutil.copyfile(OUTPUT_FILE, BACKUP_FILE)
    except Exception:
        pass

with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
    json.dump(output, f, ensure_ascii=False, allow_nan=False, indent=2)

print(f"✅ pool_scores.json 輸出完成：{len(scores)} 支")
top5 = [s for s in scores if s["score"] >= 5]
top4 = [s for s in scores if 4 <= s["score"] < 5]
top3 = [s for s in scores if 3 <= s["score"] < 4]
excl = [s for s in scores if s["excluded"]]
rev  = [s for s in scores if s["strategy"] == "reversal"]
print(f"   5分：{len(top5)} 支，4分以上：{len(top4)} 支，3分以上：{len(top3)} 支，排除：{len(excl)} 支，低檔反轉觀察：{len(rev)} 支")
