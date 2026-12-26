# -*- coding: utf-8 -*-
"""⭐ 찜 · 📦 견적 바구니 — 앱에서 상품을 둘러보다 임시로 모아 두는 곳.

    data/basket/wish_basket.json
      {"wish":   [찜 항목 …],                       최근 찜이 앞
       "basket": {"rows": [바구니 줄 …], "form": 1, "title": "", "newest_first": true}}  나중에 담은 줄이 앞

- 찜: 견적 카드 · 모니터/키.마/RAM 고르기 목록의 한 상품을 찜할 때의 모습(화면 가격 = 마진 적용가)으로 남긴다.
  컴퓨존 상품 번호(cz_pno)가 있으면 🔄 가격 확인 때 지금 컴퓨존 판매가를 다시 읽어 찜할 때 판매가(cz_price)와 비교한다.
- 견적 카드는 📄 견적서 만들기와 같은 견적서 Excel(files/{file}.xlsx, /api/download/excel?stash=1)과 그 품목 줄
  (items — 견적서에 찍힌 구분 · 품명 · 수량 · 마진 적용 단가, 할인 줄 포함)을 함께 남겨 나중에 그대로 다시 쓴다.
- 바구니: 여러 상품을 줄로 모아 📝 작성본(폼1~8) 하나로 만든다. 카드 줄은 펼치면(expand) items 그대로,
  접으면 본체 1줄(견적 합계)이 된다. 작성본으로 펼칠 때 줄 수는 manual_quote.MAX_ITEMS 를 넘을 수 없다.
- 서버 PC 에 저장하므로 같은 네트워크의 다른 PC 에서 열어도 같은 목록이 보인다.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from app.data_paths import WISH_BASKET_FILE
from app.manual_quote import MAX_ITEMS as MAX_BASKET_ROWS  # 바구니 줄 수 = 작성본 최대 줄 수(펼치면 사양 줄이 더 붙는다)

MAX_WISH = 200
MAX_ITEMS = 60
PRICE_LIMIT = 1_000_000_000
FILES_DIR = WISH_BASKET_FILE.parent / "files"
# 견적서를 만든 뒤 찜 · 바구니에 붙이기 전(두 번째 요청)에 지우지 않도록, 이보다 오래된 파일만 정리한다
FILE_GRACE_SEC = 10 * 60
_FILE_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_lock = threading.Lock()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _int(v: Any, default: int = 0, lo: int = -PRICE_LIMIT, hi: int = PRICE_LIMIT) -> int:
    try:
        n = int(round(float(str(v).replace(",", "").strip() or default)))
    except (TypeError, ValueError):
        n = default
    return max(lo, min(hi, n))


def _s(v: Any, limit: int = 200) -> str:
    return " ".join(str(v or "").split())[:limit]


def _empty() -> dict[str, Any]:
    return {"wish": [], "basket": {"rows": [], "form": 1, "title": "", "newest_first": True}}


def _load() -> dict[str, Any]:
    data = _empty()
    if WISH_BASKET_FILE.exists():
        try:
            raw = json.loads(WISH_BASKET_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if isinstance(raw.get("wish"), list):
                    data["wish"] = [w for w in raw["wish"] if isinstance(w, dict) and w.get("id")]
                if isinstance(raw.get("basket"), dict):
                    data["basket"] = {**data["basket"], **raw["basket"]}
                    if not raw["basket"].get("newest_first"):  # 20.03 까지는 나중에 담은 줄이 뒤였다 → 한 번 뒤집는다
                        data["basket"]["rows"] = list(reversed(raw["basket"].get("rows") or []))
        except (json.JSONDecodeError, OSError):
            pass
    return data


def _save(data: dict[str, Any]) -> None:
    WISH_BASKET_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = WISH_BASKET_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(WISH_BASKET_FILE)


def state() -> dict[str, Any]:
    with _lock:
        return _load()


# ---------------------------------------------------------------- 견적서 파일
def store_file(data: bytes, filename: str, meta: dict[str, Any] | None = None) -> dict[str, str]:
    """카드 견적서 Excel 을 files/ 에 두고 번호를 돌려준다. 찜 · 바구니에 붙지 않으면 나중에 정리된다.
    meta(견적서 보관함 항목 값)는 옆의 {번호}.json 에 둔다 — 💾 저장으로 🗂️ 견적서 목록에 넣을 때 쓴다."""
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    fid = uuid.uuid4().hex[:12]
    (FILES_DIR / f"{fid}.xlsx").write_bytes(data)
    if meta:
        (FILES_DIR / f"{fid}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return {"file": fid, "filename": _s(filename, 200)}


def file_path(fid: str):
    if not _FILE_ID_RE.match(str(fid or "")):
        return None
    path = FILES_DIR / f"{fid}.xlsx"
    return path if path.is_file() else None


def file_meta(fid: str) -> dict[str, Any]:
    """담을 때 남긴 보관함 항목 값. 21.01 까지 담은 것은 없다({})."""
    try:
        data = json.loads((FILES_DIR / f"{fid}.json").read_text(encoding="utf-8")) if _FILE_ID_RE.match(str(fid or "")) else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def find_by_file(fid: str) -> dict[str, Any]:
    """이 견적서 파일을 담은 찜 · 바구니 줄(이름 · 품목 · 파일 이름). 없으면 빈 dict."""
    data = _load()
    rows = [*(data["basket"].get("rows") or []), *((w.get("row") or {}) for w in data["wish"])]
    return next((r for r in rows if r.get("file") == fid), {})


def _gc_files(data: dict[str, Any]) -> None:
    """찜 · 바구니 어디에도 없는 견적서 파일을 지운다(열려 있어 못 지우면 다음에)."""
    if not FILES_DIR.is_dir():
        return
    used = {(w.get("row") or {}).get("file") for w in data["wish"]}
    used |= {r.get("file") for r in data["basket"].get("rows") or []}
    now = time.time()
    for p in FILES_DIR.glob("*.xlsx"):
        try:
            if p.stem not in used and now - p.stat().st_mtime > FILE_GRACE_SEC:
                p.unlink()
                p.with_suffix(".json").unlink(missing_ok=True)
        except OSError:
            pass


# ---------------------------------------------------------------- 바구니 줄
def _clean_items(items: Any) -> list[dict[str, Any]]:
    out = []
    for s in items if isinstance(items, list) else []:
        if isinstance(s, dict) and _s(s.get("name")):
            out.append({"category": _s(s.get("category"), 40), "name": _s(s.get("name")),
                        "qty": _int(s.get("qty"), 1, 1, 999), "unit_price": _int(s.get("unit_price"), 0)})
    return out[:MAX_ITEMS]


def clean_row(r: Any) -> dict[str, Any] | None:
    """바구니 줄 하나. 품명이 없으면 None. 단가는 부가세 포함(할인 줄은 음수).
    견적 카드 줄은 items(견적서 품목)가 있고 단가 = 그 합계, file 은 그 견적서 Excel."""
    if not isinstance(r, dict) or not _s(r.get("name")):
        return None
    items = _clean_items(r.get("items"))
    fid = str(r.get("file") or "")
    return {
        "id": _s(r.get("id"), 20) or uuid.uuid4().hex[:10],
        "category": _s(r.get("category"), 40),
        "name": _s(r.get("name")),
        "qty": _int(r.get("qty"), 1, 1, 999),
        "unit_price": sum(i["qty"] * i["unit_price"] for i in items) if items else _int(r.get("unit_price"), 0),
        "items": items,
        "expand": r.get("expand") is not False,
        "file": fid if _FILE_ID_RE.match(fid) else "",
        "filename": _s(r.get("filename"), 200),
        "form": _int(r.get("form"), 0, 0, 8),
        "pno": _int(r.get("pno"), 0, 0),
        "source": _s(r.get("source"), 120),
    }


def _clean_rows(rows: Any) -> list[dict[str, Any]]:
    out = [c for c in (clean_row(r) for r in (rows if isinstance(rows, list) else [])) if c]
    if len(out) > MAX_BASKET_ROWS:
        raise ValueError(f"바구니에는 {MAX_BASKET_ROWS}줄까지 담을 수 있습니다(작성본 최대 줄 수).")
    return out


def basket_add(rows: Any) -> dict[str, Any]:
    with _lock:
        data = _load()
        new = [c for c in (clean_row(r) for r in (rows if isinstance(rows, list) else [])) if c]
        if not new:
            raise ValueError("담을 품목이 없습니다.")
        for c in new:
            c["id"] = uuid.uuid4().hex[:10]
        data["basket"]["rows"] = _clean_rows(new + list(data["basket"].get("rows") or []))  # 찜처럼 최근 것이 위
        data["basket"]["updated_at"] = _now()
        _save(data)
        return data


def basket_save(basket: Any) -> dict[str, Any]:
    """화면에서 고친 바구니 전체(줄 · 서식 · 제목)를 저장한다."""
    b = basket if isinstance(basket, dict) else {}
    with _lock:
        data = _load()
        form = _int(b.get("form"), 1, 1, 8)
        data["basket"] = {"rows": _clean_rows(b.get("rows")), "form": form, "title": _s(b.get("title")),
                          "newest_first": True, "updated_at": _now()}
        _save(data)
        _gc_files(data)
        return data


def basket_clear() -> dict[str, Any]:
    with _lock:
        data = _load()
        data["basket"] = {**_empty()["basket"], "form": data["basket"].get("form", 1), "updated_at": _now()}
        _save(data)
        _gc_files(data)
        return data


# ---------------------------------------------------------------- 찜
def _clean_wish(w: dict[str, Any]) -> dict[str, Any]:
    row = clean_row(w.get("row")) if isinstance(w.get("row"), dict) else None
    return {
        "key": _s(w.get("key"), 120),
        "kind": _s(w.get("kind"), 20) or "card",
        "source": _s(w.get("source"), 80),
        "name": _s(w.get("name")),
        "price": _int(w.get("price"), 0),
        "margin": _s(w.get("margin"), 20),
        "cz_pno": _int(w.get("cz_pno"), 0, 0),
        "cz_price": _int(w.get("cz_price"), 0, 0),
        "url": _s(w.get("url"), 500),
        "row": row,
        "note": _s(w.get("note"), 300),
    }


def wish_add(item: Any) -> dict[str, Any]:
    """같은 key 가 있으면 새로 찜한 모습으로 바꿔 맨 앞에 둔다(메모는 유지)."""
    if not isinstance(item, dict):
        raise ValueError("찜할 상품 정보가 없습니다.")
    w = _clean_wish(item)
    if not w["name"] or not w["row"]:
        raise ValueError("찜할 상품 정보가 없습니다.")
    with _lock:
        data = _load()
        old = next((x for x in data["wish"] if w["key"] and x.get("key") == w["key"]), None)
        rest = [x for x in data["wish"] if x is not old]
        rec = {"id": (old or {}).get("id") or uuid.uuid4().hex[:10], "added_at": _now(), **w,
               "note": w["note"] or (old or {}).get("note", ""), "now_price": 0, "checked_at": ""}
        data["wish"] = [rec, *rest][:MAX_WISH]
        _save(data)
        _gc_files(data)
        return data


def wish_remove(wish_id: str) -> dict[str, Any]:
    with _lock:
        data = _load()
        data["wish"] = [x for x in data["wish"] if x.get("id") != wish_id]
        _save(data)
        _gc_files(data)
        return data


def wish_note(wish_id: str, note: Any) -> dict[str, Any]:
    with _lock:
        data = _load()
        for x in data["wish"]:
            if x.get("id") == wish_id:
                x["note"] = _s(note, 300)
        _save(data)
        return data


def _current_price(pno: int) -> int:
    from app.quote_engine import _fetch_html, _parse_card_price

    try:
        return _parse_card_price(_fetch_html(pno)) or 0
    except Exception:
        return 0


def wish_check_prices() -> dict[str, Any]:
    """컴퓨존 상품 번호가 있는 찜의 지금 판매가를 다시 읽는다(상품당 한 번, 4개씩 동시에). 못 읽으면 0."""
    with _lock:
        pnos = sorted({int(x.get("cz_pno") or 0) for x in _load()["wish"]} - {0})
    with ThreadPoolExecutor(max_workers=4) as ex:
        prices = dict(zip(pnos, ex.map(_current_price, pnos)))
    with _lock:
        data = _load()
        now = _now()
        for x in data["wish"]:
            p = prices.get(int(x.get("cz_pno") or 0))
            if p is not None:
                x["now_price"] = p
                x["checked_at"] = now
        _save(data)
        return {**data, "checked": len(pnos), "failed": sum(1 for v in prices.values() if not v)}
