# -*- coding: utf-8 -*-
"""견적서 보관함: 앱에서 내려받은 최종 선택 Excel 견적서를 quote_archive/ 에 저장·관리·백업한다.

- 파일: quote_archive/{거래처명_…}_{id}.xlsx (파일명이 거래처명으로 시작, id 는 저장 시각 기반)
- 목록: quote_archive/index.json (최신이 앞)
- 백업: 백업 폴더(app_settings.json 의 task_report_backup_dir, 작업내역서와 같은 폴더)에
        견적서_백업_YYYYMMDD_HHMMSS.zip (index.json + 모든 xlsx)
"""
from __future__ import annotations

import json
import re
import shutil
import threading
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

BASE_DIR = Path(__file__).resolve().parent.parent
from app.data_paths import QUOTE_ARCHIVE_DIR as ARCHIVE_DIR  # data/quote_archive/
INDEX_FILE = ARCHIVE_DIR / "index.json"
ORIGINAL_DIR = ARCHIVE_DIR / "원본"  # 앱에서 고치기 전의 첫 파일(stored_name 과 같은 이름)
_lock = threading.Lock()
_BAD_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def safe_filename_part(text: str, limit: int = 120) -> str:
    """Windows 파일명에 못 쓰는 글자를 공백으로 바꾸고 공백을 하나로 줄인다."""
    cleaned = " ".join(_BAD_RE.sub(" ", str(text or "")).split()).strip(" .")
    return cleaned[:limit]


# Windows 경로 길이 한도(MAX_PATH 260, 긴 경로 설정이 꺼진 PC 기본값)보다 넉넉히 짧게. 단위는 UTF-16 글자(이모지는 2).
MAX_STORED_PATH = 240


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _fit_stem(stem: str, tail: str) -> str:
    """보관 파일 전체 경로(ARCHIVE_DIR + stem + tail)가 MAX_STORED_PATH 를 넘지 않게 stem 뒤를 자른다.

    맞춤자동견적 카드처럼 이름이 길고 이모지가 든 견적서를 프로젝트를 깊은 폴더에 두고 올리면 260 을 넘어
    파일을 만들지 못했다(FileNotFoundError). 화면 · 내려받기 이름(filename)은 자르지 않는다.
    """
    room = MAX_STORED_PATH - _utf16_len(str(ARCHIVE_DIR)) - 1 - _utf16_len(tail)
    room = max(room, 8)
    while stem and _utf16_len(stem) > room:
        stem = stem[:-1]
    return stem.rstrip(" .") or "견적서"


def _load_index() -> list[dict[str, Any]]:
    if INDEX_FILE.exists():
        try:
            data = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return []


def _save_index(entries: list[dict[str, Any]]) -> None:
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    INDEX_FILE.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")


def list_entries() -> list[dict[str, Any]]:
    """최신 저장이 앞. 파일이 사라진 항목은 missing=True 로 표시한다."""
    with _lock:
        entries = _load_index()
    for e in entries:
        e["missing"] = not (ARCHIVE_DIR / e.get("stored_name", "")).is_file()
    return entries


def get_entry(entry_id: str) -> dict[str, Any] | None:
    for e in _load_index():
        if e.get("id") == entry_id:
            return e
    return None


def entry_path(entry: dict[str, Any]) -> Path:
    return ARCHIVE_DIR / entry.get("stored_name", "")


def add_entry(content: bytes, *, filename: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Excel 바이트를 보관하고 목록에 넣는다. filename 은 사용자에게 보이는 한글 파일명."""
    with _lock:
        ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        entries = _load_index()
        taken = {e.get("id") for e in entries}
        entry_id = now.strftime("%Y%m%d-%H%M%S-") + f"{now.microsecond // 1000:03d}"
        seq = 1
        while entry_id in taken:  # 📂 폴더째 가져오기처럼 같은 1ms 안에 여러 개를 넣을 때
            entry_id = now.strftime("%Y%m%d-%H%M%S-") + f"{now.microsecond // 1000:03d}-{seq}"
            seq += 1
        display = safe_filename_part(filename) or "견적서.xlsx"
        if not display.lower().endswith(".xlsx"):
            display += ".xlsx"
        # 탐색기에서 거래처명 순으로 정렬되도록 id 는 뒤에 붙인다(예전 보관본은 id 가 앞, stored_name 으로 찾으므로 그대로 동작).
        stored = f"{_fit_stem(display[:-5], f'_{entry_id}.xlsx')}_{entry_id}.xlsx"
        (ARCHIVE_DIR / stored).write_bytes(content)
        entry = {
            "id": entry_id,
            "saved_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "filename": display,
            "stored_name": stored,
            "size": len(content),
            "note": "",
            **{k: v for k, v in meta.items() if v is not None},
        }
        entries.insert(0, entry)
        _save_index(entries)
    return entry


def source_pdf_path(entry: dict[str, Any]) -> Path | None:
    """📤 PDF 를 올려 만든 보관 파일의 원본 PDF(같은 이름 .pdf). 이름은 서버가 정한 stored_name 에서만 만든다."""
    if not entry.get("source_pdf"):
        return None
    stored = str(entry.get("stored_name") or "")
    if not stored.lower().endswith(".xlsx"):
        return None
    p = ARCHIVE_DIR / (stored[:-5] + ".pdf")
    return p if p.is_file() else None


def attach_source_pdf(entry_id: str, content: bytes) -> dict[str, Any] | None:
    """보관 파일 옆에 원본 PDF 를 둔다(보관 파일과 같은 이름 .pdf)."""
    with _lock:
        entries = _load_index()
        for e in entries:
            if e.get("id") == entry_id:
                stored = str(e.get("stored_name") or "")
                (ARCHIVE_DIR / (stored[:-5] + ".pdf")).write_bytes(content)
                e["source_pdf"] = True
                _save_index(entries)
                return e
    return None


_LOCKED_FIELDS = {"id", "stored_name", "filename", "size"}


def update_fields(entry_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
    """보관 항목의 표시용 값(견적일 · 날짜 · 거래처 등)을 바꾼다. 파일과 이어진 값(id · stored_name …)은 못 바꾼다."""
    with _lock:
        entries = _load_index()
        for e in entries:
            if e.get("id") == entry_id:
                e.update({k: v for k, v in fields.items() if k not in _LOCKED_FIELDS})
                _save_index(entries)
                return e
    return None


def replace_content(entry_id: str, content: bytes, meta: dict[str, Any], unchanged: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
    """앱에서 고친 견적서로 보관 파일을 바꾼다. id · stored_name 은 그대로 둔다(거래명세서 · 판매처리가 id 로 이어짐).

    처음 바꿀 때의 파일은 원본/ 에 한 번 남긴다. Excel 에서 열려 있으면 PermissionError, 그 사이 바뀌었으면 RuntimeError.
    """
    with _lock:
        entries = _load_index()
        entry = next((e for e in entries if e.get("id") == entry_id), None)
        if not entry or not entry_path(entry).is_file():
            raise LookupError("보관 파일을 찾을 수 없습니다.")
        if not unchanged(entry):
            raise RuntimeError("그 사이 다른 곳에서 이 견적서가 바뀌었습니다. 닫고 다시 열어 주세요.")
        path = entry_path(entry)
        original = ORIGINAL_DIR / path.name
        part = path.with_suffix(".tmp")
        try:
            part.write_bytes(content)
            if not original.exists():
                ORIGINAL_DIR.mkdir(exist_ok=True)
                shutil.copy2(path, original)
            part.replace(path)
        finally:
            part.unlink(missing_ok=True)
        entry.update(meta, size=len(content), edited_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        _save_index(entries)
        return entry


def update_note(entry_id: str, note: str) -> dict[str, Any] | None:
    with _lock:
        entries = _load_index()
        for e in entries:
            if e.get("id") == entry_id:
                e["note"] = str(note or "").strip()[:200]
                _save_index(entries)
                return e
    return None


def delete_entry(entry_id: str) -> bool:
    with _lock:
        entries = _load_index()
        keep = [e for e in entries if e.get("id") != entry_id]
        if len(keep) == len(entries):
            return False
        for e in entries:
            if e.get("id") == entry_id:
                for p in (entry_path(e), source_pdf_path(e), ORIGINAL_DIR / entry_path(e).name):
                    try:
                        if p:
                            p.unlink(missing_ok=True)
                    except OSError:
                        pass
        _save_index(keep)
    return True


def archive_stats() -> dict[str, Any]:
    entries = _load_index()
    size = 0
    for e in entries:
        p = entry_path(e)
        if p.is_file():
            size += p.stat().st_size
    return {"count": len(entries), "size": size, "dir": str(ARCHIVE_DIR)}


def backup_archive(folder: str) -> dict[str, Any]:
    """보관함 전체(index.json + xlsx)를 folder 에 ZIP 한 파일로 저장한다."""
    target = Path(folder)
    if not target.is_dir():
        raise FileNotFoundError(f"백업 폴더를 찾을 수 없습니다: {folder}")
    with _lock:
        entries = _load_index()
        stamp = datetime.now()
        stem = f"견적서_백업_{stamp.strftime('%Y%m%d_%H%M%S')}"
        zip_path = target / f"{stem}.zip"
        seq = 2
        while zip_path.exists():
            zip_path = target / f"{stem}_{seq}.zip"
            seq += 1
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("index.json", json.dumps(entries, ensure_ascii=False, indent=2))
            copied = 0
            for e in entries:
                p = entry_path(e)
                if p.is_file():
                    zf.write(p, f"excel/{p.name}")
                    copied += 1
                src = source_pdf_path(e)
                if src:
                    zf.write(src, f"excel/{src.name}")  # 📤 PDF 로 올린 견적서의 원본 PDF
            zf.writestr(
                "README.txt",
                "컴퓨존 견적 자동화 - 견적서 보관함 백업\n"
                f"백업 시각: {stamp.strftime('%Y-%m-%d %H:%M:%S')}\n"
                f"견적서 수: {copied}건\n\n"
                "index.json : 보관함 목록(복구할 때 프로그램 폴더의 data\\quote_archive\\index.json 에 덮어쓰기)\n"
                "excel/     : 보관된 Excel 견적서 + 📤 PDF 로 올린 견적서의 원본 PDF(복구할 때 data\\quote_archive\\ 에 그대로 복사)\n",
            )
    return {
        "dir": str(target),
        "file": zip_path.name,
        "path": str(zip_path),
        "count": copied,
        "size": zip_path.stat().st_size,
    }
