# -*- coding: utf-8 -*-
"""판매관리 잠금(PIN). /api/sales/* 전체에 걸린다.

- PIN 은 솔트를 넣은 PBKDF2 해시로 DB(meta)에 둔다. 처음 정하기 · 잊었을 때 다시 정하기는 서버 PC 에서만 된다.
- 로그인 표시는 서버 메모리의 임의 토큰 + HttpOnly · SameSite=Strict 쿠키. 서버를 다시 켜면 다시 로그인한다.
- 앱 전체 CORS 가 열려 있으므로(allow_origins=*) 여기서 Origin · Host 를 따로 검사한다.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import re
import secrets
import socket
import threading
import time
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response

from app.sales import db

COOKIE = "cq_sales"
SESSION_SEC = 12 * 3600
FREE_TRIES = 5
_lock = threading.Lock()
_sessions: dict[str, float] = {}
_fails: dict[str, tuple[int, float]] = {}  # 접속 PC → (연속 실패 수, 다시 시도할 수 있는 시각)


def _hash(pin: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000).hex()


def is_local(request: Request) -> bool:
    """서버 PC 에서 온 요청인가(127.0.0.1 또는 자기 LAN 주소로 접속)."""
    client = request.client.host if request.client else ""
    if client in ("127.0.0.1", "::1"):
        return True
    server = request.scope.get("server")
    return bool(client and server and server[0] == client)


def check_origin(request: Request) -> None:
    host = (request.headers.get("host") or "").lower()
    name = (urlsplit(f"//{host}").hostname or "").lower()
    try:
        ipaddress.ip_address(name)
        ok = True
    except ValueError:
        ok = name in ("localhost", socket.gethostname().lower())  # 모르는 도메인으로 들어온 요청(DNS 바꿔치기)을 막는다
    origin = request.headers.get("origin")
    if not ok or (origin and urlsplit(origin).netloc.lower() != host):
        raise HTTPException(status_code=403, detail="다른 사이트에서 보낸 요청은 받지 않습니다.")


def logged_in(request: Request) -> bool:
    token = request.cookies.get(COOKIE) or ""
    with _lock:
        exp = _sessions.get(token, 0)
        if exp <= time.time():
            _sessions.pop(token, None)
            return False
        return True


def require(request: Request) -> None:
    check_origin(request)
    if not logged_in(request):
        raise HTTPException(status_code=401, detail="PIN 을 입력해 주세요.")


def has_pin() -> bool:
    with db.read() as c:
        return bool(db.get_meta(c, "pin_hash"))


def _clean_pin(pin: str) -> str:
    if not re.fullmatch(r"[0-9]{4,12}", pin):
        raise HTTPException(status_code=400, detail="PIN 은 숫자 4~12자리로 정해 주세요.")
    return pin


def _start_session(response: Response) -> None:
    token = secrets.token_urlsafe(32)
    with _lock:
        t = time.time()
        for k in [k for k, e in _sessions.items() if e <= t]:
            _sessions.pop(k)
        _sessions[token] = t + SESSION_SEC
    response.set_cookie(COOKIE, token, max_age=SESSION_SEC, httponly=True, samesite="strict", path="/api/sales")


def set_pin(request: Request, response: Response, pin: str) -> None:
    if not is_local(request):
        raise HTTPException(status_code=403, detail="PIN 은 프로그램을 실행한 서버 PC 에서만 정할 수 있습니다.")
    _clean_pin(pin)
    salt = secrets.token_hex(16)
    with db.write() as c:
        db.set_meta(c, "pin_salt", salt)
        db.set_meta(c, "pin_hash", _hash(pin, salt))
        db.audit(c, "PIN 변경", "auth", "")
    with _lock:
        _sessions.clear()  # PIN 을 바꾸면 다른 PC 의 로그인도 모두 풀린다
        _fails.clear()
    _start_session(response)


def login(request: Request, response: Response, pin: str) -> None:
    client = request.client.host if request.client else ""
    with _lock:
        count, until = _fails.get(client, (0, 0.0))
        wait = int(until - time.time()) + 1 if until > time.time() else 0
        if not wait:
            # 확인하기 전에 실패로 세어 둔다(동시에 여러 번 보내 횟수 제한을 피하지 못하게). 맞으면 지운다.
            count += 1
            lock_for = 0 if count < FREE_TRIES else min(3600, 60 * 2 ** (count - FREE_TRIES))
            _fails[client] = (count, time.time() + lock_for)
    if wait:
        raise HTTPException(status_code=429, detail=f"PIN 을 여러 번 틀렸습니다. {wait}초 뒤에 다시 시도하세요.")
    with db.read() as c:
        salt, want = db.get_meta(c, "pin_salt"), db.get_meta(c, "pin_hash")
    if not want or not hmac.compare_digest(_hash(pin, salt), want):
        raise HTTPException(status_code=401, detail="PIN 이 맞지 않습니다.")
    with _lock:
        _fails.pop(client, None)
    _start_session(response)


def logout(request: Request, response: Response) -> None:
    with _lock:
        _sessions.pop(request.cookies.get(COOKIE) or "", None)
    response.delete_cookie(COOKIE, path="/api/sales")
