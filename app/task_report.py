# -*- coding: utf-8 -*-
"""컴퓨터 작업내역서 관리 및 엑셀 내보내기 모듈"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import uuid
import zipfile
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from app.app_settings import get_setting, set_setting
from app.phone_format import format_phone
from app.quote_info import bank_account_line, load_quote_info

from app.data_paths import TASK_REPORTS_FILE as DATA_FILE  # data/task_reports/task_reports.json
# 작업 내역 기본 행 수. 화면에서 ✕ 로 줄이면 그 행 수(task_rows)를 저장해 화면 · Excel 이 같은 행 수로 나온다.
DEFAULT_TASK_ROWS = 5
MAX_TASK_ROWS = 100


def clean_task_rows(value: Any) -> int:
    """저장할 작업 행 수(1~MAX). 값이 없거나 이상하면(예전 내역서) 기본 5행."""
    try:
        n = int(value or 0)
    except (TypeError, ValueError):
        n = 0
    return min(MAX_TASK_ROWS, n) if n > 0 else DEFAULT_TASK_ROWS

# 서명 그림(캔버스 PNG data URL). 이상한 값이나 너무 큰 값은 버린다.
SIGN_IMG_PREFIX = "data:image/png;base64,"
SIGN_IMG_MAX_CHARS = 600_000
SIGN_IMG_KEYS = ("customer_sign_img", "technician_sign_img")


def clean_sign_image(value: Any) -> str:
    s = str(value or "")
    return s if s.startswith(SIGN_IMG_PREFIX) and len(s) <= SIGN_IMG_MAX_CHARS else ""


def _sign_image_for_excel(data_url: str, max_w: int = 300, max_h: int = 70):
    """서명 PNG 를 Excel 그림으로 만든다. 빈 여백은 잘라 내고 칸 크기에 맞게 줄인다. 실패하면 None."""
    data_url = clean_sign_image(data_url)
    if not data_url:
        return None
    try:
        from openpyxl.drawing.image import Image as XLImage
        from PIL import Image as PILImage

        img = PILImage.open(BytesIO(base64.b64decode(data_url[len(SIGN_IMG_PREFIX):]))).convert("RGBA")
        box = img.getbbox()
        if not box:
            return None
        img = img.crop(box)
        img.thumbnail((max_w, max_h))
        out = BytesIO()
        img.save(out, format="PNG")
        out.seek(0)
        return XLImage(out)
    except Exception:
        return None
BACKUP_DIR_KEY = "task_report_backup_dir"


def load_task_reports() -> list[dict[str, Any]]:
    """저장된 작업내역서 목록을 반환한다."""
    if DATA_FILE.exists():
        try:
            return json.loads(DATA_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return []


def save_all_task_reports(reports: list[dict[str, Any]]) -> None:
    """작업내역서 전체 목록을 파일에 저장한다."""
    DATA_FILE.write_text(
        json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def get_task_report(report_id: str) -> dict[str, Any] | None:
    """특정 ID의 작업내역서를 조회한다."""
    reports = load_task_reports()
    for rep in reports:
        if rep.get("id") == report_id:
            return rep
    return None


def create_task_report(data: dict[str, Any]) -> dict[str, Any]:
    """새 작업내역서를 등록한다."""
    reports = load_task_reports()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    report_id = str(uuid.uuid4())[:8]
    qi = load_quote_info()

    report = {
        "id": report_id,
        "created_at": now_str,
        "updated_at": now_str,
        "company_name": data.get("company_name") or qi.get("supplier_name", "대한민국주식회사"),
        "company_address": data.get("company_address") or qi.get("supplier_address", "서울시"),
        "company_phone": format_phone(data.get("company_phone") or qi.get("supplier_phone", "010-1234-5678")),
        "business_number": data.get("business_number") or qi.get("supplier_business_number", ""),
        "doc_no": data.get("doc_no") or f"TR-{datetime.now().strftime('%Y%m%d')}-{report_id[:4].upper()}",
        "receipt_date": data.get("receipt_date") or datetime.now().strftime("%Y-%m-%d"),
        
        # 1. 고객 정보
        "customer_name": data.get("customer_name", ""),
        "customer_phone": format_phone(data.get("customer_phone", "")),
        "customer_address": data.get("customer_address", ""),
        "customer_email": data.get("customer_email", ""),
        "contact_method": data.get("contact_method", "전화"),  # 전화, 문자, 이메일
        
        # 2. 장비 정보
        "device_type": data.get("device_type", "데스크탑"),  # 데스크탑, 노트북, 서버, 기타
        "device_model": data.get("device_model", ""),
        "serial_number": data.get("serial_number", ""),
        "purchase_date": data.get("purchase_date", ""),
        "accessories": data.get("accessories", []),  # ['충전기', '마우스', '케이블', '가방']
        "accessories_custom": data.get("accessories_custom", ""),
        
        # 3. 증상 / 요청 사항
        "symptoms": data.get("symptoms", ""),
        
        # 4. 진단 및 작업 내역
        "tasks": data.get("tasks", [
            {"no": 1, "description": "", "parts": "", "cost": 0},
            {"no": 2, "description": "", "parts": "", "cost": 0},
            {"no": 3, "description": "", "parts": "", "cost": 0},
        ]),
        "task_rows": clean_task_rows(data.get("task_rows")),
        "total_cost": int(data.get("total_cost", 0)),
        
        # 5. 처리 현황
        "status": data.get("status", "완료"),  # 접수, 진단중, 수리중, 완료, 인도완료
        "expected_date": data.get("expected_date", datetime.now().strftime("%Y-%m-%d")),
        "technician": data.get("technician", "김대건"),
        "warranty_period": data.get("warranty_period", "3개월"),
        
        # 6. 확인 및 서명
        "customer_sign": data.get("customer_sign", ""),
        "technician_sign": data.get("technician_sign", ""),
        "customer_sign_img": clean_sign_image(data.get("customer_sign_img")),
        "technician_sign_img": clean_sign_image(data.get("technician_sign_img")),
    }

    # 계산된 총액
    total = sum(int(t.get("cost", 0) or 0) for t in report["tasks"])
    if total > 0 or not report["total_cost"]:
        report["total_cost"] = total

    reports.insert(0, report)
    save_all_task_reports(reports)
    return report


def update_task_report(report_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """작업내역서를 수정한다."""
    reports = load_task_reports()
    target_idx = -1
    for idx, rep in enumerate(reports):
        if rep.get("id") == report_id:
            target_idx = idx
            break

    if target_idx == -1:
        return None

    existing = reports[target_idx]
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    data = dict(data)
    for key in SIGN_IMG_KEYS:
        if key in data:
            data[key] = clean_sign_image(data[key])
    for key in ("company_phone", "customer_phone"):
        if key in data:
            data[key] = format_phone(data[key])
    if "task_rows" in data:
        data["task_rows"] = clean_task_rows(data["task_rows"])
    existing.update(data)
    existing["id"] = report_id
    existing["updated_at"] = now_str

    # 총액 갱신
    if "tasks" in existing:
        existing["total_cost"] = sum(int(t.get("cost", 0) or 0) for t in existing["tasks"])

    reports[target_idx] = existing
    save_all_task_reports(reports)
    return existing


def delete_task_report(report_id: str) -> bool:
    """작업내역서를 삭제한다."""
    reports = load_task_reports()
    initial_len = len(reports)
    reports = [rep for rep in reports if rep.get("id") != report_id]
    if len(reports) < initial_len:
        save_all_task_reports(reports)
        return True
    return False


REPORT_COL_WIDTHS = {"A": 6, "B": 7, "C": 35, "D": 12, "E": 12, "F": 16}  # 합 88 (A4 세로 폭)
REPORT_ONE_PAGE_ROWS = 20  # 작업 행이 이보다 많으면 글자가 너무 작아지지 않게 여러 장으로 나눈다
REPORT_NOTICES = (  # templates/index.html 의 유의사항과 같은 문구
    "접수 후 최대 30일 까지 물품은 보관처리 하며, 이후 제품은 관련 법령에 따라 처리될 수 있습니다.",
    "진단 결과에 따라 최종 수리 비용은 변경될 수 있으며, 사전 안내 후 진행합니다.",
    "데이터 백업은 고객 책임이며, 당사는 저장 데이터의 손실에 대해 책임지지 않습니다.",
)


def _checks(options: tuple[str, ...], picked: Any) -> str:
    chosen = picked if isinstance(picked, (list, tuple)) else [picked]
    return "   ".join(f"{'■' if o in chosen else '□'} {o}" for o in options)


def build_task_report_excel(report: dict[str, Any]) -> BytesIO:
    """작업내역서 Excel(A4 세로). 화면의 작업내역서 종이와 같은 칸 · 순서로 그린다."""
    from app.excel_export import _apply_page_setup, _auto_fit_row_heights

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "작업내역서"
    for col, width in REPORT_COL_WIDTHS.items():
        ws.column_dimensions[col].width = width
    line = Side(style="thin", color="64748B")
    box = Border(left=line, right=line, top=line, bottom=line)
    gray = PatternFill("solid", fgColor="F1F5F9")
    navy = PatternFill("solid", fgColor="1F4E79")

    def put(r: int, c1: str, c2: str, value: Any, *, size: float = 10, bold: bool = False, color: str = "111827",
            align: str = "left", fill=None, border: bool = True, valign: str = "center"):
        for col in range(ord(c1), ord(c2) + 1):
            cell = ws[f"{chr(col)}{r}"]
            if border:
                cell.border = box
            if fill:
                cell.fill = fill
        if c1 != c2:
            ws.merge_cells(f"{c1}{r}:{c2}{r}")
        cell = ws[f"{c1}{r}"]
        cell.value = value if value not in (None, "") else None
        if isinstance(value, str) and value:
            cell.data_type = "s"  # '=' 로 시작하는 글자를 수식으로 만들지 않는다
        cell.font = Font(name="맑은 고딕", size=size, bold=bold, color=color)
        cell.alignment = Alignment(horizontal=align, vertical=valign, wrap_text=True)
        return cell

    def label(r: int, c1: str, c2: str, text: str) -> None:
        put(r, c1, c2, text, bold=True, align="center", fill=gray)

    def section(r: int, text: str) -> None:
        put(r, "A", "F", text, bold=True, color="FFFFFF", fill=navy)
        ws.row_dimensions[r].height = 18

    def pair(r: int, l1: str, v1: Any, l2: str, v2: Any) -> None:
        label(r, "A", "B", l1)
        put(r, "C", "C", v1)
        label(r, "D", "D", l2)
        put(r, "E", "F", v2)
        ws.row_dimensions[r].height = 19

    def wide(r: int, l1: str, v1: Any) -> None:
        label(r, "A", "B", l1)
        put(r, "C", "F", v1)
        ws.row_dimensions[r].height = 19

    g = lambda k, d="": report.get(k) or d  # noqa: E731
    # 머리: 왼쪽 업체, 오른쪽 제목 · 접수번호 · 접수일자
    put(1, "A", "C", str(g("company_name")).strip(), size=16, bold=True, color="1F4E79", border=False)
    put(1, "D", "F", "작업 내역서", size=18, bold=True, align="center", border=False)
    ws.row_dimensions[1].height = 30
    put(2, "A", "C", "컴퓨터 판매·수리센터", border=False)
    label(2, "D", "D", "접수번호")
    put(2, "E", "F", g("doc_no"))
    put(3, "A", "C", f"주소 : {g('company_address')}", border=False)
    label(3, "D", "D", "접수일자")
    put(3, "E", "F", g("receipt_date"))
    biz = f"   사업자번호 : {g('business_number')}" if g("business_number") else ""
    put(4, "A", "F", f"전화 : {format_phone(g('company_phone'))}{biz}", border=False)
    for r in (2, 3, 4):
        ws.row_dimensions[r].height = 18

    section(6, "1. 고객 정보")
    pair(7, "고객명", g("customer_name"), "연락처", format_phone(g("customer_phone")))
    wide(8, "주소", g("customer_address"))
    pair(9, "이메일", g("customer_email"), "선호 연락", _checks(("전화", "문자", "이메일"), g("contact_method", "전화")))

    section(11, "2. 장비 정보")
    pair(12, "장비 종류", _checks(("데스크탑", "노트북", "서버", "기타"), g("device_type", "데스크탑")), "모델명", g("device_model"))
    pair(13, "일련번호", g("serial_number"), "구입일자", g("purchase_date"))
    other = g("accessories_custom")
    wide(14, "부품 인수", _checks(("충전기", "마우스", "케이블", "가방"), g("accessories", [])) + f"   {'■' if other else '□'} 기타 : {other}")

    section(16, "3. 증상 / 요청 사항")
    put(17, "A", "F", g("symptoms"), valign="top")
    ws.row_dimensions[17].height = 34

    section(19, "4. 진단 및 작업 내역")
    label(20, "A", "A", "번호")
    label(20, "B", "C", "작업 내용")
    label(20, "D", "E", "부품 / 자재")
    label(20, "F", "F", "비용 (원)")
    ws.row_dimensions[20].height = 18
    # 화면에서 정한 행 수(task_rows, 예전 내역서는 5)만큼 빈 행까지 그린다. 번호는 사용자가 직접 적는다
    tasks = g("tasks", [])
    n_rows = max(clean_task_rows(report.get("task_rows")), len(tasks))
    r = 21
    for idx in range(n_rows):
        t = tasks[idx] if idx < len(tasks) else {}
        no = str(t.get("no", "") or "").strip()
        cost = int(t.get("cost", 0) or 0)
        put(r, "A", "A", int(no) if no.isdigit() else no, align="center")
        put(r, "B", "C", t.get("description", ""))
        put(r, "D", "E", t.get("parts", ""))
        put(r, "F", "F", cost or "", align="right").number_format = "#,##0"
        ws.row_dimensions[r].height = 19
        r += 1
    label(r, "A", "E", "합계 금액 (부가세 포함)")
    put(r, "F", "F", int(report.get("total_cost", 0) or 0), bold=True, size=11, align="right").number_format = "#,##0"
    ws.row_dimensions[r].height = 21

    r += 2
    section(r, "5. 처리 현황")
    wide(r + 1, "처리 상태", _checks(("접수", "진단중", "수리중", "완료", "인도완료"), g("status", "완료")))
    pair(r + 2, "담당 기술자", g("technician"), "예상/완료일", g("expected_date"))
    wide(r + 3, "보증 기간", g("warranty_period"))

    r += 5
    section(r, "6. 확인 및 서명")
    ws.row_dimensions[r + 2].height = 58
    for c1, c2, text, text_key, img_key in (
        ("A", "C", "고객 서명 (또는 인)", "customer_sign", "customer_sign_img"),
        ("D", "F", "담당자 서명 (또는 인)", "technician_sign", "technician_sign_img"),
    ):
        # 그린 서명은 그림으로, 예전 글자 서명은 글자로 넣는다
        sign_img = _sign_image_for_excel(report.get(img_key, ""), max_w=250, max_h=66)
        label(r + 1, c1, c2, text)
        put(r + 2, c1, c2, "" if sign_img is not None else g(text_key), size=12, align="center")
        if sign_img is not None:
            ws.add_image(sign_img, f"{c1}{r + 2}")

    r += 4
    bank_line = bank_account_line(load_quote_info())  # 계좌번호가 없으면 생략
    if bank_line:
        put(r, "A", "F", bank_line, bold=True, color="1F4E79", border=False)
        r += 1
    put(r, "A", "F", "유의사항", bold=True, size=9, border=False)
    for i, text in enumerate(REPORT_NOTICES, 1):
        put(r + i, "A", "F", f"{i}. {text}", size=8.5, color="475569", border=False)
    ws.print_area = f"A1:F{r + len(REPORT_NOTICES)}"
    _apply_page_setup(ws, one_page=n_rows <= REPORT_ONE_PAGE_ROWS)
    _auto_fit_row_heights(ws)

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


# ---------------------------------------------------------------------------
# 백업: 지정한 폴더에 내역서 한 건을 Excel + JSON 으로 모아 둔다
# ---------------------------------------------------------------------------
_FILENAME_BAD_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def safe_filename_part(text: str, limit: int = 60) -> str:
    """파일 이름에 못 쓰는 문자를 공백으로 바꾸고 길이를 자른다."""
    cleaned = _FILENAME_BAD_RE.sub(" ", str(text or ""))
    cleaned = " ".join(cleaned.split()).strip(" .")
    return cleaned[:limit]


def get_backup_dir() -> str:
    return str(get_setting(BACKUP_DIR_KEY, "") or "")


def set_backup_dir(path: str) -> str:
    """폴더를 확인(없으면 생성)하고 설정에 저장한다. 빈 값이면 설정을 지운다."""
    path = (path or "").strip().strip('"')
    if not path:
        set_setting(BACKUP_DIR_KEY, "")
        return ""
    folder = Path(path).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    if not folder.is_dir():
        raise ValueError(f"폴더가 아닙니다: {folder}")
    resolved = str(folder.resolve())
    set_setting(BACKUP_DIR_KEY, resolved)
    return resolved


def choose_backup_dir_dialog(initial: str = "", timeout_sec: int = 600,
                             description: str = "작업내역서 백업 폴더를 고르세요", allow_new: bool = True) -> str:
    """서버 PC 화면에 폴더 선택 창을 띄운다. 취소하면 빈 문자열. (📂 폴더째 가져오기도 description 만 바꿔 쓴다)"""
    initial_ps = (initial or "").replace("'", "''")
    desc_ps = (description or "").replace("'", "''")
    return run_dialog(f"""
$d = New-Object System.Windows.Forms.FolderBrowserDialog
$d.Description = '{desc_ps}'
$d.ShowNewFolderButton = ${'true' if allow_new else 'false'}
if ('{initial_ps}' -ne '') {{ $d.SelectedPath = '{initial_ps}' }}
if ($d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {{ Write-Output $d.SelectedPath }}
""", timeout_sec)


def run_dialog(body: str, timeout_sec: int = 600) -> str:
    """서버 PC 화면 맨 앞에 Windows 고르기 창을 띄우고 고른 경로를 돌려준다. body 는 $owner 를 쓰는 PowerShell."""
    script = """
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.Opacity = 0
$owner.StartPosition = 'CenterScreen'
$owner.Show()
$owner.Activate()
""" + body + """
$owner.Close()
"""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-EncodedCommand", encoded],
            capture_output=True,
            timeout=timeout_sec,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    out = completed.stdout.decode("utf-8", "replace").strip()
    return out.splitlines()[-1].strip() if out else ""


def _report_stem(report: dict[str, Any]) -> str:
    cust = safe_filename_part(report.get("customer_name") or "고객")
    doc_no = safe_filename_part(report.get("doc_no") or report.get("id") or "")
    return f"작업내역서_{cust}_{doc_no}" if doc_no else f"작업내역서_{cust}"


def backup_all_task_reports(folder: str) -> dict[str, Any]:
    """저장된 작업내역서 전체를 folder 에 ZIP 한 파일로 모은다.

    ZIP 안: task_reports.json(원본 DB 그대로, 복구용) + 내역서마다 Excel 한 장.
    파일 이름은 작업내역서_백업_YYYYMMDD_HHMMSS.zip 이라 백업할 때마다 새 파일이 쌓인다.
    """
    target = Path(folder)
    if not target.is_dir():
        raise FileNotFoundError(f"백업 폴더를 찾을 수 없습니다: {folder}")
    reports = load_task_reports()
    stamp = datetime.now()
    stem = f"작업내역서_백업_{stamp.strftime('%Y%m%d_%H%M%S')}"
    zip_path = target / f"{stem}.zip"
    seq = 2
    while zip_path.exists():  # 같은 초에 두 번 눌러도 앞 파일을 덮어쓰지 않는다
        zip_path = target / f"{stem}_{seq}.zip"
        seq += 1
    used: set[str] = set()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "task_reports.json",
            json.dumps(reports, ensure_ascii=False, indent=2),
        )
        for rep in reports:
            stem = _report_stem(rep)
            name = stem
            if name in used:  # 같은 고객·접수번호가 둘이면 id 로 구분
                name = f"{stem}_{rep.get('id', '')}"
            used.add(name)
            zf.writestr(f"excel/{name}.xlsx", build_task_report_excel(rep).getvalue())
        zf.writestr(
            "README.txt",
            "컴퓨존 견적 자동화 - 작업내역서 백업\n"
            f"백업 시각: {stamp.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"내역서 수: {len(reports)}건\n\n"
            "task_reports.json : 프로그램이 저장한 원본 데이터(복구할 때 프로그램 폴더의 data\\task_reports\\task_reports.json 에 덮어쓰기)\n"
            "excel/            : 내역서마다 Excel 한 장\n",
        )
    return {
        "dir": str(target),
        "file": zip_path.name,
        "path": str(zip_path),
        "count": len(reports),
        "size": zip_path.stat().st_size,
    }


def open_in_explorer(path: str) -> bool:
    """서버 PC 화면에서 탐색기를 연다. 파일이면 그 파일을 선택한 상태로, 폴더면 폴더를 연다."""
    p = Path(path)
    if p.is_file():
        # 리스트로 넘기면 "/select,경로" 전체가 따옴표로 묶여 탐색기가 무시한다 → 문자열로 넘긴다.
        subprocess.Popen(f'explorer /select,"{p}"')
        return True
    if p.is_dir():
        os.startfile(str(p))  # type: ignore[attr-defined]
        return True
    return False
