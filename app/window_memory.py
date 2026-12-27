# -*- coding: utf-8 -*-
"""앱 창의 마지막 크기 · 위치를 이어 쓴다.

Edge/Chrome 은 창을 옮기거나 크기를 바꾸면 프로필의 Preferences 에 적어 둔다. 그런데 명령줄로 여는 --app 창은 그것을 되살리지
않으므로(확인함) 여기서 읽어 --window-size · --window-position 으로 다시 넘긴다. 적힌 값이 없는 첫 실행만 기본 크기로 연다.
메인창은 START.bat 이 `python -m app.window_memory <프로필> <주소>` 로 같은 값을 받는다(한 줄에 인자 하나, 없으면 빈 출력).
컴퓨존 장바구니 창(일반 창)은 브라우저가 스스로 되살린다 → 있는지만 본다.
"""
from __future__ import annotations

import ctypes
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

STEP = 4  # 화면 배율 125 · 150 · 175% 에서도 픽셀로 딱 떨어지는 단위. 맞추지 않으면 반올림 때문에 열 때마다 1~2픽셀씩 커진다
MIN_W, MIN_H = 200, 200  # 이보다 작으면 잘못 적힌 값으로 본다


def _browser_prefs(profile: Path | str) -> dict:
    try:
        data = json.loads((Path(profile) / "Default" / "Preferences").read_text(encoding="utf-8"))
        return data.get("browser") or {}
    except (OSError, ValueError, AttributeError):
        return {}


def _on_screen(x: int, y: int, w: int) -> bool:
    """제목 표시줄 가운데가 지금 화면 안인가(모니터를 뗀 뒤 창이 화면 밖에 열리지 않게)."""
    try:
        left, top, width, height = (ctypes.windll.user32.GetSystemMetrics(n) for n in (76, 77, 78, 79))  # 모니터 전체
    except (AttributeError, OSError):
        return True
    return left <= x + w // 2 < left + width and top - 20 <= y < top + height - 40


def window_args(profile: Path | str, url: str) -> list[str]:
    """이 프로필의 url 창을 마지막 모습으로 여는 인자. 저장된 것이 없으면 [].

    브라우저는 '호스트_경로'를 점으로 나눈 자리에 적는다(주소 뒤 ?… 는 빠짐)."""
    parts = urlsplit(url)
    node = _browser_prefs(profile).get("app_window_placement")
    for key in f"{parts.hostname}_{parts.path or '/'}".split("."):
        node = node.get(key) if isinstance(node, dict) else None
    try:
        x, y = int(node["left"]), int(node["top"])
        w, h = int(node["right"]) - x, int(node["bottom"]) - y
    except (KeyError, TypeError, ValueError):
        return []
    x, y, w, h = (n // STEP * STEP for n in (x, y, w, h))
    if node.get("maximized"):
        return ["--start-maximized"]  # 크기를 같이 주면 브라우저가 최대화를 무시한다
    if w < MIN_W or h < MIN_H:
        return []
    out = [f"--window-size={w},{h}"]
    if _on_screen(x, y, w):
        out.append(f"--window-position={x},{y}")
    return out


def has_window_placement(profile: Path | str) -> bool:
    """일반 창(--app 아님) — 컴퓨존 장바구니 창."""
    return "right" in (_browser_prefs(profile).get("window_placement") or {})


if __name__ == "__main__":
    print("\n".join(window_args(sys.argv[1], sys.argv[2])))
