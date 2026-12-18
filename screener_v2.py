"""
screener_v2.py  —  Stock Screener V3 · 研究假設（戰情室 B）

架構：硬性淘汰 → 5 分選股分數 → 策略標籤 → 風險分數／證據

純函式，不連網，可用 history_data.csv 離線測試。
rows      : list[dict]，依日期遞增，含 open/high/low/close/volume（volume 單位：張）
inst_rows : FinMind TaiwanStockInstitutionalInvestorsBuySell 原始列（shares）
"""

from datetime import date

# ── 參數（集中放這裡，方便調整）────────────────────────────
MIN_TURNOVER_EXCLUDE = 2_000     # 萬元：20日均成交金額低於此值 → 排除
MIN_TURNOVER_WARN    = 5_000     # 萬元：低於此值 → 流動性偏低（風險加分）
INST_INTENSITY_MIN   = 5.0       # %：投信5日累計買超 / 20日均量
EXT_MID, EXT_HIGH    = 8.0, 15.0 # %：股價距 MA20 乖離
RET20_MAX_FOR_S5     = 20.0      # %：S5 要求 20 日報酬非負且小於此值
RET20_CHASE_WARN     = 25.0      # %：追高警示
BREAKOUT_VOL_RATIO   = 1.5
BREAKOUT_MAX_CHG     = 8.0       # %：當日漲幅超過視為追高
PULLBACK_K_MAX       = 65
COMPRESSION_GAP      = 3.0       # %：MA5/MA20 糾結
NEAR_HIGH_GAP        = 3.0       # %：突破觀察距前高上限（研究假設）


# ── 基礎指標 ───────────────────────────────────────────────
def _ma(vals, n, offset=0):
    end = len(vals) - offset
    if end < n:
        return None
    return sum(vals[end - n:end]) / n


def _kd_series(rows, p=9):
    k, d = 50.0, 50.0
    ks, ds = [], []
    for i in range(p - 1, len(rows)):
        w = rows[i - p + 1:i + 1]
        hh = max(r["high"] for r in w)
        ll = min(r["low"] for r in w)
        rsv = 50 if hh == ll else (rows[i]["close"] - ll) / (hh - ll) * 100
        k = k * (2 / 3) + rsv * (1 / 3)
        d = d * (2 / 3) + k * (1 / 3)
        ks.append(k)
        ds.append(d)
    return ks, ds


def _ema(vals, span):
    a = 2.0 / (span + 1)
    out, e = [], None
    for v in vals:
        e = v if e is None else a * v + (1 - a) * e
        out.append(e)
    return out


def _macd_series(closes):
    e12, e26 = _ema(closes, 12), _ema(closes, 26)
    dif = [a - b for a, b in zip(e12, e26)]
    dea = _ema(dif, 9)
    return dif, dea


def _daily_net_lots(inst_rows, kw1, kw2=""):
    def collect(kw):
        d = {}
        for r in inst_rows:
            if kw in str(r.get("name", "")):
                d[r["date"]] = d.get(r["date"], 0.0) + float(r.get("buy", 0)) - float(r.get("sell", 0))
        return d
    d = collect(kw1) or (collect(kw2) if kw2 else {})
    return [d[k] / 1000.0 for k in sorted(d)]


def _trailing_run(nets, positive=True):
    n = 0
    for v in reversed(nets):
        if (v > 0) if positive else (v < 0):
            n += 1
        else:
            break
    return n


def _prior_buy_run(nets, skip):
    """跳過最後 skip 天之後，再往前連續買超幾天"""
    return _trailing_run(nets[:len(nets) - skip], positive=True) if skip < len(nets) else 0


# ── 主函式 ─────────────────────────────────────────────────
def aligned_flows(rows, inst_rows):
    """Only consecutive observations available on the price date. Never backfill a gap."""
    dates = [r["date"] for r in rows[-10:]]
    valid = [r for r in inst_rows if r.get("date") in dates and r.get("name") and
             all(r.get(k) is not None for k in ("buy", "sell"))]
    for names in (("Investment_Trust", "投信"), ("Foreign_Investor", "外資")):
        seen = {r["date"] for r in valid if any(k in r["name"] for k in names)}
        while dates and not set(dates).issubset(seen):
            dates.pop(0)
    return [r for r in valid if r["date"] in dates] if len(dates) >= 5 else []


# Research hypotheses only. These observations never feed S1–S5 or the vetoes.
HISTORY_LIMIT = 8


# Optional extension of the closed V3 row. Only these paths can hold new strings.
EVIDENCE = {
    "reversal": (["kd_low_cross", "dif_up", "above_ma5"], ["kd_low_cross", "dif_up", "above_ma5", "higher_low"]),
    "launch": (["compression", "kd_up"], ["rebound", "above_ma20", "volume"]),
    "breakout": (["near_high"], ["high20", "surge"], ["held_breakout"]),
    "pullback": (["retest"], ["retest", "reclaimed", "momentum"]),
}
INVALID = {"reversal": "rebound_lost", "launch": "momentum_lost",
           "breakout": "breakout_lost", "pullback": "retest_lost"}


def validate_maturity(row):
    def require(ok):
        if not ok:
            raise ValueError("Invalid B.data.maturity")

    def check_date(stamp):
        require(isinstance(stamp, str) and date.fromisoformat(stamp).isoformat() == stamp)

    if "maturity" not in row and "session_date" not in row:
        return
    require(row.get("score_version") == 3 and "session_date" in row)
    stamp = row.get("updated")
    check_date(stamp)
    require(row["session_date"] in (None, stamp))
    items = row.get("maturity")
    require(isinstance(items, dict) and items.keys() <= EVIDENCE.keys())
    for kind, item in items.items():
        require(isinstance(item, dict) and item.keys() == {"stage", "evidence", "changes"})
        stage, changes = item["stage"], item["changes"]
        require(isinstance(changes, list) and 1 <= len(changes) <= HISTORY_LIMIT)
        prior_date, prior_stage = "", None
        for i, event in enumerate(changes):
            require(isinstance(event, list) and len(event) == 3)
            day, level, reason = event
            check_date(day)
            require(prior_date < day <= stamp and level in (None, "watch", "confirmed", "candidate"))
            # The first entry survives compaction. Its successor may not be adjacent.
            boundary = i == 1 and len(changes) == HISTORY_LIMIT
            if i == 0:
                require(level in ("watch", "confirmed") and reason in ("baseline", "trigger", "gap"))
            elif level is None:
                require(i == len(changes) - 1 and reason == INVALID[kind])
            elif level == "candidate":
                require(reason == "follow_through" and (prior_stage == "confirmed" or boundary))
            elif level == "watch":
                require(reason == "support_lost" and (prior_stage != level or boundary))
            else:
                if reason == "confirmed":
                    require(prior_stage == "watch" or boundary)
                else:
                    require((prior_stage == "candidate" or boundary) and reason in
                            ("price_risk", "veto", "unconfirmed_date", "missing_flows", "weak_flows"))
            prior_date, prior_stage = day, level
        require(stage == prior_stage)
        require(item["evidence"] in (EVIDENCE[kind] if stage else ([],)))
        if stage in ("confirmed", "candidate"):
            require(item["evidence"] != EVIDENCE[kind][0])
        elif stage == "watch" and kind != "reversal":
            require(item["evidence"] == EVIDENCE[kind][0])
        if stage == "candidate":
            checks = row.get("risk_checks") or {}
            criteria = row.get("criteria") or {}
            metrics = row.get("metrics") or {}
            require(row["session_date"] == stamp and row.get("risk") == "low" and row.get("excluded") is False
                    and row.get("exclude_reasons") == [] and row.get("risk_reasons") == []
                    and all(checks.get(k) is False for k in ("blacklisted", "low_volume", "ma_divergence"))
                    and type(criteria.get("s1")) in (int, float) and criteria["s1"] in (.5, 1)
                    and criteria.get("s2") == criteria.get("s5") == 1
                    and type(row.get("vol_ratio")) in (int, float) and row["vol_ratio"] >= 1
                    and type(metrics.get("ma60")) in (int, float) and metrics["ma60"] > 0
                    and "inst_reversal" in metrics and metrics["inst_reversal"] is None)


def _track(rows, previous, signals, block):
    """One timeline per episode. First record + latest transitions, no daily copies."""
    date = rows[-1]["date"]
    prior = previous or {}
    prior_date = prior.get("updated")
    if "maturity" in prior and prior_date > date:
        raise ValueError("Maturity date rollback")
    linked = "maturity" in prior and prior_date in (rows[-2]["date"], date)
    old = prior["maturity"] if linked else {}
    result = {}
    for kind, (watch, confirmed, evidence, invalid) in signals.items():
        prior_log = old.get(kind, {}).get("changes", [])
        # Re-evaluate a same-session correction against the last DIFFERENT bar.
        log = [event for event in prior_log if event[0] < date]
        last = log[-1][1] if log else None
        if not (watch or confirmed):
            if last:
                log.append([date, None, invalid])
            if not log or log[-1][0] < rows[-5]["date"]:
                continue
            stage, evidence = None, []
        else:
            stage = "confirmed" if confirmed else "watch"
            if confirmed and not block and last in ("confirmed", "candidate"):
                stage = "candidate"
            if not last:
                reason = "trigger" if linked else "gap" if "maturity" in prior else "baseline"
                if prior_log and prior_log[0][0] == date:
                    reason = prior_log[0][2]
                log = [[date, stage, reason]]
            elif stage != last:
                reason = ("support_lost" if not confirmed else
                          block if last == "candidate" else
                          "follow_through" if stage == "candidate" else "confirmed")
                log.append([date, stage, reason])
        if len(log) > HISTORY_LIMIT:
            log = log[:1] + log[1-HISTORY_LIMIT:]
        result[kind] = dict(stage=stage, evidence=evidence, changes=log)
    return result


def _breakout(price, prior_high, ratio, ma5, change):
    return bool(prior_high and price > prior_high and ratio >= BREAKOUT_VOL_RATIO
                and price > ma5 and change <= BREAKOUT_MAX_CHG)


def evaluate(rows, inst_rows, *, previous=None, session_date=None):
    if len(rows)<20:
        raise ValueError("未滿 20 筆日 K，停止評分")
    inst_rows = aligned_flows(rows, inst_rows)
    closes = [r["close"] for r in rows]
    vols = [r["volume"] for r in rows]
    last, prev = rows[-1], rows[-2]
    price = last["close"]
    chg_pct = (price - prev["close"]) / prev["close"] * 100 if prev["close"] else 0.0

    ma5, ma20, ma60 = _ma(closes, 5), _ma(closes, 20), _ma(closes, 60)
    ma20_5ago = _ma(closes, 20, offset=5)
    ma20_up = ma20 is not None and ma20_5ago is not None and ma20 >= ma20_5ago

    ks, ds = _kd_series(rows)
    k, d = ks[-1], ds[-1]
    dif_s, dea_s = _macd_series(closes) if len(closes) >= 26 else ([None], [None])
    dif, dea = dif_s[-1], dea_s[-1]
    dif_prev = dif_s[-2] if len(dif_s) >= 2 else None

    avg_vol5 = _ma(vols[:-1], 5)
    vol_ratio = last["volume"] / avg_vol5 if avg_vol5 else 0.0
    avg_vol20 = _ma(vols, 20) or 0.0
    turnover20 = (_ma([c * v for c, v in zip(closes, vols)], 20) or 0.0) * 1000 / 10_000  # 萬元

    dist_ma20 = (price / ma20 - 1) * 100 if ma20 else 0.0
    ret20 = (price / closes[-21] - 1) * 100 if len(closes) >= 21 else None
    high20_prev = max(closes[-21:-1]) if len(closes) >= 21 else None

    rng = last["high"] - last["low"]
    upper_shadow = (last["high"] - max(last["open"], price)) / rng if rng > 0 else 0.0
    bad_candle = vol_ratio >= 2.0 and upper_shadow >= 0.5

    # 法人
    trust = _daily_net_lots(inst_rows, "Investment_Trust", "投信")
    foreign = _daily_net_lots(inst_rows, "Foreign_Investor", "外資")
    trust_buy_days = _trailing_run(trust, True)
    foreign_buy_days = _trailing_run(foreign, True)
    trust5 = sum(trust[-5:])
    trust_intensity = trust5 / avg_vol20 * 100 if avg_vol20 else 0.0
    trust3, foreign3 = sum(trust[-3:]), sum(foreign[-3:])

    # V3 hypotheses. Eligibility is independent of buying streaks and score.
    incomplete = not ma60 or not avg_vol5 or not price
    bear = bool(not incomplete and dif < 0 and
                ((ma20 < ma60 and price < ma20) or price < ma60 * .95))
    low_liq = turnover20 < MIN_TURNOVER_EXCLUDE
    exclude_reasons = []
    if incomplete:
        exclude_reasons.append("行情或均量不足")
    if bear:
        exclude_reasons.append("空頭趨勢：跌破月線/季線且DIF<0")
    if low_liq and not incomplete:
        exclude_reasons.append(f"流動性不足：20日均成交金額 {turnover20:.0f} 萬 < {MIN_TURNOVER_EXCLUDE} 萬")

    # S1 one institutional factor, S2 liquidity, S3 trend, S4 momentum, S5 risk.
    strong = trust_buy_days >= 3 and trust_intensity >= INST_INTENSITY_MIN
    s1 = 1.0 if strong and foreign3 > 0 else .5 if strong or (trust3 > 0 and foreign3 > 0) else 0.
    s2 = 0. if low_liq else .5 if turnover20 < MIN_TURNOVER_WARN else 1.
    s3 = 0.
    if ma60 and ma20 > ma60 and price >= ma60:
        s3 = 1. if price > ma20 and ma20_up else .5

    # A cross can precede DIF improvement and volume confirmation by up to four sessions.
    cross = any(ks[i-1] <= ds[i-1] and ds[i] < ks[i] < 30
                for i in range(max(1, len(ks)-5), len(ks)))
    rebound = bool(not incomplete and cross and k > d and dif > dif_prev and price > ma5)
    breakout = _breakout(price, high20_prev, vol_ratio, ma5, chg_pct)
    retest = bool(ma60 and any(closes[-1-i] <= _ma(closes, 20, i) for i in range(1, 6)))
    pullback = bool(retest and price > ma20 > ma60 and ma20_up and k < PULLBACK_K_MAX
                    and (k > d or dif > dea))
    start = rebound and price > ma20 and vol_ratio >= 1
    launch = bool(start and not breakout and not pullback)
    s4 = float(breakout or pullback or launch)
    downside = bool(ma20 and (price < ma20 or (ret20 is not None and ret20 < 0)))
    chase = dist_ma20 > EXT_MID or (ret20 is not None and ret20 >= RET20_MAX_FOR_S5) or bad_candle
    s5 = float(not (incomplete or downside or chase))
    score = s1 + s2 + s3 + s4 + s5

    # 均線蓄勢（策略標籤用）
    ma_gap = abs(ma5 - ma20) / ma20 * 100 if (ma5 and ma20) else 999.0
    compression = bool(ma5 and ma20 and ma_gap <= COMPRESSION_GAP and price > ma5
                       and ma5 >= ma20 and ma20_up)

    # 低檔反轉觀察（Reversal Watch）：不進主選股池，另列
    bottom = rebound and not low_liq and min(closes[-5:]) <= ma20
    reversal_watch = bool(bottom and not launch and not breakout and not pullback)
    risk_pts, risk_reasons = 0, []
    if not inst_rows:
        risk_pts += 2
        risk_reasons.append("法人未對齊，籌碼不計分")
    if downside:
        risk_pts += 3 if dist_ma20 < -EXT_MID or (ret20 is not None and ret20 <= -RET20_MAX_FOR_S5) else 2
        risk_reasons.append("下行風險")
    # 同類警示只計一次，保留所有可追溯的原因。
    if chase and not downside:
        risk_pts += 2
    if ret20 is not None and RET20_MAX_FOR_S5 <= ret20 <= RET20_CHASE_WARN:
        risk_reasons.append("漲幅擴大")
    if dist_ma20 > EXT_HIGH:
        risk_reasons.append(f"高乖離：距MA20 +{dist_ma20:.1f}%（等回測，勿追）")
    elif dist_ma20 > EXT_MID:
        risk_reasons.append(f"乖離偏高：距MA20 +{dist_ma20:.1f}%")
    if ret20 is not None and ret20 > RET20_CHASE_WARN:
        risk_reasons.append(f"20日漲幅 +{ret20:.0f}%，追價風險")
    if bad_candle:
        risk_reasons.append("爆量長上影")
    if not low_liq and turnover20 < MIN_TURNOVER_WARN:
        risk_pts += 1; risk_reasons.append(f"流動性偏低：均成交金額 {turnover20:.0f} 萬")

    # 法人反轉
    t_sell_run = _trailing_run(trust, False)
    prior_run = _prior_buy_run(trust, t_sell_run) if t_sell_run else 0
    inst_reversal = None
    if t_sell_run >= 3 and foreign3 < 0 and ma20 and price < ma20:
        inst_reversal = "strong"
        risk_pts += 3; risk_reasons.append("🔴 法人轉弱警報：投信連賣3日＋外資同步賣＋跌破MA20")
    elif prior_run >= 5 and t_sell_run >= 2:
        inst_reversal = "warn"
        risk_pts += 2; risk_reasons.append(f"🟠 投信連買{prior_run}日後連賣{t_sell_run}日")
    elif prior_run >= 5 and t_sell_run == 1:
        inst_reversal = "notice"
        risk_pts += 1; risk_reasons.append(f"🟡 投信連買{prior_run}日後今日轉賣")

    if exclude_reasons or reversal_watch:
        risk_pts = max(3, risk_pts)
    risk = "high" if risk_pts >= 3 else "mid" if risk_pts == 2 else "low"

    # ── 第三層：策略標籤 ─────────────────────────────────
    excluded = bool(exclude_reasons)
    tags = []
    if not excluded:
        if breakout:
            tags.append("breakout")
        if launch:
            tags.append("launch")
        if pullback:
            tags.append("pullback")
        if compression:
            tags.append("compression")
        if strong:
            tags.append("accumulation")
    if reversal_watch:
        strategy = "reversal"
    elif excluded:
        strategy = "excluded"
    else:
        strategy = tags[0] if tags else "watch"
    if inst_reversal in ("warn", "strong"):
        tags.append("weakening")

    if reversal_watch:
        action = "低檔轉強觀察，尚未確認"
    elif excluded:
        action = "不進主選股池：" + "；".join(exclude_reasons)
    elif inst_reversal in ("warn", "strong"):
        action = "法人轉弱，需複查"
    else:
        action = "技術條件成立" if s4 else "觀察"
    final_score = 0.0 if excluded else score

    # Four overlapping setups. "launch" as a primary tag retains the V3 tie-break.
    # A second confirmed close, fresh daily bar and positive aligned flows are
    # necessary for a candidate. Never infer a trading date from the run clock.
    if session_date != last["date"]:
        session_date = None
    if excluded or risk == "high":
        block = "veto"
    elif not session_date:
        block = "unconfirmed_date"
    elif min(len(trust), len(foreign)) < 5:
        block = "missing_flows"
    elif not s1 or inst_reversal or min(trust3, foreign3) <= 0:
        block = "weak_flows"
    elif (not s5 or risk != "low" or s2 < 1 or ma_gap > 15
          or vol_ratio < 1 or min(vols[-6:]) <= 0):
        block = "price_risk"
    else:
        block = None

    rising_low = min(closes[-3:]) > min(closes[-6:-3])
    near_high = bool(ma60 and high20_prev and price > ma20 and
                     price >= high20_prev * (1 - NEAR_HIGH_GAP/100))
    # A breakout can be confirmed by holding the original resistance next day.
    held = False
    if ma60:
        old_high = max(closes[-22:-2])
        old_vol = _ma(vols, 5, 2)
        held = bool(old_vol and price >= old_high and price > ma5 and
                    _breakout(closes[-2], old_high, vols[-2]/old_vol, _ma(closes, 5, 1),
                              (closes[-2]-closes[-3])/closes[-3]*100))
    testing = bool(ma60 and ma20 > ma60 and ma20_up and price >= ma60
                   and (retest or price <= ma20))
    signals = {
        "reversal": (bottom, bottom and rising_low and price > ma20,
                     ["kd_low_cross", "dif_up", "above_ma5"] + (["higher_low"] if rising_low else []),
                     "rebound_lost"),
        "launch": (bool(ma60 and compression and k > d), start,
                   ["rebound", "above_ma20", "volume"] if start else ["compression", "kd_up"],
                   "momentum_lost"),
        "breakout": (near_high, bool(ma60 and (breakout or held)),
                     ["high20", "surge"] if breakout else ["held_breakout"] if held else ["near_high"],
                     "breakout_lost"),
        "pullback": (testing, pullback, ["retest", "reclaimed", "momentum"] if pullback else ["retest"],
                     "retest_lost"),
    }
    maturity = _track(rows, previous, signals, block)

    r2 = lambda v: None if v is None else round(v, 2)
    return {
        "updated": last["date"],
        "maturity": maturity,
        "session_date": session_date,
        "score": final_score,
        "score_raw": score,
        "strategy": strategy,
        "strategies": tags,
        "risk": risk,
        "risk_score": risk_pts,
        "risk_reasons": risk_reasons,
        "action": action,
        "excluded": excluded,
        "exclude_reasons": exclude_reasons,
        "criteria": {"s1": s1 if inst_rows else None, "s2": s2, "s3": s3, "s4": s4, "s5": s5},
        "metrics": {
            "trust_buy_days": trust_buy_days if inst_rows else None,
            "foreign_buy_days": foreign_buy_days if inst_rows else None,
            "trust5_lots": round(trust5) if inst_rows else None,
            "trust_intensity": round(trust_intensity, 2) if inst_rows else None,
            "turnover20_wan": round(turnover20),
            "dist_ma20": round(dist_ma20, 1),
            "ret20": round(ret20, 1) if ret20 is not None else None,
            "ma60": r2(ma60),
            "dea": r2(dea),
            "breakout": breakout,
            "pullback": pullback,
            "inst_reversal": inst_reversal,
        },
    }
