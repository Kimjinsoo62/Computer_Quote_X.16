# -*- coding: utf-8 -*-
"""거래처 원장 · 손익 보고서를 Excel · PDF · CSV 로 만든다(A4 세로). 판매관리 잠금 안에서만 쓴다."""
from __future__ import annotations

import json
import math
from io import BytesIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from app import doc_csv, pdf_export
from app.excel_export import FONT_NAME, MAX_TOTAL_COL_WIDTH, _apply_page_setup
from app.quote_info import load_quote_info

SIDE = {"ar": "매출 거래처 원장", "ap": "매입 거래처 원장"}


def _sheet(title: str, info: list[str], sections: list[tuple[str, list[str], list[list[Any]]]], widths: list[float]) -> bytes:
    assert sum(widths) <= MAX_TOTAL_COL_WIDTH
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    _apply_page_setup(ws)
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0  # 폭만 한 쪽에 맞추고 길이는 여러 쪽
    n = len(widths)
    for i, w in enumerate(widths):
        ws.column_dimensions[chr(65 + i)].width = w
    line = Side(style="thin", color="9CA3AF")
    box = Border(left=line, right=line, top=line, bottom=line)

    def put(r: int, col: int, v: Any, *, bold: bool = False, size: int = 10, align: str = "left"):
        cell = ws.cell(row=r, column=col, value=v)
        if isinstance(v, str):
            cell.data_type = "s"  # '=' 로 시작하는 글자가 수식이 되지 않게
        elif isinstance(v, int):
            cell.number_format, align = "#,##0;[Red]-#,##0", "right"
        cell.font = Font(name=FONT_NAME, size=size, bold=bold)
        cell.alignment = Alignment(horizontal=align, vertical="center", wrap_text=isinstance(v, str))
        return cell

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=n)
    put(1, 1, title, bold=True, size=16, align="center")
    ws.row_dimensions[1].height = 30
    r = 2
    for t in info:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=n)
        put(r, 1, t)
        ws.row_dimensions[r].height = 17
        r += 1
    for name, head, body in sections:
        r += 1
        if name:
            put(r, 1, name, bold=True, size=11).alignment = Alignment(vertical="center")
            r += 1
        for i, h in enumerate(head, 1):
            cell = put(r, i, h, bold=True, align="center")
            cell.fill, cell.border = PatternFill("solid", fgColor="E5EAF2"), box
        r += 1
        for row in body:
            for i, v in enumerate(row, 1):
                put(r, i, v).border = box
            lines = max((math.ceil(sum(1.9 if ord(ch) > 0x1100 else 1.0 for ch in v) / widths[i]) for i, v in enumerate(row) if isinstance(v, str) and v), default=1)
            ws.row_dimensions[r].height = 17 * min(12, max(1, lines))
            r += 1
    if len(sections) == 1:  # 여러 쪽이면 쪽마다 머리글
        head_row = r - len(sections[0][2]) - 1
        ws.print_title_rows = f"{head_row}:{head_row}"
    ws.print_area = f"A1:{chr(64 + n)}{r}"
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _supplier() -> str:
    q = load_quote_info()
    return " / ".join(x for x in (q.get("supplier_name"), q.get("supplier_phone")) if x)


def ledger_doc(d: dict[str, Any]) -> dict[str, Any]:
    head = ["일자", "구분", "전표번호", "내용", "증가", "감소", "잔액"]
    body = [[d["start"], "이월", "", "이월 잔액", 0, 0, d["carried"]]]
    body += [[r["date"], r["kind"], r["doc_no"], r["title"], r["plus"], r["minus"], r["balance"]] for r in d["rows"]]
    body.append(["", "합계", "", "", d["plus"], d["minus"], d["balance"]])
    title = SIDE[d["side"]]
    info = [f"거래처: {d['name']}", f"기간: {d['start']} ~ {d['end']}", f"{'받을' if d['side'] == 'ar' else '줄'} 금액 잔액: {d['balance']:,}원", f"발행: {_supplier()}"]
    return {
        "stem": f"거래처원장_{d['name']}_{d['start']}_{d['end']}", "title": title,
        "xlsx": lambda: _sheet(title, info, [("", head, body)], [11, 8, 15, 20, 11, 11, 12]),
        "csv": lambda: doc_csv.to_bytes([["거래처", *head], *[[d["name"], *b] for b in body]]),
        "key": json.dumps(["sales-ledger", d, _supplier()], ensure_ascii=False, sort_keys=True),
    }


def report_doc(d: dict[str, Any]) -> dict[str, Any]:
    pl = [
        ["매출 (부가세 포함, 반품 뺀 금액)", d["sales"]], ["매출 공급가", d["sales_supply"]], ["원가를 아는 매출 공급가", d["known_supply"]],
        ["원가 공급가", -d["cost_supply"]], ["매출총이익", d["gross"]], ["경비", -d["expense_total"]], ["순이익(추정)", d["net"]],
        [f"원가 미입력 {d['missing_count']}건 (이익에서 뺀 공급가)", d["missing_supply"]],
    ]
    sections = [
        ("손익", ["항목", "금액"], pl),
        ("경비", ["구분", "금액"], [[k, v] for k, v in sorted(d["expense"].items(), key=lambda x: -x[1])] or [["없음", 0]]),
        ("돈의 흐름", ["구분", "금액"], [[k, v] for k, v in d["cash"].items() if v] or [["없음", 0]]),
        ("계좌 잔액 (기간 마지막 날)", ["계좌", "잔액"], [[a["name"], a["balance"]] for a in d["accounts"]] or [["없음", 0]]),
        ("거래처별 매출", ["거래처", "매출"], [[x["name"], x["total"]] for x in d["customers"]] or [["없음", 0]]),
    ]
    title = "일일 보고서" if d["start"] == d["end"] else "손익 보고서"
    return {
        "stem": f"{title.replace(' ', '')}_{d['start']}_{d['end']}", "title": title,
        "xlsx": lambda: _sheet(title, [f"기간: {d['start']} ~ {d['end']}", f"작성: {_supplier()}"], sections, [58, 28]),
        "csv": lambda: doc_csv.to_bytes([["구역", "항목", "금액"], *[[name, *row] for name, _h, body in sections for row in body]]),
        "key": json.dumps(["sales-report", d, _supplier()], ensure_ascii=False, sort_keys=True),
    }


def pdf(doc: dict[str, Any]) -> bytes:
    return pdf_export.cached_pdf(doc["key"], doc["xlsx"])
