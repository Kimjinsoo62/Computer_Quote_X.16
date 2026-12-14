# -*- coding: utf-8 -*-
"""🛒 컴퓨존 장바구니 담기 (서버 쪽): 계정 저장 · 작업 프로그램 관리 · 진행 상황.

- 계정: ⚙️ 설정에서 아이디 · 비밀번호를 받아 app_settings.json 의 `compuzone_account` 에 둔다. 비밀번호는 Gmail 앱
  비밀번호와 같은 Windows DPAPI 로 암호화해 이 PC · 이 Windows 사용자만 풀 수 있다. 화면에는 비밀번호를 돌려주지 않는다.
- 작업 프로그램: `python -m app.compuzone_cart_runner <프로필>` 을 콘솔 없이 띄우고 stdin 으로 작업을, stdout 으로 진행을
  주고받는다(app/compuzone_cart_runner.py). 창(브라우저)이 열려 있는 동안 같은 프로그램을 다시 쓴다.
- 종료: shutdown_service 가 이 프로그램과 프로필 폴더 이름(AI-PC-Quote-Compuzone)이 명령줄에 든 Edge 만 닫는다.
"""
from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
import threading
from datetime import datetime
import time
import uuid
from typing import Any

from app.app_settings import get_setting, set_setting
from app.data_paths import COMPUZONE_PROFILE_DIR, ROOT
from app.mail_send import _dpapi

ACCOUNT_KEY = "compuzone_account"
JOB_KEEP_SEC = 3600

_lock = threading.Lock()
_proc: subprocess.Popen | None = None
_jobs: dict[str, dict[str, Any]] = {}


# ---------------------------------------------------------------------------
# 계정
# ---------------------------------------------------------------------------
def get_account() -> dict[str, Any]:
    cfg = get_setting(ACCOUNT_KEY, {}) or {}
    user = str(cfg.get("user") or "")
    return {"user": user, "has_password": bool(cfg.get("password")), "configured": bool(user and cfg.get("password")),
            "saved_session": has_saved_session()}


def set_account(user: str, password: str) -> dict[str, Any]:
    """비밀번호가 비어 있으면 아이디만 바꾸고 기존 비밀번호를 둔다. 아이디를 비우면 계정을 지운다."""
    user = (user or "").strip()
    cfg = get_setting(ACCOUNT_KEY, {}) or {}
    if user != str(cfg.get("user") or ""):
        clear_saved_session()  # 다른 계정의 로그인 상태가 남지 않게
    if not user:
        set_setting(ACCOUNT_KEY, {})
        return get_account()
    enc = cfg.get("password") or ""
    if password:
        enc = base64.b64encode(_dpapi(password.encode("utf-8"), True)).decode()
    if not enc:
        raise ValueError("컴퓨존 비밀번호를 입력해 주세요.")
    set_setting(ACCOUNT_KEY, {"user": user[:80], "password": enc})
    return get_account()


def clear_saved_session() -> bool:
    """저장해 둔 컴퓨존 로그인 상태(암호화된 쿠키)를 지운다. 열린 창은 그대로(다음에 새로 열 때부터 다시 로그인)."""
    from app.compuzone_cart_runner import SESSION_FILE_NAME

    p = COMPUZONE_PROFILE_DIR / SESSION_FILE_NAME
    try:
        if p.is_file():
            p.unlink()
            return True
    except OSError:
        pass
    return False


def has_saved_session() -> bool:
    from app.compuzone_cart_runner import SESSION_FILE_NAME

    return (COMPUZONE_PROFILE_DIR / SESSION_FILE_NAME).is_file()


def _password() -> str:
    enc = (get_setting(ACCOUNT_KEY, {}) or {}).get("password") or ""
    return _dpapi(base64.b64decode(enc), encrypt=False).decode("utf-8") if enc else ""


# ---------------------------------------------------------------------------
# 작업 프로그램
# ---------------------------------------------------------------------------
def playwright_available() -> bool:
    try:
        import playwright  # noqa: F401
        return True
    except ImportError:
        return False


def _reader(proc: subprocess.Popen) -> None:
    for raw in proc.stdout:  # type: ignore[union-attr]
        try:
            msg = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            continue
        job = _jobs.get(str(msg.get("job") or ""))
        if not job:
            continue
        typ = msg.get("type")
        with _lock:
            if typ == "progress":
                job["step"], job["total"] = msg.get("step", 0), msg.get("total", 1)
                job["log"].append(msg.get("msg", ""))
            elif typ == "log":
                job["log"].append(msg.get("msg", ""))
            elif typ == "need_user":
                job["need_user"] = msg.get("msg", "")
                job["log"].append("⚠️ " + msg.get("msg", ""))
            elif typ == "done":
                job.update(state="done", result={k: msg.get(k) for k in ("added", "failed", "qty_diff", "already", "missing", "in_cart",
                                                                    "added_amount", "basket_total", "before_total", "before_kinds")},
                           need_user="")
                job["step"] = job.get("total", 1)
            elif typ == "error":
                # 오류는 진행 창 아래 결과 칸에 한 번만 보인다(기록에 또 넣지 않음)
                job.update(state="error", error=msg.get("msg", ""), need_user="")
    # 프로그램이 끝났는데 진행 중인 작업이 있으면 실패로
    with _lock:
        for j in _jobs.values():
            if j["state"] == "running":
                j.update(state="error", error="컴퓨존 창이 닫혀 작업이 끝났습니다.")


def _ensure_proc() -> subprocess.Popen:
    global _proc
    if _proc is not None and _proc.poll() is None:
        return _proc
    COMPUZONE_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    _proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "app.compuzone_cart_runner", str(COMPUZONE_PROFILE_DIR)],
        cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    threading.Thread(target=_reader, args=(_proc,), daemon=True).start()
    return _proc


# 컴퓨존 사용자 장바구니 이름은 글자 수 50자까지 저장된다(2026-11 실제 계정으로 확인: 영문 62자 → 50자로 잘림,
# 한글 36자 · 64바이트는 그대로 → 바이트가 아니라 글자 수). 그 안에 '거래처명 + 공백 + MMDDHHmm' 을 넣는다.
USER_BASKET_NAME_MAX = 50
_STAMP_LEN = 8  # MMDDHHmm


def user_basket_name(customer: str, when: datetime | None = None) -> str:
    """사용자 장바구니 이름: 견적서의 거래처명 + ' ' + MMDDHHmm. 예: '김진수아저씨 11211530'.
    거래처명은 컴퓨존 한도(USER_BASKET_NAME_MAX 글자)에 맞게 뒤를 자른다(시각은 늘 남긴다). 거래처명이 없으면 '견적'.
    컴퓨존은 이름을 EUC-KR 로 저장하므로 그 밖의 글자(이모지 등)는 빼고, 컴퓨존 화면이 이름을 HTML 에 그대로 넣으므로
    따옴표 · < > 도 뺀다(컴퓨존도 따옴표는 지운다). 공백이 여러 개면 하나로."""
    keep = []
    for ch in str(customer or ""):
        if ch in "'\"<>\\" or (not ch.isprintable() and not ch.isspace()):
            continue
        try:
            ch.encode("cp949")
        except UnicodeEncodeError:
            continue
        keep.append(" " if ch.isspace() else ch)
    name = " ".join("".join(keep).split()) or "견적"
    room = USER_BASKET_NAME_MAX - _STAMP_LEN - 1
    name = name[:room].rstrip()
    return f"{name} {(when or datetime.now()).strftime('%m%d%H%M')}"


def start(items: list[dict[str, Any]], label: str = "", customer: str = "") -> dict[str, Any]:
    """장바구니 담기 작업을 시작한다. items = [{pno, qty, category, name}], customer = 견적처 상호(사용자 장바구니 이름용)"""
    if not playwright_available():
        raise RuntimeError("Playwright 가 설치되어 있지 않습니다. install.bat 을 다시 실행해 주세요.")
    clean = []
    for it in items or []:
        try:
            pno = int(it.get("pno") or 0)
        except (TypeError, ValueError):
            continue
        if pno > 0:
            row = {"pno": pno, "qty": max(1, min(99, int(it.get("qty") or 1))),
                   "category": str(it.get("category") or "")[:40], "name": str(it.get("name") or "")[:200]}
            # 완제품 사양 변경(🧠 RAM 풀뱅크): 담기 전에 상품 페이지에서 고를 선택지 [{slot, this_prd_no, name}]
            opts = [{"slot": int(o["slot"]), "this_prd_no": str(o["this_prd_no"]), "name": str(o.get("name") or "")[:120]}
                    for o in (it.get("options") or []) if isinstance(o, dict) and str(o.get("slot", "")).isdigit()
                    and re.fullmatch(r"\d+_\d+", str(o.get("this_prd_no") or ""))]
            if opts:
                row["options"] = opts
            clean.append(row)
    if not clean:
        raise ValueError("담을 컴퓨존 상품이 없습니다.")
    acct = get_setting(ACCOUNT_KEY, {}) or {}
    with _lock:
        now = time.time()
        for k in [k for k, j in _jobs.items() if now - j["created"] > JOB_KEEP_SEC]:
            _jobs.pop(k, None)
        if any(j["state"] == "running" for j in _jobs.values()):
            raise RuntimeError("다른 장바구니 담기가 진행 중입니다. 끝난 뒤 다시 눌러 주세요.")
        job_id = uuid.uuid4().hex[:10]
        _jobs[job_id] = {"id": job_id, "label": label[:120], "state": "running", "step": 0, "total": len(clean) + 2,
                         "log": [], "need_user": "", "error": "", "result": None, "created": now, "items": len(clean)}
    proc = _ensure_proc()
    task = {"job": job_id, "user": acct.get("user") or "", "password": _password(), "items": clean,
            "group_name": user_basket_name(customer)}
    try:
        proc.stdin.write((json.dumps(task, ensure_ascii=False) + "\n").encode("utf-8"))  # type: ignore[union-attr]
        proc.stdin.flush()  # type: ignore[union-attr]
    except OSError as e:
        with _lock:
            _jobs[job_id].update(state="error", error=f"작업 프로그램을 시작하지 못했습니다: {e}")
    return status(job_id)


def status(job_id: str) -> dict[str, Any]:
    with _lock:
        j = _jobs.get(job_id)
        if not j:
            raise KeyError(job_id)
        return {k: (list(v) if isinstance(v, list) else v) for k, v in j.items() if k != "created"}


def stop_runner() -> None:
    """서버 종료 때: 작업 프로그램에 끝내라고 알리고, 안 끝나면 강제로 닫는다(그 Edge 는 shutdown_service 가 닫는다)."""
    global _proc
    p = _proc
    _proc = None
    if p is None or p.poll() is not None:
        return
    try:
        p.stdin.write(b'{"cmd":"quit"}\n')  # type: ignore[union-attr]
        p.stdin.flush()  # type: ignore[union-attr]
        p.wait(timeout=5)
    except Exception:
        try:
            p.kill()
        except Exception:
            pass
