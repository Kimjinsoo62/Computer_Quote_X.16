# -*- coding: utf-8 -*-
"""메인창 상단 추가 품목: 🖥️ 모니터 · ⌨️ 키.마 · 🧠 RAM 을 컴퓨존 분류 목록에서 고르기.

컴퓨존 온라인 견적(online_main.htm)이 쓰는 목록 주소(online_list.php)를 그대로 부른다.
  - 모니터: BigDivNo=5, MediumDivNo=1022 (소분류: 일반 · 고해상도 · 게이밍 · 스마트/TV · 휴대용)
  - 키보드+마우스 세트: BigDivNo=8, MediumDivNo=1346 '데스크탑세트' (소분류: 유선 · 무선)
  - 메모리(RAM): BigDivNo=4, MediumDivNo=1014 (맞춤자동견적 부품 카탈로그와 같은 분류).
    카드의 메모리 사양(mem='DDR5' 등)을 주면 검색어에 그 규격을 붙이고, 다른 규격 · 노트북용 · 서버용은 뺀다
    (데스크톱 완제품에 꽂을 수 있는 것만). 소분류도 노트북용 · 서버용은 보여 주지 않는다.
목록은 한 번에 10개(StartNum = (page-1)*10). 검색어는 UTF-8 로 보내야 한글 검색이 된다.
고른 상품(이름 · 번호 · 가격)은 app_settings.json 의 quote_extras(quote_info.save_quote_extra)로 저장되어
견적 품목 줄(QuotePart.pno)에 실리고, 🧺 컴퓨존 장바구니 담기 때 함께 담긴다.
"""
from __future__ import annotations

import html as htmlmod
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

from app.config import BASE_PRODUCT_URL, ONLINE_LIST_URL, ONLINE_MAIN_URL

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

EXTRA_KINDS: dict[str, dict[str, str]] = {
    "monitor": {"big": "5", "mid": "1022", "label": "모니터", "category": "모니터"},
    "keyboard": {"big": "8", "mid": "1346", "label": "키보드+마우스 세트", "category": "키보드마우스"},
    "ram": {"big": "4", "mid": "1014", "label": "메모리(RAM)", "category": "메모리"},
}
ORDERS = {
    "recommand": "추천순",
    "sale_order": "판매량순",
    "low_price": "낮은가격순",
    "hi_price": "높은가격순",
    "new": "등록순",
}
PAGE_SIZE = 10
DIV_TTL_SEC = 3600
LIST_TTL_SEC = 300

_lock = threading.Lock()
_div_cache: dict[str, tuple[float, list[dict[str, str]]]] = {}
_list_cache: dict[tuple, tuple[float, dict[str, Any]]] = {}


def _get(url: str, data: bytes | None = None) -> str:
    headers = {"User-Agent": USER_AGENT, "Referer": ONLINE_MAIN_URL}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read().decode("euc-kr", errors="replace")
    return htmlmod.unescape(raw)


def _kind(kind: str) -> dict[str, str]:
    info = EXTRA_KINDS.get(kind)
    if not info:
        raise ValueError(f"알 수 없는 분류: {kind}")
    return info


def fetch_divs(kind: str) -> list[dict[str, str]]:
    """소분류 목록 [{no, name}] (예: 일반 모니터 · 게이밍 모니터). 1시간 캐시, 실패하면 빈 목록."""
    info = _kind(kind)
    now = time.time()
    with _lock:
        hit = _div_cache.get(kind)
        if hit and now - hit[0] < DIV_TTL_SEC:
            return hit[1]
    url = (f"{ONLINE_LIST_URL}?actype=view_div&BigDivNo={info['big']}"
           f"&MediumDivNo={info['mid']}&DivNo=&FromPage=")
    try:
        raw = _get(url)
    except Exception:  # noqa: BLE001 - 소분류가 없어도 전체 목록은 고를 수 있다
        return []
    pat = re.compile(
        rf"view_opt\('{info['big']}','{info['mid']}','(\d+)'.*?</span>(.*?)</label>", re.S
    )
    divs = [{"no": no, "name": re.sub(r"<[^>]+>|\s+", " ", name).strip()} for no, name in pat.findall(raw)]
    with _lock:
        _div_cache[kind] = (now, divs)
    return divs


_ITEM_RE = re.compile(
    r"detail_show\(['\"](\d+)['\"]\).*?"
    r"(?:<img\s+src=['\"]([^'\"]+)['\"][^>]*>)?.*?"
    r"<td\s+class=\"name\">.*?<b>(.*?)</b>(.*?)</a>.*?"
    r"판매가격\s*<span[^>]*>([\d,]+)</span>",
    re.S,
)


# 견적서 품명에 들어가지 않게 뺄 판촉 문구 꼬리표: [적립금 10% 증정] · [A/S 2년, …] · [무결점] · [로지텍코리아 정품] 등
_PROMO_TAG_RE = re.compile(r"\[[^\]]*(?:적립|증정|사은|이벤트|쿠폰|할인|특가|무결점|A/S|AS\s*\d|정품|보증|리퍼|한정|출고|행사)[^\]]*\]", re.I)


def _clean_name(raw: str, pno: int) -> str:
    """컴퓨존 목록 이름에서 상품 번호 · ▶후속 모델◀ · ★…★ · 판촉 꼬리표를 빼고 견적서 품명으로 쓴다."""
    name = re.sub(r"<[^>]+>", "", raw or "")
    name = name.replace(f"[{pno}]", "")
    name = re.sub(r"▶.*?◀|★.*?★", "", name)
    name = _PROMO_TAG_RE.sub("", name)
    name = re.sub(r"\s+", " ", name)
    return name.strip(" -·|,")


_NOT_DESKTOP_RAM_RE = re.compile(r"노트북|서버|ECC|REG|SO-?DIMM", re.I)


def ram_divs_for_desktop(divs: list[dict[str, str]]) -> list[dict[str, str]]:
    """메모리 소분류에서 데스크톱 완제품에 맞지 않는 노트북용 · 서버용을 뺀다."""
    return [d for d in divs if not _NOT_DESKTOP_RAM_RE.search(d.get("name", ""))]


def fetch_list(kind: str, div: str = "", page: int = 1, keyword: str = "", order: str = "recommand",
               mem: str = "") -> dict[str, Any]:
    """컴퓨존 분류 목록 한 쪽(10개). {items:[{pno,name,spec,price,image,url}], total, page, pages}. 5분 캐시.
    mem(메모리만, 예: 'DDR5'): 그 규격의 데스크톱 메모리만."""
    info = _kind(kind)
    page = max(1, int(page or 1))
    order = order if order in ORDERS else "recommand"
    div = div if re.fullmatch(r"\d*", div or "") else ""
    keyword = (keyword or "").strip()[:40]
    mem = mem.upper() if kind == "ram" and re.fullmatch(r"DDR\d", (mem or "").upper()) else ""
    if mem and mem not in keyword.upper():
        keyword = f"{mem} {keyword}".strip()
    key = (kind, div, page, keyword, order, mem)
    now = time.time()
    with _lock:
        hit = _list_cache.get(key)
        if hit and now - hit[0] < LIST_TTL_SEC:
            return hit[1]
    data = urllib.parse.urlencode(
        {
            "actype": "list",
            "BigDivNo": info["big"],
            "MediumDivNo": info["mid"],
            "DivNo": div,
            "PreOrder": order,
            "StartNum": str((page - 1) * PAGE_SIZE),
            "PageNum": str(page),
            "param": "N|N",
            "SearchBottom": "",
            "SearchKeyword": keyword,
            "MaxCount": "20",
            "IsAroundComAssemble": "N",
        },
        encoding="utf-8",
    ).encode()
    raw = _get(ONLINE_LIST_URL, data)
    m = re.search(r'class="list_Count"\s+value="(\d+)"', raw)
    total = int(m.group(1)) if m else 0
    # 사진: 상품마다 첫 detail_show 링크 안의 <img> (아래 _ITEM_RE 의 선택적 img 는 게으른 매칭이라 비어 버린다)
    images = dict(re.findall(r"detail_show\('(\d+)'\)[^>]*>\s*<img\s+src=['\"]([^'\"]+)['\"]", raw))
    items: list[dict[str, Any]] = []
    for mm in _ITEM_RE.finditer(raw):
        pno = int(mm.group(1))
        price = int(re.sub(r"[^\d]", "", mm.group(5) or "") or 0)
        name = _clean_name(mm.group(3), pno)
        if price <= 0 or not name:
            continue
        if mem:  # 다른 규격(DDR4 ↔ DDR5) · 노트북용 · 서버용은 호환되지 않으므로 뺀다
            text = name + " " + re.sub(r"<[^>]+>", " ", mm.group(4) or "")
            types = set(re.findall(r"DDR\d", text.upper()))
            if (types and mem not in types) or _NOT_DESKTOP_RAM_RE.search(text):
                continue
        img = (mm.group(2) or images.get(str(pno)) or "").strip()
        if img.startswith("//"):
            img = "https:" + img
        spec = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", mm.group(4) or "")).strip(" /")
        items.append({
            "pno": pno,
            "name": name,
            "spec": spec[:200],
            "price": price,
            "image": img,
            "url": BASE_PRODUCT_URL.format(pno=pno),
        })
    result = {
        "kind": kind,
        "label": info["label"],
        "items": items,
        "total": total,
        "page": page,
        "pages": max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE),
    }
    with _lock:
        if len(_list_cache) > 200:
            _list_cache.clear()
        _list_cache[key] = (now, result)
    return result
