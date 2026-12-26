# -*- coding: utf-8 -*-
"""🗂️ 견적서 목록의 📥 보관 파일을 앱 안의 작성 창(#manualQuoteModal)에서 열고 고쳐 저장한다.

- 앱이 만든 서식 하나짜리 보관본(in_place): 품목 · 견적처를 고쳐 저장하면 같은 항목의 Excel 을 다시 만든다.
  처음 고칠 때의 파일은 quote_archive/원본/ 에 한 번 남긴다(고객에게 이미 보낸 견적서일 수 있음).
- 올린 파일 · Excel 에서 고친 파일 · 품목이 너무 많은 파일: 실제 파일을 PDF 로 보여 주고, 고치면 📝 작성본으로 따로 저장한다.
- 견적처는 늘 그 견적서의 것을 쓴다. 비어 있어도 메인창의 지금 견적처로 채우지 않는다.
"""
from __future__ import annotations

import io
import re
from typing import Any

from app import doc_csv, manual_quote, quote_archive, quote_import
from app.excel_export import FORM_LABELS, build_excel
from app.mail_send import PART_LINK_TOOLTIP
from app.quote_engine import ROUNDING_DISCOUNT_NAME as ROUND_ROW, margin_kind_label

_PNO_RE = re.compile(r"ProductNo=(\d+)", re.I)


def rev_of(entry: dict[str, Any]) -> str:
    """열어 둔 사이 다른 곳(Excel · 다른 PC)에서 바뀌었는지 보는 표시."""
    st = quote_archive.entry_path(entry).stat()
    return f"{st.st_mtime_ns}-{st.st_size}"


def _entry(entry_id: str) -> dict[str, Any]:
    entry = quote_archive.get_entry(entry_id)
    if not entry:
        raise LookupError("보관 항목을 찾을 수 없습니다.")
    if not quote_archive.entry_path(entry).is_file():
        raise LookupError("보관 파일이 없습니다(폴더에서 지워졌거나 옮겨짐).")
    return entry


def _rows(items: Any) -> list[dict[str, Any]]:
    return [it for it in items or [] if isinstance(it, dict) and str(it.get("name") or "").strip()]


def _norm(text: str) -> str:
    return re.sub(r"\s", "", str(text or ""))


# 앱 서식(폼1 · 6 · 8)의 왼쪽 칸 이름. 오른쪽 공급자 칸과 이름이 같아 줄의 첫 칸만 본다.
_LEFT = {"견적처": "name", "고객명": "name", "상호": "name", "담당자": "manager", "담당": "manager", "연락처": "contact",
         "견적일": "date", "견적일자": "date", "일자": "date"}
_LABELS = {*_LEFT, "공급자", "등록번호", "대표자", "사업장", "이메일", "매장주소", "상호명", "주소"}


def _form_head(rows: list[list[str]]) -> dict[str, str]:
    """앱 서식 위쪽의 견적처 · 견적일. 일반 해석(quote_import)은 빈 칸 뒤의 공급자 칸 이름을 값으로 읽거나,
    공급자와 같은 담당자 · 이메일을 빼 버려 그대로 다시 만들 수 없다."""
    out: dict[str, str] = {}
    for row in rows[:12]:
        key = _LEFT.get(_norm(row[0]))
        if key and key not in out:
            out[key] = row[1].strip() if len(row) > 1 and _norm(row[1]) not in _LABELS else ""
    if "name" not in out or "contact" not in out:
        return {}
    out["manager"] = re.sub(r"\s*귀하$", "", out.get("manager", ""))
    bits = [b.strip() for b in out.pop("contact").split(" / ") if b.strip()]
    out["email"] = next((b for b in bits if "@" in b), "")
    out["phone"] = next((b for b in bits if "@" not in b), "")
    return out


def sheet_head(raw: bytes) -> dict[str, str]:
    """앱 견적서(폼1 · 6 · 8) 파일에 찍힌 견적처 · 견적일. 다른 서식 · 못 읽는 파일이면 {}."""
    try:
        return _form_head(quote_import._xlsx_rows(raw))
    except quote_import.ImportError_:
        return {}


def _add_support_row(rows: list[list[str]], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """금액 없이 '별도청구'로 찍힌 기술지원 줄은 일반 해석이 품목으로 보지 않는다 → 원래 자리에 넣는다."""
    for at, row in enumerate(rows):
        k = next((i for i, c in enumerate(row[:2]) if _norm(c) == "기술지원"), -1)
        if k < 0 or len(row) <= k + 1 or any(it["name"] == row[k + 1] for it in items):
            continue
        before = {c for r in rows[:at] for c in r}
        pos = sum(1 for it in items if it["name"] in before)
        return [*items[:pos], {"category": "기술지원", "name": row[k + 1], "qty": 1, "unit_price": 0}, *items[pos:]]
    return items


def load(entry_id: str) -> dict[str, Any]:
    """작성 창에 채울 내용. 읽기만 한다."""
    entry = _entry(entry_id)
    raw = quote_archive.entry_path(entry).read_bytes()
    outside = doc_csv.edited_outside(raw)
    forms = [n for n in entry.get("forms") or [] if n in FORM_LABELS]
    total = int(entry.get("total") or 0)
    warnings: list[str] = []
    items, cust, parsed_total, day = _rows(entry.get("items")), entry.get("customer_info"), 0, ""
    try:
        sheet = quote_import._xlsx_rows(raw)
    except quote_import.ImportError_ as e:
        sheet = []
        warnings.append(str(e))
    head = _form_head(sheet)
    if not items or outside:
        parsed = quote_import.parse_rows(sheet) if sheet else {"items": [], "customer_info": {}, "grand_total": 0, "quote_date": ""}
        items, parsed_total, day = _add_support_row(sheet, _rows(parsed["items"])), int(parsed["grand_total"] or 0), parsed["quote_date"]
        cust = {**parsed["customer_info"], **{k: v for k, v in head.items() if k != "date"}}
    expect = (parsed_total or total) if outside else total
    many = len(items) > manual_quote.MAX_ITEMS
    if many:
        warnings.append(f"품목이 {len(items)}줄이라 앞 {manual_quote.MAX_ITEMS}줄만 옮겼습니다.")
    clean = manual_quote.clean_items(items)
    if not clean and expect:
        clean = [{"category": "", "name": str(entry.get("model") or "컴퓨터 견적"), "qty": 1, "unit_price": expect}]
        warnings.append("품목 줄을 읽지 못해 합계를 한 줄로 넣었습니다.")
    diff = expect - manual_quote.total_of(clean) if expect else 0
    if diff and not many:
        # 예전 맞춤자동견적은 단가 올림 때문에 품목 합계가 견적 합계보다 조금 크다 → 지금 견적서처럼 할인 줄로 맞춘다
        if entry.get("kind") == "card" and -10_000 * len(clean) <= diff < 0 and len(clean) < manual_quote.MAX_ITEMS:
            clean.append({"category": "할인", "name": ROUND_ROW, "qty": 1, "unit_price": diff})
            warnings.append(f"품목 단가를 올림한 차이 {-diff:,}원을 할인 줄로 넣어 견적서 합계와 맞췄습니다.")
        else:
            warnings.append(f"읽은 품목 합계가 견적서 합계 {expect:,}원과 다릅니다. 금액을 확인하세요.")
    customer = manual_quote.clean_customer(cust)
    if not customer["name"]:
        customer["name"] = str(entry.get("customer") or "")
    if not customer["name"]:
        warnings.append("견적처를 읽지 못했습니다. 저장하기 전에 견적처를 입력하세요.")
    in_place = entry.get("kind") in ("card", "manual") and len(forms) == 1 and not outside and not many and bool(clean)
    why = "" if in_place else (
        "Excel 에서 고쳐 저장한 파일입니다." if outside and entry.get("kind") != "upload"
        else "올린 파일이라 앱 서식(폼1~8)과 모양이 다릅니다." if entry.get("kind") == "upload"
        else "작성 창에서 바로 고칠 수 없는 파일입니다.")
    show = entry.get("show_prices")
    return {
        "id": entry_id,
        "in_place": in_place,
        "reason": why,
        "warnings": warnings,
        "rev": rev_of(entry),
        "filename": entry.get("filename") or "",
        "show_prices": show is not False if show is not None else "_단가미표시" not in str(entry.get("filename") or ""),
        "quote": {
            "form": forms[0] if forms else 1,
            "title": str(entry.get("model") or ""),
            # 목록의 quote_date 는 가격을 수집한 날일 수 있다. 견적서에 찍힌 견적일을 먼저 쓴다
            "quote_date": next((d for d in (head.get("date"), day, entry.get("quote_date"))
                                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(d or ""))), ""),
            "customer_info": customer,
            "items": clean,
        },
    }


def _product_url(raw: bytes) -> str:
    """견적서에 걸린 제품 페이지 링크(부품 구매용 링크 제외). 다시 만들 때 그대로 건다."""
    from openpyxl import load_workbook

    for ws in load_workbook(io.BytesIO(raw)).worksheets:
        for row in ws.iter_rows():
            for c in row:
                h = c.hyperlink
                if h and str(h.target or "").startswith("http") and PART_LINK_TOOLTIP not in (h.tooltip or ""):
                    return h.target
    return ""


def _match_parts(entry: dict[str, Any], items: list[dict[str, Any]]) -> tuple[list[int], list[dict[str, Any]]]:
    """품목마다 컴퓨존 상품 번호와 새 cz_parts. 이름이 바뀌거나 지운 부품은 빠진다(엉뚱한 상품을 담지 않게)."""
    left = [dict(p) for p in entry.get("cz_parts") or []]
    pnos, parts = [], []
    for it in items:
        hit = next((p for p in left if p.get("name") == it["name"]), None)
        if hit:
            left.remove(hit)
            parts.append({**hit, "category": it["category"], "qty": it["qty"]})
        pnos.append(int(hit["pno"]) if hit else 0)
    return pnos, parts


def _filename(entry: dict[str, Any], customer: str, form: int, day: str, show: bool) -> str:
    """보이는 파일 이름에서 거래처 · 서식 · 단가 표시 · 날짜를 새 내용으로 바꾼다. 길어서 뒤가 잘린 이름은 있는 것만 바꾼다."""
    name = re.sub(r"\.xlsx$", "", str(entry.get("filename") or "견적서"), flags=re.I)
    old = quote_archive.safe_filename_part(entry.get("customer") or "", 40) or "거래처미지정"
    if name.startswith(old + "_"):
        name = (quote_archive.safe_filename_part(customer, 40) or "거래처미지정") + name[len(old):]
    if form not in (entry.get("forms") or []):
        name = re.sub(r"_폼\d[^_]*", lambda _m: f"_폼{form}{FORM_LABELS[form]}", name, count=1)
    date_tail = re.search(r"_\d{4}-\d{2}-\d{2}$", name)
    if date_tail:
        name = name[: date_tail.start()].removesuffix("_단가미표시") + ("" if show else "_단가미표시")
        # 고치지 않은 날짜는 그대로 둔다(파일 이름의 날짜는 수집일이라 견적일과 다를 수 있음)
        name += date_tail.group(0) if day == load_day(entry) else f"_{day}"
    return name + ".xlsx"


def load_day(entry: dict[str, Any]) -> str:
    return load(entry["id"])["quote"]["quote_date"]


def build(entry_id: str, quote: dict[str, Any], show_prices: bool, *, sheet_title: str, parts_categories: Any) -> tuple[bytes, dict[str, Any]]:
    """고친 내용으로 보관본과 같은 모양의 Excel 과 목록 값을 만든다(저장하지 않음)."""
    entry = _entry(entry_id)
    if len(_rows(quote.get("items"))) > manual_quote.MAX_ITEMS:
        raise ValueError(f"품목은 {manual_quote.MAX_ITEMS}줄까지 저장할 수 있습니다.")
    rec = manual_quote.clean_record(quote)
    if not rec["items"]:
        raise ValueError("품목을 한 줄 이상 입력하세요(품명이 빈 줄은 빠집니다).")
    category, card = str(entry.get("category") or ""), entry.get("kind") == "card"
    result = manual_quote.to_result(rec)
    base = result.quotes[0]
    pnos, cz_parts = _match_parts(entry, rec["items"])
    blank = {it.get("name") for it in _rows(entry.get("items")) if not it.get("qty")}  # 수량 칸을 비워 찍던 줄
    for part, pno in zip(base.parts, pnos):
        part.pno = pno
        if part.qty == 1 and part.unit_price <= 0 and (
                part.name in blank or part.category == "할인" or (not part.unit_price and "별도청구" in part.name)):
            part.qty = 0  # 할인 · 별도청구 줄은 수량을 찍지 않는다(금액은 그대로)
    if card:
        base.tab_label = base.tier = str(entry.get("tab_label") or base.tab_label)
        base.url = _product_url(quote_archive.entry_path(entry).read_bytes())
        if category.startswith("apple"):
            base.price_source = "apple"
    cust = rec["customer_info"]
    margin = entry.get("margin")
    data = build_excel(
        result,
        hide_unit_prices=not show_prices,
        quote_kind_label=margin_kind_label(margin) if card and margin is not None else "",
        forms=[rec["form"]],
        single_sheet_title=sheet_title,
        gallery=False,
        quote_date=rec["quote_date"],
        info_override={f"customer_{k}": v for k, v in cust.items()},  # 빈 칸도 그대로(지금 견적처로 채우지 않는다)
        min_item_rows=0 if card else manual_quote.MIN_ITEM_ROWS,
        part_links=bool(cz_parts),
    ).getvalue()
    meta: dict[str, Any] = {
        "model": rec["title"], "forms": [rec["form"]], "total": base.total, "customer": cust["name"], "customer_info": cust,
        "quote_date": rec["quote_date"],
        "items": [{"category": p.category, "name": p.name, "qty": p.qty, "unit_price": p.unit_price} for p in base.parts], "show_prices": show_prices,
        "filename": _filename(entry, cust["name"], rec["form"], rec["quote_date"], show_prices),
    }
    if entry.get("cz_parts"):
        meta["cz_parts"] = cz_parts
    # 상품 번호를 저장하기 전의 완제품 보관본은 파일의 링크로 상품을 찾았다 → 번호로 남긴다
    pno = _PNO_RE.search(base.url or "")
    if card and pno and not entry.get("cz_product_no") and not entry.get("cz_parts") \
            and category not in parts_categories and not category.startswith("apple"):
        meta["cz_product_no"] = int(pno.group(1))
    return data, meta


def save(entry_id: str, quote: dict[str, Any], show_prices: bool, rev: str, **kw: Any) -> dict[str, Any]:
    if not load(entry_id)["in_place"]:
        raise ValueError("이 파일은 그 자리에서 고칠 수 없습니다. 작성본으로 저장하세요.")
    data, meta = build(entry_id, quote, show_prices, **kw)
    return quote_archive.replace_content(entry_id, data, meta, lambda e: rev_of(e) == rev)
