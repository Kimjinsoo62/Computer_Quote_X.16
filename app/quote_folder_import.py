# -*- coding: utf-8 -*-
"""📂 폴더째 가져오기: 다른 PC 에 '최상위 폴더/거래처명/년도/날짜/…' 처럼 쌓아 둔 견적서를 한 번에 📥 보관 파일로 넣는다.

- 최상위 폴더 아래 모든 하위 폴더를 훑어 Excel(.xlsx · .xls · .xlsm) · PDF 를 찾는다(Excel 임시 파일 ~$ · 숨김 폴더 제외).
- 파일 하나는 📤 견적서 올리기와 같은 방법(`ingest_quote_file`)으로 넣는다: .xlsx 그대로, .xls/.xlsm 은 Excel 로 .xlsx,
  PDF 는 모양 그대로 Excel 로 바꾸고 원본 PDF 도 옆에 둔다.
- 거래처 = 최상위 폴더 바로 아래 폴더 이름(파일이 최상위에 바로 있으면 견적서 안에서 읽은 거래처).
  견적일 = 경로(년도 폴더 · 날짜 폴더 · 파일 이름)에서 읽은 날짜 → 견적서 안의 견적일 → 파일 수정 날짜 순.
- 같은 내용의 파일(SHA-1)은 한 번만 넣는다. 그래서 같은 폴더를 다시 가져와도 새 파일만 더해진다.
- 오래 걸리므로 작업 스레드에서 돌리고 화면은 `status(job_id)`로 진행률을 본다.
"""
from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any

from app import quote_archive

log = logging.getLogger(__name__)

QUOTE_EXTS = (".xlsx", ".xls", ".xlsm", ".pdf")
MAX_FILES = 5000  # 실수로 드라이브 전체를 고른 경우를 막는다
MAX_DIRS = 10000  # 견적서가 적어도 폴더가 아주 많으면(드라이브 전체 등) 훑기를 멈춘다
MAX_SCAN_SEC = 25
_SKIP_DIR_NAMES = {"$recycle.bin", "system volume information", "node_modules", ".git", ".venv", "__pycache__"}


# ---------------------------------------------------------------- 파일 하나 넣기 (📤 견적서 올리기와 공용)

def ingest_quote_file(content: bytes, name: str, extra_meta: dict[str, Any] | None = None,
                      display_name: str = "") -> dict[str, Any]:
    """견적서 파일 하나를 📥 보관 파일로 넣는다. 실패하면 quote_import.ImportError_ (이유는 화면에 그대로 보여 줌).

    display_name 을 주면 보관 파일 이름을 그것으로 한다. extra_meta 는 보관 항목에 덧붙일 값(폴더 가져오기의 거래처 · 견적일 · 원래 경로 등). 값이 빈 것은 읽은 값을 덮지 않는다.
    돌려주는 값: {"kind": "archive", "entry": 항목, ...변환 정보}
    """
    from app import quote_import

    extra = {k: v for k, v in (extra_meta or {}).items() if v not in (None, "")}
    low = (name or "").lower()
    if len(content) > quote_import.MAX_UPLOAD_BYTES:
        raise quote_import.ImportError_("파일이 너무 큽니다(20MB 이하).")
    if not content:
        raise quote_import.ImportError_("빈 파일입니다(0바이트).")
    title = quote_import.title_from_filename(name)
    converted_from = ""
    if low.endswith((".xls", ".xlsm")):
        # 예전 형식(.xls) · 매크로 통합 문서(.xlsm)는 미리보기용 상주 Excel 로 .xlsx 로 바꿔 아래 .xlsx 와 똑같이 넣는다
        from app import pdf_export

        if not pdf_export.excel_available():
            raise quote_import.ImportError_("이 PC 에 Microsoft Excel 이 없어 예전 형식(.xls) · 매크로 파일(.xlsm)을 바꿀 수 "
                                            "없습니다. 다른 PC 의 Excel 에서 [다른 이름으로 저장 → Excel 통합 문서(.xlsx)]로 "
                                            "바꿔 올려 주세요.")
        try:
            content = pdf_export.excel_to_xlsx(content, Path(low).suffix)
        except RuntimeError as e:
            import html as _html

            why = _html.unescape(str(e))
            if "암호" in why or "password" in why.lower():
                raise quote_import.ImportError_("암호가 걸린 Excel 파일입니다. Excel 에서 열어 암호를 푼 뒤 저장해서 올려 "
                                                "주세요.") from e
            raise quote_import.ImportError_(f"Excel 로 .xlsx 변환을 하지 못했습니다(손상된 파일일 수 있습니다). {why}") from e
        converted_from = name
        name = (Path(name).stem or "견적서") + ".xlsx"
        low = name.lower()
    if low.endswith(".xlsx"):
        quote_import.check_xlsx(content)
        summary = quote_import.summarize_xlsx(content)
        meta = {
            "kind": "upload",
            "model": title,
            "customer": summary["customer"],
            "total": summary["total"],
            "quote_date": summary["quote_date"],
            "forms": [],
            **({"source_file": converted_from[:200]} if converted_from else {}),
        }
        meta.update(extra)
        entry = quote_archive.add_entry(content, filename=display_name or name, meta=meta)
        return {"kind": "archive", "entry": entry, "converted_from": converted_from}
    if low.endswith(".pdf"):
        # PDF → 그 모양 그대로의 Excel(app/pdf_to_excel.py) → 📥 보관 파일. 원본 PDF 는 옆에 같은 이름으로 둔다.
        from app import pdf_to_excel

        try:
            xlsx, pages = pdf_to_excel.pdf_to_xlsx(content)
        except pdf_to_excel.ConvertError as e:
            raise quote_import.ImportError_(str(e)) from e
        summary = {"customer": "", "total": 0, "quote_date": ""}
        try:  # 목록에 보일 거래처 · 합계 · 견적일만 best-effort 로 읽는다(못 읽어도 변환은 그대로)
            parsed = quote_import.parse_rows(pdf_to_excel.rows_for_meta(pages))
            summary = {"customer": parsed["customer_info"]["name"],
                       "total": parsed["grand_total"] or 0, "quote_date": parsed["quote_date"]}
        except Exception:
            pass
        meta = {
            "kind": "upload",
            "source_file": name[:200],
            "model": title,
            "forms": [],
            "pages": len(pages),
            **summary,
        }
        meta.update(extra)
        entry = quote_archive.add_entry(xlsx, filename=display_name or Path(name).stem or "견적서", meta=meta)
        entry = quote_archive.attach_source_pdf(entry["id"], content) or entry
        return {"kind": "archive", "entry": entry, "pages": len(pages),
                "pictures": sum(len(p.pics) for p in pages)}
    raise quote_import.ImportError_("Excel(.xlsx · .xls · .xlsm) 또는 PDF 파일만 올릴 수 있습니다.")


# ---------------------------------------------------------------- 폴더 훑기 · 경로에서 거래처 · 날짜 읽기

def scan_folder(root: str | Path) -> list[Path]:
    """최상위 폴더 아래 모든 견적서 파일(경로 순). 보관함 폴더 자신은 뺀다."""
    base = Path(root)
    archive_dir = quote_archive.ARCHIVE_DIR.resolve()
    found: list[Path] = []
    stack = [base]
    dirs = 0
    started = time.time()
    while stack:
        folder = stack.pop()
        dirs += 1
        if dirs > MAX_DIRS or time.time() - started > MAX_SCAN_SEC:
            raise ValueError("폴더가 너무 많거나 큽니다(드라이브 전체를 고르지 않았는지 확인하세요). "
                             "견적서가 들어 있는 최상위 폴더를 골라 주세요.")
        try:
            children = sorted(folder.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for p in children:
            try:
                if p.is_dir():
                    if p.name.lower() in _SKIP_DIR_NAMES or p.name.startswith("."):
                        continue
                    try:
                        if p.resolve() == archive_dir:
                            continue
                    except OSError:
                        pass
                    stack.append(p)
                elif p.suffix.lower() in QUOTE_EXTS and not p.name.startswith("~$"):
                    found.append(p)
                    if len(found) > MAX_FILES:
                        raise ValueError(f"견적서 파일이 {MAX_FILES}개보다 많습니다. 더 아래 폴더를 골라 나눠서 가져오세요.")
            except OSError:
                continue
    return sorted(found, key=lambda p: str(p).lower())


_YEAR_RE = re.compile(r"(?<!\d)(19[89]\d|20\d\d)(?!\d)")
_DATE_PATTERNS = [
    # 2024-03-15 · 2024.3.15 · 2024_03_15 · 2024년 3월 15일
    re.compile(r"(?<!\d)(?P<y>19[89]\d|20\d\d)\s*[-._/년]\s*(?P<m>\d{1,2})\s*[-._/월]\s*(?P<d>\d{1,2})(?!\d)"),
    # 20240315
    re.compile(r"(?<!\d)(?P<y>19[89]\d|20\d\d)(?P<m>[01]\d)(?P<d>[0-3]\d)(?!\d)"),
    # 24.07.09 · 24-7-9 (년도 두 자리 + 구분자)
    re.compile(r"(?<!\d)(?P<yy>\d\d)[.\-_](?P<m>\d{1,2})[.\-_](?P<d>\d{1,2})(?!\d)"),
    # 240315 (년도 두 자리)
    re.compile(r"(?<!\d)(?P<yy>\d\d)(?P<m>[01]\d)(?P<d>[0-3]\d)(?!\d)"),
    # 03-15 · 3.15 · 3월 15일 (년도는 위 폴더에서)
    re.compile(r"(?<!\d)(?P<m>\d{1,2})\s*[-._/월]\s*(?P<d>\d{1,2})\s*일?(?!\d)"),
    # 0315 (년도는 위 폴더에서)
    re.compile(r"(?<!\d)(?P<m>[01]\d)(?P<d>[0-3]\d)(?!\d)"),
]


def _valid(y: int, m: int, d: int) -> str:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return ""


_MONTH_ONLY_RE = re.compile(r"^\s*(\d{1,2})\s*월?\s*$")
_DAY_ONLY_RE = re.compile(r"^\s*(\d{1,2})\s*일?\s*$")


def date_from_parts(parts: list[str]) -> str:
    """경로 조각들(거래처 다음 폴더들 + 파일 이름)에서 견적일(YYYY-MM-DD)을 읽는다. 못 읽으면 "".

    날짜 하나가 든 폴더 · 파일 이름(2024-03-15, 20240315, 240315, 24.03.15, 3월 15일 …)과
    년 · 월 · 일이 폴더로 나뉜 경우(2024\\03\\15, 2024년\\3월\\15일)를 모두 읽는다. 더 깊은 곳의 날짜가 우선.
    """
    year = month = 0
    best = ""
    last = len(parts) - 1
    for i, part in enumerate(parts):
        text = Path(part).stem if i == last else part
        if i != last and year:
            mo = _MONTH_ONLY_RE.match(text)
            if mo and not month and 1 <= int(mo.group(1)) <= 12:
                month = int(mo.group(1))
                continue
            dy = _DAY_ONLY_RE.match(text)
            if dy and month:
                found = _valid(year, month, int(dy.group(1)))
                if found:
                    best = found
                    continue
        for pat in _DATE_PATTERNS:
            m = pat.search(text)
            if not m:
                continue
            g = m.groupdict()
            if g.get("y"):
                y = int(g["y"])
            elif g.get("yy"):
                y = 2000 + int(g["yy"])
            else:
                y = year
            if not y:
                continue
            found = _valid(y, int(g["m"]), int(g["d"]))
            if found:
                best = found
                year, month = y, int(g["m"])
                break
        else:
            ym = _YEAR_RE.search(text)
            if ym and i != last:
                year, month = int(ym.group(1)), 0
    return best  # 년도만 있으면 날짜를 지어내지 않는다(견적서 안의 견적일 · 파일 날짜를 쓴다)


def path_meta(root: Path, path: Path) -> dict[str, str]:
    """최상위 폴더 기준 경로에서 거래처 · 견적일 · 년도를 읽는다."""
    rel = path.relative_to(root)
    parts = list(rel.parts)
    customer = parts[0].strip() if len(parts) >= 2 else ""
    rest = parts[1:] if customer else parts
    quote_date = date_from_parts(rest) if rest else ""
    year = ""
    for part in rest[:-1]:
        ym = _YEAR_RE.search(part)
        if ym:
            year = ym.group(1)
    return {"customer": customer, "quote_date": quote_date, "year": year, "rel_path": str(rel)}


def _known_hashes() -> set[str]:
    return {e.get("source_sha1") for e in quote_archive.list_entries() if e.get("source_sha1")}


# ---------------------------------------------------------------- 작업(백그라운드) · 진행률

_jobs: dict[str, dict[str, Any]] = {}
_jobs_lock = threading.Lock()
_running = threading.Lock()  # 한 번에 하나만 (Excel · PDFium 을 같이 쓰므로)


def preview(root: str) -> dict[str, Any]:
    """가져오기 전 확인: 파일 수 · 확장자별 · 거래처 수 · 이미 들어온 파일 수."""
    base = Path(root)
    if not base.is_dir():
        raise ValueError("폴더를 찾을 수 없습니다.")
    files = scan_folder(base)
    by_ext: dict[str, int] = {}
    customers: set[str] = set()
    for f in files:
        by_ext[f.suffix.lower()] = by_ext.get(f.suffix.lower(), 0) + 1
        c = path_meta(base, f)["customer"]
        if c:
            customers.add(c)
    return {
        "path": str(base),
        "count": len(files),
        "by_ext": by_ext,
        "customers": len(customers),
        "customer_sample": sorted(customers)[:12],
        "sample": [str(f.relative_to(base)) for f in files[:8]],
    }


def start(root: str, register_customers: bool = True) -> str:
    base = Path(root)
    if not base.is_dir():
        raise ValueError("폴더를 찾을 수 없습니다.")
    if not _running.acquire(blocking=False):
        raise RuntimeError("이미 폴더 가져오기가 진행 중입니다. 끝난 뒤 다시 해 주세요.")
    job_id = uuid.uuid4().hex[:12]
    job = {
        "id": job_id, "path": str(base), "state": "scanning", "total": 0, "done": 0,
        "added": 0, "skipped": 0, "failed": [], "current": "", "customers_added": 0,
        "started": time.time(), "finished": 0.0,
    }
    with _jobs_lock:
        _jobs[job_id] = job
    threading.Thread(target=_run, args=(job, base, register_customers), daemon=True,
                     name=f"quote-folder-import-{job_id}").start()
    return job_id


def status(job_id: str) -> dict[str, Any]:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        out = dict(job)
    out["failed"] = list(job["failed"])[-200:]
    out["failed_count"] = len(job["failed"])
    out["elapsed"] = round((job["finished"] or time.time()) - job["started"], 1)
    return out


def cancel(job_id: str) -> None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        job["cancel"] = True


def _run(job: dict[str, Any], base: Path, register_customers: bool) -> None:
    from app import quote_import

    try:
        files = scan_folder(base)
        job.update(total=len(files), state="running")
        known = _known_hashes()
        customers: set[str] = set()
        for path in files:
            if job.get("cancel"):
                job["state"] = "cancelled"
                break
            rel = str(path.relative_to(base))
            job["current"] = rel
            try:
                content = path.read_bytes()
                digest = hashlib.sha1(content).hexdigest()
                if digest in known:
                    job["skipped"] += 1
                    continue
                pm = path_meta(base, path)
                try:
                    mtime = datetime.fromtimestamp(path.stat().st_mtime)
                except OSError:
                    mtime = datetime.now()
                # 보관 파일 이름도 다른 보관본처럼 거래처명으로 시작하게: 거래처_YYMMDD_원래이름
                stem = path.stem
                prefix = "_".join(x for x in (pm["customer"], pm["quote_date"].replace("-", "")[2:]) if x)
                display = f"{prefix}_{stem}" if prefix and not stem.startswith(pm["customer"] or "\0") else stem
                result = ingest_quote_file(content, path.name, display_name=display, extra_meta={
                    "customer": pm["customer"],
                    "quote_date": pm["quote_date"],
                    "source_path": pm["rel_path"][:300],
                    "source_sha1": digest,
                    "import_root": str(base)[:300],
                })
                entry = result["entry"]
                # 견적일을 경로 · 견적서에서 못 읽었으면 파일 수정 날짜. 목록의 날짜(saved_at)도 원래 견적 날짜로 둔다
                qd = entry.get("quote_date") or ""
                when = _iso_date(qd) or mtime.date().isoformat()
                quote_archive.update_fields(entry["id"], {
                    "quote_date": when,
                    "saved_at": f"{when} {mtime.strftime('%H:%M:%S')}",
                    "imported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                })
                known.add(digest)
                job["added"] += 1
                if entry.get("customer"):
                    customers.add(entry["customer"])
            except quote_import.ImportError_ as e:
                job["failed"].append({"file": rel, "error": str(e)})
            except Exception as e:  # 한 파일이 실패해도 나머지는 계속
                log.exception("폴더 가져오기 실패: %s", rel)
                job["failed"].append({"file": rel, "error": f"{type(e).__name__}: {e}"})
            finally:
                job["done"] += 1
        if register_customers and customers:
            try:
                from app import customer_book

                existing = {c.get("name") for c in customer_book.list_customers()}
                new = [{"name": n} for n in sorted(customers) if n not in existing]
                if new:
                    job["customers_added"] = customer_book.import_customers(new)["added"]
            except Exception:
                log.exception("거래처 등록 실패")
        if job["state"] != "cancelled":
            job["state"] = "done"
    except Exception as e:
        log.exception("폴더 가져오기 중단")
        job["state"] = "error"
        job["error"] = str(e)
    finally:
        job["current"] = ""
        job["finished"] = time.time()
        _running.release()


def _iso_date(text: str) -> str:
    """견적서에서 읽은 견적일(여러 모양)을 YYYY-MM-DD 로. 못 읽으면 ""."""
    text = str(text or "")
    m = _DATE_PATTERNS[0].search(text) or _DATE_PATTERNS[1].search(text)
    if not m:
        return ""
    return _valid(int(m.group("y")), int(m.group("m")), int(m.group("d")))
