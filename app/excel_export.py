# -*- coding: utf-8 -*-
"""컴퓨존 견적서 Excel 내보내기

상세 시트 양식은 사용자 제공 '오늘의견적' 실무형 시트를 기준으로 한다:
  - A4 세로, 여백 L/R 0.75 · T/B 1.0 · 머리글/바닥글 0.5
  - 열 너비 A 6.625 / B 12.625 / C 36.625 / D 7.75 / E 7.625 / F 9.125 (고정)
  - 행 높이: 제목행 34.85, 그 외 26.25
  - 폰트: 맑은 고딕 (본문 10pt, 제목 24pt bold)
"""
import math
import re
from io import BytesIO
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.styles.colors import Color
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.worksheet.properties import PageSetupProperties

from app.config import BASE_PRODUCT_URL, QUOTE_DISCLAIMER
from app.quote_engine import Quote, QuotePart, TodayQuotesResult, fetch_today_quotes
from app.quote_info import bank_account_line, load_quote_info
from app.phone_format import format_phone

# 견적서마다 사용자가 개별 항목을 추가할 수 있는 빈 행 수
USER_BLANK_ROWS = 2

# 모든 시트 공통 문구. 표 헤더 바로 위의 빈 행에 넣어 행을 새로 만들지 않는다.
VALIDITY_NOTE = "▶ 견적유효기간 : 견적일로부터 24시간"

FONT_NAME = "맑은 고딕"
TITLE_ROW_HEIGHT = 34.85
BODY_ROW_HEIGHT = 26.25

# ── 인쇄 규격 ────────────────────────────────────────────────
# A4 210mm 에서 좌우 15mm 씩 빼면 인쇄 가능 폭은 180mm.
# 엑셀 열 픽셀 = round(width * 7) + 5 이므로 6열 기준 너비 합 약 88 이 상한이다.
PRINT_MARGIN_LR_MM = 15.0
PRINT_MARGIN_LR_INCH = PRINT_MARGIN_LR_MM / 25.4
MAX_TOTAL_COL_WIDTH = 88.0
# 위아래 여백도 15mm 로 맞춘다(기존 25mm 는 한 장짜리 견적서를 두 장으로 밀어냈다).
PRINT_MARGIN_TB_INCH = 15.0 / 25.4

# 줄바꿈으로 여러 줄이 된 행의 높이는 "줄 수 x 줄 높이 + 여백" 으로 잡는다.
# 기본 행 높이에 배수를 곱하면(26.25 x 2 = 52.5) 위아래 여백만 커져 어색해진다.
DEFAULT_ROW_HEIGHT = 15.0
LINE_HEIGHT = 13.5   # 맑은 고딕 10pt 한 줄(엑셀 출력물 기준)
ROW_PADDING = 4.0
MAX_WRAP_LINES = 4

# 폼1: 다른 폼(기본 15pt)과 눈높이를 맞춘 값
TABLE_ROW_HEIGHT = 19.5  # 부품 표 본문 1줄
INFO_ROW_HEIGHT = 21.0   # 상단 견적처/공급자 정보
TOTAL_ROW_HEIGHT = 24.0  # 합계금액(14pt)
DETAIL_COL_WIDTHS = {
    "A": 6.625,
    "B": 12.625,
    "C": 36.625,
    "D": 7.75,
    "E": 7.625,
    "F": 9.125,
}

# 폼1: 상단 정보 영역 기준으로 배분한다.
#   A = "견 적 처" 같은 자간 라벨(8폭)이 한 줄에 들어가야 한다
#   F = 공급자명이 들어가는 칸이라 좁으면 3줄까지 접힌다
# 합 87.375 (상한 88)
FORM3_COL_WIDTHS = {
    "A": 9.5,
    "B": 12.625,
    "C": 30.0,
    "D": 7.75,
    "E": 9.5,
    "F": 18.0,
}

# 폼별 열 너비. 합계가 MAX_TOTAL_COL_WIDTH 를 넘으면 A4 인쇄 시 오른쪽이 잘린다.
FORM2_COL_WIDTHS = {"A": 4, "B": 15, "C": 35, "D": 8, "E": 10, "F": 12}      # 합 84
FORM_REPORT_COL_WIDTHS = {"A": 4, "B": 42, "C": 8, "D": 14, "E": 10, "F": 10}  # 합 88 (기존 94)
FORM4_COL_WIDTHS = {"A": 5, "B": 12, "C": 40, "D": 8, "E": 10, "F": 12}      # 합 87
FORM5_COL_WIDTHS = {"A": 3, "B": 18, "C": 40, "D": 8, "E": 5, "F": 14}       # 합 88 (기존 96)
FORM6_COL_WIDTHS = {"A": 11.5, "B": 31, "C": 5, "D": 10, "E": 10.5, "F": 8, "G": 12}   # 합 88 (비고 G 가 6 이면 "초기불량 케어"가 3줄로 접힌다)
FORM7_COL_WIDTHS = {"A": 6, "B": 18, "C": 31, "D": 9, "E": 12, "F": 12}          # 합 88
FORM8_COL_WIDTHS = {"A": 7, "B": 14, "C": 30, "D": 6, "E": 11, "F": 20}          # 합 88 (F 가 13 이면 이메일이 잘린다)


def _as_warranty_period(category: str) -> str:
    """부품 카테고리별 무상 A/S 기간을 반환한다."""
    cat = (category or "").upper()
    if "CPU" in cat:
        return "3년"
    elif "메인보드" in cat or "M.B" in cat:
        return "3년"
    elif "그래픽" in cat or "VGA" in cat or "VIDEO" in cat:
        return "3년"
    elif "SSD" in cat:
        return "2~5년"
    elif "HDD" in cat:
        return "2년"
    elif "파워" in cat or "POWER" in cat:
        return "5~7년"
    elif "쿨러" in cat or "케이스" in cat:
        return "1년"
    elif "메모리" in cat or "RAM" in cat:
        return "1년"
    elif "조립" in cat or "공임" in cat or "기술" in cat or "소프트웨어" in cat:
        return "-"
    return "1년"


def _spec_remark(category: str, name: str) -> str:
    """부품 카테고리 및 품명 기반 비고를 반환한다."""
    cat = (category or "").upper()
    nm = (name or "").upper()
    if "RAM" in cat or "메모리" in cat:
        if "32" in nm:
            return "총 32GB"
        elif "16" in nm:
            return "총 16GB"
        elif "64" in nm:
            return "총 64GB"
    elif "조립" in cat or "공임" in cat:
        return "초기불량 케어"
    elif "소프트웨어" in cat or "윈도우" in cat or "DSP" in nm:
        return "정품 라이선스"
    return ""


def _sheet_name(quote) -> str:
    label = quote.tab_label or quote.tier
    for ch in ("\\", "/", "*", "?", ":", "[", "]"):
        label = label.replace(ch, " ")
    return label[:31]


def _cell_display_width(value) -> float:
    if value is None:
        return 0.0
    width = 0.0
    for ch in str(value):
        width += 2.0 if ord(ch) > 127 else 1.0
    return width


def _auto_fit_columns(
    ws,
    col_limits: dict[int, tuple[float, float]] | None = None,
    default_limit: tuple[float, float] = (8.0, 50.0),
) -> None:
    col_limits = col_limits or {}
    max_widths: dict[int, float] = {}

    for row in ws.iter_rows():
        for cell in row:
            if isinstance(cell, MergedCell) or cell.value is None:
                continue
            col = cell.column
            max_widths[col] = max(max_widths.get(col, 0.0), _cell_display_width(cell.value))

    for col, content_width in max_widths.items():
        min_w, max_w = col_limits.get(col, default_limit)
        letter = get_column_letter(col)
        ws.column_dimensions[letter].width = min(max(content_width + 2.5, min_w), max_w)


def _set_cell(
    cell,
    *,
    font,
    border=None,
    alignment,
    number_format: str | None = None,
) -> None:
    cell.font = font
    if border is not None:
        cell.border = border
    cell.alignment = alignment
    if number_format:
        cell.number_format = number_format


def _draw_box(
    ws,
    r1: int,
    c1: int,
    r2: int,
    c2: int,
    outer: Side | None = None,
    inner: Side | None = None,
) -> None:
    """영역 외곽/내부 선으로 사각형 박스를 그린다.

    병합(merge_cells)을 모두 끝낸 뒤에 호출한다. openpyxl 은 병합 시 왼쪽 위 셀 외의 셀을 새로 만들어
    테두리를 지우고 왼쪽 위 셀의 테두리(안쪽 선)를 가장자리에 복사하므로, 먼저 그리면 박스 오른쪽·아래 선이
    안쪽 선으로 바뀌어 폼3·폼4 상단 박스가 깨진다.
    """
    outer = outer or Side(style="medium", color="333333")
    inner = inner or Side(style="thin", color="999999")
    for rr in range(r1, r2 + 1):
        for cc in range(c1, c2 + 1):
            ws.cell(row=rr, column=cc).border = Border(
                left=outer if cc == c1 else inner,
                right=outer if cc == c2 else inner,
                top=outer if rr == r1 else inner,
                bottom=outer if rr == r2 else inner,
            )


def _border_range(ws, ref: str, border: Border) -> None:
    """병합 범위(예: "A7:C7") 안의 모든 셀에 같은 테두리를 건다. 병합한 뒤에 호출한다.

    엑셀은 병합 셀의 테두리를 범위 안 셀 하나하나의 테두리로 그린다. openpyxl 은 merge_cells() 시점에만
    왼쪽 위 셀의 테두리를 가장자리 셀에 복사하므로, 병합한 뒤 왼쪽 위 셀에만 테두리를 주면
    오른쪽·아래 선이 빠진다(합계 행 아래 선이 첫 칸에서 끊기는 증상).
    """
    for row in ws[ref]:
        for cell in row:
            cell.border = border


def _apply_page_setup(ws, one_page: bool = True) -> None:
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = "portrait"
    ws.page_margins.left = PRINT_MARGIN_LR_INCH
    ws.page_margins.right = PRINT_MARGIN_LR_INCH
    ws.page_margins.top = PRINT_MARGIN_TB_INCH
    ws.page_margins.bottom = PRINT_MARGIN_TB_INCH
    ws.page_margins.header = 0.3
    ws.page_margins.footer = 0.3
    # 열 너비를 규격에 맞춰도 폰트/환경 차이로 넘칠 수 있어 가로 1페이지 맞춤을 함께 건다.
    # 견적서 한 건은 세로도 1페이지로 맞춰 두 장으로 나뉘지 않게 한다(넘치면 엑셀이 살짝 축소).
    # 견적요약처럼 건수만큼 길어지는 시트는 one_page=False 로 세로 자동(여러 장)을 쓴다.
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 1 if one_page else 0
    ws.print_options.horizontalCentered = True


# 행 높이 추정용 글자 폭(열 너비 단위, 맑은 고딕 10pt). Excel 의 행 자동 맞춤으로 품명·구분 문자열 40여 개가
# "한 줄에 들어가는 최소 열 너비"를 재고 글자 종류별로 최소제곱 맞춤한 값이다(오차 ±2%).
# 예전 값(한글 1.8 · 대문자 1.15 에 여유 비율 0.86)은 실제보다 10~25% 커서 한 줄짜리 구분·품명도 두 줄로
# 계산돼 행 높이가 들쭉날쭉해지고 견적서가 두 장으로 밀렸다.
_WIDE_LETTERS = set("MW")
_WIDE_LOWER = set("mw")
_NARROW_LETTERS = set("Iijl")
_DOT_CHARS = set(".,:;'`!·")
_BRACKET_CHARS = set("()[]{}|")
_SLASH_CHARS = set("-/\\")
# 폭이 유난히 다른 기호(URL 의 @ & % = ? 등). 잰 값 그대로 둔다.
_SYMBOL_WIDTHS = {
    "@": 1.66, "&": 1.33, "%": 1.41, "×": 1.17, "₩": 1.25,
    "=": 1.16, "+": 1.16, "~": 1.16, "<": 1.16, ">": 1.16, "#": 1.0,
    "?": 0.75, "_": 0.75, "*": 0.66, '"': 0.66, "°": 0.66,
}
# 추정 오차 여유(3%). 모자라게 잡으면 마지막 줄이 잘려 보이므로 넉넉한 쪽으로만 둔다.
WRAP_CAPACITY_RATIO = 0.97
# 굵은 글꼴은 같은 글자가 약 6% 넓다.
BOLD_WIDTH_FACTOR = 1.06


def _char_width(ch: str) -> float:
    if "\uac00" <= ch <= "\ud7a3" or "\u3130" <= ch <= "\u318f":
        return 1.68
    if ch == " ":
        return 0.55
    if ch in _SYMBOL_WIDTHS:
        return _SYMBOL_WIDTHS[ch]
    if ch in _DOT_CHARS:
        return 0.33
    if ch in _BRACKET_CHARS:
        return 0.5
    if ch in _SLASH_CHARS:
        return 0.66
    if ch in _NARROW_LETTERS:
        return 0.43
    if ch in _WIDE_LETTERS:
        return 1.54
    if ch in _WIDE_LOWER:
        return 1.45
    if ord(ch) > 127:
        # 전각 기호(【 】 ■ ▶ 등)는 한글과 같은 폭, 그 외 기호는 영문보다 조금 넓게 본다
        return 1.68 if ord(ch) >= 0x2E80 else 1.2
    if ch.isdigit():
        return 0.99
    if ch.isupper():
        return 1.02
    return 0.91


def _wrap_tokens(segment: str) -> list[str]:
    """엑셀 줄바꿈 단위: 영문·숫자 낱말은 통째로, 한글 등은 글자 단위, 공백은 따로.

    엑셀은 하이픈(-) 뒤에서도 줄을 바꾸므로 하이픈까지를 한 낱말로 끊는다. 공백 없는 긴 URL 이
    'buy-mac/macbook-pro' 처럼 하이픈마다 끊겨 글자 단위로 채울 때보다 한 줄 더 나오는 경우를 맞춘다.
    """
    tokens: list[str] = []
    word = ""
    for ch in segment:
        if ch == " " or ord(ch) > 127:
            if word:
                tokens.append(word)
                word = ""
            tokens.append(ch)
        elif ch == "-":
            tokens.append(word + ch)
            word = ""
        else:
            word += ch
    if word:
        tokens.append(word)
    return tokens


def _lines_needed(value, usable_width: float) -> int:
    """wrap_text 셀이 몇 줄로 표시될지 엑셀처럼 낱말 단위로 줄을 채워 보며 센다."""
    if value is None or usable_width <= 0:
        return 1
    total = 0
    for segment in str(value).split("\n"):
        lines, cur = 1, 0.0
        for tok in _wrap_tokens(segment):
            tw = sum(_char_width(c) for c in tok)
            if cur + tw <= usable_width:
                cur += tw
            elif tok == " ":
                continue  # 줄 끝 공백은 다음 줄로 넘기지 않는다
            elif tw > usable_width:
                # 칸보다 긴 낱말은 엑셀도 글자 단위로 끊는다
                if cur > 0:
                    lines += 1
                extra = math.ceil(tw / usable_width) - 1
                lines += extra
                cur = tw - extra * usable_width
            else:
                lines += 1
                cur = tw
        total += lines
    return max(1, total)


def _auto_fit_row_heights(ws) -> None:
    """내용이 두 줄 이상으로 접히는 행의 높이를 줄 수만큼 키운다.

    행 높이가 1줄 기준으로 고정돼 있으면 긴 품명이 잘려 보인다.
    병합된 셀은 병합 범위 전체 너비를 기준으로 판단한다.
    """
    merged_width: dict[tuple[int, int], float] = {}
    # 여러 행에 걸친 병합(예: 세로 "공/급/자")은 높이를 여러 행이 나눠 가지므로 첫 행만 키우지 않고,
    # 다 돌고 나서 걸친 행 높이 합이 모자랄 때만 마지막 행에 부족분을 더한다.
    multi_row: dict[tuple[int, int], int] = {}
    for rng in ws.merged_cells.ranges:
        if rng.max_row > rng.min_row:
            multi_row[(rng.min_row, rng.min_col)] = rng.max_row
        width = 0.0
        for col in range(rng.min_col, rng.max_col + 1):
            dim = ws.column_dimensions.get(get_column_letter(col))
            width += (dim.width if dim and dim.width else 8.43)
        merged_width[(rng.min_row, rng.min_col)] = width

    def needed_height(cell) -> float:
        width = merged_width.get((cell.row, cell.column))
        if width is None:
            dim = ws.column_dimensions.get(get_column_letter(cell.column))
            width = dim.width if dim and dim.width else 8.43
        # 열 너비는 기준 폰트(10pt) 기준이라 큰 글꼴은 그만큼 좁게 봐야 한다.
        # 이걸 빼먹으면 16pt 합계 금액이 1줄로 계산되고 실제로는 2줄로 접힌다.
        size = (cell.font.size if cell.font and cell.font.size else 10.0)
        scale = max(size / 10.0, 0.8)
        usable = max(width * WRAP_CAPACITY_RATIO, 1.0) / scale
        if cell.font and cell.font.bold:
            usable /= BOLD_WIDTH_FACTOR  # 굵은 글꼴은 폭만 넓어지고 줄 높이는 같다
        lines = min(_lines_needed(cell.value, usable), MAX_WRAP_LINES)
        return lines * LINE_HEIGHT * scale + ROW_PADDING

    spanning = []
    for row in ws.iter_rows():
        if not row:
            continue
        row_no = row[0].row
        needed = 0.0
        for cell in row:
            if isinstance(cell, MergedCell) or cell.value is None:
                continue
            alignment = cell.alignment
            if not (alignment and alignment.wrap_text):
                continue
            if (cell.row, cell.column) in multi_row:
                spanning.append(cell)
                continue
            needed = max(needed, needed_height(cell))

        if needed <= 0:
            continue
        current = ws.row_dimensions[row_no].height or DEFAULT_ROW_HEIGHT
        ws.row_dimensions[row_no].height = max(current, needed)

    for cell in spanning:
        last = multi_row[(cell.row, cell.column)]
        have = sum(ws.row_dimensions[r].height or DEFAULT_ROW_HEIGHT for r in range(cell.row, last + 1))
        lack = needed_height(cell) - have
        if lack > 0:
            ws.row_dimensions[last].height = (ws.row_dimensions[last].height or DEFAULT_ROW_HEIGHT) + lack


def _write_validity_note(ws, row: int, last_col: str = "F") -> None:
    """견적유효기간 문구를 기존 빈 행에 채운다(행을 새로 삽입하지 않는다)."""
    ws.merge_cells(f"A{row}:{last_col}{row}")
    cell = ws[f"A{row}"]
    cell.value = VALIDITY_NOTE
    cell.font = Font(name=FONT_NAME, size=10, bold=True, color="000080")
    cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    ws.row_dimensions[row].height = INFO_ROW_HEIGHT


def _write_bank_account(ws, text: str, border) -> None:
    """시트 내용 끝에서 한 줄 띄우고 입금 계좌를 시트 전체 폭으로 적는다."""
    row = ws.max_row + 2
    last_col = get_column_letter(ws.max_column)
    ws.merge_cells(f"A{row}:{last_col}{row}")
    cell = ws[f"A{row}"]
    cell.value = text
    _set_cell(
        cell,
        font=Font(name=FONT_NAME, size=12, bold=True, color="0B2D57"),
        alignment=Alignment(horizontal="left", vertical="center", shrink_to_fit=True, indent=1),
    )
    cell.fill = PatternFill("solid", fgColor="E2ECF8")
    edge = Side(style="medium", color="1F4E79")
    last = ws.max_column
    for col in range(1, last + 1):
        ws.cell(row=row, column=col).border = Border(
            left=edge if col == 1 else None,
            right=edge if col == last else None,
            top=edge,
            bottom=edge,
        )
    ws.row_dimensions[row].height = 26.0


def _assert_print_width(ws) -> float:
    """열 너비 합을 반환한다. MAX_TOTAL_COL_WIDTH 초과 시 인쇄에서 잘릴 수 있다."""
    return sum(
        (dim.width or 0.0)
        for dim in ws.column_dimensions.values()
    )


# 최대값 합이 MAX_TOTAL_COL_WIDTH(88) 을 넘지 않아야 A4 인쇄에서 잘리지 않는다.
# URL 은 폭을 넓히는 대신 줄바꿈으로 접고 행 높이를 키운다.
SUMMARY_COL_LIMITS = {
    1: (4.0, 5.0),    # No
    2: (8.0, 11.0),   # 구분
    3: (18.0, 20.0),  # 모델명
    4: (10.0, 12.0),  # 상품번호
    5: (12.0, 14.0),  # 견적합계
    6: (14.0, 26.0),  # URL — 87자 전문이 4줄 안에 들어가야 인쇄물에서 읽을 수 있다
}


# 폼 번호 → 시트 이름 라벨. main.py 의 파일명과 화면 서식 선택 메뉴가 같은 표를 쓴다.
FORM_LABELS = {
    1: "표준",
    2: "인보이스",
    3: "보고서",
    4: "명세서",
    5: "리테일",
    6: "조립PC",
    7: "데스크탑",
    8: "클래식",
}
# 상세 시트 이름 "표준형 폼3(보고서)" 또는 중복 접미사가 붙은 "표준형 폼3(보고서)1" 에서 폼 번호를 읽는다.
_FORM_NO_RE = re.compile(r"폼([1-8])\(")


# 서식 목록 시트: 폼1~8 썸네일(static/img/forms/formN.png, tools/make_form_thumbnails.py 로 생성)과 시트 링크
GALLERY_SHEET_TITLE = "서식 목록"
FORMS_IMG_DIR = Path(__file__).resolve().parent.parent / "static" / "img" / "forms"
GALLERY_IMG_WIDTH_PX = 200
GALLERY_COLS = 4


def _add_form_gallery_sheet(wb) -> None:
    """맨 앞에 '서식 목록' 시트를 넣는다. 썸네일 아래 링크를 누르면 그 서식의 첫 시트로 간다.

    Pillow 가 없거나 썸네일 파일이 없으면 그림 없이 이름·링크만 넣는다.
    """
    first_sheet_of: dict[int, str] = {}
    for ws in wb.worksheets:
        n = _form_no(ws.title)
        if n and n not in first_sheet_of:
            first_sheet_of[n] = ws.title
    if not first_sheet_of:
        return
    try:
        from openpyxl.drawing.image import Image as XLImage
    except ImportError:  # Pillow 미설치
        XLImage = None

    ws = wb.create_sheet(GALLERY_SHEET_TITLE, 0)
    ws.sheet_view.showGridLines = False
    ws["B1"] = "견적서 서식 목록 — 그림 아래 링크를 누르면 그 서식 시트로 이동합니다"
    ws["B1"].font = Font(name=FONT_NAME, size=14, bold=True, color="1F4E79")
    ws["B2"] = (
        "같은 서식만 따로 파일로 받으려면 프로그램의 [서식] 버튼이나 [서식 미리보기]에서 고르세요. "
        "Excel 에서는 시트 탭 우클릭 → '이동/복사' → '새 통합 문서'로 뽑을 수 있습니다."
    )
    ws["B2"].font = Font(name=FONT_NAME, size=9, color="64748B")
    ws.column_dimensions["A"].width = 2
    col_width = GALLERY_IMG_WIDTH_PX / 7.0 + 1  # 글자 폭 단위 ≈ 7px
    for i in range(GALLERY_COLS):
        ws.column_dimensions[get_column_letter(2 + i * 2)].width = col_width
        ws.column_dimensions[get_column_letter(3 + i * 2)].width = 2
    link_font = Font(name=FONT_NAME, size=10, bold=True, color="0563C1", underline="single")
    name_font = Font(name=FONT_NAME, size=10, bold=True)
    row = 4
    img_height_px = 0
    for n in sorted(FORM_LABELS):
        if n not in first_sheet_of:
            continue
        slot = (n - 1) % GALLERY_COLS
        if n > 1 and slot == 0:
            row += 4
        col = get_column_letter(2 + slot * 2)
        img_path = FORMS_IMG_DIR / f"form{n}.png"
        if XLImage is not None and img_path.is_file():
            try:
                img = XLImage(str(img_path))
                ratio = GALLERY_IMG_WIDTH_PX / float(img.width or GALLERY_IMG_WIDTH_PX)
                img.width = GALLERY_IMG_WIDTH_PX
                img.height = int(round((img.height or GALLERY_IMG_WIDTH_PX) * ratio))
                img_height_px = max(img_height_px, img.height)
                ws.add_image(img, f"{col}{row}")
            except (OSError, ValueError, ImportError):  # Pillow 없음은 생성 시점에 ImportError
                pass
        name_cell = ws[f"{col}{row + 1}"]
        name_cell.value = f"폼{n} ({FORM_LABELS[n]})"
        name_cell.font = name_font
        name_cell.alignment = Alignment(horizontal="center")
        link_cell = ws[f"{col}{row + 2}"]
        link_cell.value = "▶ 이 서식 시트로 이동"
        target = first_sheet_of[n].replace("'", "''")
        link_cell.hyperlink = Hyperlink(ref=link_cell.coordinate, location=f"'{target}'!A1")
        link_cell.font = link_font
        link_cell.alignment = Alignment(horizontal="center")
    # 그림이 들어간 행은 그림 높이만큼(px → pt 0.75)
    r = 4
    while r <= row:
        ws.row_dimensions[r].height = max(20.0, img_height_px * 0.75 + 4) if img_height_px else 20.0
        ws.row_dimensions[r + 1].height = 18.0
        ws.row_dimensions[r + 2].height = 18.0
        r += 4


def _form_no(sheet_title: str) -> int | None:
    m = _FORM_NO_RE.search(sheet_title or "")
    return int(m.group(1)) if m else None


def _keep_selected_forms(wb, ws_sum, forms: list[int], single_sheet_title: str) -> None:
    """선택한 폼 시트만 남긴다. 견적요약은 뺀다.

    시트 하나만 남고 single_sheet_title 이 있으면 그 이름으로 바꾼다(카드 한 건 추출용 "견   적   서").
    """
    keep = {int(n) for n in forms}
    for ws in list(wb.worksheets):
        if ws is ws_sum or _form_no(ws.title) not in keep:
            wb.remove(ws)
    if not wb.worksheets:
        raise ValueError("선택한 서식에 해당하는 견적서 시트가 없습니다.")
    if single_sheet_title and len(wb.worksheets) == 1:
        wb.worksheets[0].title = single_sheet_title[:31]


def build_excel(
    result: TodayQuotesResult | None = None,
    *,
    hide_unit_prices: bool = False,
    quote_kind_label: str = "",
    forms: list[int] | None = None,
    single_sheet_title: str = "",
    gallery: bool = True,
    quote_date: str = "",
    info_override: dict | None = None,
    min_item_rows: int = 0,
    part_links: bool = False,
) -> BytesIO:
    """hide_unit_prices=True 면 품목별 단가·금액을 비우고 합계만 남긴다.

    part_links=True 면(견적서 보관함 사본) 컴퓨존 상품 번호가 있는 품목(맞춤자동견적 부품)의 이름 칸에 그 상품 페이지
    링크를 건다. 글자 모양은 바꾸지 않는다(눌렀을 때만 이동). 고객에게 가는 다운로드 · 메일 파일에는 넣지 않는다.

    forms 를 주면(예: [1, 3]) 견적요약을 빼고 해당 폼 시트만 남긴다. 비우면 지금처럼 전체를 만든다.
    single_sheet_title 은 시트가 하나만 남을 때 그 시트의 이름이다.
    gallery=True 면(서식 선택이 없는 전체 파일일 때만) 맨 앞에 폼1~8 썸네일 '서식 목록' 시트를 넣는다.
    info_override 는 견적정보 위에 덮어쓸 값(직접 만든 견적의 견적처: customer_name 등)이다.
    min_item_rows 를 주면(직접 만든 견적) 모든 폼의 품목 표를 최소 그 행 수까지 서식 모양 그대로 빈 행으로 채운다.
    품목이 한두 개여도 견적서 틀(표 · 여백)이 유지된다. 0 이면 수집 견적처럼 예전 그대로.
    """
    if result is None:
        result = fetch_today_quotes()

    def _maybe_price(value):
        # 0원(노트북 · Apple 세부사양 행, 0원 별도청구 항목)은 "0" 대신 빈칸으로 둔다
        return None if hide_unit_prices or value == 0 else value

    def _pad_count(n_parts: int, base: int = 0) -> int:
        """품목 뒤에 붙일 빈 행 수: 폼 고유의 기본 빈 행(base)과 최소 행 수까지 모자란 수 중 큰 값."""
        return max(base, min_item_rows - n_parts, 0)

    # 저장된 견적처/공급자 정보 (모든 폼 시트에 적용)
    info = {**load_quote_info(), **(info_override or {})}
    # 견적일: 직접 만든 견적은 작성 창의 날짜(quote_date 인자)가 우선, 그 밖은 견적정보의 견적 기준일 → 수집일
    quote_date = quote_date or info["quote_date"] or result.quote_date

    wb = Workbook()
    wb.remove(wb.active)

    thin = Side(style="thin", color="999999")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_fill = PatternFill("solid", fgColor="1F4E79")
    total_fill = PatternFill("solid", fgColor="FFF2CC")
    header_font = Font(name=FONT_NAME, size=10, bold=True, color="FFFFFF")
    normal = Font(name=FONT_NAME, size=10)
    bold = Font(name=FONT_NAME, size=10, bold=True)
    title_font = Font(name=FONT_NAME, size=24, bold=True)
    label_font = Font(name=FONT_NAME, size=10, bold=True, color="1F4E79")
    total_font = Font(name=FONT_NAME, size=10, bold=True)
    valid_font = Font(name=FONT_NAME, size=10, bold=True, color="3057B9")
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left = Alignment(horizontal="left", vertical="center", wrap_text=True)
    # 금액이 칸보다 길면 ##### 대신 글자를 줄여 보여 준다(1,000만 원 이상 합계 등).
    right = Alignment(horizontal="right", vertical="center", shrink_to_fit=True)
    # 상단 견적처/공급자 정보칸: 줄바꿈 대신 칸에 맞춰 축소한다.
    # 줄바꿈을 쓰면 글자 수에 따라 행 높이가 제각각이 되어 좌우 정보가 어긋난다.
    fit = Alignment(horizontal="left", vertical="center", shrink_to_fit=True, indent=1)
    fit_center = Alignment(horizontal="center", vertical="center", shrink_to_fit=True)

    # 공급자 상호에 거는 제품 페이지(컴퓨존/Apple) 하이퍼링크. 상호 글자만 파란 밑줄(링크 모양)로 두고
    # 같은 칸의 나머지 글자(대표자·연락처 등)는 원래 글꼴을 유지해 폼 모양을 바꾸지 않는다.
    LINK_RGB = "0563C1"
    link_font = Font(name=FONT_NAME, size=10, color=LINK_RGB, underline="single")

    def _url_tooltip(url: str) -> str:
        return "Apple 공식몰 제품 페이지 열기" if "apple.com" in url else "컴퓨존 제품 페이지 열기"

    def _link_cell(cell, url: str, font: Font | None = None) -> None:
        """셀에 제품 페이지 링크를 건다. url 이 비면(수집 실패 등) 아무것도 바꾸지 않는다."""
        if not url:
            return
        cell.hyperlink = Hyperlink(ref=cell.coordinate, target=url, tooltip=_url_tooltip(url))
        if font is not None:
            cell.font = font

    def _part_link(cell, part) -> None:
        if part_links and getattr(part, "pno", 0):
            cell.hyperlink = Hyperlink(
                ref=cell.coordinate,
                target=BASE_PRODUCT_URL.format(pno=part.pno),
                tooltip=f"컴퓨존 상품 페이지 열기 (상품번호 {part.pno})",
            )

    def _name_link_text(prefix: str, name: str, suffix: str, url: str, *, size: float = 10, bold: bool = False):
        """'접두 + 상호 + 접미' 한 칸짜리 문구에서 상호 부분만 링크 모양으로 만든 서식 있는 텍스트.

        url 이 없으면 보통 문자열을 돌려줘 기존 모양 그대로 둔다. 접두·접미는 셀 글꼴을 그대로 따른다.
        """
        if not url or not name:
            return f"{prefix}{name}{suffix}"
        run = TextBlock(
            InlineFont(rFont=FONT_NAME, sz=size, b=bold, u="single", color=Color(rgb="FF" + LINK_RGB)),
            name,
        )
        # TextBlock 은 문자열과 == 비교가 안 되므로 빈 접두·접미는 따로 걸러 넣는다.
        pieces = ([prefix] if prefix else []) + [run] + ([suffix] if suffix else [])
        return CellRichText(pieces)

    # ---------------- 견적요약 시트 ----------------
    ws_sum = wb.create_sheet("견적요약", 0)
    _apply_page_setup(ws_sum, one_page=False)
    ws_sum.merge_cells("A1:F1")
    kind_suffix = f" — {quote_kind_label}" if quote_kind_label else ""
    ws_sum["A1"] = f"{result.event_title}{kind_suffix} — 오늘의 견적 — {result.quote_date}"
    ws_sum["A1"].font = Font(name=FONT_NAME, size=16, bold=True, color="1F4E79")
    ws_sum["A1"].alignment = center
    ws_sum.row_dimensions[1].height = TITLE_ROW_HEIGHT

    meta = [
        ("견적일", result.quote_date),
        ("구분", result.event_title),
        ("시리즈", result.series),
    ]
    r = 3
    for k, v in meta:
        ws_sum[f"A{r}"] = k
        ws_sum[f"B{r}"] = v
        ws_sum.merge_cells(f"B{r}:F{r}")
        ws_sum[f"A{r}"].font = bold
        ws_sum.row_dimensions[r].height = BODY_ROW_HEIGHT
        r += 1

    _write_validity_note(ws_sum, r)  # 헤더 직전 빈 행
    r += 1
    for i, h in enumerate(["No", "구분", "모델명", "상품번호", "견적합계", "URL"], 1):
        c = ws_sum.cell(row=r, column=i, value=h)
        c.font = header_font
        c.fill = header_fill
        c.border = border
        c.alignment = center
    ws_sum.row_dimensions[r].height = BODY_ROW_HEIGHT
    r += 1
    for idx, q in enumerate(result.quotes, 1):
        row = [idx, q.tier, q.model, q.product_no, q.total, q.url]
        for i, val in enumerate(row, 1):
            c = ws_sum.cell(row=r, column=i, value=val)
            align = right if i == 5 else left
            _set_cell(c, font=normal, border=border, alignment=align, number_format="#,##0" if i == 5 else None)
        ws_sum.row_dimensions[r].height = BODY_ROW_HEIGHT
        r += 1

    _auto_fit_columns(ws_sum, SUMMARY_COL_LIMITS)

    label_fill = PatternFill("solid", fgColor="D9E2F3")
    disclaimer_font = Font(name=FONT_NAME, size=10, bold=True, color="000080")
    sum_label_font = Font(name=FONT_NAME, size=12, bold=True)
    sum_value_font = Font(name=FONT_NAME, size=12, bold=True)

    def _new_detail_sheet(title: str):
        ws = wb.create_sheet(title)
        _apply_page_setup(ws)
        for letter, width in DETAIL_COL_WIDTHS.items():
            ws.column_dimensions[letter].width = width
        return ws

    thin_black = Side(style="thin", color="000000")
    border_black = Border(left=thin_black, right=thin_black, top=thin_black, bottom=thin_black)

    def _write_parts_table(
        ws,
        q,
        hr: int,
        mono: bool = False,
        show_header: bool = True,
        header_labels: list[str] | None = None,
        dashed: bool = False,
        body_font=None,
        custom_header_fill=None,
        custom_total_fill=None,
        custom_total_font=None,
    ) -> int:
        """부품 표 + 빈 행 + 합계 + 하단 문구. 마지막 행 번호 반환."""
        tbl_border = border_black if mono else border
        fnt = body_font or normal
        bold_fnt = custom_total_font or Font(name=fnt.name, size=11, bold=True)
        h_fill = custom_header_fill or (None if mono else header_fill)
        t_fill = custom_total_fill or (None if mono else total_fill)

        if dashed:
            dash = Side(style="dashed", color="888888")
            v_side = thin_black if mono else thin
            row_border = Border(left=v_side, right=v_side, top=dash, bottom=dash)
        else:
            row_border = tbl_border

        if show_header:
            labels = header_labels or ["No", "구분", "품명", "수량", "단가", "금액"]
            for i, h in enumerate(labels, 1):
                c = ws.cell(row=hr, column=i, value=h or None)
                if mono and not h_fill:
                    c.font = Font(name=fnt.name, size=10, bold=True)
                else:
                    c.font = Font(name=fnt.name, size=10, bold=True, color="FFFFFF" if h_fill else "000000")
                    c.fill = h_fill or PatternFill("solid", fgColor="FFFFFF")
                c.border = tbl_border
                c.alignment = center
        else:
            for i in range(1, 7):
                c = ws.cell(row=hr, column=i)
                c.border = tbl_border

        r = hr + 1
        for part in q.parts:
            has_unit = part.qty > 0 or part.unit_price < 0
            has_amount = part.qty > 0 or part.amount < 0
            unit_val = _maybe_price(part.unit_price) if has_unit else None
            amt_val = _maybe_price(part.amount) if has_amount else None
            values = [
                (1, part.no, center, None),
                (2, part.category, fit_center, None),  # 구분은 짧은 고정 문구라 줄바꿈 대신 축소(행 높이 고정)
                (3, part.name, left, None),
                (4, part.qty if part.qty > 0 else None, center, None),
                (5, unit_val, right, "#,##0"),
                (6, amt_val, right, "#,##0"),
            ]
            for col, val, align, num_fmt in values:
                c = ws.cell(row=r, column=col, value=val)
                _set_cell(c, font=fnt, border=row_border, alignment=align, number_format=num_fmt)
            _part_link(ws.cell(row=r, column=3), part)
            r += 1

        next_no = len(q.parts) + 1
        for blank_i in range(_pad_count(len(q.parts), USER_BLANK_ROWS)):
            for col in range(1, 7):
                c = ws.cell(row=r, column=col, value=next_no + blank_i if col == 1 else None)
                align = center if col in (1, 2, 4) else (left if col == 3 else right)
                num_fmt = "#,##0" if col in (5, 6) else None
                _set_cell(c, font=fnt, border=row_border, alignment=align, number_format=num_fmt)
            r += 1

        ws.merge_cells(f"A{r}:E{r}")
        ws[f"A{r}"] = "합계 (VAT 포함)"
        ws[f"F{r}"] = q.total
        if t_fill:
            ws[f"A{r}"].fill = t_fill
            ws[f"F{r}"].fill = t_fill
        _set_cell(ws[f"A{r}"], font=bold_fnt, alignment=center)
        _set_cell(ws[f"F{r}"], font=bold_fnt, border=tbl_border, alignment=right, number_format="#,##0")
        _border_range(ws, f"A{r}:E{r}", tbl_border)  # 병합 칸 전체에 테두리(아래 선이 A 칸에서 끊기지 않게)

        r += 2
        ws.merge_cells(f"A{r}:F{r}")
        ws[f"A{r}"] = QUOTE_DISCLAIMER
        _set_cell(ws[f"A{r}"], font=disclaimer_font, alignment=left)

        r += 1
        ws.merge_cells(f"A{r}:F{r}")
        # Apple 견적은 공식몰 판매가다 (price_source: apple_official · apple_official_snapshot · apple_cto)
        is_apple = str(q.price_source or "").startswith("apple") or "apple.com" in str(q.url or "")
        ws[f"A{r}"] = (
            "※ Apple 공식몰 판매가 기준 (VAT 포함)" if is_apple else "※ 컴퓨존 실시간 판매가 기준 (VAT 포함)"
        )
        _set_cell(ws[f"A{r}"], font=normal, alignment=left)

        r += 1
        ws.merge_cells(f"A{r}:F{r}")
        ws[f"A{r}"] = q.url
        _set_cell(ws[f"A{r}"], font=normal, alignment=left)

        # 표 영역(hr 부터)만 손댄다. 2행부터 일괄 지정하면 상단 정보 영역까지 덮어써서
        # 보내는쪽/받는쪽 칸의 위아래 여백이 과하게 벌어진다.
        for rn in range(hr, r + 1):
            ws.row_dimensions[rn].height = TABLE_ROW_HEIGHT
        return r

                    # ---------------- 상세 견적 시트 (5종 디자인 폼 - 완전 차별화된 레이아웃) ----------------
    for q in result.quotes:
        
        # Helper variables
        date_str = quote_date
        cust_name = info["customer_name"]
        cust_mgr = info["customer_manager"]
        cust_phone = format_phone(info.get("customer_phone"))
        cust_email = (info.get("customer_email") or "").strip()
        # 견적처 연락처 칸은 행을 늘리지 않고 '전화 / 이메일' 로 한 칸에 넣는다(칸은 shrink_to_fit 이라 줄바꿈 없음).
        cust_contact = " / ".join(x for x in (cust_phone, cust_email) if x)
        # 한 줄에 '상호 (담당자)' 로 붙여 쓰는 곳(폼3 · 4 · 5 · 7 · 8)용: 담당자가 상호와 같으면 빈칸
        cust_mgr_x = distinct_manager(cust_mgr, cust_name)
        # 영문 요약형 폼(3·4·5)의 'To:' 한 줄용: 담당자 / 전화 / 이메일
        cust_line = " / ".join(x for x in (cust_mgr_x, cust_phone, cust_email) if x)
        sup_addr = (info.get("supplier_address") or "").strip()
        sup_biz_no = (info.get("supplier_business_number") or "").strip()
        sup_name = info["supplier_name"]
        sup_mgr = info["supplier_manager"]
        sup_mgr_x = distinct_manager(sup_mgr, sup_name)
        sup_phone = format_phone(info["supplier_phone"])
        sup_email = (info.get("supplier_email") or "").strip()

        # =====================================================================
        # [폼 1] 표준 B2B 양식 (Standard Classic) - 기존에 가장 익숙한 형태
        # =====================================================================
        ws1 = _new_detail_sheet(f"{_sheet_name(q)[:24]} 폼1(표준)")
        for letter, width in FORM3_COL_WIDTHS.items():
            ws1.column_dimensions[letter].width = width
            
        ws1["A1"] = f"견   적   서{('  ·  ' + quote_kind_label) if quote_kind_label else ''}"
        ws1.merge_cells("A1:F1")
        ws1.row_dimensions[1].height = TITLE_ROW_HEIGHT
        ws1["A1"].font = Font(name=FONT_NAME, size=24, bold=True, color="1F4E79")
        ws1["A1"].alignment = center
        
        c_fill = PatternFill("solid", fgColor="E7E6E6")
        # 좌우 모두 4행으로 맞추고, 값은 줄바꿈 없이 칸에 맞춰 축소해 행 높이를 고정한다.
        for rn, lk, lv, rk, rv in [
            (3, "견 적 처", cust_name, "공 급 자", sup_name),
            (4, "담 당 자", cust_mgr, "담 당 자", sup_mgr),
            (5, "연 락 처", cust_contact, "연 락 처", sup_phone),
            (6, "견 적 일", date_str, "이 메 일", sup_email),
        ]:
            ws1[f"A{rn}"] = lk
            ws1[f"B{rn}"] = lv
            ws1[f"E{rn}"] = rk
            ws1[f"F{rn}"] = rv
            ws1.merge_cells(f"B{rn}:C{rn}")
            ws1.row_dimensions[rn].height = INFO_ROW_HEIGHT
            for col in ("A", "E"):
                ws1[f"{col}{rn}"].fill = c_fill
                _set_cell(ws1[f"{col}{rn}"], font=bold, border=border, alignment=center)
            # 값은 좌우 모두 왼쪽 정렬로 통일한다(한쪽만 가운데면 행마다 글자 위치가 어긋난다).
            for col in ("B", "C", "F"):
                _set_cell(ws1[f"{col}{rn}"], font=normal, border=border, alignment=fit)
        _link_cell(ws1["F3"], q.url, font=link_font)  # 공급자 상호 → 제품 페이지

        ws1["A7"] = "합계금액 (부가세포함)"
        ws1["D7"] = q.total
        ws1.merge_cells("A7:C7")
        ws1.merge_cells("D7:F7")
        for ref in ("A7", "D7"):
            ws1[ref].fill = PatternFill("solid", fgColor="FFF2CC")
        _set_cell(ws1["A7"], font=Font(name=FONT_NAME, size=12, bold=True), alignment=center)
        _set_cell(ws1["D7"], font=Font(name=FONT_NAME, size=14, bold=True), alignment=right, number_format="#,##0")
        _border_range(ws1, "A7:C7", border)
        _border_range(ws1, "D7:F7", border)

        ws1.row_dimensions[7].height = TOTAL_ROW_HEIGHT

        _write_validity_note(ws1, 8)  # 표 헤더(10행) 직전 빈 행
        
        _write_parts_table(ws1, q, hr=10, custom_header_fill=PatternFill("solid", fgColor="1F4E79"))

        # =====================================================================
        # [폼 2] 모던 인보이스형 (Modern Invoice) - 송장 스타일, 깔끔한 레이아웃
        # =====================================================================
        ws2 = _new_detail_sheet(f"{_sheet_name(q)[:23]} 폼2(인보이스)")
        for letter, width in FORM2_COL_WIDTHS.items():
            ws2.column_dimensions[letter].width = width
            
        ws2["A1"] = "INVOICE"
        ws2.merge_cells("A1:C2")
        ws2["A1"].font = Font(name="Arial", size=28, bold=True, color="333333")
        ws2["A1"].alignment = Alignment(horizontal="left", vertical="top")
        
        ws2["D1"] = sup_name
        ws2.merge_cells("D1:F1")
        _set_cell(ws2["D1"], font=Font(name=FONT_NAME, size=14, bold=True), alignment=right)
        _link_cell(ws2["D1"], q.url, font=Font(name=FONT_NAME, size=14, bold=True, color=LINK_RGB, underline="single"))
        ws2["D2"] = f"Tel: {sup_phone} / 담당: {sup_mgr}"
        ws2.merge_cells("D2:F2")
        _set_cell(ws2["D2"], font=normal, alignment=right)
        if sup_email:
            ws2["D3"] = f"E-mail: {sup_email}"
            ws2.merge_cells("D3:F3")
            _set_cell(ws2["D3"], font=normal, alignment=right)

        ws2["A3"] = "BILL TO:"
        ws2.merge_cells("A3:C3")
        _set_cell(ws2["A3"], font=bold, alignment=left)
        ws2["A4"] = cust_name
        ws2["A5"] = (
            f"Attn: {cust_mgr}"
            + (f" / Tel: {cust_phone}" if cust_phone else "")
            + (f" / E-mail: {cust_email}" if cust_email else "")
        )
        ws2["E4"] = "DATE:"
        ws2["F4"] = date_str
        ws2.merge_cells("A4:C4")
        ws2.merge_cells("A5:C5")
        _set_cell(ws2["A4"], font=Font(name=FONT_NAME, size=11, bold=True), alignment=fit)
        _set_cell(ws2["A5"], font=normal, alignment=fit)
        
        _write_validity_note(ws2, 6)  # 표 헤더(7행) 직전 빈 행

        # Invoice Table
        r = 7
        headers = ["No", "ITEM", "DESCRIPTION", "QTY", "RATE", "AMOUNT"]
        inv_head_fill = PatternFill("solid", fgColor="2C3E50")
        for i, h in enumerate(headers, 1):
            c = ws2.cell(row=r, column=i, value=h)
            _set_cell(c, font=Font(name="Arial", size=10, bold=True, color="FFFFFF"), alignment=center)
            c.fill = inv_head_fill
            
        r += 1
        sub_total = 0
        inv_border = Border(bottom=Side(style="thin", color="DDDDDD"))
        for i, p in enumerate(q.parts, 1):
            ws2.cell(row=r, column=1, value=i).border = inv_border
            ws2.cell(row=r, column=2, value=p.category).border = inv_border
            ws2.cell(row=r, column=3, value=p.name).border = inv_border
            _part_link(ws2.cell(row=r, column=3), p)
            ws2.cell(row=r, column=4, value=p.qty).border = inv_border
            ws2.cell(row=r, column=5, value=_maybe_price(p.unit_price)).border = inv_border
            ws2.cell(row=r, column=6, value=_maybe_price(p.amount)).border = inv_border
            
            _set_cell(ws2.cell(row=r, column=1), font=normal, alignment=center)
            _set_cell(ws2.cell(row=r, column=2), font=normal, alignment=fit_center)
            _set_cell(ws2.cell(row=r, column=3), font=normal, alignment=left)
            _set_cell(ws2.cell(row=r, column=4), font=normal, alignment=center)
            _set_cell(ws2.cell(row=r, column=5), font=normal, alignment=right, number_format="#,##0")
            _set_cell(ws2.cell(row=r, column=6), font=normal, alignment=right, number_format="#,##0")
            sub_total += p.amount
            r += 1
        for _ in range(_pad_count(len(q.parts))):
            for cc in range(1, 7):
                ws2.cell(row=r, column=cc).border = inv_border
            r += 1

        r += 1
        ws2.merge_cells(f"D{r}:E{r}")
        ws2[f"D{r}"] = "SUBTOTAL"
        ws2[f"F{r}"] = q.total if hide_unit_prices else sub_total
        _set_cell(ws2[f"D{r}"], font=bold, alignment=right)
        _set_cell(ws2[f"F{r}"], font=normal, alignment=right, number_format="#,##0")
        
        r += 1
        ws2.merge_cells(f"D{r}:E{r}")
        ws2[f"D{r}"] = "TAX (VAT)"
        ws2[f"F{r}"] = "Included"
        _set_cell(ws2[f"D{r}"], font=bold, alignment=right)
        _set_cell(ws2[f"F{r}"], font=normal, alignment=right)
        
        r += 1
        ws2.merge_cells(f"D{r}:E{r}")
        ws2[f"D{r}"] = "TOTAL DUE"
        ws2[f"F{r}"] = q.total
        _set_cell(ws2[f"D{r}"], font=Font(name="Arial", size=12, bold=True, color="2C3E50"), alignment=right)
        _set_cell(ws2[f"F{r}"], font=Font(name="Arial", size=14, bold=True, color="2C3E50"), alignment=right, number_format="#,##0")
        
        ws2.merge_cells(f"A{r+2}:F{r+2}")
        ws2[f"A{r+2}"] = "Thank you for your business!"
        _set_cell(ws2[f"A{r+2}"], font=Font(name="Arial", size=10, italic=True), alignment=center)

        # =====================================================================
        # [폼 3] 요약 보고서형 (Executive Summary) - 심플하고 가독성 극대화
        # =====================================================================
        ws3 = _new_detail_sheet(f"{_sheet_name(q)[:23]} 폼3(보고서)")
        for letter, width in FORM_REPORT_COL_WIDTHS.items():
            ws3.column_dimensions[letter].width = width
            
        ws3["A1"] = "PROJECT QUOTATION"
        ws3.merge_cells("A1:F1")
        ws3["A1"].font = Font(name="Malgun Gothic", size=20, bold=True, color="E67E22")
        ws3["A1"].alignment = left
        
        ws3["A3"] = f"To: {cust_name}" + (f" ({cust_line})" if cust_line else "")
        ws3.merge_cells("A3:C3")
        _set_cell(ws3["A3"], font=bold, alignment=fit)
        
        sup_line3 = " / ".join(x for x in (sup_mgr_x, sup_phone) if x)
        ws3["A4"] = _name_link_text("From: ", sup_name, f" ({sup_line3})" if sup_line3 else "", q.url)
        ws3.merge_cells("A4:C4")
        _set_cell(ws3["A4"], font=normal, alignment=fit)
        _link_cell(ws3["A4"], q.url)
        if sup_email:
            ws3["A5"] = f"E-mail: {sup_email}"
            ws3.merge_cells("A5:C5")
            _set_cell(ws3["A5"], font=normal, alignment=fit)

        ws3["D3"] = "TOTAL ESTIMATE"
        ws3.merge_cells("D3:F3")
        _set_cell(ws3["D3"], font=Font(name=FONT_NAME, size=10, color="666666"), alignment=right)
        
        ws3["D4"] = q.total
        ws3.merge_cells("D4:F5")
        _set_cell(ws3["D4"], font=Font(name=FONT_NAME, size=22, bold=True, color="E67E22"), alignment=right, number_format="₩ #,##0")

        # 요약 정보 박스. 병합을 모두 끝낸 뒤 그려야 오른쪽·아래 선이 남는다(_draw_box 설명 참고).
        _draw_box(ws3, 3, 1, 5, 6, outer=Side(style="medium", color="E67E22"), inner=Side(style="thin", color="FFFFFF"))
        for rr in range(3, 6):
            for cc in range(1, 7):
                ws3.cell(row=rr, column=cc).fill = PatternFill("solid", fgColor="FDF2E9")

        _write_validity_note(ws3, 6)  # 표 헤더(7행) 직전 빈 행

        r = 7
        ws3["A7"] = "Description"
        ws3["C7"] = "Qty"
        ws3["D7"] = "Unit Price"
        ws3["E7"] = "Amount"
        ws3.merge_cells("A7:B7")
        ws3.merge_cells("E7:F7")
        
        th_font = Font(name=FONT_NAME, size=11, bold=True, color="FFFFFF")
        th_fill = PatternFill("solid", fgColor="D35400")
        for c in range(1, 7):
            cell = ws3.cell(row=r, column=c)
            cell.font = th_font
            cell.fill = th_fill
            cell.alignment = center
            
        r += 1
        row_line = Border(bottom=Side(style="thin", color="F0C9A8"))
        for p in q.parts:
            ws3.merge_cells(f"A{r}:B{r}")
            ws3.merge_cells(f"E{r}:F{r}")
            ws3[f"A{r}"] = f"[{p.category}] {p.name}"
            _part_link(ws3[f"A{r}"], p)
            ws3[f"C{r}"] = p.qty
            ws3[f"D{r}"] = _maybe_price(p.unit_price)
            ws3[f"E{r}"] = _maybe_price(p.amount)
            _set_cell(ws3[f"A{r}"], font=normal, alignment=left)
            _set_cell(ws3[f"C{r}"], font=normal, alignment=center)
            _set_cell(ws3[f"D{r}"], font=normal, alignment=right, number_format="#,##0")
            _set_cell(ws3[f"E{r}"], font=bold, alignment=right, number_format="#,##0")
            for cc in range(1, 7):
                ws3.cell(row=r, column=cc).border = row_line
            r += 1
        for _ in range(_pad_count(len(q.parts))):
            ws3.merge_cells(f"A{r}:B{r}")
            ws3.merge_cells(f"E{r}:F{r}")
            for cc in range(1, 7):
                ws3.cell(row=r, column=cc).border = row_line
            r += 1

        ws3.merge_cells(f"A{r+1}:F{r+1}")
        ws3[f"A{r+1}"] = QUOTE_DISCLAIMER
        _set_cell(ws3[f"A{r+1}"], font=Font(name=FONT_NAME, size=9, color="888888"), alignment=left)

        # =====================================================================
        # [폼 4] 기술 명세서형 (Technical Spec) - 부품과 상세규격을 나누어 표시
        # =====================================================================
        ws4 = _new_detail_sheet(f"{_sheet_name(q)[:22]} 폼4(명세서)")
        for letter, width in FORM4_COL_WIDTHS.items():
            ws4.column_dimensions[letter].width = width
            
        ws4["A1"] = "기술 명세 및 견적서 (Technical Proposal)"
        ws4.merge_cells("A1:F1")
        ws4["A1"].font = Font(name=FONT_NAME, size=20, bold=True, color="27AE60")
        ws4["A1"].alignment = center
        
        ws4["A3"] = f"Date: {date_str}  |  Ref: {q.product_no}"
        ws4.merge_cells("A3:F3")
        _set_cell(ws4["A3"], font=normal, alignment=right)
        
        ws4["A4"] = (f" 수신 (To) : {cust_name}" + (f" - {cust_mgr_x}" if cust_mgr_x else "") + " 귀하"
                     + (f" ({cust_contact})" if cust_contact else ""))
        ws4["A5"] = _name_link_text(
            " 발신 (From): ",
            sup_name,
            (f" - {sup_mgr_x}" if sup_mgr_x else "") + f" ({sup_phone}" + (f" / {sup_email}" if sup_email else "") + ")",
            q.url,
        )
        ws4.merge_cells("A4:C4")
        ws4.merge_cells("A5:C5")
        _set_cell(ws4["A4"], font=bold, alignment=fit)
        _set_cell(ws4["A5"], font=normal, alignment=fit)
        _link_cell(ws4["A5"], q.url)
        ws4.row_dimensions[4].height = INFO_ROW_HEIGHT
        ws4.row_dimensions[5].height = INFO_ROW_HEIGHT
        
        # 라벨과 금액을 한 셀에 넣으면 16pt 에서 두 줄로 접힌다. 폼3 처럼 위아래로 나눈다.
        ws4["D4"] = "총 견적금액"
        ws4.merge_cells("D4:F4")
        _set_cell(
            ws4["D4"],
            font=Font(name=FONT_NAME, size=10, bold=True, color="666666"),
            alignment=center,
        )

        ws4["D5"] = q.total
        ws4.merge_cells("D5:F5")
        _set_cell(
            ws4["D5"],
            font=Font(name=FONT_NAME, size=16, bold=True, color="27AE60"),
            alignment=center,
            number_format='#,##0" 원"',
        )
        # 수신/발신 박스. 병합을 모두 끝낸 뒤 그려야 오른쪽 선이 굵은 초록으로 남는다(_draw_box 설명 참고).
        _draw_box(ws4, 4, 1, 5, 6, outer=Side(style="medium", color="27AE60"))

        _write_validity_note(ws4, 6)  # 표 헤더(7행) 직전 빈 행

        r = 7
        t4_fill = PatternFill("solid", fgColor="27AE60")
        for i, h in enumerate(["No", "Component", "Specification", "Q'ty", "Unit", "Total"], 1):
            c = ws4.cell(row=r, column=i, value=h)
            _set_cell(c, font=Font(name=FONT_NAME, size=10, bold=True, color="FFFFFF"), alignment=center, border=border)
            c.fill = t4_fill
            
        r += 1
        dash_border = Border(bottom=Side(style="dashed", color="999999"))
        for i, p in enumerate(q.parts, 1):
            ws4.cell(row=r, column=1, value=i).border = dash_border
            ws4.cell(row=r, column=2, value=p.category).border = dash_border
            ws4.cell(row=r, column=3, value=p.name).border = dash_border
            _part_link(ws4.cell(row=r, column=3), p)
            ws4.cell(row=r, column=4, value=p.qty).border = dash_border
            ws4.cell(row=r, column=5, value=_maybe_price(p.unit_price)).border = dash_border
            ws4.cell(row=r, column=6, value=_maybe_price(p.amount)).border = dash_border
            
            _set_cell(ws4.cell(row=r, column=1), font=normal, alignment=center)
            _set_cell(ws4.cell(row=r, column=2), font=bold, alignment=fit_center)
            _set_cell(ws4.cell(row=r, column=3), font=normal, alignment=left)
            _set_cell(ws4.cell(row=r, column=4), font=normal, alignment=center)
            _set_cell(ws4.cell(row=r, column=5), font=normal, alignment=right, number_format="#,##0")
            _set_cell(ws4.cell(row=r, column=6), font=bold, alignment=right, number_format="#,##0")
            r += 1
        for _ in range(_pad_count(len(q.parts))):
            for cc in range(1, 7):
                ws4.cell(row=r, column=cc).border = dash_border
            r += 1

        # =====================================================================
        # [폼 5] 퀵 리테일 영수증형 (Quick Receipt) - 매우 심플, 테두리 최소화
        # =====================================================================
        ws5 = _new_detail_sheet(f"{_sheet_name(q)[:24]} 폼5(리테일)")
        for letter, width in FORM5_COL_WIDTHS.items():
            ws5.column_dimensions[letter].width = width
            
        ws5["A1"] = "견 적 (ESTIMATE)"
        ws5.merge_cells("A1:F2")
        ws5["A1"].font = Font(name=FONT_NAME, size=22, bold=True, color="34495E")
        ws5["A1"].alignment = center
        
        ws5["A4"] = f"To: {cust_name}" + (f" ({cust_line})" if cust_line else "")
        ws5.merge_cells("A4:C4")
        _set_cell(ws5["A4"], font=bold, alignment=fit)
        
        ws5["E4"] = f"Date: {date_str}"
        ws5.merge_cells("E4:F4")
        _set_cell(ws5["E4"], font=normal, alignment=right)
        
        _write_validity_note(ws5, 5)  # 표 헤더(6행) 직전 빈 행

        thick_bot = Border(bottom=Side(style="thick", color="34495E"))
        ws5["A6"] = "Item Description"
        ws5.merge_cells("A6:C6")
        ws5.cell(row=6, column=1).border = thick_bot
        ws5.cell(row=6, column=2).border = thick_bot
        ws5.cell(row=6, column=3).border = thick_bot
        
        ws5["D6"] = "Qty"
        ws5.merge_cells("D6:E6")
        ws5.cell(row=6, column=4).border = thick_bot
        ws5.cell(row=6, column=5).border = thick_bot
        
        ws5["F6"] = "Amount"
        ws5.cell(row=6, column=6).border = thick_bot
        
        _set_cell(ws5["A6"], font=bold, alignment=left)
        _set_cell(ws5["D6"], font=bold, alignment=center)
        _set_cell(ws5["F6"], font=bold, alignment=right)
        
        r = 7
        thin_bot = Border(bottom=Side(style="hair", color="CCCCCC"))
        for p in q.parts:
            ws5.merge_cells(f"A{r}:C{r}")
            ws5[f"A{r}"] = f"[{p.category}] {p.name}"
            _part_link(ws5[f"A{r}"], p)
            ws5.merge_cells(f"D{r}:E{r}")
            ws5[f"D{r}"] = p.qty
            ws5[f"F{r}"] = _maybe_price(p.amount)
            
            for c in range(1, 7):
                ws5.cell(row=r, column=c).border = thin_bot
                
            _set_cell(ws5[f"A{r}"], font=normal, alignment=left)
            _set_cell(ws5[f"D{r}"], font=normal, alignment=center)
            _set_cell(ws5[f"F{r}"], font=normal, alignment=right, number_format="#,##0")
            r += 1
        for _ in range(_pad_count(len(q.parts))):
            ws5.merge_cells(f"A{r}:C{r}")
            ws5.merge_cells(f"D{r}:E{r}")
            for c in range(1, 7):
                ws5.cell(row=r, column=c).border = thin_bot
            r += 1

        r += 1
        ws5.merge_cells(f"D{r}:E{r}")
        ws5[f"D{r}"] = "TOTAL"
        ws5[f"F{r}"] = q.total
        _set_cell(ws5[f"D{r}"], font=Font(name=FONT_NAME, size=14, bold=True), alignment=right)
        _set_cell(ws5[f"F{r}"], font=Font(name=FONT_NAME, size=14, bold=True, color="000080"), alignment=right, number_format="#,##0")
        
        r += 2
        ws5.merge_cells(f"A{r}:F{r}")
        ws5[f"A{r}"] = _name_link_text(
            "",
            sup_name,
            (f" / 담당: {sup_mgr_x}" if sup_mgr_x else "") + f" / Tel: {sup_phone}" + (f" / E-mail: {sup_email}" if sup_email else ""),
            q.url,
        )
        _set_cell(ws5[f"A{r}"], font=normal, alignment=center)
        _link_cell(ws5[f"A{r}"], q.url)

        # =====================================================================
        # [폼 6] 조립PC 실무형 (Custom Built PC) - 조립컴퓨터_견적서_양식
        # =====================================================================
        ws6 = _new_detail_sheet(f"{_sheet_name(q)[:23]} 폼6(조립PC)")
        for letter, width in FORM6_COL_WIDTHS.items():
            ws6.column_dimensions[letter].width = width

        # A1:G1 타이틀
        ws6["A1"] = "조 립   컴 퓨 터   견 적 서"
        ws6.merge_cells("A1:G1")
        ws6.row_dimensions[1].height = 32.0
        ws6["A1"].fill = PatternFill("solid", fgColor="1F4E79")
        _set_cell(ws6["A1"], font=Font(name=FONT_NAME, size=16, bold=True, color="FFFFFF"), alignment=center)

        # 1. 견적 개요 및 판매자 정보
        ws6["A2"] = "1. 견적 개요 및 판매자 정보"
        ws6.merge_cells("A2:G2")
        ws6.row_dimensions[2].height = 22.0
        ws6["A2"].fill = PatternFill("solid", fgColor="D9E1F2")
        _set_cell(ws6["A2"], font=Font(name=FONT_NAME, size=11, bold=True), alignment=left)

        info_header_fill = PatternFill("solid", fgColor="F2F2F2")

        # 좌(고객) · 우(판매자) 모두 5행. 값은 줄바꿈 없이 칸에 맞춰 축소해 행 높이를 고정한다.
        info6 = [
            ("견적 일자", date_str, "상 호 명", sup_name),
            ("고 객 명", cust_name, "대 표 자", sup_mgr),
            ("담 당 자", cust_mgr, "연 락 처", sup_phone),
            ("연 락 처", cust_contact, "이 메 일", sup_email),
            ("용    도", "□ 게이밍   □ 사무/인터넷   □ 영상편집", "매장주소", sup_addr),
        ]
        for rn, (lk, lv, rk, rv) in enumerate(info6, 3):
            ws6[f"A{rn}"] = lk
            ws6[f"B{rn}"] = lv
            ws6.merge_cells(f"B{rn}:C{rn}")
            ws6[f"D{rn}"] = rk
            ws6[f"E{rn}"] = rv
            ws6.merge_cells(f"E{rn}:G{rn}")
            ws6.row_dimensions[rn].height = INFO_ROW_HEIGHT
            for col in range(1, 8):
                c = ws6.cell(row=rn, column=col)
                c.border = border
                if col in (1, 4):
                    c.fill = info_header_fill
                    _set_cell(c, font=bold, alignment=fit_center)
                else:
                    _set_cell(c, font=normal, alignment=fit)
        _link_cell(ws6["E3"], q.url, font=link_font)  # 상호명 → 제품 페이지

        # 2. 조립 부품 세부 견적 내역
        ws6["A8"] = "2. 조립 부품 세부 견적 내역"
        ws6.merge_cells("A8:G8")
        ws6.row_dimensions[8].height = 22.0
        ws6["A8"].fill = PatternFill("solid", fgColor="D9E1F2")
        _set_cell(ws6["A8"], font=Font(name=FONT_NAME, size=11, bold=True), alignment=left)

        headers6 = ["부품 구분", "제조사 / 제품명 (상세 스펙)", "수량", "단가 (원)", "금액 (원)", "무상A/S", "비고"]
        ws6.row_dimensions[9].height = 22.0
        for i, h in enumerate(headers6, 1):
            c = ws6.cell(row=9, column=i, value=h)
            c.fill = info_header_fill
            _set_cell(c, font=bold, border=border, alignment=center)

        r6 = 10
        for p in q.parts:
            as_text = _as_warranty_period(p.category)
            remark_text = _spec_remark(p.category, p.name)
            ws6.cell(row=r6, column=1, value=p.category)
            ws6.cell(row=r6, column=2, value=p.name)
            _part_link(ws6.cell(row=r6, column=2), p)
            ws6.cell(row=r6, column=3, value=p.qty if p.qty > 0 else 1)
            ws6.cell(row=r6, column=4, value=_maybe_price(p.unit_price))
            ws6.cell(row=r6, column=5, value=_maybe_price(p.amount))
            ws6.cell(row=r6, column=6, value=as_text)
            ws6.cell(row=r6, column=7, value=remark_text)

            _set_cell(ws6.cell(row=r6, column=1), font=normal, border=border, alignment=fit_center)
            _set_cell(ws6.cell(row=r6, column=2), font=normal, border=border, alignment=left)
            _set_cell(ws6.cell(row=r6, column=3), font=normal, border=border, alignment=center)
            _set_cell(ws6.cell(row=r6, column=4), font=normal, border=border, alignment=right, number_format="#,##0")
            _set_cell(ws6.cell(row=r6, column=5), font=normal, border=border, alignment=right, number_format="#,##0")
            _set_cell(ws6.cell(row=r6, column=6), font=normal, border=border, alignment=center)
            _set_cell(ws6.cell(row=r6, column=7), font=normal, border=border, alignment=center)
            ws6.row_dimensions[r6].height = 20.0
            r6 += 1

        # 사용자 빈 행 추가 (직접 만든 견적은 최소 행 수까지)
        for _ in range(_pad_count(len(q.parts), USER_BLANK_ROWS)):
            for col in range(1, 8):
                c = ws6.cell(row=r6, column=col)
                _set_cell(c, font=normal, border=border, alignment=center)
            ws6.row_dimensions[r6].height = 20.0
            r6 += 1

        # 합계 행
        ws6.merge_cells(f"A{r6}:D{r6}")
        ws6[f"A{r6}"] = "합 계 금 액 (VAT 포함)"
        ws6.merge_cells(f"E{r6}:G{r6}")
        ws6[f"E{r6}"] = q.total
        ws6.row_dimensions[r6].height = 24.0
        for col in range(1, 8):
            c = ws6.cell(row=r6, column=col)
            c.fill = PatternFill("solid", fgColor="FFF2CC")
            c.border = border
        _set_cell(ws6[f"A{r6}"], font=Font(name=FONT_NAME, size=11, bold=True), alignment=center)
        _set_cell(ws6[f"E{r6}"], font=Font(name=FONT_NAME, size=12, bold=True), alignment=right, number_format="₩ #,##0")
        r6 += 1

        # 3. 유의사항 및 안내사항
        ws6[f"A{r6}"] = "3. 유의사항 및 안내사항"
        ws6.merge_cells(f"A{r6}:G{r6}")
        ws6.row_dimensions[r6].height = 22.0
        ws6[f"A{r6}"].fill = PatternFill("solid", fgColor="D9E1F2")
        _set_cell(ws6[f"A{r6}"], font=Font(name=FONT_NAME, size=11, bold=True), alignment=left)
        r6 += 1

        notices6 = [
            "1) 본 견적서는 발행일로부터 3일간 유효하며, 부품 시장 시세 변동에 따라 단가가 변경될 수 있습니다.",
            "2) 모든 부품은 100% 정품/새제품만 사용하며, 조립 완료 후 남은 정품 박스 및 구성품은 모두 함께 제공해 드립니다.",
            "3) 무상 A/S 기간은 부품 제조사/수입사 기준이며, 매장 자체 초기불량 보증 기간은 구매일로부터 14일입니다.",
            "4) 결제 방식: 현금영수증 및 세금계산서 발행 가능 (계좌입금 / 카드결제 동일)",
        ]
        for note in notices6:
            ws6[f"A{r6}"] = note
            ws6.merge_cells(f"A{r6}:G{r6}")
            _set_cell(ws6[f"A{r6}"], font=Font(name=FONT_NAME, size=9), alignment=left)
            ws6.row_dimensions[r6].height = 18.0
            r6 += 1

        # =====================================================================
        # [폼 7] 데스크탑 상세 스펙형 (Desktop Spec Proposal) - 기본 견적서_데스크탑1
        # =====================================================================
        ws7 = _new_detail_sheet(f"{_sheet_name(q)[:22]} 폼7(데스크탑)")
        for letter, width in FORM7_COL_WIDTHS.items():
            ws7.column_dimensions[letter].width = width

        ws7["A1"] = "견     적     서"
        ws7.merge_cells("A1:F1")
        ws7.row_dimensions[1].height = 28.0
        _set_cell(ws7["A1"], font=Font(name=FONT_NAME, size=20, bold=True, color="1F4E79"), alignment=center)

        ws7["A2"] = "Estimate  |  Philippians 4:13  I can do all this through him who gives me strength."
        ws7.merge_cells("A2:F2")
        ws7.row_dimensions[2].height = 16.0
        _set_cell(ws7["A2"], font=Font(name=FONT_NAME, size=9, italic=True, color="555555"), alignment=center)

        # 좌: 수신 정보 / 우: 공급자 박스(5행). 값은 줄바꿈 없이 칸에 맞춰 축소해 행 높이를 고정한다.
        ws7["A4"] = f"견적일 : {date_str}"
        ws7["A5"] = f"수  신 : {cust_name}" + (f" ({cust_mgr_x})" if cust_mgr_x else "")
        ws7["A6"] = f"연락처 : {cust_phone}" if cust_phone else None
        ws7["A7"] = f"이메일 : {cust_email}" if cust_email else None  # 7행은 원래 비어 있던 줄
        ws7["A8"] = "아래와 같이 견적하여 드립니다."
        for rn in (4, 5, 6, 7, 8):
            ws7.merge_cells(f"A{rn}:C{rn}")
        _set_cell(ws7["A4"], font=bold, alignment=fit)
        _set_cell(ws7["A5"], font=Font(name=FONT_NAME, size=11, bold=True), alignment=fit)
        _set_cell(ws7["A6"], font=normal, alignment=fit)
        _set_cell(ws7["A7"], font=normal, alignment=fit)
        _set_cell(ws7["A8"], font=normal, alignment=fit)

        sup_rows7 = [
            ("상    호", _name_link_text("", sup_name, f" (대표: {sup_mgr_x})" if sup_mgr_x else "", q.url)),
            ("등록번호", sup_biz_no),
            ("연 락 처", sup_phone),
            ("이 메 일", sup_email),
            ("주    소", sup_addr),
        ]
        for rn, (lbl, val) in enumerate(sup_rows7, 4):
            ws7[f"D{rn}"] = lbl
            ws7[f"E{rn}"] = val
            ws7.merge_cells(f"E{rn}:F{rn}")
            ws7.row_dimensions[rn].height = INFO_ROW_HEIGHT
            for col in range(4, 7):
                c = ws7.cell(row=rn, column=col)
                c.border = border
                if col == 4:
                    c.fill = PatternFill("solid", fgColor="E7E6E6")
                    _set_cell(c, font=bold, alignment=fit_center)
                else:
                    _set_cell(c, font=normal, alignment=fit)
        _link_cell(ws7["E4"], q.url)  # 상호 → 제품 페이지

        # 메인 요약표
        ws7.row_dimensions[10].height = 22.0
        sum_headers = ["No", "구분/품명", "상세 모델명", "수량", "공급가(원)", "합계(VAT포함)"]
        sum_h_fill = PatternFill("solid", fgColor="61D1C6")
        for i, h in enumerate(sum_headers, 1):
            c = ws7.cell(row=10, column=i, value=h)
            c.fill = sum_h_fill
            _set_cell(c, font=Font(name=FONT_NAME, size=10, bold=True, color="FFFFFF"), border=border, alignment=center)

        supply_price = int(round(q.total / 1.1))
        ws7.row_dimensions[11].height = 24.0
        ws7.cell(row=11, column=1, value=1)
        ws7.cell(row=11, column=2, value=_device_label(q))
        ws7.cell(row=11, column=3, value=q.model or q.tier)
        ws7.cell(row=11, column=4, value=1)
        ws7.cell(row=11, column=5, value=supply_price)
        ws7.cell(row=11, column=6, value=q.total)

        _set_cell(ws7.cell(row=11, column=1), font=normal, border=border, alignment=center)
        _set_cell(ws7.cell(row=11, column=2), font=bold, border=border, alignment=fit_center)
        _set_cell(ws7.cell(row=11, column=3), font=normal, border=border, alignment=left)
        _set_cell(ws7.cell(row=11, column=4), font=normal, border=border, alignment=center)
        _set_cell(ws7.cell(row=11, column=5), font=normal, border=border, alignment=right, number_format="#,##0")
        _set_cell(ws7.cell(row=11, column=6), font=bold, border=border, alignment=right, number_format="#,##0")

        # 합계 행
        # 금액 칸을 E:F 로 넓힌다. F 한 칸(12폭)이면 "₩ 1,190,000" 이 ##### 로 표시된다.
        ws7.merge_cells("A12:D12")
        ws7["A12"] = "합   계 (VAT 포함)"
        ws7.merge_cells("E12:F12")
        ws7["E12"] = q.total
        ws7.row_dimensions[12].height = 24.0
        for col in range(1, 7):
            c = ws7.cell(row=12, column=col)
            c.fill = PatternFill("solid", fgColor="FFF2CC")
            c.border = border
        _set_cell(ws7["A12"], font=Font(name=FONT_NAME, size=11, bold=True), alignment=center)
        _set_cell(ws7["E12"], font=Font(name=FONT_NAME, size=12, bold=True), alignment=right, number_format="₩ #,##0")

        # 조건 안내
        ws7["A13"] = "■ 납품/보증: 발주 후 3~7일 이내 납품 | 모든 신품 하드웨어 1년 무상 보증 (당사 구매 제품 무상 점검 지원)"
        ws7.merge_cells("A13:F13")
        ws7.row_dimensions[13].height = 20.0
        _set_cell(ws7["A13"], font=Font(name=FONT_NAME, size=9, bold=True, color="333333"), alignment=left)

        # 제품 상세 SPEC 표 헤더
        ws7["A15"] = "【 제 품  상 세  S P E C 】"
        ws7.merge_cells("A15:F15")
        ws7.row_dimensions[15].height = 22.0
        ws7["A15"].fill = PatternFill("solid", fgColor="2E75B6")
        _set_cell(ws7["A15"], font=Font(name=FONT_NAME, size=11, bold=True, color="FFFFFF"), alignment=center)

        spec_headers = ["No", "구 분", "부품 및 상세 사양", "수량", "금액", "비고"]
        ws7.row_dimensions[16].height = 20.0
        for i, h in enumerate(spec_headers, 1):
            c = ws7.cell(row=16, column=i, value=h)
            c.fill = PatternFill("solid", fgColor="D9E1F2")
            _set_cell(c, font=bold, border=border, alignment=center)

        r7 = 17
        for i, p in enumerate(q.parts, 1):
            ws7.cell(row=r7, column=1, value=i)
            ws7.cell(row=r7, column=2, value=p.category)
            ws7.cell(row=r7, column=3, value=p.name)
            _part_link(ws7.cell(row=r7, column=3), p)
            ws7.cell(row=r7, column=4, value=p.qty if p.qty > 0 else 1)
            ws7.cell(row=r7, column=5, value=_maybe_price(p.amount))
            ws7.cell(row=r7, column=6, value=_spec_remark(p.category, p.name))

            _set_cell(ws7.cell(row=r7, column=1), font=normal, border=border, alignment=center)
            _set_cell(ws7.cell(row=r7, column=2), font=bold, border=border, alignment=fit_center)
            _set_cell(ws7.cell(row=r7, column=3), font=normal, border=border, alignment=left)
            _set_cell(ws7.cell(row=r7, column=4), font=normal, border=border, alignment=center)
            _set_cell(ws7.cell(row=r7, column=5), font=normal, border=border, alignment=right, number_format="#,##0")
            _set_cell(ws7.cell(row=r7, column=6), font=normal, border=border, alignment=center)
            ws7.row_dimensions[r7].height = 20.0
            r7 += 1
        for blank_i in range(_pad_count(len(q.parts))):
            for col in range(1, 7):
                c = ws7.cell(row=r7, column=col, value=len(q.parts) + blank_i + 1 if col == 1 else None)
                _set_cell(c, font=normal, border=border, alignment=center)
            ws7.row_dimensions[r7].height = 20.0
            r7 += 1

        # 발주확인란
        r7 += 1
        ws7.merge_cells(f"A{r7}:F{r7}")
        ws7[f"A{r7}"] = "※ 제품 발주시 아래 발주확인 란 작성 후 회신 바랍니다."
        _set_cell(ws7[f"A{r7}"], font=Font(name=FONT_NAME, size=9, bold=True), alignment=left)
        r7 += 1

        ws7.merge_cells(f"A{r7}:B{r7}")
        ws7[f"A{r7}"] = "발주 일자 :        년    월    일"
        ws7.merge_cells(f"C{r7}:D{r7}")
        ws7[f"C{r7}"] = f"상호/성명 : {cust_name}"
        ws7.merge_cells(f"E{r7}:F{r7}")
        ws7[f"E{r7}"] = "서명/직인 :             (인)"
        for col in (1, 3, 5):
            _set_cell(ws7.cell(row=r7, column=col), font=normal, alignment=left)
        ws7.row_dimensions[r7].height = 22.0
        r7 += 1

        # 푸터 연락처
        ws7.merge_cells(f"A{r7}:F{r7}")
        ws7[f"A{r7}"] = (
            f"영업담당: {sup_mgr} / Tel: {sup_phone}"
            + (f" / E-mail: {sup_email}" if sup_email else "")
        )
        _set_cell(ws7[f"A{r7}"], font=Font(name=FONT_NAME, size=9, color="666666"), alignment=center)
        ws7.row_dimensions[r7].height = 18.0

        # =====================================================================
        # [폼 8] 클래식 B2B 견적서 (Classic Grid & Business License) - 기본 견적서
        # =====================================================================
        ws8 = _new_detail_sheet(f"{_sheet_name(q)[:22]} 폼8(클래식)")
        for letter, width in FORM8_COL_WIDTHS.items():
            ws8.column_dimensions[letter].width = width

        ws8["A1"] = "견    적    서"
        ws8.merge_cells("A1:F1")
        ws8.row_dimensions[1].height = 32.0
        _set_cell(ws8["A1"], font=Font(name=FONT_NAME, size=22, bold=True, color="1F4E79"), alignment=center)

        # 좌측 고객 정보 & 우측 공급자 세로 표 (Row 3 to 7) — 좌우 모두 5행.
        # 값은 줄바꿈 없이 칸에 맞춰 축소해 글자 수와 무관하게 행 높이를 고정한다.
        cust_rows8 = [
            ("상 호", cust_name),
            ("담 당", f"{cust_mgr} 귀하" if cust_mgr else ""),
            ("연락처", cust_contact),
            ("내 용", q.model or "컴퓨터 견적 외"),
            ("일 자", date_str),
        ]
        sup_rows8 = [
            ("등록번호", sup_biz_no),
            ("상    호", _name_link_text("", sup_name, f" (대표: {sup_mgr_x})" if sup_mgr_x else "", q.url)),
            ("사 업 장", sup_addr),
            ("연 락 처", sup_phone),
            ("이 메 일", sup_email),
        ]
        label_fill8 = PatternFill("solid", fgColor="F2F2F2")
        for rn, ((ck, cv), (sk, sv)) in enumerate(zip(cust_rows8, sup_rows8), 3):
            ws8[f"A{rn}"] = ck
            ws8[f"B{rn}"] = cv
            ws8.merge_cells(f"B{rn}:C{rn}")
            ws8[f"E{rn}"] = sk
            ws8[f"F{rn}"] = sv
            ws8.row_dimensions[rn].height = INFO_ROW_HEIGHT
            for col in (1, 2, 3, 5, 6):
                c = ws8.cell(row=rn, column=col)
                c.border = border
                if col in (1, 5):
                    c.fill = label_fill8
                    _set_cell(c, font=bold, alignment=fit_center)
                else:
                    _set_cell(c, font=normal, alignment=fit)
        _link_cell(ws8["F4"], q.url)  # 상호 → 제품 페이지

        # 우측 공급자 박스 라벨 (D3:D7 병합)
        ws8.merge_cells("D3:D7")
        ws8["D3"] = "공\n급\n자"
        _set_cell(ws8["D3"], font=bold, border=border, alignment=center)
        ws8["D3"].fill = PatternFill("solid", fgColor="E7E6E6")
        for rn in range(3, 8):
            ws8.cell(row=rn, column=4).border = border

        # Row 8: VAT 포함 합계금액 배너
        ws8.merge_cells("A8:C8")
        ws8["A8"] = "합계금액 (VAT 포함)"
        ws8.merge_cells("D8:F8")
        ws8["D8"] = q.total
        ws8.row_dimensions[8].height = 26.0
        for col in range(1, 7):
            c = ws8.cell(row=8, column=col)
            c.border = border
            if col <= 3:
                c.fill = PatternFill("solid", fgColor="E7E6E6")
            else:
                c.fill = PatternFill("solid", fgColor="FFF2CC")
        _set_cell(ws8["A8"], font=Font(name=FONT_NAME, size=11, bold=True), alignment=center)
        _set_cell(ws8["D8"], font=Font(name=FONT_NAME, size=14, bold=True, color="1F4E79"), alignment=right, number_format="₩ #,##0")

        # Row 9: 표 헤더
        headers8 = ["NO", "품  목", "규격 및 상세 사양", "수 량", "단  가", "금  액"]
        ws8.row_dimensions[9].height = 22.0
        for i, h in enumerate(headers8, 1):
            c = ws8.cell(row=9, column=i, value=h)
            c.fill = PatternFill("solid", fgColor="1F4E79")
            _set_cell(c, font=Font(name=FONT_NAME, size=10, bold=True, color="FFFFFF"), border=border, alignment=center)

        r8 = 10
        for i, p in enumerate(q.parts, 1):
            ws8.cell(row=r8, column=1, value=i)
            ws8.cell(row=r8, column=2, value=p.category)
            ws8.cell(row=r8, column=3, value=p.name)
            _part_link(ws8.cell(row=r8, column=3), p)
            ws8.cell(row=r8, column=4, value=p.qty if p.qty > 0 else 1)
            ws8.cell(row=r8, column=5, value=_maybe_price(p.unit_price))
            ws8.cell(row=r8, column=6, value=_maybe_price(p.amount))

            _set_cell(ws8.cell(row=r8, column=1), font=normal, border=border, alignment=center)
            _set_cell(ws8.cell(row=r8, column=2), font=bold, border=border, alignment=fit_center)
            _set_cell(ws8.cell(row=r8, column=3), font=normal, border=border, alignment=left)
            _set_cell(ws8.cell(row=r8, column=4), font=normal, border=border, alignment=center)
            _set_cell(ws8.cell(row=r8, column=5), font=normal, border=border, alignment=right, number_format="#,##0")
            _set_cell(ws8.cell(row=r8, column=6), font=bold, border=border, alignment=right, number_format="#,##0")
            ws8.row_dimensions[r8].height = 20.0
            r8 += 1

        # 최소 12행까지 빈 그리드 행 채우기 (클래식 양식) — 15행이면 부품이 많을 때 두 장으로 넘어간다
        target_grid_rows = max(len(q.parts) + USER_BLANK_ROWS, 12, min_item_rows)
        for blank_idx in range(len(q.parts) + 1, target_grid_rows + 1):
            for col in range(1, 7):
                c = ws8.cell(row=r8, column=col)
                if col == 1:
                    c.value = blank_idx
                _set_cell(c, font=normal, border=border, alignment=center if col in (1, 4) else (left if col in (2, 3) else right))
            ws8.row_dimensions[r8].height = 18.0
            r8 += 1

        # TOTAL 행
        ws8.merge_cells(f"A{r8}:E{r8}")
        ws8[f"A{r8}"] = "TOTAL (부가세 포함)"
        ws8[f"F{r8}"] = q.total
        ws8.row_dimensions[r8].height = 24.0
        for col in range(1, 7):
            c = ws8.cell(row=r8, column=col)
            c.fill = PatternFill("solid", fgColor="FFF2CC")
            c.border = border
        _set_cell(ws8[f"A{r8}"], font=Font(name=FONT_NAME, size=11, bold=True), alignment=center)
        _set_cell(ws8[f"F{r8}"], font=Font(name=FONT_NAME, size=12, bold=True), alignment=right, number_format="₩ #,##0")
        r8 += 1

        # 첨부사항
        ws8.merge_cells(f"A{r8}:F{r8}")
        ws8[f"A{r8}"] = "■ 첨부 및 안내사항"
        _set_cell(ws8[f"A{r8}"], font=bold, alignment=left)
        r8 += 1

        notices8 = [
            "1. 납품일자 : 기간 협의                         | 2. 유효기간 : 견적일로부터 7일",
            "3. 결제조건 : 선결제 (세금계산서 발행)",
        ]
        for note in notices8:
            ws8.merge_cells(f"A{r8}:F{r8}")
            ws8[f"A{r8}"] = note
            _set_cell(ws8[f"A{r8}"], font=Font(name=FONT_NAME, size=9), alignment=left)
            ws8.row_dimensions[r8].height = 18.0
            r8 += 1

    # 서식 선택: 선택한 폼 시트만 남긴다(계좌·행 높이 처리 전에 지워 남은 시트만 손댄다).
    if forms:
        _keep_selected_forms(wb, ws_sum, forms, single_sheet_title)

    # 견적 정보의 입금 계좌를 각 견적서 시트 맨 아래에 붙인다(계좌번호가 있을 때만).
    bank_line = bank_account_line(info)
    if bank_line:
        for ws in wb.worksheets:
            if ws is not ws_sum:
                _write_bank_account(ws, bank_line, border)

    # 모든 내용을 채운 뒤에 행 높이를 맞춘다(열 너비·병합이 확정된 상태여야 한다).
    for ws in wb.worksheets:
        _auto_fit_row_heights(ws)

    # 서식 목록은 행 높이 자동 맞춤 뒤에 넣는다(그림 행 높이를 직접 정하므로).
    if gallery and not forms:
        _add_form_gallery_sheet(wb)

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


# ---------------------------------------------------------------------------
# 샘플 견적 (실제 수집 데이터 아님)
# ---------------------------------------------------------------------------
SAMPLE_PARTS = [
    ("CPU", "AMD 라이젠7 9800X3D (그래니트 릿지)", 1, 650000),
    ("메인보드", "ASUS TUF Gaming B650M-PLUS", 1, 230000),
    ("메모리", "DDR5 32GB (16GB×2) 5600MHz", 1, 150000),
    ("그래픽카드", "RTX 5070 SUPER 12GB", 1, 980000),
    ("SSD", "NVMe M.2 1TB", 1, 130000),
    ("케이스", "미들타워 강화유리 케이스", 1, 80000),
    ("파워", "850W 80PLUS GOLD 풀모듈러", 1, 140000),
    ("쿨러/특수냉각", "360mm 수랭 쿨러", 1, 120000),
    ("조립비", "조립 · 케이블 정리 · 테스트", 1, 30000),
    ("모니터", "LG PC 모니터 27U411A 68cm(27인치)", 1, 180000),
    ("키보드마우스", "무선키보드마우스", 1, 30000),
]


def distinct_manager(manager: str, name: str) -> str:
    """담당자가 상호와 같으면(공백 무시) "" — 한 줄에 '상호 (담당자)' 로 붙여 쓰는 곳에서 같은 이름을 두 번 찍지 않는다.
    폼1 · 폼2 · 폼6 처럼 담당자 칸이 따로 있는 곳은 이 함수를 쓰지 않고 그대로 둔다."""
    m = str(manager or "").strip()
    n = str(name or "").strip()
    return "" if m and m.replace(" ", "") == n.replace(" ", "") else m


def _device_label(q) -> str:
    """폼7 요약표 '구분/품명' 칸. 노트북 금액대로 찾기 · Apple 제품은 기기 종류로, 나머지(조립PC)는 데스크탑."""
    key = str(getattr(q, "tier_key", "") or "").lower()
    if key.startswith("notebook-"):
        return "노트북 컴퓨터"
    if str(getattr(q, "price_source", "") or "").startswith("apple") or "apple.com" in str(getattr(q, "url", "") or ""):
        if key.startswith("macbook"):
            return "노트북 컴퓨터"
        if key.startswith("ipad"):
            return "태블릿"
        if key.startswith("iphone"):
            return "스마트폰"
        if "display" in key:
            return "모니터"
        if key.startswith(("imac", "macmini", "macstudio", "macpro")):
            return "데스크탑 컴퓨터"
        return "Apple 제품"
    return "데스크탑 컴퓨터"


def sample_result() -> TodayQuotesResult:
    """서식 썸네일(tools/make_form_thumbnails.py) · PDF 변환 예열(pdf_export.prewarm)용 샘플 견적 한 건."""
    parts = [
        QuotePart(no=i, category=c, name=n, qty=q, unit_price=p, amount=p * q)
        for i, (c, n, q, p) in enumerate(SAMPLE_PARTS, 1)
    ]
    total = sum(p.amount for p in parts)
    quote = Quote(
        tier="고급형",
        tier_key="sample",
        model="샘플 게이밍 PC (9800X3D / RTX 5070 SUPER)",
        tab_label="고급형",
        description="서식 미리보기용 샘플 견적",
        product_no=0,
        # 공급자 상호에 걸리는 제품 페이지 링크(파란 밑줄)가 썸네일에도 보이도록 샘플 URL 을 넣는다
        url="https://www.compuzone.co.kr/",
        quote_date="2026-01-01",
        parts=parts,
        parts_subtotal=total,
        total=total,
    )
    return TodayQuotesResult(
        quote_date="2026-01-01",
        event_url="",
        event_title="서식 미리보기",
        series="샘플",
        quotes=[quote],
        logic_steps=[],
    )
