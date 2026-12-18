import json
import csv
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
POOL_SCORES_FILE = os.path.join(BASE_DIR, "pool_scores.json")
THESES_FILE = os.path.join(BASE_DIR, "research_theses.json")
SHEET_SCORES_CSV = os.path.join(BASE_DIR, "sheet_scores.csv")
SHEET_THESES_CSV = os.path.join(BASE_DIR, "sheet_theses.csv")

def export_scores_csv():
    if not os.path.exists(POOL_SCORES_FILE):
        print(f"⚠️ 找不到 {POOL_SCORES_FILE}，跳過 CSV 匯出")
        return

    with open(POOL_SCORES_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    scores = data.get("scores", [])
    updated = data.get("updated", "")

    rows = []
    headers = [
        "股票代號", "股票名稱", "產業", "評分基準價", "漲跌幅%", "5星總分",
        "K值", "D值", "J值", "MA5", "MA20", "均線差%", 
        "成交量", "5日均量", "量比", "投信連買天數", "投信淨買比%", 
        "外資連買天數", "外資買超張數", "投信買超張數", "自營商買超張數", "DIF", 
        "低流動性風險", "均線過發散", "黑名單否決", "更新時間"
    ]

    for item in scores:
        code = str(item.get("code", ""))
        price = item.get("price")
        chg_pct = item.get("chg_pct")

        rc = item.get("risk_checks", {})

        rows.append([
            code,
            item.get("name", ""),
            item.get("sector", ""),
            price,
            f"{chg_pct:+.2f}%" if isinstance(chg_pct, (int, float)) else chg_pct,
            item.get("score"),
            item.get("k"),
            item.get("d"),
            item.get("j"),
            item.get("ma5", ""),
            item.get("ma20", ""),
            item.get("ma_gap"),
            item.get("volume"),
            item.get("avg_vol5"),
            item.get("vol_ratio"),
            item.get("buy_days"),
            item.get("net_buy_ratio"),
            item.get("foreign_buy_days"),
            item.get("foreign_lots"),
            item.get("trust_lots"),
            item.get("dealer_lots"),
            item.get("dif"),
            "⚠️低流動" if rc.get("low_volume") else "正常" if rc.get("low_volume") is False else "未知",
            "⚠️過發散" if rc.get("ma_divergence") else "正常" if rc.get("ma_divergence") is False else "未知",
            "🔴否決黑名單" if rc.get("blacklisted") else "正常" if rc.get("blacklisted") is False else "未知",
            item.get("updated") or updated
        ])

    with open(SHEET_SCORES_CSV, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        writer.writerows(rows)

    print(f"✅ 已成功匯出 Google Sheets 專用格式：{SHEET_SCORES_CSV} ({len(rows)} 筆)")

def export_theses_csv():
    if not os.path.exists(THESES_FILE):
        print(f"⚠️ 找不到 {THESES_FILE}，跳過 Thesis CSV 匯出")
        return

    with open(THESES_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    theses = data.get("theses", {})
    last_updated = data.get("last_updated", "")

    headers = [
        "股票代號", "股票名稱", "標的分類", 
        "2026_EPS共識區間", "目標PE區間", 
        "Bull樂觀情境", "Base基準情境", "Bear悲觀情境", 
        "核心營運催化劑", "法說研報摘要註記", "最後更新日期"
    ]

    headers.extend(["研究狀態", "預估查證狀態", "預估來源日期"])
    rows = []
    for code, item in theses.items():
        forecast = item.get("consensus_forecast", {})
        eps_range = forecast.get("2026_eps_range", [])
        eps_str = f"{eps_range[0]} ~ {eps_range[1]} 元" if eps_range and len(eps_range) == 2 and None not in eps_range else "未提供"

        pe_range = forecast.get("target_pe_range", [])
        pe_str = f"{pe_range[0]} ~ {pe_range[1]} 倍" if pe_range and len(pe_range) == 2 and None not in pe_range else "未提供"

        points = item.get("thesis_points", {})
        catalysts = item.get("catalysts", [])
        cat_str = " ; ".join(catalysts)

        rows.append([
            code,
            item.get("stock_name", ""),
            item.get("category", ""),
            eps_str,
            pe_str,
            points.get("bull", ""),
            points.get("base", ""),
            points.get("bear", ""),
            cat_str,
            item.get("last_report_note", ""),
            last_updated, item.get("status") or "draft",
            forecast.get("verification_status") or "unverified", forecast.get("as_of")
        ])

    with open(SHEET_THESES_CSV, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        writer.writerows(rows)

    print(f"✅ 已成功匯出 Google Sheets Thesis 專用格式：{SHEET_THESES_CSV} ({len(rows)} 筆)")

SHEET_HISTORY_CSV = os.path.join(BASE_DIR, "sheet_history.csv")

def export_history_csv():
    headers = ["日期", "股票代號", "股票名稱", "5星分數", "評分基準價", "漲跌幅%", "機會類型", "MA20", "風險"]
    
    # 僅使用完整公開股票池，避免透過篩選名單洩漏私人庫存。
    rows = [headers]
    if not os.path.exists(POOL_SCORES_FILE):
        return
    with open(POOL_SCORES_FILE, "r", encoding="utf-8") as f:
        pdata = json.load(f)
    today = pdata.get("updated", "")
    scores = pdata.get("scores", [])
    for s in scores:
        code = str(s.get("code", ""))
        rows.append([
            s.get("updated") or today, code, s.get("name", ""), s.get("score"),
            s.get("price"), s.get("chg_pct"), s.get("strategy"), s.get("ma20"),
            "技術排除" if s.get("excluded") or (s.get("risk_checks") or {}).get("blacklisted")
            else "風險 " + (s.get("risk") or "未知")
        ])

    with open(SHEET_HISTORY_CSV, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerows(rows)

    print(f"✅ 已成功匯出股票池歷史紀錄：{SHEET_HISTORY_CSV} ({len(rows)-1} 筆)")

if __name__ == "__main__":
    export_scores_csv()
    export_theses_csv()
    export_history_csv()
