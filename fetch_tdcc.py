"""
fetch_tdcc.py
從臺灣集中保管結算所 (TDCC) 官方網站 (https://www.tdcc.com.tw/portal/zh/smWeb/qryStock)
自動抓取股票池中所有標的前 30 週「集保戶股權分散表」歷史走勢資料，
解析大戶 (>=1000張) 與散戶 (<50張) 持股數據與人數，輸出至 tdcc_data.json 供 Dashboard C 使用。
"""

import os
import json
import re
import urllib.request
import urllib.parse
import http.cookiejar
from html import unescape
import time
import tempfile
from collections import Counter
from datetime import datetime
from http.client import HTTPException
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
POOL_FILE = os.path.join(BASE_DIR, "pool.json")
OUTPUT_FILE = os.path.join(BASE_DIR, "tdcc_data.json")

TDCC_URL = "https://www.tdcc.com.tw/portal/zh/smWeb/qryStock"

NETWORK_ERRORS = (OSError, HTTPException, UnicodeError)


def get_available_dates():
    headers = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)'}
    req = urllib.request.Request(TDCC_URL, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            html = resp.read().decode('utf-8')
            dates = re.findall(r'option\s+value=[\"\']?(20\d{6})[\"\']?', html)
            if dates:
                return sorted(list(set(dates)), reverse=True)
    except NETWORK_ERRORS as e:
        print(f"TDCC 日期選單失敗 {type(e).__name__}")
    return []


def parse_week(html, code, day):
    """Do not assign a requested date or code to an unidentified response."""
    # Flattening a dropdown gives "資料日期 <newest> ..." even for a historical query.
    # Only the result can attest the date. Never use a menu option as evidence.
    result = re.sub(r'<(select|script|style)\b[^>]*>.*?</\1\s*>', ' | ', html, flags=re.I | re.S)
    text = unescape(re.sub(r'<[^>]+>', ' ', result))
    date = re.search(r'資料日期\s*[:：]?\s*(?:民國)?(20\d\d|1\d\d)[年/-]?(\d\d)[月/-]?(\d\d)(?!\d)', text)
    symbol = re.search(r'(?:證券|股票)代號\s*[:：]?\s*([0-9]{4}[A-Za-z0-9]*)', text)
    if not date:
        raise ValueError("觀測日缺失")
    year = date[1] if len(date[1]) == 4 else str(int(date[1]) + 1911)
    if year + date[2] + date[3] != day:
        raise ValueError("觀測日不符")
    if not symbol or symbol[1] != code:
        raise ValueError("證券代號缺失或不符")

    rows = re.findall(
        r'<tr[^>]*>\s*<td[^>]*>\s*(\d+)\s*</td>\s*<td[^>]*>(?:(?!</td>).)*</td>\s*'
        r'<td[^>]*>\s*([\d,]+)\s*</td>\s*<td[^>]*>\s*([\d,]+)\s*</td>\s*'
        r'<td[^>]*>\s*(\d+(?:\.\d+)?)\s*%?\s*</td>', result, re.I | re.S)
    tiers = {}
    for level, people, shares, pct in rows:
        level = int(level)
        if level in tiers or not 0 <= float(pct) <= 100:
            raise ValueError("級距重複或比例異常")
        tiers[level] = int(people.replace(',', '')), int(shares.replace(',', '')), float(pct)
    retail, large = range(1, 9), range(12, 16)
    if not all(i in tiers for i in (*retail, *large)):
        raise ValueError("級距缺漏")
    people, shares, pct = tiers[15]
    return {
        'date': day,
        'over1000_people': people,
        'over1000_pct': pct,
        'over1000_shares': shares,
        'over400_pct': round(sum(tiers[i][2] for i in large), 2),
        'retail_people': sum(tiers[i][0] for i in retail),
        'retail_pct': round(sum(tiers[i][2] for i in retail), 2)
    }


def fetch_dates(code, dates, found, failures):
    """Use one TDCC session per attempt. Re-open after a failed response."""
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)',
        'Content-Type': 'application/x-www-form-urlencoded',
        'Referer': TDCC_URL
    }

    req1 = urllib.request.Request(TDCC_URL, headers={'User-Agent': headers['User-Agent']})
    with opener.open(req1, timeout=15) as resp:
        html1 = resp.read().decode('utf-8')

    token_m = re.search(r'name=\"SYNCHRONIZER_TOKEN\"\s+value=\"([^\"]+)\"', html1)
    uri_m = re.search(r'name=\"SYNCHRONIZER_URI\"\s+value=\"([^\"]+)\"', html1)
    token = token_m.group(1) if token_m else ''
    uri = uri_m.group(1) if uri_m else ''

    for d in dates:
        form_data = {
            'SYNCHRONIZER_TOKEN': token,
            'SYNCHRONIZER_URI': uri,
            'method': 'submit',
            'scaDate': d,
            'sqlMethod': 'StockNo',
            'stockNo': code,
            'stockName': ''
        }
        req = urllib.request.Request(
            TDCC_URL,
            data=urllib.parse.urlencode(form_data).encode('utf-8'),
            headers=headers
        )
        try:
            with opener.open(req, timeout=15) as resp:
                resp_html = resp.read().decode('utf-8')
            tm = re.search(r'name="SYNCHRONIZER_TOKEN"\s+value="([^"]+)"', resp_html)
            if tm:
                token = tm.group(1)
        except NETWORK_ERRORS as exc:
            failures[d] = type(exc).__name__ + (f' {exc.code}' if hasattr(exc, 'code') else '')
            # An interrupted response can invalidate the session token.
            return
        try:
            found[d] = parse_week(resp_html, code, d)
            failures.pop(d, None)
        except ValueError as exc:
            failures[d] = str(exc)


def fetch_stock_tdcc_history(code, dates, prior=(), diagnostics=None):
    """Reuse only the same stock's exact dates in the current official window."""
    found = {r['date']: dict(r) for r in prior if r['date'] in dates}
    failures = diagnostics if diagnostics is not None else {}
    # Do not request 29 old weeks for a symbol with no data at the latest date.
    batches = [dates] if prior else [dates[:1], dates[1:]]
    for batch in batches:
        for attempt in range(3):
            pending = [d for d in batch if d not in found]
            if not pending:
                break
            if attempt:
                time.sleep(2 ** (attempt - 1))
            try:
                fetch_dates(code, pending, found, failures)
            except NETWORK_ERRORS as exc:
                failures[pending[0]] = type(exc).__name__
        if dates and dates[0] not in found:
            break
    if failures:
        print(f"TDCC {code} 未取得 " + ', '.join(f"{d} {why}" for d, why in failures.items()))
    history = [found[d] for d in reversed(dates) if d in found]
    # Recompute changes across freshly filled gaps and the rolling boundary.
    for i in range(len(history)):
        cur = history[i]
        prv = history[i-1] if i > 0 else cur
        cur['over1000_pct_chg'] = round(cur['over1000_pct'] - prv['over1000_pct'], 2)
        cur['over1000_people_chg'] = cur['over1000_people'] - prv['over1000_people']
        cur['retail_pct_chg'] = round(cur['retail_pct'] - prv['retail_pct'], 2)
        cur['over400_pct_chg'] = round(cur['over400_pct'] - prv['over400_pct'], 2)

    return code, history


def window_errors(previous, incoming, target_dates, target_codes):
    """Report guard failures without dropping the previous snapshot."""
    if not target_dates or target_dates != sorted(set(target_dates), reverse=True):
        yield "日期清單錯序或重複"
        return
    if target_dates[0] < previous["last_updated"]:
        yield "日期倒退"
    if not incoming:
        yield "未取得任何資料"
    old = previous["data"]
    required = set(old).intersection(target_codes)
    for code in sorted(required.difference(incoming)):
        yield f"{code} 缺檔"
    new_dates = {d for d in target_dates if d > previous["last_updated"]}
    for code, entry in incoming.items():
        history = entry["history"]
        dates = [r["date"] for r in history]
        prior = old.get(code, {}).get("history", [])
        if not dates or dates != sorted(set(dates)) or entry["latest"] != history[-1]:
            yield f"{code} 歷史順序或最新列異常"
            continue
        if dates[-1] != target_dates[0] or not set(dates).issubset(target_dates):
            yield f"{code} 錯期 {dates[-1]}，應為 {target_dates[0]}"
        if len(history) < len(prior):
            yield f"{code} 歷史縮減 {len(prior)}→{len(history)}"
        required_dates = {r["date"] for r in prior if r["date"] >= target_dates[-1]}
        if prior:
            required_dates.update(new_dates)
        missing = required_dates.difference(dates)
        if missing:
            yield f"{code} 缺週 {','.join(sorted(missing))}"


def intact_window(previous, incoming, target_dates, target_codes):
    return not any(window_errors(previous, incoming, target_dates, target_codes))


def save_snapshot(data):
    temp = tempfile.NamedTemporaryFile(
        mode='w', encoding='utf-8', dir=os.path.dirname(OUTPUT_FILE), delete=False)
    try:
        with temp:
            json.dump(data, temp, ensure_ascii=False, indent=2, allow_nan=False)
        os.replace(temp.name, OUTPUT_FILE)
    finally:
        if os.path.exists(temp.name):
            os.unlink(temp.name)


def fetch_tdcc():
    print("開始從 TDCC 官方網站獲取歷史週集保戶股權分散表...")
    avail_dates = []
    for attempt in range(3):
        if attempt:
            time.sleep(2 ** (attempt - 1))
        avail_dates = get_available_dates()
        if avail_dates:
            break
    target_dates = avail_dates[:30]
    if not target_dates:
        print("::warning::TDCC 無法取得日期列表，保留前版")
        return
    try:
        today = datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y%m%d")
        for day in target_dates:
            if day > today or datetime.strptime(day, "%Y%m%d").strftime("%Y%m%d") != day:
                raise ValueError
    except ValueError:
        print("::warning::TDCC 官方日期超前或格式錯誤，保留前版")
        return

    previous = {"last_updated": "", "data": {}}
    if os.path.exists(OUTPUT_FILE):
        with open(OUTPUT_FILE, encoding="utf-8") as f:
            previous = json.load(f)
    if (target_dates != sorted(set(target_dates), reverse=True)
            or target_dates[0] < previous["last_updated"]):
        print("::warning::TDCC 官方日期異常或倒退，保留前版")
        return
    with open(POOL_FILE, encoding='utf-8') as f:
        target_codes = [s["code"] for s in json.load(f)]
    if (not target_codes or len(set(target_codes)) != len(target_codes)
            or not all(re.fullmatch(r"[0-9]{4}", c) for c in target_codes)):
        raise ValueError("股票池為空、代號重複或格式錯誤")

    print(f"TDCC 最新 {target_dates[0]}，{len(target_codes)} 檔，補抓最近 {len(target_dates)} 週缺口")
    t0 = time.time()
    tdcc_map = {}
    diagnostics = {code: {} for code in target_codes}
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(fetch_stock_tdcc_history, code, target_dates,
                                   previous["data"].get(code, {}).get("history", []), diagnostics[code])
                   for code in target_codes]
        for f in futures:
            code, history = f.result()
            if history:
                tdcc_map[code] = {"latest": history[-1], "history": history}

    # Only aggregate public dates and fixed failure categories in Actions annotations.
    causes = Counter()
    for failures in diagnostics.values():
        for day, reason in failures.items():
            if not re.fullmatch(r'[A-Za-z0-9一-龥 ]{1,32}', reason):
                reason = '格式異常'
            causes[day, reason] += 1
    if causes:
        detail = '；'.join(f'{day} {reason} {n}筆' for (day, reason), n in causes.most_common(8))
        print(f"::notice title=TDCC::最新日期 {target_dates[0]}，未取得 {detail}")
    errors = list(window_errors(previous, tdcc_map, target_dates, target_codes))
    if errors:
        for error in errors:
            print("TDCC 檢核", error)
        print(f"::warning::TDCC {len(errors)} 項異常，保留整批前版 {previous['last_updated']}。"
              + "；".join(errors[:5]))
        return
    output_data = {
        "last_updated": target_dates[0],
        "total_stocks": len(tdcc_map),
        "data": tdcc_map
    }
    if output_data != previous:
        save_snapshot(output_data)
    print(f"TDCC {target_dates[0]} 完成 {len(tdcc_map)}/{len(target_codes)} 檔，耗時 {time.time()-t0:.1f} 秒")


if __name__ == "__main__":
    fetch_tdcc()
