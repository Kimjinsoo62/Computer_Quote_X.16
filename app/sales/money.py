# -*- coding: utf-8 -*-
"""판매관리 1단계 — 매출 확정 · 반품 · 매입 · 입출금 · 배분 · 마감 · 원장 · 손익.

규칙
- 거래처 미수금 = 시작 잔액 + 매출 − 반품 − 수금 − 상계 + 환불. 배분 여부와 상관없다(배분은 어느 매출이 갚아졌는지만 정한다).
- 날짜가 도입일보다 앞서거나 마감한 달이면 넣기 · 고치기 · 취소를 모두 막는다(check_date). 배분은 금액을 바꾸지 않으므로 막지 않는다.
- 금액은 부가세 포함 원 단위 정수. 공급가는 전표 합계에서 한 번만 나눈다(견적서 폼7 과 같은 round(합계 / 1.1)).
- 손익 = 매출 공급가 − 원가 공급가 − 경비. 매입 총액은 또 빼지 않는다. 원가를 모르는 매출은 이익에 넣지 않고 건수로 알린다.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, timedelta
from typing import Any

from app import customer_book, trade_statement
from app.sales import db
from app.sales.db import audit, insert, next_no, now, one, rows, scalar, update

MAX_WON = 100_000_000_000
CASH_TYPES = {
    "receipt": "수금", "payment": "지급", "refund_out": "고객 환불", "refund_in": "매입처 환불", "expense": "경비",
    "transfer": "계좌 이체", "offset": "상계", "other_in": "기타 입금", "other_out": "기타 출금",
}
NEEDS_CUSTOMER = {"receipt", "payment", "refund_out", "refund_in", "offset"}
EXPENSE_CATEGORIES = ["퀵·택배", "유류·주차", "임차료", "통신비", "식대", "소모품", "카드수수료", "세금·공과", "급여", "기타"]


class NeedConfirm(ValueError):
    """사용자에게 한 번 더 물어본 뒤 force 로 다시 보내야 하는 일(라우터가 409 로 돌려준다)."""


# ── 공통 검사 ──────────────────────────────────────────────
def won(value: Any, label: str = "금액") -> int:
    try:
        n = int(str(value if value not in (None, "") else 0).replace(",", "").strip())
    except ValueError as e:
        raise ValueError(f"{label}은(는) 숫자로 적어 주세요.") from e
    if abs(n) > MAX_WON:
        raise ValueError(f"{label}이(가) 너무 큽니다.")
    return n


def text(value: Any, limit: int = 200) -> str:
    return str(value or "").strip()[:limit]


def ymd(value: Any, label: str = "날짜", blank: bool = False) -> str:
    s = text(value, 10)
    if blank and not s:
        return ""
    try:
        return date.fromisoformat(s).isoformat()
    except ValueError as e:
        raise ValueError(f"{label}을(를) 확인해 주세요(예: 2026-12-31).") from e


def supply_of(total: int, no_vat: bool = False) -> int:
    return total if no_vat else int(round(total / 1.1))


def start_date(c: sqlite3.Connection) -> str:
    return db.get_meta(c, "start_date")


def check_date(c: sqlite3.Connection, *days: str) -> None:
    """전표를 넣거나 고치거나 취소할 때 관련된 날짜를 모두(옛 날짜 · 새 날짜) 넘긴다."""
    start = start_date(c)
    if not start:
        raise ValueError("먼저 설정에서 도입일을 정해 주세요.")
    for day in days:
        if day < start:
            raise ValueError(f"도입일({start}) 전 날짜({day})는 넣을 수 없습니다. 그 전 거래는 시작 잔액에 들어 있습니다.")
        if one(c, "SELECT 1 FROM closings WHERE ym = ?", (day[:7],)):
            raise ValueError(f"{day[:7]} 은(는) 마감한 달입니다. 설정에서 마감을 풀어야 고칠 수 있습니다.")


def customer(customer_id: str) -> dict[str, Any]:
    found = next((x for x in customer_book.list_customers() if x["id"] == customer_id), None) if customer_id else None
    if not found:
        raise ValueError("거래처를 목록에서 골라 주세요.")
    return found


def clean_items(items: Any) -> list[dict[str, Any]]:
    out = []
    for it in items if isinstance(items, list) else []:
        name = text(it.get("name")) if isinstance(it, dict) else ""
        if name:
            out.append({"category": text(it.get("category"), 40), "name": name, "qty": max(1, won(it.get("qty") or 1, "수량")),
                        "unit_price": won(it.get("unit_price"), "단가")})
    if not out:
        raise ValueError("품목을 한 줄 이상 적어 주세요.")
    if len(out) > 100:
        raise ValueError("품목은 100줄까지 넣을 수 있습니다.")
    return out


# ── 거래명세서 → 매출 ──────────────────────────────────────
def fingerprint(st: dict[str, Any]) -> str:
    """확정한 뒤 명세서가 바뀌었는지 보는 값(작업내역서 저장이 명세서를 자동으로 고치는 경우도 잡힌다)."""
    items = [[i.get("category"), i.get("name"), i.get("qty"), i.get("unit_price")] for i in st.get("items") or []]
    raw = json.dumps([items, st.get("total"), text(st.get("customer")), st.get("issue_date")], ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def pending_statements() -> dict[str, Any]:
    """매출로 확정하지 않은 거래명세서(도입일 이후). 금액 0 (무상 작업)은 매출이 아니므로 뺀다."""
    ids = {x["name"]: x["id"] for x in customer_book.list_customers()}
    out, before, zero = [], 0, 0
    with db.read() as c:
        start = start_date(c)
        done = {r["statement_id"] for r in rows(c, "SELECT statement_id FROM sales WHERE status='confirmed' AND kind='sale'")}
        for st in trade_statement.load_statements():
            if st.get("id") in done:
                continue
            if not start or text(st.get("issue_date"), 10) < start:
                before += 1
                continue
            if int(st.get("total") or 0) <= 0:
                zero += 1
                continue
            name = text(st.get("customer"))
            out.append({"id": st["id"], "doc_no": st.get("doc_no", ""), "issue_date": st.get("issue_date", ""), "customer_name": name,
                        "customer_id": ids.get(name, ""), "title": st.get("title", ""), "total": int(st.get("total") or 0),
                        "from_report": bool(st.get("task_report_id"))})
    out.sort(key=lambda r: (r["issue_date"], r["doc_no"]), reverse=True)
    return {"items": out, "before_start": before, "zero": zero}


def _statement(stmt_id: str) -> dict[str, Any]:
    st = trade_statement.get_statement(stmt_id)
    if not st:
        raise LookupError("거래명세서를 찾을 수 없습니다.")
    if int(st.get("total") or 0) <= 0:
        raise ValueError("합계가 0원 이하인 명세서는 매출로 확정할 수 없습니다.")
    return st


def _put_items(c: sqlite3.Connection, table: str, key: str, ref: int, items: list[dict[str, Any]]) -> None:
    c.execute(f"DELETE FROM {table} WHERE {key} = ?", (ref,))
    for it in items:
        insert(c, table, {key: ref, "category": text(it.get("category"), 40), "name": text(it.get("name")),
                          "qty": int(it.get("qty") or 1), "unit_price": int(it.get("unit_price") or 0)})


def _cost_input(data: dict[str, Any]) -> int | None:
    raw = data.get("cost")
    if raw in (None, ""):
        return None
    cost = won(raw, "원가")
    if cost < 0:
        raise ValueError("원가는 0원 이상이어야 합니다.")
    return cost


def confirm_statement(c: sqlite3.Connection, stmt_id: str, data: dict[str, Any]) -> int:
    st = _statement(stmt_id)
    cust = customer(text(data.get("customer_id"), 80))
    issue = ymd(st.get("issue_date"), "명세서 발행일")
    day = ymd(data.get("sale_date") or issue, "매출일")
    check_date(c, day)
    if issue < start_date(c):
        raise ValueError("도입일 전에 발행한 명세서입니다. 시작 잔액에 이미 들어 있어 매출로 확정하지 않습니다.")
    if one(c, "SELECT 1 FROM sales WHERE statement_id=? AND status='confirmed' AND kind='sale'", (stmt_id,)):
        raise ValueError("이미 매출로 확정한 명세서입니다.")
    sale_id = insert(c, "sales", {
        "doc_no": next_no(c, "sales", "doc_no", "S", day), "kind": "sale", "sale_date": day,
        "due_date": ymd(data.get("due_date"), "입금 예정일", blank=True), "customer_id": cust["id"], "customer_name": cust["name"],
        "statement_id": stmt_id, "statement_no": text(st.get("doc_no"), 40), "statement_customer": text(st.get("customer")), "task_report_id": text(st.get("task_report_id"), 40),
        "fingerprint": fingerprint(st), "title": text(st.get("title")) or text(st["items"][0].get("name")), "total": int(st["total"]),
        "cost": _cost_input(data), "cost_no_vat": int(bool(data.get("cost_no_vat"))), "memo": text(data.get("memo"), 500), "created_at": now(),
    })
    _put_items(c, "sale_items", "sale_id", sale_id, st["items"])
    audit(c, "매출 확정", "sale", sale_id, {"명세서": st.get("doc_no"), "합계": st["total"]})
    return sale_id


def _sale(c: sqlite3.Connection, sale_id: int) -> dict[str, Any]:
    s = one(c, "SELECT * FROM sales WHERE id = ?", (sale_id,))
    if not s:
        raise LookupError("매출을 찾을 수 없습니다.")
    return s


def _live(row: dict[str, Any]) -> dict[str, Any]:
    if row["status"] != "confirmed":
        raise ValueError("이미 취소한 전표입니다.")
    return row


def edit_sale(c: sqlite3.Connection, sale_id: int, data: dict[str, Any]) -> None:
    """매출일 · 입금 예정일 · 원가 · 메모만 고친다. 금액 · 품목은 명세서를 고친 뒤 refresh_sale 로 다시 확정한다."""
    s = _live(_sale(c, sale_id))
    if s["kind"] != "sale":
        raise ValueError("반품 전표는 고칠 수 없습니다. 취소하고 다시 넣어 주세요.")
    day = ymd(data.get("sale_date") or s["sale_date"], "매출일")
    check_date(c, s["sale_date"], day)
    returns = rows(c, "SELECT sale_date FROM sales WHERE orig_sale_id=? AND status='confirmed'", (sale_id,))
    if any(r["sale_date"] < day for r in returns):
        raise ValueError("매출일이 반품일보다 늦을 수 없습니다.")
    cost, no_vat = _cost_input(data), int(bool(data.get("cost_no_vat")))
    if (cost, no_vat) != (s["cost"], s["cost_no_vat"]):
        check_date(c, *[r["sale_date"] for r in returns])  # 반품의 되돌린 원가도 같이 바뀐다
    new = {"sale_date": day, "due_date": ymd(data.get("due_date"), "입금 예정일", blank=True), "cost": cost, "cost_no_vat": no_vat,
           "memo": text(data.get("memo"), 500)}
    update(c, "sales", sale_id, new)
    audit(c, "매출 수정", "sale", sale_id, {k: s[k] for k in new})


def refresh_sale(c: sqlite3.Connection, sale_id: int) -> None:
    """명세서가 바뀐 매출을 지금 명세서 내용으로 다시 확정한다(번호 · 수금 배분은 유지, 넘친 배분만 푼다)."""
    s = _live(_sale(c, sale_id))
    if s["kind"] != "sale":
        raise ValueError("반품 전표에는 쓸 수 없습니다.")
    st = _statement(s["statement_id"])
    check_date(c, s["sale_date"])
    if one(c, "SELECT 1 FROM sales WHERE orig_sale_id=? AND status='confirmed'", (sale_id,)):
        raise ValueError("반품이 있는 매출입니다. 반품을 먼저 취소해 주세요.")
    if text(st.get("customer")) != s["statement_customer"]:
        cust = next((x for x in customer_book.list_customers() if x["name"] == text(st.get("customer"))), None)
        if not cust or cust["id"] != s["customer_id"]:
            raise ValueError("명세서의 거래처가 바뀌었습니다. 이 매출을 취소하고 다시 확정해 주세요.")
        update(c, "sales", sale_id, {"customer_name": cust["name"], "statement_customer": cust["name"]})
    update(c, "sales", sale_id, {"total": int(st["total"]), "fingerprint": fingerprint(st), "statement_no": text(st.get("doc_no"), 40),
                                 "title": text(st.get("title")) or text(st["items"][0].get("name"))})
    _put_items(c, "sale_items", "sale_id", sale_id, st["items"])
    _trim(c, "sale", sale_id, int(st["total"]))
    audit(c, "명세서 변경 반영", "sale", sale_id, {"전 합계": s["total"], "새 합계": st["total"]})


def return_sale(c: sqlite3.Connection, sale_id: int, data: dict[str, Any]) -> int:
    s = _live(_sale(c, sale_id))
    if s["kind"] != "sale":
        raise ValueError("반품 전표에는 쓸 수 없습니다.")
    day = ymd(data.get("sale_date"), "반품일")
    check_date(c, day)
    if day < s["sale_date"]:
        raise ValueError("반품일이 매출일보다 앞설 수 없습니다.")
    amount = won(data.get("amount"), "반품 금액")
    left = s["total"] + _returned(c, sale_id)
    if not 0 < amount <= left:
        raise ValueError(f"반품 금액은 1원 ~ {left:,}원이어야 합니다.")
    rid = insert(c, "sales", {
        "doc_no": next_no(c, "sales", "doc_no", "R", day), "kind": "return", "orig_sale_id": sale_id, "sale_date": day,
        "customer_id": s["customer_id"], "customer_name": s["customer_name"], "title": f"반품 · {s['title']}"[:200], "total": -amount,
        "goods_back": int(data.get("goods_back") is not False), "memo": text(data.get("memo"), 500), "created_at": now(),
    })
    _trim(c, "sale", sale_id, left - amount)
    audit(c, "반품", "sale", sale_id, {"반품 금액": amount})
    return rid


def cancel_sale(c: sqlite3.Connection, sale_id: int) -> None:
    """입금 기록은 남기고 배분만 푼다(그 입금은 선수금이 된다)."""
    s = _live(_sale(c, sale_id))
    check_date(c, s["sale_date"])
    if one(c, "SELECT 1 FROM sales WHERE orig_sale_id=? AND status='confirmed'", (sale_id,)):
        raise ValueError("반품이 있는 매출입니다. 반품을 먼저 취소해 주세요.")
    c.execute("DELETE FROM allocations WHERE target='sale' AND target_id=?", (sale_id,))
    c.execute("UPDATE purchases SET sale_id = NULL WHERE sale_id = ?", (sale_id,))
    update(c, "sales", sale_id, {"status": "cancelled", "cancelled_at": now()})
    audit(c, "취소", "sale", sale_id, {"합계": s["total"]})


def _returned(c: sqlite3.Connection, sale_id: int) -> int:
    return scalar(c, "SELECT SUM(total) FROM sales WHERE orig_sale_id=? AND status='confirmed'", (sale_id,))


def _trim(c: sqlite3.Connection, target: str, target_id: int, limit: int) -> None:
    """전표 금액이 줄면 넘친 배분을 나중 것부터 푼다."""
    over = scalar(c, "SELECT SUM(amount) FROM allocations WHERE target=? AND target_id=?", (target, target_id)) - max(0, limit)
    for a in rows(c, "SELECT id, amount FROM allocations WHERE target=? AND target_id=? ORDER BY id DESC", (target, target_id)):
        if over <= 0:
            return
        if a["amount"] <= over:
            c.execute("DELETE FROM allocations WHERE id=?", (a["id"],))
        else:
            update(c, "allocations", a["id"], {"amount": a["amount"] - over})
        over -= a["amount"]


# ── 매입 ───────────────────────────────────────────────────
def save_purchase(c: sqlite3.Connection, data: dict[str, Any], pid: int | None = None) -> int:
    old = one(c, "SELECT * FROM purchases WHERE id=?", (pid,)) if pid else None
    if pid and not old:
        raise LookupError("매입을 찾을 수 없습니다.")
    if old:
        _live(old)
    day = ymd(data.get("purchase_date"), "매입일")
    check_date(c, day, *([old["purchase_date"]] if old else []))
    cust = customer(text(data.get("customer_id"), 80))
    if old and old["customer_id"] != cust["id"] and one(c, "SELECT 1 FROM allocations WHERE target='purchase' AND target_id=?", (pid,)):
        raise ValueError("지급이 배분된 매입은 거래처를 바꿀 수 없습니다. 취소하고 다시 넣어 주세요.")
    items = clean_items(data.get("items"))
    total = sum(i["qty"] * i["unit_price"] for i in items)
    if total == 0:
        raise ValueError("매입 합계가 0원입니다. 단가를 적어 주세요.")
    if abs(total) > MAX_WON:
        raise ValueError("매입 합계가 너무 큽니다.")
    sale_id = int(data.get("sale_id") or 0) or None
    # 연결된 매출의 원가가 바뀌므로 그 매출(전 · 후)의 달도 마감 전이어야 한다
    for sid in {sale_id, old["sale_id"] if old else None} - {None}:
        s = _sale(c, sid)
        if sid == sale_id and (s["status"] != "confirmed" or s["kind"] != "sale"):
            raise ValueError("연결할 매출을 다시 골라 주세요.")
        _check_sale_cost(c, s)
    rec = {"purchase_date": day, "due_date": ymd(data.get("due_date"), "지급 예정일", blank=True), "customer_id": cust["id"],
           "customer_name": cust["name"], "title": text(data.get("title")) or items[0]["name"], "total": total,
           "no_vat": int(bool(data.get("no_vat"))), "sale_id": sale_id, "memo": text(data.get("memo"), 500)}
    if old:
        update(c, "purchases", pid, rec)
        _trim(c, "purchase", pid, total)
        audit(c, "매입 수정", "purchase", pid, {k: old[k] for k in ("purchase_date", "customer_name", "total", "sale_id")})
    else:
        pid = insert(c, "purchases", {**rec, "doc_no": next_no(c, "purchases", "doc_no", "P", day), "created_at": now()})
        audit(c, "매입 등록", "purchase", pid, {"합계": total})
    _put_items(c, "purchase_items", "purchase_id", pid, items)
    return pid


def _check_sale_cost(c: sqlite3.Connection, s: dict[str, Any]) -> None:
    check_date(c, s["sale_date"], *[r["sale_date"] for r in rows(c, "SELECT sale_date FROM sales WHERE orig_sale_id=? AND status='confirmed'", (s["id"],))])


def cancel_purchase(c: sqlite3.Connection, pid: int) -> None:
    p = one(c, "SELECT * FROM purchases WHERE id=?", (pid,))
    if not p:
        raise LookupError("매입을 찾을 수 없습니다.")
    _live(p)
    check_date(c, p["purchase_date"])
    if p["sale_id"]:
        _check_sale_cost(c, _sale(c, p["sale_id"]))
    c.execute("DELETE FROM allocations WHERE target='purchase' AND target_id=?", (pid,))
    update(c, "purchases", pid, {"status": "cancelled", "cancelled_at": now(), "sale_id": None})
    audit(c, "취소", "purchase", pid, {"합계": p["total"]})


# ── 입출금 · 배분 ──────────────────────────────────────────
def add_cash(c: sqlite3.Connection, data: dict[str, Any]) -> int:
    kind = text(data.get("type"), 20)
    if kind not in CASH_TYPES:
        raise ValueError("거래 종류를 골라 주세요.")
    day = ymd(data.get("tx_date"), "거래일")
    check_date(c, day)
    amount = won(data.get("amount"))
    if amount <= 0:
        raise ValueError("금액을 1원 이상 적어 주세요.")
    cust = customer(text(data.get("customer_id"), 80)) if kind in NEEDS_CUSTOMER else None
    acc = to_acc = None
    if kind != "offset":
        acc = _account(c, data.get("account_id"))
    if kind == "transfer":
        to_acc = _account(c, data.get("to_account_id"))
        if to_acc == acc:
            raise ValueError("보내는 계좌와 받는 계좌가 같습니다.")
    category = text(data.get("category"), 40)
    if kind == "expense" and not category:
        raise ValueError("경비 구분을 골라 주세요.")
    if kind == "offset":
        b = balances(c).get(cust["id"], {"ar": 0, "ap": 0})
        if amount > min(b["ar"], b["ap"]):
            raise ValueError(f"상계는 미수금({b['ar']:,}원)과 미지급금({b['ap']:,}원) 중 작은 금액까지만 됩니다.")
    cid = insert(c, "cash_tx", {
        "tx_date": day, "type": kind, "account_id": acc, "to_account_id": to_acc, "customer_id": cust["id"] if cust else "",
        "customer_name": cust["name"] if cust else "", "category": category, "amount": amount, "memo": text(data.get("memo"), 500), "created_at": now(),
    })
    audit(c, CASH_TYPES[kind], "cash", cid, {"금액": amount})
    if kind in ("receipt", "payment", "offset"):
        picked = data.get("allocations")
        set_allocations(c, cid, picked if isinstance(picked, list) else auto_allocations(c, cid))
    return cid


def _account(c: sqlite3.Connection, acc_id: Any) -> int:
    a = one(c, "SELECT id FROM accounts WHERE id=? AND active=1", (int(acc_id or 0),))
    if not a:
        raise ValueError("계좌를 골라 주세요. 없으면 설정에서 먼저 등록합니다.")
    return a["id"]


def cancel_cash(c: sqlite3.Connection, cid: int) -> None:
    t = one(c, "SELECT * FROM cash_tx WHERE id=?", (cid,))
    if not t:
        raise LookupError("입출금 기록을 찾을 수 없습니다.")
    _live(t)
    check_date(c, t["tx_date"])
    c.execute("DELETE FROM allocations WHERE cash_id=?", (cid,))
    update(c, "cash_tx", cid, {"status": "cancelled", "cancelled_at": now()})
    audit(c, "취소", "cash", cid, {"금액": t["amount"], "종류": CASH_TYPES[t["type"]]})


def _sides(kind: str) -> list[str]:
    return {"receipt": ["ar"], "payment": ["ap"], "offset": ["ar", "ap"]}.get(kind, [])


def open_items(c: sqlite3.Connection, customer_id: str, side: str, skip_cash: int = 0) -> list[dict[str, Any]]:
    """아직 다 갚지 않은 전표(오래된 순, 맨 앞은 시작 잔액). skip_cash 의 배분은 없는 것으로 본다(배분을 다시 할 때)."""
    out = []
    col, target = ("opening_ar", "ar_open") if side == "ar" else ("opening_ap", "ap_open")
    opening = scalar(c, f"SELECT SUM({col}) FROM partner_ext WHERE customer_id=?", (customer_id,))
    used = scalar(c, "SELECT SUM(a.amount) FROM allocations a JOIN cash_tx t ON t.id=a.cash_id WHERE a.target=? AND t.customer_id=? AND t.id<>?",
                  (target, customer_id, skip_cash))
    if opening - used > 0:
        out.append({"target": target, "target_id": None, "date": start_date(c) or date.today().isoformat(), "doc_no": "", "title": "시작 잔액", "total": opening, "open": opening - used})
    if side == "ar":
        q = """SELECT s.id, s.sale_date AS date, s.due_date, s.doc_no, s.title, s.total + COALESCE((SELECT SUM(r.total) FROM sales r
               WHERE r.orig_sale_id = s.id AND r.status='confirmed'), 0) AS total FROM sales s
               WHERE s.customer_id=? AND s.status='confirmed' AND s.kind='sale' ORDER BY s.sale_date, s.id"""
    else:
        q = """SELECT id, purchase_date AS date, due_date, doc_no, title, total FROM purchases
               WHERE customer_id=? AND status='confirmed' ORDER BY purchase_date, id"""
    target = "sale" if side == "ar" else "purchase"
    paid = {r["target_id"]: r["amt"] for r in rows(c, "SELECT target_id, SUM(amount) AS amt FROM allocations WHERE target=? AND cash_id<>? GROUP BY target_id",
                                                     (target, skip_cash))}
    for r in rows(c, q, (customer_id,)):
        left = r["total"] - paid.get(r["id"], 0)
        if left > 0:
            out.append({"target": target, "target_id": r["id"], "open": left, **{k: r[k] for k in ("date", "due_date", "doc_no", "title", "total")}})
    return out


def auto_allocations(c: sqlite3.Connection, cid: int) -> list[dict[str, Any]]:
    """오래된 전표부터 채운다. 남으면 선수금(선급금)으로 둔다."""
    t = one(c, "SELECT * FROM cash_tx WHERE id=?", (cid,))
    out = []
    for side in _sides(t["type"]):
        left = t["amount"]
        for it in open_items(c, t["customer_id"], side, cid):
            amt = min(left, it["open"])
            if amt <= 0:
                break
            out.append({"target": it["target"], "target_id": it["target_id"], "amount": amt})
            left -= amt
    return out


def set_allocations(c: sqlite3.Connection, cid: int, picked: list[dict[str, Any]]) -> None:
    t = one(c, "SELECT * FROM cash_tx WHERE id=?", (cid,))
    if not t:
        raise LookupError("입출금 기록을 찾을 수 없습니다.")
    _live(t)
    sides = _sides(t["type"])
    if not sides:
        raise ValueError("수금 · 지급 · 상계만 전표에 나눌 수 있습니다.")
    limits = {(i["target"], i["target_id"]): i["open"] for s in sides for i in open_items(c, t["customer_id"], s, cid)}
    sums: dict[str, int] = {}
    clean: dict[tuple[str, int | None], int] = {}
    for a in picked:
        amt = won(a.get("amount"), "배분 금액")
        key = (str(a.get("target") or ""), int(a["target_id"]) if a.get("target_id") else None)
        if amt == 0:
            continue
        clean[key] = clean.get(key, 0) + amt
        if amt < 0 or key not in limits or clean[key] > limits[key]:
            raise ValueError("배분 금액이 그 전표의 남은 금액보다 큽니다. 화면을 새로 고친 뒤 다시 해 주세요.")
        side = "ar" if key[0] in ("sale", "ar_open") else "ap"
        sums[side] = sums.get(side, 0) + amt
    if any(v > t["amount"] for v in sums.values()):
        raise ValueError("배분 합계가 입금(지급) 금액보다 큽니다.")
    c.execute("DELETE FROM allocations WHERE cash_id=?", (cid,))
    for (target, tid), amt in clean.items():
        insert(c, "allocations", {"cash_id": cid, "target": target, "target_id": tid, "amount": amt})


# ── 잔액 · 목록 ────────────────────────────────────────────
def _moves(c: sqlite3.Connection, side: str, customer_id: str = "") -> list[dict[str, Any]]:
    """거래처 잔액을 바꾸는 거래. amount 는 잔액을 늘리면 +, 줄이면 −."""
    cond, args = (" AND customer_id = ?", (customer_id,)) if customer_id else ("", ())
    if side == "ar":
        docs = rows(c, f"SELECT id, customer_id, customer_name, sale_date AS date, doc_no, title, kind, total AS amount FROM sales WHERE status='confirmed'{cond}", args)
        signs = {"receipt": -1, "offset": -1, "refund_out": 1}
    else:
        docs = rows(c, f"SELECT id, customer_id, customer_name, purchase_date AS date, doc_no, title, 'purchase' AS kind, total AS amount FROM purchases WHERE status='confirmed'{cond}", args)
        signs = {"payment": -1, "offset": -1, "refund_in": 1}
    marks = ",".join("?" * len(signs))
    cash = rows(c, f"SELECT id, customer_id, customer_name, tx_date AS date, '' AS doc_no, memo AS title, type AS kind, amount FROM cash_tx "
                   f"WHERE status='confirmed' AND type IN ({marks}){cond}", (*signs, *args))
    for t in cash:
        t["amount"] *= signs[t["kind"]]
    order = {"sale": 0, "purchase": 0, "return": 1}
    return sorted(docs + cash, key=lambda r: (r["date"], order.get(r["kind"], 2), r["id"]))


def balances(c: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for p in rows(c, "SELECT * FROM partner_ext"):
        out[p["customer_id"]] = {"customer_id": p["customer_id"], "name": p["name"], "ar": p["opening_ar"], "ap": p["opening_ap"], "last": ""}
    for side in ("ar", "ap"):
        for m in _moves(c, side):
            b = out.setdefault(m["customer_id"], {"customer_id": m["customer_id"], "name": m["customer_name"], "ar": 0, "ap": 0, "last": ""})
            b[side] += m["amount"]
            b["last"] = max(b["last"], m["date"])
    return out


def partners() -> list[dict[str, Any]]:
    """잔액이나 거래가 있는 거래처 + 미수금 경과일(30 · 60 · 90일)."""
    names = {x["id"]: x for x in customer_book.list_customers()}
    today = date.today()
    out = []
    with db.read() as c:
        ext = {p["customer_id"]: p for p in rows(c, "SELECT * FROM partner_ext")}
        for cid, b in balances(c).items():
            aging = {"d0": 0, "d30": 0, "d60": 0, "d90": 0}
            for it in open_items(c, cid, "ar") if b["ar"] > 0 else []:
                days = (today - date.fromisoformat(it["date"])).days
                aging["d90" if days > 90 else "d60" if days > 60 else "d30" if days > 30 else "d0"] += it["open"]
            book = names.get(cid, {})
            out.append({**b, "name": book.get("name") or b["name"], "phone": book.get("phone", ""), "aging": aging,
                        "opening_ar": ext.get(cid, {}).get("opening_ar", 0), "opening_ap": ext.get(cid, {}).get("opening_ap", 0),
                        "biz_no": ext.get(cid, {}).get("biz_no", ""), "memo": ext.get(cid, {}).get("memo", "")})
    return sorted(out, key=lambda r: (-r["ar"], -r["ap"], r["name"]))


def save_partner(c: sqlite3.Connection, customer_id: str, data: dict[str, Any]) -> None:
    cust = customer(customer_id)
    old = one(c, "SELECT * FROM partner_ext WHERE customer_id=?", (customer_id,)) or {"opening_ar": 0, "opening_ap": 0}
    rec = {"opening_ar": won(data.get("opening_ar"), "시작 미수금"), "opening_ap": won(data.get("opening_ap"), "시작 미지급금")}
    if min(rec.values()) < 0:
        raise ValueError("시작 잔액은 0원 이상으로 적어 주세요. 미리 받은 돈은 도입일에 수금으로 넣습니다.")
    if any(rec[k] != old[k] for k in rec):
        if one(c, "SELECT 1 FROM closings"):
            raise ValueError("마감한 달이 있어 시작 잔액을 바꿀 수 없습니다. 마감을 먼저 풀어 주세요.")
        for col, target in (("opening_ar", "ar_open"), ("opening_ap", "ap_open")):
            used = scalar(c, "SELECT SUM(a.amount) FROM allocations a JOIN cash_tx t ON t.id=a.cash_id WHERE a.target=? AND t.customer_id=?", (target, customer_id))
            if rec[col] < used:
                raise ValueError(f"시작 잔액 중 {used:,}원은 이미 갚은 것으로 배분돼 있어 그보다 작게 줄일 수 없습니다.")
    c.execute(
        """INSERT INTO partner_ext (customer_id, name, biz_no, opening_ar, opening_ap, memo, updated_at) VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(customer_id) DO UPDATE SET name=excluded.name, biz_no=excluded.biz_no, opening_ar=excluded.opening_ar,
           opening_ap=excluded.opening_ap, memo=excluded.memo, updated_at=excluded.updated_at""",
        (customer_id, cust["name"], text(data.get("biz_no"), 20), rec["opening_ar"], rec["opening_ap"], text(data.get("memo"), 500), now()))
    audit(c, "거래처 시작 잔액", "partner", customer_id, rec)


def account_list(c: sqlite3.Connection, until: str = "9999-12-31") -> list[dict[str, Any]]:
    plus = {"receipt", "refund_in", "other_in"}
    accs = rows(c, "SELECT * FROM accounts ORDER BY active DESC, id")
    bal = {a["id"]: a["opening_balance"] for a in accs}
    for t in rows(c, "SELECT * FROM cash_tx WHERE status='confirmed' AND type<>'offset' AND tx_date<=?", (until,)):
        bal[t["account_id"]] += t["amount"] if t["type"] in plus else -t["amount"]
        if t["type"] == "transfer":
            bal[t["to_account_id"]] += t["amount"]
    return [{**a, "balance": bal[a["id"]]} for a in accs]


def save_account(c: sqlite3.Connection, data: dict[str, Any], acc_id: int | None = None) -> int:
    name = text(data.get("name"), 40)
    if not name or data.get("type") not in ("bank", "cash", "card"):
        raise ValueError("계좌 이름과 종류를 정해 주세요.")
    rec = {"name": name, "type": data["type"], "opening_balance": won(data.get("opening_balance"), "시작 잔액"),
           "active": int(data.get("active") is not False), "memo": text(data.get("memo"), 200)}
    old = one(c, "SELECT * FROM accounts WHERE id=?", (acc_id,)) if acc_id else None
    if acc_id and not old:
        raise LookupError("계좌를 찾을 수 없습니다.")
    if rec["opening_balance"] != (old["opening_balance"] if old else 0) and one(c, "SELECT 1 FROM closings"):
        raise ValueError("마감한 달이 있어 시작 잔액을 바꿀 수 없습니다. 마감을 먼저 풀어 주세요.")
    if old:
        update(c, "accounts", acc_id, rec)
    else:
        acc_id = insert(c, "accounts", rec)
    audit(c, "계좌 저장", "account", acc_id, rec)
    return acc_id


def _costs(c: sqlite3.Connection) -> dict[int, dict[str, Any]]:
    """매출별 원가. 직접 적은 원가 → 연결한 매입 합계 → 모름(None). 반품은 원 매출 원가를 금액 비율로 되돌린다(물건을 안 받았으면 0)."""
    linked: dict[int, list[dict[str, Any]]] = {}
    for p in rows(c, "SELECT sale_id, total, no_vat FROM purchases WHERE status='confirmed' AND sale_id IS NOT NULL"):
        linked.setdefault(p["sale_id"], []).append(p)
    out: dict[int, dict[str, Any]] = {}
    sales = rows(c, "SELECT id, kind, orig_sale_id, total, cost, cost_no_vat, goods_back FROM sales WHERE status='confirmed' ORDER BY id")
    for s in (x for x in sales if x["kind"] == "sale"):
        if s["cost"] is not None:
            out[s["id"]] = {"cost": s["cost"], "supply": supply_of(s["cost"], bool(s["cost_no_vat"])), "source": "직접 입력"}
        elif s["id"] in linked:
            ps = linked[s["id"]]
            out[s["id"]] = {"cost": sum(p["total"] for p in ps), "supply": sum(supply_of(p["total"], bool(p["no_vat"])) for p in ps), "source": f"매입 {len(ps)}건"}
        else:
            out[s["id"]] = {"cost": None, "supply": None, "source": ""}
    totals = {s["id"]: s["total"] for s in sales}
    for s in (x for x in sales if x["kind"] == "return"):
        base = out.get(s["orig_sale_id"], {"cost": None, "supply": None})
        if not s["goods_back"]:
            out[s["id"]] = {"cost": 0, "supply": 0, "source": "물건 안 받음"} if base["cost"] is not None else {"cost": None, "supply": None, "source": ""}
        elif base["cost"] is None:
            out[s["id"]] = {"cost": None, "supply": None, "source": ""}
        else:
            ratio = s["total"] / totals[s["orig_sale_id"]]  # 음수
            out[s["id"]] = {"cost": round(base["cost"] * ratio), "supply": round(base["supply"] * ratio), "source": "원 매출 비율"}
    return out


def sale_list(c: sqlite3.Connection, start: str, end: str) -> list[dict[str, Any]]:
    costs = _costs(c)
    paid = {r["target_id"]: r["amt"] for r in rows(c, "SELECT target_id, SUM(amount) AS amt FROM allocations WHERE target='sale' GROUP BY target_id")}
    back = {r["orig_sale_id"]: r["amt"] for r in rows(c, "SELECT orig_sale_id, SUM(total) AS amt FROM sales WHERE kind='return' AND status='confirmed' GROUP BY orig_sale_id")}
    stmts = {s.get("id"): s for s in trade_statement.load_statements()}
    out = rows(c, "SELECT * FROM sales WHERE sale_date BETWEEN ? AND ? ORDER BY sale_date DESC, id DESC", (start, end))
    for s in out:
        k = costs.get(s["id"], {"cost": None, "supply": None, "source": ""})
        s["cost_total"], s["cost_source"] = k["cost"], k["source"]
        s["profit"] = supply_of(s["total"]) - k["supply"] if k["cost"] is not None else None
        s["returned"] = -back.get(s["id"], 0)
        s["paid"] = paid.get(s["id"], 0)
        s["open"] = max(0, s["total"] - s["returned"] - s["paid"]) if s["kind"] == "sale" and s["status"] == "confirmed" else 0
        st = stmts.get(s["statement_id"]) if s["kind"] == "sale" and s["status"] == "confirmed" else None
        s["changed"] = bool(st and fingerprint(st) != s["fingerprint"])
        del s["fingerprint"]
    return out


def sale_detail(c: sqlite3.Connection, sale_id: int) -> dict[str, Any]:
    s = _sale(c, sale_id)
    return {
        "sale": next(x for x in sale_list(c, s["sale_date"], s["sale_date"]) if x["id"] == sale_id),
        "items": rows(c, "SELECT category, name, qty, unit_price FROM sale_items WHERE sale_id=? ORDER BY id", (sale_id,)),
        "payments": rows(c, """SELECT t.id, t.tx_date, t.type, a.amount, t.memo FROM allocations a JOIN cash_tx t ON t.id=a.cash_id
                               WHERE a.target='sale' AND a.target_id=? ORDER BY t.tx_date, t.id""", (sale_id,)),
        "purchases": rows(c, "SELECT id, doc_no, purchase_date, customer_name, title, total FROM purchases WHERE sale_id=? AND status='confirmed'", (sale_id,)),
        "returns": rows(c, "SELECT id, doc_no, sale_date, total, memo FROM sales WHERE orig_sale_id=? AND status='confirmed'", (sale_id,)),
        "log": rows(c, "SELECT at, action, detail FROM audit_log WHERE ref_type='sale' AND ref_id=? ORDER BY id", (str(sale_id),)),
    }


def purchase_list(c: sqlite3.Connection, start: str, end: str) -> list[dict[str, Any]]:
    paid = {r["target_id"]: r["amt"] for r in rows(c, "SELECT target_id, SUM(amount) AS amt FROM allocations WHERE target='purchase' GROUP BY target_id")}
    out = rows(c, """SELECT p.*, s.doc_no AS sale_no FROM purchases p LEFT JOIN sales s ON s.id=p.sale_id
                     WHERE p.purchase_date BETWEEN ? AND ? ORDER BY p.purchase_date DESC, p.id DESC""", (start, end))
    for p in out:
        p["paid"] = paid.get(p["id"], 0)
        p["open"] = max(0, p["total"] - p["paid"]) if p["status"] == "confirmed" else 0
        p["items"] = rows(c, "SELECT category, name, qty, unit_price FROM purchase_items WHERE purchase_id=? ORDER BY id", (p["id"],))
    return out


def cash_list(c: sqlite3.Connection, start: str, end: str) -> list[dict[str, Any]]:
    out = rows(c, """SELECT t.*, a.name AS account, b.name AS to_account FROM cash_tx t LEFT JOIN accounts a ON a.id=t.account_id
                     LEFT JOIN accounts b ON b.id=t.to_account_id WHERE t.tx_date BETWEEN ? AND ? ORDER BY t.tx_date DESC, t.id DESC""", (start, end))
    for t in out:
        t["type_name"] = CASH_TYPES[t["type"]]
        t["allocations"] = rows(c, "SELECT target, target_id, amount FROM allocations WHERE cash_id=?", (t["id"],))
        side = _sides(t["type"])[:1]
        names = ("sale", "ar_open") if side == ["ar"] else ("purchase", "ap_open")
        t["unallocated"] = t["amount"] - sum(a["amount"] for a in t["allocations"] if a["target"] in names) if side and t["status"] == "confirmed" else 0
    return out


# ── 원장 · 손익 · 마감 ─────────────────────────────────────
def ledger(c: sqlite3.Connection, customer_id: str, side: str, start: str, end: str) -> dict[str, Any]:
    cust = next((x for x in customer_book.list_customers() if x["id"] == customer_id), None)
    ext = one(c, "SELECT * FROM partner_ext WHERE customer_id=?", (customer_id,))
    bal = ext["opening_ar" if side == "ar" else "opening_ap"] if ext else 0
    names = {"sale": "매출", "return": "반품", "purchase": "매입", **CASH_TYPES}
    out, carried = [], None
    for m in _moves(c, side, customer_id):
        if m["date"] > end:
            break
        if m["date"] >= start and carried is None:
            carried = bal
        bal += m["amount"]
        if m["date"] >= start:
            out.append({"date": m["date"], "kind": names[m["kind"]], "doc_no": m["doc_no"], "title": m["title"],
                        "plus": m["amount"] if m["amount"] > 0 else 0, "minus": -m["amount"] if m["amount"] < 0 else 0, "balance": bal})
    carried = bal if carried is None else carried
    return {"customer_id": customer_id, "name": (cust or ext or {}).get("name", ""), "email": (cust or {}).get("email", ""), "side": side,
            "start": start, "end": end, "carried": carried, "rows": out, "balance": bal,
            "plus": sum(r["plus"] for r in out), "minus": sum(r["minus"] for r in out)}


def report(c: sqlite3.Connection, start: str, end: str) -> dict[str, Any]:
    sales = [s for s in sale_list(c, start, end) if s["status"] == "confirmed"]
    costs = _costs(c)
    known = [s for s in sales if costs[s["id"]]["cost"] is not None]
    unknown = [s for s in sales if costs[s["id"]]["cost"] is None]
    cash = [t for t in cash_list(c, start, end) if t["status"] == "confirmed"]
    expense: dict[str, int] = {}
    for t in cash:
        if t["type"] == "expense":
            expense[t["category"]] = expense.get(t["category"], 0) + t["amount"]
    known_supply = sum(supply_of(s["total"]) for s in known)
    cost_supply = sum(costs[s["id"]]["supply"] for s in known)
    gross = known_supply - cost_supply
    by_type = {name: sum(t["amount"] for t in cash if t["type"] == k) for k, name in CASH_TYPES.items()}
    top: dict[str, dict[str, Any]] = {}
    for s in sales:
        x = top.setdefault(s["customer_id"], {"name": s["customer_name"], "total": 0, "profit": 0, "missing": 0})
        x["total"] += s["total"]
        x["profit"] += s["profit"] or 0
        x["missing"] += s["profit"] is None
    bal = balances(c).values()
    return {
        "start": start, "end": end, "count": sum(s["kind"] == "sale" for s in sales),
        "sales": sum(s["total"] for s in sales), "sales_supply": sum(supply_of(s["total"]) for s in sales),
        "returns": -sum(s["total"] for s in sales if s["kind"] == "return"),
        "cost_supply": cost_supply, "known_supply": known_supply, "gross": gross, "expense": expense, "expense_total": sum(expense.values()),
        "net": gross - sum(expense.values()), "missing_count": len(unknown), "missing_supply": sum(supply_of(s["total"]) for s in unknown),
        "purchases": scalar(c, "SELECT SUM(total) FROM purchases WHERE status='confirmed' AND purchase_date BETWEEN ? AND ?", (start, end)),
        "cash": by_type, "accounts": [a for a in account_list(c, end) if a["active"] or a["balance"]],
        "ar_total": sum(b["ar"] for b in bal), "ap_total": sum(b["ap"] for b in bal),
        "customers": sorted(top.values(), key=lambda x: -x["total"])[:20],
    }


def set_closing(c: sqlite3.Connection, ym: str, closed: bool) -> None:
    ymd(f"{ym}-01", "마감할 달")
    if closed:
        if ym >= date.today().strftime("%Y-%m"):
            raise ValueError("이번 달과 앞으로의 달은 마감할 수 없습니다.")
        if ym < start_date(c)[:7]:
            raise ValueError("도입일 전 달입니다.")
        c.execute("INSERT OR IGNORE INTO closings (ym, closed_at) VALUES (?, ?)", (ym, now()))
    else:
        c.execute("DELETE FROM closings WHERE ym=?", (ym,))
    audit(c, "마감" if closed else "마감 해제", "closing", ym)


def set_start_date(c: sqlite3.Connection, value: Any) -> None:
    day = ymd(value, "도입일")
    first = c.execute("""SELECT MIN(d) FROM (SELECT MIN(sale_date) d FROM sales UNION ALL SELECT MIN(purchase_date) FROM purchases
                         UNION ALL SELECT MIN(tx_date) FROM cash_tx)""").fetchone()[0]
    if first and day > first:
        raise ValueError(f"{first} 거래가 이미 있어 도입일을 그보다 늦출 수 없습니다.")
    if one(c, "SELECT 1 FROM closings") and day != start_date(c):
        raise ValueError("마감한 달이 있어 도입일을 바꿀 수 없습니다.")
    db.set_meta(c, "start_date", day)
    audit(c, "도입일", "setting", "start_date", day)


def month_range(ym: str) -> tuple[str, str]:
    first = date.fromisoformat(ymd(f"{ym}-01", "달"))
    return first.isoformat(), ((first + timedelta(days=32)).replace(day=1) - timedelta(days=1)).isoformat()


# ── 기존 화면의 삭제 막기(main.py 라우트가 부름) ───────────
def _has_db() -> bool:
    return db.SALES_DB_FILE.exists()


def statement_in_use(stmt_id: str) -> bool:
    if not _has_db():
        return False
    with db.read() as c:
        return bool(one(c, "SELECT 1 FROM sales WHERE statement_id=? AND status='confirmed'", (stmt_id,)))


def customer_in_use(customer_id: str) -> bool:
    if not _has_db():
        return False
    with db.read() as c:
        return any(one(c, f"SELECT 1 FROM {t} WHERE customer_id=?", (customer_id,)) for t in ("sales", "purchases", "cash_tx", "assets", "as_tickets")) \
            or bool(one(c, "SELECT 1 FROM partner_ext WHERE customer_id=? AND (opening_ar<>0 OR opening_ap<>0)", (customer_id,)))
