/* 🎨 메모장 · 계산기 창 색 바꾸기 버튼(.pastel-btn) — 누를 때마다 파스텔 5색을 차례로 바꾼다.
 * 화면 색만 바꾸는 독립 파일: <html data-pastel="1~5"> 만 정하고 색은 style.css 의 "창 색" 블록이 맡는다.
 * memo.js · calc.js 의 변수 · 함수를 쓰지 않고 서버도 부르지 않는다. 고른 색은 창마다(전용 프로필) localStorage 에 기억한다.
 * 오른쪽 클릭 = 원래 색(메모장: 연분홍, 계산기: 앱 테마).
 */
(function () {
  "use strict";
  const NAMES = ["연분홍", "살구", "민트", "하늘", "라벤더"];
  const root = document.documentElement;
  const isMemo = root.classList.contains("memo-html");
  const KEY = isMemo ? "memoPastel" : "calcPastel";
  let cur = 0; // 0 = 원래 색

  function apply(n) {
    cur = n >= 1 && n <= NAMES.length ? n : 0;
    if (cur) root.dataset.pastel = String(cur);
    else delete root.dataset.pastel;
    const btn = document.querySelector(".pastel-btn");
    if (btn) btn.title = `창 색 바꾸기 — 지금: ${cur ? NAMES[cur - 1] : "원래 색"} (${NAMES.join(" → ")} 순환, 오른쪽 클릭: 원래 색)`;
  }
  function pick(n) {
    apply(n);
    try { localStorage.setItem(KEY, String(cur)); } catch (_) {}
  }

  let saved = 0;
  try { saved = Number(localStorage.getItem(KEY)) || 0; } catch (_) {}
  apply(saved); // <head> 에서 바로 칠해 색이 번쩍이지 않게

  document.addEventListener("DOMContentLoaded", () => {
    const btn = document.querySelector(".pastel-btn");
    if (!btn) return;
    apply(cur);
    // 메모장의 원래 색이 1번(연분홍)과 같으므로 첫 클릭은 2번으로
    btn.addEventListener("click", () => pick(((cur || (isMemo ? 1 : 0)) % NAMES.length) + 1));
    btn.addEventListener("contextmenu", (e) => { e.preventDefault(); pick(0); });
    // 누르는 동안 글 쓰던 칸 · 계산기 키 입력의 포커스를 빼앗지 않는다
    btn.addEventListener("mousedown", (e) => e.preventDefault());
  });
})();
