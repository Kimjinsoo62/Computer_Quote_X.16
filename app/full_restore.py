# -*- coding: utf-8 -*-
"""♻️ 자료 복구 — 💽 자료전체 백업 ZIP 을 불러와 고른 항목(data/ 아래 폴더)을 그때 자료로 되돌린다.

순서(_run). 앞 단계에서 실패하면 지금 자료는 그대로다.
  1. 작업 폴더(data/.rs/n)에 풀면서 검사한다(CRC · 파일 수 · JSON · 장부 DB). 앱은 평소처럼 쓸 수 있다.
  2. 다른 요청을 막고(RestoreGate, 503) 처리 중인 요청이 끝나기를 기다린다.
  3. 지금 자료를 복구전_자동백업_….zip 으로 저장한다. 하나라도 못 읽으면 그만둔다.
  4. 지금 것을 data/.rs/o 로 옮기고 새것을 넣는다(같은 드라이브라 이름만 바꿈). 하나라도 실패하면 모두 되돌린다.
  5. 앱을 다시 시작한다(메모리 캐시 · 판매관리 로그인 · DB 준비 상태를 새로 읽게).

항목은 합치지 않고 통째로 바꾼다. 단 data/sales 는 자동 백업(backup/)을 남기고 장부 파일만 바꾼다.
서버 PC 에서만 쓸 수 있다(라우트가 검사). ZIP 경로는 서버가 준 token 으로만 받는다.
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import threading
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from app import data_paths, full_backup
from app.data_paths import APP_SETTINGS_FILE, DATA_DIR

WORK = DATA_DIR / ".rs"  # 이름을 짧게: 긴 한글 견적서 이름이 Windows 경로 한도(260자)를 넘지 않게
SAFETY_PREFIX = "복구전_자동백업_"
LIST_PREFIXES = ("전체백업_", SAFETY_PREFIX)
APP_NAME = "컴퓨존 견적 자동화"
DRAIN_SEC = 40  # 처리 중인 요청을 기다리는 최대 시간
# 서로 번호로 이어진 항목. 일부만 되돌리면 연결이 어긋날 수 있어 화면이 알린다.
LINKED = ("customers", "trade_statements", "task_reports", "sales")

_LABEL = {it[0]: it[1] for it in full_backup.ITEMS}
_SUB = {it[0]: it[2] for it in full_backup.ITEMS}
_KEY_OF_SUB = {it[2]: it[0] for it in full_backup.ITEMS}
_DEFAULT = {it[0]: it[3] for it in full_backup.ITEMS}
_lock = threading.Lock()
_tokens: dict[str, Path] = {}
_job: dict[str, Any] = {}


class RestoreGate:
    """ASGI 미들웨어. 자료를 바꾸는 동안 /api 요청을 503 으로 돌려보내고, 처리 중인 요청 수를 센다."""

    closed = False
    active = 0
    _cond = threading.Condition()

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or path.startswith(("/static/", "/api/backup/restore/")):
            return await self.app(scope, receive, send)
        cls = RestoreGate
        with cls._cond:
            blocked = cls.closed
            if not blocked:
                cls.active += 1
        if blocked:
            body = json.dumps({"detail": "자료를 복구하는 중입니다. 잠시 뒤 다시 하세요."}, ensure_ascii=False).encode("utf-8")
            await send({"type": "http.response.start", "status": 503,
                        "headers": [(b"content-type", b"application/json; charset=utf-8"), (b"cache-control", b"no-store")]})
            return await send({"type": "http.response.body", "body": body})
        try:
            await self.app(scope, receive, send)
        finally:
            with cls._cond:
                cls.active -= 1
                cls._cond.notify_all()

    @classmethod
    def close(cls, timeout: float) -> bool:
        with cls._cond:
            cls.closed = True
            if cls._cond.wait_for(lambda: cls.active == 0, timeout):
                return True
            cls.closed = False
            return False

    @classmethod
    def open(cls) -> None:
        with cls._cond:
            cls.closed = False


# ── ZIP 고르기 · 검사 ─────────────────────────────────────────
def list_backups(folder: str) -> list[dict[str, Any]]:
    out = []
    base = Path(folder) if folder else None
    if base and base.is_dir():
        for p in base.glob("*.zip"):
            if p.name.startswith(LIST_PREFIXES):
                try:
                    st = p.stat()
                except OSError:
                    continue
                out.append({"name": p.name, "size": st.st_size, "mtime": st.st_mtime,
                            "date": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                            "auto": p.name.startswith(SAFETY_PREFIX)})
    return sorted(out, key=lambda x: x["mtime"], reverse=True)


def path_in_folder(folder: str, name: str) -> Path:
    """백업 폴더 바로 아래의 ZIP 만 허용한다."""
    if name not in {x["name"] for x in list_backups(folder)}:
        raise ValueError("백업 폴더에서 파일을 찾을 수 없습니다. 목록을 새로 여세요.")
    return Path(folder) / name


def _read_plan(zf: zipfile.ZipFile) -> tuple[dict[str, Any], dict[str, list[zipfile.ZipInfo]]]:
    """manifest 와 항목별 파일 목록. 전체 백업이 아니거나 이상한 경로가 있으면 ValueError."""
    not_ours = "자료전체 백업 파일이 아닙니다. [💽 자료전체 백업]으로 만든 ZIP 을 고르세요(거래처 · 작업내역서 등 따로 만든 백업은 쓸 수 없습니다)."
    try:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        counts = {str(it["key"]): int(it["files"]) for it in manifest["items"]}
        skipped = [str(x) for x in manifest.get("skipped") or []]
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        raise ValueError(not_ours) from e
    if manifest.get("app") != APP_NAME:
        raise ValueError(not_ours)
    files: dict[str, list[zipfile.ZipInfo]] = {}
    seen: set[str] = set()
    for zi in zf.infolist():
        name = zi.orig_filename
        if zi.is_dir() or name in ("manifest.json", "복구방법.txt", "data/README.txt"):
            continue
        parts = name.split("/")
        bad = (re.search(r'[\\:*?"<>|\x00-\x1f]', name) or len(parts) < 3 or parts[0] != "data"
               or any(p in ("", ".", "..") or p != p.rstrip(" .") for p in parts) or name.lower() in seen)
        if bad:
            raise ValueError(f"백업 파일 안에 잘못된 경로가 있어 복구하지 않습니다: {name[:80]}")
        seen.add(name.lower())
        key = _KEY_OF_SUB.get(parts[1])
        if key and not (key == "sales" and parts[2].lower() == "backup"):
            files.setdefault(key, []).append(zi)
    for key, n in counts.items():
        if key in _SUB:
            lost = sum(1 for s in skipped if s.startswith(f"data/{_SUB[key]}/"))
            if len(files.get(key, [])) + lost != n:
                raise ValueError(f"백업 파일이 손상되었습니다. {_LABEL[key]} 파일 수가 맞지 않습니다.")
    manifest["_skipped"] = skipped
    return manifest, files


def _open_zip(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except zipfile.BadZipFile as e:
        raise ValueError("ZIP 파일이 손상되었거나 ZIP 형식이 아닙니다.") from e
    except OSError as e:
        raise ValueError(f"백업 파일을 열 수 없습니다: {e.strerror or e}") from e


def _ver(text: Any) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", str(text or "")))


def inspect(path: Path) -> dict[str, Any]:
    """화면에 보여 줄 백업 내용. 복구에 쓸 token 을 같이 준다."""
    with _open_zip(path) as zf:
        manifest, files = _read_plan(zf)
    now = {it["key"]: it for it in full_backup.info()}
    items = []
    for key, label in _LABEL.items():
        got = files.get(key, [])
        if not got:
            continue
        lost = [s for s in manifest["_skipped"] if s.startswith(f"data/{_SUB[key]}/")]
        items.append({"key": key, "label": label, "files": len(got), "bytes": sum(z.file_size for z in got),
                      "now_files": now[key]["files"], "now_bytes": now[key]["bytes"], "skipped": len(lost),
                      "default": _DEFAULT[key] and not lost})
    if not items:
        raise ValueError("이 백업에는 복구할 자료가 없습니다.")
    token = uuid.uuid4().hex
    with _lock:
        while len(_tokens) >= 20:
            _tokens.pop(next(iter(_tokens)))
        _tokens[token] = path
    app_ver = full_backup._app_version()
    return {"token": token, "name": path.name, "path": str(path), "size": path.stat().st_size,
            "created": str(manifest.get("created") or ""), "version": str(manifest.get("version") or ""),
            "newer": _ver(manifest.get("version")) > _ver(app_ver), "app_version": app_ver,
            "items": items, "linked": list(LINKED)}


# ── 복구 ──────────────────────────────────────────────────
def _set(**kw: Any) -> None:
    with _lock:
        _job.update(kw)


def status(job_id: str) -> dict[str, Any]:
    with _lock:
        if not _job or _job.get("id") != job_id:
            raise KeyError(job_id)
        return dict(_job)


def _busy_elsewhere() -> str:
    from app import quote_folder_import as qfi

    with full_backup._lock:
        if any(j["state"] == "running" for j in full_backup._jobs.values()):
            return "자료전체 백업"
    with qfi._jobs_lock:
        if any(j["state"] in ("scanning", "running") for j in qfi._jobs.values()):
            return "폴더째 가져오기"
    return ""


def start(token: str, keys: list[str], safety_dir: str) -> dict[str, Any]:
    with _lock:
        path = _tokens.get(token)
    if not path:
        raise ValueError("백업 파일을 다시 고르세요.")
    chosen = [k for k in _SUB if k in set(keys)]
    if not chosen:
        raise ValueError("복구할 항목을 하나 이상 고르세요.")
    if not Path(safety_dir).is_dir():
        raise FileNotFoundError(f"백업 폴더를 찾을 수 없습니다: {safety_dir}")
    for p in data_paths._P.values():
        if DATA_DIR not in p.parents:
            raise RuntimeError(f"{p.name} 이(가) 아직 예전 위치에 있습니다. 앱을 다시 시작한 뒤 복구하세요.")
    busy = _busy_elsewhere()
    if busy:
        raise RuntimeError(f"{busy} 작업이 진행 중입니다. 끝난 뒤 다시 하세요.")
    with _lock:
        if _job.get("state") in ("running", "done"):  # done = 곧 다시 시작함
            raise RuntimeError("자료 복구가 이미 진행 중입니다.")
        _job.clear()
        _job.update(id=uuid.uuid4().hex[:10], state="running", pct=0, text="백업 파일을 확인하는 중…", error="",
                    safety="", items=[_LABEL[k] for k in chosen])
        job_id = _job["id"]
    threading.Thread(target=_run, args=(path, chosen, Path(safety_dir)), daemon=True).start()
    return status(job_id)


def _purge_work() -> None:
    """지난번에 남은 작업 폴더를 치운다. 옮겨 둔 옛 자료(o)가 있으면 유일한 원본일 수 있어 지우지 않는다."""
    old = WORK / "o"
    if old.is_dir() and any(p.is_file() for p in old.rglob("*")):
        raise RuntimeError(f"지난 복구가 중간에 끊겼습니다. {old} 폴더에 그때의 자료가 남아 있으니 확인해 다른 곳으로 옮긴 뒤 다시 하세요.")
    if WORK.exists():
        shutil.rmtree(WORK)


def _extract(path: Path, chosen: list[str], dest: Path) -> None:
    with _open_zip(path) as zf:
        _manifest, files = _read_plan(zf)
        todo = [z for k in chosen for z in files.get(k, [])]
        for k in chosen:
            if not files.get(k):
                raise ValueError(f"이 백업에는 {_LABEL[k]} 자료가 없습니다.")
        total = sum(z.file_size for z in todo) or 1
        if shutil.disk_usage(DATA_DIR).free < total + 200 * 1024 * 1024:
            raise ValueError("디스크 공간이 부족해 백업 파일을 풀 수 없습니다.")
        done = 0
        for n, z in enumerate(todo, 1):
            target = dest / z.orig_filename[len("data/"):]
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with zf.open(z) as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out, 1024 * 1024)  # 끝까지 읽으면 CRC 도 확인된다
            except (zipfile.BadZipFile, EOFError, RuntimeError, NotImplementedError) as e:
                raise ValueError(f"백업 파일이 손상되었습니다: {z.orig_filename}") from e
            except Exception as e:
                if type(e).__module__ == "zlib":
                    raise ValueError(f"백업 파일이 손상되었습니다: {z.orig_filename}") from e
                raise
            done += z.file_size
            _set(pct=int(45 * done / total), text=f"백업 파일을 풀고 확인하는 중… {n:,} / {len(todo):,}개")


def _verify(dest: Path, chosen: list[str]) -> None:
    for k in chosen:
        for p in (dest / _SUB[k]).glob("*.json"):
            try:
                json.loads(p.read_text(encoding="utf-8-sig"))
            except ValueError as e:
                raise ValueError(f"백업 안의 {p.name} 내용이 깨져 있어 복구하지 않습니다.") from e
    if "sales" in chosen:
        from app.sales import db

        f = dest / "sales" / "sales.db"
        if not f.is_file():
            raise ValueError("백업에 판매관리 장부(sales.db)가 없습니다. 판매관리 장부를 빼고 복구하세요.")
        try:
            conn = sqlite3.connect(f)
            try:
                ok = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                ver = conn.execute("PRAGMA user_version").fetchone()[0]
            finally:
                conn.close()
        except sqlite3.Error:
            ok, ver = False, 0
        if not ok:
            raise ValueError("백업 안의 판매관리 장부가 깨져 있어 복구하지 않습니다.")
        if ver > len(db.MIGRATIONS):
            raise ValueError("백업의 판매관리 장부가 이 프로그램보다 새 버전입니다. 먼저 [업데이트]하세요.")


def _move(src: Path, dst: Path) -> None:
    """이름만 바꾼다. 백신 등이 잠깐 잡고 있을 수 있어 몇 번 다시 한다."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    for left in range(5, -1, -1):
        try:
            src.rename(dst)
            return
        except OSError:
            if not left:
                raise
            time.sleep(0.3)


def _swap(chosen: list[str], new: Path, old: Path) -> None:
    moved: list[tuple[Path, Path]] = []  # (지금 있는 곳, 원래 있던 곳)
    current = ""
    try:
        for k in chosen:
            live, sub = DATA_DIR / _SUB[k], _SUB[k]
            for p in sorted(live.iterdir()) if live.is_dir() else []:
                if k == "sales" and p.name == "backup":
                    continue
                current = str(p.relative_to(DATA_DIR))
                _move(p, old / sub / p.name)
                moved.append((old / sub / p.name, p))
            for p in sorted((new / sub).iterdir()):
                current = str(Path(sub) / p.name)
                _move(p, live / p.name)
                moved.append((live / p.name, p))
    except OSError as e:
        stuck = []
        for now, before in reversed(moved):
            try:
                _move(now, before)
            except OSError:
                stuck.append(str(now))
        if stuck:
            raise RuntimeError("복구에 실패했고 일부 파일을 원래 자리로 돌리지 못했습니다. 앱을 끄고 자동 백업 ZIP 을 프로그램 폴더에 풀어 되돌리세요.\n"
                               + "\n".join(stuck[:5])) from e
        raise ValueError(f"data\\{current} 이(가) 다른 프로그램에 열려 있어 바꿀 수 없습니다. 열어 둔 견적서(Excel · PDF)와 탐색기 창을 닫고 다시 하세요. 지금 자료는 그대로입니다.") from e


def _read_settings(f: Path) -> dict:
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _after_settings(old: Path, safety_dir: Path) -> None:
    """이 PC 에 없는 백업 폴더는 지금 폴더로 두고, 컴퓨존 계정이 달라졌으면 저장된 로그인 상태를 지운다."""
    before, after = _read_settings(old / "settings" / APP_SETTINGS_FILE.name), _read_settings(APP_SETTINGS_FILE)
    folder = str(after.get("task_report_backup_dir") or "")
    if not folder or not Path(folder).is_dir():
        from app.task_report import set_backup_dir

        set_backup_dir(str(safety_dir))
    ids = [(d.get("compuzone_account") or {}).get("id") for d in (before, after)]
    if ids[0] != ids[1]:
        from app.compuzone_cart import clear_saved_session

        clear_saved_session()


def _restart() -> None:
    from app.update_service import schedule_restart

    r = schedule_restart()
    if not r["ok"]:
        raise RuntimeError(r["message"])  # _run 이 "직접 다시 켜세요"로 알린다


def _run(path: Path, chosen: list[str], safety_dir: Path) -> None:
    new, old = WORK / "n", WORK / "o"
    swapped = False
    try:
        _purge_work()
        _extract(path, chosen, new)
        _verify(new, chosen)
        _set(pct=48, text="진행 중인 다른 작업이 끝나기를 기다리는 중…")
        if not RestoreGate.close(DRAIN_SEC):
            raise RuntimeError("다른 작업(견적 불러오기 · 폴더 고르기 등)이 끝나지 않아 복구하지 않았습니다. 잠시 뒤 다시 하세요.")
        busy = _busy_elsewhere()
        if busy:
            raise RuntimeError(f"{busy} 작업이 진행 중입니다. 끝난 뒤 다시 하세요.")
        safety = safety_dir / f"{SAFETY_PREFIX}{datetime.now():%Y%m%d_%H%M%S}.zip"
        skipped = full_backup.write_zip(
            safety, [it for it in full_backup.ITEMS if it[0] in chosen],
            lambda st: _set(pct=50 + int(40 * st["done"] / (st["total"] or 1)), text=f"지금 자료를 자동 백업하는 중… {st['done']:,} / {st['total']:,}개"))
        if skipped:
            raise RuntimeError("지금 자료를 모두 백업하지 못해 복구하지 않았습니다. 열어 둔 파일을 닫고 다시 하세요.\n" + "\n".join(skipped[:5]))
        _set(pct=92, text="자료를 바꾸는 중…", safety=str(safety))
        _swap(chosen, new, old)
        swapped = True
        if "settings" in chosen:
            try:
                _after_settings(old, safety_dir)
            except (OSError, ValueError, AttributeError) as e:
                print(f"[restore] 설정 마무리: {e}")
        shutil.rmtree(WORK, ignore_errors=True)
        _set(state="done", pct=100, text="복구를 마쳤습니다. 앱을 다시 시작합니다…")
        time.sleep(3)  # 화면이 결과를 읽을 시간
        _restart()
    except Exception as e:  # noqa: BLE001 - 실패를 화면에 알린다
        if swapped:
            _set(state="done", pct=100, text="복구를 마쳤습니다. START.bat 으로 앱을 다시 켜세요.")
        else:
            try:
                has_old = old.is_dir() and any(p.is_file() for p in old.rglob("*"))
                if not has_old:
                    shutil.rmtree(WORK, ignore_errors=True)
            except OSError:
                pass
            _set(state="error", error=str(e) or type(e).__name__)
        RestoreGate.open()


def choose_zip_dialog(initial: str = "") -> str:
    """서버 PC 화면에 ZIP 고르기 창을 띄운다. 취소하면 빈 문자열."""
    from app.task_report import run_dialog

    folder = (initial or "").replace("'", "''")
    return run_dialog(f"""
$d = New-Object System.Windows.Forms.OpenFileDialog
$d.Title = '복구할 백업 파일을 고르세요'
$d.Filter = '백업 ZIP 파일 (*.zip)|*.zip'
if ('{folder}' -ne '') {{ $d.InitialDirectory = '{folder}' }}
if ($d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {{ Write-Output $d.FileName }}
""")
