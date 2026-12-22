# -*- coding: utf-8 -*-
"""
컴퓨존 견적 추출 엔진

로직 흐름 (AI PC):
  1. DISCOVER → AI PC 전용관(실패 시 조립PC 메인관)에서 ProductNo 수집
  2. FETCH    → 상품 상세 HTML 요청 (EUC-KR)
  3. PARSE    → 실시간 BOM 슬롯 + CardPrice
  4. ADJUST   → (옵션) 모니터/키보드/메모리32GB + 번들할인 행
  5. FORMAT   → 견적서 JSON/Excel
"""
from __future__ import annotations

import html as htmlmod
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from typing import Any

from app.quote_info import (
    CUSTOM_EXTRA_CAT,
    extra_custom_rows,
    extra_item_margins,
    extra_item_prices,
    extra_item_products,
    extra_monitor_rows,
)
from app.config import (
    AI_STORE_TITLE,
    AI_STORE_URL,
    ALL_ASSEMBLED_URL,
    APPLE_CATEGORIES,
    APPLE_FALLBACK_BOM,
    INITIAL_SETUP_ITEM,
    SETUP_EXTRA_CAT,
    ASSEMBLED_CATEGORIES,
    ASSEMBLED_PRICE_SOURCES,
    BASE_PRODUCT_URL,
    PRICE_SEARCH_LIMIT,
    CATEGORY_ORDER,
    CONSUMER_MARGIN_PERCENT,
    ESTIMATE_TOKEN_URL,
    EXTRA_ITEMS,
    GAMING_PC_API_URL,
    GAMING_PC_URL,
    GAMING_RESOLUTIONS,
    MAC_APPLE_CATS,
    MAC_TIER_PREFIXES,
    QUOTE_DISCLAIMER,
    SERIES_NAME,
    SHARE_PRODUCT_URL,
)

# 모니터·키보드마우스 등 공통 추가 항목 합계 (수량 0 항목은 별도청구로 제외)
EXTRA_ITEMS_TOTAL = sum(price * qty for _, _, price, qty in EXTRA_ITEMS)
KEYBOARD_EXTRA_CAT = "키보드마우스"
TECH_SUPPORT_CAT = "기술지원"
DISCOUNT_CAT = "할인"
ROUNDING_DISCOUNT_NAME = "단수 조정 할인"  # 만원 올림 차이를 맞추는 줄. app.js 의 ROUNDING_DISCOUNT_NAME 과 같게


def _priced_extra(item: tuple, prices: dict[str, int] | None = None) -> tuple:
    """메인창 상단에서 고른 키보드(컴퓨존 상품) · 입력한 초기 세팅비 단가를 반영한다. 0원이면 별도청구."""
    cat, name, price, qty = item[0], item[1], item[2], item[3]
    if prices is None:
        prices = extra_item_prices()
    if cat in prices:
        price = prices[cat]
        qty = 1 if price > 0 else 0
    picked = extra_item_products().get(cat)
    if picked and picked["name"]:
        name = picked["name"]  # 메인창 상단에서 컴퓨존 목록으로 고른 모델명
    return (cat, name, price, qty)


def extra_pno(cat: str) -> int:
    """추가 품목(키보드마우스)에 고른 컴퓨존 상품 번호. 없으면 0 — 장바구니에 담지 않는다."""
    picked = extra_item_products().get(cat)
    return int(picked["pno"]) if picked else 0


def _active_extras(
    include_monitor: bool = False,
    include_keyboard: bool = False,
    include_setup: bool = False,
) -> list[tuple]:
    """모니터·무선키보드·초기 세팅비 포함 옵션이 적용된 공통 추가 항목 [(구분, 품명, 단가, 수량, 컴퓨존 상품 번호)].
    모니터는 고른 모델마다 한 줄씩이라 상품 번호를 구분이 아니라 줄마다 갖는다."""
    prices = extra_item_prices()
    rows: list[tuple] = []
    for item in EXTRA_ITEMS:
        cat = item[0]
        if cat == "모니터":
            if include_monitor:
                rows.extend(extra_monitor_rows())
            continue
        if cat == KEYBOARD_EXTRA_CAT and not include_keyboard:
            continue
        if cat == SETUP_EXTRA_CAT and not include_setup:
            continue
        if cat == TECH_SUPPORT_CAT:
            rows.extend((*r, 0) for r in extra_custom_rows())  # ➕ 추가옵션의 사용자 품목은 별도청구 안내 줄 바로 앞에
        row = _priced_extra(item, prices)
        rows.append((*row, extra_pno(cat) if row[3] > 0 else 0))
    return rows


def _extras_total(
    include_monitor: bool = False,
    include_keyboard: bool = False,
    include_setup: bool = False,
) -> int:
    return sum(
        price * qty
        for _, _, price, qty, _pno in _active_extras(
            include_monitor, include_keyboard, include_setup
        )
    )


def is_mac_tier(tier_key: str) -> bool:
    key = str(tier_key or "").lower()
    return key.startswith(MAC_TIER_PREFIXES)


def is_mac_apple_cat(cat_key: str) -> bool:
    return str(cat_key or "").replace("apple_", "") in MAC_APPLE_CATS


MANWON_UNIT = 10_000


def ceil_to_manwon(amount: int) -> int:
    """천원 단위는 의미 없으므로 만원 단위로 올림한다. 음수는 절댓값을 올림한다."""
    n = int(amount or 0)
    if n == 0:
        return 0
    unit = MANWON_UNIT
    if n > 0:
        return ((n + unit - 1) // unit) * unit
    return -(((-n) + unit - 1) // unit) * unit


def marked_up_amount(amount: int, margin_percent: int) -> int:
    """총액에 마진율(%)을 더한 소비자가. 0%면 원가 그대로."""
    if margin_percent <= 0:
        return int(amount or 0)
    return int(round(int(amount or 0) * (100 + int(margin_percent)) / 100.0))


def margin_kind_label(margin_percent: int) -> str:
    pct = int(margin_percent or 0)
    if pct == CONSUMER_MARGIN_PERCENT:
        return "소비자견적"
    if pct == 0:
        return "원가견적"
    return f"마진 {pct}% 견적"


def apply_manwon_rounding(result: TodayQuotesResult) -> TodayQuotesResult:
    """모든 금액을 만원 단위로 올림한 사본을 반환한다."""
    if not result:
        return result
    quotes = []
    for q in result.quotes:
        parts = [
            replace(
                p,
                unit_price=ceil_to_manwon(p.unit_price),
                amount=ceil_to_manwon(p.amount),
            )
            for p in q.parts
        ]
        quotes.append(
            replace(
                q,
                parts=parts,
                total=ceil_to_manwon(q.total),
                parts_subtotal=ceil_to_manwon(q.parts_subtotal),
            )
        )
    return replace(result, quotes=quotes)


def marked_up_part(part: QuotePart, margin_percent: int) -> QuotePart:
    """품목 단가에 마진을 얹고 만원 단위로 올린다. 금액은 단가 x 수량으로 다시 맞춘다."""
    unit = ceil_to_manwon(marked_up_amount(part.unit_price, margin_percent))
    return replace(part, unit_price=unit, amount=unit * part.qty if part.qty > 0 else 0)


def reconcile_parts_to_total(parts: list[QuotePart], total: int) -> list[QuotePart]:
    """단가를 만원 단위로 올리며 생긴 잔액을 번들할인 행에 흡수시켜 품목합=합계로 맞춘다.
    번들할인 행이 없는 견적(맞춤자동견적 등)은 품목합이 넘치는 만큼 할인 행을 새로 넣는다. app.js displayParts 와 같은 규칙이다."""
    diff = total - sum(p.amount for p in parts)
    if diff == 0:
        return parts
    for i in range(len(parts) - 1, -1, -1):
        if parts[i].category != DISCOUNT_CAT:
            continue
        amount = parts[i].amount + diff
        parts[i] = replace(parts[i], unit_price=amount, amount=amount)
        return parts
    if diff < 0:
        parts.append(QuotePart(no=len(parts) + 1, category=DISCOUNT_CAT, name=ROUNDING_DISCOUNT_NAME,
                               qty=1, unit_price=diff, amount=diff))
    return parts


def separate_margin_unit(unit_price: int, margin_percent: int) -> int:
    """모니터 · 키보드마우스 별도 마진 단가: 올림 없이 실제 금액(원 미만만 사사오입). app.js separateMarginUnit 과 같다."""
    n = int(unit_price or 0) * (100 + max(0, int(margin_percent or 0)))
    return (n + 50) // 100 if n >= 0 else -((-n + 50) // 100)


def separate_margin_of(part: QuotePart, extra_margins: dict[str, int]) -> int | None:
    """메인창에서 고른 모니터 · 키보드마우스 줄이면 그 품목의 별도 마진율, 📌 사용자 추가 품목이면 0(적은 금액 그대로),
    아니면 None(전체 마진 대상). app.js separateMarginOf 와 같은 규칙이다."""
    if part.category == CUSTOM_EXTRA_CAT and part.qty > 0:
        return 0
    if part.pno and part.qty > 0 and part.category in extra_margins:
        return int(extra_margins[part.category] or 0)
    return None


def apply_quote_margin(
    result: TodayQuotesResult,
    margin_percent: int,
    extra_margins: dict[str, int] | None = None,
) -> TodayQuotesResult:
    """마진을 합계와 품목 단가에 함께 적용한 사본을 반환한다. 0%는 컴퓨존 단가 그대로.
    모니터 · 키보드마우스 줄은 전체 마진 대신 각자 별도 마진율(extra_margins, 기본은 저장된 값)을 쓰며 만원 올림을 하지 않는다.
    사용자 추가 품목 줄은 마진 · 올림 없이 적은 단가 그대로다."""
    if not result:
        return result
    pct = int(margin_percent or 0)
    if extra_margins is None:
        extra_margins = extra_item_margins()
    if pct <= 0 and not any(v > 0 for v in extra_margins.values()):
        return result
    quotes = []
    for q in result.quotes:
        parts: list[QuotePart] = []
        sep_cost = sep_total = 0
        for p in q.parts:
            m = separate_margin_of(p, extra_margins)
            if m is None:
                parts.append(marked_up_part(p, pct) if pct > 0 else p)
                continue
            unit = separate_margin_unit(p.unit_price, m)
            marked = replace(p, unit_price=unit, amount=unit * p.qty)
            sep_cost += p.amount
            sep_total += marked.amount
            parts.append(marked)
        body = q.total - sep_cost
        total = (ceil_to_manwon(marked_up_amount(body, pct)) if pct > 0 else body) + sep_total
        if pct > 0:
            parts = reconcile_parts_to_total(parts, total)
        quotes.append(
            replace(
                q,
                parts=parts,
                total=total,
                parts_subtotal=sum(p.amount for p in parts) if pct > 0 else q.parts_subtotal - sep_cost + sep_total,
            )
        )
    return replace(result, quotes=quotes)


USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


@dataclass
class QuotePart:
    no: int
    category: str
    name: str
    qty: int
    unit_price: int
    amount: int
    pno: int = 0  # 컴퓨존 상품 번호(맞춤자동견적 부품). 보관 견적서의 품목 이름 링크 · 나중의 장바구니 담기용


@dataclass
class Quote:
    tier: str
    tier_key: str
    model: str
    tab_label: str
    description: str
    product_no: int
    url: str
    quote_date: str
    parts: list[QuotePart] = field(default_factory=list)
    parts_subtotal: int = 0
    total: int = 0
    price_source: str = "live"
    fetched_at: str = ""
    cto_groups: list[dict[str, Any]] = field(default_factory=list)
    cto_live: bool = False  # 공식몰 구성하기 API 로 실시간 CTO 를 쓸 수 있는 Mac
    # 🧠 RAM(카드별): 상세페이지에서 읽은 메모리 슬롯 정보(_parse_ram_info) · 이 카드에 적용한 선택(apply_ram_pick)
    ram_info: dict[str, Any] = field(default_factory=dict)
    ram_pick: dict[str, Any] = field(default_factory=dict)


@dataclass
class TodayQuotesResult:
    quote_date: str
    event_url: str
    event_title: str
    series: str
    quotes: list[Quote]
    logic_steps: list[dict[str, str]]
    catalog_synced_at: str = ""
    engine: str = ""
    warnings: list[str] = field(default_factory=list)  # 공식몰 수집 상태 점검 경고 (Apple)


def _sort_key(category: str) -> int:
    try:
        return CATEGORY_ORDER.index(category)
    except ValueError:
        return 99


def _fetch_html(pno: int) -> str:
    url = BASE_PRODUCT_URL.format(pno=pno)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=25) as resp:
        return resp.read().decode("euc-kr", errors="replace")


def _parse_card_price(html: str) -> int | None:
    patterns = [
        r"CardPrice\s*=\s*[\"']?(\d+)[\"']?",
        r"(?:ProdPrice|ProductPrice|salePrice|price)\s*[:=]\s*[\"']?(\d+)[\"']?",
        r'property="og:price:amount"\s+content="(\d+)"',
        r'itemprop="price"\s+content="(\d+)"',
    ]
    for pat in patterns:
        m = re.search(pat, html, re.IGNORECASE)
        if m:
            val = int(m.group(1))
            if val > 10000:
                return val
    return None


def _parse_canonical_url(html: str, pno: int) -> str:
    m = re.search(r'property="og:url"\s+content="([^"]+)"', html)
    if m:
        url = m.group(1).strip()
        if not url.startswith("http"):
            url = "https://" + url.lstrip("/")
        return url
    return BASE_PRODUCT_URL.format(pno=pno)


def _parse_bundle_slots(html: str) -> list[tuple[str, str, str]]:
    slots: list[tuple[str, str, str]] = []
    for slot_id, qty in re.findall(r"DefListProductEa\[(\d+)\]' value=\"(\d+)\"", html):
        price_m = re.search(
            rf"id=['\"]ListPrice{slot_id}['\"][^>]*prm_ori=\"(\d+)\"",
            html,
        )
        if price_m:
            slots.append((slot_id, qty, price_m.group(1)))
    return slots


def _fetch_share_token(
    pno: int,
    html: str,
    quote_overrides: dict[str, dict[str, str]] | None = None,
) -> str | None:
    slots = _parse_bundle_slots(html)
    if not slots:
        return None

    post: list[tuple[str, str]] = [("actype", "setSpecEstimateShare")]
    for slot_id, qty, price in slots:
        product_no = slot_id
        part_price = price
        if quote_overrides and slot_id in quote_overrides:
            override = quote_overrides[slot_id]
            if "product_no" in override:
                product_no = override["product_no"]
                post.append((f"change_product[{slot_id}]", product_no))
            if "price" in override:
                part_price = override["price"]
            if "ea" in override:
                qty = override["ea"]
        post.append((f"ListProductNo[{slot_id}]", product_no))
        post.append((f"ListProductEa[{slot_id}]", qty))
        post.append((f"ListProductPrice[{slot_id}]", part_price))

    body = urllib.parse.urlencode(post).encode()
    req = urllib.request.Request(
        ESTIMATE_TOKEN_URL,
        data=body,
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": BASE_PRODUCT_URL.format(pno=pno),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            token = resp.read().decode("utf-8", errors="replace").strip().strip('"')
            if token and len(token) > 8 and "error" not in token.lower():
                return token
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None
    return None


def _resolve_product_url(
    pno: int,
    html: str,
    quote_overrides: dict[str, dict[str, str]] | None = None,
) -> str:
    token = _fetch_share_token(pno, html, quote_overrides)
    if token:
        return SHARE_PRODUCT_URL.format(pno=pno, token=token)
    return _parse_canonical_url(html, pno)


def _build_parts(
    bom_key: int | str,
    include_setup: bool = False,
) -> tuple[list[QuotePart], int]:
    """Apple 견적 전용. AI PC/조립PC는 실시간 BOM만 사용하며 하드코딩 FALLBACK 없음."""
    if bom_key not in APPLE_FALLBACK_BOM:
        return [], 0
    raw = APPLE_FALLBACK_BOM[bom_key]

    sorted_raw = sorted(raw, key=lambda x: _sort_key(x[0]))
    parts: list[QuotePart] = []
    subtotal = 0
    for i, row in enumerate(sorted_raw, 1):
        cat, name, price = row[0], row[1], row[2]
        qty = row[3] if len(row) > 3 else 1
        amount = price * qty
        parts.append(
            QuotePart(
                no=i,
                category=cat,
                name=name,
                qty=qty,
                unit_price=price,
                amount=amount,
            )
        )
        subtotal += amount
    if include_setup:
        cat, name, price, qty = _priced_extra(INITIAL_SETUP_ITEM)
        amount = price * qty
        parts.append(
            QuotePart(
                no=len(parts) + 1,
                category=cat,
                name=name,
                qty=qty,
                unit_price=price,
                amount=amount,
            )
        )
        subtotal += amount
    return parts, subtotal


# ---------------------------------------------------------------------------
# 조립PC 카테고리 (프리미엄PC · 아이웍스PC · 추천조립PC) — 실시간 BOM 파싱
# ---------------------------------------------------------------------------

# 컴퓨존 change_type → 견적서 구분 표준화
_CATEGORY_ALIAS = {
    "쿨러": "쿨러/특수냉각",
    "베어본": "베어본",
}


def _fetch_url(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=25) as resp:
        return resp.read().decode("euc-kr", errors="replace")


def _clean_product_name(name: str) -> str:
    name = re.sub(r"\s*\(\+[\d,]+원\)\s*$", "", name)
    name = re.sub(r"[★☆].*?[★☆]", "", name)
    name = re.sub(r"^\[컴퓨존\]\s*", "", name)
    return re.sub(r"\s+", " ", name).strip(" -·")


def _clean_part_name(name: str) -> str:
    name = re.sub(r"\s+", " ", name).strip()
    name = re.sub(r"\s*\(\+?[\d,]*원\)\s*$", "", name)
    name = re.sub(r"\s*\(\s*[\d,]+\s*원\s*\)\s*$", "", name)
    name = re.sub(r"\|\s*\[베어본\]\s*$", "", name)
    name = re.sub(r"\s*\.\.\.\s*$", "", name)
    return name.strip(" -·|")


def _parse_slot_name(html: str, slot_id: str) -> str | None:
    """기본 선택된 부품명: pdtl_sel_txt 스팬 (def_prm_val == prm_val == slot_id)"""
    m = re.search(
        rf"def_prm_val=\"{slot_id}\"[^>]*prm_val='{slot_id}'[^>]*>\s*([^<]+?)\s*<",
        html,
    )
    if m:
        return _clean_part_name(m.group(1))
    m = re.search(rf"ProductNo={slot_id}[^\"]*\"[^>]*>\s*([^<>]{{5,120}}?)\s*</a>", html)
    if m:
        return _clean_part_name(m.group(1))
    return None


def _is_unavailable_product(html: str) -> bool:
    if not html or len(html) < 500:
        return True
    return "판매 중인 상품이 아닙니다" in html


def _parse_live_bom(
    html: str,
    include_monitor: bool = False,
    include_keyboard: bool = False,
    include_setup: bool = False,
) -> tuple[list[QuotePart], int]:
    """상세페이지 번들 슬롯에서 (구분·품명·단가·수량) BOM 구성"""
    rows: list[tuple[str, str, int, int]] = []
    for slot_id, qty in re.findall(r"DefListProductEa\[(\d+)\]' value=\"(\d+)\"", html):
        pm = re.search(
            rf"id=['\"]ListPrice{slot_id}['\"][^>]*prm_ori=\"(\d+)\"[^>]*change_type=\"([^\"]*)\"",
            html,
        )
        if not pm:
            continue
        price, cat = int(pm.group(1)), pm.group(2).strip()
        cat = _CATEGORY_ALIAS.get(cat, cat)
        name = _parse_slot_name(html, slot_id) or f"부품 (ProductNo {slot_id})"
        rows.append((cat, name, price, int(qty)))

    rows.sort(key=lambda x: _sort_key(x[0]))
    parts: list[QuotePart] = []
    subtotal = 0
    extras = _active_extras(include_monitor, include_keyboard, include_setup)
    for i, (cat, name, price, qty, pno) in enumerate([(*r, 0) for r in rows] + extras, 1):
        amount = price * qty
        parts.append(
            QuotePart(no=i, category=cat, name=name, qty=qty, unit_price=price, amount=amount, pno=pno)
        )
        subtotal += amount
    return parts, subtotal


def _renumber_parts(parts: list[QuotePart]) -> list[QuotePart]:
    return [
        QuotePart(
            no=i,
            category=p.category,
            name=p.name,
            qty=p.qty,
            unit_price=p.unit_price,
            amount=p.amount,
            pno=p.pno,
        )
        for i, p in enumerate(parts, 1)
    ]


def _apply_bundle_discount(
    parts: list[QuotePart],
    total: int,
) -> tuple[list[QuotePart], int]:
    """
    부품 정가(prm_ori) 합과 컴퓨존 판매가(CardPrice 기준 합계) 차이를
    '번들할인' 행으로 넣어 품목 합 = 합계가 되도록 맞춤.
    """
    core = [p for p in parts if p.category != DISCOUNT_CAT]
    parts_sum = sum(p.amount for p in core)
    discount = parts_sum - total
    if discount <= 0 or total <= 0:
        return _renumber_parts(core), parts_sum

    new_parts = _renumber_parts(core)
    new_parts.append(
        QuotePart(
            no=len(new_parts) + 1,
            category=DISCOUNT_CAT,
            name="컴퓨존 조립PC 번들할인",
            qty=1,
            unit_price=-discount,
            amount=-discount,
        )
    )
    return new_parts, total


def _short_code(model: str) -> str:
    """탭 라벨용 짧은 모델 코드 추출"""
    base = model.split("(")[0].strip()
    token = base.split()[-1] if base.split() else base
    code = token.split("_")[-1]
    return code[:14] if code else base[:14]


def fetch_assembled_single(
    cat_label: str,
    tier_key: str,
    pno: int,
    list_name: str,
    include_monitor: bool = False,
    include_keyboard: bool = False,
    include_setup: bool = False,
    description: str | None = None,
) -> Quote:
    now = datetime.now().isoformat(timespec="seconds")
    html = _fetch_html(pno)
    og = re.search(r'property="og:title"\s+content="([^"]+)"', html)
    raw_name = og.group(1).split(" : ")[0] if og else list_name
    model = _clean_product_name(raw_name or list_name)
    parts, subtotal = _parse_live_bom(
        html, include_monitor, include_keyboard, include_setup
    )
    live = _parse_card_price(html)
    extras_total = _extras_total(include_monitor, include_keyboard, include_setup)
    total = (live + extras_total) if live is not None else subtotal
    if live is not None:
        parts, subtotal = _apply_bundle_discount(parts, total)
    url = _resolve_product_url(pno, html, {})

    return Quote(
        ram_info=_parse_ram_info(html),
        tier=cat_label,
        tier_key=tier_key,
        model=model,
        tab_label=_short_code(model),
        description=description or model,
        product_no=pno,
        url=url,
        quote_date=date.today().isoformat(),
        parts=parts,
        parts_subtotal=subtotal,
        total=total,
        price_source="live" if live is not None else "fallback",
        fetched_at=now,
    )


def fetch_assembled_products(cat_key: str) -> list[tuple[int, str]]:
    """카테고리 목록 페이지의 대표(베스트셀러) 상품 목록"""
    cat = ASSEMBLED_CATEGORIES[cat_key]
    html = _fetch_url(cat["list_url"])
    products: list[tuple[int, str]] = []
    seen: set[int] = set()
    for m in re.finditer(
        r'product_detail\.htm\?ProductNo=(\d+)[^"]*bannerid=\w*TopProduct"[^>]*>(.*?)</a>',
        html,
        re.S,
    ):
        pno = int(m.group(1))
        if pno in seen:
            continue
        seen.add(pno)
        nm = re.search(r'<p class="ntRB16[^"]*">\s*([^<]+?)\s*</p>', m.group(2))
        name = _clean_product_name(nm.group(1)) if nm else f"ProductNo {pno}"
        products.append((pno, name))
    return products[:5]


def fetch_assembled_quotes(
    cat_key: str,
    include_monitor: bool = False,
    include_keyboard: bool = False,
    include_setup: bool = False,
) -> TodayQuotesResult:
    if cat_key not in ASSEMBLED_CATEGORIES:
        raise ValueError(f"Unknown category: {cat_key}")
    cat = ASSEMBLED_CATEGORIES[cat_key]
    products = fetch_assembled_products(cat_key)
    if not products:
        raise RuntimeError(f"{cat['label']} 상품 목록을 가져오지 못했습니다.")

    quotes: list[Quote] = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [
            pool.submit(
                fetch_assembled_single,
                cat["label"],
                f"{cat_key}-{i}",
                pno,
                name,
                include_monitor,
                include_keyboard,
                include_setup,
            )
            for i, (pno, name) in enumerate(products, 1)
        ]
        for f in futures:
            try:
                quotes.append(f.result())
            except (urllib.error.URLError, TimeoutError, OSError):
                continue

    return TodayQuotesResult(
        quote_date=date.today().isoformat(),
        event_url=cat["list_url"],
        event_title=cat["label"],
        series=cat["series"],
        quotes=quotes,
        logic_steps=get_logic_steps(),
    )


def _parse_won_text(text: str) -> int:
    digits = re.sub(r"[^\d]", "", str(text or ""))
    return int(digits) if digits else 0


def _fetch_list_html(
    url: str, referer: str, data: dict[str, str] | None = None
) -> str:
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": referer,
        "X-Requested-With": "XMLHttpRequest",
    }
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(
            url.split("?")[0],
            data=urllib.parse.urlencode(data).encode(),
            headers=headers,
            method="POST",
        )
    else:
        req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw = resp.read()
    for enc in ("euc-kr", "utf-8", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("euc-kr", errors="replace")


def _spec_from_chunk(chunk: str, label: str) -> str:
    matches = list(
        re.finditer(
            rf"<th>\s*{re.escape(label)}\s*</th>\s*<td>(?:<a[^>]*>)?\s*([^<]+)",
            chunk,
            re.I,
        )
    )
    return _clean_part_name(matches[-1].group(1)) if matches else ""


def _parse_assembled_list_html(html: str, source_label: str) -> list[dict[str, Any]]:
    """목록 AJAX HTML에서 ProductNo·판매가·사양을 수집한다."""
    items: list[dict[str, Any]] = []
    seen: set[int] = set()
    for m in re.finditer(
        r'data-pricetable="(\d+)"[^>]*data-price="([^"]*)"[^>]*data-discountprice="([^"]*)"',
        html,
        re.I,
    ):
        try:
            pno = int(m.group(1))
        except (TypeError, ValueError):
            continue
        if pno < 100000 or pno in seen:
            continue
        list_price = _parse_won_text(m.group(2))
        sale_price = _parse_won_text(m.group(3))
        price = sale_price if sale_price > 0 else list_price
        if price <= 0:
            continue
        seen.add(pno)
        chunk = html[max(0, m.start() - 4500) : m.start()]
        names = list(re.finditer(r'<p class="name">\s*([^<]+)', chunk))
        name = _clean_product_name(names[-1].group(1)) if names else f"ProductNo {pno}"
        cpu = _spec_from_chunk(chunk, "CPU")
        vga = _spec_from_chunk(chunk, "VGA")
        spec = " / ".join(x for x in (cpu, vga) if x)
        items.append(
            {
                "pno": pno,
                "name": name,
                "price": price,
                "cpu": cpu,
                "vga": vga,
                "spec": spec,
                "source": source_label,
            }
        )
    return items


def _tot_count_from_list_html(html: str) -> int:
    m = re.search(r'id=["\']TotCount["\'][^>]*value=["\'](\d+)', html, re.I)
    if m:
        return int(m.group(1))
    m = re.search(r'value=["\'](\d+)["\'][^>]*id=["\']TotCount["\']', html, re.I)
    return int(m.group(1)) if m else 0


def _fetch_price_source(src: dict[str, str]) -> list[dict[str, Any]]:
    """한 조립PC 라인업 목록을 페이지 단위로 수집한다."""
    items: list[dict[str, Any]] = []
    seen: set[int] = set()
    page_size = 60
    actype = src.get("actype") or "recom_search_list_2025"
    referer = src.get("referer") or src["list_url"].replace(".php", ".htm")
    for page in range(1, 8):
        start = (page - 1) * page_size
        params = {
            "actype": actype,
            "ViewType": "L",
            "PageCount": str(page_size),
            "StartNum": str(start),
            "PageNum": str(page),
            "recom_orderby": "low_price",
            "InputPage": src.get("input_page") or "",
            "SoldOutExcept": "Y",
        }
        url = f"{src['list_url']}?{urllib.parse.urlencode(params)}"
        html = ""
        try:
            html = _fetch_list_html(url, referer)
        except (urllib.error.URLError, TimeoutError, OSError):
            html = ""
        batch = _parse_assembled_list_html(html, src["label"]) if html else []
        if not batch:
            try:
                html = _fetch_list_html(src["list_url"], referer, params)
            except (urllib.error.URLError, TimeoutError, OSError):
                break
            batch = _parse_assembled_list_html(html, src["label"])
        if not batch:
            break
        added = 0
        for row in batch:
            if row["pno"] in seen:
                continue
            seen.add(row["pno"])
            items.append(row)
            added += 1
        tot = _tot_count_from_list_html(html)
        if added == 0:
            break
        if tot and start + page_size >= tot:
            break
        if len(batch) < 8:
            break
    return items


def fetch_assembled_price_catalog() -> list[dict[str, Any]]:
    """추천·아이웍스·프리미엄 조립PC를 모아 판매가 목록을 만든다."""
    catalog: list[dict[str, Any]] = []
    seen: set[int] = set()
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(_fetch_price_source, src) for src in ASSEMBLED_PRICE_SOURCES]
        for f in futures:
            try:
                rows = f.result()
            except (urllib.error.URLError, TimeoutError, OSError):
                continue
            for row in rows:
                if row["pno"] in seen:
                    continue
                seen.add(row["pno"])
                catalog.append(row)
    catalog.sort(key=lambda r: (int(r["price"]), int(r["pno"])))
    return catalog


def fetch_assembled_quotes_by_price(
    min_price: int,
    max_price: int,
    include_monitor: bool = False,
    include_keyboard: bool = False,
    include_setup: bool = False,
    limit: int = PRICE_SEARCH_LIMIT,
) -> tuple[TodayQuotesResult, dict[str, Any]]:
    """최저가~최고가 사이 조립PC를 금액 낮은 순으로 상위 N건 견적한다."""
    try:
        lo = int(min_price)
        hi = int(max_price)
    except (TypeError, ValueError) as e:
        raise ValueError("최저가와 최고가는 숫자로 입력해주세요.") from e
    if lo < 0 or hi < 0:
        raise ValueError("금액은 0원 이상이어야 합니다.")
    if hi < lo:
        raise ValueError("최고가는 최저가보다 크거나 같아야 합니다.")
    if hi == 0:
        raise ValueError("최고가를 입력해주세요.")

    cap = max(1, min(int(limit or PRICE_SEARCH_LIMIT), PRICE_SEARCH_LIMIT))
    catalog = fetch_assembled_price_catalog()
    if not catalog:
        raise RuntimeError("컴퓨존 조립PC 목록을 가져오지 못했습니다.")

    matched = [row for row in catalog if lo <= int(row["price"]) <= hi]
    matched.sort(key=lambda r: (int(r["price"]), int(r["pno"])))
    top = matched[:cap]
    if not top:
        raise RuntimeError(
            f"{lo:,}원 ~ {hi:,}원 구간의 조립PC가 없습니다. 금액대를 바꿔 보세요."
        )

    quotes: list[Quote] = []
    with ThreadPoolExecutor(max_workers=min(10, len(top))) as pool:
        futures = [
            pool.submit(
                fetch_assembled_single,
                "금액대검색",
                f"price-{i}",
                int(row["pno"]),
                row["name"],
                include_monitor,
                include_keyboard,
                include_setup,
                (
                    f"{row['source']} · {lo:,}~{hi:,}원"
                    + (f" · {row['spec']}" if row.get("spec") else "")
                ),
            )
            for i, row in enumerate(top, 1)
        ]
        for i, f in enumerate(futures, 1):
            try:
                q = f.result()
            except (urllib.error.URLError, TimeoutError, OSError):
                continue
            quotes.append(
                replace(
                    q,
                    tab_label=f"{i}위",
                    tier="금액대검색",
                    tier_key=f"price-{i}",
                )
            )

    if not quotes:
        raise RuntimeError("조건에 맞는 조립PC 견적을 수집하지 못했습니다.")

    result = TodayQuotesResult(
        quote_date=date.today().isoformat(),
        event_url=ALL_ASSEMBLED_URL,
        event_title="금액대로 찾기",
        series=f"금액대로 찾기 · {lo:,}원 ~ {hi:,}원",
        quotes=quotes,
        logic_steps=get_logic_steps(),
    )
    meta = {
        "min_price": lo,
        "max_price": hi,
        "matched_count": len(matched),
        "limit": cap,
        "catalog_count": len(catalog),
    }
    return result, meta


def _is_ai_pc_title(title: str) -> bool:
    if not title:
        return False
    upper = title.upper()
    # 상품명에 AI PC 표기가 있는 것만 인정한다. "아이웍스X-02xx" 모델번호만으로는 판단하지 않는다
    # (X-0216 내장그래픽 · X-0265 게이밍 등 일반 아이웍스 상품이 AI PC 로 잘못 잡혔음)
    if re.search(r"AI\s*PC", upper) or "AMD AI" in upper:
        return True
    if "아이웍스X" in title and any(k in upper for k in ("4545P", "4585PX", "EPYC")):
        return True
    return False


def _classify_ai_tier(model: str, index: int) -> tuple[str, str, str]:
    """모델명 기반 티어 분류 → (tier, tier_key, tab_label)"""
    compact = re.sub(r"\s+", "", model.upper())
    if "5090" in compact:
        return "전문가형", "expert-5090", "전문가형 · 5090"
    if "5080" in compact:
        return "전문가형", "expert-5080", "전문가형 · 5080"
    if re.search(r"5060\s*TI\s*X\s*2|5060TIX2", compact) or re.search(
        r"5060\s*Ti\s*x\s*2", model, re.I
    ):
        return "실무형", "pro", "실무형"
    if "내장" in model or "미니PC" in model:
        return "입문형", "entry", "입문형"
    if "5060" in compact:
        return "표준형", "standard", "표준형"
    code = _short_code(model)
    return "AI PC", f"ai-{index}", code or f"AI-{index}"


def _discover_ai_store_pnos() -> list[int]:
    """AI PC 전용관의 [컴퓨존] 조립PC ProductNo (전용관에 올라온 것 자체를 AI PC 로 본다).
    노트북·브랜드PC·서버·부품은 슬롯 BOM 이 없어 견적을 만들 수 없으므로 뺀다."""
    found: list[int] = []
    html = _fetch_url(AI_STORE_URL)
    for m in re.finditer(r'ProductNo=(\d+)"[^>]*class="probox"', html):
        pno = int(m.group(1))
        if pno in found:
            continue
        close = html.find("</a>", m.end())
        body = html[m.end() : close if close > 0 else m.end() + 3000]
        text = re.sub(r"<[^>]+>", " ", body.split(">", 1)[-1])
        if text.strip().startswith("[컴퓨존]"):
            found.append(pno)
    return found


def discover_ai_pc_product_nos() -> tuple[dict[int, bool], bool]:
    """AI PC ProductNo 실시간 수집 → ({상품번호: 상품명 AI 표기 검사 필요 여부}, 전용관 읽기 성공 여부).
    전용관의 [컴퓨존] 조립PC(검사 생략)에 더해, 조립PC 메인관에서 AI PC 문맥의 상품을 함께 찾는다
    (메인관 상품은 상세 상품명의 AI PC 표기로 한 번 더 거른다)."""
    pnos: dict[int, bool] = {}
    store_ok = False
    try:
        for pno in _discover_ai_store_pnos():
            pnos[pno] = False
        store_ok = bool(pnos)
    except (urllib.error.URLError, TimeoutError, OSError):
        pass

    try:
        html = _fetch_url(ALL_ASSEMBLED_URL)
        for m in re.finditer(r"ProductNo=(\d+)", html):
            pno = int(m.group(1))
            if pno < 100000 or pno in pnos:
                continue
            ctx = html[max(0, m.start() - 280) : m.start() + 1200]
            if any(k in ctx for k in ("AMD AI", "AI PC", "4545P", "4585PX")):
                pnos[pno] = True
    except (urllib.error.URLError, TimeoutError, OSError):
        pass
    return pnos, store_ok


_MEM_TYPE_RE = re.compile(r"\bDDR(\d)\b", re.I)


def _sticks_per_unit(name: str, summary: str) -> int:
    """메모리 상품 하나에 든 모듈 수: 이름의 '16GB×2' · '(16Gx2)' 나 요약의 '/ 2개 /'. 모르면 1."""
    m = re.search(r"\d+\s*G[B]?\s*[x×X]\s*(\d)\b", name or "")
    if m:
        return max(1, int(m.group(1)))
    m = re.search(r"/\s*(\d)\s*개\s*(?:/|$)", summary or "")
    return max(1, int(m.group(1))) if m else 1


def _parse_ram_info(html: str) -> dict[str, Any]:
    """완제품 상세페이지에서 🧠 RAM 고르기에 쓸 정보를 읽는다. 메모리 슬롯이 없으면 {}.

    slot: 메모리 슬롯(기본 메모리 상품 번호) · ea: 기본 개수 · name/summary: 기본 메모리 · mem_type: DDR5 등
    mb_slots: 메인보드 메모리 슬롯 수(요약 '[메모리] DDR5 4개'), used: 꽂힌 모듈 수, free: 빈 슬롯(모르면 None)
    options: 컴퓨존 '사양 변경'의 메모리 선택지 [{pno, ea, price, ori_price, diff, name, summary}] (기본 구성 제외)
    bundle: 공유 링크(token)를 다시 만들 때 쓰는 번들 슬롯 [(slot, ea, price)]"""
    slots = _memory_slot_ids(html)
    if not slots:
        return {}
    slot = slots[0]
    m = re.search(rf"DefListProductEa\[{slot}\]' value=\"(\d+)\"", html)
    ea = int(m.group(1)) if m else 1
    name = _parse_slot_name(html, slot) or ""
    m = re.search(rf'id="list_prd_summary_{slot}" value="([^"]*)"', html)
    summary = htmlmod.unescape(m.group(1)) if m else ""
    mt = _MEM_TYPE_RE.search(summary) or _MEM_TYPE_RE.search(name)
    mem_type = f"DDR{mt.group(1)}" if mt else ""
    # 메인보드 요약: <input … value="{메인보드}" data-list-div-name="메인보드"> 뒤의 ListSummary '[메모리] DDR5 4개'
    mb_slots = 0
    mb = re.search(r'name="upgrade_zone_default_product_list\[\]"\s+value="(\d+)"\s+data-list-div-name="메인보드"', html)
    if mb:
        seg = html[mb.end(): mb.end() + 6000]
        ms = re.search(r"\[메모리\]\s*(?:DDR\d\s*)?(\d+)\s*개", seg)
        if ms:
            mb_slots = int(ms.group(1))
    used = ea * _sticks_per_unit(name, summary)
    free = max(0, mb_slots - used) if mb_slots else None
    # 사양 변경 선택지 (이 슬롯 안의 span.pdtl_sel_txt)
    options: list[dict[str, Any]] = []
    seen: set[str] = set()
    ori_price = 0
    for om in re.finditer(
        rf"<span\s+class=\"pdtl_sel_txt\"\s+def_prm_val=\"{slot}\"\s+this_prd_no=\"(\d+)_(\d+)\"\s+prm_price_ea=\"(\d+)\"\s+"
        rf"prm_val='(\d+)'\s+prm_price=\"(\d+)\"\s+prm_ori_price='(\d+)'[^>]*>(.*?)<span\s+class=\"redNum\">",
        html, re.S,
    ):
        key = f"{om.group(1)}_{om.group(2)}"
        if key in seen:
            continue
        seen.add(key)
        opno, oea, price, ori_price = int(om.group(4)), int(om.group(3)), int(om.group(5)), int(om.group(6))
        if opno == int(slot) and oea == ea:
            continue  # 기본 구성
        oname = _clean_part_name(re.sub(r"<[^>]+>", "", htmlmod.unescape(om.group(7))))
        oname = re.sub(r"\s*▶.*?◀\s*", " ", oname).strip()
        sm = re.search(rf'id="list_prd_summary_{opno}" value="([^"]*)"', html)
        options.append({
            "pno": opno, "ea": oea, "price": price, "ori_price": ori_price,
            "diff": price * oea - ori_price * ea,
            "name": oname, "summary": htmlmod.unescape(sm.group(1)) if sm else "",
            "this_prd_no": key,
        })
    options.sort(key=lambda o: (o["diff"], o["ea"]))
    return {
        "slot": int(slot), "ea": ea, "name": name, "summary": summary, "mem_type": mem_type,
        "mb_slots": mb_slots, "used": used, "free": free, "options": options,
        "bundle": _parse_bundle_slots(html),
    }


# 사양 변경 공유 링크 (Excel 창이 같은 카드를 여러 번 요청하므로). 실패(None)도 잠깐 기억해, 컴퓨존 공유 링크가
# 느리거나 안 될 때 목록 · 미리보기 요청마다 25초씩 다시 기다리지 않게 한다
_TOKEN_URL_CACHE: dict[str, tuple[float, str | None]] = {}
_TOKEN_URL_LOCK = threading.Lock()
_TOKEN_OK_TTL_SEC = 6 * 3600
_TOKEN_FAIL_TTL_SEC = 300


def _token_url_from_bundle(pno: int, bundle: list, overrides: dict[str, dict[str, str]]) -> str | None:
    """_fetch_share_token 과 같은 공유 링크를 상세페이지 없이 저장해 둔 번들 슬롯으로 만든다."""
    if not bundle:
        return None
    key = json.dumps([pno, bundle, overrides], sort_keys=True)
    with _TOKEN_URL_LOCK:
        hit = _TOKEN_URL_CACHE.get(key)
    if hit and time.time() - hit[0] < (_TOKEN_OK_TTL_SEC if hit[1] else _TOKEN_FAIL_TTL_SEC):
        return hit[1]
    fake_html = "".join(
        f"DefListProductEa[{sid}]' value=\"{qty}\" id='ListPrice{sid}' prm_ori=\"{price}\" " for sid, qty, price in bundle
    )
    try:
        token = _fetch_share_token(pno, fake_html, overrides)
    except Exception:
        token = None
    url = SHARE_PRODUCT_URL.format(pno=pno, token=token) if token else None
    with _TOKEN_URL_LOCK:
        if len(_TOKEN_URL_CACHE) > 200:
            _TOKEN_URL_CACHE.clear()
        _TOKEN_URL_CACHE[key] = (time.time(), url)
    return url


def apply_ram_pick(result: TodayQuotesResult, picks: dict[str, dict] | None = None) -> TodayQuotesResult:
    """🧠 RAM 카드별 선택(상품 번호 → 선택)을 완제품 · 금액대별 조립PC 카드에 적용한다.

    mode "add"(메인보드에 빈 슬롯): 기존 메모리는 두고 고른 컴퓨존 메모리를 수량만큼 '메모리' 줄로 더한다.
      빈 슬롯보다 많이는 넣지 않는다. 그 줄의 pno 로 🧺 장바구니에 본체와 따로 담긴다.
    mode "change"(풀뱅크): 컴퓨존 '사양 변경' 메모리 선택지로 메모리 줄을 바꾸고 차액(컴퓨존 계산식)만큼 합계를 고친다.
      상품 링크는 바뀐 사양의 공유 링크, 장바구니는 상품 페이지에서 같은 선택지를 고른 뒤 담는다(ram_pick 의 slot · this_prd_no).
    품목 합과 합계가 같은 만큼 움직이므로 번들할인 줄은 그대로 맞는다. 맞춤자동견적 · Apple · 노트북에는 부르지 않는다."""
    if picks is None:
        from app.quote_info import load_quote_extras

        picks = load_quote_extras().get("ram") or {}
    if not picks:
        return result
    for q in result.quotes:
        pick = picks.get(str(q.product_no))
        info = q.ram_info or {}
        if not pick or pick.get("off") or not info:  # off: 메인창 ③ 줄에서 꺼 둔 RAM
            continue
        mem_idx = [i for i, p in enumerate(q.parts) if p.category == "메모리"]
        if not mem_idx:
            continue
        if pick.get("mode") == "add":
            free = info.get("free")
            qty = int(pick.get("qty") or 1)
            if free is not None:
                qty = min(qty, int(free))
            if qty <= 0:
                continue
            price = int(pick["price"])
            row = QuotePart(no=0, category="메모리", name=f"(추가) {pick['name']}", qty=qty,
                            unit_price=price, amount=price * qty, pno=int(pick["pno"]))
            parts = list(q.parts)
            parts.insert(mem_idx[-1] + 1, row)
            q.parts = _renumber_parts(parts)
            q.parts_subtotal += row.amount
            q.total += row.amount
            q.ram_pick = {**pick, "qty": qty}
        elif pick.get("mode") == "change":
            opt = next((o for o in info.get("options") or []
                        if o["pno"] == int(pick.get("pno") or 0) and o["ea"] == int(pick.get("ea") or 0)), None)
            if not opt:
                continue  # 컴퓨존 선택지가 바뀌어 더는 없는 구성
            old = sum(q.parts[i].amount for i in mem_idx)
            parts = []
            for i, p in enumerate(q.parts):
                if i == mem_idx[0]:
                    parts.append(QuotePart(no=0, category="메모리", name=f"{opt['name']} (사양 변경)", qty=opt["ea"],
                                           unit_price=opt["price"], amount=opt["price"] * opt["ea"]))
                elif i not in mem_idx:
                    parts.append(p)
            new_amount = opt["price"] * opt["ea"]
            q.parts = _renumber_parts(parts)
            # 합계는 컴퓨존 차액, 품목 합은 (새 줄 - 원래 줄). 둘이 다르면(원래 줄 단가가 판매가와 다른 경우) 할인 줄로 맞춘다
            q.total += opt["diff"]
            item_delta = new_amount - old
            if item_delta != opt["diff"]:
                gap = item_delta - opt["diff"]
                disc = next((p for p in q.parts if p.category == DISCOUNT_CAT), None)
                if disc and disc.amount - gap <= 0:
                    disc.unit_price -= gap
                    disc.amount -= gap
                elif gap > 0:
                    q.parts.append(QuotePart(no=len(q.parts) + 1, category=DISCOUNT_CAT, name="컴퓨존 사양 변경 할인",
                                             qty=1, unit_price=-gap, amount=-gap))
                else:  # 더할 금액이면 '할인'(+) 줄 대신 메모리 차액 줄로
                    q.parts.append(QuotePart(no=len(q.parts) + 1, category="메모리", name="메모리 사양 변경 차액",
                                             qty=1, unit_price=-gap, amount=-gap))
            q.parts_subtotal += opt["diff"]
            url = _token_url_from_bundle(q.product_no, info.get("bundle") or [],
                                         {str(info["slot"]): {"product_no": str(opt["pno"]), "price": str(opt["price"]),
                                                              "ea": str(opt["ea"])}})
            if url:
                q.url = url
            q.ram_pick = {"mode": "change", "pno": opt["pno"], "ea": opt["ea"], "name": opt["name"],
                          "price": opt["price"], "diff": opt["diff"], "slot": info["slot"],
                          "this_prd_no": opt["this_prd_no"]}
    return result


def _memory_slot_ids(html: str) -> list[str]:
    """상세페이지에서 메모리 슬롯 ProductNo 목록"""
    ids: list[str] = []
    for slot_id, _qty in re.findall(r"DefListProductEa\[(\d+)\]' value=\"(\d+)\"", html):
        pm = re.search(
            rf"id=['\"]ListPrice{slot_id}['\"][^>]*change_type=\"([^\"]*)\"",
            html,
        )
        if pm and pm.group(1).strip() == "메모리":
            ids.append(slot_id)
    return ids


def _apply_ram32_upgrade(
    parts: list[QuotePart], html: str
) -> tuple[list[QuotePart], int, dict[str, dict[str, str]]]:
    """
    기본 1개(보통 16GB) 메모리를 2개(32GB)로 확장.
    이미 qty>=2 이면 변경 없음.
    반환: (parts, 추가금액, share token overrides)
    """
    overrides: dict[str, dict[str, str]] = {}
    ram_delta = 0
    new_parts: list[QuotePart] = []
    upgraded = False

    for p in parts:
        if not upgraded and p.category == "메모리" and p.qty == 1 and p.unit_price > 0:
            new_qty = 2
            new_amount = p.unit_price * new_qty
            ram_delta = p.unit_price  # 1개 추가분
            name = p.name
            if "32GB" not in name and "×2" not in name and "x2" not in name.lower():
                name = f"{name} — 32GB 구성(×2)"
            new_parts.append(
                QuotePart(
                    no=p.no,
                    category=p.category,
                    name=name,
                    qty=new_qty,
                    unit_price=p.unit_price,
                    amount=new_amount,
                )
            )
            upgraded = True
        else:
            new_parts.append(p)

    if upgraded:
        for slot_id in _memory_slot_ids(html):
            overrides[slot_id] = {"ea": "2"}

    # 번호 재정렬
    new_parts = [
        QuotePart(
            no=i,
            category=p.category,
            name=p.name,
            qty=p.qty,
            unit_price=p.unit_price,
            amount=p.amount,
            pno=p.pno,
        )
        for i, p in enumerate(new_parts, 1)
    ]
    return new_parts, ram_delta, overrides


def fetch_ai_pc_live_quote(
    pno: int,
    include_monitor: bool = False,
    include_keyboard: bool = False,
    include_ram32: bool = False,
    include_setup: bool = False,
    index: int = 1,
    require_ai_title: bool = True,
) -> Quote:
    """하드코딩 BOM 없이 상품 상세 실시간 데이터만으로 AI PC 견적 생성.
    require_ai_title=False 는 AI PC 전용관에서 온 상품(상품명에 AI 표기가 없어도 인정)."""
    html = _fetch_html(pno)
    if _is_unavailable_product(html):
        raise RuntimeError(f"판매종료 상품: ProductNo={pno}")

    og = re.search(r'property="og:title"\s+content="([^"]+)"', html)
    if not og:
        raise RuntimeError(f"상품명을 찾을 수 없습니다: ProductNo={pno}")
    model = _clean_product_name(og.group(1).split(" : ")[0])
    if require_ai_title and not _is_ai_pc_title(model):
        raise RuntimeError(f"AI PC 상품이 아닙니다: {model}")

    parts, subtotal = _parse_live_bom(
        html, include_monitor, include_keyboard, include_setup
    )
    # 슬롯 BOM이 비면 이전 fallback 을 쓰지 않고 실패 처리
    core_parts = [
        p
        for p in parts
        if p.category not in ("모니터", "키보드마우스", SETUP_EXTRA_CAT, "기술지원")
    ]
    if not core_parts:
        raise RuntimeError(f"실시간 BOM 없음: ProductNo={pno}")

    live = _parse_card_price(html)
    if live is None:
        raise RuntimeError(f"실시간 판매가 없음: ProductNo={pno}")

    # 기본(OFF): 컴퓨존 기본 슬롯 수량 그대로(보통 16GB ×1). 과거 하드코딩 32GB(×2) 강제 금지.
    ram_delta = 0
    quote_overrides: dict[str, dict[str, str]] = {}
    description = model
    if include_ram32:
        parts, ram_delta, quote_overrides = _apply_ram32_upgrade(parts, html)
        subtotal = sum(p.amount for p in parts)
        if ram_delta > 0:
            description = f"{model} · 메모리 32GB 확장"
    else:
        # 견적서에서 기본 구성임을 명확히 표시
        clarified: list[QuotePart] = []
        for p in parts:
            if (
                p.category == "메모리"
                and p.qty == 1
                and "×1" not in p.name
                and "x1" not in p.name.lower()
            ):
                clarified.append(
                    QuotePart(
                        no=p.no,
                        category=p.category,
                        name=f"{p.name} · 기본(×1)",
                        qty=p.qty,
                        unit_price=p.unit_price,
                        amount=p.amount,
                    )
                )
            else:
                clarified.append(p)
        parts = clarified

    extras_total = _extras_total(include_monitor, include_keyboard, include_setup)
    total = live + ram_delta + extras_total
    parts, subtotal = _apply_bundle_discount(parts, total)
    tier, tier_key, tab_label = _classify_ai_tier(model, index)
    url = _resolve_product_url(pno, html, quote_overrides)

    return Quote(
        ram_info=_parse_ram_info(html),
        tier=tier,
        tier_key=tier_key,
        model=model,
        tab_label=tab_label,
        description=description,
        product_no=pno,
        url=url,
        quote_date=date.today().isoformat(),
        parts=parts,
        parts_subtotal=subtotal,
        total=total,
        price_source="live",
        fetched_at=datetime.now().isoformat(timespec="seconds"),
    )


def fetch_single_quote(
    product: dict[str, Any],
    include_monitor: bool = False,
    include_keyboard: bool = False,
    include_ram32: bool = False,
    include_setup: bool = False,
) -> Quote:
    """하위 호환: 설정 딕셔너리의 pno 로 실시간 AI PC 견적 생성"""
    return fetch_ai_pc_live_quote(
        int(product["pno"]),
        include_monitor=include_monitor,
        include_keyboard=include_keyboard,
        include_ram32=include_ram32,
        include_setup=include_setup,
    )


def fetch_game_pc_meta() -> dict[str, Any]:
    """컴퓨존 '내 게임PC 찾기' 페이지에서 게임 목록을 수집"""
    html = _fetch_url(GAMING_PC_URL)
    games: list[dict[str, str]] = []
    seen: set[str] = set()
    for m in re.finditer(
        r'<li class="game_item_li game_item_li_(\d+)">\s*'
        r"<a href=\"javascript:setGameItem\('(\d+)','([^']+)'\)\">\s*"
        r'<span class="gm_thum">\s*<img[^>]+src="([^"]+)"',
        html,
    ):
        gid = m.group(1)
        if gid in seen:
            continue
        seen.add(gid)
        img = m.group(4)
        if img.startswith("//"):
            img = "https:" + img
        games.append({"id": gid, "title": m.group(3), "image": img})
    if not games:
        raise RuntimeError("게임 목록을 가져오지 못했습니다.")
    return {
        "page_url": GAMING_PC_URL,
        "max_games": 4,
        "resolutions": GAMING_RESOLUTIONS,
        "games": games,
    }


def _post_game_list(game_ids: list[str], resolution: str) -> dict[str, Any]:
    body = urllib.parse.urlencode(
        {
            "actype": "getGameList",
            "resolution": resolution,
            "game": "|".join(game_ids),
        }
    ).encode()
    req = urllib.request.Request(
        GAMING_PC_API_URL,
        data=body,
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Referer": GAMING_PC_URL,
            "X-Requested-With": "XMLHttpRequest",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
    for enc in ("utf-8", "euc-kr"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    data = json.loads(text) if text.strip() else {}
    if isinstance(data, list):
        return {}
    if not isinstance(data, dict):
        raise RuntimeError("게임PC 추천 응답 형식이 올바르지 않습니다.")
    return data


def fetch_game_pc_quotes(
    game_ids: list[str],
    resolution: str,
    include_monitor: bool = False,
    include_keyboard: bool = False,
    include_setup: bool = False,
    game_titles: list[str] | None = None,
) -> TodayQuotesResult:
    """게임·해상도 선택 후 컴퓨존 추천 PC를 견적서로 변환"""
    ids = [str(g).strip() for g in game_ids if str(g).strip()]
    if not ids:
        raise ValueError("게임을 1개 이상 선택해주세요.")
    if len(ids) > 4:
        raise ValueError("게임은 최대 4개까지 선택 가능합니다.")
    resolution = (resolution or "").strip().upper()
    if resolution not in {r["id"] for r in GAMING_RESOLUTIONS}:
        raise ValueError("해상도를 선택해주세요.")

    data = _post_game_list(ids, resolution)
    if not data or (not data.get("S") and not data.get("P")):
        raise RuntimeError("선택한 조건에 맞는 추천 PC가 없습니다.")

    targets: list[tuple[str, str, int, str, str]] = []
    for group_key, label in (("S", "표준 추천"), ("P", "프리미엄 추천")):
        group = data.get(group_key) or {}
        if not isinstance(group, dict):
            continue
        for i, (pno_key, row) in enumerate(group.items(), 1):
            try:
                pno = int(row.get("ProductNo") or pno_key)
            except (TypeError, ValueError):
                continue
            name = row.get("AssembleSummary") or f"ProductNo {pno}"
            part = row.get("Part") or {}
            cpu = part.get("CPU") or ""
            vga = part.get("VGA") or ""
            spec = " / ".join(x for x in (cpu, vga) if x)
            desc = f"{label} · {resolution}" + (f" · {spec}" if spec else "")
            targets.append((label, f"game-{group_key.lower()}-{i}", pno, name, desc))

    if not targets:
        raise RuntimeError("선택한 조건에 맞는 추천 PC가 없습니다.")

    quotes: list[Quote] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [
            pool.submit(
                fetch_assembled_single,
                label,
                tier_key,
                pno,
                name,
                include_monitor,
                include_keyboard,
                include_setup,
                desc,
            )
            for label, tier_key, pno, name, desc in targets[:10]
        ]
        for f in futures:
            try:
                quotes.append(f.result())
            except (urllib.error.URLError, TimeoutError, OSError):
                continue

    if not quotes:
        raise RuntimeError("추천 PC 견적을 수집하지 못했습니다.")

    titles = [t for t in (game_titles or []) if t]
    title_part = ", ".join(titles[:4]) if titles else "|".join(ids)
    return TodayQuotesResult(
        quote_date=date.today().isoformat(),
        event_url=GAMING_PC_URL,
        event_title=f"내 게임PC 찾기 ({resolution})",
        series=f"게임으로PC찾기 · {title_part} · {resolution}",
        quotes=quotes,
        logic_steps=get_logic_steps(),
    )


def get_logic_steps() -> list[dict[str, str]]:
    return [
        {
            "step": "01",
            "title": "전용관 매핑",
            "desc": "컴퓨존 AI PC 전용관의 [컴퓨존] 조립PC + 조립PC 메인관의 AI PC 표기 상품 ProductNo 실시간 수집",
        },
        {
            "step": "02",
            "title": "페이지 수집",
            "desc": "각 상품 상세 HTML 요청 (EUC-KR) — 판매종료 상품 자동 제외",
        },
        {
            "step": "03",
            "title": "실시간 파싱",
            "desc": "og:title 상품명 + 번들 BOM 슬롯 + CardPrice 판매가 + 번들할인 행으로 품목합=합계 맞춤",
        },
        {
            "step": "04",
            "title": "티어 분류",
            "desc": "모델명(입문/실무/5080 등) 기준으로 탭 라벨 자동 분류",
        },
        {
            "step": "05",
            "title": "견적서 출력",
            "desc": "컴퓨존 표준 구분 순서 정렬 → 웹/Excel 견적서 생성",
        },
    ]


def fetch_today_quotes(
    tier_key: str | None = None,
    include_monitor: bool = False,
    include_keyboard: bool = False,
    include_ram32: bool = False,
    include_setup: bool = False,
) -> TodayQuotesResult:
    """AI PC: 전용관 + 조립PC 메인관에서 상품번호를 실시간 수집 후, 각 상세페이지 BOM/가격만 사용"""
    pnos, from_store = discover_ai_pc_product_nos()
    quotes: list[Quote] = []

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {
            pool.submit(
                fetch_ai_pc_live_quote,
                pno,
                include_monitor,
                include_keyboard,
                include_ram32,
                include_setup,
                idx,
                require_title,
            ): pno
            for idx, (pno, require_title) in enumerate(pnos.items(), 1)
        }
        for fut in futures:
            try:
                quotes.append(fut.result())
            except (RuntimeError, urllib.error.URLError, TimeoutError, OSError):
                continue

    # 가격순 정렬 후 티어 키 재부여(표시 일관성)
    quotes.sort(key=lambda q: (q.total, q.product_no))
    for i, q in enumerate(quotes, 1):
        tier, tkey, tab = _classify_ai_tier(q.model, i)
        q.tier = tier
        q.tier_key = tkey
        q.tab_label = tab

    if tier_key:
        quotes = [q for q in quotes if q.tier_key == tier_key]
        if not quotes:
            raise ValueError(f"Unknown tier: {tier_key}")

    if not quotes:
        raise RuntimeError("판매 중인 AI PC 상품 견적을 수집하지 못했습니다.")

    return TodayQuotesResult(
        quote_date=date.today().isoformat(),
        event_url=AI_STORE_URL if from_store else ALL_ASSEMBLED_URL,
        event_title=AI_STORE_TITLE,
        series=SERIES_NAME,
        quotes=quotes,
        logic_steps=get_logic_steps(),
    )


def quote_to_dict(quote: Quote) -> dict[str, Any]:
    d = asdict(quote)
    return d


def today_quotes_to_dict(result: TodayQuotesResult) -> dict[str, Any]:
    data = {
        "quote_date": result.quote_date,
        "event_url": result.event_url,
        "event_title": result.event_title,
        "series": result.series,
        "disclaimer": QUOTE_DISCLAIMER,
        "logic_steps": result.logic_steps,
        "engine": result.engine or "live-bom-v2",
        "quotes": [quote_to_dict(q) for q in result.quotes],
    }
    if result.catalog_synced_at:
        data["catalog_synced_at"] = result.catalog_synced_at
    if result.warnings:
        data["warnings"] = result.warnings
    return data


# Apple 세부사양 행. 구분명 "CPU/SoC" · "메모리" · "SSD" · "전원 어댑터" · "이더넷" · "연결" · "디스플레이 마감" · "스탠드" 는
# CTO 가 같은 사양 행을 찾아 업그레이드 문구 · 금액으로 바꾸는 키다(main.py · app.js 의 CTO_BASE_ROW). 이름을 바꾸면 양쪽도 맞춘다.
APPLE_DETAIL_ROWS = (
    ("전원 어댑터", "adapter"),
    ("이더넷", "ethernet"),
    ("키보드", "keyboard"),
    ("색상", "color"),
    ("주요 특징", "summary"),
)


def _apple_size_text(display: str) -> str:
    """'13' · '14.2"' · '11inch' → '13형' · '14.2형'. 숫자가 아니면 그대로."""
    d = str(display or "").strip().replace('"', "").replace("inch", "")
    return f"{d}형" if d and d.replace(".", "", 1).isdigit() else str(display or "").strip()


def _build_apple_catalog_parts(
    item: dict[str, Any],
    include_setup: bool = False,
) -> tuple[list[QuotePart], int]:
    """공식몰 대표 구성으로 견적 행을 만든다: 제품 1행(공식가) + 세부사양 행(금액 0). 합계 = 공식가."""
    specs = item.get("specs") or {}
    detail = specs.get("detail") or {}
    total = int(item.get("price") or 0)
    model = item.get("model") or "Apple 정품"
    part_no = str(item.get("part_number") or "")
    if part_no and not re.match(r"^[A-Z0-9]{4,6}[A-Z]{1,2}/[A-Z]$", part_no):
        part_no = ""  # 'RO_MACMINI_…' 같은 내부 코드는 빼고 MDH74KH/A 같은 제품 번호만 적는다
    rows: list[tuple[str, str, int]] = [("제품", f"{model} [{part_no}]" if part_no else model, total)]

    chip = detail.get("chip") or ""
    if not chip:
        label = specs.get("chip_label") or item.get("chip") or ""
        chip = f"Apple {label} 칩" if label and "코어" not in label else label
    if chip:
        rows.append(("CPU/SoC", chip, 0))
    memory = specs.get("memory") or ""
    if memory:
        rows.append(("메모리", memory if "메모리" in memory else f"{memory} 통합 메모리", 0))
    storage = specs.get("storage") or ""
    if storage:
        mac = item.get("cat_key") not in ("ipad_iphone",)
        rows.append(("SSD", f"{storage} SSD 저장 장치" if mac else f"{storage} 저장 용량", 0))
    size = _apple_size_text(specs.get("display") or "")
    if size:
        rows.append(("디스플레이", size, 0))
    if detail.get("finish"):
        rows.append(("디스플레이 마감", detail["finish"], 0))
    if detail.get("stand"):
        rows.append(("스탠드", detail["stand"], 0))
    if str(item.get("family") or "").startswith("ipad") and specs.get("connection"):  # iPhone 은 연결 옵션이 없다
        rows.append(("연결", specs["connection"], 0))
    for cat, key in APPLE_DETAIL_ROWS:
        if detail.get(key):
            rows.append((cat, detail[key], 0))

    parts = [
        QuotePart(no=i, category=cat, name=name, qty=1, unit_price=price, amount=price)
        for i, (cat, name, price) in enumerate(rows, 1)
    ]
    subtotal = total
    if include_setup:
        cat, name, price, qty = _priced_extra(INITIAL_SETUP_ITEM)
        amount = price * qty
        parts.append(
            QuotePart(no=len(parts) + 1, category=cat, name=name, qty=qty, unit_price=price, amount=amount)
        )
        subtotal += amount
    return parts, subtotal


def fetch_apple_quotes(
    cat_key: str = "macbook",
    include_monitor: bool = False,
    include_setup: bool = False,
    force_refresh: bool = False,
) -> TodayQuotesResult:
    if cat_key not in APPLE_CATEGORIES and cat_key != "all":
        raise ValueError(f"Unknown Apple category: {cat_key}")

    if cat_key == "all":
        series_label = "Apple 전제품 정품 라인업"
        title_label = "Apple Store 전제품 견적"
        event_url = "https://www.apple.com/kr/shop/buy-mac"
    else:
        cat_info = APPLE_CATEGORIES[cat_key]
        series_label = cat_info["series"]
        title_label = f"Apple Store {cat_info['label']}"
        event_url = "https://www.apple.com/kr/shop/buy-mac"

    from app.apple_scraper import fetch_apple_catalog

    del include_monitor  # 컴퓨존 모니터 옵션은 Apple 견적에 쓰지 않는다
    items, meta = fetch_apple_catalog(cat_key, force_refresh=force_refresh)
    if not items:
        raise RuntimeError("Apple 공식몰에서 현재 판매 중인 제품을 가져오지 못했습니다.")

    synced_at = str(meta.get("synced_at") or datetime.now().isoformat(timespec="seconds"))
    now = datetime.now().isoformat(timespec="seconds")
    quotes: list[Quote] = []
    for item in items:
        add_setup = bool(include_setup) and is_mac_tier(item.get("tier_key", ""))
        parts, subtotal = _build_apple_catalog_parts(item, include_setup=add_setup)
        total = int(item.get("price") or 0)
        if add_setup:
            _cat, _name, setup_price, setup_qty = _priced_extra(INITIAL_SETUP_ITEM)
            total += setup_price * setup_qty
        source = "apple_official"
        if meta.get("from_snapshot"):
            source = "apple_official_snapshot"
        quotes.append(
            Quote(
                tier=item.get("tier") or item.get("tab_label") or "Apple",
                tier_key=item["tier_key"],
                model=item["model"],
                tab_label=item.get("tab_label") or item.get("tier") or item["model"],
                description=item.get("desc") or item["model"],
                product_no=int(item.get("pno") or 900000),
                url=item.get("url") or event_url,
                quote_date=date.today().isoformat(),
                parts=parts,
                parts_subtotal=subtotal,
                total=total,
                price_source=source,
                fetched_at=now,
                cto_groups=list(item.get("cto_groups") or []),
                cto_live=bool(item.get("cfg")),
            )
        )

    apple_steps = [
        {
            "step": "01",
            "title": "공식몰 패밀리 동기화",
            "desc": "Apple Store Korea 구매 허브에서 현재 판매 중인 패밀리 페이지를 수집한다.",
        },
        {
            "step": "02",
            "title": "대표 구성 선택",
            "desc": "색상·나노텍스처 조합을 접고, 패밀리·화면 크기·칩별 기본 구성(최저 공식가)만 카드로 남긴다.",
        },
        {
            "step": "03",
            "title": "단종/신제품 반영",
            "desc": "구매 페이지에 없는 모델은 목록에서 제외하고, 새로 생긴 패밀리는 자동으로 추가한다.",
        },
        {
            "step": "04",
            "title": "공식 시작가 적용",
            "desc": f"카탈로그 동기화 시각: {synced_at}"
            + (" (직전 성공 스냅샷)" if meta.get("from_snapshot") else ""),
        },
        {
            "step": "05",
            "title": "라이브 CTO 옵션",
            "desc": "공식몰 가격표에서 저장장치·프로세서·셀룰러 등 업그레이드 차액을 카드별로 동기화한다.",
        },
    ]

    return TodayQuotesResult(
        quote_date=date.today().isoformat(),
        event_url=event_url,
        event_title=title_label,
        series=series_label,
        quotes=quotes,
        logic_steps=apple_steps,
        catalog_synced_at=synced_at,
        engine="apple-live-catalog",
        warnings=list(meta.get("warnings") or []),
    )



# ── 노트북 세부사양 ─────────────────────────────────────────────
# 컴퓨존 검색 목록의 prd_subTxt 사양 요약을 견적서 품목 행으로 나눈다. 형식이 세 가지 섞여 있다.
#   A) "노트북 / 39.6cm(15.6인치) / 1.55kg / OS미포함 / [화면] 해상도 : … / [CPU] 인텔 / … / [구성] 램 : 8GB / 용량 : 256GB / …"
#   B) "노트북 / 운영체제(OS): … /화면정보 39.6cm … /CPU 인텔 / … /램 LPDDR4x / … /저장장치 M.2(NVMe) / 256GB / …"
#   C) "기본제품 / 갤럭시북5 / 15형 / … / 인텔 코어 울트라 5 / 16GB RAM / 256GB SSD 이하 / Windows11 Home / …" (머리말 없음)
# 품목 구분명은 일부러 "CPU" · "메모리" · "SSD" · "그래픽카드"를 피한다. 다나와/쿠팡 비교(app.js quoteSpecParams →
# danawa_search.resolve_base)가 "CPU 품목이 없으면 노트북"으로 보고 모델명에서 사양을 읽기 때문이다.
NOTEBOOK_SPEC_ROWS = [
    ("프로세서", "cpu"),
    ("램", "ram"),
    ("저장장치", "ssd"),
    ("그래픽", "gpu"),
    ("디스플레이", "display"),
    ("운영체제", "os"),
    ("기타", "etc"),
]
_NB_HEADERS = [  # 형식 A/B 의 묶음 머리말 → 버킷 (긴 것부터)
    ("운영체제(OS)", "os"), ("화면정보", "display"), ("저장장치", "ssd"), ("영상입출력", "etc"),
    ("주요제원", "etc"), ("네트워크", "etc"), ("부가기능", "etc"), ("입력장치", "etc"),
    ("그래픽", "gpu"), ("구성", "conf"), ("화면", "display"), ("단자", "etc"),
    ("파워", "etc"), ("CPU", "cpu"), ("램", "ram"),
]
# 사양이 아닌 분류 · 용도 · 검색 키워드("17인치노트북", "인강", "사무용" 등)는 버린다
_NB_DROP_RE = re.compile(
    r"^(.*노트북.*|Copilot\+ ?PC|기본제품|용도\s*:.*|사무|인강.*|.*사무용|휴대용|웹서핑|줌|화상회의|영상시청|문서작업|Laptop)$",
    re.I,
)
NB_ETC_MAX = 12  # 기타 행에 담는 항목 수 (뒤쪽은 대개 검색 키워드)


def _nb_bucket_by_value(tok: str) -> str:
    """머리말이 없는 값 하나를 버킷으로 분류한다 (형식 C · 형식 A/B 의 앞부분)."""
    t = tok.strip()
    if re.search(r"웹캠|카메라", t):
        return "etc"
    if re.search(r"운영체제|윈도우|Windows|프리도스|FreeDOS|OS\s*미포함|macOS|크롬OS|Chrome ?OS", t, re.I):
        return "os"
    if re.search(r"\d+\s*GB\s*RAM|RAM\s*\d|LPDDR|DDR\d|RAM 업그레이드", t, re.I):
        return "ram"
    if re.search(r"SSD|NVMe|eMMC|\d+\s*(GB|TB)\s*이하", t, re.I):
        return "ssd"
    if re.search(r"그래픽|Graphics|GeForce|RTX|GTX|Radeon|Adreno|Iris|\bArc\b", t, re.I):
        return "gpu"
    if re.search(r"인텔|Intel|코어|Core|라이젠|Ryzen|AMD|퀄컴|스냅드래곤|Snapdragon|애플\s*M\d|레이크|NPU", t, re.I):
        return "cpu"
    if re.search(r"\d+(\.\d+)?\s*cm|인치|\d+형|\d{3,4}\s*x\s*\d{3,4}|FHD|QHD|UHD|OLED|광시야각|IPS|\d+\s*Hz|nit", t, re.I):
        return "display"
    return "etc"


def parse_notebook_specs(text: str) -> list[tuple[str, str]]:
    """사양 요약 문자열 → [(품목 구분, 사양 문구)]. 사양이 없으면 빈 목록."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    buckets: dict[str, list[str]] = {key: [] for _cat, key in NOTEBOOK_SPEC_ROWS}
    group = ""  # 지금 읽는 묶음 (A/B 형식의 머리말)
    for raw in re.split(r"\s*/\s*", text):
        tok = raw.strip(" ,")
        if not tok:
            continue
        # [화면] 해상도 : … 처럼 대괄호 머리말
        m = re.match(r"^\[([^\]]+)\]\s*(.*)$", tok)
        if m:
            label, tok = m.group(1).strip(), m.group(2).strip()
            group = next((b for h, b in _NB_HEADERS if label.startswith(h)), "etc")
        else:
            # "CPU 인텔", "운영체제(OS): 미포함" 처럼 머리말 + 값 (형식 B)
            for h, b in _NB_HEADERS:
                if tok.startswith(h + " ") or tok.startswith(h + ":"):
                    rest = tok[len(h):].lstrip(" :")
                    # "램 용량: 8GB" · "램 교체: 불가능" 은 묶음 안의 항목이다
                    if not re.match(r"^(용량|교체)", rest):
                        group, tok = b, rest
                    break
        if not tok or _NB_DROP_RE.match(tok):
            continue
        bucket = group
        if bucket == "conf":  # [구성] 램 : 8GB / 램 교체 : 불가능 / 용량 : 256GB / 저장 슬롯 / 전원 / 배터리
            if tok.startswith("램"):
                bucket = "ram"
            elif re.match(r"^(용량|저장)", tok):
                bucket = "ssd"
            else:
                bucket = "etc"
        elif not bucket:
            bucket = _nb_bucket_by_value(tok)
        # "용량 : 256GB" → "256GB", "램 : 16GB" → "16GB" (구분 칸이 이미 말해 주므로)
        tok = re.sub(r"^(램|용량|해상도)\s*:\s*", "", tok)
        buckets[bucket].append(tok)
    rows = []
    for cat, key in NOTEBOOK_SPEC_ROWS:
        vals = list(dict.fromkeys(v for v in buckets[key] if v))
        if key == "etc":
            vals = vals[:NB_ETC_MAX]
        if vals:
            rows.append((cat, ", ".join(vals) if key == "etc" else " / ".join(vals)))
    return rows


def _build_notebook_parts(model: str, price: int, spec_text: str) -> list[QuotePart]:
    """노트북 1행(본체, 판매가) + 세부사양 행(금액 0). 합계 = 판매가."""
    parts = [QuotePart(no=1, category="노트북", name=model, qty=1, unit_price=price, amount=price)]
    for cat, name in parse_notebook_specs(spec_text):
        parts.append(QuotePart(no=len(parts) + 1, category=cat, name=name, qty=1, unit_price=0, amount=0))
    return parts


def fetch_notebook_quotes_by_price(
    min_price: int,
    max_price: int,
    limit: int = 10,
) -> tuple[TodayQuotesResult, dict[str, Any]]:
    """Fetches notebooks matching the price range from Compuzone."""
    url = "https://www.compuzone.co.kr/search/search_list.php"
    items = []
    seen = set()
    
    import urllib.request, urllib.parse
    from datetime import date
    
    try:
        lo = int(min_price)
        hi = int(max_price)
    except (TypeError, ValueError) as e:
        raise ValueError("최소값과 최고값은 숫자로 입력해주세요.") from e
    if lo < 0 or hi < 0:
        raise ValueError("금액은 0원 이상이어야 합니다.")
    if hi < lo:
        raise ValueError("최고가가 최소값보다 작거나 같습니다.")
    if hi == 0:
        raise ValueError("최고값을 입력해주세요.")
        
    for page in range(1, 5):
        data = {
            "actype": "list",
            "SearchType": "0",
            "SearchText": "노트북".encode('euc-kr'),
            "PreOrder": "sell_num",
            "PageCount": "60",
            "StartNum": str((page - 1) * 60),
            "PageNum": str(page),
            "ListType": "list",
        }
        headers = {
            "User-Agent": USER_AGENT,
            "Referer": "https://www.compuzone.co.kr/search/search.htm",
            "X-Requested-With": "XMLHttpRequest"
        }
        try:
            req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=10) as resp:
                html = resp.read().decode('euc-kr', errors='ignore')
        except Exception as e:
            continue
            
        for m in re.finditer(
            r'data-pricetable="(\d+)"[^>]*data-price="([^"]*)"[^>]*data-discountprice="([^"]*)"',
            html,
            re.I,
        ):
            pno = int(m.group(1))
            if pno in seen: continue
            seen.add(pno)
            
            lp = m.group(2).replace(',', '')
            sp = m.group(3).replace(',', '')
            list_price = int(lp) if lp.isdigit() else 0
            sale_price = int(sp) if sp.isdigit() else 0
            price = sale_price if sale_price > 0 else list_price
            
            # 이벤트 문구가 길면 상품명 · 사양이 가격표보다 4천 자 넘게 앞에 있다
            chunk = html[max(0, m.start() - 12000) : m.start()]
            names = list(re.finditer(r'class="prd_info_name[^>]*>\s*([^<]+)', chunk))
            name = names[-1].group(1).strip() if names else f"Notebook {pno}"
            # 세부사양: 같은 상품번호를 가리키는 prd_subTxt 링크 글자
            specs = list(re.finditer(
                r'class="prd_subTxt">\s*<a[^>]*ProductNo=' + str(pno) + r'\b[^>]*>(.*?)</a>', chunk, re.S
            ))
            spec_text = ""
            if specs:
                spec_text = htmlmod.unescape(re.sub(r"<[^>]+>", " ", specs[-1].group(1)))

            if lo <= price <= hi:
                items.append({
                    "pno": pno,
                    "name": name,
                    "price": price,
                    "spec_text": spec_text,
                })
                
    items.sort(key=lambda x: x["price"])
    if len(items) > limit:
        items = items[:limit]
        
    if not items:
        raise RuntimeError(f"{lo:,}원 ~ {hi:,}원 구간의 노트북이 없습니다. 금액을 바꿔보세요.")
        
    quotes = []
    for i, item in enumerate(items):
        parts = _build_notebook_parts(item["name"], item["price"], item.get("spec_text", ""))
        q = Quote(
            tier=f"노트북 {i+1}",
            tier_key=f"notebook-{item['pno']}",
            model=item['name'],
            tab_label=f"{i+1}위",
            description="",
            product_no=item['pno'],
            url=f"https://www.compuzone.co.kr/product/product_detail.htm?ProductNo={item['pno']}",
            quote_date=date.today().isoformat(),
            parts=parts,
            parts_subtotal=item['price'],
            total=item['price'],
            price_source="컴퓨존",
            fetched_at=date.today().isoformat()
        )
        quotes.append(q)
        
    result = TodayQuotesResult(
        quote_date=date.today().isoformat(),
        event_url="https://www.compuzone.co.kr/search/search.htm?SearchProductKey=노트북",
        event_title="노트북 금액대로 찾기",
        series=f"노트북 {lo:,}원 ~ {hi:,}원",
        quotes=quotes,
        logic_steps=[{"title": "검색 결과", "desc": "컴퓨존 인기 노트북 목록에서 해당 가격대의 상품을 필터링했습니다."}],
        catalog_synced_at=date.today().isoformat(),
        engine="notebook-search"
    )
    
    return result, {"source": "컴퓨존", "type": "notebook"}