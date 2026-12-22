# -*- coding: utf-8 -*-
"""견적처/공급자 정보 저장·관리 (quote_info.json)"""
from __future__ import annotations

import functools
import json
import re
import threading
from pathlib import Path

from app.config import SUPPLIER
from app.phone_format import format_phone

from app.data_paths import QUOTE_INFO_FILE as DATA_FILE  # data/settings/quote_info.json

DEFAULT_INFO = {
    "supplier_name": SUPPLIER.get("name", "대한민국주식회사"),
    "supplier_manager": SUPPLIER.get("manager", "홍길동대표"),
    "supplier_address": SUPPLIER.get("address", "서울시"),
    "supplier_phone": SUPPLIER.get("phone", "010-1234-5678"),
    "supplier_email": SUPPLIER.get("email", "email1234@gmail.com"),
    # 사업자등록번호: 견적서 폼7·폼8 등록번호 칸과 작업내역서에 쓰인다(기존 고정값을 기본값으로 둔다)
    "supplier_business_number": SUPPLIER.get("business_number", "121-18-24250"),
    "customer_name": "대한민국주식회사",
    "customer_manager": "홍길동대표",
    "customer_address": "서울시",
    "customer_phone": "010-1234-5678",
    "customer_email": "email1234@gmail.com",
    "quote_date": "",  # 빈 값이면 당일 날짜 사용
    # 입금 계좌 (계좌번호를 넣으면 모든 Excel 견적서 하단에 표시)
    "bank_name": "",
    "bank_account": "",
    "bank_holder": "",
}


def parse_won(value, default: int = 0) -> int:
    raw = (
        str(value if value is not None else "")
        .replace(",", "")
        .replace("원", "")
        .replace(" ", "")
        .strip()
    )
    if raw == "":
        return int(default)
    try:
        return max(0, int(float(raw)))
    except (TypeError, ValueError):
        return int(default)


# ---------------------------------------------------------------------------
# 추가 품목(메인창 상단 🖥️ 모니터 · ⌨️ 키.마 · 🧠 RAM · 🛠️ 세팅비) — app_settings.json 의 quote_extras
#   {"margin": 모니터 · 키.마 공용 마진율, "monitor": [{"name", "pno", "price", "spec", "qty"}, …], "keyboard": {"name", "pno", "price", "spec", "margin"}, "setup": {"price"},
#    "custom": [{"name", "price", "qty"}],
#    "ram": {"<카드 완제품 상품 번호>": {"mode": "add", "name", "pno", "price", "qty", "spec"}
#                                     | {"mode": "change", "pno", "ea", "name", "price"}}}
# 모니터 · 키.마는 컴퓨존 목록(app/compuzone_extras.py)에서 고른 상품, 세팅비는 사용자가 넣은 금액이며 목록의 모든 카드에 들어간다.
# RAM 은 카드(완제품 상품 번호)마다 따로: 빈 슬롯이 있으면 그 사양에 맞는 메모리를 더하고(add),
# 풀뱅크면 그 완제품의 컴퓨존 '사양 변경' 메모리 선택지로 바꾼다(change) — 적용은 quote_engine.apply_ram_pick.
# 모니터는 여러 모델을 수량과 함께 고른다(목록). 예전에 저장한 모델 하나({...})는 읽을 때 한 줄짜리 목록으로 바꾼다.
# 항목이 있으면 그 품목이 '포함(O)'이다. 메인창 ③ 줄 버튼으로 고른 것을 지우지 않고 끌 수 있다(set_extra_on):
# 모니터 · 키.마 · 세팅비는 "off": ["monitor", …], 사용자 추가 품목 줄과 카드별 RAM 은 그 항목의 "off": true. quote_info.save_quote_info() 는 모달이 안 보낸 키를 지우므로 여기 두지 않는다.
# ---------------------------------------------------------------------------
EXTRAS_SETTING_KEY = "quote_extras"
EXTRA_PICK_KINDS = ("monitor", "keyboard")  # 모든 카드에 넣는 컴퓨존 상품
EXTRA_KIND_CATEGORY = {"monitor": "모니터", "keyboard": "키보드마우스", "ram": "메모리", "setup": "초기 세팅비"}
MONITOR_MAX = 5  # 모니터 모델 수. app.js 의 XP_MONITOR_MAX 와 같게
MONITOR_MAX_QTY = 20  # 모델마다 수량. app.js 의 XP_MONITOR_MAX_QTY 와 같게
RAM_MAX_QTY = 4
RAM_MAX_CARDS = 200  # 카드별 RAM 선택을 이만큼만 기억한다(오래된 것부터 버림)
EXTRA_MARGIN_MAX = 200  # 모니터 · 키.마 별도 마진율(%) 상한. 전체 마진(C·25·20…) 버튼과 상관없이 이 값만 쓴다
EXTRA_MARGIN_KEY = "margin"  # quote_extras 안의 모니터 · 키.마 공용 마진율(➕ 추가옵션 창). 품목의 margin 은 이 값을 따른다
CUSTOM_EXTRA_KEY = "custom"  # ➕ 추가옵션 창에서 사용자가 적은 품목 [{"name", "price", "qty"}] — 모든 카드에 들어감
CUSTOM_EXTRA_CAT = "추가품목"
EXTRA_OFF_KEY = "off"  # 고른 채로 꺼 둔 품목 표시
EXTRA_OFF_KINDS = ("monitor", "keyboard", "setup")
CUSTOM_EXTRA_MAX = 10
CUSTOM_PRICE_LIMIT = 100_000_000


_extras_lock = threading.RLock()


def _extras_locked(fn):
    """추가 품목은 읽고 → 고쳐 → 저장하므로, 연달아 눌러 요청이 겹쳐도 앞의 선택이 사라지지 않게 한 번에 하나씩 한다."""
    @functools.wraps(fn)
    def wrap(*args, **kwargs):
        with _extras_lock:
            return fn(*args, **kwargs)
    return wrap


def _clean_monitors(raw) -> list[dict]:
    """고른 모니터 목록. 예전 형식(모델 하나 = dict)도 받고, 상품 번호가 겹치면 앞의 것만 남긴다."""
    out: list[dict] = []
    for it in [raw] if isinstance(raw, dict) else raw if isinstance(raw, list) else []:
        if not isinstance(it, dict):
            continue
        pno, price, name = _to_int(it.get("pno")), _to_int(it.get("price")), str(it.get("name") or "").strip()[:200]
        if pno and price and name and all(m["pno"] != pno for m in out):
            out.append({"name": name, "pno": pno, "price": price, "spec": str(it.get("spec") or "")[:200],
                        "qty": min(MONITOR_MAX_QTY, max(1, _to_int(it.get("qty")) or 1))})
    return out[:MONITOR_MAX]


def _clean_custom_item(it) -> dict | None:
    """사용자 추가 품목 한 줄. 단가는 할인용으로 음수도 받는다. 품명이 없거나 단가가 0 이면 버린다."""
    if not isinstance(it, dict):
        return None
    name = str(it.get("name") or "").strip()[:200]
    try:
        price = int(str(it.get("price") or "0").replace(",", "").strip() or 0)
    except ValueError:
        return None
    price = max(-CUSTOM_PRICE_LIMIT, min(CUSTOM_PRICE_LIMIT, price))
    qty = min(99, max(1, _to_int(it.get("qty")) or 1))
    if not (name and price):
        return None
    return {"name": name, "price": price, "qty": qty, **({EXTRA_OFF_KEY: True} if it.get(EXTRA_OFF_KEY) else {})}


def _shared_margin(raw: dict) -> int:
    """공용 마진율. 16.22 까지는 품목마다 따로 저장했으므로 공용 값이 없으면 고른 품목의 마진을 이어받는다."""
    if EXTRA_MARGIN_KEY in raw:
        return min(EXTRA_MARGIN_MAX, _to_int(raw.get(EXTRA_MARGIN_KEY)))
    for kind in EXTRA_PICK_KINDS:
        it = raw.get(kind)
        if isinstance(it, dict) and _to_int(it.get("margin")):
            return min(EXTRA_MARGIN_MAX, _to_int(it.get("margin")))
    return 0


def _to_int(value) -> int:
    try:
        return max(0, int(str(value or "0").replace(",", "").strip() or 0))
    except ValueError:
        return 0


def _clean_ram_pick(it) -> dict | None:
    if not isinstance(it, dict):
        return None
    pno, price, name = _to_int(it.get("pno")), _to_int(it.get("price")), str(it.get("name") or "").strip()[:200]
    if not (pno and price and name):
        return None
    off = {EXTRA_OFF_KEY: True} if it.get(EXTRA_OFF_KEY) else {}
    if it.get("mode") == "change":
        ea = _to_int(it.get("ea"))
        return {"mode": "change", "pno": pno, "ea": ea, "name": name, "price": price, **off} if ea else None
    if it.get("mode") == "add":
        return {"mode": "add", "pno": pno, "name": name, "price": price,
                "qty": min(RAM_MAX_QTY, max(1, _to_int(it.get("qty")) or 1)), "spec": str(it.get("spec") or "")[:200], **off}
    return None


def _migrate_old_extras() -> dict:
    """16.01 까지 ⚙️ 설정(quote_info.json)에 두던 모니터 · 키.마 모델(컴퓨존에서 고른 것, 상품 번호가 있는 것만)을
    한 번 옮긴다. quote_extras 가 아직 없을 때만 부르고, 옮긴 뒤(빈 값이라도) 저장해 다시 부르지 않는다.
    예전 기본 금액(모니터 180,000 · 키.마 30,000, 모델 없음)과 세팅비는 옮기지 않는다(버튼을 눌러 다시 정함)."""
    from app.app_settings import set_setting

    migrated: dict[str, dict] = {}
    try:
        old = json.loads(DATA_FILE.read_text(encoding="utf-8")) if DATA_FILE.exists() else {}
    except (OSError, ValueError):
        old = {}
    if isinstance(old, dict):
        for kind in EXTRA_PICK_KINDS:
            pno = _to_int(old.get(f"{kind}_pno"))
            name = str(old.get(f"{kind}_name") or "").strip()
            price = _to_int(re.sub(r"[^0-9]", "", str(old.get(f"{kind}_price") or "")))
            if pno and name and price:
                migrated[kind] = {"name": name, "pno": pno, "price": price, "spec": ""}
    try:
        set_setting(EXTRAS_SETTING_KEY, migrated)
    except OSError:
        pass
    return migrated


def load_quote_extras() -> dict:
    """고른 추가 품목 {kind: {...}}, RAM 은 {"ram": {카드 상품 번호: 선택}}. 값이 잘못된 항목은 뺀다."""
    from app.app_settings import get_setting

    raw = get_setting(EXTRAS_SETTING_KEY, None)
    if raw is None:
        raw = _migrate_old_extras()
    out: dict = {EXTRA_MARGIN_KEY: 0}
    if not isinstance(raw, dict):
        return out
    margin = out[EXTRA_MARGIN_KEY] = _shared_margin(raw)
    monitors = _clean_monitors(raw.get("monitor"))
    if monitors:
        out["monitor"] = monitors
    for kind in ("keyboard",):
        it = raw.get(kind)
        if not isinstance(it, dict):
            continue
        pno, price, name = _to_int(it.get("pno")), _to_int(it.get("price")), str(it.get("name") or "").strip()
        if pno and price and name:
            out[kind] = {"name": name, "pno": pno, "price": price, "spec": str(it.get("spec") or "")[:200],
                         "margin": margin}
    setup = raw.get("setup")
    if isinstance(setup, dict) and _to_int(setup.get("price")) > 0:
        out["setup"] = {"price": _to_int(setup.get("price"))}
    custom = raw.get(CUSTOM_EXTRA_KEY)
    if isinstance(custom, list):
        rows = [r for r in (_clean_custom_item(it) for it in custom) if r][:CUSTOM_EXTRA_MAX]
        if rows:
            out[CUSTOM_EXTRA_KEY] = rows
    ram = raw.get("ram")
    if isinstance(ram, dict) and "name" not in ram:  # 예전(16.01 직후) 모든 카드 공용 형식은 버린다
        picks = {str(k): v for k, v in ((k, _clean_ram_pick(v)) for k, v in ram.items()) if str(k).isdigit() and v}
        if picks:
            out["ram"] = picks
    saved_off = raw.get(EXTRA_OFF_KEY)
    off = [k for k in EXTRA_OFF_KINDS if isinstance(saved_off, list) and k in saved_off and k in out]
    if off:
        out[EXTRA_OFF_KEY] = off
    return out


def _set_off(extras: dict, kind: str, off: bool) -> None:
    kinds = [k for k in extras.get(EXTRA_OFF_KEY, []) if k != kind] + ([kind] if off else [])
    extras.pop(EXTRA_OFF_KEY, None)
    if kinds:
        extras[EXTRA_OFF_KEY] = kinds


@_extras_locked
def set_extra_on(kind: str, on: bool, product_no: int | str | None = None, index: int | None = None, name: str = "") -> dict:
    """메인창 ③ 줄 버튼: 고른 품목을 지우지 않고 견적에 넣거나(on) 뺀다. RAM 은 카드 상품 번호, 사용자 추가 품목은
    줄 번호(index)로 찾고 그 사이 목록이 바뀌지 않았는지 품명(name)으로 확인한다. 바뀐 전체 목록을 돌려준다."""
    from app.app_settings import set_setting

    extras = load_quote_extras()
    if kind in EXTRA_OFF_KINDS:
        if kind not in extras:
            raise ValueError("고른 품목이 없습니다. ➕ 추가옵션에서 먼저 고르세요.")
        _set_off(extras, kind, not on)
    elif kind in ("ram", CUSTOM_EXTRA_KEY):
        if kind == "ram":
            row = (extras.get("ram") or {}).get(str(_to_int(product_no)))
        else:
            rows = extras.get(CUSTOM_EXTRA_KEY) or []
            row = rows[index] if isinstance(index, int) and 0 <= index < len(rows) and rows[index]["name"] == name else None
        if row is None:
            raise ValueError("추가 품목이 바뀌었습니다. 화면을 새로고침한 뒤 다시 누르세요.")
        row.pop(EXTRA_OFF_KEY, None)
        if not on:
            row[EXTRA_OFF_KEY] = True
    else:
        raise ValueError(f"알 수 없는 추가 품목: {kind}")
    set_setting(EXTRAS_SETTING_KEY, extras)
    return extras


@_extras_locked
def save_quote_extra(kind: str, item: dict | None, product_no: int | str | None = None) -> dict:
    """추가 품목 하나를 고르거나(item) 뺀다(None). RAM 은 product_no(카드 완제품 상품 번호)마다.
    모니터는 고를 때마다 더해지고(같은 상품이면 수량만 바꿈), 뺄 때 product_no 가 있으면 그 모델만 · 없으면 모두 뺀다.
    바뀐 전체 목록을 돌려준다."""
    from app.app_settings import set_setting

    if kind not in EXTRA_KIND_CATEGORY:
        raise ValueError(f"알 수 없는 추가 품목: {kind}")
    extras = load_quote_extras()
    if kind == "ram":
        key = str(_to_int(product_no if product_no is not None else (item or {}).get("product_no")))
        if key == "0":
            raise ValueError("RAM 을 넣을 카드(완제품 상품 번호)가 없습니다.")
        picks = dict(extras.get("ram") or {})
        picks.pop(key, None)
        if item is not None:
            pick = _clean_ram_pick(item)
            if not pick:
                raise ValueError("메모리 상품 번호 · 이름 · 가격 · 방식(add/change)이 있어야 합니다.")
            picks[key] = pick
            while len(picks) > RAM_MAX_CARDS:
                picks.pop(next(iter(picks)))
        if picks:
            extras["ram"] = picks
        else:
            extras.pop("ram", None)
    elif kind == "monitor":
        monitors = list(extras.get("monitor") or [])
        if item is None:
            pno = _to_int(product_no)
            monitors = [m for m in monitors if m["pno"] != pno] if pno else []
        else:
            new = _clean_monitors(item)
            if not new:
                raise ValueError("상품 번호 · 이름 · 가격이 있어야 합니다.")
            at = next((i for i, m in enumerate(monitors) if m["pno"] == new[0]["pno"]), None)
            if at is not None:
                if not _to_int(item.get("qty")):
                    new[0]["qty"] = monitors[at]["qty"]
                monitors[at] = new[0]
            elif len(monitors) >= MONITOR_MAX:
                raise ValueError(f"모니터는 {MONITOR_MAX}개 모델까지 고를 수 있습니다.")
            else:
                monitors.append(new[0])
                _set_off(extras, kind, False)  # 새로 고르면 켠다(수량만 바꾸면 꺼 둔 상태 그대로)
        if monitors:
            extras["monitor"] = monitors
        else:
            extras.pop("monitor", None)
    elif item is None:
        extras.pop(kind, None)
    elif kind == "setup":
        price = _to_int(item.get("price"))
        if price > 0:
            extras["setup"] = {"price": price}
        else:
            extras.pop("setup", None)
    else:
        pno, price, name = _to_int(item.get("pno")), _to_int(item.get("price")), str(item.get("name") or "").strip()
        if not (pno and price and name):
            raise ValueError("상품 번호 · 이름 · 가격이 있어야 합니다.")
        extras[kind] = {"name": name[:200], "pno": pno, "price": price, "spec": str(item.get("spec") or "")[:200],
                        "margin": extras.get(EXTRA_MARGIN_KEY, 0)}
    if kind in EXTRA_OFF_KINDS and (kind not in extras or (kind != "monitor" and item is not None)):
        _set_off(extras, kind, False)  # 빼거나 다시 고르면 꺼 둔 표시를 지운다
    set_setting(EXTRAS_SETTING_KEY, extras)  # 비어도 {} 로 남긴다(키가 없으면 16.01 설정을 다시 옮겨 오므로)
    return extras


@_extras_locked
def save_extra_margin(margin) -> dict:
    """모니터 · 키.마 공용 마진율(%)을 바꾼다. 바뀐 전체 목록을 돌려준다."""
    from app.app_settings import set_setting

    extras = load_quote_extras()
    m = min(EXTRA_MARGIN_MAX, _to_int(margin))
    extras[EXTRA_MARGIN_KEY] = m
    if "keyboard" in extras:
        extras["keyboard"]["margin"] = m
    set_setting(EXTRAS_SETTING_KEY, extras)
    return extras


@_extras_locked
def save_custom_extras(items) -> dict:
    """➕ 추가옵션 창의 사용자 추가 품목 전체를 바꾼다(빈 줄 · 단가 0 은 버림). 바뀐 전체 목록을 돌려준다."""
    from app.app_settings import set_setting

    extras = load_quote_extras()
    rows = [r for r in (_clean_custom_item(it) for it in (items or [])) if r]
    if len(rows) > CUSTOM_EXTRA_MAX:
        raise ValueError(f"추가 품목은 {CUSTOM_EXTRA_MAX}줄까지 넣을 수 있습니다.")
    if rows:
        extras[CUSTOM_EXTRA_KEY] = rows
    else:
        extras.pop(CUSTOM_EXTRA_KEY, None)
    set_setting(EXTRAS_SETTING_KEY, extras)
    return extras


def extra_custom_rows() -> list[tuple]:
    """사용자 추가 품목(꺼 둔 줄 제외)을 견적 품목 줄 (구분, 품명, 단가, 수량) 로."""
    return [(CUSTOM_EXTRA_CAT, r["name"], r["price"], r["qty"]) for r in load_quote_extras().get(CUSTOM_EXTRA_KEY, [])
            if not r.get(EXTRA_OFF_KEY)]


def extra_monitor_rows() -> list[tuple]:
    """고른 모니터들을 견적 품목 줄 (구분, 품명, 단가, 수량, 컴퓨존 상품 번호) 로."""
    return [(EXTRA_KIND_CATEGORY["monitor"], m["name"], m["price"], m["qty"], m["pno"])
            for m in load_quote_extras().get("monitor", [])]


def extra_item_prices() -> dict[str, int]:
    """추가 품목 구분별 단가(모니터는 extra_monitor_rows). 고르지 않은 품목은 0(견적에 넣으라고 해도 별도청구로 빠진다)."""
    extras = load_quote_extras()
    return {
        "키보드마우스": extras.get("keyboard", {}).get("price", 0),
        "초기 세팅비": extras.get("setup", {}).get("price", 0),
    }


def extra_item_margins() -> dict[str, int]:
    """고른 모니터 · 키보드마우스의 별도 마진율(%) {구분: 마진}. 고르지 않은 품목은 빠진다."""
    extras = load_quote_extras()
    return {EXTRA_KIND_CATEGORY[k]: extras.get(EXTRA_MARGIN_KEY, 0) for k in EXTRA_PICK_KINDS if k in extras}


def extra_item_products() -> dict[str, dict]:
    """컴퓨존에서 고른 키보드마우스 {구분: {"name", "pno", "price"}}. 고르지 않았으면 빈 이름 · 0."""
    extras = load_quote_extras()
    out: dict[str, dict] = {}
    for kind in ("keyboard",):
        it = extras.get(kind) or {}
        out[EXTRA_KIND_CATEGORY[kind]] = {"name": it.get("name", ""), "pno": it.get("pno", 0), "price": it.get("price", 0)}
    return out


def bank_account_line(info: dict) -> str:
    """Excel 견적서·작업내역서 공통 '입금 계좌 : 국민은행 123-456 (예금주 : 홍길동)' 문구. 계좌번호가 없으면 빈 문자열."""
    account = (info.get("bank_account") or "").strip()
    if not account:
        return ""
    bank = (info.get("bank_name") or "").strip()
    holder = (info.get("bank_holder") or "").strip()
    text = f"■ 입금 계좌 : {bank + ' ' if bank else ''}{account}"
    if holder:
        text += f"  (예금주 : {holder})"
    return text


def load_quote_info() -> dict:
    if DATA_FILE.exists():
        try:
            data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
            return {**DEFAULT_INFO, **{k: v for k, v in data.items() if k in DEFAULT_INFO}}
        except (json.JSONDecodeError, OSError):
            pass
    return dict(DEFAULT_INFO)


def save_quote_info(data: dict) -> dict:
    info = {k: str(data.get(k, DEFAULT_INFO[k]) or "").strip() for k in DEFAULT_INFO}
    for k in ("supplier_phone", "customer_phone"):
        info[k] = format_phone(info[k])
    DATA_FILE.write_text(
        json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return info


def reset_quote_info() -> dict:
    if DATA_FILE.exists():
        DATA_FILE.unlink()
    return dict(DEFAULT_INFO)
