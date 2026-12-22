# -*- coding: utf-8 -*-
"""판매관리 화면(/sales)과 API(/api/sales/*).

open_api 는 로그인 전에도 쓰는 것(상태 · PIN), api 는 전부 로그인이 필요하다. 장부 자료는 반드시 api 쪽에 둔다
(기존 /api/doc/download 등에는 잠금이 없다).
"""
from __future__ import annotations

import functools
import re
import sqlite3
from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response

from app import customer_book, mail_send, trade_statement
from app.quote_info import load_quote_info
from app.sales import auth, db, exports, handoff, money, service

open_api = APIRouter(prefix="/api/sales", dependencies=[Depends(auth.check_origin)])
api = APIRouter(prefix="/api/sales", dependencies=[Depends(auth.require)])
EXT = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "pdf": "application/pdf", "csv": "text/csv; charset=utf-8"}


def guard(fn):
    """규칙 위반(ValueError) → 400, 없음 → 404, 한 번 더 확인 → 409."""
    @functools.wraps(fn)
    def run(*a, **k):
        try:
            return fn(*a, **k)
        except money.NeedConfirm as e:
            raise HTTPException(status_code=409, detail={"code": "confirm", "message": str(e)}) from e
        except LookupError as e:
            raise HTTPException(status_code=404, detail=str(e).strip("'")) from e
        except (ValueError, TypeError, AttributeError, OverflowError) as e:
            msg = str(e) if type(e) is ValueError and re.search("[가-힣]", str(e)) else "입력한 값을 확인해 주세요."
            raise HTTPException(status_code=400, detail=msg) from e
        except sqlite3.IntegrityError as e:
            raise HTTPException(status_code=409, detail="다른 PC 에서 먼저 처리했습니다. 화면을 새로 고쳐 주세요.") from e
        except sqlite3.OperationalError as e:
            raise HTTPException(status_code=503, detail=f"장부 파일을 쓸 수 없습니다. 잠시 뒤 다시 해 주세요. ({e})") from e
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
    return run


def _range(start: str, end: str) -> tuple[str, str]:
    a, b = money.ymd(start, "시작일"), money.ymd(end, "끝일")
    if a > b:
        raise ValueError("시작일이 끝일보다 늦습니다.")
    return a, b


# ── 잠금 ───────────────────────────────────────────────────
@open_api.get("/state")
@guard
def api_state(request: Request):
    return {"has_pin": auth.has_pin(), "logged_in": auth.logged_in(request), "local": auth.is_local(request)}


@open_api.post("/login")
@guard
def api_login(request: Request, response: Response, data: dict = Body(...)):
    auth.login(request, response, str(data.get("pin") or ""))
    return {"ok": True}


@open_api.post("/pin")
@guard
def api_pin(request: Request, response: Response, data: dict = Body(...)):
    auth.set_pin(request, response, str(data.get("pin") or ""))
    return {"ok": True}


@open_api.post("/logout")
@guard
def api_logout(request: Request, response: Response):
    auth.logout(request, response)
    return {"ok": True}


# ── 홈 · 설정 ──────────────────────────────────────────────
@api.get("/home")
@guard
def api_home():
    today = date.today().isoformat()
    pending = money.pending_statements()
    with db.read() as c:
        first, _last = money.month_range(today[:7])
        changed = [s["doc_no"] for s in money.sale_list(c, "0000-01-01", "9999-12-31") if s["changed"]]
        result = {
            "today": money.report(c, today, today), "month": money.report(c, first, today), "pending": len(pending["items"]),
            "changed": changed, **service.alerts(c),
        }
    parts = money.partners()
    result["overdue"] = [p for p in parts if p["aging"]["d30"] + p["aging"]["d60"] + p["aging"]["d90"] > 0][:10]
    return result


@api.get("/setup")
@guard
def api_setup():
    with db.read() as c:
        return {
            "start_date": money.start_date(c), "accounts": money.account_list(c), "expense_categories": money.EXPENSE_CATEGORIES,
            "cash_types": money.CASH_TYPES, "closings": [r["ym"] for r in db.rows(c, "SELECT ym FROM closings ORDER BY ym DESC")],
            "as": {"visit": service.VISIT, "status": service.STATUS, "rma": service.RMA, "done": service.DONE},
            "customers": [{k: x.get(k, "") for k in ("id", "name", "manager", "phone", "email")} for x in customer_book.list_customers()],
        }


@api.post("/start-date")
@guard
def api_start_date(data: dict = Body(...)):
    with db.write() as c:
        money.set_start_date(c, data.get("start_date"))
    return {"ok": True}


@api.post("/accounts")
@guard
def api_account(data: dict = Body(...)):
    with db.write() as c:
        return {"id": money.save_account(c, data, int(data.get("id") or 0) or None)}


@api.post("/closings")
@guard
def api_closing(data: dict = Body(...)):
    with db.write() as c:
        money.set_closing(c, str(data.get("ym") or ""), bool(data.get("closed")))
    return {"ok": True}


# ── 매출 ───────────────────────────────────────────────────
@api.get("/pending")
@guard
def api_pending():
    return money.pending_statements()


@api.get("/pending/{stmt_id}")
@guard
def api_pending_one(stmt_id: str):
    """확정 창에 보일 명세서 내용과 보증 등록 제안."""
    st = trade_statement.get_statement(stmt_id)
    if not st:
        raise LookupError("거래명세서를 찾을 수 없습니다.")
    with db.read() as c:
        done = db.one(c, "SELECT id FROM sales WHERE statement_id=? AND status='confirmed' AND kind='sale'", (stmt_id,))
        start = money.start_date(c)
    name = str(st.get("customer") or "").strip()
    return {"statement": {k: st.get(k) for k in ("id", "doc_no", "issue_date", "customer", "title", "items", "total", "task_report_id")},
            "customer_id": next((x["id"] for x in customer_book.list_customers() if x["name"] == name), "") if name else "",
            "sale_id": done["id"] if done else None, "before_start": bool(start) and str(st.get("issue_date") or "") < start,
            "assets": service.suggest_assets(st)}


@api.get("/handoff")
@guard
def api_handoff(request: Request):
    """메인 창 [판매처리]가 이 서버 PC 창으로 넘긴 명세서(한 번 읽으면 지워진다)."""
    return {"statement_id": handoff.take() if auth.is_local(request) else ""}


@api.post("/sales")
@guard
def api_confirm(data: dict = Body(...)):
    """매출 확정 + 보증 등록을 한 번에. 하나라도 틀리면 둘 다 저장하지 않는다."""
    with db.write() as c:
        sale_id = money.confirm_statement(c, str(data.get("statement_id") or ""), data)
        sale = money._sale(c, sale_id)
        for a in data.get("assets") or []:
            service.add_assets(c, a, sale)
        return {"id": sale_id, "doc_no": sale["doc_no"]}


@api.get("/sales")
@guard
def api_sales(start: str, end: str):
    with db.read() as c:
        return {"items": money.sale_list(c, *_range(start, end))}


@api.get("/sales/{sale_id}")
@guard
def api_sale(sale_id: int):
    with db.read() as c:
        return {**money.sale_detail(c, sale_id), "assets": db.rows(c, "SELECT id, asset_code, name, serial_no, warranty_end, status FROM assets WHERE sale_id=?", (sale_id,))}


@api.put("/sales/{sale_id}")
@guard
def api_sale_edit(sale_id: int, data: dict = Body(...)):
    with db.write() as c:
        money.edit_sale(c, sale_id, data)
    return {"ok": True}


@api.post("/sales/{sale_id}/refresh")
@guard
def api_sale_refresh(sale_id: int):
    with db.write() as c:
        money.refresh_sale(c, sale_id)
    return {"ok": True}


@api.post("/sales/{sale_id}/return")
@guard
def api_sale_return(sale_id: int, data: dict = Body(...)):
    with db.write() as c:
        return {"id": money.return_sale(c, sale_id, data)}


@api.post("/sales/{sale_id}/cancel")
@guard
def api_sale_cancel(sale_id: int, data: dict = Body(default={})):
    with db.write() as c:
        service.cancel_assets_of_sale(c, sale_id, bool(data.get("force")))
        money.cancel_sale(c, sale_id)
    return {"ok": True}


# ── 매입 · 입출금 ──────────────────────────────────────────
@api.get("/purchases")
@guard
def api_purchases(start: str, end: str):
    with db.read() as c:
        return {"items": money.purchase_list(c, *_range(start, end))}


@api.post("/purchases")
@guard
def api_purchase_save(data: dict = Body(...)):
    with db.write() as c:
        return {"id": money.save_purchase(c, data, int(data.get("id") or 0) or None)}


@api.post("/purchases/{pid}/cancel")
@guard
def api_purchase_cancel(pid: int):
    with db.write() as c:
        money.cancel_purchase(c, pid)
    return {"ok": True}


@api.get("/cash")
@guard
def api_cash(start: str, end: str):
    with db.read() as c:
        return {"items": money.cash_list(c, *_range(start, end)), "accounts": money.account_list(c)}


@api.post("/cash")
@guard
def api_cash_add(data: dict = Body(...)):
    with db.write() as c:
        return {"id": money.add_cash(c, data)}


@api.post("/cash/{cid}/cancel")
@guard
def api_cash_cancel(cid: int):
    with db.write() as c:
        money.cancel_cash(c, cid)
    return {"ok": True}


@api.get("/open-items")
@guard
def api_open_items(customer_id: str, side: str, cash_id: int = 0):
    if side not in ("ar", "ap"):
        raise ValueError("구분을 확인해 주세요.")
    with db.read() as c:
        b = money.balances(c).get(customer_id, {"ar": 0, "ap": 0})
        return {"items": money.open_items(c, customer_id, side, cash_id), "balance": b[side]}


@api.post("/cash/{cid}/allocations")
@guard
def api_allocate(cid: int, data: dict = Body(...)):
    with db.write() as c:
        picked = data.get("allocations")
        money.set_allocations(c, cid, picked if isinstance(picked, list) else money.auto_allocations(c, cid))
    return {"ok": True}


# ── 거래처 · 원장 · 보고서 ─────────────────────────────────
@api.get("/partners")
@guard
def api_partners():
    return {"items": money.partners()}


@api.put("/partners/{customer_id}")
@guard
def api_partner_save(customer_id: str, data: dict = Body(...)):
    with db.write() as c:
        money.save_partner(c, customer_id, data)
    return {"ok": True}


def _ledger(customer_id: str, side: str, start: str, end: str) -> dict:
    if side not in ("ar", "ap"):
        raise ValueError("구분을 확인해 주세요.")
    with db.read() as c:
        return money.ledger(c, customer_id, side, *_range(start, end))


@api.get("/ledger")
@guard
def api_ledger(customer_id: str, side: str, start: str, end: str):
    return _ledger(customer_id, side, start, end)


@api.get("/report")
@guard
def api_report(start: str, end: str):
    with db.read() as c:
        return money.report(c, *_range(start, end))


@api.get("/download")
@guard
def api_download(kind: str, fmt: str, start: str, end: str, customer_id: str = "", side: str = "ar"):
    if fmt not in EXT or kind not in ("ledger", "report"):
        raise ValueError("파일 형식을 확인해 주세요.")
    if kind == "ledger":
        doc = exports.ledger_doc(_ledger(customer_id, side, start, end))
    else:
        with db.read() as c:
            doc = exports.report_doc(money.report(c, *_range(start, end)))
    data = exports.pdf(doc) if fmt == "pdf" else doc[fmt]()
    name = re.sub(r'[\\/:*?"<>|\r\n]+', "_", doc["stem"]) + f".{fmt}"
    return Response(content=data, media_type=EXT[fmt],
                    headers={"Content-Disposition": f"attachment; filename=\"sales.{fmt}\"; filename*=UTF-8''{quote(name)}", "Cache-Control": "no-store"})


@api.post("/ledger/mail-draft")
@guard
def api_ledger_mail(data: dict = Body(...)):
    """거래처 원장 메일 초안. 보내기는 기존 POST /api/mail/send 를 쓴다."""
    d = _ledger(str(data.get("customer_id") or ""), str(data.get("side") or "ar"), str(data.get("start") or ""), str(data.get("end") or ""))
    doc = exports.ledger_doc(d)
    info = {**load_quote_info(), "customer_name": d["name"], "customer_manager": "", "customer_email": d["email"]}
    f = mail_send.compose_fields(info, f"{d['start']} ~ {d['end']}", 0, "", label="거래처 원장")
    f["subject"] = f"[거래처 원장] {d['name']} {d['start']} ~ {d['end']}"
    f["body"] = f["body"].replace("거래처 원장를", "거래처 원장을").replace("- 모델:", "- 기간:").replace("\n\n검토", f"\n- 잔액: {d['balance']:,}원\n\n검토")
    draft = mail_send.add_draft(doc["xlsx"](), re.sub(r'[\\/:*?"<>|]+', "_", doc["stem"]) + ".xlsx", pdf_key=doc["key"], csv_bytes=doc["csv"]())
    return {"draft_id": draft, "account": mail_send.get_account(), **f}


# ── 보증 · AS ──────────────────────────────────────────────
@api.get("/assets")
@guard
def api_assets():
    with db.read() as c:
        return {"items": service.asset_list(c)}


@api.post("/assets")
@guard
def api_asset_add(data: dict = Body(...)):
    """예전에 판 장비 직접 등록. sale_id 를 주면 확정할 때 빠뜨린 장비를 그 매출에 더한다."""
    with db.write() as c:
        sale = None
        if data.get("sale_id"):
            sale = money._live(money._sale(c, int(data["sale_id"])))
            if sale["kind"] != "sale":
                raise ValueError("반품 전표에는 장비를 등록할 수 없습니다.")
        return {"ids": service.add_assets(c, data, sale)}


@api.put("/assets/{aid}")
@guard
def api_asset_edit(aid: int, data: dict = Body(...)):
    with db.write() as c:
        service.edit_asset(c, aid, data)
    return {"ok": True}


@api.get("/tickets")
@guard
def api_tickets():
    with db.read() as c:
        return {"items": service.ticket_list(c)}


@api.post("/tickets")
@guard
def api_ticket_save(data: dict = Body(...)):
    with db.write() as c:
        return {"id": service.save_ticket(c, data, int(data.get("id") or 0) or None)}


@api.delete("/tickets/{tid}")
@guard
def api_ticket_delete(tid: int):
    with db.write() as c:
        service.delete_ticket(c, tid)
    return {"ok": True}


@api.get("/reports-for")
@guard
def api_report_choices(customer_id: str):
    with db.read() as c:
        return {"items": service.report_choices(c, customer_id)}


@api.post("/tickets/{tid}/report")
@guard
def api_ticket_report(tid: int, data: dict = Body(...)):
    """tasks 를 주면 새 작업내역서를 만들고, report_id 를 주면 있는 것을 연결한다(빈 값이면 연결 해제)."""
    with db.write() as c:
        if "tasks" in data:
            return service.make_report(c, tid, data["tasks"])
        service.link_report(c, tid, str(data.get("report_id") or ""))
    return {"ok": True}
