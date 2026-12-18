"""Private Sheets reader. No file output, stale fallback or import-time I/O."""
from collections import Counter
from datetime import datetime, timezone
from getpass import getpass
from math import isfinite
import re
import sys

SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
TAB = "M1"
HEADER = ["type", "code", "shares", "cost", "position_id"]


class InvalidLedger(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise InvalidLedger(reason)


def now():
    return datetime.now(timezone.utc)


def download(sheet, account):
    import google.auth
    from google.auth import impersonated_credentials
    from google.auth.transport.requests import AuthorizedSession

    check(re.fullmatch(r"[A-Za-z0-9_-]+", sheet), "試算表代號格式錯誤")
    check(re.fullmatch(r"[a-z0-9-]+@[a-z0-9-]+\.iam\.gserviceaccount\.com", account),
          "服務帳號格式錯誤")
    source, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    credentials = impersonated_credentials.Credentials(
        source_credentials=source, target_principal=account, target_scopes=[SCOPE], lifetime=600)
    with AuthorizedSession(credentials) as client:
        response = client.get(
            f"https://sheets.googleapis.com/v4/spreadsheets/{sheet}/values/'{TAB}'",
            params={"majorDimension": "ROWS", "valueRenderOption": "UNFORMATTED_VALUE"},
            timeout=20, allow_redirects=False)
        check(response.status_code == 200, "Sheets 讀取失敗")
        return response.json()


def money(value):
    return type(value) in (int, float) and 0 <= value < 1e308 and isfinite(value)


def validate(result, previous_as_of=None):
    check(result.get("majorDimension") == "ROWS" and
          re.fullmatch(r"(?:M1|'M1')!A1:[A-Z]+[1-9][0-9]*", result.get("range", "")),
          "分頁或範圍不符")
    rows = result.get("values")
    check(isinstance(rows, list) and len(rows) >= 3 and rows[1] == HEADER
          and rows[-1] == ["END"], "缺少標題或 END，可能讀取不完整")
    check(int(re.search(r"[0-9]+$", result["range"])[0]) >= len(rows), "回傳範圍不足")
    check(isinstance(rows[0], list) and len(rows[0]) in (4, 5) and rows[0][0] == "AS_OF",
          "缺少基準時間或控制筆數")
    _, stamp, stocks, positions, *balance = rows[0]
    check(not balance or money(balance[0]), "現金格式錯誤")
    check(all(type(n) is int and n >= 0 for n in (stocks, positions)), "控制筆數錯誤")
    try:
        basis = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        raise InvalidLedger("基準時間格式錯誤") from None
    check(basis.utcoffset() is not None and basis <= now(), "缺少時區或基準時間超前")
    if previous_as_of:
        check(basis >= datetime.fromisoformat(previous_as_of), "基準時間倒退")

    inventory, lots, allocated = {}, {}, Counter()
    events = {}
    errors = []
    blanks = 0
    for i, row in enumerate(rows[2:-1], 3):
        if isinstance(row, list) and all(cell == "" for cell in row):
            blanks += 1
            continue
        if not isinstance(row, list) or not 3 <= len(row) <= 5:
            errors.append(i)
            continue
        kind, code, qty, cost, key = row + [""] * (5 - len(row))
        if kind == "EVENT":
            if (isinstance(code, str) and code not in events and isinstance(qty, str)
                    and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", qty)
                    and cost in ("成本上升", "需求回升") and isinstance(key, str)
                    and re.fullmatch(r"https://(?:mops(?:ov)?\.twse\.com\.tw|www\.twse\.com\.tw|www\.tpex\.org\.tw)/[^\s]+", key)):
                events[code] = (qty, cost, key)
            else:
                errors.append(i)
            continue
        if not (isinstance(code, str) and re.fullmatch(r"[0-9]{4,6}[A-Z]?", code)
                and type(qty) is int and qty > 0):
            errors.append(i)
        elif kind == "STOCK" and key == "" and code not in inventory and (
                money(cost)):
            inventory[code] = dict(shares=qty, average_cost=cost)
        elif (kind in ("CORE", "SWING", "SHORT") and (cost == "" or money(cost)) and isinstance(key, str)
              and re.fullmatch(r"[A-Za-z0-9_-]+", key) and key not in lots):
            lots[key] = dict(code=code, strategy=kind, shares=qty,
                             reference_cost=None if cost == "" else cost)
            allocated[code] += qty
        else:
            errors.append(i)
    counts = dict(rows=len(rows)-3, stocks=len(inventory), positions=len(lots),
                  blanks=blanks, invalid=len(errors))
    check(not errors, f"{counts} 異常列 {errors[:10]}")
    check((stocks, positions) == (len(inventory), len(lots)), f"{counts} 控制筆數不符")
    check(events.keys() <= inventory.keys(), "事件與庫存不符")
    for stamp, _, _ in events.values():
        try:
            check(datetime.fromisoformat(stamp).date() <= basis.date(), "公告晚於帳本基準")
        except ValueError:
            raise InvalidLedger("公告日期異常") from None
    if events:
        counts["events"] = len(events)
    check(allocated == Counter({c: item["shares"] for c, item in inventory.items()}),
          f"{counts} 策略與實際庫存股數不符")
    return dict(events=events, cash=balance[0] if balance else None, inventory=inventory, positions=lots, counts=counts, as_of=basis.isoformat(),
                synced_at=now().isoformat(), freshness="unknown", quantity_advice_allowed=False)


def sync(sheet, account, previous_as_of=None):
    try:
        return validate(download(sheet, account), previous_as_of)
    except InvalidLedger:
        raise
    except Exception:
        # HTTP exceptions may contain the spreadsheet ID or response details.
        raise InvalidLedger("授權、網路或回應異常") from None


if __name__ == "__main__":
    if not sys.stdin.isatty():
        sys.exit("僅允許私人互動終端")
    try:
        data = sync(getpass("試算表代號（隱藏）："), getpass("專用服務帳號（隱藏）："))
    except InvalidLedger as error:
        sys.exit(f"BLOCK {error}，停止數量建議，舊資料不可視為最新")
    print(data["counts"], "資料基準", data["as_of"], "成功同步", data["synced_at"],
          "時效未確認，禁止數量建議")
