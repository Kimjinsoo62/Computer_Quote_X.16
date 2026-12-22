/* 판매관리 공통: 잠금 · API · 창 · 거래처 고르기 · 탭. 화면은 money.js(장부) · service.js(보증 · AS)가 SL.tabs 에 등록한다.
 * 규칙: 이모지를 쓰지 않는다. 창은 바깥을 눌러도 닫히지 않고 Esc 는 맨 위 창 하나만 닫는다. */
"use strict";
const SL = { tabs: {}, setup: null, tab: "home" };
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
const h = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const won = (n) => Number(n || 0).toLocaleString("ko-KR");
const num = (v) => { const n = Number(String(v ?? "").replace(/[,\s]/g, "")); return Number.isFinite(n) ? Math.round(n) : 0; };
const ymd = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const today = () => ymd(new Date());
const opts = (map, cur) => Object.entries(map).map(([k, v]) => `<option value="${h(k)}"${String(k) === String(cur) ? " selected" : ""}>${h(v)}</option>`).join("");
const table = (heads, rows, empty) => rows.length
  ? `<table class="sl-table"><thead><tr>${heads.map((x) => (x.startsWith(">") ? `<th class="r">${x.slice(1)}</th>` : `<th>${x}</th>`)).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table>`
  : `<div class="sl-empty">${empty}</div>`;

// ── API ──
let busy = 0;
async function api(path, method = "GET", body) {
  busy += 1; $("#slBusy").classList.add("on");
  try {
    const res = await fetch(path.startsWith("/api/") ? path : `/api/sales${path}`, {
      method, cache: "no-store", headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
    const data = await res.json().catch(() => ({}));
    if (res.ok) return data;
    const d = data.detail;
    const err = new Error(typeof d === "string" ? d : d?.message || `처리하지 못했습니다(${res.status}).`);
    err.status = res.status; err.code = d?.code;
    if (res.status === 401 && path !== "/login") { showLock(); err.locked = true; }
    throw err;
  } catch (e) {
    if (e instanceof TypeError) throw new Error("서버에 연결하지 못했습니다. 프로그램이 켜져 있는지 확인해 주세요.");
    throw e;
  } finally { busy -= 1; if (!busy) $("#slBusy").classList.remove("on"); }
}
let toastTimer;
function toast(msg) { const t = $("#slToast"); t.textContent = msg; t.classList.add("on"); clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove("on"), 2600); }

async function download(params, btn) {
  const old = btn?.textContent; if (btn) { btn.disabled = true; btn.textContent = "만드는 중"; }
  busy += 1; $("#slBusy").classList.add("on");
  try {
    const res = await fetch(`/api/sales/download?${new URLSearchParams(params)}`);
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "파일을 만들지 못했습니다.");
    const name = decodeURIComponent((res.headers.get("Content-Disposition") || "").split("filename*=UTF-8''")[1] || `sales.${params.fmt}`);
    const a = document.createElement("a"); a.href = URL.createObjectURL(await res.blob()); a.download = name; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 60000);
  } catch (e) { alert(e.message); } finally { busy -= 1; if (!busy) $("#slBusy").classList.remove("on"); if (btn) { btn.disabled = false; btn.textContent = old; } }
}

// ── 창 ── save 가 있으면 [저장] 버튼. save 가 false 를 돌려주면 창을 닫지 않는다.
function modal({ title, body, size = "", save, saveText = "저장", extra = "", onOpen }) {
  const back = document.activeElement;
  const el = document.createElement("div");
  el.className = "sl-modal"; el.setAttribute("role", "dialog"); el.setAttribute("aria-modal", "true"); el.setAttribute("aria-label", title);
  el.innerHTML = `<form class="sl-dialog ${size}" autocomplete="off" novalidate><header><h2>${h(title)}</h2><button type="button" class="btn btn-outline btn-sm" data-close>닫기</button></header>
    <div class="sl-body">${body}</div><footer><span class="sl-err" role="alert"></span>${extra}${save ? `<button type="submit" class="btn btn-primary btn-sm">${saveText}</button>` : ""}</footer></form>`;
  document.body.append(el);
  const form = $("form", el), err = $(".sl-err", el);
  el.close = () => { closeDrop(); el.remove(); if (back?.isConnected) back.focus(); };
  el.fail = (e) => { err.textContent = e.message || e; };
  $("[data-close]", el).onclick = el.close;
  // Enter 로는 저장하지 않는다: 바코드 스캐너가 시리얼 끝에 Enter 를 보내므로 저장은 버튼으로만 한다
  form.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || !e.target.matches("input, select")) return;
    e.preventDefault();
    if (e.target.matches("[data-scan]") && e.target.value.trim() && !/,\s*$/.test(e.target.value)) e.target.value += ", ";
  });
  let sending = false;
  form.onsubmit = async (e) => {
    e.preventDefault();
    if (!save || sending) return;
    sending = true; err.textContent = ""; const b = $("[type=submit]", form); b.disabled = true;
    try { if ((await save(el)) !== false) el.close(); } catch (x) { if (!x.locked) el.fail(x); } finally { sending = false; b.disabled = false; }
  };
  onOpen?.(el);
  ($("[autofocus]", el) || $(".sl-body input:not([type=hidden]), .sl-body select, .sl-body textarea", el) || $("[data-close]", el)).focus();
  return el;
}
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if (drop) { closeDrop(); return; }
  $$(".sl-modal").pop()?.close();
});
/** 변경 기록의 JSON 을 "명세서 TS-1 · 합계 1,000" 처럼 풀어 쓴다 */
const logText = (l) => { let d = l.detail; try { const o = JSON.parse(d); if (o && typeof o === "object") d = Object.entries(o).map(([k, v]) => `${k} ${typeof v === "number" ? won(v) : typeof v === "object" ? JSON.stringify(v) : v}`).join(" · "); } catch (_) {} return `${l.at} ${l.action} ${d}`; };
/** 창 안의 name= 칸을 모아 준다(체크칸은 true/false) */
const values = (el) => Object.fromEntries($$("[name]", el).filter((x) => x.type !== "radio" || x.checked).map((x) => [x.name, x.type === "checkbox" ? x.checked : x.value.trim()]));
// 금액 칸: 쉼표 자동
document.addEventListener("input", (e) => {
  const el = e.target;
  if (!el.matches?.("input.won")) return;
  const raw = el.value, neg = raw.trim().startsWith("-") ? "-" : "", digits = raw.replace(/\D/g, "").slice(0, 12), tail = raw.length - el.selectionEnd;
  el.value = digits ? neg + Number(digits).toLocaleString("ko-KR") : neg;
  const pos = Math.max(0, el.value.length - tail); el.setSelectionRange(pos, pos);
}, true);

// ── 거래처 고르기 ── <input data-cust> 에 고른 거래처 id 를 dataset.id 로 둔다. 글자를 고치면 id 가 지워진다.
let drop = null;
function closeDrop() { drop?.remove(); drop = null; }
const custName = (id) => SL.setup.customers.find((c) => c.id === id)?.name || "";
const custField = (id = "", name = "") => `<input data-cust data-id="${h(id)}" value="${h(name || custName(id))}" placeholder="상호 · 담당자 · 전화로 찾기" />`;
const custId = (el) => $("[data-cust]", el)?.dataset.id || "";
function setCust(inp, c) { inp.value = c.name; inp.dataset.id = c.id; closeDrop(); inp.dispatchEvent(new CustomEvent("cust", { bubbles: true })); }
function openDrop(inp) {
  closeDrop();
  const q = inp.value.trim().toLowerCase(), digits = q.replace(/\D/g, "");
  const all = SL.setup.customers;
  const score = (c) => { const n = c.name.toLowerCase(); return n.startsWith(q) ? 0 : n.includes(q) ? 1 : (c.manager || "").toLowerCase().includes(q) || (digits.length >= 4 && (c.phone || "").replace(/\D/g, "").includes(digits)) ? 2 : 9; };
  const hits = (q ? all.map((c) => [score(c), c]).filter((x) => x[0] < 9).sort((a, b) => a[0] - b[0]).map((x) => x[1]) : all).slice(0, 40);
  drop = document.createElement("div"); drop.className = "sl-drop";
  drop.innerHTML = hits.map((c, i) => `<button type="button" tabindex="-1" data-i="${i}">${h(c.name)}<span>${h([c.manager, c.phone].filter(Boolean).join(" "))}</span></button>`).join("")
    + (q && !all.some((c) => c.name.toLowerCase() === q) ? `<button type="button" tabindex="-1" data-new>"${h(inp.value.trim())}" 새 거래처로 등록</button>` : "");
  if (!drop.innerHTML) { drop = null; return; }
  const r = inp.getBoundingClientRect();
  Object.assign(drop.style, { left: `${r.left}px`, minWidth: `${Math.max(r.width, 280)}px` });
  document.body.append(drop);
  const below = innerHeight - r.bottom; drop.style.top = below > 200 || below > r.top ? `${r.bottom + 2}px` : `${Math.max(4, r.top - drop.offsetHeight - 2)}px`;
  drop.onmousedown = async (e) => {
    e.preventDefault(); const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.i) { setCust(inp, hits[b.dataset.i]); return; }
    try { const { customer: c } = await api("/api/customers", "POST", { name: inp.value.trim() }); SL.setup.customers.unshift(c); setCust(inp, c); toast("거래처를 등록했습니다."); } catch (x) { alert(x.message); }
  };
}
document.addEventListener("input", (e) => { if (e.target.matches?.("[data-cust]")) { e.target.dataset.id = ""; openDrop(e.target); } });
document.addEventListener("focusin", (e) => { if (e.target.matches?.("[data-cust]") && !e.target.dataset.id) openDrop(e.target); else if (!e.target.matches?.("[data-cust]")) closeDrop(); });
document.addEventListener("focusout", (e) => { if (e.target.matches?.("[data-cust]")) closeDrop(); });
document.addEventListener("keydown", (e) => {
  if (!drop || !e.target.matches?.("[data-cust]")) return;
  const list = $$("button", drop); let i = list.findIndex((b) => b.classList.contains("on"));
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault(); list[i]?.classList.remove("on"); i = (i + (e.key === "ArrowDown" ? 1 : i < 0 ? 0 : -1) + list.length) % list.length; list[i].classList.add("on"); list[i].scrollIntoView({ block: "nearest" });
  } else if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); (list[i] || (list[0].dataset.i && !list[1]?.dataset.i ? list[0] : null))?.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true })); }
});

// ── 기간 고르기 ── 탭끼리 같은 기간을 쓴다
const monthOf = (k) => { const d = new Date(); return [ymd(new Date(d.getFullYear(), d.getMonth() + k, 1)), ymd(new Date(d.getFullYear(), d.getMonth() + k + 1, 0))]; };
SL.range = monthOf(0);
const RANGES = { today: ["오늘", () => [today(), today()]], month: ["이번 달", () => monthOf(0)], prev: ["지난달", () => monthOf(-1)], all: ["전체", () => [SL.setup.start_date || "2000-01-01", `${new Date().getFullYear() + 1}-12-31`]] };
const rangeBar = () => `<span class="sl-seg">${Object.entries(RANGES).map(([k, [n, f]]) => `<button type="button" data-range="${k}" class="${f().join() === SL.range.join() ? "active" : ""}">${n}</button>`).join("")}</span>
  <input type="date" data-from aria-label="시작일" value="${SL.range[0]}" /> ~ <input type="date" data-to aria-label="끝일" value="${SL.range[1]}" />`;
const rangeQ = () => `start=${SL.range[0]}&end=${SL.range[1]}`;
function bindRange(el, reload) {
  $$("[data-range]", el).forEach((b) => (b.onclick = () => { SL.range = RANGES[b.dataset.range][1](); reload(); }));
  $$("[data-from], [data-to]", el).forEach((x) => (x.onchange = () => { const a = $("[data-from]", el).value, b = $("[data-to]", el).value; if (a && b && a <= b) { SL.range = [a, b]; reload(); } }));
}

// ── 잠금 · 탭 ──
async function showLock() {
  $$(".sl-modal").forEach((m) => m.remove()); closeDrop();
  $("#slTabs").classList.add("hidden"); $("#slLock").classList.add("hidden");
  const st = await api("/state").catch((e) => ({ error: e.message }));
  const main = $("#slMain");
  if (st.error) { main.innerHTML = `<div class="sl-box sl-lock"><h2>연결할 수 없음</h2><p>${h(st.error)}</p></div>`; return; }
  if (!st.has_pin && !st.local) { main.innerHTML = `<div class="sl-box sl-lock"><h2>PIN 이 아직 없습니다</h2><p>프로그램을 실행한 서버 PC 에서 판매관리를 열어 PIN 을 먼저 정해 주세요.</p></div>`; return; }
  const draw = (making) => {
    main.innerHTML = `<form class="sl-box sl-lock"><h2>${making ? "PIN 정하기" : "PIN 입력"}</h2>
      <p class="sl-mut">${making ? "숫자 4~12자리. 다른 PC 에서 열 때도 이 PIN 을 씁니다." : "매출 · 잔액이 보이는 화면이라 잠겨 있습니다."}</p>
      <input type="password" inputmode="numeric" maxlength="12" aria-label="PIN" autocomplete="off" />
      ${making ? `<input type="password" inputmode="numeric" maxlength="12" aria-label="PIN 한 번 더" placeholder="한 번 더" autocomplete="off" />` : ""}
      <span class="sl-red" role="alert"></span><button class="btn btn-primary">${making ? "정하고 시작" : "열기"}</button>
      ${!making && st.local ? `<button type="button" class="sl-link" data-forgot>PIN 을 잊었으면 다시 정하기 (이 서버 PC 에서만)</button>` : ""}</form>`;
    const [a, b] = $$("input", main); a.focus();
    if ($("[data-forgot]", main)) $("[data-forgot]", main).onclick = () => { if (confirm("새 PIN 을 정합니다. 다른 PC 의 로그인은 모두 풀립니다.")) draw(true); };
    $("form", main).onsubmit = async (e) => {
      e.preventDefault(); const say = (m) => { $(".sl-red", main).textContent = m; };
      if (making && a.value !== b.value) { say("두 번 적은 PIN 이 다릅니다."); return; }
      try { await api(making ? "/pin" : "/login", "POST", { pin: a.value }); await start(); } catch (x) { say(x.message); a.select?.(); }
    };
  };
  draw(!st.has_pin);
}
async function loadSetup() { SL.setup = await api("/setup"); }
// ── 메인 창의 [판매처리] ── 서버 PC 는 서버가 들고 있는 것을, 다른 PC 는 주소(?confirm=) · postMessage 로 받는다
let handing = false;
async function takeHandoff(id = "") {
  if (handing || !SL.setup || $(".sl-lock") || (!id && document.hidden)) return;
  handing = true;
  try {
    if (!id && ["127.0.0.1", "localhost"].includes(location.hostname)) {
      const res = await fetch("/api/sales/handoff", { cache: "no-store" }).catch(() => null);
      if (res?.ok) id = (await res.json()).statement_id;
    }
    if (!id) return;
    await loadSetup(); // 방금 등록된 거래처까지
    if (!SL.setup.start_date) {
      await go("setup");
      alert("거래명세서는 저장되어 있습니다.\n매출로 확정하려면 먼저 도입일을 정해 주세요. 정한 뒤 매출 탭의 확정 대기에서 이어서 할 수 있습니다.");
      return;
    }
    if (!$(".sl-modal")) await go("sales"); // 적던 창이 있으면 그 위에 띄운다
    await openConfirm(id);
  } catch (e) { if (!e.locked) alert(e.message); } finally { handing = false; }
}
addEventListener("focus", () => takeHandoff());
document.addEventListener("visibilitychange", () => takeHandoff());
setInterval(() => takeHandoff(), 2000);
addEventListener("message", (e) => { if (e.origin !== location.origin || !e.data?.saleStatement) return; if (!SL.setup || $(".sl-lock")) SL.confirmLater = e.data.saleStatement; else takeHandoff(e.data.saleStatement); });

async function start() {
  await loadSetup();
  $("#slTabs").classList.remove("hidden"); $("#slLock").classList.remove("hidden");
  await go(SL.tab);
  const later = SL.confirmLater; SL.confirmLater = "";
  takeHandoff(later);
}
let drawNo = 0;
/** 탭을 그린다. 늦게 온 응답이 다른 탭을 덮지 않게 번호로 확인한다. */
async function go(tab = SL.tab) {
  SL.tab = tab; const no = ++drawNo;
  $$("#slTabs button").forEach((b) => { b.classList.toggle("active", b.dataset.tab === tab); b.setAttribute("aria-current", b.dataset.tab === tab ? "page" : "false"); });
  const el = document.createElement("div"); el.style.display = "contents";
  try { await SL.tabs[tab](el); } catch (e) { if (e.locked) return; el.innerHTML = `<div class="sl-note">${h(e.message)}</div>`; }
  if (no !== drawNo) return;
  $("#slMain").replaceChildren(el);
}
const needStart = () => (SL.setup.start_date > today() ? `<div class="sl-note">도입일이 ${h(SL.setup.start_date)}이라 그날부터 매출 · 입출금 · 매입을 넣을 수 있습니다. 시작 잔액과 보증 대장 · AS 는 지금 쓸 수 있습니다.</div>` : SL.setup.start_date ? "" : `<div class="sl-note">도입일이 아직 없습니다. 매출 · 입출금 · 매입을 쓰려면 <button type="button" class="sl-link" onclick="go('setup')">설정</button>에서 도입일과 시작 잔액을 넣어 주세요. 보증 대장과 AS 는 바로 쓸 수 있습니다.</div>`);
SL.boot = () => {
  SL.confirmLater = new URLSearchParams(location.search).get("confirm") || "";
  if (SL.confirmLater) history.replaceState(null, "", "/sales"); // 새로 고칠 때 다시 열리지 않게
  $("#slTabs").onclick = (e) => { const b = e.target.closest("[data-tab]"); if (b) go(b.dataset.tab); };
  $("#slLock").onclick = async () => { await api("/logout", "POST").catch(() => {}); showLock(); };
  $("#slTheme").onclick = () => { const light = document.documentElement.dataset.theme === "light"; if (light) delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = "light"; try { localStorage.setItem("appTheme", light ? "dark" : "light"); } catch (_) {} };
  $("#slTabs").classList.add("hidden"); $("#slLock").classList.add("hidden");
  api("/state").then((s) => (s.logged_in ? start() : showLock())).catch(() => showLock());
};
