# -*- coding: utf-8 -*-
"""견적서 · 거래명세서 · 작업내역서를 CSV(텍스트)로 만든다. 받는 사람이 다른 프로그램에서 다시 가공하기 위한 파일이다.

- 첫 줄이 머리글, 한 줄이 품목(작업) 하나. 서류 정보(거래처 · 일자 …)는 줄마다 되풀이해 정렬 · 필터 · 합치기가 쉽다.
- 금액 · 수량은 쉼표 없는 숫자. UTF-8(BOM) 이라 Excel · 메모장에서 한글이 깨지지 않는다.
- 단가 미표시 서류는 단가 · 금액 칸을 비우고 합계만 넣는다. 상품 번호 · 마진 · 서명 그림은 넣지 않는다.
"""
from __future__ import annotations

import csv
import io
import zipfile
from typing import Any

HEAD = ["서류", "문서번호", "일자", "거래처", "담당자", "연락처", "이메일", "주소", "제목",
        "번호", "구분", "품명", "수량", "단가", "금액", "합계", "비고"]
REPORT_HEAD = ["서류", "접수번호", "접수일자", "고객명", "연락처", "이메일", "주소", "장비 종류", "제조사/모델명", "일련번호",
               "구입일자", "부품 인수", "증상/요청사항", "번호", "작업 내용", "부품/자재", "비용", "합계", "처리 상태",
               "예상/완료일", "담당 기술자", "보증 기간"]


def _int(v: Any) -> int:
    try:
        return int(str(v or 0).replace(",", "").strip() or 0)
    except ValueError:
        return 0


def _safe(v: Any) -> Any:
    """'=' · '@' 로 시작하는 글자는 Excel 이 수식으로 실행하므로 앞에 ' 를 붙인다. 숫자(음수 할인 포함)는 그대로."""
    if isinstance(v, str) and v[:1] in ("=", "@"):
        return "'" + v
    return "" if v is None else v


def to_bytes(rows: list[list[Any]]) -> bytes:
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator="\r\n").writerows([[_safe(v) for v in r] for r in rows])
    return out.getvalue().encode("utf-8-sig")


def items_csv(label: str, *, customer: dict[str, Any], items: list[dict[str, Any]], total: int, date: str = "",
              doc_no: str = "", title: str = "", note: str = "", show_prices: bool = True) -> bytes:
    """견적서 · 거래명세서. customer 는 {name, manager, phone, email, address}, items 는 {category, name, qty, unit_price}."""
    head = [label, doc_no, date, *(customer.get(k) or "" for k in ("name", "manager", "phone", "email", "address")), title]
    rows: list[list[Any]] = [HEAD]
    for no, it in enumerate(items, 1):
        qty, unit = _int(it.get("qty")) or 1, _int(it.get("unit_price"))
        rows.append([*head, no, it.get("category") or "", it.get("name") or "", qty,
                     unit if show_prices else "", unit * qty if show_prices else "", total, note])
    return to_bytes(rows)


def report_csv(rep: dict[str, Any]) -> bytes:
    acc = [str(a) for a in rep.get("accessories") or []]
    if rep.get("accessories_custom"):
        acc.append(str(rep["accessories_custom"]))
    s = lambda *keys: [rep.get(k) or "" for k in keys]  # noqa: E731
    head = ["작업내역서", *s("doc_no", "receipt_date", "customer_name", "customer_phone", "customer_email", "customer_address",
                         "device_type", "device_model", "serial_number", "purchase_date"), " · ".join(acc), *s("symptoms")]
    tail = [_int(rep.get("total_cost")), *s("status", "expected_date", "technician", "warranty_period")]
    tasks = [t for t in rep.get("tasks") or [] if t.get("description") or t.get("parts") or _int(t.get("cost"))]
    rows = [[*head, t.get("no") or "", t.get("description") or "", t.get("parts") or "", _int(t.get("cost")), *tail]
            for t in tasks] or [[*head, "", "", "", "", *tail]]
    return to_bytes([REPORT_HEAD, *rows])


def edited_outside(xlsx: bytes) -> bool:
    """이 앱이 만든 뒤 Excel 에서 고쳐 저장한 파일인가(Excel 은 app.xml 에 시트 이름 목록을 남기고 openpyxl 은 남기지 않는다)."""
    try:
        with zipfile.ZipFile(io.BytesIO(xlsx)) as z:
            return b"TitlesOfParts" in z.read("docProps/app.xml")
    except (KeyError, zipfile.BadZipFile):
        return True


def sheet_csv(xlsx: bytes) -> bytes:
    """품목 자료가 없는 견적서(올린 파일 · Excel 에서 고친 파일)는 첫 견적서 시트에 적힌 글자를 줄 그대로 옮긴다."""
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(xlsx), data_only=True)
    sheets = [ws for ws in wb.worksheets if ws.sheet_state == "visible" and ws.title not in ("서식 목록", "견적요약")]
    rows: list[list[Any]] = []
    for r in (sheets or wb.worksheets)[0].iter_rows(values_only=True):
        cells = [c.strftime("%Y-%m-%d") if hasattr(c, "strftime") else int(c) if isinstance(c, float) and c.is_integer()
                 else c for c in r if c not in (None, "")]
        if cells:
            rows.append(cells)
    width = max((len(r) for r in rows), default=0)
    return to_bytes([[*r, *[""] * (width - len(r))] for r in rows])
