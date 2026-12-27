# -*- coding: utf-8 -*-
import copy
import json
import logging
import os
import re
import smtplib
import socket
import subprocess
import threading
import time
from dataclasses import asdict, replace
from datetime import date
import urllib.error
import zipfile
from pathlib import Path
from urllib.parse import quote

from fastapi import Body, Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.config import (
    APPLE_CATEGORIES,
    ASSEMBLED_CATEGORIES,
    CONSUMER_MARGIN_PERCENT,
    GAMING_PC_URL,
    PRICE_SEARCH_LIMIT,
    QUOTE_DISCLAIMER,
)
from app.excel_export import FORM_LABELS, build_excel, sample_result
from app.image_lookup import find_representative_image
from app.apple_scraper import fetch_apple_cto_live, fetch_apple_cto_options
from app.custom_builder import build_custom_quotes, get_custom_builder_options
from app import coupang_search
from app.danawa_search import find_similar as danawa_find_similar
from app.used_market import used_market_links
from app.quote_info import (
    load_quote_extras,
    set_extra_on,
    load_quote_info,
    reset_quote_info,
    save_custom_extras,
    save_extra_margin,
    save_quote_extra,
    save_quote_info,
)
from app.quote_engine import (
    QuotePart,
    apply_ram_pick,
    apply_manwon_rounding,
    apply_quote_margin,
    fetch_apple_quotes,
    fetch_assembled_quotes,
    fetch_assembled_quotes_by_price,
    fetch_notebook_quotes_by_price,
    fetch_game_pc_meta,
    fetch_game_pc_quotes,
    fetch_today_quotes,
    get_logic_steps,
    is_mac_apple_cat,
    margin_kind_label,
    today_quotes_to_dict,
)
from app.calc_window import close_calc_window, open_calc_window, open_memo_window, open_sales_window
from app import customer_book, mail_send, manual_quote, memo_book, pdf_export, quote_archive, trade_statement, wish_basket
from app import accept_guard, archive_edit, compuzone_extras, doc_csv, full_restore
from app.sales import auth as sales_auth, handoff as sales_handoff, money as sales_money
from app.sales.router import api as sales_api, open_api as sales_open_api
from app.shutdown_service import schedule_full_shutdown
from app.full_restore import RestoreGate
from app.update_service import apply_update, check_update, schedule_restart
from app.task_report import (
    _report_stem,
    backup_all_task_reports,
    build_task_report_excel,
    choose_backup_dir_dialog,
    create_task_report,
    delete_task_report,
    get_backup_dir,
    get_task_report,
    load_task_reports,
    open_in_explorer,
    set_backup_dir,
    update_task_report,
)

BASE_DIR = Path(__file__).resolve().parent.parent

app = FastAPI(title="AI PC & Apple Store 견적 추출기", version="21.09")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.get("/favicon.ico", include_in_schema=False)
def favicon_ico():
    """브라우저가 스스로 찾는 /favicon.ico (앱 창 · 작업 표시줄 아이콘). 페이지는 <link rel="icon"> 로 SVG 를 쓴다."""
    return FileResponse(BASE_DIR / "static" / "img" / "favicon.ico", media_type="image/x-icon")


@app.on_event("startup")
async def _guard_accept() -> None:
    accept_guard.install()  # 서버가 듣기 시작하기 전에(접속 하나가 끊겨도 계속 접속을 받게)


@app.on_event("startup")
def _prewarm_pdf_export() -> None:
    # 지난 서버가 비정상 종료돼 남긴 미리보기 Excel 부터 정리한다(.excel_worker.pid 에 적힌 것만)
    pdf_export.cleanup_stale_workers()
    # 견적서 미리보기(Excel → PDF)용 Excel 을 미리 띄워 예열한다(백그라운드, Excel 없으면 아무것도 안 함)
    pdf_export.prewarm(
        lambda: build_excel(sample_result(), forms=sorted(FORM_LABELS), gallery=False).getvalue()
    )


# ---------------------------------------------------------------------------
# 견적 수집 결과 공유: 화면 목록 API 가 수집한 결과를 Excel · PDF · 메일 요청이 그대로 쓴다.
# 엑셀 견적서 창은 썸네일 · 크게 보기 · 다운로드 · 이메일마다 /api/download/excel 을 부르는데,
# 매번 컴퓨존을 다시 수집하면 요청마다 약 3초가 들고, 그사이 가격이 바뀌면 카드와 견적서가 달라진다.
# ---------------------------------------------------------------------------
SHARED_RESULT_TTL_SEC = 10 * 60
_shared_results: dict[str, tuple[float, object]] = {}
_shared_lock = threading.Lock()
_shared_key_locks: dict[str, threading.Lock] = {}


def _shared_fetch(fresh: bool, fn, *args, **kwargs):
    """fresh=True(화면 목록): 항상 새로 수집해 저장한다. fresh=False(Excel · PDF): 같은 조건으로
    SHARED_RESULT_TTL_SEC 안에 수집한 결과가 있으면 그것을 쓴다. force_refresh 는 조건에서 뺀다.
    엑셀 견적서 창은 폼1~8 썸네일을 동시에 요청하므로, fresh=False 수집은 조건별 잠금으로 한 번만 한다.
    화면 목록(fresh=True)은 잠금 없이 예전처럼 바로 수집한다."""
    key_kwargs = {k: v for k, v in kwargs.items() if k != "force_refresh"}
    key = json.dumps([fn.__name__, args, key_kwargs], ensure_ascii=False, sort_keys=True, default=str)

    def _fetch_and_store():
        result = fn(*args, **kwargs)
        now = time.time()
        with _shared_lock:
            for k in [k for k, (at, _) in _shared_results.items() if now - at >= SHARED_RESULT_TTL_SEC]:
                _shared_results.pop(k, None)
            _shared_results[key] = (now, result)
        return result

    if fresh:
        return copy.deepcopy(_fetch_and_store())
    with _shared_lock:
        key_lock = _shared_key_locks.setdefault(key, threading.Lock())
    with key_lock:
        with _shared_lock:
            hit = _shared_results.get(key)
        if hit and time.time() - hit[0] < SHARED_RESULT_TTL_SEC:
            return copy.deepcopy(hit[1])
        return copy.deepcopy(_fetch_and_store())


templates = Jinja2Templates(directory=BASE_DIR / "templates")


def asset_v(rel_path: str) -> str:
    """정적 파일 캐시 무효화용 버전(?v=). 파일 수정 시각을 쓰므로 JS · CSS 를 고치면 자동으로 바뀐다.
    손으로 적던 ?v= 값을 안 올려 앱 창이 예전 app.js 를 계속 쓰던 문제를 막는다."""
    try:
        return str(int((BASE_DIR / "static" / rel_path).stat().st_mtime))
    except OSError:
        return "0"


templates.env.globals["asset_v"] = asset_v

# 판매관리(app/sales/): 장부 · 보증 · AS. 로그인(PIN)이 필요한 API 는 모두 sales_api 쪽에 있다.
app.include_router(sales_open_api)
app.include_router(sales_api)
app.add_middleware(RestoreGate)  # ♻️ 자료 복구 중에는 다른 요청을 막는다


def get_lan_ip() -> str:
    """실행 중인 컴퓨터의 로컬 네트워크(LAN) IPv4 주소 반환"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"


@app.get("/api/server-info")
def api_server_info():
    """로컬 및 네트워크 접근 URL 반환"""
    lan_ip = get_lan_ip()
    port = 8090
    return {
        "local_url": f"http://127.0.0.1:{port}/",
        "network_url": f"http://{lan_ip}:{port}/",
        "lan_ip": lan_ip,
        "port": port,
    }


def _extra_label(
    include_monitor: bool,
    include_keyboard: bool,
    include_ram32: bool = False,
    include_setup: bool = False,
    is_apple: bool = False,
    apple_cat: str = "",
) -> str:
    parts: list[str] = []
    if is_apple:
        if is_mac_apple_cat(apple_cat) and not include_setup:
            parts.append("초기세팅비제외")
        return ("_" + "_".join(parts)) if parts else ""
    if not include_monitor:
        parts.append("모니터제외")
    if not include_keyboard:
        parts.append("무선키보드제외")
    if not include_setup:
        parts.append("초기세팅비제외")
    if include_ram32:
        parts.append("RAM변경")
    return ("_" + "_".join(parts)) if parts else ""


def _strip_margin_label(filename: str) -> str:
    """21.07 까지 만든 견적서 이름에 든 마진 구분(_소비자견적 · _원가견적 · _마진10)을 뺀다. 파일이 고객에게 나갈 때 쓴다."""
    return re.sub(r"_(?:소비자견적|원가견적|마진\d+)(?=[_.]|$)", "", filename)


# 카드 한 건을 서식 하나로 뽑을 때의 시트 이름(공백 3칸 포함, 폼1 제목과 같다).
SINGLE_SHEET_TITLE = "견   적   서"


def _parse_forms(forms: str) -> list[int]:
    """'1,3' → [1, 3]. 비어 있으면 [] (전체). 1~8 밖의 값은 400."""
    if not (forms or "").strip():
        return []
    picked: list[int] = []
    for token in forms.split(","):
        token = token.strip()
        if not token:
            continue
        if not token.isdigit() or int(token) not in FORM_LABELS:
            raise HTTPException(status_code=400, detail=f"서식 번호가 올바르지 않습니다: {token}")
        n = int(token)
        if n not in picked:
            picked.append(n)
    return picked


@app.get("/", response_class=HTMLResponse)
def landing(request: Request):
    lan_ip = get_lan_ip()
    port = 8090
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "today": date.today().isoformat(),
            "logic_steps": get_logic_steps(),
            "quote_disclaimer": QUOTE_DISCLAIMER,
            "apple_categories": APPLE_CATEGORIES,
            "lan_ip": lan_ip,
            "port": port,
            "network_url": f"http://{lan_ip}:{port}/",
            "local_url": f"http://127.0.0.1:{port}/",
        },
    )


@app.get("/manual", response_class=HTMLResponse)
def manual(request: Request):
    """사용설명서 — 상단 메뉴에서 연다."""
    return templates.TemplateResponse(request, "사용설명서.html", {})


@app.get("/calc", response_class=HTMLResponse)
def calc_page(request: Request):
    """독립 창으로 띄우는 계산기. 메인 견적 창 밖으로 옮길 수 있다."""
    return templates.TemplateResponse(request, "calc.html", {})


@app.post("/api/calc/open")
def api_calc_open(request: Request, payload: dict = Body(default={})):
    """견적 --app 창과 별도 프로세스로 계산기를 연다. 모든 버튼이 보이게 크기를 고정한다."""
    base = str(request.base_url).rstrip("/")
    theme = "dark" if payload.get("theme") == "dark" else "light"  # 🌓 계산기 창은 전용 프로필이라 테마를 주소로 넘긴다
    result = open_calc_window(
        f"{base}/calc?theme={theme}",
        left=int(payload.get("left") or 80),
        top=int(payload.get("top") or 80),
        width=int(payload.get("width") or 280),
        height=int(payload.get("height") or 540),
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail="계산기 창을 열 브라우저를 찾지 못했습니다.")
    return result


@app.get("/memo", response_class=HTMLResponse)
def memo_page(request: Request):
    """🗒️ 메모장 — 계산기처럼 독립 창으로 띄운다(크기 조절 가능)."""
    return templates.TemplateResponse(request, "memo.html", {})


@app.get("/sales", response_class=HTMLResponse)
def sales_page(request: Request):
    """판매관리 화면. 자료는 PIN 을 넣어야 /api/sales/* 에서 받는다."""
    return templates.TemplateResponse(request, "sales.html", {})


@app.post("/api/sales-window/open")
def api_sales_window_open(request: Request, payload: dict = Body(default={})):
    """서버 PC 에서 누르면 별도 창으로 연다. 다른 PC 에서 누르면 409 → 화면이 그 PC 의 새 창으로 /sales 를 연다."""
    sales_auth.check_origin(request)
    if not sales_auth.is_local(request):
        raise HTTPException(status_code=409, detail="다른 PC")
    sales_handoff.put(str(payload.get("statement_id") or ""))  # [판매처리]: 창이 앞으로 나오면 이 명세서의 확정 창을 연다
    # 주소를 127.0.0.1 로 고정해야 종료 정리(--app=http://127.0.0.1:8090)가 이 창을 찾는다
    theme = "dark" if payload.get("theme") == "dark" else "light"  # 창마다 브라우저 프로필이 달라 테마를 주소로 넘긴다
    if not open_sales_window(f"http://127.0.0.1:{request.url.port or 8090}/sales?theme={theme}").get("ok"):
        raise HTTPException(status_code=400, detail="창을 열 브라우저를 찾지 못했습니다.")
    return {"ok": True}


@app.post("/api/memo/open")
def api_memo_open(request: Request, payload: dict = Body(default={})):
    """메인 --app 창과 별도 프로세스로 메모장 창을 연다. 실패하면 화면이 window.open 으로 대신 연다."""
    base = str(request.base_url).rstrip("/")
    result = open_memo_window(
        f"{base}/memo",
        left=int(payload.get("left") or 120),
        top=int(payload.get("top") or 80),
        width=int(payload.get("width") or 448),
        height=int(payload.get("height") or 550),
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail="메모장 창을 열 브라우저를 찾지 못했습니다.")
    return result


@app.get("/api/logic")
def api_logic():
    return {"steps": get_logic_steps()}



@app.get("/api/used/links")
def api_used_links(q: str = "", cpu: str = "", gpu: str = "", kind: str = ""):
    model = (q or "").strip()
    cpu_name = (cpu or "").strip()
    gpu_name = (gpu or "").strip()
    if not (model or cpu_name or gpu_name):
        raise HTTPException(status_code=400, detail="검색어(q) 또는 CPU/그래픽카드가 필요합니다.")
    try:
        return used_market_links(model, cpu=cpu_name, gpu=gpu_name, kind=(kind or "").strip())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e





@app.get("/api/danawa/similar")
def api_danawa_similar(
    cpu: str = "",
    gpu: str = "",
    ram: str = "",
    ram_qty: int = 1,
    ssd: str = "",
    ssd_qty: int = 1,
    model: str = "",
    price: int = 0,
):
    """컴퓨존 견적의 CPU · 그래픽카드 · RAM · SSD 기준으로 다나와에서 가장 비슷한 완제품 PC 목록"""
    try:
        return danawa_find_similar(
            cpu=cpu, gpu=gpu, ram=ram, ram_qty=ram_qty, ssd=ssd, ssd_qty=ssd_qty, model=model, price=price
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise HTTPException(status_code=502, detail=f"다나와 검색에 실패했습니다: {e}") from e


@app.get("/api/coupang/link")
def api_coupang_link(
    cpu: str = "",
    gpu: str = "",
    ram: str = "",
    ram_qty: int = 1,
    ssd: str = "",
    ssd_qty: int = 1,
    model: str = "",
):
    """컴퓨존 견적의 CPU · 그래픽카드로 만든 쿠팡 일반 검색 주소(파트너스 API 는 쓰지 않는다)."""
    try:
        return coupang_search.search_link(
            cpu=cpu, gpu=gpu, ram=ram, ram_qty=ram_qty, ssd=ssd, ssd_qty=ssd_qty, model=model
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@app.get("/api/update/check")
def api_update_check():
    """GitHub 원격 저장소에 새 커밋이 있는지 확인"""
    return check_update()


@app.post("/api/update/apply")
def api_update_apply(payload: dict | None = Body(None)):
    """승인 후 프로젝트 갱신. force = 백업하고 최신 버전으로 맞추기(확인 때 받은 head · target 을 같이 보냄)"""
    p = payload or {}
    return apply_update(p.get("force") is True, str(p.get("head") or ""), str(p.get("target") or ""))


@app.post("/api/update/restart")
def api_update_restart():
    """의존성 확인 후 서버 재시작 (update.bat restart)"""
    return schedule_restart()


@app.post("/api/shutdown")
def api_shutdown():
    """백엔드 종료 · 포트 정리 · 캐시 삭제 · 앱 브라우저 창 닫기"""
    schedule_full_shutdown(delay_sec=0.5)
    return {
        "ok": True,
        "message": "서버 종료를 시작했습니다. 포트 정리·캐시 삭제·브라우저 닫기를 진행합니다.",
    }


@app.get("/api/today")
def api_today(monitor: int = 0, keyboard: int = 0, ram32: int = 0, setup: int = 0):
    # ram32=1: 메인창 🧠 RAM 에서 고른 메모리로 메모리 줄을 바꾼다(수집 결과 캐시와 따로, 받은 뒤에 적용)
    result = _shared_fetch(True, fetch_today_quotes,
        include_monitor=bool(monitor),
        include_keyboard=bool(keyboard),
        include_setup=bool(setup),
    )
    return today_quotes_to_dict(_ram_pick(result, ram32))


@app.get("/api/today/{tier_key}")
def api_today_tier(
    tier_key: str, monitor: int = 0, keyboard: int = 0, ram32: int = 0, setup: int = 0
):
    try:
        result = _shared_fetch(True, fetch_today_quotes,
            tier_key=tier_key,
            include_monitor=bool(monitor),
            include_keyboard=bool(keyboard),
            include_setup=bool(setup),
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return today_quotes_to_dict(_ram_pick(result, ram32))


@app.get("/api/quote-info")
def api_quote_info_get():
    return load_quote_info()


@app.post("/api/quote-info")
def api_quote_info_save(info: dict = Body(...)):
    return save_quote_info(info)


def _ram_pick(result, ram32=None):
    """🧠 RAM 카드별 선택(완제품 상품 번호마다 저장)을 적용한다(완제품 · 금액대별 조립PC 전용).
    선택이 카드마다 저장돼 있으므로 화면이 보내는 ram32 값과 상관없이 늘 적용한다(수집 결과 캐시 밖에서)."""
    return apply_ram_pick(result)


# 메인창 상단 추가 품목: 🖥️ 모니터 · ⌨️ 키.마(모든 카드) · 🧠 RAM(카드별) · 🛠️ 세팅비(입력 금액). app_settings.json 의 quote_extras
@app.get("/api/quote-extras")
def api_quote_extras_get():
    return {"extras": load_quote_extras()}


@app.post("/api/quote-extras-margin")
def api_quote_extras_margin(body: dict = Body(...)):
    """메인창 ③ 줄의 모니터 · 키.마 공용 마진율(%). 마진은 다운로드 때 붙으므로 수집 결과 캐시는 그대로 쓴다"""
    return {"extras": save_extra_margin(body.get("margin"))}


@app.post("/api/quote-extras-toggle")
def api_quote_extras_toggle(body: dict = Body(...)):
    """메인창 ③ 줄 버튼: 고른 품목은 그대로 두고 견적에 넣기/빼기만 바꾼다"""
    try:
        extras = set_extra_on(str(body.get("kind") or ""), bool(body.get("on")), body.get("product_no"),
                              body.get("index"), str(body.get("name") or ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    with _shared_lock:
        _shared_results.clear()
    return {"extras": extras}


@app.post("/api/quote-extras-custom")
def api_quote_extras_custom(body: dict = Body(...)):
    """➕ 추가옵션 창의 사용자 추가 품목(품명 · 단가 · 수량) 전체. 모든 카드 견적에 품목 줄로 들어간다"""
    try:
        extras = save_custom_extras(body.get("items"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    with _shared_lock:
        _shared_results.clear()
    return {"extras": extras}


@app.post("/api/quote-extras/{kind}")
def api_quote_extras_save(kind: str, item: dict = Body(...)):
    try:
        extras = save_quote_extra(kind, item, item.get("product_no"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    # 추가 품목 모델 · 금액이 바뀌었으니 Excel 용으로 재사용하던 수집 결과를 버린다
    with _shared_lock:
        _shared_results.clear()
    return {"extras": extras}


@app.delete("/api/quote-extras/{kind}")
def api_quote_extras_delete(kind: str, product_no: int = 0):
    try:
        extras = save_quote_extra(kind, None, product_no or None)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    with _shared_lock:
        _shared_results.clear()
    return {"extras": extras}


# 추가 품목 고르기 창: 모니터 · 키보드마우스 · 메모리를 컴퓨존 분류 목록에서 보여 준다 (app/compuzone_extras.py)
@app.get("/api/compuzone/extras/{kind}")
def api_compuzone_extras(kind: str, div: str = "", page: int = 1, q: str = "", order: str = "recommand", mem: str = ""):
    """mem(메모리만, 카드의 'DDR5' 등): 그 규격의 데스크톱 메모리만 보여 준다."""
    if kind not in compuzone_extras.EXTRA_KINDS:
        raise HTTPException(status_code=404, detail="알 수 없는 분류입니다.")
    try:
        data = compuzone_extras.fetch_list(kind, div=div, page=page, keyword=q, order=order, mem=mem)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"컴퓨존 목록을 가져오지 못했습니다: {e}") from e
    divs = compuzone_extras.fetch_divs(kind)
    if kind == "ram" and mem:
        divs = compuzone_extras.ram_divs_for_desktop(divs)
    return {**data, "divs": divs, "orders": compuzone_extras.ORDERS}


@app.delete("/api/quote-info")
def api_quote_info_delete():
    return reset_quote_info()


# 거래처 목록 (data/customers/customers.json) — [설정 → 견적정보] 탭
@app.get("/api/customers")
def api_customers_list():
    return {"customers": customer_book.list_customers()}


@app.post("/api/customers")
def api_customers_save(payload: dict = Body(...)):
    try:
        return {"customer": customer_book.save_customer(payload)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@app.post("/api/customers/import/preview")
async def api_customers_import_preview(file: UploadFile = File(...)):
    """거래처 목록 Excel(.xlsx) · CSV 에서 견적처 칸 값을 뽑아 보여 준다(저장 안 함)."""
    content = await file.read(customer_book.IMPORT_MAX_BYTES + 1)
    try:
        return customer_book.parse_customer_upload(file.filename or "", content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@app.post("/api/customers/import")
def api_customers_import(payload: dict = Body(...)):
    """미리보기에서 확인한 거래처를 상호명 기준으로 한 번에 등록 · 갱신한다."""
    rows = payload.get("customers") or []
    if not isinstance(rows, list) or not rows:
        raise HTTPException(status_code=400, detail="등록할 거래처가 없습니다.")
    return {"ok": True, **customer_book.import_customers(rows)}


@app.delete("/api/customers/{customer_id}")
def api_customers_delete(customer_id: str):
    if sales_money.customer_in_use(customer_id):
        raise HTTPException(status_code=409, detail="판매관리 장부에 거래 · 잔액 · 보증 · AS 기록이 있는 거래처라 삭제할 수 없습니다.")
    if not customer_book.delete_customer(customer_id):
        raise HTTPException(status_code=404, detail="거래처를 찾을 수 없습니다.")
    return {"ok": True}


@app.get("/api/category/{cat_key}")
def api_category(cat_key: str, monitor: int = 0, keyboard: int = 0, ram32: int = 0, setup: int = 0):
    # 구버전 UI가 /api/category/game-pc 로 호출해도 404 대신 위자드 유도
    if cat_key in ("game-pc", "game"):
        return {
            "quote_date": date.today().isoformat(),
            "event_url": GAMING_PC_URL,
            "event_title": "게임으로PC찾기",
            "series": "게임으로PC찾기",
            "disclaimer": QUOTE_DISCLAIMER,
            "logic_steps": get_logic_steps(),
            "quotes": [],
            "needs_game_wizard": True,
        }
    if cat_key in ("price", "price-search"):
        return {
            "quote_date": date.today().isoformat(),
            "event_url": "https://www.compuzone.co.kr/product/Allassembled.htm",
            "event_title": "금액대로 찾기",
            "series": "금액대로 찾기",
            "disclaimer": QUOTE_DISCLAIMER,
            "logic_steps": get_logic_steps(),
            "quotes": [],
            "needs_price_wizard": True,
        }
    if cat_key in ("custom", "custom-quote"):
        return {
            "quote_date": date.today().isoformat(),
            "event_url": "https://www.compuzone.co.kr/online/online_main.htm",
            "event_title": "맞춤자동견적",
            "series": "컴퓨존 추천 부품 맞춤자동견적",
            "disclaimer": QUOTE_DISCLAIMER,
            "logic_steps": get_logic_steps(),
            "quotes": [],
            "needs_custom_wizard": True,
        }
    if cat_key not in ASSEMBLED_CATEGORIES:
        raise HTTPException(status_code=404, detail=f"Unknown category: {cat_key}")
    result = _shared_fetch(True, fetch_assembled_quotes,
        cat_key,
        include_monitor=bool(monitor),
        include_keyboard=bool(keyboard),
        include_setup=bool(setup),
    )
    return today_quotes_to_dict(_ram_pick(result, ram32))


@app.get("/api/game-pc/meta")
def api_game_pc_meta():
    try:
        return fetch_game_pc_meta()
    except (RuntimeError, OSError, TimeoutError) as e:
        raise HTTPException(status_code=502, detail=str(e)) from e


@app.post("/api/game-pc/recommend")
def api_game_pc_recommend(payload: dict = Body(...)):
    games = payload.get("games") or []
    resolution = payload.get("resolution") or ""
    titles = payload.get("titles") or []
    monitor = bool(payload.get("monitor", 0))
    keyboard = bool(payload.get("keyboard", 0))
    setup = bool(payload.get("setup", 0))
    try:
        result = _shared_fetch(True, fetch_game_pc_quotes,
            game_ids=[str(g) for g in games],
            resolution=str(resolution),
            include_monitor=monitor,
            include_keyboard=keyboard,
            include_setup=setup,
            game_titles=[str(t) for t in titles],
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except (OSError, TimeoutError) as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    data = today_quotes_to_dict(result)
    data["games"] = [str(g) for g in games]
    data["titles"] = [str(t) for t in titles]
    data["resolution"] = str(resolution).upper()
    return data


@app.post("/api/price-search")
def api_price_search(payload: dict = Body(...)):
    try:
        min_price = int(payload.get("min_price") or 0)
        max_price = int(payload.get("max_price") or 0)
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail="최저가와 최고가는 숫자로 입력해주세요.") from e
    
    target_type = payload.get("target_type", "assembled")
    monitor = bool(payload.get("monitor", 0))
    keyboard = bool(payload.get("keyboard", 0))
    setup = bool(payload.get("setup", 0))
    ram32 = bool(payload.get("ram32", 0))
    try:
        if target_type == "notebook":
            result, meta = _shared_fetch(True, fetch_notebook_quotes_by_price,
                min_price,
                max_price,
                limit=PRICE_SEARCH_LIMIT,
            )
        else:
            result, meta = _shared_fetch(True, fetch_assembled_quotes_by_price,
                min_price,
                max_price,
                include_monitor=monitor,
                include_keyboard=keyboard,
                include_setup=setup,
                limit=PRICE_SEARCH_LIMIT,
            )
            result = _ram_pick(result, ram32)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except (OSError, TimeoutError) as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    data = today_quotes_to_dict(result)
    data.update(meta)
    return data


def _normalize_custom_kwargs(
    usage: str = "game",
    games: list[str] | str | None = None,
    apps: list[str] | str | None = None,
    resolution: str = "",
    target_fps: int = 0,
    boost: bool | int = False,
    budget_manwon: int = 0,
    cpu_vendor: str = "auto",
    gpu_vendor: str = "auto",
    ram_gb: int = 0,
    ssd_gb: int = 0,
    color: str = "auto",
    mem_type: str = "auto",
    overrides: dict | str | None = None,
    include_monitor: bool = False,
    include_keyboard: bool = False,
    include_setup: bool = False,
) -> dict:
    if isinstance(games, str):
        game_list = sorted({g.strip() for g in games.split("|") if g.strip()})
    else:
        game_list = sorted({str(g).strip() for g in (games or []) if str(g).strip()})
    if isinstance(apps, str):
        app_list = sorted({a.strip() for a in apps.split("|") if a.strip()})
    else:
        app_list = sorted({str(a).strip() for a in (apps or []) if str(a).strip()})

    parsed_overrides: dict[str, dict[str, int]] = {}
    raw_ov = overrides
    if isinstance(raw_ov, str) and raw_ov.strip():
        try:
            raw_ov = json.loads(raw_ov)
        except ValueError:
            raw_ov = {}
    if isinstance(raw_ov, dict):
        for tk, mp in raw_ov.items():
            if isinstance(mp, dict):
                clean_mp: dict[str, int] = {}
                for cat_k, pno_v in mp.items():
                    try:
                        pno_int = int(pno_v)
                    except (TypeError, ValueError):
                        continue
                    if pno_int > 0:
                        clean_mp[str(cat_k)] = pno_int
                if clean_mp:
                    parsed_overrides[str(tk)] = clean_mp

    mem = str(mem_type or "").strip().upper()
    return {
        "usage": str(usage or "game").strip(),
        "games": game_list,
        "apps": app_list,
        "resolution": str(resolution or "").strip().upper(),
        "target_fps": int(target_fps or 0),
        "boost": bool(int(boost)) if isinstance(boost, (int, bool)) or str(boost).isdigit() else bool(boost),
        "budget_manwon": max(0, int(budget_manwon or 0)),
        "cpu_vendor": str(cpu_vendor or "auto").strip().lower(),
        "gpu_vendor": str(gpu_vendor or "auto").strip().lower(),
        "ram_gb": max(0, int(ram_gb or 0)),
        "ssd_gb": max(0, int(ssd_gb or 0)),
        "color": str(color or "auto").strip().lower(),
        "mem_type": mem if mem in ("DDR4", "DDR5") else "auto",
        "overrides": parsed_overrides,
        "include_monitor": bool(include_monitor),
        "include_keyboard": bool(include_keyboard),
        "include_setup": bool(include_setup),
    }


@app.get("/api/custom-quote/options")
def api_custom_quote_options():
    """맞춤자동견적 위자드 옵션(용도 프리셋·게임·작업 프로그램·해상도·목표 프레임) 반환"""
    return get_custom_builder_options()


@app.post("/api/custom-quote/build")
def api_custom_quote_build(payload: dict = Body(default={})):
    """컴퓨존 추천 부품으로 [최저가 · 추천가 · 최고가] 3종 단가 견적 동시 생성"""
    kwargs = _normalize_custom_kwargs(
        usage=payload.get("usage", "game"),
        games=payload.get("games"),
        apps=payload.get("apps"),
        resolution=payload.get("resolution", ""),
        target_fps=payload.get("target_fps", 0),
        boost=payload.get("boost", False),
        budget_manwon=payload.get("budget_manwon", 0),
        cpu_vendor=payload.get("cpu_vendor", "auto"),
        gpu_vendor=payload.get("gpu_vendor", "auto"),
        ram_gb=payload.get("ram_gb", 0),
        ssd_gb=payload.get("ssd_gb", 0),
        color=payload.get("color", "auto"),
        mem_type=payload.get("mem_type", "auto"),
        overrides=payload.get("overrides"),
        include_monitor=bool(payload.get("monitor", 0)),
        include_keyboard=bool(payload.get("keyboard", 0)),
        include_setup=bool(payload.get("setup", 0)),
    )
    force_refresh = bool(payload.get("force_refresh", False))
    try:
        result, extra_meta = _shared_fetch(
            True,
            build_custom_quotes,
            force_refresh=force_refresh,
            **kwargs,
        )
    except (RuntimeError, OSError, TimeoutError) as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    data = today_quotes_to_dict(result)
    data.update(extra_meta)
    return data


@app.get("/api/apple/{cat_key}")
def api_apple(cat_key: str, monitor: int = 0, keyboard: int = 0, setup: int = 0, refresh: int = 0):
    try:
        result = _shared_fetch(True, fetch_apple_quotes,
            cat_key,
            include_monitor=bool(monitor),
            include_setup=bool(setup),
            force_refresh=bool(refresh),
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    return today_quotes_to_dict(result)


@app.get("/api/apple/refresh")
@app.post("/api/apple/refresh")
def api_apple_refresh(cat_key: str = "all"):
    """Apple 공식몰 실시간 크롤링 강제 갱신: 기존 캐시 및 이전 데이터를 완전 삭제하고 공홈 실시간 데이터로 100% 교체"""
    from app.apple_scraper import clear_apple_catalog_cache
    clear_apple_catalog_cache(cat_key if cat_key != "all" else None)
    result = _shared_fetch(True, fetch_apple_quotes, cat_key, force_refresh=True)
    return {
        "success": True,
        "message": "Apple 공식몰 최신 데이터로 완전 갱신 완료",
        "data": today_quotes_to_dict(result),
    }


@app.get("/api/image")
def api_image(url: str, redirect: int = 0):
    """카드 원본 페이지의 대표 이미지. redirect=1 이면 이미지로 바로 이동한다([🖼️ 이미지] 버튼)."""
    try:
        image = find_representative_image(url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if redirect:
        if not image:
            return HTMLResponse(
                "<meta charset='utf-8'><p style='font-family:sans-serif;font-size:10pt'>"
                "원본 페이지에서 대표 이미지를 찾지 못했습니다.</p>",
                status_code=404,
            )
        return RedirectResponse(image)
    return {"url": url, "image": image}


@app.get("/api/apple/cto/{tier_key}")
def api_apple_cto(tier_key: str, sel: str = "", changed: str = ""):
    """Mac 은 공식몰 구성하기 API 로 실시간 옵션·총액을(live), 그 외는 구매 페이지 비교 옵션을 준다.
    sel: 현재 선택 {차원: 값} JSON. 바뀔 때마다 다시 호출해 정확한 총액을 받는다."""
    selections: dict = {}
    if sel:
        try:
            parsed = json.loads(sel)
            if isinstance(parsed, dict):
                selections = {str(k): str(v) for k, v in parsed.items()}
        except ValueError:
            selections = {}
    live = fetch_apple_cto_live(tier_key, selections, changed)
    if live:
        return {
            "tier_key": tier_key,
            "live": True,
            "options": live["groups"],
            "total": live["total"],
            "base_total": live["base_total"],
            "selected": live["selected"],
            "parts": live["parts"],
            "notice": live.get("notice") or "",
            "source": "apple_cto_api",
        }
    options = fetch_apple_cto_options(tier_key)
    return {
        "tier_key": tier_key,
        "live": False,
        "options": options,
        "source": "apple_official_catalog",
    }


# CTO 항목 → 같은 사양을 나타내는 기본 사양 행 (static/js/app.js CTO_BASE_ROW 와 같게 유지)
CTO_BASE_ROW = {
    "통합 메모리": "메모리", "저장장치": "SSD", "프로세서": "CPU/SoC",
    # 아래는 quote_engine._build_apple_catalog_parts 의 세부사양 행과 구분명이 같다(그 행을 바꾼다)
    "전원 어댑터": "전원 어댑터", "이더넷": "이더넷", "연결": "연결", "디스플레이 마감": "디스플레이 마감", "스탠드": "스탠드",
}


def _apply_cto_upgrades(result, cto_json: str):
    """화면에서 적용한 CTO 추가 품목({tier_key: [{category, name, amount}]})을 견적에 더한다."""
    try:
        upgrades = json.loads(cto_json)
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail="CTO 정보 형식이 올바르지 않습니다.") from e
    if not isinstance(upgrades, dict):
        raise HTTPException(status_code=400, detail="CTO 정보 형식이 올바르지 않습니다.")

    quotes = []
    for q in result.quotes:
        added = upgrades.get(q.tier_key)
        if not isinstance(added, list) or not added:
            quotes.append(q)
            continue
        parts = [replace(p) for p in q.parts]
        delta = 0
        for item in added[:20]:
            if not isinstance(item, dict):
                continue
            try:
                amount = int(item.get("amount") or 0)
            except (TypeError, ValueError):
                continue
            category = str(item.get("category") or "CTO")[:40]
            name = str(item.get("name") or "CTO 업그레이드")[:120]
            delta += amount
            # 메모리·SSD·칩처럼 기본 사양 행이 있으면 그 행을 업그레이드 사양으로 바꾸고 금액을 더한다.
            base_row = next((p for p in parts if p.category == CTO_BASE_ROW.get(category)), None)
            if base_row:
                base_row.name = name
                base_row.amount += amount
                base_row.unit_price = base_row.amount
                continue
            # 금액 0 행도 넣는다: 칩 변경으로 함께 바뀐 구성을 보여 준다.
            parts.append(
                QuotePart(no=0, category=category, name=name, qty=1, unit_price=amount, amount=amount)
            )
        for i, p in enumerate(parts, 1):
            p.no = i
        quotes.append(
            replace(
                q,
                parts=parts,
                total=q.total + delta,
                parts_subtotal=q.parts_subtotal + delta,
                price_source="apple_cto",
            )
        )
    return replace(result, quotes=quotes)


FORM_THUMB_WIDTH = 560  # 서식 목록 칸(약 280px)의 2배: 고해상도 화면에서도 또렷하게


@app.get("/api/download/excel")
def download_excel(
    request: Request,
    cat: str = "ai",
    monitor: int = 0,
    keyboard: int = 0,
    ram32: int = 0,
    setup: int = 0,
    unitprice: int = 1,
    margin: int = CONSUMER_MARGIN_PERCENT,
    games: str = "",
    resolution: str = "",
    titles: str = "",
    min_price: int = 0,
    max_price: int = 0,
    price_type: str = "assembled",
    usage: str = "game",
    apps: str = "",
    target_fps: int = 0,
    boost: int = 0,
    budget_manwon: int = 0,
    cpu_vendor: str = "auto",
    gpu_vendor: str = "auto",
    ram_gb: int = 0,
    ssd_gb: int = 0,
    color: str = "auto",
    mem_type: str = "auto",
    overrides: str = "",
    index: int = -1,
    cto: str = "",
    forms: str = "",
    archive: int = 0,
    email: int = 0,
    pdf: int = 0,
    csv: int = 0,
    thumb: int = 0,
    save: int = 0,
    stash: int = 0,
):
    """카드 한 건(index)의 견적서를 내려준다. 목록 전체 비교 파일(전체 비교 Excel)은 없앴다(index 필수).
    archive=1 이면 만든 파일을 견적서 보관함(quote_archive/)에도 저장한다.
    save=1 이면 파일을 내려주지 않고 보관함에만 저장한 뒤 보관 항목을 JSON 으로 돌려준다(서식 창의 💾 저장).
    stash=1 이면 같은 견적서를 ⭐ 찜 · 📦 견적바구니용 파일(data/basket/files)로 두고 파일 번호 · 품목 줄을 돌려준다.
    email=1 이면 파일 대신, 같은 Excel 을 메일 초안으로 보관하고 발송 창에 채울 받는 사람(견적처 이메일) ·
    참조 · 제목 · 본문을 JSON 으로 돌려준다(발송은 /api/mail/send).
    pdf=1 이면 같은 견적서를 Excel(COM)로 PDF 로 바꿔 화면에 바로 보여 준다(서식 미리보기용, 보관하지 않음).
    thumb=1 이면(forms 는 하나) 같은 PDF 를 서식 목록 썸네일 PNG 로 돌려준다. 화면은 폼1~8 을 동시에 요청하고
    서버는 Excel 워커 여러 개로 나눠 변환한다. PDF 는 pdf=1 과 같은 캐시를 쓰므로 썸네일을 본 뒤 크게 보기는 바로 뜬다.
    파일명은 "{거래처명}_{구분}_{모델}_..." 로 시작해 보관함·탐색기에서 거래처별로 정렬된다.

    forms 를 주면(예: "3" 또는 "1,3") 견적요약 없이 해당 폼 시트만 담는다. 화면은 서식마다 따로 호출해
    파일을 하나씩 받는다. 서식 하나면 시트 이름은 "견   적   서" 가 된다.
    """
    if index < 0:
        raise HTTPException(status_code=400, detail="견적 카드(index)를 지정해야 합니다.")
    selected_forms = _parse_forms(forms)
    include_monitor = bool(monitor)
    include_keyboard = bool(keyboard)
    include_ram32 = bool(ram32)
    include_setup = bool(setup)
    hide_prices = not bool(unitprice)
    is_apple = cat.startswith("apple_") or cat == "apple"
    is_notebook = cat in ("price", "price-search") and price_type == "notebook"
    try:
        margin_pct = int(margin)
    except (TypeError, ValueError):
        margin_pct = CONSUMER_MARGIN_PERCENT
    if margin_pct not in (CONSUMER_MARGIN_PERCENT, 25, 20, 15, 10, 0):
        margin_pct = CONSUMER_MARGIN_PERCENT
    if cat == "ai":
        result = _ram_pick(_shared_fetch(False, fetch_today_quotes,
            include_monitor=include_monitor,
            include_keyboard=include_keyboard,
            include_setup=include_setup,
        ), include_ram32)
        kr_label = "오늘의견적"
    elif cat in ASSEMBLED_CATEGORIES:
        result = _ram_pick(_shared_fetch(False, fetch_assembled_quotes,
            cat,
            include_monitor=include_monitor,
            include_keyboard=include_keyboard,
            include_setup=include_setup,
        ), include_ram32)
        kr_label = f"{ASSEMBLED_CATEGORIES[cat]['label']}_견적"
    elif cat in ("game", "game-pc"):
        game_ids = [g for g in games.split("|") if g.strip()]
        title_list = [t for t in titles.split("|") if t.strip()]
        try:
            result = _shared_fetch(False, fetch_game_pc_quotes,
                game_ids=game_ids,
                resolution=resolution,
                include_monitor=include_monitor,
                include_keyboard=include_keyboard,
                include_setup=include_setup,
                game_titles=title_list,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except RuntimeError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
        kr_label = f"게임으로PC찾기_{resolution or 'PC'}_견적"
    elif cat in ("price", "price-search"):
        try:
            if is_notebook:
                result, _meta = _shared_fetch(False, fetch_notebook_quotes_by_price,
                    min_price,
                    max_price,
                    limit=PRICE_SEARCH_LIMIT,
                )
            else:
                result, _meta = _shared_fetch(False, fetch_assembled_quotes_by_price,
                    min_price,
                    max_price,
                    include_monitor=include_monitor,
                    include_keyboard=include_keyboard,
                    include_setup=include_setup,
                    limit=PRICE_SEARCH_LIMIT,
                )
                result = _ram_pick(result, include_ram32)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except RuntimeError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
        kind = "노트북금액대로찾기" if is_notebook else "금액대로찾기"
        kr_label = f"{kind}_{min_price}_{max_price}_견적"
    elif cat in ("custom", "custom-quote"):
        custom_kwargs = _normalize_custom_kwargs(
            usage=usage,
            games=games,
            apps=apps,
            resolution=resolution,
            target_fps=target_fps,
            boost=boost,
            budget_manwon=budget_manwon,
            cpu_vendor=cpu_vendor,
            gpu_vendor=gpu_vendor,
            ram_gb=ram_gb,
            ssd_gb=ssd_gb,
            color=color,
            mem_type=mem_type,
            overrides=overrides,
            include_monitor=include_monitor,
            include_keyboard=include_keyboard,
            include_setup=include_setup,
        )
        try:
            result, _custom_meta = _shared_fetch(
                False,
                build_custom_quotes,
                force_refresh=False,
                **custom_kwargs,
            )
        except (RuntimeError, OSError, TimeoutError) as e:
            raise HTTPException(status_code=502, detail=str(e)) from e
        kr_label = f"맞춤자동견적_{custom_kwargs['usage']}_견적"
    elif cat.startswith("apple_") or cat == "apple":
        apple_sub = cat.replace("apple_", "") if cat != "apple" else "macbook"
        try:
            result = _shared_fetch(False, fetch_apple_quotes,
                apple_sub,
                include_monitor=include_monitor,
                include_setup=include_setup,
            )
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
        except RuntimeError as e:
            raise HTTPException(status_code=502, detail=str(e)) from e
        cat_name = APPLE_CATEGORIES.get(apple_sub, {}).get("label", "애플스토어")
        kr_label = f"Apple_{cat_name}_견적"
    else:
        raise HTTPException(status_code=404, detail=f"Unknown category: {cat}")

    if is_apple and cto:
        result = _apply_cto_upgrades(result, cto)

    apple_sub = cat.replace("apple_", "") if is_apple and cat != "apple" else ("macbook" if cat == "apple" else "")
    # 노트북은 모니터·키보드·세팅비·메모리 옵션이 적용되지 않으므로 파일명에도 붙이지 않는다.
    if not is_notebook:
        kr_label += _extra_label(
            include_monitor,
            include_keyboard,
            0 <= index < len(result.quotes) and bool(result.quotes[index].ram_pick),
            include_setup=include_setup,
            is_apple=is_apple,
            apple_cat=apple_sub,
        )
    result = (
        result
        if is_apple
        else apply_quote_margin(result, margin_pct)
    )
    # 파일 이름은 고객도 보므로 마진 구분을 넣지 않는다(마진은 보관 목록의 margin 에 남는다)
    if hide_prices:
        kr_label += "_단가미표시"

    # 선택한 카드 하나만 남긴다.
    if index >= len(result.quotes):
        raise HTTPException(
            status_code=404, detail=f"{index}번 견적 항목이 없습니다."
        )
    picked = result.quotes[index]
    result = replace(result, quotes=[picked])
    # tab_label 만 쓰면 "표준형" 이 여러 건이라 파일명이 겹친다. 모델명을 함께 붙인다.
    model_head = (picked.model or "").split("(")[0].strip()
    for ch in '\\/:*?"<>|':
        model_head = model_head.replace(ch, " ")
    # "6코어 CPU / 5코어 GPU" 처럼 / 를 지우면 공백이 겹치므로 하나로 줄인다.
    model_head = " ".join(model_head.split())
    info = load_quote_info()
    # 파일명 맨 앞은 거래처(견적처) 상호명. 비어 있으면 "거래처미지정".
    customer_name = quote_archive.safe_filename_part(info.get("customer_name") or "", 40) or "거래처미지정"
    name_parts = [
        p for p in (customer_name, (picked.tab_label or picked.tier or "").strip(), model_head) if p
    ]
    kr_label = f"{'_'.join(name_parts)}_{kr_label}"

    kind_label = "" if is_apple else margin_kind_label(margin_pct)
    form_tag = ""
    if selected_forms:
        kr_label += "_" + "_".join(f"폼{n}{FORM_LABELS[n]}" for n in selected_forms)
        form_tag = "_form" + "-".join(str(n) for n in selected_forms)
    # 같은 카드 · 같은 서식 · 같은 견적정보면 PDF 를 다시 만들지 않는다(썸네일 → 크게 보기 → 메일 PDF 첨부 재사용)
    base_key = [
        sorted(
            (k, v) for k, v in request.query_params.items() if k not in ("archive", "email", "pdf", "csv", "thumb", "forms")
        ),
        info,
        # 수집 가격 · 구성이 바뀌면 다른 키 → 예전 PDF 를 보여 주거나 첨부하지 않는다.
        # url(토큰) · fetched_at 은 매번 달라 넣지 않는다.
        [picked.model, picked.total, [asdict(p) for p in picked.parts]],
    ]

    return _deliver_quote_excel(
        result,
        picked,
        selected_forms=selected_forms,
        hide_prices=hide_prices,
        kind_label=kind_label,
        ascii_name=f"quote_{cat}_{index}{form_tag}_{result.quote_date}.xlsx",
        display_name=f"{kr_label}_{result.quote_date}.xlsx",
        base_key=base_key,
        archive_meta={
            "kind": "card",
            "category": cat,
            "margin": None if is_apple else margin_pct,
        },
        mail_model=model_head or picked.model or "",
        archive=archive or save,
        email=email,
        pdf=pdf,
        csv=csv,
        thumb=thumb,
        save_only=save,
        stash=stash,
    )


FILE_TYPES = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
    "csv": "text/csv; charset=utf-8",
}


def _file_response(data: bytes, filename: str) -> Response:
    ext = filename.rsplit(".", 1)[-1]
    return Response(
        content=data,
        media_type=FILE_TYPES[ext],
        headers={"Content-Disposition": f"attachment; filename=\"document.{ext}\"; filename*=UTF-8''{quote(filename)}"},
    )


def _deliver_quote_excel(
    result,
    picked,
    *,
    selected_forms: list[int],
    hide_prices: bool,
    kind_label: str,
    ascii_name: str,
    display_name: str,
    base_key: list,
    archive_meta: dict,
    mail_model: str,
    archive: int = 0,
    email: int = 0,
    pdf: int = 0,
    csv: int = 0,
    thumb: int = 0,
    quote_date: str = "",
    info_override: dict | None = None,
    min_item_rows: int = 0,
    save_only: int = 0,
    stash: int = 0,
):
    """견적 한 건(result.quotes == [picked])을 Excel 로 만들어 파일 · PDF · 썸네일 · 보관 · 메일 초안 중 하나로 돌려준다.

    카드 견적(/api/download/excel)과 직접 만든 견적(/api/manual-quotes/excel)이 함께 쓴다.
    base_key 는 같은 견적 · 같은 견적정보면 PDF 를 다시 만들지 않게 하는 캐시 키의 바탕이다.
    quote_date 를 주면(직접 만든 견적) 견적정보의 견적 기준일 대신 그 날짜가 견적서에 들어간다.
    info_override 를 주면(직접 만든 견적의 견적처) 견적서 · 보관함 · 메일 받는 사람이 그 값을 쓴다.
    min_item_rows 를 주면(직접 만든 견적) 품목 표를 그 행 수까지 빈 행으로 채워 견적서 모양을 유지한다.
    """
    info = {**load_quote_info(), **(info_override or {})}
    single_title = SINGLE_SHEET_TITLE if len(selected_forms) == 1 else ""

    def _csv() -> bytes:
        return doc_csv.items_csv(
            "견적서",
            customer={k: info.get(f"customer_{k}") for k in manual_quote.CUSTOMER_FIELDS},
            items=[asdict(p) for p in picked.parts],
            total=picked.total,
            date=result.quote_date,
            title=picked.model or mail_model,
            show_prices=not hide_prices,
        )

    def _entry_meta() -> dict:
        """견적서 보관함 항목 값(찜 · 바구니에 남기는 견적서도 같은 값을 옆에 둔다)."""
        parts_quote = archive_meta.get("category") in _PARTS_CATEGORIES
        cz_parts = [
            {"category": p.category, "name": p.name, "qty": p.qty, "pno": p.pno,
             **({"extra": True} if (p.category in EXTRA_CART_CATS or not parts_quote) else {})}
            for p in picked.parts
            if getattr(p, "pno", 0)
        ]
        cz_body_parts = [p for p in cz_parts if not p.get("extra")]
        return {
            "model": picked.model or "",
            "tab_label": picked.tab_label or picked.tier or "",
            "quotes": 1,
            "forms": selected_forms,
            "total": picked.total,
            "customer": (info.get("customer_name") or "").strip(),
            "quote_date": result.quote_date,
            "cz_parts": cz_parts or None,
            # 🧠 RAM 사양 변경(풀뱅크 완제품): 장바구니에 담기 전 상품 페이지에서 고를 메모리 선택지
            "cz_options": (
                [{"slot": picked.ram_pick["slot"], "this_prd_no": picked.ram_pick["this_prd_no"],
                  "name": picked.ram_pick.get("name", "")}]
                if (picked.ram_pick or {}).get("mode") == "change" else None
            ),
            # 컴퓨존 완제품(상품 하나): 보관함 🧺 장바구니용. Apple 의 product_no 는 앱이 만든 가짜 번호라 넣지 않는다
            "cz_product_no": (
                picked.product_no
                if not cz_body_parts and picked.product_no and archive_meta.get("kind") == "card"
                and not str(archive_meta.get("category") or "").startswith("apple")
                and archive_meta.get("category") not in _PARTS_CATEGORIES
                else None
            ),
            # 🧾 거래명세서로 만들기용: 견적서에 찍힌 품목(마진 · 올림 적용가) · 견적처 · 단가 표시
            "items": [
                {"category": p.category, "name": p.name, "qty": p.qty, "unit_price": p.unit_price}
                for p in picked.parts
            ],
            "customer_info": {k: (info.get(f"customer_{k}") or "").strip() for k in manual_quote.CUSTOMER_FIELDS},
            "show_prices": not hide_prices,
            # None 값(예: 저장 전 직접 견적의 manual_id)은 add_entry 가 빼고 저장한다
            **archive_meta,
        }

    if csv:
        return _file_response(_csv(), display_name[: -len(".xlsx")] + ".csv")

    def _pdf_key(form_list) -> str:
        return json.dumps([*base_key, list(form_list)], ensure_ascii=False, sort_keys=True, default=str)

    try:
        buf = build_excel(
            result,
            hide_unit_prices=hide_prices,
            quote_kind_label=kind_label,
            forms=selected_forms or None,
            single_sheet_title=single_title,
            quote_date=quote_date,
            info_override=info_override,
            min_item_rows=min_item_rows,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    utf_name = quote(display_name)
    headers = {
        "Content-Disposition": (
            f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{utf_name}'
        ),
    }
    pdf_key = _pdf_key(selected_forms)
    if thumb:
        if len(selected_forms) != 1:
            raise HTTPException(status_code=400, detail="썸네일은 서식 하나(forms=N)만 요청할 수 있습니다.")
        try:
            png = pdf_export.cached(
                pdf_key + "|png",
                lambda: pdf_export.render_png(pdf_export.cached_pdf(pdf_key, buf.getvalue), FORM_THUMB_WIDTH),
            )
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
        # 주소가 같아도 견적이 바뀌면 그림이 달라지므로 브라우저 캐시에 두지 않는다
        return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})
    if pdf:
        try:
            pdf_bytes = pdf_export.cached_pdf(pdf_key, buf.getvalue)
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
        pdf_name = display_name[: -len(".xlsx")] + ".pdf"
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": (
                    f'inline; filename="{ascii_name[: -len(".xlsx")]}.pdf"; filename*=UTF-8\'\'{quote(pdf_name)}'
                ),
            },
        )
    if stash:
        data = buf.getvalue() if selected_forms else build_excel(
            result,
            hide_unit_prices=hide_prices,
            quote_kind_label=kind_label,
            gallery=False,
            quote_date=quote_date,
            info_override=info_override,
            min_item_rows=min_item_rows,
        ).getvalue()
        return {
            "ok": True,
            **wish_basket.store_file(data, display_name, _entry_meta()),
            "form": selected_forms[0] if len(selected_forms) == 1 else 0,
            "total": picked.total,
            "items": [
                {"category": p.category, "name": p.name, "qty": p.qty, "unit_price": p.unit_price}
                for p in picked.parts
            ],
        }
    if archive:
        # 보관본은 서식 목록(썸네일) 시트 없이 저장하고, 맞춤자동견적 부품은 품목 이름마다 컴퓨존 상품 링크를 건다
        # (발주 뒤 컴퓨존 구매용. 고객에게 가는 다운로드 · 메일 파일 buf 에는 넣지 않는다).
        # 서식을 골랐고 링크할 부품도 없으면 buf 와 같으므로 그대로 쓴다.
        # 메인창 상단에서 컴퓨존 상품으로 고른 모니터 · 키보드마우스 · RAM 줄도 번호가 있다. 완제품 카드는
        # 번호 있는 줄이 그것뿐이라 모두 추가 품목(extra)으로 표시하고, 본체(부품) 번호가 없을 때만
        # 완제품 상품 번호(cz_product_no)를 함께 남긴다. 맞춤자동견적은 모니터 · 키보드마우스만 추가 품목
        meta = _entry_meta()
        cz_parts = meta["cz_parts"]
        archive_bytes = buf.getvalue()
        if not selected_forms or cz_parts:
            archive_bytes = build_excel(
                result,
                hide_unit_prices=hide_prices,
                quote_kind_label=kind_label,
                forms=selected_forms or None,
                single_sheet_title=single_title,
                gallery=False,
                quote_date=quote_date,
                info_override=info_override,
                min_item_rows=min_item_rows,
                part_links=bool(cz_parts),
            ).getvalue()
        entry = quote_archive.add_entry(
            archive_bytes,
            filename=display_name,
            meta=meta,
        )
        headers["X-Archive-Id"] = entry["id"]
        if save_only:
            return {"ok": True, "entry": entry}
    if email:
        data = buf.getvalue()
        return {
            "ok": True,
            "draft_id": mail_send.add_draft(data, display_name, pdf_key, csv_bytes=_csv()),
            "label": "견적서",
            "filename": display_name,
            "size": len(data),
            "pdf_available": pdf_export.excel_available(),
            "account": mail_send.get_account(),
            "archive_id": headers.get("X-Archive-Id", ""),
            **mail_send.compose_fields(info, mail_model, picked.total, result.quote_date),
        }
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )


# ---------------------------------------------------------------------------
# 견적서 메일 발송 (Gmail SMTP, app/mail_send.py)
# ---------------------------------------------------------------------------
@app.get("/api/mail/account")
def api_mail_account():
    return mail_send.get_account()


@app.post("/api/mail/account")
def api_mail_account_save(payload: dict = Body(default={})):
    """보내는 Gmail 주소 + 앱 비밀번호. 실제로 로그인해 본 뒤 저장한다."""
    try:
        return mail_send.set_account(str(payload.get("user") or ""), str(payload.get("password") or ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except (OSError, smtplib.SMTPException) as e:
        raise HTTPException(status_code=502, detail=f"Gmail 에 연결하지 못했습니다: {e}") from e


def _mail_customer(name: str, known: dict | None = None) -> dict:
    """이미 만든 견적서의 견적처. 그 견적서에 남은 값을 쓰고 빈 칸은 같은 상호의 거래처에서 채운다.

    메인창에 지금 적힌 견적처는 쓰지 않는다(다른 거래처에게 잘못 보내지 않게).
    """
    known = known or {}
    name = (known.get("name") or name or "").strip()
    book = next((c for c in customer_book.list_customers() if name and (c.get("name") or "").strip() == name), {})
    out = {k: (known.get(k) or book.get(k) or "").strip() for k in manual_quote.CUSTOMER_FIELDS}
    return {f"customer_{k}": v for k, v in {**out, "name": name}.items()}


def _name_from_filename(filename: str) -> str:
    """찜 · 바구니 견적서 파일 이름은 '{거래처}_…' 로 시작한다. 등록된 거래처와 맞을 때만 돌려준다."""
    names = [(c.get("name") or "").strip() for c in customer_book.list_customers()]
    hits = [n for n in names if n and filename.startswith(quote_archive.safe_filename_part(n, 40) + "_")]
    return max(hits, key=len, default="")


def _resolve_doc(payload: dict) -> dict:
    """이미 만든 서류 한 건을 파일 · 메일 내용으로 바꾼다. 메일 초안과 📥 내려받기가 같이 쓴다.

    kind=archive(견적서 목록 보관 파일, id) | basket(찜 · 바구니 견적서, id) |
         statement(거래명세서, record) | report(작업내역서, id 또는 작성 중인 record).
    """
    kind, fid = str(payload.get("kind") or ""), str(payload.get("id") or "")
    record = payload.get("record") if isinstance(payload.get("record"), dict) else None
    if kind == "statement":
        if not record:
            raise HTTPException(status_code=400, detail="거래명세서 내용이 없습니다.")
        try:
            data = trade_statement.build_statement_excel(record).getvalue()
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        clean = trade_statement.clean_record(record)
        cust, total = trade_statement._customer_info(clean), trade_statement.total_of(clean["items"])
        return {
            "label": "거래명세서", "data": data, "stem": _statement_stem(clean), "pdf_key": _statement_pdf_key(clean), "pdf": b"",
            "csv": lambda: doc_csv.items_csv("거래명세서", customer=cust, items=clean["items"], total=total, date=clean["issue_date"],
                                             doc_no=clean["doc_no"], title=clean["title"], note=clean["note"],
                                             show_prices=clean["show_prices"]),
            "info": _mail_customer(cust["name"], cust), "model": clean["title"], "total": total, "date": clean["issue_date"],
        }
    if kind == "report":
        rep = record or get_task_report(fid)
        if not rep:
            raise HTTPException(status_code=404, detail="작업내역서를 찾을 수 없습니다.")
        info = _mail_customer(rep.get("customer_name") or "", _report_customer(rep))
        # 서명란에는 그 작업내역서에 적힌 업체를 쓴다
        info |= {k: v for k, v in (("supplier_name", str(rep.get("company_name") or "").strip()),
                                   ("supplier_phone", rep.get("company_phone"))) if v}
        works = [str(t.get("description") or "").strip() for t in rep.get("tasks") or []]
        works = [w for w in works if w]
        return {
            "label": "작업내역서", "data": build_task_report_excel(rep).getvalue(), "stem": _report_stem(rep), "pdf": b"",
            "pdf_key": json.dumps(["task_report", rep, load_quote_info()], ensure_ascii=False, sort_keys=True, default=str),
            "csv": lambda: doc_csv.report_csv(rep), "info": info,
            "model": (works[0][:60] + (f" 외 {len(works) - 1}건" if len(works) > 1 else "")) if works else "",
            "total": int(rep.get("total_cost") or 0), "date": str(rep.get("receipt_date") or ""),
        }
    pdf_bytes = b""
    uploaded = False
    if kind == "archive":
        entry = quote_archive.get_entry(fid)
        if not entry:
            raise HTTPException(status_code=404, detail="보관 항목을 찾을 수 없습니다.")
        path = quote_archive.entry_path(entry)
        filename, model = entry.get("filename") or "견적서.xlsx", entry.get("model") or "컴퓨터 견적"
        total, quote_date = int(entry.get("total") or 0), str(entry.get("quote_date") or "")
        info = _mail_customer(entry.get("customer") or "", entry.get("customer_info"))
        items, show_prices = entry.get("items") or [], entry.get("show_prices") is not False
        uploaded = entry.get("kind") == "upload"  # 올린 파일의 이름은 사용자가 지은 것이라 그대로 둔다
        src_pdf = quote_archive.source_pdf_path(entry)
        if src_pdf:
            pdf_bytes = src_pdf.read_bytes()
    elif kind == "basket":
        path = _wb_file(fid)
        row = wish_basket.find_by_file(fid)
        filename, model = quote_archive.safe_filename_part(row.get("filename") or "") or "견적서.xlsx", row.get("name") or "컴퓨터 견적"
        items, show_prices = row.get("items") or [], "_단가미표시" not in filename
        total = sum(int(it.get("qty") or 1) * int(it.get("unit_price") or 0) for it in items)
        found = re.search(r"(\d{4}-\d{2}-\d{2})(?=\.xlsx$)", filename)
        quote_date = found.group(1) if found else ""
        info = _mail_customer(_name_from_filename(filename))
    else:
        raise HTTPException(status_code=400, detail="서류 종류를 알 수 없습니다.")
    try:
        stat = path.stat()
        raw = path.read_bytes()
        data = mail_send.strip_part_links(raw)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail="보관 파일이 없습니다(폴더에서 지워졌거나 옮겨짐).") from e
    except (OSError, zipfile.BadZipFile) as e:
        raise HTTPException(status_code=409, detail="견적서 파일을 읽지 못했습니다. Excel 에서 열려 있으면 닫고 다시 눌러 주세요.") from e

    def _csv() -> bytes:
        # Excel 에서 고친 파일은 남겨 둔 품목과 내용이 다를 수 있고, 올린 파일은 품목 자료가 없다 → 시트의 글자를 그대로 옮긴다
        if not items or doc_csv.edited_outside(raw):
            return doc_csv.sheet_csv(raw)
        customer = {k: info[f"customer_{k}"] for k in manual_quote.CUSTOMER_FIELDS}
        return doc_csv.items_csv("견적서", customer=customer, items=items, total=total, date=quote_date, title=model, show_prices=show_prices)

    return {
        "label": "견적서", "data": data, "stem": re.sub(r"\.xlsx$", "", filename if uploaded else _strip_margin_label(filename), flags=re.I), "pdf": pdf_bytes, "csv": _csv,
        # Excel 에서 고쳐 저장했으면 다시 변환하도록 수정 시각을 키에 넣는다
        "pdf_key": f"mail|{kind}|{fid}|{stat.st_mtime_ns}|{stat.st_size}",
        "info": info, "model": model, "total": total, "date": quote_date,
    }


@app.post("/api/doc/download")
def api_doc_download(payload: dict = Body(...)):
    """📥 내려받기: 서류 한 건을 fmt=pdf | xlsx | csv 로 준다(kind 는 _resolve_doc)."""
    fmt = str(payload.get("fmt") or "")
    if fmt not in FILE_TYPES:
        raise HTTPException(status_code=400, detail="파일 형식은 PDF · Excel · CSV 중 하나입니다.")
    doc = _resolve_doc(payload)
    if fmt == "csv":
        data = doc["csv"]()
    elif fmt == "xlsx":
        data = doc["data"]
    else:
        try:
            data = doc["pdf"] or pdf_export.cached_pdf(doc["pdf_key"], lambda: doc["data"])
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
    return _file_response(data, f"{doc['stem']}.{fmt}")


@app.post("/api/mail/draft")
def api_mail_draft(payload: dict = Body(...)):
    """이미 만든 서류로 메일 초안을 만든다(kind 는 _resolve_doc)."""
    doc = _resolve_doc(payload)
    filename = doc["stem"] + ".xlsx"
    return {
        "ok": True,
        "draft_id": mail_send.add_draft(doc["data"], filename, doc["pdf_key"], doc["pdf"], doc["csv"]()),
        "label": doc["label"],
        "filename": filename,
        "size": len(doc["data"]),
        "pdf_available": bool(doc["pdf"]) or pdf_export.excel_available(),
        "account": mail_send.get_account(),
        **mail_send.compose_fields({**load_quote_info(), **doc["info"]}, doc["model"], doc["total"], doc["date"], doc["label"]),
    }


@app.post("/api/mail/send")
def api_mail_send(payload: dict = Body(default={})):
    try:
        return mail_send.send_draft(
            str(payload.get("draft_id") or ""),
            str(payload.get("to") or ""),
            str(payload.get("cc") or ""),
            str(payload.get("subject") or ""),
            str(payload.get("body") or ""),
            payload.get("attach") or ["pdf"],
        )
    except LookupError as e:
        raise HTTPException(status_code=410, detail=str(e)) from e
    except PermissionError as e:
        raise HTTPException(status_code=428, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except RuntimeError as e:  # PDF 변환 실패(Excel 없음 등)
        raise HTTPException(status_code=503, detail=str(e)) from e
    except (OSError, smtplib.SMTPException) as e:
        raise HTTPException(status_code=502, detail=f"메일을 보내지 못했습니다: {e}") from e


# ---------------------------------------------------------------------------
# 견적서 보관함 API (data/quote_archive/)
# ---------------------------------------------------------------------------
@app.get("/api/quotes/archive")
def api_quote_archive_list():
    return {"entries": quote_archive.list_entries(), **quote_archive.archive_stats()}


@app.get("/api/quotes/archive/{entry_id}/download")
def api_quote_archive_download(entry_id: str):
    entry = quote_archive.get_entry(entry_id)
    if not entry:
        raise HTTPException(status_code=404, detail="보관된 견적서를 찾을 수 없습니다.")
    path = quote_archive.entry_path(entry)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="보관 파일이 삭제되었거나 옮겨졌습니다.")
    return Response(
        content=path.read_bytes(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": (
                f'attachment; filename="archive_{entry_id}.xlsx"; '
                f"filename*=UTF-8''{quote(entry['filename'] if entry.get('kind') == 'upload' else _strip_margin_label(entry['filename']))}"
            ),
        },
    )


@app.put("/api/quotes/archive/{entry_id}")
def api_quote_archive_update(entry_id: str, payload: dict = Body(...)):
    entry = quote_archive.update_note(entry_id, str(payload.get("note") or ""))
    if not entry:
        raise HTTPException(status_code=404, detail="보관된 견적서를 찾을 수 없습니다.")
    return {"ok": True, "entry": entry}


def _archive_edit_call(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e).strip("'")) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except OSError as e:
        raise HTTPException(status_code=409, detail="견적서 파일을 읽거나 바꿀 수 없습니다. Excel 에서 열려 있으면 닫고 다시 하세요.") from e


@app.get("/api/quotes/archive/{entry_id}/edit")
def api_quote_archive_edit(entry_id: str):
    """작성 창에서 열 내용(app/archive_edit.py). in_place=false 면 고친 내용은 작성본으로 저장한다."""
    return _archive_edit_call(archive_edit.load, entry_id)


@app.put("/api/quotes/archive/{entry_id}/content")
def api_quote_archive_save(entry_id: str, payload: dict = Body(...)):
    """고친 견적서를 같은 보관 항목에 저장. pdf=1 이면 저장하지 않고 미리보기 PDF 를 준다."""
    quote_data, show = payload.get("quote") or {}, bool(payload.get("unitprice", 1))
    kw = {"sheet_title": SINGLE_SHEET_TITLE, "parts_categories": _PARTS_CATEGORIES}
    if payload.get("pdf"):
        data, _meta = _archive_edit_call(archive_edit.build, entry_id, quote_data, show, **kw)
        key = json.dumps(["archive_edit", entry_id, show, load_quote_info(), quote_data], ensure_ascii=False, sort_keys=True, default=str)
        try:
            return Response(content=pdf_export.cached_pdf(key, lambda: data), media_type="application/pdf")
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
    entry = _archive_edit_call(archive_edit.save, entry_id, quote_data, show, str(payload.get("rev") or ""), **kw)
    return {"ok": True, "entry": entry, "rev": archive_edit.rev_of(entry)}


@app.delete("/api/quotes/archive/{entry_id}")
def api_quote_archive_delete(entry_id: str):
    if not quote_archive.delete_entry(entry_id):
        raise HTTPException(status_code=404, detail="보관된 견적서를 찾을 수 없습니다.")
    return {"ok": True}


@app.post("/api/customers/backup")
def api_customers_backup(payload: dict = Body(default={})):
    """거래처 목록 + 견적정보를 백업 폴더(작업내역서와 같은 폴더)에 ZIP 한 파일로 저장. 폴더가 없으면 428."""
    folder = get_backup_dir()
    if not folder:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": "백업 폴더를 먼저 지정하세요."})
    try:
        result = customer_book.backup_customers(folder)
    except FileNotFoundError as e:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": str(e)}) from e
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"백업 파일을 쓰지 못했습니다: {e}") from e
    return {"ok": True, **result}


@app.post("/api/quotes/archive/backup")
def api_quote_archive_backup(payload: dict = Body(default={})):
    """보관함 전체를 백업 폴더(작업내역서와 같은 폴더)에 ZIP 한 파일로 저장. 폴더가 없으면 428."""
    folder = get_backup_dir()
    if not folder:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": "백업 폴더를 먼저 지정하세요."})
    try:
        result = quote_archive.backup_archive(folder)
    except FileNotFoundError as e:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": str(e)}) from e
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"백업 파일을 쓰지 못했습니다: {e}") from e
    return {"ok": True, **result}


@app.post("/api/quotes/archive/open-dir")
def api_quote_archive_open_dir(payload: dict = Body(default={})):
    """보관 폴더(quote_archive/)를 서버 PC 화면의 탐색기로 연다. 항목 id 를 주면 그 파일을 선택한 상태로."""
    quote_archive.ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    target = str(quote_archive.ARCHIVE_DIR)
    entry = quote_archive.get_entry(str(payload.get("id") or ""))
    if entry and quote_archive.entry_path(entry).is_file():
        target = str(quote_archive.entry_path(entry))
    try:
        if not open_in_explorer(target):
            raise HTTPException(status_code=404, detail=f"경로를 찾을 수 없습니다: {target}")
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"탐색기를 열지 못했습니다: {e}") from e
    return {"ok": True, "opened": target}


_PNO_LINK_RE = re.compile(r"ProductNo=(\d+)")
_PARTS_CATEGORIES = ("custom", "custom-quote", "game")  # 부품 여러 개로 된 견적(맞춤자동견적)
EXTRA_CART_CATS = ("모니터", "키보드마우스")  # 메인창에서 컴퓨존 상품으로 고르는 추가 품목(장바구니에 본체와 같이 담김). RAM 은 보관 때 extra 표시


@app.get("/api/quotes/archive/{entry_id}/cart-items")
def api_quote_archive_cart_items(entry_id: str):
    """보관 견적서를 컴퓨존 장바구니에 담을 상품 [{pno, qty, category, name}] (화면이 POST /api/compuzone/cart 로 보낸다).

    맞춤자동견적은 보관할 때 저장한 부품 목록(cz_parts), 완제품은 상품 번호(cz_product_no).
    상품 번호를 저장하기 전에 보관한 완제품은 보관 Excel 의 제품 링크(ProductNo=)에서 읽는다.
    예전 맞춤자동견적 보관본은 링크가 대표 부품 하나뿐이라 담을 수 없다.
    """
    entry = quote_archive.get_entry(entry_id)
    if not entry:
        raise HTTPException(status_code=404, detail="보관 항목을 찾을 수 없습니다.")
    label = entry.get("model") or entry.get("tab_label") or ""
    cz_raw = [p for p in (entry.get("cz_parts") or []) if p.get("pno")]
    cz_items = [{"pno": p["pno"], "qty": p.get("qty") or 1, "category": p.get("category", ""), "name": p.get("name", "")}
                for p in cz_raw]
    # 모니터 · 키보드마우스 · 완제품에 고른 RAM(메인창에서 고른 컴퓨존 상품)은 본체와 함께 담는다
    extra_items = [it for it, p in zip(cz_items, cz_raw) if it["category"] in EXTRA_CART_CATS or p.get("extra")]
    if len(cz_items) > len(extra_items):
        return {"items": cz_items, "label": label, "kind": "parts"}
    category = str(entry.get("category") or "")
    if entry.get("kind") != "card" or category.startswith("apple"):
        raise HTTPException(status_code=400, detail="컴퓨존 견적이 아니라 장바구니에 담을 수 없습니다(Apple · 직접 작성 · 올린 견적서).")
    if category in _PARTS_CATEGORIES:
        raise HTTPException(
            status_code=400,
            detail="부품별 상품 번호를 저장하기 전에 보관한 맞춤자동견적입니다. 같은 견적을 다시 만들어 💾 저장하면 담을 수 있습니다.",
        )
    pno = int(entry.get("cz_product_no") or 0)
    if not pno:
        path = quote_archive.entry_path(entry)
        if path.is_file():
            try:
                from openpyxl import load_workbook

                wb = load_workbook(path, read_only=False)
                for ws in wb.worksheets:
                    link = next((c.hyperlink.target for row in ws.iter_rows() for c in row
                                 if c.hyperlink and _PNO_LINK_RE.search(c.hyperlink.target or "")), "")
                    if link:
                        pno = int(_PNO_LINK_RE.search(link).group(1))
                        break
            except Exception:  # noqa: BLE001 - 읽지 못하면 아래 안내
                pno = 0
    if not pno:
        raise HTTPException(status_code=400, detail="이 견적서에서 컴퓨존 상품 번호를 찾지 못했습니다.")
    product = {"pno": pno, "qty": 1, "category": entry.get("tab_label") or "", "name": label}
    if entry.get("cz_options"):
        product["options"] = entry["cz_options"]  # 🧠 RAM 사양 변경: 상품 페이지에서 그 메모리를 고른 뒤 담는다
    return {"items": [product, *extra_items],
            "label": label, "kind": "product"}


def _excel_exe() -> str:
    """설치된 Excel 실행 파일 경로(App Paths 레지스트리). 없으면 빈 문자열."""
    import winreg

    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\excel.exe") as k:
                path = str(winreg.QueryValue(k, None) or "").strip('"')
            if path and Path(path).is_file():
                return path
        except OSError:
            continue
    return ""


@app.post("/api/quotes/archive/{entry_id}/open")
def api_quote_archive_open(entry_id: str):
    """보관 파일을 서버 PC 화면의 Excel 로 연다(내려받지 않고 보관 폴더의 파일 그대로).

    미리보기용 숨은 Excel 워커(pdf_export)에 붙어 안 보이게 열리지 않도록 /x 로 따로 띄운다.
    """
    entry = quote_archive.get_entry(entry_id)
    if not entry:
        raise HTTPException(status_code=404, detail="보관 항목을 찾을 수 없습니다.")
    path = quote_archive.entry_path(entry)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="보관 파일이 없습니다(폴더에서 지워졌거나 옮겨짐).")
    try:
        exe = _excel_exe()
        if exe:
            subprocess.Popen([exe, "/x", str(path)], close_fds=True)
        else:
            os.startfile(str(path))  # noqa: S606 - Windows 전용, 연결 프로그램으로 열기
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"파일을 열지 못했습니다: {e}") from e
    return {"ok": True, "opened": str(path)}


# ---------------------------------------------------------------------------
# 컴퓨터 작업내역서 API
# ---------------------------------------------------------------------------
@app.get("/api/task-reports")
def api_get_task_reports():
    """저장된 작업내역서 목록 조회"""
    return {"reports": load_task_reports()}


def _sync_statement_from_report(report: dict) -> dict | None:
    """작업내역서 저장 → 연결된 거래명세서도 저장(한 방향). 명세서 저장이 실패해도 작업내역서 저장은 성공으로 둔다."""
    try:
        stmt = trade_statement.sync_from_task_report(report)
    except (OSError, ValueError) as e:
        return {"error": f"거래명세서 동시 저장 실패: {e}"}
    return {"id": stmt["id"], "doc_no": stmt.get("doc_no", ""), "total": stmt.get("total", 0)} if stmt else None


def _register_customer(info: dict | None, memo: str) -> dict | None:
    """거래명세서 · 작업내역서에 처음 쓴 거래처명이면 📒 거래처 목록에 등록한다. 실패해도 문서 저장은 성공으로 둔다."""
    try:
        added = customer_book.add_if_new(info, memo)
    except (OSError, ValueError):
        return None
    return {"id": added["id"], "name": added["name"]} if added else None


def _report_customer(report: dict) -> dict:
    return {k: report.get(f"customer_{k}", "") for k in ("name", "phone", "email", "address")}


@app.post("/api/task-reports")
def api_create_task_report(data: dict = Body(...)):
    """새 작업내역서 저장"""
    created = create_task_report(data)
    return {
        "status": "ok",
        "report": created,
        "statement": _sync_statement_from_report(created),
        "customer_added": _register_customer(_report_customer(created), "작업내역서 저장 때 자동 등록"),
    }


@app.get("/api/task-reports/backup/settings")
def api_task_report_backup_settings():
    """작업내역서 백업 폴더(서버 PC 기준 경로)"""
    return {"dir": get_backup_dir()}


@app.post("/api/task-reports/backup/choose-dir")
def api_task_report_backup_choose_dir(payload: dict = Body(default={})):
    """백업 폴더 지정. dir 를 주면 그 경로를, 없으면 서버 PC 화면에 폴더 선택 창을 띄운다."""
    typed = str(payload.get("dir") or "").strip()
    try:
        if typed:
            return {"ok": True, "dir": set_backup_dir(typed), "source": "typed"}
        picked = choose_backup_dir_dialog(get_backup_dir())
        if not picked:
            return {"ok": False, "dir": get_backup_dir(), "message": "폴더를 고르지 않았습니다."}
        return {"ok": True, "dir": set_backup_dir(picked), "source": "dialog"}
    except (OSError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f"폴더를 쓸 수 없습니다: {e}") from e


@app.post("/api/task-reports/backup")
def api_task_report_backup(payload: dict = Body(default={})):
    """저장된 작업내역서 전체를 백업 폴더에 ZIP 한 파일로 저장. 폴더가 없으면 428."""
    folder = get_backup_dir()
    if not folder:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": "백업 폴더를 먼저 지정하세요."})
    try:
        result = backup_all_task_reports(folder)
    except FileNotFoundError as e:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": str(e)}) from e
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"백업 파일을 쓰지 못했습니다: {e}") from e
    return {"ok": True, **result}


@app.post("/api/task-reports/backup/open-dir")
def api_task_report_backup_open_dir(payload: dict = Body(default={})):
    """백업 폴더(또는 방금 만든 ZIP 을 선택한 상태)를 서버 PC 화면의 탐색기로 연다."""
    folder = get_backup_dir()
    if not folder:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": "백업 폴더가 지정되어 있지 않습니다."})
    target = str(payload.get("path") or "")
    # 백업 폴더 안의 파일만 선택해 연다(다른 경로는 폴더만 연다).
    if not target or not Path(target).resolve().parent == Path(folder).resolve():
        target = folder
    try:
        if not open_in_explorer(target):
            raise HTTPException(status_code=404, detail=f"경로를 찾을 수 없습니다: {target}")
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"탐색기를 열지 못했습니다: {e}") from e
    return {"ok": True, "opened": target}


# ---------------------------------------------------------------------------
# 💽 전체 백업 (app/full_backup.py) — data/ 를 항목별로 골라 공용 백업 폴더에 ZIP 한 파일로
# ---------------------------------------------------------------------------
@app.get("/api/backup/full/info")
def api_full_backup_info():
    from app import full_backup

    return {"items": full_backup.info(), "dir": get_backup_dir(), "excluded": list(full_backup.EXCLUDED)}


@app.post("/api/backup/full")
def api_full_backup_start(payload: dict = Body(default={})):
    """백업 시작(백그라운드). 진행은 GET /api/backup/full/{id}. 백업 폴더가 없으면 428."""
    from app import full_backup

    folder = get_backup_dir()
    if not folder:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": "백업 폴더를 먼저 지정하세요."})
    try:
        return full_backup.start(folder, [str(k) for k in (payload.get("items") or [])])
    except FileNotFoundError as e:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": str(e)}) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@app.get("/api/backup/full/{job_id}")
def api_full_backup_status(job_id: str):
    from app import full_backup

    try:
        return full_backup.status(job_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="백업 작업을 찾을 수 없습니다.") from e


# ♻️ 자료 복구 (app/full_restore.py) — 자료를 통째로 바꾸고 장부 PIN 까지 되돌리므로 서버 PC 에서만 쓴다
def _server_pc_only(request: Request) -> None:
    sales_auth.check_origin(request)
    if not sales_auth.is_local(request):
        raise HTTPException(status_code=403, detail="자료 복구는 프로그램을 실행한 서버 PC 에서만 할 수 있습니다.")


def _restore_call(fn, *args):
    try:
        return fn(*args)
    except FileNotFoundError as e:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": str(e)}) from e
    except (ValueError, OSError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@app.get("/api/backup/restore/list", dependencies=[Depends(_server_pc_only)])
def api_restore_list():
    """백업 폴더에 있는 전체 백업 ZIP(최신순)"""
    return {"dir": get_backup_dir(), "files": full_restore.list_backups(get_backup_dir())}


@app.post("/api/backup/restore/inspect", dependencies=[Depends(_server_pc_only)])
def api_restore_inspect(payload: dict = Body(default={})):
    """목록의 ZIP(name) 내용 확인. pick=true 면 서버 PC 화면에 파일 고르기 창을 띄운다."""
    if payload.get("pick"):
        picked = full_restore.choose_zip_dialog(get_backup_dir())
        if not picked:
            return {"cancelled": True}
        return _restore_call(full_restore.inspect, Path(picked))
    return _restore_call(lambda: full_restore.inspect(full_restore.path_in_folder(get_backup_dir(), str(payload.get("name") or ""))))


@app.post("/api/backup/restore/start", dependencies=[Depends(_server_pc_only)])
def api_restore_start(payload: dict = Body(default={})):
    """복구 시작(백그라운드). 지금 자료를 백업 폴더에 자동 백업한 뒤 바꾸므로 백업 폴더가 없으면 428."""
    folder = get_backup_dir()
    if not folder:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": "백업 폴더를 먼저 지정하세요."})
    return _restore_call(full_restore.start, str(payload.get("token") or ""), [str(k) for k in (payload.get("items") or [])], folder)


@app.get("/api/backup/restore/{job_id}", dependencies=[Depends(_server_pc_only)])
def api_restore_status(job_id: str):
    try:
        return full_restore.status(job_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="복구 작업을 찾을 수 없습니다.") from e


@app.get("/api/task-reports/{report_id}")
def api_get_task_report_detail(report_id: str):
    """작업내역서 단건 조회"""
    report = get_task_report(report_id)
    if not report:
        raise HTTPException(status_code=404, detail="작업내역서를 찾을 수 없습니다.")
    return {"status": "ok", "report": report}


@app.put("/api/task-reports/{report_id}")
def api_update_task_report(report_id: str, data: dict = Body(...)):
    """작업내역서 수정"""
    updated = update_task_report(report_id, data)
    if not updated:
        raise HTTPException(status_code=404, detail="작업내역서를 찾을 수 없습니다.")
    return {
        "status": "ok",
        "report": updated,
        "statement": _sync_statement_from_report(updated),
        "customer_added": _register_customer(_report_customer(updated), "작업내역서 저장 때 자동 등록"),
    }


@app.delete("/api/task-reports/{report_id}")
def api_delete_task_report(report_id: str):
    """작업내역서 삭제"""
    deleted = delete_task_report(report_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="작업내역서를 찾을 수 없습니다.")
    return {"status": "ok", "message": "삭제되었습니다."}


# ---------------------------------------------------------------------------
# 📝 새 견적 만들기 (직접 작성 견적, app/manual_quote.py)
# ---------------------------------------------------------------------------
@app.get("/api/settings/default-form")
def api_default_form_get():
    """견적서 서식 창이 먼저 여는 서식(마지막에 받기 · 메일에 쓴 폼 1~8, 없으면 0)."""
    from app.app_settings import get_setting

    try:
        form = int(get_setting("default_quote_form", 0) or 0)
    except (TypeError, ValueError):
        form = 0
    return {"form": form if 1 <= form <= 8 else 0}


@app.post("/api/settings/default-form")
def api_default_form_set(payload: dict = Body(...)):
    from app.app_settings import set_setting

    try:
        form = int(payload.get("form") or 0)
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail="서식 번호는 1~8 입니다.") from e
    if not 1 <= form <= 8:
        raise HTTPException(status_code=400, detail="서식 번호는 1~8 입니다.")
    set_setting("default_quote_form", form)
    return {"form": form}


@app.get("/api/manual-quotes")
def api_get_manual_quotes():
    return {"quotes": manual_quote.load_manual_quotes()}


@app.post("/api/manual-quotes")
def api_save_manual_quote(data: dict = Body(...)):
    """id 가 있으면 수정, 없으면 새로 저장. 작성 창에서 저장하면 📤 PDF 가져오기 경고(import_warnings)는 확인한 것으로 지운다."""
    rec = manual_quote.save_manual_quote(data)
    if rec.get("import_warnings"):
        rec = manual_quote.set_fields(rec["id"], import_warnings=[]) or rec
    return {"status": "ok", "quote": rec}


# ---------------------------------------------------------------------------
# 🛒 컴퓨존 장바구니 담기 (app/compuzone_cart.py → 작업 프로그램 app/compuzone_cart_runner.py, Playwright + Edge)
# ---------------------------------------------------------------------------
@app.get("/api/compuzone/account")
def api_compuzone_account():
    from app import compuzone_cart

    return {**compuzone_cart.get_account(), "playwright": compuzone_cart.playwright_available()}


@app.post("/api/compuzone/account")
def api_compuzone_account_save(payload: dict = Body(...)):
    """아이디 · 비밀번호 저장(비밀번호는 DPAPI 암호화). 비밀번호를 비우면 기존 비밀번호 유지, 아이디를 비우면 삭제."""
    from app import compuzone_cart

    try:
        return compuzone_cart.set_account(str(payload.get("user") or ""), str(payload.get("password") or ""))
    except (ValueError, OSError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@app.post("/api/compuzone/session/clear")
def api_compuzone_session_clear():
    """저장해 둔 컴퓨존 로그인 상태를 지운다(공용 PC 등). 다음 담기 때 다시 로그인한다."""
    from app import compuzone_cart

    return {"ok": True, "cleared": compuzone_cart.clear_saved_session()}


@app.post("/api/compuzone/cart")
def api_compuzone_cart(payload: dict = Body(...)):
    """카드의 컴퓨존 상품들을 장바구니에 담는 작업을 시작한다. 진행은 GET /api/compuzone/cart/{id}."""
    from app import compuzone_cart

    try:
        return compuzone_cart.start(payload.get("items") or [], str(payload.get("label") or ""), str(payload.get("customer") or ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@app.get("/api/compuzone/cart/{job_id}")
def api_compuzone_cart_status(job_id: str):
    from app import compuzone_cart

    try:
        return compuzone_cart.status(job_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="장바구니 작업을 찾을 수 없습니다.") from e


@app.post("/api/quotes/upload")
async def api_quote_upload(file: UploadFile = File(...)):
    """📤 견적서 올리기. Excel(.xlsx)은 그대로, PDF 는 그 모양 그대로 Excel 로 바꿔(app/pdf_to_excel.py) 📥 보관 파일로 넣는다.
    폼1~8 에 맞추지 않는다. 거래처 · 합계는 목록 표시용으로만 읽는다(app/quote_import.py)."""
    from starlette.concurrency import run_in_threadpool

    from app import quote_import

    from app.quote_folder_import import ingest_quote_file

    name = file.filename or ""
    content = await file.read(quote_import.MAX_UPLOAD_BYTES + 1)
    try:
        # .xls/.xlsm 변환(Excel) · PDF 변환(PDFium 잠금)이 오래 걸릴 수 있어 이벤트 루프 밖에서 한다(다른 요청이 멈추지 않게).
        # 파일 하나 넣는 방법은 📂 폴더째 가져오기와 같은 함수다(app/quote_folder_import.py)
        return await run_in_threadpool(ingest_quote_file, content, name)
    except quote_import.ImportError_ as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except HTTPException:
        raise
    except Exception as e:  # 예상 못 한 오류도 화면에 이유가 보이게(전에는 "올리기 실패 (500)"만 보였다)
        logging.getLogger(__name__).exception("견적서 올리기 실패: %s", name)
        raise HTTPException(status_code=500, detail=f"올리기 중 오류가 났습니다({type(e).__name__}: {e})") from e


@app.post("/api/quotes/import-folder/pick")
def api_quote_import_folder_pick(payload: dict = Body(default={})):
    """📂 폴더째 가져오기 ①: 최상위 폴더를 고르고(직접 쓴 경로 또는 서버 PC 의 폴더 선택 창) 들어 있는 견적서를 미리 센다."""
    from app import quote_folder_import

    typed = str(payload.get("dir") or "").strip().strip('"')
    folder = typed or choose_backup_dir_dialog(
        "", description="견적서가 거래처별 · 년도별 · 날짜별로 들어 있는 최상위 폴더를 고르세요", allow_new=False)
    if not folder:
        return {"ok": False, "message": "폴더를 고르지 않았습니다."}
    try:
        return {"ok": True, **quote_folder_import.preview(folder)}
    except (OSError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@app.post("/api/quotes/import-folder")
def api_quote_import_folder_start(payload: dict = Body(...)):
    """📂 폴더째 가져오기 ②: 고른 폴더 아래 모든 견적서를 📥 보관 파일로 넣는 작업을 시작한다. 진행은 GET …/{job_id}."""
    from app import quote_folder_import

    folder = str(payload.get("dir") or "").strip()
    if not folder:
        raise HTTPException(status_code=400, detail="폴더를 먼저 고르세요.")
    try:
        job_id = quote_folder_import.start(folder, register_customers=bool(payload.get("register_customers", True)))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"ok": True, "job_id": job_id}


@app.get("/api/quotes/import-folder/{job_id}")
def api_quote_import_folder_status(job_id: str):
    from app import quote_folder_import

    try:
        return quote_folder_import.status(job_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="가져오기 작업을 찾을 수 없습니다.") from e


@app.post("/api/quotes/import-folder/{job_id}/cancel")
def api_quote_import_folder_cancel(job_id: str):
    from app import quote_folder_import

    try:
        quote_folder_import.cancel(job_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="가져오기 작업을 찾을 수 없습니다.") from e
    return {"ok": True}


@app.get("/api/quotes/archive/{entry_id}/source-pdf")
def api_quote_archive_source_pdf(entry_id: str):
    """📤 PDF 로 올린 보관 파일의 원본 PDF 를 새 탭으로 본다."""
    entry = quote_archive.get_entry(entry_id)
    path = quote_archive.source_pdf_path(entry) if entry else None
    if not path:
        raise HTTPException(status_code=404, detail="원본 PDF 가 없습니다.")
    stem = quote_archive.safe_filename_part(entry.get("source_file") or f"{entry_id}.pdf", 120) or "견적서.pdf"
    return Response(content=path.read_bytes(), media_type="application/pdf",
                    headers={"Content-Disposition": f"inline; filename=\"source.pdf\"; filename*=UTF-8''{quote(stem)}"})


@app.get("/api/manual-quotes/{quote_id}/source-pdf")
def api_manual_quote_source_pdf(quote_id: str):
    """📤 PDF 에서 만든 작성본의 원본 PDF 를 새 탭으로 본다."""
    rec = manual_quote.get_manual_quote(quote_id)
    path = manual_quote.source_pdf_path(rec) if rec else None
    if not path:
        raise HTTPException(status_code=404, detail="원본 PDF 가 없습니다.")
    stem = quote_archive.safe_filename_part(rec.get("source_file") or f"{quote_id}.pdf", 120) or "견적서.pdf"
    return Response(content=path.read_bytes(), media_type="application/pdf",
                    headers={"Content-Disposition": f"inline; filename=\"source.pdf\"; filename*=UTF-8''{quote(stem)}"})


@app.delete("/api/manual-quotes/{quote_id}")
def api_delete_manual_quote(quote_id: str):
    if not manual_quote.delete_manual_quote(quote_id):
        raise HTTPException(status_code=404, detail="저장된 견적을 찾을 수 없습니다.")
    return {"status": "ok"}


@app.post("/api/manual-quotes/excel")
def api_manual_quote_excel(payload: dict = Body(...)):
    """작성 중인 직접 견적(payload.quote)을 고른 서식(payload.form) 하나로 내보낸다.

    unitprice=0 이면 단가 미표시, archive=1 이면 견적서 보관함에도 저장, email=1 이면 메일 초안,
    pdf=1 이면 PDF 미리보기. 마진 · 만원 올림은 적용하지 않는다(입력한 부가세 포함 단가 그대로).
    """
    raw_quote = payload.get("quote") or {}
    # 보관본을 원본 작성 견적과 잇는 id (clean_record 가 모르는 키는 버리므로 먼저 꺼낸다. 저장 전이면 "")
    manual_id = str(raw_quote.get("id") or "").strip()[:40]
    record = manual_quote.clean_record(raw_quote)
    form = record["form"]
    hide_prices = not bool(payload.get("unitprice", 1))
    try:
        result = manual_quote.to_result(record)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    picked = result.quotes[0]
    override = manual_quote.info_override(record)
    info = {**load_quote_info(), **override}
    customer_name = quote_archive.safe_filename_part(info.get("customer_name") or "", 40) or "거래처미지정"
    title = quote_archive.safe_filename_part(record["title"], 40)
    name_parts = [p for p in (customer_name, manual_quote.TAB_LABEL, title) if p]
    kr_label = "_".join(name_parts) + f"_폼{form}{FORM_LABELS[form]}"
    if hide_prices:
        kr_label += "_단가미표시"
    return _deliver_quote_excel(
        result,
        picked,
        selected_forms=[form],
        hide_prices=hide_prices,
        kind_label="",
        ascii_name=f"quote_manual_form{form}_{result.quote_date}.xlsx",
        display_name=f"{kr_label}_{result.quote_date}.xlsx",
        # 같은 품목 · 같은 서식 · 같은 견적정보면 미리보기 PDF 를 다시 만들지 않는다
        base_key=["manual", hide_prices, info, record],
        archive_meta={"kind": "manual", "category": "manual", "margin": None, "manual_id": manual_id or None},
        mail_model=record["title"] or picked.model,
        archive=int(bool(payload.get("archive"))),
        email=int(bool(payload.get("email"))),
        pdf=int(bool(payload.get("pdf"))),
        csv=int(bool(payload.get("csv"))),
        quote_date=record["quote_date"],
        info_override=override,
        min_item_rows=manual_quote.MIN_ITEM_ROWS,
    )


# ---------------------------------------------------------------------------
# 🧾 거래명세서 (app/trade_statement.py) — 폼5 모양 거래명세표 위아래 두 벌, 서명본 보관
# ---------------------------------------------------------------------------
# ⭐ 찜 · 📦 견적 바구니 (app/wish_basket.py) — data/basket/wish_basket.json. 모든 API 가 전체 상태를 돌려준다
# ---------------------------------------------------------------------------
def _wb(fn, *args):
    try:
        return fn(*args)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@app.get("/api/wish-basket")
def api_wish_basket():
    return wish_basket.state()


@app.post("/api/wish")
def api_wish_add(data: dict = Body(...)):
    return _wb(wish_basket.wish_add, data)


@app.post("/api/wish/check")
def api_wish_check():
    """찜한 컴퓨존 상품의 지금 판매가를 다시 읽는다(상품 수만큼 컴퓨존에 접속, 수 초 걸림)."""
    return wish_basket.wish_check_prices()


@app.put("/api/wish/{wish_id}")
def api_wish_note(wish_id: str, data: dict = Body(...)):
    return wish_basket.wish_note(wish_id, data.get("note"))


@app.delete("/api/wish/{wish_id}")
def api_wish_remove(wish_id: str):
    return wish_basket.wish_remove(wish_id)


@app.post("/api/basket/add")
def api_basket_add(data: dict = Body(...)):
    return _wb(wish_basket.basket_add, data.get("rows"))


@app.put("/api/basket")
def api_basket_save(data: dict = Body(...)):
    return _wb(wish_basket.basket_save, data)


@app.delete("/api/basket")
def api_basket_clear():
    return wish_basket.basket_clear()


def _wb_file(fid: str):
    path = wish_basket.file_path(fid)
    if not path:
        raise HTTPException(status_code=404, detail="견적서 파일이 없습니다(지워졌거나 예전 방식으로 담은 항목).")
    return path


@app.get("/api/wish-basket/file/{fid}")
def api_wb_file(fid: str, name: str = ""):
    """찜 · 바구니에 남긴 카드 견적서 Excel 을 내려준다(name = 저장할 때의 파일 이름)."""
    path = _wb_file(fid)
    fname = _strip_margin_label(name) if name.lower().endswith(".xlsx") else f"견적서_{fid}.xlsx"
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=\"quote_{fid}.xlsx\"; filename*=UTF-8''{quote(fname)}"},
    )


@app.get("/api/wish-basket/file/{fid}/pdf")
def api_wb_file_pdf(fid: str):
    """찜 · 바구니에 남긴 견적서를 앱 안에서 바로 보게 PDF 로 돌려준다(파일은 바뀌지 않으므로 번호로 캐시). Excel 이 없으면 503."""
    path = _wb_file(fid)
    try:
        pdf_bytes = pdf_export.cached_pdf(f"wish-basket|{fid}", path.read_bytes)
    except (RuntimeError, OSError) as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    return Response(content=pdf_bytes, media_type="application/pdf", headers={"Content-Disposition": "inline"})


def _old_stash_meta(fid: str, raw: bytes, filename: str) -> dict:
    """21.01 까지 담아 항목 값(json)이 없는 견적서: 담은 줄과 견적서에 찍힌 글자에서 얻는다."""
    row = wish_basket.find_by_file(fid)
    source, form = str(row.get("source") or ""), int(row.get("form") or 0)
    head = archive_edit.sheet_head(raw)
    name = head.get("name") or _name_from_filename(filename)
    tail = re.search(r"(\d{4}-\d{2}-\d{2})(?=\.xlsx$)", filename)
    pct = re.search(r"마진 (\d+)% 견적", filename)
    category = "apple" if source.startswith("🍎") else "" if row.get("pno") else "custom"
    return {
        "kind": "card", "category": category, "model": row.get("name") or "", "tab_label": source.lstrip("🍎💻 ").strip(),
        "quotes": 1, "forms": [form] if form in FORM_LABELS else [], "total": int(row.get("unit_price") or 0),
        "customer": name, "customer_info": manual_quote.clean_customer({**head, "name": name}),
        "quote_date": head.get("date") or (tail.group(1) if tail else ""), "items": row.get("items") or None,
        "show_prices": "_단가미표시" not in filename, "cz_product_no": row.get("pno") or None,
        "margin": None if category == "apple" else 30 if "소비자견적" in filename else 0 if "원가견적" in filename else int(pct.group(1)) if pct else None,
    }


@app.post("/api/wish-basket/file/{fid}/save")
def api_wb_file_save(fid: str, payload: dict = Body(default={})):
    """💾 저장: 찜 · 바구니에 남긴 견적서를 그대로 🗂️ 견적서 목록(📥 보관)에 넣는다. 이미 넣었으면 force 가 있을 때만 하나 더."""
    path = _wb_file(fid)
    if not payload.get("force"):
        same = next((e for e in quote_archive.list_entries() if e.get("wb_file") == fid and not e.get("missing")), None)
        if same:
            return {"ok": True, "exists": True, "entry": same}
    try:
        raw = path.read_bytes()
        filename = str(wish_basket.find_by_file(fid).get("filename") or "") or "견적서.xlsx"
        meta = wish_basket.file_meta(fid) or _old_stash_meta(fid, raw, filename)
        entry = quote_archive.add_entry(raw, filename=filename, meta={**meta, "wb_file": fid})
    except OSError as e:
        raise HTTPException(status_code=409, detail="견적서 파일을 저장하지 못했습니다. Excel 에서 열려 있으면 닫고 다시 하세요.") from e
    return {"ok": True, "entry": entry}


@app.post("/api/wish-basket/file/{fid}/open")
def api_wb_file_open(fid: str):
    """찜 · 바구니의 카드 견적서를 서버 PC 의 Excel 로 연다(보관함 📊 열기와 같이 /x 로 따로 띄움)."""
    path = _wb_file(fid)
    try:
        exe = _excel_exe()
        if exe:
            subprocess.Popen([exe, "/x", str(path)], close_fds=True)
        else:
            os.startfile(str(path))  # noqa: S606 - Windows 전용
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"파일을 열지 못했습니다: {e}") from e
    return {"ok": True}


# ---------------------------------------------------------------------------
# 🗒️ 메모장 (app/memo_book.py) — 글 + 그림, data/memos/
# ---------------------------------------------------------------------------
@app.get("/api/memos")
def api_memos():
    return {"memos": memo_book.list_memos(), "max_images": memo_book.MAX_IMAGES}


@app.post("/api/memos")
def api_save_memo(data: dict = Body(...)):
    """id 가 있으면 수정, 없으면 새 메모. images: [{file} | {data: dataURL, name}]"""
    try:
        return {"status": "ok", "memo": memo_book.save_memo(data)}
    except memo_book.MemoConflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"메모를 저장하지 못했습니다: {e}") from e


@app.post("/api/memos/backup")
def api_memo_backup():
    """메모 목록 + 그림 파일을 백업 폴더(작업내역서 · 거래처 · 견적서와 같은 폴더)에 ZIP 으로. 폴더가 없으면 428."""
    folder = get_backup_dir()
    if not folder:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": "백업 폴더를 먼저 지정하세요(⚙️ 설정 → 📋 작업내역서의 📁 백업 폴더)."})
    try:
        return {"ok": True, **memo_book.backup_memos(folder)}
    except FileNotFoundError as e:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": str(e)}) from e
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"백업 파일을 쓰지 못했습니다: {e}") from e


@app.post("/api/memos/{memo_id}/pin")
def api_pin_memo(memo_id: str, payload: dict = Body(default={})):
    memo = memo_book.set_pinned(memo_id, bool(payload.get("pinned")))
    if not memo:
        raise HTTPException(status_code=404, detail="메모를 찾을 수 없습니다.")
    return {"status": "ok", "memo": memo}


@app.delete("/api/memos/{memo_id}")
def api_delete_memo(memo_id: str):
    if not memo_book.delete_memo(memo_id):
        raise HTTPException(status_code=404, detail="메모를 찾을 수 없습니다.")
    return {"status": "ok"}


@app.get("/api/memos/images/{file}")
def api_memo_image(file: str):
    path = memo_book.image_path(file)
    if not path:
        raise HTTPException(status_code=404, detail="그림을 찾을 수 없습니다.")
    return Response(
        content=path.read_bytes(),
        media_type=memo_book.MEDIA_TYPES.get(path.suffix.lstrip(".").lower(), "application/octet-stream"),
        headers={"Cache-Control": "private, max-age=86400"},
    )


# ---------------------------------------------------------------------------
@app.get("/api/trade-statements")
def api_trade_statements():
    return {"statements": trade_statement.load_statements(), "max_items": trade_statement.MAX_ITEMS}


@app.post("/api/trade-statements")
def api_save_trade_statement(data: dict = Body(...)):
    """id 가 있으면 수정, 없으면 새로 저장(번호 TS-YYYYMMDD-NN 자동)."""
    try:
        stmt = trade_statement.save_statement(data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    # 칸에 직접 쓴 공급받는자만 본다(빈 칸이면 견적처를 쓰는데, 그건 이미 거래처 화면에서 고른 값이다).
    added = _register_customer(stmt.get("customer_info"), "거래명세서 저장 때 자동 등록")
    return {"status": "ok", "statement": stmt, "customer_added": added}


@app.post("/api/trade-statements/from-quote")
def api_trade_statement_from_quote(data: dict = Body(...)):
    """🗂️ 견적서 목록의 한 줄(kind: manual | archive, id)로 새 거래명세서를 만든다(발행일 = 오늘)."""
    try:
        fields, warnings = trade_statement.fields_from_quote(str(data.get("kind") or ""), str(data.get("id") or ""))
        stmt = trade_statement.save_statement(fields)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"status": "ok", "statement": stmt, "warnings": warnings}


_for_sale_lock = threading.Lock()


@app.post("/api/trade-statements/for-sale")
def api_trade_statement_for_sale(data: dict = Body(...)):
    """[판매처리]: 서류(kind: statement | report | manual | archive, id)의 거래명세서를 찾거나 만들어 id 를 돌려준다.

    매출은 여기서 만들지 않는다. 판매관리 창(PIN)의 매출 확정 창이 만든다.
    견적서로 만든 명세서가 이미 있으면 다시 만들지 않는다. 그 뒤 견적서가 바뀌었으면 differs 로 알리고,
    화면이 물어본 답(update: true | false)과 함께 다시 부르면 그대로 따른다.
    """
    kind, ref_id = str(data.get("kind") or ""), str(data.get("id") or "")
    out: dict = {"created": False, "already": False, "warnings": []}
    try:
        with _for_sale_lock:
            if kind == "statement":
                stmt = trade_statement.get_statement(ref_id)
            elif kind == "report":
                stmt = next((s for s in trade_statement.load_statements() if s.get("task_report_id") == ref_id), None)
                if not stmt:
                    report = get_task_report(ref_id)
                    if not report:
                        raise LookupError("작업내역서를 찾을 수 없습니다.")
                    stmt = trade_statement.sync_from_task_report(report)
                    if not stmt:
                        raise ValueError("작업 내역이 비어 있어 판매로 넘길 수 없습니다.")
                    out["created"] = True
            else:
                fields, warnings = trade_statement.fields_from_quote(kind, ref_id)

                def same(s: dict) -> bool:
                    return s.get("items") == fields["items"] and trade_statement.clean_customer(s.get("customer_info")) == fields["customer_info"]

                # 카드 견적은 [판매처리]마다 새로 보관되므로, 오늘 같은 거래처 · 같은 품목으로 만든 것도 같은 견적으로 본다
                found = [s for s in trade_statement.load_statements() if s.get("quote_ref") == fields["quote_ref"]
                         or (kind == "archive" and str(s.get("quote_ref") or "").startswith("archive:")
                             and s.get("issue_date") == fields["issue_date"] and same(s))]
                open_ = [s for s in found if not sales_money.statement_in_use(s["id"])]
                stmt = (open_ or found or [None])[0]
                if not stmt:
                    if trade_statement.total_of(fields["items"]) <= 0:
                        raise ValueError("합계가 0원이라 판매로 넘길 수 없습니다.")
                    stmt = trade_statement.save_statement(fields)
                    _register_customer(stmt.get("customer_info"), "판매처리 때 자동 등록")
                    out.update(created=True, warnings=warnings)
                elif open_ and not same(stmt):
                    if data.get("update") is None:
                        return {**out, "differs": True, "doc_no": stmt.get("doc_no", ""), "signed": bool(stmt.get("signed"))}
                    if data.get("update"):
                        stmt = trade_statement.save_statement({**stmt, **{k: fields[k] for k in ("title", "customer_info", "items", "show_prices")}})
                        _register_customer(stmt.get("customer_info"), "판매처리 때 자동 등록")
            if not stmt:
                raise LookupError("거래명세서를 찾을 수 없습니다.")
            if int(stmt.get("total") or 0) <= 0:
                raise ValueError("합계가 0원이라 판매로 넘길 수 없습니다. 무상 작업은 매출에 넣지 않습니다.")
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {**out, "statement_id": stmt["id"], "doc_no": stmt.get("doc_no", ""), "already": sales_money.statement_in_use(stmt["id"])}


@app.delete("/api/trade-statements/{stmt_id}")
def api_delete_trade_statement(stmt_id: str):
    if sales_money.statement_in_use(stmt_id):
        raise HTTPException(status_code=409, detail="매출로 확정한 거래명세서입니다. 판매관리에서 매출을 먼저 취소해 주세요.")
    if not trade_statement.delete_statement(stmt_id):
        raise HTTPException(status_code=404, detail="거래명세서를 찾을 수 없습니다.")
    return {"status": "ok"}


def _statement_stem(clean: dict) -> str:
    cust = quote_archive.safe_filename_part(trade_statement._customer_info(clean)["name"], 40) or "거래처미지정"
    return "_".join(x for x in ("거래명세표", cust, quote_archive.safe_filename_part(clean["doc_no"], 40) or clean["issue_date"]) if x)


def _statement_pdf_key(clean: dict) -> str:
    return json.dumps(["trade_statement", clean, load_quote_info()], ensure_ascii=False, sort_keys=True, default=str)


@app.post("/api/trade-statements/preview")
def api_trade_statement_preview(payload: dict = Body(...)):
    """작성 중인 명세서(payload.statement)의 PDF 미리보기 · 인쇄용. 파일로 받기는 POST /api/doc/download."""
    rec = payload.get("statement") or {}
    try:
        buf = trade_statement.build_statement_excel(rec)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    clean = trade_statement.clean_record(rec)
    try:
        pdf_bytes = pdf_export.cached_pdf(_statement_pdf_key(clean), buf.getvalue)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="trade_statement.pdf"; filename*=UTF-8\'\'{quote(_statement_stem(clean) + ".pdf")}'},
    )


@app.post("/api/trade-statements/backup")
def api_trade_statement_backup():
    """명세서 목록 + 서명본 파일을 백업 폴더(작업내역서와 같은 폴더)에 ZIP 으로. 폴더가 없으면 428."""
    folder = get_backup_dir()
    if not folder:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": "백업 폴더를 먼저 지정하세요(작업내역서 창의 📁 폴더 지정)."})
    try:
        return {"ok": True, **trade_statement.backup_statements(folder)}
    except FileNotFoundError as e:
        raise HTTPException(status_code=428, detail={"code": "no_dir", "message": str(e)}) from e
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"백업 파일을 쓰지 못했습니다: {e}") from e


@app.post("/api/trade-statements/open-dir")
def api_trade_statement_open_dir(payload: dict = Body(default={})):
    """서명본 폴더(data/trade_statements/signed/)를 서버 PC 탐색기로 연다. id 를 주면 그 서명본 파일을 선택한 상태로."""
    trade_statement.SIGNED_DIR.mkdir(parents=True, exist_ok=True)
    target = str(trade_statement.SIGNED_DIR)
    rec = trade_statement.get_statement(str(payload.get("id") or ""))
    path = trade_statement.signed_path(rec) if rec else None
    if path:
        target = str(path)
    try:
        open_in_explorer(target)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"탐색기를 열지 못했습니다: {e}") from e
    return {"ok": True, "opened": target}


@app.post("/api/trade-statements/{stmt_id}/signed")
async def api_trade_statement_attach(stmt_id: str, file: UploadFile = File(...)):
    """서명받은 명세서(스캔 PDF · 사진)를 올려 보관하고 서명 완료로 표시한다."""
    content = await file.read()
    try:
        rec = trade_statement.attach_signed(stmt_id, file.filename or "", content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except KeyError as e:
        raise HTTPException(status_code=404, detail="거래명세서를 찾을 수 없습니다.") from e
    return {"status": "ok", "statement": rec}


@app.get("/api/trade-statements/{stmt_id}/signed")
def api_trade_statement_signed_view(stmt_id: str):
    rec = trade_statement.get_statement(stmt_id)
    path = trade_statement.signed_path(rec) if rec else None
    if not path:
        raise HTTPException(status_code=404, detail="보관된 서명본 파일이 없습니다.")
    media = {
        ".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
    }.get(path.suffix.lower(), "application/octet-stream")
    name = rec.get("signed_file_orig") or path.name
    return Response(
        content=path.read_bytes(),
        media_type=media,
        headers={
            "Content-Disposition": f'inline; filename="signed{path.suffix}"; filename*=UTF-8\'\'{quote(name)}',
            "Cache-Control": "no-store",
        },
    )


@app.delete("/api/trade-statements/{stmt_id}/signed")
def api_trade_statement_detach(stmt_id: str):
    rec = trade_statement.detach_signed(stmt_id)
    if not rec:
        raise HTTPException(status_code=404, detail="거래명세서를 찾을 수 없습니다.")
    return {"status": "ok", "statement": rec}
