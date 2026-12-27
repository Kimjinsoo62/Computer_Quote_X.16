# -*- coding: utf-8 -*-
"""서버가 켜져 있는데 접속만 받지 않게 되는 문제를 막는다(Windows).

Windows 의 asyncio(ProactorEventLoop)는 접속을 받는 순간 상대가 끊으면(WinError 64 등) 'Accept failed on a socket' 을
찍고 **듣는 소켓을 닫아 버린다**. 서버 프로세스는 살아 있지만 다시는 접속을 받지 않는다. 앱을 켜는 동안 화면 · 확인
스크립트가 접속했다 끊는 일이 흔해 실제로 생겼다. 끊긴 접속 하나는 건너뛰고 다음 접속을 계속 기다리게 한다.
서버가 듣기 시작하기 전(앱 startup)에 install() 을 부른다. uvicorn 버전 · 실행 옵션과 상관없이 동작한다.
"""
from __future__ import annotations

import asyncio

SLOW_AFTER = 5000  # 이만큼 잇달아 실패하면(소켓 고장) CPU 를 다 쓰지 않게 쉬어 가며 다시 한다


def install() -> bool:
    """지금 도는 이벤트 루프에 적용한다. 다른 종류의 루프(이 문제가 없음)면 False."""
    loop = asyncio.get_running_loop()
    proactor = getattr(loop, "_proactor", None)
    accept = getattr(proactor, "accept", None)
    if accept is None or getattr(proactor, "_accept_guarded", False):
        return False

    async def keep_accepting(listener):
        failed = 0
        while True:
            try:
                return await accept(listener)
            except OSError:
                failed += 1
                if listener.fileno() == -1:  # 서버가 끝나는 중
                    raise
                await asyncio.sleep(0 if failed < SLOW_AFTER else 0.2)

    def quiet(loop, context):
        """끊긴 접속마다 서버 창에 긴 오류가 찍히지 않게 한다(이미 건너뛴 것). 나머지 오류는 그대로 알린다."""
        coro = getattr(context.get("future"), "get_coro", lambda: None)()
        if isinstance(context.get("exception"), OSError) and getattr(coro, "__name__", "") == "accept_coro":
            return
        (before or type(loop).default_exception_handler)(loop, context)

    before = loop.get_exception_handler()
    loop.set_exception_handler(quiet)
    proactor.accept = lambda listener: loop.create_task(keep_accepting(listener))
    proactor._accept_guarded = True
    return True
