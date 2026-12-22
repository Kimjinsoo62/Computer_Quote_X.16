# -*- coding: utf-8 -*-
"""판매관리 2단계 — 납품 장비 보증 대장 · AS 접수.

- 명세서 한 줄이 장비 한 대가 아니다(카드 견적은 CPU · 램 · SSD 가 각각 한 줄). suggest_assets 가 묶어서 제안하고 사람이 확정한다.
- 유상 AS 의 매출은 여기서 만들지 않는다. AS → 작업내역서 → (자동) 거래명세서 → [매출 확정] 한 길뿐이다(이중 매출 방지).
- 무상 · 유상은 접수일이 보증 기간 안인지로 제안하고, 다르게 정하면 사유를 적는다.
"""
from __future__ import annotations

import calendar
import sqlite3
from datetime import date, timedelta
from typing import Any

from app import customer_book, task_report, trade_statement
from app.sales.db import audit, insert, next_no, now, one, rows, scalar, update
from app.sales.money import NeedConfirm, customer, text, ymd

VISIT = {"shop": "매장 입고", "visit": "방문", "remote": "원격", "delivery": "택배·퀵"}
STATUS = {"received": "접수", "diagnosing": "진단 중", "repairing": "수리 중", "rma_wait": "교환 대기", "completed": "완료", "closed": "인도 완료"}
DONE = ("completed", "closed")
RMA = {"none": "없음", "collected": "고객 회수", "sent": "컴퓨존 발송", "received": "교환품 입고", "reinstalled": "재설치 완료"}
PC_PARTS = ("CPU", "메인보드", "메모리", "그래픽카드", "SSD", "HDD", "케이스", "파워", "쿨러")
NOT_DEVICE = ("조립비", "할인", "기술지원", "세팅", "설치", "배송", "작업", "공임", "운송", "택배", "퀵")
MAX_UNITS = 100


def warranty_end(start: str, months: int) -> str:
    """납품일 + N개월(그날까지 보증). 없는 날짜는 그달 말일(1/31 + 1개월 → 2월 말, 2/29 + 12개월 → 2/28)."""
    d = date.fromisoformat(start)
    y, m = divmod(d.year * 12 + d.month - 1 + months, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1])).isoformat()


def suggest_assets(st: dict[str, Any]) -> list[dict[str, Any]]:
    """명세서 품목 → 보증 등록할 장비 후보. 작업내역서에서 온 명세서는 기본으로 고르지 않는다."""
    on = not st.get("task_report_id")
    parts, singles, last = [], [], None
    for it in st.get("items") or []:
        cat, name, qty, price = text(it.get("category"), 40), text(it.get("name")), int(it.get("qty") or 1), int(it.get("unit_price") or 0)
        if price < 0 or any(w in cat for w in NOT_DEVICE):
            continue
        comp = {"category": cat, "name": name, "qty": qty}
        if any(cat.startswith(p) for p in PC_PARTS):
            parts.append(comp)
        elif price == 0 and last is not None:  # Apple · 노트북: 제품 한 줄 + 금액 0 인 세부사양 줄
            last["components"].append(comp)
        elif price > 0 and not any(w in name for w in ("출장", "조립비", "설치비", "세팅비", "배송비")):
            last = {"on": on, "name": name, "count": min(qty, MAX_UNITS), "components": []}
            singles.append(last)
    out = []
    kinds = {p["category"] for p in parts}
    if len(kinds) >= 3 or ("CPU" in kinds and "메인보드" in kinds):
        # 대수는 CPU 줄 수량. 다른 부품 수량이 그 배수가 아니면 한 대로 본다.
        n = sum(p["qty"] for p in parts if p["category"] == "CPU") or 1
        if n > MAX_UNITS or any(p["qty"] % n for p in parts):
            n = 1
        title = text(st.get("title"), 120)
        out.append({"on": on, "name": title or "조립 PC", "count": n, "components": [{**p, "qty": p["qty"] // n} for p in parts]})
    else:
        out += [{"on": on, "name": p["name"], "count": min(p["qty"], MAX_UNITS), "components": []} for p in parts]
    for s in singles:  # 세부사양 수량은 전체 수량으로 적혀 있을 수 있다
        n = s["count"]
        s["components"] = [{**p, "qty": p["qty"] // n if p["qty"] % n == 0 else p["qty"]} for p in s["components"]]
    return out + singles


def _components(items: Any) -> list[dict[str, Any]]:
    out = []
    for p in (items if isinstance(items, list) else [])[:60]:
        if isinstance(p, dict) and text(p.get("name")):
            out.append({"category": text(p.get("category"), 40), "name": text(p.get("name")), "qty": max(1, int(p.get("qty") or 1)), "serial_no": text(p.get("serial_no"), 80)})
    return out


def _months(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError) as e:
        raise ValueError("보증 개월 수를 확인해 주세요.") from e
    if not 0 <= n <= 120:
        raise ValueError("보증 개월 수는 0 ~ 120 으로 적어 주세요.")
    return n


def add_assets(c: sqlite3.Connection, data: dict[str, Any], sale: dict[str, Any] | None = None) -> list[int]:
    """장비 등록. count 대수만큼 따로 만들고 serials 를 순서대로 나눠 준다. sale 이 없으면 예전에 판 장비를 직접 넣는 것(도입일 전도 됨)."""
    cust = {"id": sale["customer_id"], "name": sale["customer_name"]} if sale else customer(text(data.get("customer_id"), 80))
    name = text(data.get("name"))
    if not name:
        raise ValueError("장비 이름을 적어 주세요.")
    count = int(data.get("count") or 1)
    if not 1 <= count <= MAX_UNITS:
        raise ValueError(f"대수는 1 ~ {MAX_UNITS} 로 적어 주세요.")
    day = ymd(data.get("delivered_date") or (sale or {}).get("sale_date"), "납품일")
    months = _months(data.get("warranty_months", 12))
    serials = [text(s, 80) for s in data.get("serials") or [] if text(s, 80)]
    if len(serials) > count:
        raise ValueError(f"{name}: 시리얼이 대수({count})보다 많습니다.")
    comps = _components(data.get("components"))
    ids = []
    for i in range(count):
        aid = insert(c, "assets", {
            "asset_code": next_no(c, "assets", "asset_code", "A", day), "customer_id": cust["id"], "customer_name": cust["name"],
            "sale_id": sale["id"] if sale else None, "name": name, "serial_no": serials[i] if i < len(serials) else "", "location": text(data.get("location"), 120),
            "delivered_date": day, "warranty_months": months, "warranty_end": warranty_end(day, months), "memo": text(data.get("memo"), 500),
            "created_at": now(), "updated_at": now(),
        })
        for p in comps:
            insert(c, "asset_components", {"asset_id": aid, **p})
        audit(c, "보증 등록", "asset", aid)
        ids.append(aid)
    return ids


def _asset(c: sqlite3.Connection, aid: int) -> dict[str, Any]:
    a = one(c, "SELECT * FROM assets WHERE id=?", (aid,))
    if not a:
        raise LookupError("장비를 찾을 수 없습니다.")
    return a


def edit_asset(c: sqlite3.Connection, aid: int, data: dict[str, Any]) -> None:
    a = _asset(c, aid)
    if a["status"] == "cancelled":
        raise ValueError("매출이 취소된 장비는 고칠 수 없습니다.")
    day, months = ymd(data.get("delivered_date"), "납품일"), _months(data.get("warranty_months"))
    name = text(data.get("name"))
    if not name:
        raise ValueError("장비 이름을 적어 주세요.")
    new = {"name": name, "serial_no": text(data.get("serial_no"), 80), "location": text(data.get("location"), 120), "delivered_date": day,
           "warranty_months": months, "warranty_end": warranty_end(day, months), "memo": text(data.get("memo"), 500),
           "status": "retired" if data.get("retired") else "active"}
    update(c, "assets", aid, {**new, "updated_at": now()})
    c.execute("DELETE FROM asset_components WHERE asset_id=?", (aid,))
    for p in _components(data.get("components")):
        insert(c, "asset_components", {"asset_id": aid, **p})
    changed = {k: a[k] for k in new if a[k] != new[k]}
    audit(c, "장비 수정", "asset", aid, changed)


def cancel_assets_of_sale(c: sqlite3.Connection, sale_id: int, force: bool) -> None:
    """매출을 취소할 때 같이 부른다. AS 이력이 있으면 먼저 물어본다."""
    n = scalar(c, "SELECT COUNT(*) FROM as_tickets t JOIN assets a ON a.id=t.asset_id WHERE a.sale_id=? AND a.status<>'cancelled'", (sale_id,))
    if n and not force:
        raise NeedConfirm(f"이 매출로 등록한 장비에 AS 기록이 {n}건 있습니다. 취소하면 그 장비의 보증도 취소됩니다(AS 기록은 남습니다). 계속할까요?")
    for a in rows(c, "SELECT id FROM assets WHERE sale_id=? AND status<>'cancelled'", (sale_id,)):
        update(c, "assets", a["id"], {"status": "cancelled", "updated_at": now()})
        audit(c, "매출 취소로 보증 취소", "asset", a["id"])


def asset_list(c: sqlite3.Connection) -> list[dict[str, Any]]:
    today = date.today()
    names = {x["id"]: x["name"] for x in customer_book.list_customers()}
    count = {r["asset_id"]: r["n"] for r in rows(c, "SELECT asset_id, COUNT(*) AS n FROM as_tickets WHERE asset_id IS NOT NULL GROUP BY asset_id")}
    comps: dict[int, list[dict[str, Any]]] = {}
    for p in rows(c, "SELECT asset_id, category, name, qty, serial_no FROM asset_components ORDER BY id"):
        comps.setdefault(p.pop("asset_id"), []).append(p)
    out = rows(c, "SELECT a.*, s.doc_no AS sale_no FROM assets a LEFT JOIN sales s ON s.id=a.sale_id ORDER BY a.delivered_date DESC, a.id DESC")
    for a in out:
        a["customer_name"] = names.get(a["customer_id"], a["customer_name"])
        a["days_left"] = (date.fromisoformat(a["warranty_end"]) - today).days
        a["tickets"] = count.get(a["id"], 0)
        a["components"] = comps.get(a["id"], [])
    return out


def in_warranty(asset: dict[str, Any] | None, receipt_date: str) -> bool:
    return bool(asset and asset["status"] == "active" and asset["delivered_date"] <= receipt_date <= asset["warranty_end"])


def save_ticket(c: sqlite3.Connection, data: dict[str, Any], tid: int | None = None) -> int:
    old = one(c, "SELECT * FROM as_tickets WHERE id=?", (tid,)) if tid else None
    if tid and not old:
        raise LookupError("AS 접수를 찾을 수 없습니다.")
    day = ymd(data.get("receipt_date"), "접수일")
    asset = _asset(c, int(data["asset_id"])) if data.get("asset_id") else None
    cust = customer(text(data.get("customer_id"), 80))
    if asset and asset["customer_id"] != cust["id"]:
        raise ValueError("고른 장비가 이 거래처의 장비가 아닙니다.")
    if asset and asset["status"] == "cancelled" and (not old or old["asset_id"] != asset["id"]):
        raise ValueError("매출이 취소된 장비입니다.")
    if not text(data.get("symptom")):
        raise ValueError("증상이나 요청 내용을 적어 주세요.")
    status, visit, rma = text(data.get("status") or "received"), text(data.get("visit_type") or "shop"), text(data.get("rma_status") or "none")
    if status not in STATUS or visit not in VISIT or rma not in RMA:
        raise ValueError("진행 상태를 다시 골라 주세요.")
    free, reason = bool(data.get("is_free")), text(data.get("free_reason"))
    if free != in_warranty(asset, day) and not reason:
        raise ValueError("보증 기간과 다르게 정했습니다. 사유를 적어 주세요(예: 고객 과실, 서비스 제공)." if asset
                         else "등록된 장비 없이 무상으로 처리하려면 사유를 적어 주세요.")
    completed = ymd(data.get("completed_date"), "완료일", blank=True) or (date.today().isoformat() if status in DONE else "")
    if status in DONE and completed < day:
        raise ValueError("완료일이 접수일보다 앞설 수 없습니다.")
    rec = {"customer_id": cust["id"], "customer_name": cust["name"], "contact": text(data.get("contact"), 80), "asset_id": asset["id"] if asset else None,
           "device_text": text(data.get("device_text")), "receipt_date": day, "visit_type": visit, "symptom": text(data.get("symptom"), 1000),
           "action_taken": text(data.get("action_taken"), 2000), "technician": text(data.get("technician"), 40), "is_free": int(free), "free_reason": reason,
           "status": status, "rma_status": rma, "rma_item": text(data.get("rma_item")), "rma_no": text(data.get("rma_no"), 60),
           "completed_date": completed if status in DONE else "", "memo": text(data.get("memo"), 1000), "updated_at": now()}
    if old:
        update(c, "as_tickets", tid, rec)
    else:
        tid = insert(c, "as_tickets", {**rec, "ticket_no": next_no(c, "as_tickets", "ticket_no", "AS", day), "created_at": now()})
        audit(c, "접수", "ticket", tid)
    if old and old["status"] != status:
        audit(c, f"상태: {STATUS[old['status']]} → {STATUS[status]}", "ticket", tid)
    if (old["rma_status"] if old else "none") != rma:
        audit(c, f"불량교환: {RMA[old['rma_status'] if old else 'none']} → {RMA[rma]}", "ticket", tid)
    if old and old["is_free"] != rec["is_free"]:
        audit(c, "무상으로 변경" if free else "유상으로 변경", "ticket", tid, reason)
    return tid


def delete_ticket(c: sqlite3.Connection, tid: int) -> None:
    t = one(c, "SELECT * FROM as_tickets WHERE id=?", (tid,))
    if not t:
        raise LookupError("AS 접수를 찾을 수 없습니다.")
    if t["task_report_id"] and task_report.get_task_report(t["task_report_id"]):
        raise ValueError("작업내역서가 연결된 접수는 지울 수 없습니다. 먼저 작업내역서 연결을 푸세요.")
    c.execute("DELETE FROM as_tickets WHERE id=?", (tid,))
    audit(c, "접수 삭제", "ticket", tid, {k: t[k] for k in ("ticket_no", "customer_name", "symptom", "receipt_date")})


def ticket_list(c: sqlite3.Connection) -> list[dict[str, Any]]:
    """연결된 작업내역서 · 명세서 · 매출 상태는 저장하지 않고 볼 때마다 찾는다."""
    names = {x["id"]: x["name"] for x in customer_book.list_customers()}
    reports = {r.get("id"): r for r in task_report.load_task_reports()}
    stmts = {s["task_report_id"]: s for s in trade_statement.load_statements() if s.get("task_report_id")}
    sales = {r["statement_id"]: r["doc_no"] for r in rows(c, "SELECT statement_id, doc_no FROM sales WHERE status='confirmed' AND kind='sale'")}
    logs: dict[str, list[dict[str, Any]]] = {}
    for lg in rows(c, "SELECT ref_id, at, action, detail FROM audit_log WHERE ref_type='ticket' ORDER BY id"):
        logs.setdefault(lg.pop("ref_id"), []).append(lg)
    today = date.today()
    out = rows(c, """SELECT t.*, a.name AS asset_name, a.asset_code, a.serial_no AS asset_serial, a.warranty_end FROM as_tickets t
                     LEFT JOIN assets a ON a.id=t.asset_id ORDER BY t.receipt_date DESC, t.id DESC""")
    for t in out:
        t["customer_name"] = names.get(t["customer_id"], t["customer_name"])
        t["days"] = (today - date.fromisoformat(t["receipt_date"])).days if t["status"] not in DONE else 0
        rep = reports.get(t["task_report_id"])
        st = stmts.get(t["task_report_id"]) if rep else None
        t["report"] = {"doc_no": rep.get("doc_no", ""), "total": int(rep.get("total_cost") or 0)} if rep else None
        t["statement"] = {"id": st["id"], "doc_no": st.get("doc_no", ""), "total": st.get("total", 0), "sale_no": sales.get(st["id"], "")} if st else None
        t["log"] = logs.get(str(t["id"]), [])
    return out


def report_choices(c: sqlite3.Connection, customer_id: str) -> list[dict[str, Any]]:
    """이 거래처(상호 일치)의 작업내역서 중 아직 다른 접수에 연결하지 않은 것."""
    name = customer(customer_id)["name"]
    used = {r["task_report_id"] for r in rows(c, "SELECT task_report_id FROM as_tickets WHERE task_report_id<>''")}
    return [{"id": r["id"], "doc_no": r.get("doc_no", ""), "date": r.get("receipt_date", ""), "total": int(r.get("total_cost") or 0),
             "device": r.get("device_model", ""), "symptoms": text(r.get("symptoms"), 80)}
            for r in task_report.load_task_reports() if text(r.get("customer_name")) == name and r.get("id") not in used]


def link_report(c: sqlite3.Connection, tid: int, report_id: str) -> None:
    """report_id 가 비면 연결을 푼다. 작업내역서 자체는 건드리지 않는다."""
    t = one(c, "SELECT * FROM as_tickets WHERE id=?", (tid,))
    if not t:
        raise LookupError("AS 접수를 찾을 수 없습니다.")
    if report_id:
        if not task_report.get_task_report(report_id):
            raise LookupError("작업내역서를 찾을 수 없습니다.")
        if one(c, "SELECT 1 FROM as_tickets WHERE task_report_id=? AND id<>?", (report_id, tid)):
            raise ValueError("다른 접수에 이미 연결된 작업내역서입니다.")
    update(c, "as_tickets", tid, {"task_report_id": report_id, "updated_at": now()})
    audit(c, "작업내역서 연결" if report_id else "작업내역서 연결 해제", "ticket", tid)


def make_report(c: sqlite3.Connection, tid: int, tasks: Any) -> dict[str, Any]:
    """접수 내용으로 작업내역서를 만들고 연결한다. 비용이 있으면 거래명세서까지 생겨 [매출 확정] 대기 목록에 뜬다."""
    t = one(c, "SELECT * FROM as_tickets WHERE id=?", (tid,))
    if not t:
        raise LookupError("AS 접수를 찾을 수 없습니다.")
    if t["task_report_id"] and task_report.get_task_report(t["task_report_id"]):
        raise ValueError("이미 작업내역서가 연결돼 있습니다.")
    clean = []
    for x in tasks if isinstance(tasks, list) else []:
        if text(x.get("description")) or text(x.get("parts")):
            cost = int(str(x.get("cost") or 0).replace(",", "") or 0)
            if cost < 0:
                raise ValueError("비용은 0원 이상으로 적어 주세요.")
            clean.append({"no": len(clean) + 1, "description": text(x.get("description")), "parts": text(x.get("parts")), "cost": cost})
    if not clean:
        raise ValueError("작업 내용을 한 줄 이상 적어 주세요.")
    if t["is_free"] and any(x["cost"] for x in clean):
        raise ValueError("무상으로 접수한 건입니다. 비용을 받으려면 접수에서 유상으로 바꿔 주세요.")
    cust = customer(t["customer_id"])
    asset = _asset(c, t["asset_id"]) if t["asset_id"] else None
    rep = task_report.create_task_report({
        "receipt_date": t["receipt_date"], "customer_name": cust["name"], "customer_phone": t["contact"] or cust.get("phone", ""),
        "customer_address": cust.get("address", ""), "customer_email": cust.get("email", ""),
        "device_model": asset["name"] if asset else t["device_text"], "serial_number": asset["serial_no"] if asset else "",
        "purchase_date": asset["delivered_date"] if asset else "", "symptoms": t["symptom"], "tasks": clean, "task_rows": max(5, len(clean)),
        "status": "완료" if t["status"] in DONE else "수리중", **({"technician": t["technician"]} if t["technician"] else {}),
        **({"expected_date": t["completed_date"]} if t["completed_date"] else {}),
    })
    # 무상(0원)은 명세서를 만들지 않는다. 나중에 작업내역서를 고쳐 저장하면 그때 기존 규칙대로 생긴다.
    st = trade_statement.sync_from_task_report(rep) if any(x["cost"] for x in clean) else None
    update(c, "as_tickets", tid, {"task_report_id": rep["id"], "updated_at": now()})
    audit(c, "작업내역서 만들기", "ticket", tid, rep["doc_no"])
    return {"report_no": rep["doc_no"], "statement_no": st["doc_no"] if st else ""}


def alerts(c: sqlite3.Connection) -> dict[str, Any]:
    today = date.today()
    soon = (today + timedelta(days=30)).isoformat()
    assets = [a for a in asset_list(c) if a["status"] == "active" and today.isoformat() <= a["warranty_end"] <= soon]
    tickets = [t for t in ticket_list(c) if t["status"] not in DONE]
    keep = ("id", "asset_code", "customer_name", "name", "warranty_end", "days_left")
    return {
        "expiring": sorted([{k: a[k] for k in keep} for a in assets], key=lambda a: a["warranty_end"]),
        "open_tickets": [{k: t[k] for k in ("id", "ticket_no", "customer_name", "symptom", "status", "days", "is_free", "rma_status")} for t in tickets],
    }
