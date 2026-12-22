"""메인 창의 [판매처리] → 서버 PC 의 판매관리 창으로 넘길 거래명세서 하나를 잠깐 들고 있는다.

판매관리 창은 브라우저 프로필이 달라 메인 창이 직접 말을 걸 수 없다. 이미 열려 있으면 주소로도 넘길 수 없어 서버를 거친다.
"""

from __future__ import annotations

import threading
import time

KEEP_SEC = 600  # 처음 열 때 PIN 을 입력하는 시간까지
_lock = threading.Lock()
_item: tuple[str, float] = ("", 0.0)


def put(stmt_id: str) -> None:
    """빈 값(그냥 [판매관리]로 연 경우)이면 전에 넘긴 것을 지운다."""
    global _item
    with _lock:
        _item = (stmt_id[:80], time.time())


def take() -> str:
    global _item
    with _lock:
        stmt_id, at = _item
        _item = ("", 0.0)
    return stmt_id if time.time() - at < KEEP_SEC else ""
