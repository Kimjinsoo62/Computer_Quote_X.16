const fmt = (n) => n.toLocaleString("ko-KR") + "원";

const tierClass = {
  entry: "tier-entry",
  standard: "tier-standard",
  pro: "tier-pro",
  expert: "tier-expert",
  "expert-5080": "tier-expert",
  "expert-5090": "tier-expert-5090",
  premium: "tier-expert",
  iworks: "tier-standard",
  recommend: "tier-pro",
  "game-s": "tier-standard",
  "game-p": "tier-expert",
  price: "tier-standard",
  "custom-low": "tier-entry",
  "custom-mid": "tier-standard",
  "custom-high": "tier-expert-5090",
};

let currentStore = "compuzone"; // "compuzone" | "apple"
let quoteData = null;
let activeTab = 0;
let currentCat = "ai";
// 메인창 상단 추가 품목: 고른 상품(세팅비는 입력 금액)이 있으면 O. 서버 app_settings.json quote_extras 에서 읽는다(applyQuoteExtras)
let includeMonitor = false;
let includeKeyboard = false;
let includeRam32 = false; // 🧠 RAM: 카드(완제품 상품 번호)마다 고른 메모리가 하나라도 있으면 true. 서버는 저장된 카드별 선택을 늘 적용한다
let includeSetup = false;
let quoteDataCat = ""; // quoteData 가 어느 견적 분류(currentCat)의 목록인지
let quoteExtras = {}; // {monitor:{name,pno,price}, keyboard, setup:{price}, ram:{카드 상품번호: {mode:"add"|"change", …}}}
let showUnitPrices = true; // 기본: 품목별 단가·금액 표시
const CONSUMER_MARGIN_PERCENT = 30;
let quoteMarginPercent = CONSUMER_MARGIN_PERCENT; // 컴퓨존 기본: 총액의 30% 소비자견적
let hasLoadedOnce = false;
let quoteInfo = null; // 견적처/공급자 정보 (서버 저장)
let currentTrId = null; // 현재 작업내역서 ID

// 견적 대분류 🏪 완제품의 소분류 (syncCzNav)
const PRODUCT_CATS = ["ai", "premium", "iworks", "recommend"];
let lastProductCat = "ai"; // 🏪 완제품을 다시 누르면 마지막에 본 소분류를 연다

// 금액대로 찾기
let lastPriceQuery = null; // {min_price, max_price, type} 원 단위
let priceTargetType = "assembled"; // 금액대로 찾기 대상: "assembled" | "notebook"
let resultView = "card"; // "card" | "list"

// 용도별 맞춤자동견적 (컴퓨존 추천 부품 3종 동시 산출)
let customBuilderMeta = null; // /api/custom-quote/options 응답
let customState = {
  usage: "game",
  games: [], // 게임 · 작업 프로그램은 미리 골라 두지 않는다(사용자가 직접 고름)
  apps: [],
  resolution: "FHD",
  target_fps: 144,
  boost: false,
  budget_manwon: 0,
  cpu_vendor: "auto",
  gpu_vendor: "auto",
  ram_gb: 0,
  ssd_gb: 0,
  color: "auto",
  mem_type: "auto", // 메모리 타입 "auto" | "DDR4" | "DDR5"
  detailOpen: true, // 용도를 고르면 게임 · 작업 세부 선택을 펼쳐 둔다
  overrides: {}, // { "custom-low": {"CPU": pno, ...}, ... }
  swapTier: "", // 부품 교체 패널을 연 견적의 tier_key ("" = 닫힘)
  swapCompatOnly: true, // 교체 후보를 호환 부품만 보여 줄지
};
let lastCustomQuery = null;

// CTO 관련 상태
let activeCtoTierKey = null;
let activeCtoIndex = null;
let currentCtoOptions = [];
let baseQuoteForCto = null;
let ctoLive = null; // 공식몰 구성하기 API 응답 {options, total, base_total, selected, parts}. 없으면 비교 옵션 방식

function isAppleQuote(q) {
  return currentStore === "apple" || (q && String(q.price_source || "").startsWith("apple"));
}

function hasLiveCto(q) {
  if (q?.cto_live) return true;
  const groups = q?.cto_groups;
  return Array.isArray(groups) && groups.some((g) => (g.options || g.choices || []).length >= 2);
}

function isMacCategory(cat) {
  return ["apple_macbook", "apple_imac", "apple_macmini", "apple_macstudio", "apple_all"].includes(cat);
}

function ceilToManwon(n) {
  const v = Number(n) || 0;
  if (v === 0) return 0;
  const unit = 10000;
  if (v > 0) return Math.ceil(v / unit) * unit;
  return -Math.ceil(Math.abs(v) / unit) * unit;
}

function shouldCeilManwon() {
  if (currentStore === "apple") return false;
  return currentStore === "compuzone" && quoteMarginPercent > 0;
}

function displayAmount(n, q) {
  const v = Number(n) || 0;
  if (currentStore === "apple" || isAppleQuote(q)) return v;
  return shouldCeilManwon() ? ceilToManwon(v) : v;
}

function activeMarginPercent() {
  return currentStore === "compuzone" ? quoteMarginPercent : 0;
}

function markedUpAmount(n, percent) {
  const v = Number(n) || 0;
  return percent > 0 ? Math.round(v * (100 + percent) / 100) : v;
}

// 메인창에서 고른 모니터 · 키.마는 전체 마진(C·25·20…) 대신 ③ 줄 공용 마진율(quoteExtras.margin)을 쓴다.
// 서버 quote_engine.separate_margin_of · apply_quote_margin 과 같은 규칙이다.
const ROUNDING_DISCOUNT_NAME = "단수 조정 할인"; // 서버 quote_engine.ROUNDING_DISCOUNT_NAME 과 같게
const CUSTOM_EXTRA_CATEGORY = "추가품목"; // 서버 quote_info.CUSTOM_EXTRA_CAT 와 같게
const SEPARATE_MARGIN_KINDS = { "모니터": "monitor", "키보드마우스": "keyboard" };

function separateMarginOf(p) {
  if (p.category === CUSTOM_EXTRA_CATEGORY && p.qty > 0) return 0; // 📌 사용자 추가 품목: 적은 금액 그대로(마진 · 올림 없음)
  const kind = SEPARATE_MARGIN_KINDS[p.category];
  if (!kind || !quoteExtras[kind] || !p.pno || !(p.qty > 0)) return null;
  return Number(quoteExtras.margin) || 0;
}

/** 별도 마진 단가: 만원 올림 없이 실제 금액(원 미만만 사사오입). 서버 separate_margin_unit 과 같다 */
function separateMarginUnit(unitPrice, m) {
  const n = (Number(unitPrice) || 0) * (100 + Math.max(0, Number(m) || 0));
  return n >= 0 ? Math.floor((n + 50) / 100) : -Math.floor((-n + 50) / 100);
}

function displayTotal(q) {
  if (isAppleQuote(q)) return Number(q.total) || 0;
  let sepCost = 0;
  let sepShown = 0;
  (q.parts || []).forEach((p) => {
    const m = separateMarginOf(p);
    if (m == null) return;
    sepCost += (Number(p.unit_price) || 0) * p.qty;
    sepShown += separateMarginUnit(p.unit_price, m) * p.qty;
  });
  const base = markedUpAmount((Number(q.total) || 0) - sepCost, activeMarginPercent());
  return (shouldCeilManwon() ? ceilToManwon(base) : base) + sepShown;
}

/**
 * 표시용 품목 목록. 마진을 합계뿐 아니라 품목 단가에도 배분하고,
 * 만원 단위 올림으로 생긴 잔액은 번들할인 행이 흡수하고, 그 행이 없으면 할인 행을 새로 넣어 품목합 = 합계를 맞춘다
 * (서버 quote_engine.reconcile_parts_to_total 과 같은 규칙).
 * Apple 정품 견적은 올림/반올림 없이 공홈 단가 그대로 표시한다.
 */
function displayParts(q) {
  if (isAppleQuote(q)) {
    return q.parts.map((p) => {
      const unit = Number(p.unit_price) || 0;
      return { ...p, unit_price: unit, amount: p.qty > 0 ? unit * p.qty : 0 };
    });
  }
  const pct = activeMarginPercent();
  const rows = q.parts.map((p) => {
    const m = separateMarginOf(p);
    const unit = m == null ? displayAmount(markedUpAmount(p.unit_price, pct)) : separateMarginUnit(p.unit_price, m);
    return { ...p, unit_price: unit, amount: p.qty > 0 ? unit * p.qty : 0 };
  });

  const diff = displayTotal(q) - rows.reduce((sum, r) => sum + r.amount, 0);
  if (diff !== 0) {
    const disc = rows.filter((r) => r.category === "할인").pop();
    if (disc) {
      disc.amount += diff;
      disc.unit_price = disc.amount;
    } else if (pct > 0 && diff < 0) {
      // 번들할인 행이 없는 견적(맞춤자동견적 등): 만원 올림으로 품목합이 넘치는 만큼 할인 행을 넣는다
      rows.push({ no: rows.length + 1, category: "할인", name: ROUNDING_DISCOUNT_NAME, qty: 1, unit_price: diff, amount: diff, pno: 0 });
    }
  }
  return rows;
}

function marginKindLabel(m) {
  if (m === CONSUMER_MARGIN_PERCENT) return "소비자견적";
  if (m === 0) return "원가견적";
  return `마진 ${m}% 견적`;
}

function badgeClass(tierKey) {
  const key = String(tierKey);
  if (key.startsWith("macbook") || key.startsWith("imac") ||
      key.startsWith("macmini") || key.startsWith("macstudio") ||
      key.startsWith("ipad") || key.startsWith("iphone") ||
      key.startsWith("apple")) {
    return "tier-apple";
  }
  if (key.startsWith("game-s")) return tierClass["game-s"];
  if (key.startsWith("game-p")) return tierClass["game-p"];
  if (key.startsWith("price")) return tierClass.price;
  return tierClass[key] || tierClass[key.split("-")[0]] || "";
}

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

const LOADING_TEXT_COMPUZONE = "컴퓨존에서 실시간 견적 수집 중…";
const LOADING_TEXT_APPLE = "애플 공식홈페이지에서 검색 중…";

function setLoadingMessage(text) {
  const el = $("#loading")?.querySelector("p");
  if (el) el.textContent = text;
}

function loadingMessageFor(cat) {
  const key = String(cat || "");
  if (currentStore === "apple" || key.startsWith("apple_") || key === "apple") {
    return LOADING_TEXT_APPLE;
  }
  return LOADING_TEXT_COMPUZONE;
}

function updateEmptyStateCopy() {
  const p = $("#emptyState p");
  if (!p) return;
  if (currentStore === "apple") {
    p.innerHTML =
      "상단 <strong>MacBook · iMac · Mac mini · Mac Studio · iPad & iPhone</strong> 버튼을 눌러<br />애플 공식홈페이지에서 현재 판매 제품을 불러오세요.";
  } else {
    p.innerHTML =
      "상단 <strong>🏪 완제품 · 🛠️ 맞춤자동견적 · 💵 금액대별 견적</strong> 중 하나를 골라<br />컴퓨존 실시간 견적을 불러오세요.";
  }
}

function escapeHtml(str) {
  if (str == null) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

function show(el) {
  if (!el) return;
  el.classList.remove("hidden");
  el.setAttribute("aria-hidden", "false");
}
function hide(el) {
  if (!el) return;
  el.classList.add("hidden");
  el.setAttribute("aria-hidden", "true");
}

// 화면 가운데 처리 중 팝업 (Excel 생성·CTO 옵션·시세 검색·링크 준비·업데이트 대기 등)
let busyDepth = 0;
function showBusy(text) {
  busyDepth += 1;
  const t = $("#busyText");
  if (t) t.textContent = text;
  show($("#busyBox"));
}
function setBusyText(text) {
  const t = $("#busyText");
  if (t) t.textContent = text;
}
function hideBusy() {
  busyDepth = Math.max(0, busyDepth - 1);
  if (!busyDepth) hide($("#busyBox"));
}

/** 서버에서 파일을 받아 저장. 생성하는 동안 처리 상태 창을 보여 준다. */
async function downloadWithBusy(url, options = {}, fallbackName = "download.xlsx", label = "Excel 파일 생성 중…") {
  showBusy(label);
  try {
    const res = await fetch(url, options);
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `파일 생성 실패 (${res.status})`);
    }
    const cd = res.headers.get("Content-Disposition") || "";
    const star = cd.match(/filename\*=UTF-8''([^;]+)/i);
    const plain = cd.match(/filename="([^"]+)"/i);
    const name = star ? decodeURIComponent(star[1]) : plain ? plain[1] : fallbackName;
    if (res.headers.get("X-Archive-Id")) loadQuoteArchive();
    const blob = await res.blob();
    const href = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = href;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(href), 1000);
    return true;
  } catch (e) {
    alert("다운로드 오류: " + e.message);
    return false;
  } finally {
    hideBusy();
  }
}

/** 📥 내려받기: 누른 버튼 아래에 PDF · Excel · CSV 를 고르는 작은 목록을 띄운다. 모든 서류가 같이 쓴다. */
function closeFormatMenu() {
  document.querySelector(".fmt-menu")?.remove();
}

function openFormatMenu(btn, pick) {
  const again = document.querySelector(".fmt-menu")?._btn === btn;
  closeFormatMenu();
  if (again) return;
  const menu = document.createElement("div");
  menu.className = "fmt-menu";
  menu._btn = btn;
  menu.innerHTML = `
    <button type="button" data-ib-skip data-fmt="pdf"><b>PDF</b> 인쇄 모양 그대로</button>
    <button type="button" data-ib-skip data-fmt="xlsx"><b>Excel</b> 고쳐 쓰는 서식 파일</button>
    <button type="button" data-ib-skip data-fmt="csv"><b>CSV</b> 재가공용 텍스트 표</button>`;
  menu.addEventListener("click", (e) => {
    const fmt = e.target.closest("[data-fmt]")?.dataset.fmt;
    if (!fmt) return;
    closeFormatMenu();
    pick(fmt);
  });
  document.body.appendChild(menu);
  const r = btn.getBoundingClientRect();
  const below = r.bottom + 2 + menu.offsetHeight <= window.innerHeight;
  menu.style.top = `${below ? r.bottom + 2 : r.top - 2 - menu.offsetHeight}px`;
  menu.style.left = `${Math.max(4, Math.min(r.left, window.innerWidth - menu.offsetWidth - 4))}px`;
  menu.querySelector("button").focus();
}

document.addEventListener("pointerdown", (e) => {
  const menu = document.querySelector(".fmt-menu");
  if (menu && !menu.contains(e.target) && !menu._btn.contains(e.target)) closeFormatMenu();
}, true);
document.addEventListener("scroll", closeFormatMenu, true);
window.addEventListener("resize", closeFormatMenu);
// 목록이 떠 있으면 Esc 는 목록만 닫는다(아래 창은 그대로)
window.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || !document.querySelector(".fmt-menu")) return;
  e.stopImmediatePropagation();
  closeFormatMenu();
}, true);

const FMT_LABELS = { pdf: "PDF", xlsx: "Excel", csv: "CSV" };

/** 저장된 서류 · 작성 중인 거래명세서 · 작업내역서를 고른 형식으로 받는다. doc = {kind, id | record} (서버 _resolve_doc) */
function downloadDoc(doc, fmt) {
  return downloadWithBusy("/api/doc/download", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...doc, fmt }),
  }, `서류.${fmt}`, `${FMT_LABELS[fmt]} 파일 만드는 중…`);
}

function openCoupangSearch(keyword, event) {
  if (event) {
    event.preventDefault();
    event.stopPropagation();
  }
  const q = String(keyword || "").trim();
  if (!q) return;

  const fallback = `https://www.coupang.com/np/search?component=&q=${encodeURIComponent(q)}&channel=user`;
  window.open(fallback, "_blank", "noopener");
}

let usedMarketLinks = { keyword: "", bunjang_url: "", joongna_url: "" };

function looksAppleModel(model) {
  const text = String(model || "");
  const lower = text.toLowerCase();
  return lower.startsWith("apple") || /맥북|아이맥|맥미니|맥 미니|맥스튜디오|맥 스튜디오|아이패드|아이폰|애플/.test(text);
}

function usedSearchKeyword(model, cpu, gpu, kind) {
  if (looksAppleModel(model)) return String(model || "").trim();
  if (kind === "notebook") {
    /* 서버(used_market.notebook_keyword) 실패 시 폴백: 사양 괄호 앞 제품명 */
    return String(model || "").replace(/★[^★]*★|※[^※]*※/g, " ").replace(/^\s*\[([^\]]+)\]/, "$1 ")
      .split(/[(\[]/)[0].replace(/\s+/g, " ").trim();
  }
  /* 조립PC는 CPU + 그래픽카드만 사용 (모델명 폴백 없음) */
  const parts = [cpu, gpu].map(s => String(s || "").trim()).filter(Boolean);
  return parts.join(" ");
}

function usedSearchButtonAttrs(q) {
  const apple = isAppleQuote(q);
  const cpu = apple ? "" : encodeURIComponent(quotePartName(q, "CPU") || "");
  const vga = apple ? "" : encodeURIComponent(quotePartName(q, "그래픽카드") || "");
  const kind = String(q.tier_key || "").startsWith("notebook-") ? "notebook" : "";
  return `data-keyword="${encodeURIComponent(q.model || "")}" data-cpu="${cpu}" data-vga="${vga}" data-kind="${kind}"`;
}

function fallbackUsedLinks(model, cpu, gpu, kind) {
  const keyword = usedSearchKeyword(model, cpu, gpu, kind);
  if (!keyword) return { keyword: "", bunjang_url: "", joongna_url: "" };
  return {
    keyword,
    bunjang_url: `https://m.bunjang.co.kr/search/products?order=score&q=${encodeURIComponent(keyword)}`,
    joongna_url: `https://web.joongna.com/search/${encodeURIComponent(keyword)}`,
  };
}

async function openUsedMarketDirect(source, market, event) {
  if (event) {
    event.preventDefault();
    event.stopPropagation();
  }
  let model = "";
  let cpu = "";
  let gpu = "";
  let kind = "";
  if (source && source.dataset) {
    model = decodeURIComponent(source.dataset.keyword || "");
    cpu = decodeURIComponent(source.dataset.cpu || "");
    gpu = decodeURIComponent(source.dataset.vga || "");
    kind = source.dataset.kind || "";
  } else {
    model = String(source || "").trim();
  }
  if (!model && !cpu && !gpu) return;
  let links = fallbackUsedLinks(model, cpu, gpu, kind);
  showBusy("중고 시세 검색어 준비 중…");
  try {
    const params = new URLSearchParams();
    if (model) params.set("q", model);
    if (cpu) params.set("cpu", cpu);
    if (gpu) params.set("gpu", gpu);
    if (kind) params.set("kind", kind);
    const res = await fetch(`/api/used/links?${params.toString()}`);
    const data = await res.json().catch(() => ({}));
    if (res.ok && data.bunjang_url) {
      links = {
        keyword: data.keyword || links.keyword,
        bunjang_url: data.bunjang_url,
        joongna_url: data.joongna_url || links.joongna_url,
      };
    }
  } catch (_) {
    /* 키워드 API 실패 시 CPU/그래픽카드로 만든 검색어를 그대로 쓴다 */
  } finally {
    hideBusy();
  }
  const url = market === "joongna" ? links.joongna_url : links.bunjang_url;
  if (url) window.open(url, "_blank", "noopener,noreferrer");
}

window.openUsedMarketDirect = openUsedMarketDirect;

// ---------- 다나와 비슷한 PC 찾기 (CPU · 그래픽카드 · RAM · SSD 기준) · 쿠팡 검색 ----------
// 완제품 PC 에는 모니터·키보드·세팅비가 없으므로 본체 금액끼리 비교한다.
const SIMILAR_NON_BODY = ["모니터", "키보드마우스", "초기 세팅비", "기술지원"];
const SIMILAR_STORES = {
  danawa: { label: "다나와", icon: "🔍", api: "/api/danawa/similar", unit: "다나와 최저가" },
};
const danawaModal = $("#danawaModal");

function quoteBodyPrice(q) {
  if (!q.parts?.length) return displayTotal(q); // 노트북 견적은 품목 없이 합계만 있다
  return displayParts(q)
    .filter((p) => !SIMILAR_NON_BODY.includes(p.category))
    .reduce((sum, p) => sum + (Number(p.amount) || 0), 0);
}

function similarChip(label, state) {
  const mark = state === "exact" ? "✓" : (state === "near" ? "≈" : "✗");
  return `<span class="dn-chip dn-${state || "none"}">${label} ${mark}</span>`;
}

function fmtCapacity(gb) {
  if (!gb) return "-";
  return gb >= 1024 && gb % 1024 === 0 ? `${gb / 1024}TB` : `${gb}GB`;
}

function renderSimilarModal(store, q, data) {
  const conf = SIMILAR_STORES[store];
  const base = data.base || {};
  const basePrice = Number(base.price) || 0;
  $("#danawaTitle").textContent = `${conf.icon} ${conf.label} 비슷한 PC (CPU · 그래픽카드 · RAM · SSD 기준)`;
  $("#danawaBase").innerHTML = `
    <div><strong>컴퓨존 기준</strong> · ${escapeHtml(q.model || "")}</div>
    <div class="dn-base-spec">
      CPU <b>${escapeHtml(base.cpu || "-")}</b> · 그래픽 <b>${escapeHtml(base.gpu || "-")}</b> ·
      RAM <b>${fmtCapacity(base.ram_gb)}</b> · SSD <b>${fmtCapacity(base.ssd_gb)}</b> ·
      ${base.notebook ? "노트북 금액" : "본체 금액"} <b>${basePrice ? fmt(basePrice) : "-"}</b>
      ${base.notebook ? "" : '<span class="dn-note">(모니터·키보드·세팅비 제외)</span>'}
    </div>
    <div class="dn-base-query">${conf.label} 검색어: ${escapeHtml(data.query || "")}
      <a href="${escapeHtml(data.search_url || "#")}" target="_blank" rel="noopener">${conf.label}에서 더 보기 ↗</a></div>`;

  const items = data.items || [];
  if (!items.length) {
    $("#danawaList").innerHTML = `<p class="dn-empty">${conf.label}에서 비슷한 PC를 찾지 못했습니다. 위 링크로 직접 검색해 보세요.</p>`;
  } else {
    $("#danawaList").innerHTML = `
      <table class="dn-table">
        <thead><tr><th>#</th><th></th><th>제품 / 사양</th><th>일치</th><th>${conf.unit}</th><th>컴퓨존 대비</th></tr></thead>
        <tbody>${items.map((it, idx) => {
          const price = Number(it.price) || 0;
          const diff = price && basePrice ? price - basePrice : null;
          const diffText = diff === null ? "-" : `${diff > 0 ? "+" : ""}${diff.toLocaleString("ko-KR")}원`;
          const diffClass = diff === null ? "" : (diff > 0 ? "dn-up" : "dn-down");
          return `
          <tr>
            <td class="dn-rank">${idx + 1}</td>
            <td class="dn-thumb">${it.image ? `<img src="${escapeHtml(it.image)}" alt="" loading="lazy" referrerpolicy="no-referrer" />` : ""}</td>
            <td class="dn-name">
              <a href="${escapeHtml(it.url)}" target="_blank" rel="noopener">${escapeHtml(it.name)}</a>
              <div class="dn-spec">${escapeHtml(it.spec || "")}</div>
            </td>
            <td class="dn-match">${similarChip("CPU", it.match?.cpu)}${similarChip("GPU", it.match?.gpu)}${similarChip("RAM", it.match?.ram)}${similarChip("SSD", it.match?.ssd)}</td>
            <td class="dn-price">${price ? fmt(price) : "가격없음"}</td>
            <td class="dn-diff ${diffClass}">${diffText}</td>
          </tr>`;
        }).join("")}</tbody>
      </table>`;
  }
  show(danawaModal);
}

async function openSimilarCompare(store, index, event) {
  if (event) {
    event.preventDefault();
    event.stopPropagation();
  }
  const conf = SIMILAR_STORES[store];
  const q = quoteData?.quotes?.[index];
  if (!conf || !q) return;
  const params = quoteSpecParams(q);
  params.set("price", String(quoteBodyPrice(q)));
  showBusy(`${conf.label}에서 사양이 비슷한 PC 찾는 중…`);
  try {
    const res = await fetch(`${conf.api}?${params.toString()}`);
    const data = await res.json().catch(() => ({}));
    const detail = data.detail;
    if (!res.ok) throw new Error((detail && (detail.message || detail)) || `${conf.label} 검색에 실패했습니다.`);
    renderSimilarModal(store, q, data);
  } catch (e) {
    alert(e.message || `${conf.label} 검색에 실패했습니다.`);
  } finally {
    hideBusy();
  }
}

/** 견적의 CPU · 그래픽카드 · RAM · SSD 품명(노트북은 모델명)을 비교 · 검색 API 파라미터로 */
function quoteSpecParams(q) {
  const part = (cat) => (q.parts || []).find((p) => p.category === cat);
  const mem = part("메모리");
  const ssd = part("SSD");
  return new URLSearchParams({
    cpu: quotePartName(q, "CPU") || "",
    gpu: quotePartName(q, "그래픽카드") || "",
    ram: mem?.name || "",
    ram_qty: String(mem?.qty || 1),
    ssd: ssd?.name || "",
    ssd_qty: String(ssd?.qty || 1),
    model: q.model || "",
  });
}

/** 🛒 쿠팡: CPU · 그래픽카드 검색어로 쿠팡 일반 검색 페이지를 연다(파트너스 API 는 쓰지 않는다). */
async function openCoupangSpecSearch(index, event) {
  if (event) {
    event.preventDefault();
    event.stopPropagation();
  }
  const q = quoteData?.quotes?.[index];
  if (!q) return;
  let url = "";
  showBusy("쿠팡 검색어 준비 중…");
  try {
    const res = await fetch(`/api/coupang/link?${quoteSpecParams(q).toString()}`);
    const data = await res.json().catch(() => ({}));
    if (res.ok) url = data.search_url || "";
  } catch (_) {
    /* 검색어를 못 만들면 모델명으로 검색한다 */
  } finally {
    hideBusy();
  }
  if (url) window.open(url, "_blank", "noopener");
  else openCoupangSearch(q.model);
}

window.openSimilarCompare = openSimilarCompare;
window.openCoupangSpecSearch = openCoupangSpecSearch;
$("#danawaClose")?.addEventListener("click", () => hide(danawaModal));

function renderSummaryCards(quotes) {
  const container = $("#summaryCards");
  if (!container) return;

  container.innerHTML = quotes.map((q, i) => summaryCardHtml(q, i)).join("");
  bindSummaryCardEvents(container);
}

function isAppleLiveSource(src) {
  const s = String(src || "");
  return s.startsWith("apple_official") || s === "apple_cto";
}

function summaryCardHtml(q, i) {
  const apple = isAppleQuote(q);
  const liveApple = isAppleLiveSource(q.price_source);
  const sourceClass = q.price_source === "live" || liveApple ? "source-live" : "source-fallback";
  const sourceText = q.price_source === "live"
    ? "● 실시간 수집"
    : (liveApple
      ? (q.price_source === "apple_official_snapshot"
        ? "● Apple 공식몰 스냅샷"
        : (q.price_source === "apple_cto" ? "● Apple 공식몰 + CTO" : "● Apple 공식몰 현재 판매가"))
      : "● 기본가/캐시");
  return `
    <div class="summary-card ${apple ? "is-apple" : ""} ${i === activeTab ? "active" : ""}" data-index="${i}">
      <span class="tier-badge ${badgeClass(q.tier_key)}">${q.tab_label || q.tier}</span>
      <h3>${escapeHtml(q.model)}</h3>
      <p class="model">${escapeHtml(q.description)}</p>
      <div class="price-row">
        <div class="price">${fmt(displayTotal(q))}</div>
        ${q.url ? `
        <div class="price-row-btns">
          ${apple ? "" : `
          <a href="https://www.compuzone.co.kr/" target="_blank" rel="noopener" class="btn btn-sm btn-compuzone" title="컴퓨존 메인 페이지를 엽니다" onclick="event.stopPropagation()">
            ⚡ 컴퓨존
          </a>`}
          <a href="/api/image?redirect=1&url=${encodeURIComponent(imageSourceUrl(q))}" target="_blank" rel="noopener" class="btn btn-sm btn-image" title="원본 페이지의 대표 이미지를 새 창으로 봅니다" onclick="event.stopPropagation()">
            🖼️ 이미지
          </a>
        </div>` : ""}
      </div>
      <p class="source ${sourceClass}">
        ${sourceText}
      </p>
      ${apple ? appleCardActionsHtml(q, i) : compuzoneCardActionsHtml(q, i)}
    </div>`;
}

/** Apple 카드 버튼 줄 (예전 그대로: 구입하기 · CTO · 쿠팡검색 · 번개장터 · 중고나라 · 엑셀 견적서 · 거래명세서). */
function appleCardActionsHtml(q, i) {
  const coupangKeyword = encodeURIComponent(q.model);
  return `
      <div class="card-actions">
        <a href="${q.url}" target="_blank" rel="noopener" class="btn btn-sm btn-buy" onclick="event.stopPropagation()">
          🛍️ 구입하기 ↗
        </a>
        ${hasLiveCto(q) ? `
        <button type="button" class="btn btn-sm btn-cto btn-open-cto" data-index="${i}" data-tierkey="${q.tier_key}" onclick="event.stopPropagation()">
          ⚙️ 사양 CTO 수정
        </button>` : ""}
        <button type="button" class="btn btn-sm btn-coupang btn-coupang-search" data-keyword="${coupangKeyword}" onclick="openCoupangSearch(decodeURIComponent(this.dataset.keyword), event)">
          🛒 쿠팡검색 ↗
        </button>
        <button type="button" class="btn btn-sm btn-bunjang" ${usedSearchButtonAttrs(q)} onclick="openUsedMarketDirect(this, 'bunjang', event)">
          ⚡ 번개장터
        </button>
        <button type="button" class="btn btn-sm btn-joongna" ${usedSearchButtonAttrs(q)} onclick="openUsedMarketDirect(this, 'joongna', event)">
          🟢 중고나라
        </button>
        <button type="button" class="btn btn-sm btn-excel-one" data-index="${i}" title="폼1~8 썸네일을 보고 하나를 골라 이 항목만 그 서식으로 받습니다">
          📥 엑셀 견적서
        </button>
        <button type="button" class="btn btn-sm btn-outline btn-statement-one" data-index="${i}" title="이 견적의 품목 · 금액(화면에 보이는 마진 적용가)으로 납품용 거래명세표(위아래 두 벌)를 만듭니다">
          🧾 거래명세서
        </button>${wbCardButtonsHtml(q, i)}
      </div>`;
}

// 컴퓨존 카드: 늘 보이는 것은 [📄 견적서 만들기] · [🧺 장바구니] 두 개, 나머지(상품상세 · 시세 비교 · 중고 · 거래명세서)는 [⋯] 안.
// false 로 바꾸면 ⋯ 없이 모든 버튼을 한 줄에 다 보여 준다(예전처럼).
const CARD_MORE_COLLAPSED = true;

function compuzoneCardActionsHtml(q, i) {
  const main = `
        <button type="button" class="btn btn-sm btn-primary btn-excel-one btn-card-main" data-index="${i}" title="서식을 골라(마지막에 쓴 서식이 먼저 열림) 이 견적의 견적서를 받거나 메일로 보냅니다">
          📄 견적서 만들기
        </button>
        <button type="button" class="btn btn-sm btn-cz-cart btn-card-main" title="저장한 컴퓨존 계정으로 로그인해 이 견적의 상품을 컴퓨존 장바구니에 담고 장바구니를 보여 줍니다" onclick="startCompuzoneCart(${i}, event)">
          🧺 장바구니
        </button>${wbCardButtonsHtml(q, i)}`;
  const more = `
        <a href="${q.url}" target="_blank" rel="noopener" class="btn btn-sm btn-buy" onclick="event.stopPropagation()" title="컴퓨존 상품 상세 페이지를 엽니다">
          🛍️ 상품상세 ↗
        </a>
        <button type="button" class="btn btn-sm btn-danawa" title="컴퓨존 사양(CPU · 그래픽카드 · RAM · SSD)과 가장 비슷한 다나와 완제품 PC를 찾습니다" onclick="openSimilarCompare('danawa', ${i}, event)">
          🔍 다나와
        </button>
        <button type="button" class="btn btn-sm btn-coupang" title="CPU · 그래픽카드 검색어로 쿠팡 검색 페이지를 엽니다" onclick="openCoupangSpecSearch(${i}, event)">
          🛒 쿠팡 ↗
        </button>
        <button type="button" class="btn btn-sm btn-bunjang" ${usedSearchButtonAttrs(q)} onclick="openUsedMarketDirect(this, 'bunjang', event)">
          ⚡ 번개장터
        </button>
        <button type="button" class="btn btn-sm btn-joongna" ${usedSearchButtonAttrs(q)} onclick="openUsedMarketDirect(this, 'joongna', event)">
          🟢 중고나라
        </button>
        <button type="button" class="btn btn-sm btn-outline btn-statement-one" data-index="${i}" title="이 견적의 품목 · 금액(화면에 보이는 마진 적용가)으로 납품용 거래명세표(위아래 두 벌)를 만듭니다">
          🧾 거래명세서
        </button>`;
  if (!CARD_MORE_COLLAPSED) return `<div class="card-actions">${main}${more}</div>`;
  return `
      <div class="card-actions card-actions-main">${main}
        <button type="button" class="btn btn-sm btn-outline btn-card-more" data-ib-skip aria-expanded="false" title="⋯ 더보기 — 상품상세 · 다나와 · 쿠팡 · 번개장터 · 중고나라 · 거래명세서 버튼 줄을 펼치고 접습니다">⋯ 더보기</button>
      </div>
      <div class="card-actions card-more hidden">${more}
      </div>`;
}

// ---------- ⭐ 찜 · 📦 견적 바구니 (서버 app/wish_basket.py, data/basket/wish_basket.json) ----------
// 찜 = 상품을 찜할 때 모습(화면 가격)으로 기억, 바구니 = 여러 상품을 줄로 모아 📝 작성본 하나로.
// 견적 카드는 📄 견적서 만들기와 같은 견적서 Excel(기본 서식)을 서버에 남기고(stash=1) 그 품목 줄(items, 마진 적용 단가 ·
// 할인 줄 포함)을 함께 담는다. 바구니에서 펼치면 그 품목 그대로, 접으면 본체 1줄(견적 합계)로 작성본에 들어간다.
let wbState = { wish: [], basket: { rows: [], form: 1, title: "" } };
let wbTab = "wish";
let wbSaveTimer = null;
let wbSaveSeq = 0;
const WB_EXTRA_CAT = { monitor: "모니터", keyboard: "키보드마우스", ram: "메모리" };
const WB_EXTRA_ICON = { monitor: "🖥️ 모니터", keyboard: "⌨️ 키.마", ram: "🧠 RAM" };

/** 카드 한 장 → 찜 항목(row = 바구니에 담을 줄). 가격 · 품목은 지금 화면 견적서(마진 · 올림 · 할인 반영).
 * 담을 때 wbStashCard 가 서버 견적서(Excel)의 품목 · 합계로 바꾼다. */
function wbFromCard(i) {
  const q = quoteData?.quotes?.[i];
  if (!q) return null;
  const apple = isAppleQuote(q);
  const rows = displayParts(q);
  const total = rows.reduce((t, r) => t + (Number(r.amount) || 0), 0);
  const items = rows.filter((p) => String(p.name || "").trim())
    .map((p) => ({ category: p.category || "", name: p.name, qty: p.qty > 0 ? p.qty : 1, unit_price: p.qty > 0 ? p.unit_price : 0 }));
  const custom = quoteData?.engine === "custom_405_compuzone";
  const pno = !apple && !custom && q.product_no ? q.product_no : 0;
  const change = q.ram_pick?.mode === "change";
  const source = `${apple ? "🍎" : "💻"} ${q.tier || q.tab_label || ""}`.trim();
  return {
    key: pno ? `cz:${pno}${change ? `:${q.ram_pick.this_prd_no}` : ""}` : `${source}|${q.model}|${total}`,
    kind: "card",
    source,
    name: q.model || "",
    price: total,
    margin: apple ? "공식가" : `마진 ${activeMarginPercent()}%`,
    cz_pno: pno,
    // 사양 변경 RAM 은 합계에 컴퓨존 차액이 들어가 상품 페이지 가격과 다르므로 서버가 찜할 때 다시 읽는다(0)
    cz_price: pno && !change ? (compuzoneCartItems(i).items[0]?.price || 0) : 0,
    url: q.url || "",
    row: { category: apple ? (items[0]?.category || "제품") : "컴퓨터", name: q.model || "", qty: 1, unit_price: total, items, expand: true, pno, source },
  };
}

/** 카드 견적서를 📄 견적서 만들기와 같은 Excel(마지막에 쓴 서식)로 서버에 남기고, 그 품목 · 합계 · 파일을 항목에 붙인다 */
async function wbStashCard(i, w) {
  const form = EXCEL_FORM_LABELS[defaultFormNo] ? defaultFormNo : 1;
  const res = await fetch(`/api/download/excel?${excelQueryParams(i)}&forms=${form}&stash=1`);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `견적서를 만들지 못했습니다 (${res.status})`);
  const total = Number(data.total) || w.price;
  return {
    ...w,
    price: total,
    row: { ...w.row, unit_price: total, items: data.items?.length ? data.items : w.row.items,
      file: data.file || "", filename: data.filename || "", form: Number(data.form) || form },
  };
}

function wbItemsText(items) {
  return (items || []).map((s) => `${s.category ? `[${s.category}] ` : ""}${s.name}${s.qty > 1 ? ` ×${s.qty}` : ""}  ${fmt(s.qty * s.unit_price)}`).join("\n");
}

/** [💾 저장]: 그 줄을 🗂️ 견적서 목록에 넣는다 */
function wbSaveButton(ref) {
  return `<button type="button" class="btn btn-primary btn-xs" data-wb="save" ${ref} title="이 상품을 견적서로 ⚙️ 설정 → 🗂️ 견적서 목록에 저장합니다">💾 저장</button>`;
}

/** [👁️ 보기]: 담을 때 만든 견적서를 앱 안에서 연다. 다운로드 · Excel 열기는 그 화면에 있다. ref = 찜 id 또는 바구니 줄 번호 */
function wbViewButton(row, ref) {
  if (!row?.file && !row?.items?.length) return "";
  return `<button type="button" class="btn btn-outline btn-xs" data-wb="view" ${ref} title="담을 때 만든 견적서를 여기서 바로 봅니다. 내려받기(PDF · Excel · CSV) · 이메일은 열린 화면에 있습니다">👁️ 보기</button>`;
}

// ── 찜 · 바구니 견적서 보기 창 ──
let wbViewRow = null;
let wbViewUrl = "";
let wbViewSeq = 0;

function wbViewOpen() {
  const m = document.getElementById("wbViewModal");
  return !!m && !m.classList.contains("hidden");
}

function closeWbView() {
  wbViewSeq += 1;
  hide($("#wbViewModal"));
  $("#wbViewBody").innerHTML = "";
  if (wbViewUrl) URL.revokeObjectURL(wbViewUrl);
  wbViewUrl = "";
  wbViewRow = null;
}

/** 견적서 파일이 없거나(예전 방식) PDF 를 만들 수 없을 때(Excel 없음) 보여 주는 품목 표 */
function wbItemsTable(row) {
  const items = row.items || [];
  if (!items.length) return "";
  const total = items.reduce((t, s) => t + (s.qty || 1) * (Number(s.unit_price) || 0), 0);
  return `<table class="wb-table wb-view-table">
    <thead><tr><th>구분</th><th>품명</th><th>수량</th><th>단가</th><th>금액</th></tr></thead>
    <tbody>${items.map((s) => `<tr><td>${escapeHtml(s.category || "")}</td><td>${escapeHtml(s.name)}</td><td class="wb-num">${s.qty || 1}</td><td class="wb-num">${fmt(s.unit_price || 0)}</td><td class="wb-num">${fmt((s.qty || 1) * (s.unit_price || 0))}</td></tr>`).join("")}
    <tr><td></td><td><b>합계</b></td><td></td><td></td><td class="wb-num"><b>${fmt(total)}</b></td></tr></tbody></table>`;
}

async function openWbView(row) {
  if (!row) return;
  closeWbView();
  const seq = ++wbViewSeq;
  wbViewRow = row;
  $("#wbViewTitle").textContent = `👁️ 견적서 보기 — ${row.name || ""}`;
  $("#wbViewDownload").disabled = !row.file;
  $("#wbViewExcel").disabled = !row.file;
  $("#wbViewMail").disabled = !row.file;
  $("#wbViewSave").disabled = !row.file && !row.items?.length;
  const body = $("#wbViewBody");
  show($("#wbViewModal"));
  if (!row.file) {
    body.innerHTML = `<div class="fg-detail-msg">예전 방식으로 담아 견적서 파일이 없습니다. 담을 때 품목만 보여 줍니다.</div>${wbItemsTable(row)}`;
    return;
  }
  body.innerHTML = `<div class="fg-detail-msg">⏳ 견적서를 여는 중… (Excel → PDF)</div>`;
  try {
    const res = await fetch(`/api/wish-basket/file/${encodeURIComponent(row.file)}/pdf`);
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `미리보기 실패 (${res.status})`);
    }
    const blob = await res.blob();
    if (seq !== wbViewSeq) return; // 그 사이 창을 닫았거나 다른 견적서를 열었다
    wbViewUrl = URL.createObjectURL(blob);
    body.innerHTML = `<iframe class="fg-pdf" src="${wbViewUrl}#view=FitH" title="견적서"></iframe>`;
  } catch (e) {
    if (seq !== wbViewSeq) return;
    body.innerHTML = `<div class="fg-detail-msg fg-detail-err">⚠️ 견적서 화면을 만들지 못해 품목만 보여 줍니다: ${escapeHtml(e.message)}</div>${wbItemsTable(row)}`;
  }
}

$("#wbViewClose")?.addEventListener("click", closeWbView);
$("#wbViewDownload")?.addEventListener("click", (e) => {
  const id = wbViewRow?.file;
  if (id) openFormatMenu(e.currentTarget, (fmt) => downloadDoc({ kind: "basket", id }, fmt));
});
$("#wbViewSave")?.addEventListener("click", (e) => wbViewRow && wbSaveRow(wbViewRow, e.currentTarget));
$("#wbViewMail")?.addEventListener("click", () => {
  if (wbViewRow?.file) mailDoc({ kind: "basket", id: wbViewRow.file });
});
$("#wbViewExcel")?.addEventListener("click", async () => {
  if (!wbViewRow?.file) return;
  try {
    await wbCall(`/api/wish-basket/file/${encodeURIComponent(wbViewRow.file)}/open`, "POST");
  } catch (e) {
    alert("⚠️ " + e.message);
  }
});

/** 모니터 · 키.마 · RAM 고르기 목록의 한 상품 → 찜 항목. 가격은 목록에 보이는 단가(모니터 · 키.마는 M,K 마진 포함) */
function wbFromExtra(kind, it) {
  if (!it) return null;
  const m = kind === "ram" ? null : extraMarginPercent();
  const price = m == null ? ramQuoteAmount(it.price) : separateMarginUnit(it.price, m); // 목록에 보이는 금액과 같게
  return {
    key: `cz:${it.pno}`,
    kind: "extra",
    source: WB_EXTRA_ICON[kind] || kind,
    name: it.name,
    price,
    margin: `마진 ${m == null ? activeMarginPercent() : m}%`,
    cz_pno: Number(it.pno) || 0,
    cz_price: Number(it.price) || 0,
    url: it.url || "",
    row: { category: WB_EXTRA_CAT[kind] || "", name: it.name, qty: 1, unit_price: price, specs: [], pno: Number(it.pno) || 0, source: WB_EXTRA_ICON[kind] || "" },
  };
}

function wbWished(key) {
  return !!key && wbState.wish.some((w) => w.key === key);
}

function wbCardButtonsHtml(q, i) {
  return `
        <button type="button" class="btn btn-sm btn-outline btn-wish" data-index="${i}" data-ib-skip title="☆ 찜 — 이 상품을 지금 화면 가격 · 사양으로 ⭐ 찜 목록에 남깁니다(다시 누르면 빠짐)">☆ 찜</button>
        <button type="button" class="btn btn-sm btn-outline btn-basket-add" data-index="${i}" data-ib-skip title="📦 견적 바구니에 담기 — 본체 1줄(화면 가격) + 사양 줄. 바구니에서 여러 상품을 모아 작성본 한 장으로 만듭니다">📦 담기</button>`;
}

/** 화면의 ☆ 버튼들(카드 · 고르기 목록)을 지금 찜 목록에 맞춘다 */
function wbSyncWishButtons() {
  document.querySelectorAll(".btn-wish[data-index]").forEach((b) => {
    const on = wbWished(wbFromCard(Number(b.dataset.index))?.key);
    b.textContent = on ? "★ 찜" : "☆ 찜";
    b.classList.toggle("is-wished", on);
  });
  document.querySelectorAll(".cx-wish[data-pno]").forEach((b) => {
    const on = wbWished(`cz:${b.dataset.pno}`);
    b.textContent = on ? "★ 찜" : "☆ 찜";
    b.classList.toggle("is-wished", on);
  });
}

function wbBasketLines(rows = wbState.basket.rows || []) {
  return rows.reduce((n, r) => n + (r.items?.length && r.expand !== false ? r.items.length : 1), 0);
}

function wbSyncCounts() {
  const nw = wbState.wish.length;
  const nb = (wbState.basket.rows || []).length;
  [["#wishCount", nw], ["#basketCount", nb]].forEach(([sel, n]) => {
    const el = $(sel);
    if (!el) return;
    el.textContent = String(n);
    el.classList.toggle("hidden", !n);
  });
  if ($("#wbWishN")) $("#wbWishN").textContent = String(nw);
  if ($("#wbBasketN")) $("#wbBasketN").textContent = String(nb);
}

function wbApply(data, { render = true } = {}) {
  if (!data || !Array.isArray(data.wish)) return;
  wbState = { wish: data.wish, basket: { rows: [], form: 1, title: "", ...(data.basket || {}) } };
  wbSyncCounts();
  wbSyncWishButtons();
  if (render && wbOpen()) renderWb();
}

async function wbLoad() {
  try {
    const res = await fetch("/api/wish-basket", { cache: "no-store" });
    if (res.ok) wbApply(await res.json());
  } catch (_) { /* 서버가 아직 없으면 다음에 */ }
}

async function wbCall(url, method, body) {
  const res = await fetch(url, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

function wbFlash(btn, text) {
  if (!btn) return;
  const old = btn.textContent;
  btn.textContent = text;
  btn.disabled = true;
  setTimeout(() => { btn.textContent = old; btn.disabled = false; wbSyncWishButtons(); }, 1100);
}

/** cardIndex 를 주면(견적 카드) 담기 전에 견적서 Excel 을 만들어 붙인다 */
async function toggleWish(w, btn, cardIndex) {
  if (!w) return;
  const had = wbState.wish.find((x) => x.key === w.key);
  if (btn) btn.disabled = true;
  try {
    if (!had && cardIndex != null) w = await wbStashCard(cardIndex, w);
    wbApply(had ? await wbCall(`/api/wish/${encodeURIComponent(had.id)}`, "DELETE") : await wbCall("/api/wish", "POST", w));
  } catch (e) {
    alert("⚠️ 찜하지 못했습니다: " + e.message);
    return;
  } finally {
    if (btn) btn.disabled = false;
  }
  if (btn && !had) btn.classList.add("wish-pop");
  setTimeout(() => btn?.classList.remove("wish-pop"), 400);
}

async function addToBasket(rows, btn, cardIndex) {
  if (btn) btn.disabled = true;
  try {
    if (cardIndex != null) rows = [(await wbStashCard(cardIndex, wbFromCard(cardIndex))).row];
    wbApply(await wbCall("/api/basket/add", "POST", { rows }));
    wbFlash(btn, "✔ 담음");
  } catch (e) {
    if (btn) btn.disabled = false;
    alert("⚠️ 견적 바구니에 담지 못했습니다: " + e.message);
  }
}

// ── 찜 · 바구니 창 ──
const wbModal = $("#wishBasketModal");

function wbOpen() {
  const m = document.getElementById("wishBasketModal");
  return !!m && !m.classList.contains("hidden");
}

function openWishBasket(tab) {
  if (!wbModal) return;
  wbTab = tab || wbTab;
  show(wbModal);
  renderWb();
  wbLoad();
}

function renderWb() {
  document.querySelectorAll(".wb-tab").forEach((b) => {
    const on = b.dataset.wbTab === wbTab;
    b.classList.toggle("btn-primary", on);
    b.classList.toggle("btn-outline", !on);
  });
  document.querySelectorAll(".wb-panel").forEach((p) => p.classList.toggle("hidden", p.dataset.wbPanel !== wbTab));
  if (wbTab === "wish") renderWbWish();
  else renderWbBasket();
}

function wbChangeCell(w) {
  if (!w.cz_pno) return `<span class="wb-muted" title="맞춤자동견적 · Apple 은 상품 번호가 하나가 아니라 가격을 확인하지 않습니다">—</span>`;
  if (!w.checked_at) return `<span class="wb-muted">${w.cz_price ? `컴퓨존 ${fmt(w.cz_price)}` : "확인 전"}</span>`;
  if (!w.now_price) return `<span class="wb-warn" title="${escapeHtml(w.checked_at)} 확인">⚠️ 못 읽음(품절 · 판매 종료?)</span>`;
  if (!w.cz_price) return `지금 ${fmt(w.now_price)}`;
  const d = w.now_price - w.cz_price;
  const tag = d < 0 ? `<b class="wb-down">▼ ${fmt(-d)} 내림</b>` : d > 0 ? `<b class="wb-up">▲ ${fmt(d)} 올림</b>` : `<span class="wb-same">변동 없음</span>`;
  return `${tag}<div class="wb-muted" title="${escapeHtml(w.checked_at)} 확인">컴퓨존 ${fmt(w.cz_price)} → ${fmt(w.now_price)}</div>`;
}

function renderWbWish() {
  const tb = $("#wbWishRows");
  if (!tb) return;
  if (!wbState.wish.length) {
    tb.innerHTML = `<tr><td colspan="7" class="wb-empty">찜한 상품이 없습니다. 견적 카드나 모니터 · 키.마 · RAM 고르기 목록의 [찜] 버튼을 눌러 보세요.</td></tr>`;
    return;
  }
  tb.innerHTML = wbState.wish.map((w) => {
    const id = escapeHtml(w.id);
    const items = w.row?.items || [];
    return `
      <tr>
        <td>${escapeHtml(String(w.added_at || "").slice(0, 16))}</td>
        <td>${escapeHtml(w.source || "")}</td>
        <td class="wb-name" title="${escapeHtml(wbItemsText(items))}">${w.url ? `<a href="${escapeHtml(w.url)}" target="_blank" rel="noopener">${escapeHtml(w.name)}</a>` : escapeHtml(w.name)}${items.length ? ` <span class="wb-muted">· 견적서 ${items.length}줄</span>` : ""}</td>
        <td class="wb-num">${fmt(w.price)}<div class="wb-muted">${escapeHtml(w.margin || "")}</div></td>
        <td>${wbChangeCell(w)}</td>
        <td><input type="text" class="wb-note" data-id="${id}" value="${escapeHtml(w.note || "")}" maxlength="300" placeholder="메모 (예: ○○사 관심)" /></td>
        <td class="wb-act">${wbViewButton(w.row, `data-id="${id}"`)}
          ${wbSaveButton(`data-id="${id}"`)}
          <button type="button" class="btn btn-primary btn-xs" data-wb="put" data-id="${id}" title="이 상품을 📦 견적 바구니에 담습니다(찜할 때 가격)">📦 담기</button>
          <button type="button" class="btn btn-shutdown btn-xs" data-wb="unwish" data-id="${id}" title="찜 목록에서 뺍니다">✕ 빼기</button>
        </td>
      </tr>`;
  }).join("");
}

function renderWbBasket() {
  const b = wbState.basket;
  const sel = $("#wbForm");
  if (sel && !sel.childElementCount) {
    sel.innerHTML = Object.entries(EXCEL_FORM_LABELS).map(([n, l]) => `<option value="${n}">폼${n} · ${l}</option>`).join("");
  }
  if (sel) sel.value = String(b.form || 1);
  const ti = $("#wbTitleInp");
  if (ti && document.activeElement !== ti) ti.value = b.title || "";
  const cust = (quoteInfo?.customer_name || "").trim();
  $("#wbCust").textContent = `견적처: ${cust || "(지정 안 됨)"} — 메인창 ① 견적처가 작성본에 들어갑니다`;
  const tb = $("#wbBasketRows");
  const rows = b.rows || [];
  if (!rows.length) {
    tb.innerHTML = `<tr><td colspan="7" class="wb-empty">바구니가 비었습니다. 견적 카드 · 고르기 목록의 📦 담기, 찜 목록의 📦 담기, 또는 ➕ 빈 줄로 품목을 넣으세요.</td></tr>`;
  } else {
    tb.innerHTML = rows.map((r, i) => {
      const items = r.items || [];
      const quote = items.length > 0;
      const price = quote
        ? `<div class="wb-num" title="견적서 품목 합계(담을 때 마진 · 올림 · 할인 반영)">${fmt(r.unit_price || 0)}</div>`
        : `<input type="number" class="wb-in wb-in-num" data-k="unit_price" data-i="${i}" value="${r.unit_price || 0}" step="1000" title="할인 줄은 음수로 적습니다" />`;
      return `
      <tr data-i="${i}">
        <td><input type="text" class="wb-in" data-k="category" data-i="${i}" value="${escapeHtml(r.category || "")}" maxlength="40" /></td>
        <td><input type="text" class="wb-in wb-in-name" data-k="name" data-i="${i}" value="${escapeHtml(r.name || "")}" maxlength="200" />${r.source ? `<div class="wb-muted">${escapeHtml(r.source)}</div>` : ""}</td>
        <td><input type="number" class="wb-in wb-in-num" data-k="qty" data-i="${i}" value="${r.qty || 1}" min="1" max="999" /></td>
        <td>${price}</td>
        <td class="wb-num" data-amt="${i}">${fmt((r.qty || 1) * (r.unit_price || 0))}</td>
        <td title="${escapeHtml(quote ? wbItemsText(items) : "한 줄 품목")}">${quote ? `<label class="wb-spec"><input type="checkbox" data-k="expand" data-i="${i}" ${r.expand !== false ? "checked" : ""} /> ${items.length}줄</label>` : `<span class="wb-muted">-</span>`}</td>
        <td class="wb-act">${wbViewButton(r, `data-i="${i}"`)}
          ${wbSaveButton(`data-i="${i}"`)}
          <button type="button" class="btn btn-outline btn-xs" data-wb="up" data-i="${i}" ${i ? "" : "disabled"} title="위로">▲ 위</button>
          <button type="button" class="btn btn-outline btn-xs" data-wb="down" data-i="${i}" ${i < rows.length - 1 ? "" : "disabled"} title="아래로">▼ 아래</button>
          <button type="button" class="btn btn-shutdown btn-xs" data-wb="del" data-i="${i}" title="이 줄 빼기">✕ 빼기</button>
        </td>
      </tr>`;
    }).join("");
  }
  wbBasketTotals();
}

function wbBasketTotals() {
  const rows = wbState.basket.rows || [];
  const total = rows.reduce((t, r) => t + (Number(r.qty) || 1) * (Number(r.unit_price) || 0), 0);
  $("#wbTotal").textContent = fmt(total);
  const lines = wbBasketLines(rows);
  const st = $("#wbBasketStatus");
  st.textContent = `작성본 ${lines} / ${MQ_MAX_ROWS}줄`;
  st.classList.toggle("wb-warn", lines > MQ_MAX_ROWS);
  $("#wbToManual").disabled = !rows.length;
  $("#wbSaveAll").disabled = !rows.length;
  wbSyncCounts();
}

/** 바구니를 고친 뒤 잠깐 기다렸다 저장(입력 중 포커스를 잃지 않게 다시 그리지 않는다) */
function wbScheduleSave() {
  clearTimeout(wbSaveTimer);
  wbSaveTimer = setTimeout(wbSaveNow, 500);
}

async function wbSaveNow() {
  clearTimeout(wbSaveTimer);
  const seq = ++wbSaveSeq;
  const b = wbState.basket;
  try {
    const data = await wbCall("/api/basket", "PUT", { rows: b.rows, form: b.form, title: b.title });
    if (seq === wbSaveSeq) {
      // 서버가 정한 줄 id 만 받아 둔다(화면 칸은 그대로)
      (data.basket?.rows || []).forEach((r, i) => { if (b.rows[i]) b.rows[i].id = r.id; });
    }
  } catch (e) {
    $("#wbBasketStatus").textContent = "⚠️ 저장하지 못했습니다: " + e.message;
  }
}

/** 바구니 줄들 → 작성본 품목. 펼치기 ☑ 면 견적서 품목 그대로, 아니면 본체 1줄 */
function wbItemsOf(rows) {
  const items = [];
  (rows || []).forEach((r) => {
    if (!String(r.name || "").trim()) return;
    const n = Number(r.qty) || 1;
    if (r.items?.length && r.expand !== false) {
      r.items.forEach((s) => items.push({ category: s.category || "", name: s.name, qty: (s.qty || 1) * n, unit_price: Number(s.unit_price) || 0 }));
    } else {
      items.push({ category: r.category || "", name: r.name, qty: n, unit_price: Number(r.unit_price) || 0 });
    }
  });
  return items;
}

/** 작성본으로 저장할 내용(견적처 = 메인창 ① 견적처). 저장할 수 없으면 안내하고 null */
function wbManualBody(rows, form, title) {
  const items = wbItemsOf(rows);
  if (!items.length) { alert("품명이 있는 줄이 없습니다."); return null; }
  if (items.length > MQ_MAX_ROWS) {
    alert(`견적서 품목까지 펼치면 ${items.length}줄이라 작성본(최대 ${MQ_MAX_ROWS}줄)에 다 들어가지 않습니다.\n몇 개 견적의 '펼치기' ☑ 를 끄면 그 견적은 본체 1줄(합계)로 들어갑니다.`);
    return null;
  }
  const customer_info = Object.fromEntries(["name", "manager", "phone", "email", "address"].map((k) => [k, (quoteInfo?.[`customer_${k}`] || "").trim()]));
  return { form: Number(form) || 1, title: (title || "").trim() || "컴퓨터 견적", customer_info, items };
}

const wbSavedBodies = new Set(); // 이 창에서 이미 저장한 작성본 내용(같은 것을 또 저장하기 전에 묻는다)

/** 저장 결과를 알리고, 원하면 그 견적서를 앱 안에서 연다 */
function wbSaved(kindText, customer, total, open) {
  if (!confirm(`✔ ⚙️ 설정 → 🗂️ 견적서 목록에 저장했습니다 (${kindText}).\n견적처: ${customer || "(지정 안 됨)"} · ${fmt(total)}\n\n지금 열어서 확인하거나 고칠까요?\n(취소 = 저장만 하고 계속 보기)`)) return;
  closeWbView();
  hide(wbModal);
  open();
}

async function wbSaveManual(rows, form, title) {
  const body = wbManualBody(rows, form, title);
  if (!body) return;
  const key = JSON.stringify(body);
  if (wbSavedBodies.has(key) && !confirm("같은 내용을 방금 저장했습니다. 하나 더 저장할까요?")) return;
  const rec = (await wbCall("/api/manual-quotes", "POST", body)).quote;
  wbSavedBodies.add(key);
  await loadMqList();
  wbSaved(`📝 작성본 · ${body.items.length}줄`, rec.customer, rec.total, () => openMqEditor(rec, rec.form));
}

/** 💾 저장 한 줄. 담을 때 만든 견적서가 있으면 그 견적서 그대로(견적처도 담을 때의 것) 📥 보관 파일로,
 *  수량 · 펼치기를 바꿨거나 견적서가 없는 줄(모니터 등)은 📝 작성본으로 저장한다. */
async function wbSaveRow(row, btn) {
  if (btn.disabled) return;
  btn.disabled = true;
  try {
    if (!row.file || (Number(row.qty) || 1) !== 1 || row.expand === false) {
      await wbSaveManual([row], row.form || defaultFormNo, row.name);
      return;
    }
    const url = `/api/wish-basket/file/${encodeURIComponent(row.file)}/save`;
    let data = await wbCall(url, "POST", {});
    if (data.exists) {
      if (!confirm(`이미 저장한 견적서입니다(${String(data.entry.saved_at || "").slice(0, 16)}).\n하나 더 저장할까요?`)) return;
      data = await wbCall(url, "POST", { force: true });
    }
    await loadQuoteArchive();
    const e = data.entry;
    wbSaved("📥 보관 견적서", e.customer, e.total, () => qaOpenInApp(e.id));
  } catch (e) {
    alert("⚠️ 저장하지 못했습니다: " + e.message);
  } finally {
    btn.disabled = false;
  }
}

async function wbToManual() {
  await wbSaveNow();
  const b = wbState.basket;
  const body = wbManualBody(b.rows, b.form, b.title);
  if (!body) return;
  const items = body.items;
  let rec;
  try {
    const data = await wbCall("/api/manual-quotes", "POST", body);
    rec = data.quote;
  } catch (e) {
    alert("⚠️ 작성본을 만들지 못했습니다: " + e.message);
    return;
  }
  await loadMqList();
  if (confirm(`✔ 📝 작성본을 만들었습니다 (${items.length}줄 · ${fmt(rec.total)}).\n작성 창을 엽니다. 견적 바구니는 비울까요?\n(취소 = 바구니 그대로 두기)`)) {
    try { wbApply(await wbCall("/api/basket", "DELETE")); } catch (_) { /* 다음에 */ }
  }
  hide(wbModal);
  openMqEditor(rec, rec.form);
}

$("#btnNavWish")?.addEventListener("click", () => openWishBasket("wish"));
$("#btnNavBasket")?.addEventListener("click", () => openWishBasket("basket"));
$("#wbClose")?.addEventListener("click", () => hide(wbModal));
wbModal?.addEventListener("click", async (e) => {
  const tab = e.target.closest(".wb-tab");
  if (tab) { wbTab = tab.dataset.wbTab; renderWb(); return; }
  const btn = e.target.closest("button[data-wb]");
  if (!btn || btn.disabled) return;
  const act = btn.dataset.wb;
  const rows = wbState.basket.rows || [];
  const i = Number(btn.dataset.i);
  try {
    if (act === "put") {
      const w = wbState.wish.find((x) => x.id === btn.dataset.id);
      if (w?.row) await addToBasket([w.row], btn);
    } else if (act === "view") {
      openWbView(btn.dataset.id ? wbState.wish.find((x) => x.id === btn.dataset.id)?.row : rows[i]);
    } else if (act === "save") {
      const row = btn.dataset.id ? wbState.wish.find((x) => x.id === btn.dataset.id)?.row : rows[i];
      if (row) await wbSaveRow(row, btn);
    } else if (act === "unwish") {
      wbApply(await wbCall(`/api/wish/${encodeURIComponent(btn.dataset.id)}`, "DELETE"));
    } else if (act === "del" || act === "up" || act === "down") {
      if (act === "del") rows.splice(i, 1);
      else {
        const j = act === "up" ? i - 1 : i + 1;
        [rows[i], rows[j]] = [rows[j], rows[i]];
      }
      renderWbBasket();
      wbScheduleSave();
    }
  } catch (err) {
    alert("⚠️ " + err.message);
  }
});
wbModal?.addEventListener("input", (e) => {
  const el = e.target;
  if (el.id === "wbTitleInp") { wbState.basket.title = el.value; wbScheduleSave(); return; }
  if (!el.classList.contains("wb-in")) return;
  const r = wbState.basket.rows?.[Number(el.dataset.i)];
  if (!r) return;
  const k = el.dataset.k;
  r[k] = k === "qty" ? Math.max(1, Math.round(Number(el.value) || 1)) : k === "unit_price" ? Math.round(Number(el.value) || 0) : el.value;
  const amt = wbModal.querySelector(`[data-amt="${el.dataset.i}"]`);
  if (amt) amt.textContent = fmt((r.qty || 1) * (r.unit_price || 0));
  wbBasketTotals();
  wbScheduleSave();
});
wbModal?.addEventListener("change", async (e) => {
  const el = e.target;
  if (el.id === "wbForm") { wbState.basket.form = Number(el.value) || 1; wbScheduleSave(); return; }
  if (el.dataset.k === "expand") {
    const r = wbState.basket.rows?.[Number(el.dataset.i)];
    if (r) { r.expand = el.checked; wbBasketTotals(); wbScheduleSave(); }
    return;
  }
  if (el.classList.contains("wb-note")) {
    try { wbApply(await wbCall(`/api/wish/${encodeURIComponent(el.dataset.id)}`, "PUT", { note: el.value }), { render: false }); } catch (_) { /* 다음에 */ }
  }
});
$("#wbAddRow")?.addEventListener("click", () => {
  const rows = wbState.basket.rows || (wbState.basket.rows = []);
  if (rows.length >= MQ_MAX_ROWS) { alert(`바구니에는 ${MQ_MAX_ROWS}줄까지 담을 수 있습니다.`); return; }
  rows.push({ category: "", name: "", qty: 1, unit_price: 0, items: [], expand: true, pno: 0, source: "" });
  renderWbBasket();
  [...document.querySelectorAll("#wbBasketRows .wb-in-name")].pop()?.focus();
});
$("#wbClear")?.addEventListener("click", async () => {
  if (!(wbState.basket.rows || []).length || !confirm("견적 바구니를 비울까요?")) return;
  try { wbApply(await wbCall("/api/basket", "DELETE")); } catch (e) { alert("⚠️ " + e.message); }
});
$("#wbToManual")?.addEventListener("click", wbToManual);
$("#wbSaveAll")?.addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    await wbSaveNow();
    await wbSaveManual(wbState.basket.rows, wbState.basket.form, wbState.basket.title);
  } catch (err) {
    alert("⚠️ 저장하지 못했습니다: " + err.message);
  } finally {
    btn.disabled = !(wbState.basket.rows || []).length;
  }
});
$("#wbCheck")?.addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const st = $("#wbWishStatus");
  const n = new Set(wbState.wish.map((w) => w.cz_pno).filter(Boolean)).size;
  if (!n) { st.textContent = "컴퓨존 상품 번호가 있는 찜이 없습니다."; return; }
  btn.disabled = true;
  st.textContent = `컴퓨존에서 ${n}개 상품 가격을 읽는 중…`;
  try {
    const data = await wbCall("/api/wish/check", "POST", {});
    wbApply(data);
    st.textContent = `✔ ${data.checked}개 확인${data.failed ? ` · ${data.failed}개는 못 읽음` : ""}`;
  } catch (err) {
    st.textContent = "⚠️ " + err.message;
  } finally {
    btn.disabled = false;
  }
});
wbLoad();

// ---------- 🛒 컴퓨존 장바구니 담기 (서버 app/compuzone_cart.py → Playwright 로 Edge 를 사람처럼 조작) ----------
/** 카드 하나에서 컴퓨존에 담을 상품 [{pno, qty, category, name}] 과 담지 못하는 줄(상품 번호 없음). */
function compuzoneCartItems(i) {
  const q = (quoteData?.quotes || [])[i];
  if (!q) return { items: [], skipped: [] };
  const tierMeta = quoteData?.engine === "custom_405_compuzone" ? quoteData?.custom_meta?.tiers?.[i] : null;
  if (tierMeta && Array.isArray(tierMeta.part_details)) {
    // 맞춤자동견적: 부품 8종 + 조립비를 각각(메모리 2개처럼 수량도). 모니터 · 키보드는 설정에서 컴퓨존 상품을 골랐을 때만(pno) 같이 담는다
    const items = tierMeta.part_details.filter((d) => d.pno).map((d) => ({ pno: d.pno, qty: d.qty || 1, category: d.category, name: d.name, price: d.unit_price || 0 }));
    const inCart = new Set(tierMeta.part_details.map((d) => d.category));
    const rest = (q.parts || []).filter((p) => !inCart.has(p.category) && (p.amount || 0) > 0);
    items.push(...rest.filter((p) => p.pno).map((p) => ({ pno: p.pno, qty: p.qty || 1, category: p.category, name: p.name, price: p.unit_price || 0 })));
    const skipped = rest.filter((p) => !p.pno).map((p) => `${p.category} ${p.name}`);
    return { items, skipped };
  }
  if (!q.product_no) return { items: [], skipped: [] };
  // 완제품 조립PC · 노트북: 상품 하나. 메인창 상단에서 고른 모니터 · 키.마 · 빈 슬롯에 더한 RAM(번호 pno 있는 줄)은 같이 담고,
  // 세팅비 같은 나머지 추가 줄은 담지 않는다. 🧠 RAM 사양 변경(풀뱅크)은 상품 페이지에서 그 메모리를 고른 뒤 담는다(options)
  const extras = (q.parts || []).filter((p) => (p.pno && (p.amount || 0) > 0) || ["모니터", "키보드마우스", "초기 세팅비", "추가"].some((k) => String(p.category || "").includes(k)));
  const extrasAmt = extras.reduce((t, p) => t + (p.amount || 0), 0);
  const withPno = extras.filter((p) => p.pno && (p.amount || 0) > 0);
  return {
    items: [
      {
        pno: q.product_no, qty: 1, category: q.tab_label || q.tier || "", name: q.model || "", price: Math.max(0, (q.total || 0) - extrasAmt),
        ...(q.ram_pick?.mode === "change" ? { options: [{ slot: q.ram_pick.slot, this_prd_no: q.ram_pick.this_prd_no, name: q.ram_pick.name }] } : {}),
      },
      ...withPno.map((p) => ({ pno: p.pno, qty: p.qty || 1, category: p.category, name: p.name, price: p.unit_price || 0 })),
    ],
    skipped: extras.filter((p) => !withPno.includes(p) && (p.amount || 0) > 0).map((p) => `${p.category} ${p.name}`),
  };
}

let czCartTimer = null;
let czCartCompare = null; // {card, cost, margin, skippedAmt} — 결과 창에서 장바구니 금액과 나란히 보여 준다

async function startCompuzoneCart(i, ev) {
  ev?.stopPropagation?.();
  const q = (quoteData?.quotes || [])[i];
  const { items, skipped } = compuzoneCartItems(i);
  if (!items.length) {
    alert("이 카드에는 컴퓨존 상품 번호가 없어 장바구니에 담을 수 없습니다.");
    return;
  }
  await runCompuzoneCart({
    items,
    skipped,
    label: `${q?.tab_label || ""} ${q?.model || ""}`.trim(),
    customer: quoteInfo?.customer_name || "",
    compare: {
      card: displayTotal(q),
      cost: items.reduce((t, it) => t + (it.price || 0) * (it.qty || 1), 0),
      margin: activeMarginPercent(),
      skipped: skipped.length,
    },
  });
}

// 🗂️ 견적서 목록의 🧺 장바구니: 보관할 때 남긴 컴퓨존 상품 번호(맞춤자동견적은 부품마다)로 담는다
async function qaStartCompuzoneCart(id) {
  const e = qaEntries.find((x) => x.id === id);
  let data;
  try {
    const r = await fetch(`/api/quotes/archive/${encodeURIComponent(id)}/cart-items`, { cache: "no-store" });
    data = await r.json();
    if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
  } catch (err) {
    alert("🧺 이 견적서는 장바구니에 담을 수 없습니다\n\n" + err.message);
    return;
  }
  if (!data.items?.length) {
    alert("이 견적서에는 컴퓨존 상품 번호가 없어 장바구니에 담을 수 없습니다.");
    return;
  }
  await runCompuzoneCart({
    items: data.items,
    skipped: [],
    label: data.label || e?.model || "",
    customer: e?.customer || "",
    compare: { archive: true, card: e?.total || 0, saved: e?.saved_at || "" },
  });
}

async function runCompuzoneCart({ items, skipped, label, customer, compare }) {
  let acct = {};
  try {
    acct = await (await fetch("/api/compuzone/account", { cache: "no-store" })).json();
  } catch (_) { /* 아래에서 안내 */ }
  if (acct.playwright === false) {
    alert("장바구니 담기에 필요한 Playwright 가 설치되어 있지 않습니다. install.bat 을 다시 실행해 주세요.");
    return;
  }
  const lines = items.map((it) => `· ${it.category ? `[${it.category}] ` : ""}${it.name}${it.qty > 1 ? ` ×${it.qty}` : ""}`);
  const msg = [
    `컴퓨존 장바구니에 ${items.length}개 상품을 담습니다.`,
    acct.configured ? `계정: ${acct.user}` : "⚠️ 저장된 컴퓨존 계정이 없습니다 — 열리는 창에서 직접 로그인하시면 이어서 담습니다(⚙️ 설정 → 🧩 견적요소에서 저장할 수 있습니다).",
    "",
    ...lines.slice(0, 14),
    lines.length > 14 ? `… 외 ${lines.length - 14}개` : "",
    skipped.length ? `\n담지 않는 줄(컴퓨존 상품 번호 없음): ${skipped.join(", ")}` : "",
  ].filter((x) => x !== "").join("\n");
  if (!confirm(msg)) return;
  let job;
  try {
    // customer: 사용자 장바구니 이름(거래처명 + 공백 + MMDDHHmm, 컴퓨존 한도 50자에 맞춰 자름 — app/compuzone_cart.py user_basket_name)용 견적처 상호
    const res = await postJsonRaw("/api/compuzone/cart", { items, label, customer });
    if (!res.ok) throw new Error(res.data.detail || `시작 실패 (${res.status})`);
    job = res.data;
  } catch (e) {
    alert("🧺 컴퓨존 장바구니 담기를 시작하지 못했습니다\n\n" + e.message);
    return;
  }
  czCartCompare = compare;
  showCzCartProgress(job);
  clearInterval(czCartTimer);
  czCartTimer = setInterval(async () => {
    try {
      const r = await fetch(`/api/compuzone/cart/${encodeURIComponent(job.id)}`, { cache: "no-store" });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const st = await r.json();
      showCzCartProgress(st);
      if (st.state !== "running") clearInterval(czCartTimer);
    } catch (_) {
      clearInterval(czCartTimer);
    }
  }, 1000);
}

function showCzCartProgress(st) {
  const modal = $("#czCartModal");
  if (!modal) return;
  show(modal);
  $("#czCartLabel").textContent = st.label || "";
  const pct = Math.round(100 * Math.min(1, (st.step || 0) / Math.max(1, st.total || 1)));
  const fill = $("#czCartBarFill");
  fill.style.width = `${st.state === "done" ? 100 : pct}%`;
  fill.classList.toggle("is-error", st.state === "error");
  const need = $("#czCartNeed");
  need.textContent = st.need_user || "";
  need.classList.toggle("hidden", !st.need_user);
  $("#czCartLog").innerHTML = (st.log || []).map((t) => `<li>${escapeHtml(t)}</li>`).join("");
  const box = $("#czCartResult");
  if (st.state === "done" && st.result) {
    const r = st.result;
    const fails = (r.failed || []).map((f) => `<li>✕ ${escapeHtml(f.name)} — ${escapeHtml(f.why || "")}</li>`).join("");
    const qd = (r.qty_diff || []).map((x) => `<li>⚠️ ${escapeHtml(x.name)} — 수량 ${x.want}개 중 ${x.got}개만 담겼습니다(장바구니에서 수량을 맞춰 주세요)</li>`).join("");
    const al = (r.already || []).map((x) => `<li>ℹ️ ${escapeHtml(x.name)} — 이미 장바구니에 있어 수량이 늘지 않았습니다(현재 ${x.qty}개)</li>`).join("");
    const n = (st.items || 0);
    const c = czCartCompare || {};
    const diffCost = (r.added_amount || 0) - (c.cost || 0);
    const signedW = (v) => (v > 0 ? `+${fmt(v)}` : v < 0 ? `-${fmt(-v)}` : "±0원");
    const money = c.archive ? `
      <table class="cz-cart-money">
        ${c.card ? `<tr><th>보관 견적서 금액</th><td>${fmt(c.card)}</td><td>${c.saved ? `${escapeHtml(c.saved)} 견적 · ` : ""}마진 · 올림이 붙은 소비자가</td></tr>` : ""}
        <tr><th>이번에 담은 상품(장바구니)</th><td>${fmt(r.added_amount || 0)}</td><td>지금 컴퓨존 가격(원가) — 견적 뒤 가격이 바뀌었을 수 있습니다</td></tr>
        <tr><th>장바구니 전체 합계</th><td>${fmt(r.basket_total || 0)}</td><td>${r.before_kinds ? `원래 있던 ${r.before_kinds}종(${fmt(r.before_total || 0)}) 포함` : "이번에 담은 상품만"}</td></tr>
      </table>` : c.card ? `
      <table class="cz-cart-money">
        <tr><th>앱 카드 금액</th><td>${fmt(c.card)}</td><td>${c.margin ? `마진 ${c.margin}% · 만원 올림 적용(소비자가)` : "원가(마진 0%)"}${c.skipped ? " · 모니터 등 담지 않은 줄 포함" : ""}</td></tr>
        <tr><th>카드의 컴퓨존 원가</th><td>${fmt(c.cost)}</td><td>담은 상품들의 견적 당시 컴퓨존 가격 합계(마진 전)</td></tr>
        <tr><th>이번에 담은 상품(장바구니)</th><td>${fmt(r.added_amount || 0)}</td><td>${diffCost ? `카드 원가와 ${signedW(diffCost)} — 견적 뒤 컴퓨존 가격이 바뀌었거나 일부가 덜 담김` : "카드 원가와 같음"}</td></tr>
        <tr><th>장바구니 전체 합계</th><td>${fmt(r.basket_total || 0)}</td><td>${r.before_kinds ? `원래 있던 ${r.before_kinds}종(${fmt(r.before_total || 0)}) 포함` : "이번에 담은 상품만"}</td></tr>
      </table>` : "";
    // 어느 장바구니에 담겼나: 새 사용자 장바구니(최대 4개) 또는 기본 장바구니(4개가 다 있거나 옮기지 못했을 때)
    const bk = r.basket || {};
    const where = bk.mode === "group"
      ? `<p class="cz-cart-ok">🧺 사용자 장바구니 <b>${escapeHtml(bk.group_name || "")}</b>에 ${bk.moved}줄을 담았습니다(사용자 장바구니 ${bk.user_baskets}/4개)${bk.left_in_base ? ` · ${bk.left_in_base}줄은 기본 장바구니에 남음` : ""}${bk.duplicated ? ` · ${bk.duplicated}줄은 기본 장바구니에도 남아 있으니 지워 주세요` : ""}. 컴퓨존 창에 사용자 장바구니 화면이 열려 있습니다.</p>`
      : `<p class="cz-cart-note">🧺 기본 장바구니에 담았습니다${bk.reason ? ` — ${escapeHtml(bk.reason)}` : ""}</p>`;
    box.innerHTML = `<p class="${r.added === n ? "cz-cart-ok" : "cz-cart-err"}">${r.added === n ? "✔" : "⚠️"} ${n}개 중 ${r.added}개가 장바구니에 담겼습니다(담기 전후 장바구니를 비교해 확인). 컴퓨존 창에 장바구니가 열려 있습니다(장바구니 ${r.in_cart}종).</p>${where}${money}${fails || qd || al ? `<ul>${fails}${qd}${al}</ul>` : ""}`;
  } else if (st.state === "error") {
    box.innerHTML = `<p class="cz-cart-err">✕ ${escapeHtml(st.error || "장바구니 담기에 실패했습니다.")}</p>`;
  } else {
    box.innerHTML = "";
  }
}

$("#czCartClose")?.addEventListener("click", () => hide($("#czCartModal")));

$("#czSessionClear")?.addEventListener("click", async () => {
  if (!confirm("저장해 둔 컴퓨존 로그인 상태를 지울까요? 다음에 담을 때 다시 로그인합니다(이미 열린 컴퓨존 창은 그대로입니다).")) return;
  const res = await postJsonRaw("/api/compuzone/session/clear", {});
  const st = $("#czAcctStatus");
  if (st) st.textContent = res.ok ? "✔ 저장된 로그인 상태를 지웠습니다." : "✕ 지우지 못했습니다.";
  loadCzAccount();
});

async function loadCzAccount() {
  try {
    const a = await (await fetch("/api/compuzone/account", { cache: "no-store" })).json();
    if ($("#czUser")) $("#czUser").value = a.user || "";
    if ($("#czPass")) {
      $("#czPass").value = "";
      $("#czPass").placeholder = a.has_password ? "저장됨 (바꿀 때만 입력)" : "비밀번호";
    }
    const st = $("#czAcctStatus");
    if (st && a.playwright === false) st.textContent = "⚠️ Playwright 가 설치되어 있지 않습니다. install.bat 을 다시 실행해 주세요.";
    else if (st && a.saved_session) st.textContent = "✔ 저장된 로그인 상태가 있습니다 — 컴퓨존 창을 닫았다 다시 열어도 컴퓨존이 로그인을 끊지 않았다면 로그인을 건너뜁니다.";
    const clr = $("#czSessionClear");
    if (clr) clr.disabled = !a.saved_session;
  } catch (_) { /* 설정 창은 그대로 */ }
}

$("#czAcctSave")?.addEventListener("click", async () => {
  const user = ($("#czUser")?.value || "").trim();
  const password = $("#czPass")?.value || "";
  const res = await postJsonRaw("/api/compuzone/account", { user, password });
  const st = $("#czAcctStatus");
  if (!res.ok) {
    if (st) st.textContent = "✕ " + (res.data.detail || "저장하지 못했습니다.");
    return;
  }
  if (st) st.textContent = res.data.user ? `✔ 컴퓨존 계정을 저장했습니다 (${res.data.user}). 비밀번호는 이 PC 에서만 풀리게 암호화했습니다.` : "✔ 컴퓨존 계정을 지웠습니다.";
  loadCzAccount();
});

function bindSummaryCardEvents(container) {
  if (!container) return;
  container.querySelectorAll(".summary-card").forEach((card) => {
    card.addEventListener("click", () => {
      activeTab = parseInt(card.dataset.index, 10);
      if (!quoteData?.quotes) return;
      renderTabs(quoteData.quotes);
      renderDetail(quoteData.quotes);
      applyResultView();
    });
  });

  container.querySelectorAll(".btn-open-cto").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const idx = parseInt(btn.dataset.index, 10);
      const tierKey = btn.dataset.tierkey;
      openCtoModal(idx, tierKey);
    });
  });

  // ☆ 찜 · 📦 견적 바구니에 담기
  container.querySelectorAll(".btn-wish").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const i = parseInt(btn.dataset.index, 10);
      toggleWish(wbFromCard(i), btn, i);
    });
  });
  container.querySelectorAll(".btn-basket-add").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const i = parseInt(btn.dataset.index, 10);
      const w = wbFromCard(i);
      if (w) addToBasket([w.row], btn, i);
    });
  });
  wbSyncWishButtons();

  // 🧾 거래명세서 = 이 카드 품목으로 새 거래명세표 작성 창
  container.querySelectorAll(".btn-statement-one").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openTsFromQuote(parseInt(btn.dataset.index, 10));
    });
  });

  // ⋯ 더보기 = 카드 아래에 나머지 버튼 줄을 펼치고 접는다(카드 선택은 하지 않음)
  container.querySelectorAll(".btn-card-more").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const more = btn.closest(".summary-card")?.querySelector(".card-more");
      if (!more) return;
      const open = more.classList.contains("hidden");
      more.classList.toggle("hidden", !open);
      btn.setAttribute("aria-expanded", open ? "true" : "false");
      btn.classList.toggle("is-open", open);
    });
  });

  // 📄 견적서 만들기(Apple 은 📥 엑셀 견적서) = 서식 미리보기 창(마지막에 쓴 서식이 먼저, 폼1~8 중 하나를 골라 받기)
  container.querySelectorAll(".btn-excel-one").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openFormGallery(parseInt(btn.dataset.index, 10));
    });
  });
}

/** 담당자가 상호와 같으면(공백 무시) "" — 같은 이름을 두 번 쓰지 않는다 (서버 excel_export.distinct_manager 와 같은 규칙). */
function distinctManager(manager, name) {
  const m = String(manager || "").trim();
  const n = String(name || "").trim();
  return m && m.replace(/\s/g, "") === n.replace(/\s/g, "") ? "" : m;
}

function renderCustomPartExtraHtml(q, p) {
  if (currentCat !== "custom" || !quoteData?.custom_meta) return "";
  const cmeta = quoteData.custom_meta;
  const tierMeta = (cmeta.tiers || []).find((t) => t.tier_key === q.tier_key);
  if (!tierMeta) return "";
  const detail = (tierMeta.part_details || []).find((d) => d.category === p.category);
  const reason = detail?.reason || tierMeta.part_reasons?.[p.category] || "";
  // 견적서 품목 줄에는 교체 드롭다운을 두지 않는다(부품 교체는 비교표 아래 🔧 부품 교체 패널에서 마친 뒤의 최종 견적). 상세 링크만.
  const linkHtml = detail?.url
    ? `<div class="cq-part-swap"><a href="${escapeHtml(detail.url)}" target="_blank" rel="noopener" class="cq-part-link" title="컴퓨존에서 이 부품 상세 보기">부품상세 ↗</a></div>`
    : "";
  const reasonHtml = reason
    ? `<div class="cq-part-reason">💡 <strong>선정 사유:</strong> ${escapeHtml(reason)}</div>`
    : "";
  return reasonHtml + linkHtml;
}

function renderCustomTierSummaryBox(q) {
  if (currentCat !== "custom" || !quoteData?.custom_meta) return "";
  const cmeta = quoteData.custom_meta;
  const tierMeta = (cmeta.tiers || []).find((t) => t.tier_key === q.tier_key);
  if (!tierMeta) return "";

  const notes = (tierMeta.assembly_notes || [])
    .map((n) => `<li>${escapeHtml(n)}</li>`)
    .join("");
  const fpsList = tierMeta.fps_estimates || [];
  const fpsHtml = fpsList.length
    ? `
    <div class="cq-fps-box">
      <h4>🎮 예상 게임 프레임 (${escapeHtml(cmeta.resolution || "FHD")} 해상도${cmeta.boost ? " · 업스케일/FG 부스트 켜짐" : ""})</h4>
      <div class="cq-fps-grid">
        ${fpsList
          .map(
            (f) => `
          <div class="cq-fps-card">
            <div class="cq-fps-title">${escapeHtml(f.label)}</div>
            <div class="cq-fps-val">평균 <strong>${escapeHtml(f.range)}</strong></div>
            <div class="cq-fps-sub">하위 1% Low: ${escapeHtml(f.low_1pct)} · 병목: ${escapeHtml(f.bottleneck)}</div>
          </div>`
          )
          .join("")}
      </div>
    </div>`
    : "";

  return `
    <div class="cq-tier-report">
      <div class="cq-notes-box">
        <h4>🛠️ 조립 호환성 · 전력 밸런스 검증 리포트 (${escapeHtml(q.tab_label || q.tier)})</h4>
        <ul>${notes}</ul>
      </div>
      ${fpsHtml}
    </div>`;
}

function renderEstimateForm(q) {
  const apple = isAppleQuote(q);
  const shownTotal = displayTotal(q);

  const rows = displayParts(q)
    .map((p) => {
      const isDiscount = p.category === "할인" || p.amount < 0 || p.unit_price < 0;
      const isSetup = p.category === "초기 세팅비";
      let unitPriceStr;
      let amountStr;
      // 애플스토어는 세부 단가를 사양으로만 표기한다. 초기 세팅비는 예외.
      if (!showUnitPrices || (apple && !isSetup)) {
        unitPriceStr = "-";
        amountStr = "-";
      } else {
        unitPriceStr = p.qty > 0 && (p.unit_price > 0 || isDiscount) ? fmt(p.unit_price) : "";
        // 수량 0 = 별도청구(기술지원 등). 수량은 있는데 0원인 행은 노트북 세부사양 행이라 금액 칸을 비운다.
        if (p.qty > 0 && (p.amount > 0 || isDiscount)) amountStr = fmt(p.amount);
        else amountStr = p.qty > 0 ? "" : "별도청구";
      }
      const extraHtml = renderCustomPartExtraHtml(q, p);
      return `
    <tr${isDiscount ? ' class="discount-row"' : ""}>
      <td class="col-no">${p.no}</td>
      <td class="col-cat">${p.category}</td>
      <td class="col-name"><div class="part-main-name">${escapeHtml(p.name)}</div>${extraHtml}</td>
      <td class="col-qty">${p.qty > 0 ? p.qty : "1"}</td>
      <td class="col-price">${unitPriceStr}</td>
      <td class="col-amount">${amountStr}</td>
    </tr>`;
    })
    .join("");

  const storeHeaderLabel = apple ? "APPLE STORE ESTIMATE (사양 명세서)" : "COMPUZONE PC ESTIMATE";
  const storeFooterNotice = apple
    ? "※ 애플스토어 견적 표시 방식: 세부 품목별 단가는 사양으로 표시되며, 제품 구매가가 합계로 표기됩니다."
    : (quoteMarginPercent > 0
      ? `※ ${marginKindLabel(quoteMarginPercent)} · 컴퓨존 판매가 기준 품목 단가와 합계에 ${quoteMarginPercent}% 마진 적용`
      : "※ 컴퓨존 실시간 판매가 기준 · 아래 링크는 컴퓨존 견적 공유 URL입니다.");
  const unitPriceNotice = showUnitPrices
    ? ""
    : '<p class="estimate-disclaimer">※ 품목별 단가·금액은 표시하지 않고 합계금액만 안내합니다.</p>';
  return `
  <div class="estimate-form">
    <div class="estimate-header">
      <h2>견&nbsp;&nbsp;적&nbsp;&nbsp;서</h2>
      <p>${storeHeaderLabel}</p>
    </div>
    <div class="estimate-meta">
      <div class="meta-row"><span class="meta-label">견적일</span><span class="meta-value">${quoteInfo?.quote_date || q.quote_date}</span></div>
      <div class="meta-row"><span class="meta-label">견적구분</span><span class="meta-value">${q.tier}</span></div>
      <div class="meta-row"><span class="meta-label">모델명</span><span class="meta-value">${q.model}</span></div>
      <div class="meta-row"><span class="meta-label">상품번호</span><span class="meta-value">${q.product_no}</span></div>
      ${quoteInfo?.customer_name || quoteInfo?.customer_manager ? `
      <div class="meta-row"><span class="meta-label">견적처</span><span class="meta-value">${[quoteInfo.customer_name, distinctManager(quoteInfo.customer_manager, quoteInfo.customer_name)].filter(Boolean).join(" · ")}</span></div>` : ""}
      ${quoteInfo?.supplier_name ? `
      <div class="meta-row"><span class="meta-label">공급자</span><span class="meta-value">${[quoteInfo.supplier_name, distinctManager(quoteInfo.supplier_manager, quoteInfo.supplier_name), quoteInfo.supplier_phone].filter(Boolean).join(" · ")}</span></div>` : ""}
      ${quoteInfo?.supplier_email ? `
      <div class="meta-row"><span class="meta-label">이메일</span><span class="meta-value">${quoteInfo.supplier_email}</span></div>` : ""}
    </div>
    <div class="estimate-table-wrap">
      <table class="estimate-table">
        <thead>
          <tr>
            <th style="width: 50px;">No</th>
            <th style="width: 100px;">구분</th>
            <th>품명 및 규격 명세</th>
            <th style="width: 60px;">수량</th>
            <th style="width: 120px;">단가</th>
            <th style="width: 130px;">금액</th>
          </tr>
        </thead>
        <tbody>
          ${rows}
        </tbody>
        <tfoot>
          <tr>
            <td colspan="5" class="total-label">합계 (VAT 포함)</td>
            <td class="total-price">${fmt(shownTotal)}</td>
          </tr>
        </tfoot>
      </table>
    </div>
    ${renderCustomTierSummaryBox(q)}
    <div class="estimate-footer">
      <p class="estimate-disclaimer">※ 윈도우, 오피스 별도 · 기술지원비 별도청구</p>
      ${unitPriceNotice}
      <p>${storeFooterNotice}</p>
      <p><a href="${q.url}" target="_blank" rel="noopener">${q.url}</a></p>
    </div>
    ${q.url ? `
    <div class="estimate-image" data-src-url="${escapeHtml(imageSourceUrl(q))}">
      <span class="estimate-image-status">🖼️ 대표 이미지 불러오는 중…</span>
    </div>` : ""}
  </div>`;
}

/** 대표 이미지를 가져올 상품 페이지. 🛠️ 맞춤자동견적은 카드 링크(그래픽카드 · CPU) 대신 고른 케이스 사진을 보여 준다 */
function imageSourceUrl(q) {
  const casePart = (q?.parts || []).find((p) => p.category === "케이스" && p.pno);
  if (casePart && currentCat === "custom") {
    return `https://www.compuzone.co.kr/product/product_detail.htm?ProductNo=${casePart.pno}`;
  }
  return q?.url || "";
}

// 원본 페이지 URL → 대표 이미지 URL ("" = 없음). 같은 상품을 다시 열 때 서버에 묻지 않는다.
const detailImageCache = new Map();

/** 견적서 하단에 원본 페이지 대표 이미지를 표시한다. 견적을 열 때만 불러온다. */
async function loadDetailImage(container) {
  const box = container?.querySelector(".estimate-image");
  if (!box) return;
  const srcUrl = box.dataset.srcUrl;
  let image = detailImageCache.get(srcUrl);
  if (image === undefined) {
    try {
      const res = await fetch(`/api/image?url=${encodeURIComponent(srcUrl)}`);
      image = res.ok ? (await res.json()).image || "" : "";
    } catch (_) {
      image = "";
    }
    detailImageCache.set(srcUrl, image);
  }
  if (!box.isConnected || box.dataset.srcUrl !== srcUrl) return; // 그사이 다른 견적으로 바뀜
  if (!image) {
    box.innerHTML = '<span class="estimate-image-status">대표 이미지를 찾지 못했습니다.</span>';
    return;
  }
  const source = srcUrl.includes("apple.com") ? "Apple 공식몰 (제품군 대표 사진)"
    : currentCat === "custom" ? "컴퓨존 상품 사진 (고른 케이스)" : "컴퓨존 상품 사진";
  box.innerHTML = `
    <a href="${escapeHtml(image)}" target="_blank" rel="noopener" title="클릭하면 원본 크기로 엽니다">
      <img src="${escapeHtml(image)}" alt="대표 이미지" loading="lazy" />
    </a>
    <span class="estimate-image-caption">대표 이미지 · ${source} · 클릭하면 크게 보기</span>`;
  box.querySelector("img")?.addEventListener("error", () => {
    box.innerHTML = '<span class="estimate-image-status">대표 이미지를 불러오지 못했습니다.</span>';
  });
}

function renderTabs(quotes) {
  const container = $("#tabBar");
  if (!container) return;

  container.innerHTML = quotes
    .map(
      (q, i) => `
    <button class="tab-btn ${i === activeTab ? "active" : ""}" data-index="${i}">
      ${q.tab_label || q.tier} (${fmt(displayTotal(q))})
    </button>`
    )
    .join("");

  container.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeTab = parseInt(btn.dataset.index, 10);
      renderTabs(quotes);
      renderDetail(quotes);
      applyResultView();
    });
  });
}

function renderDetail(quotes) {
  syncRamButton(); // 🧠 RAM 은 선택한 카드 기준
  const q = quotes[activeTab];
  if (!q) return;

  const detailArea = $("#quotePanels");
  if (!detailArea) return;

  detailArea.innerHTML = renderEstimateForm(q);
  renderCustomCompareTable(quotes);
  loadDetailImage(detailArea);
}

function excelQueryParams(index) {
  const params = new URLSearchParams({
    cat: currentCat,
    monitor: includeMonitor ? "1" : "0",
    keyboard: includeKeyboard ? "1" : "0",
    ram32: includeRam32 ? "1" : "0",
    setup: includeSetup ? "1" : "0",
    unitprice: showUnitPrices ? "1" : "0",
    margin: String(currentStore === "apple" ? 0 : quoteMarginPercent),
    t: String(Date.now()),
  });
  if (currentCat === "price" && lastPriceQuery) {
    params.set("min_price", String(lastPriceQuery.min_price));
    params.set("max_price", String(lastPriceQuery.max_price));
    params.set("price_type", lastPriceQuery.type || "assembled");
  }
  if (currentCat === "custom" && lastCustomQuery) {
    params.set("usage", lastCustomQuery.usage || "game");
    params.set("games", (lastCustomQuery.games || []).join("|"));
    params.set("apps", (lastCustomQuery.apps || []).join("|"));
    params.set("resolution", lastCustomQuery.resolution || "");
    params.set("target_fps", String(lastCustomQuery.target_fps || 0));
    params.set("boost", lastCustomQuery.boost ? "1" : "0");
    params.set("budget_manwon", String(lastCustomQuery.budget_manwon || 0));
    params.set("cpu_vendor", lastCustomQuery.cpu_vendor || "auto");
    params.set("gpu_vendor", lastCustomQuery.gpu_vendor || "auto");
    params.set("ram_gb", String(lastCustomQuery.ram_gb || 0));
    params.set("ssd_gb", String(lastCustomQuery.ssd_gb || 0));
    params.set("color", lastCustomQuery.color || "auto");
    params.set("mem_type", lastCustomQuery.mem_type || "auto");
    const ovKeys = Object.keys(lastCustomQuery.overrides || {});
    if (ovKeys.length) {
      params.set("overrides", JSON.stringify(lastCustomQuery.overrides));
    }
  }
  params.set("index", String(index));
  const cto = ctoUpgradesForExcel(index);
  if (cto) params.set("cto", cto);
  return params.toString();
}

/** 화면에서 적용한 Apple CTO 추가 품목을 {tier_key: [{category, name, amount}]} JSON 으로 만든다. */
function ctoUpgradesForExcel(index) {
  const quotes = quoteData?.quotes || [];
  const picked = [quotes[index]];
  const map = {};
  picked.forEach((q) => {
    const added = q?._ctoAdded || [];
    if (!q?._ctoOriginal || !q.tier_key || !added.length) return;
    map[q.tier_key] = added.map((p) => ({ category: p.category, name: p.name, amount: p.amount }));
  });
  return Object.keys(map).length ? JSON.stringify(map) : "";
}

// ---------- Excel 견적서 서식 (폼1~8) ----------
const EXCEL_FORM_LABELS = { 1: "표준", 2: "인보이스", 3: "보고서", 4: "명세서", 5: "리테일", 6: "조립PC", 7: "데스크탑", 8: "클래식" };

// ---------- 서식 미리보기 갤러리 (카드 한 건: 폼1~8 썸네일 → 하나 골라 그 서식만 받기) ----------
// 창을 열면 폼1~8 썸네일(thumb=1&forms=N)을 동시에 요청한다. 서버는 상주 Excel 여러 개로 나눠 PDF → PNG 를 만들고,
// 다 된 것부터 칸이 채워진다. 한 장을 누르면 같은 PDF(pdf=1, 서버 캐시)를 크게 보여 준다.
// Excel 이 없으면 static/img/forms/formN.png 샘플로 대신한다.
const FORM_GALLERY_DESC = {
  1: "B2B 표준 견적서 · 공급자/수급자 직인란",
  2: "영문 모던 INVOICE 스타일",
  3: "결재·보고용 총액 강조 요약형",
  4: "부품 기술 명세서형",
  5: "매장 즉시 발송용 영수증 스타일",
  6: "부품별 A/S 기간 · 소비자 유의사항",
  7: "제품 SPEC 표 · 고객 발주확인란",
  8: "관공서/기업 납품 세로형 전통 서식",
};
let formGalleryIndex = 0;
let formPdfUrls = {}; // 폼 번호 → 실제 견적서 PDF blob URL (갤러리를 다시 열면 비운다)
let formDetailSeq = 0;
let formGallerySession = 0;
let formThumbUrls = {}; // 폼 번호 → 실제 견적서 썸네일 blob URL
let formThumbsDone = 0;
let formThumbsError = "";

function resetFormPdfUrls() {
  [...Object.values(formPdfUrls), ...Object.values(formThumbUrls)].forEach((u) => URL.revokeObjectURL(u));
  formPdfUrls = {};
  formThumbUrls = {};
}

function openFormGallery(index) {
  const modal = $("#formGalleryModal");
  const grid = $("#formGalleryGrid");
  if (!modal || !grid) return;
  const quotes = quoteData?.quotes || [];
  const q = quotes[index];
  if (!q) {
    alert("먼저 견적을 불러오세요.");
    return;
  }
  formGalleryIndex = index;
  resetFormPdfUrls();
  const title = $("#formGalleryTitle");
  if (title) title.textContent = `🖼️ 견적서 서식 미리보기 — ${q.tab_label || q.tier || ""} ${q.model || ""}`.trim();
  grid.innerHTML = Object.keys(EXCEL_FORM_LABELS).map((k) => {
    const n = Number(k);
    return `
      <div class="form-gallery-item" data-form="${n}" role="button" tabindex="0" title="폼${n} ${EXCEL_FORM_LABELS[n]} 크게 보기">
        <div class="form-gallery-thumb fg-thumb-wait">⏳ 실제 견적서<br>만드는 중…</div>
        <div class="form-gallery-name">폼${n} (${EXCEL_FORM_LABELS[n]})</div>
        <div class="form-gallery-desc">${FORM_GALLERY_DESC[n] || ""}</div>
        <button type="button" class="btn btn-sm btn-primary">🔍 크게 보기</button>
      </div>`;
  }).join("");
  grid.querySelectorAll(".form-gallery-item").forEach((item) => {
    const pick = () => showFormDetail(Number(item.dataset.form));
    item.addEventListener("click", pick);
    item.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        pick();
      }
    });
  });
  formThumbsStarted = false;
  show(modal);
  if (EXCEL_FORM_LABELS[defaultFormNo]) {
    // 마지막에 쓴 서식을 바로 크게 연다. 8장 썸네일은 ⬅ 서식 목록을 누를 때 만든다(Excel 워커를 그 한 장에 먼저 쓰게)
    showFormDetail(defaultFormNo);
    const hint = $("#formGalleryHint");
    if (hint) hint.textContent = `마지막에 쓴 폼${defaultFormNo} (${EXCEL_FORM_LABELS[defaultFormNo]})을 먼저 보여 줍니다. 폼 번호나 ⬅ 서식 목록으로 다른 서식을 고를 수 있습니다.`;
  } else {
    showFormGrid();
  }
}

// ---------- 기본 서식 (마지막에 받기 · 메일에 쓴 폼, data/settings/app_settings.json 의 default_quote_form) ----------
// localStorage 는 [종료] 때 지워지므로 서버에 둔다.
let defaultFormNo = 0;
let formThumbsStarted = false;

async function loadDefaultForm() {
  try {
    const res = await fetch("/api/settings/default-form", { cache: "no-store" });
    if (res.ok) defaultFormNo = Number((await res.json()).form) || 0;
  } catch (_) { /* 없으면 서식 목록부터 */ }
}

function rememberDefaultForm(n) {
  if (!EXCEL_FORM_LABELS[n] || n === defaultFormNo) return;
  defaultFormNo = n;
  fetch("/api/settings/default-form", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ form: n }),
  }).catch(() => {});
}
loadDefaultForm();

/** 이 카드의 폼1~8 실제 견적서 썸네일을 동시에 요청해 다 된 칸부터 바꾼다. 실패한 칸은 디자인 샘플 그림을 보여 준다. */
function loadFormThumbs() {
  const session = ++formGallerySession;
  const started = Date.now();
  formThumbsDone = 0;
  formThumbsError = "";
  updateFormGridHint(0);
  const forms = Object.keys(EXCEL_FORM_LABELS).map(Number);
  const tick = setInterval(() => {
    if (session !== formGallerySession || formThumbsDone >= forms.length) return clearInterval(tick);
    updateFormGridHint(Math.round((Date.now() - started) / 1000));
  }, 1000);
  forms.forEach(async (n) => {
    let src = `/static/img/forms/form${n}.png`;
    let label = "디자인 샘플";
    try {
      const res = await fetch(`/api/download/excel?${excelQueryParams(formGalleryIndex)}&forms=${n}&thumb=1`);
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `썸네일 생성 실패 (${res.status})`);
      }
      const blob = await res.blob();
      if (session !== formGallerySession) return;
      src = formThumbUrls[n] = URL.createObjectURL(blob);
      label = "실제 견적서";
    } catch (e) {
      if (session !== formGallerySession) return;
      formThumbsError = e.message;
    }
    setFormGridImage(n, src, label);
    formThumbsDone += 1;
    updateFormGridHint(Math.round((Date.now() - started) / 1000));
  });
}

function setFormGridImage(n, src, label) {
  const item = $("#formGalleryGrid")?.querySelector(`.form-gallery-item[data-form="${n}"]`);
  if (!item) return;
  const img = document.createElement("img");
  img.className = "form-gallery-thumb";
  img.src = src;
  img.alt = `폼${n} ${EXCEL_FORM_LABELS[n]} ${label}`;
  item.querySelector(".form-gallery-thumb")?.replaceWith(img);
}

function updateFormGridHint(elapsed = 0) {
  const hint = $("#formGalleryHint");
  if (!hint || $("#formGalleryGrid")?.classList.contains("hidden")) return;
  const total = Object.keys(EXCEL_FORM_LABELS).length;
  if (formThumbsDone < total) {
    hint.textContent = `⏳ 이 카드의 실제 견적서 만드는 중… ${formThumbsDone}/${total}장 · ${elapsed}초 (Excel → PDF). 먼저 서식을 눌러도 됩니다.`;
  } else if (formThumbsError) {
    hint.textContent = `⚠️ 일부 서식은 실제 견적서를 만들지 못해 디자인 샘플 그림을 보여 줍니다(${formThumbsError}). 💾 저장 · ✉️ 이메일은 그대로 쓸 수 있습니다.`;
  } else {
    hint.textContent = "이 카드의 실제 견적서입니다(현재 마진 · 견적정보 · 옵션 반영). 서식을 누르면 크게 보여 주고, 거기서 💾 저장(견적서 보관함) · ✉️ 이메일(Excel · PDF 첨부)을 고릅니다.";
  }
}

/** 8장 목록으로 돌아간다. */
function showFormGrid() {
  show($("#formGalleryGrid"));
  hide($("#formGalleryDetail"));
  updateFormGridHint();
  if (!formThumbsStarted) {
    formThumbsStarted = true;
    loadFormThumbs();
  }
}

/** 고른 서식으로 만든 이 카드의 실제 견적서(PDF)를 8장 보이던 자리에 크게 보여 주고, 다운로드 · 이메일 버튼을 단다. */
function showFormDetail(n) {
  const detail = $("#formGalleryDetail");
  if (!detail || !EXCEL_FORM_LABELS[n]) return;
  const customerEmail = (quoteInfo?.customer_email || "").trim();
  const hint = $("#formGalleryHint");
  if (hint) hint.textContent = "이 카드의 실제 견적서입니다(현재 마진 · 견적정보 · 옵션 반영). 폼 번호를 누르면 다른 서식으로 바꿔 봅니다.";
  const tabs = Object.keys(EXCEL_FORM_LABELS).map((k) =>
    `<button type="button" class="btn btn-sm ${Number(k) === n ? "btn-primary" : "btn-outline"} fg-tab" data-form="${k}" title="폼${k} (${EXCEL_FORM_LABELS[k]})">폼${k}</button>`).join("");
  detail.innerHTML = `
    <div class="fg-detail-bar">
      <button type="button" class="btn btn-sm btn-outline fg-back">⬅ 서식 목록</button>
      <strong>폼${n} (${EXCEL_FORM_LABELS[n]})</strong>
      <span class="fg-tabs">${tabs}</span>
      <div class="fg-detail-actions">
        <button type="button" class="btn btn-sm btn-primary fg-save" title="내려받지 않고 앱의 견적서 보관함(⚙️ 설정 → 🗂️ 견적서)에만 저장합니다. 나중에 목록의 📊 열기로 엽니다">💾 저장</button>
        <button type="button" class="btn btn-sm btn-primary btn-sale fg-sale" title="견적서를 보관함에 저장하고 거래명세서를 만들어 판매관리의 매출 확정 창으로 넘깁니다 (PIN 필요)">판매처리</button>
        <button type="button" class="btn btn-sm btn-outline fg-download" title="이 견적서를 PDF · Excel · CSV 중 골라 내려받습니다">📥 내려받기</button>
        <button type="button" class="btn btn-sm btn-outline fg-email" title="견적서(기본 PDF, Excel · CSV 선택 가능)를 첨부한 메일 작성 창을 엽니다 — 받는 사람: ${escapeHtml(customerEmail || "견적처 이메일 미입력(직접 입력)")}">✉️ 이메일</button>
      </div>
    </div>
    <div class="fg-detail-view"><div class="fg-detail-msg">⏳ 실제 견적서를 만드는 중… (Excel → PDF)</div></div>`;
  detail.querySelector(".fg-back").addEventListener("click", showFormGrid);
  detail.querySelectorAll(".fg-tab").forEach((b) => b.addEventListener("click", () => showFormDetail(Number(b.dataset.form))));
  detail.querySelector(".fg-save").addEventListener("click", () => saveFormFromGallery(n));
  let saleEntry = null; // 같은 화면에서 다시 눌러도 보관본을 또 만들지 않는다
  detail.querySelector(".fg-sale").addEventListener("click", (e) => sendToSales(e.currentTarget, async () => {
    const entry = saleEntry || (saleEntry = await archiveFormFromGallery(n));
    return entry && { kind: "archive", id: entry.id };
  }));
  detail.querySelector(".fg-download").addEventListener("click", (e) => openFormatMenu(e.currentTarget, (fmt) => {
    rememberDefaultForm(n);
    const base = `/api/download/excel?${excelQueryParams(formGalleryIndex)}&forms=${n}`;
    downloadWithBusy(fmt === "xlsx" ? base : `${base}&${fmt}=1`, {}, `견적서_폼${n}.${fmt}`, `${FMT_LABELS[fmt]} 파일 만드는 중…`);
  }));
  detail.querySelector(".fg-email").addEventListener("click", () => emailFormFromGallery(n));
  hide($("#formGalleryGrid"));
  show(detail);
  loadFormPdf(n, detail.querySelector(".fg-detail-view"));
}

/** 실제 견적서 PDF 를 받아 iframe(브라우저 PDF 보기)으로 띄운다. 실패하면 샘플 그림과 이유를 보여 준다. */
async function loadFormPdf(n, view) {
  const seq = ++formDetailSeq;
  let url = formPdfUrls[n];
  if (!url) {
    showBusy(`폼${n} ${EXCEL_FORM_LABELS[n]} 실제 견적서 만드는 중…`);
    try {
      const res = await fetch(galleryFileUrl(n, { pdf: true }));
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `미리보기 실패 (${res.status})`);
      }
      url = URL.createObjectURL(await res.blob());
      formPdfUrls[n] = url;
    } catch (e) {
      if (seq === formDetailSeq) {
        view.innerHTML = `
          <div class="fg-detail-msg fg-detail-err">⚠️ 실제 견적서 미리보기를 만들지 못했습니다: ${escapeHtml(e.message)}<br>
          아래는 디자인 샘플입니다. 💾 저장 · ✉️ 이메일은 그대로 쓸 수 있습니다.</div>
          <img src="/static/img/forms/form${n}_large.png" alt="폼${n} ${EXCEL_FORM_LABELS[n]} 샘플" />`;
      }
      return;
    } finally {
      hideBusy();
    }
  }
  if (seq !== formDetailSeq) return; // 그 사이 다른 서식을 눌렀거나 창을 닫았다
  view.innerHTML = `<iframe class="fg-pdf" src="${url}#view=FitH" title="폼${n} ${EXCEL_FORM_LABELS[n]} 실제 견적서"></iframe>`;
}

function closeFormGallery() {
  formDetailSeq += 1;
  formGallerySession += 1;
  hide($("#formGalleryModal"));
}

/** 미리보기(pdf)는 보관함에 넣지 않는다. 💾 저장(save=1) · ✉️ 이메일은 archive=1. */
function galleryFileUrl(n, { pdf = false } = {}) {
  const base = `/api/download/excel?${excelQueryParams(formGalleryIndex)}&forms=${n}`;
  return pdf ? `${base}&pdf=1` : `${base}&archive=1`;
}

/** 💾 저장: 내려받지 않고 견적서 보관함에만 넣는다(맞춤자동견적은 부품마다 컴퓨존 링크가 걸린 보관본). */
async function archiveFormFromGallery(n) {
  if (!EXCEL_FORM_LABELS[n]) return null;
  rememberDefaultForm(n);
  showBusy(`폼${n} ${EXCEL_FORM_LABELS[n]} 견적서를 보관함에 저장하는 중…`);
  let data;
  try {
    const res = await fetch(`${galleryFileUrl(n)}&save=1`);
    data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `저장 실패 (${res.status})`);
  } catch (e) {
    alert("저장 오류: " + e.message);
    return null;
  } finally {
    hideBusy();
  }
  loadQuoteArchive();
  return data.entry || null;
}

async function saveFormFromGallery(n) {
  const entry = await archiveFormFromGallery(n);
  if (!entry) return;
  const links = (entry.cz_parts || []).length;
  alert(`✔ 견적서 보관함에 저장했습니다.\n\n${entry.filename || ""}${links ? `\n\n부품 ${links}개에 컴퓨존 상품 링크가 걸려 있습니다.` : ""}\n\n⚙️ 설정 → 🗂️ 견적서 목록의 📊 열기로 엽니다.`);
}

// ---------- ✉️ 견적서 메일 발송 창 (Gmail SMTP, app/mail_send.py) ----------
// [✉️ 이메일] → 서버가 Excel 을 만들어 초안으로 보관하고 받는 사람(견적처) · 참조(공급자) · 제목 · 본문을 채워 준다.
// 이 창에서 고치고 첨부 형식(Excel · PDF)을 고른 뒤 [보내기] 를 누르면 서버가 보내는 Gmail 계정으로 보낸다.
const mailModal = $("#mailModal");
let mailDraftId = "";
let mailDocLabel = "견적서"; // 견적서 · 거래명세서 · 작업내역서
let mailAccount = { user: "", configured: false };

async function emailFormFromGallery(n) {
  if (!EXCEL_FORM_LABELS[n]) return;
  rememberDefaultForm(n);
  closeFormGallery();
  showBusy(`폼${n} ${EXCEL_FORM_LABELS[n]} 견적서를 첨부한 메일 준비 중…`);
  let data;
  try {
    const res = await fetch(`${galleryFileUrl(n)}&email=1`);
    data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `메일 준비 실패 (${res.status})`);
  } catch (e) {
    alert("이메일 오류: " + e.message);
    return;
  } finally {
    hideBusy();
  }
  openMailDraft(data);
}

/** 서버가 만든 메일 초안(email=1 응답)으로 발송 창을 채워 연다. 카드 견적 · 직접 만든 견적이 함께 쓴다. */
function openMailDraft(data) {
  if (data.archive_id) loadQuoteArchive();
  mailDraftId = data.draft_id;
  mailDocLabel = data.label || "견적서";
  $("#mailTitle").textContent = `✉️ ${mailDocLabel} 메일 보내기`;
  $("#mailTo").value = data.to || "";
  $("#mailCc").value = data.cc || "";
  $("#mailSubject").value = data.subject || "";
  $("#mailBody").value = data.body || "";
  $("#mailAttachXlsxName").textContent = `${data.filename} (${qaFmtSize(data.size)})`;
  $("#mailAttachPdfName").textContent = data.pdf_available
    ? data.filename.replace(/\.xlsx$/i, ".pdf")
    : "이 PC 에 Excel 이 없어 PDF 를 만들 수 없습니다";
  $("#mailAttachCsvName").textContent = data.filename.replace(/\.xlsx$/i, ".csv");
  $("#mailAttachCsv").checked = false;
  // 기본 첨부는 PDF. Excel · CSV 는 고를 때만 보낸다(PDF 를 만들 수 없는 PC 면 Excel)
  $("#mailAttachXlsx").checked = !data.pdf_available;
  $("#mailAttachPdf").checked = !!data.pdf_available;
  $("#mailAttachPdf").disabled = !data.pdf_available;
  syncMailAccountUI(data.account || mailAccount);
  show(mailModal);
  (data.to ? $("#mailSubject") : $("#mailTo"))?.focus();
}

/** 이미 만든 견적서 파일 · 거래명세서 · 작업내역서를 첨부한 발송 창을 연다. body = downloadDoc 의 doc 과 같다. */
async function mailDoc(body) {
  showBusy("서류를 첨부한 메일 준비 중…");
  let res;
  try {
    res = await postJsonRaw("/api/mail/draft", body);
  } catch (_) {
    res = { ok: false, data: { detail: "서버에 연결할 수 없습니다." } };
  } finally {
    hideBusy();
  }
  if (!res.ok) {
    alert("이메일 오류: " + (res.data?.detail || `메일 준비 실패 (${res.status})`));
    return;
  }
  openMailDraft(res.data);
}

function syncMailAccountUI(account, editing = false) {
  mailAccount = account || { user: "", configured: false };
  const form = !mailAccount.configured || editing;
  $("#mailFrom").textContent = mailAccount.user || "-";
  $("#mailAccountView").classList.toggle("hidden", form);
  $("#mailAccountForm").classList.toggle("hidden", !form);
  if (form) {
    $("#mailUser").value = mailAccount.user || (quoteInfo?.supplier_email || "").trim();
    $("#mailPass").value = "";
  }
}

/** ⚙️ 설정 → 🧩 견적요소의 ✉️ 이메일 설정 칸. 발송 창의 계정 칸과 같은 계정이다. */
function renderMailSettings() {
  $("#setMailUser").value = mailAccount.user || "";
  $("#setMailPass").value = "";
  $("#setMailPass").placeholder = mailAccount.configured ? "저장됨 (바꿀 때만 입력)" : "16자리";
  $("#setMailStatus").textContent = mailAccount.configured
    ? `✔ ${mailAccount.user} 계정으로 견적서 메일을 보냅니다. 비밀번호는 이 PC 에만 암호화해 저장되어 있습니다.`
    : "⚠️ 아직 설정되지 않았습니다. Gmail 일반 비밀번호가 아니라 Google 에서 만든 16자리 앱 비밀번호를 넣으세요.";
}

async function loadMailSettings() {
  try {
    const res = await fetch("/api/mail/account", { cache: "no-store" });
    if (!res.ok) throw new Error();
    mailAccount = await res.json();
    renderMailSettings();
  } catch (_) {
    $("#setMailStatus").textContent = "⚠️ 이메일 계정을 읽지 못했습니다. 설정 창을 다시 열어 주세요.";
  }
}

async function saveMailAccount(userSel = "#mailUser", passSel = "#mailPass") {
  const user = $(userSel).value.trim();
  const password = $(passSel).value;
  showBusy("Gmail 로그인 확인 중…");
  try {
    const res = await postJsonRaw("/api/mail/account", { user, password });
    if (!res.ok) throw new Error(res.data?.detail || "계정을 저장하지 못했습니다.");
    syncMailAccountUI(res.data);
    renderMailSettings();
  } catch (e) {
    alert("보내는 계정 오류: " + e.message);
  } finally {
    hideBusy();
  }
}

async function sendQuoteMail() {
  if (!mailAccount.configured) {
    alert("먼저 위의 보내는 Gmail 주소와 앱 비밀번호를 저장하세요.");
    $("#mailUser")?.focus();
    return;
  }
  const to = $("#mailTo").value.trim();
  if (!to) {
    alert("받는 사람 이메일을 입력하세요.");
    $("#mailTo").focus();
    return;
  }
  const attach = [["pdf", "#mailAttachPdf"], ["xlsx", "#mailAttachXlsx"], ["csv", "#mailAttachCsv"]]
    .filter(([, sel]) => $(sel).checked && !$(sel).disabled)
    .map(([kind]) => kind);
  if (!attach.length) {
    alert("첨부할 형식(PDF · Excel · CSV)을 하나 이상 고르세요.");
    return;
  }
  showBusy(attach.includes("pdf") ? `PDF 만들고 ${to} 에게 ${mailDocLabel} 메일 보내는 중…` : `${to} 에게 ${mailDocLabel} 메일 보내는 중…`);
  let res;
  try {
    res = await postJsonRaw("/api/mail/send", {
      draft_id: mailDraftId,
      to,
      cc: $("#mailCc").value.trim(),
      subject: $("#mailSubject").value,
      body: $("#mailBody").value,
      attach,
    });
  } catch (_) {
    res = { ok: false, status: 0, data: { detail: "서버에 연결할 수 없습니다." } };
  } finally {
    hideBusy();
  }
  if (res.ok) {
    hide(mailModal);
    const attached = (res.data.attach || []).map((k) => FMT_LABELS[k] || k).join(" + ");
    alert(`✔ ${mailDocLabel} 메일을 보냈습니다.\n\n받는 사람: ${res.data.to.join(", ")}${res.data.cc.length ? `\n참조: ${res.data.cc.join(", ")}` : ""}\n첨부: ${attached}\n보낸 계정: ${res.data.from}`);
    return;
  }
  if (res.status === 410) hide(mailModal); // 초안 만료: 창을 닫고 다시 시작하게 한다
  if (res.status === 428) syncMailAccountUI({ user: mailAccount.user, configured: false });
  alert("메일 발송 오류: " + (res.data?.detail || `실패 (${res.status})`));
}

$("#mailAccountEdit")?.addEventListener("click", () => syncMailAccountUI(mailAccount, true));
$("#mailAccountSave")?.addEventListener("click", () => saveMailAccount());
$("#setMailSave")?.addEventListener("click", () => saveMailAccount("#setMailUser", "#setMailPass"));
$("#setMailHelp")?.addEventListener("click", () => show(appPwHelpModal));
$("#mailSend")?.addEventListener("click", sendQuoteMail);
$("#mailCancel")?.addEventListener("click", () => hide(mailModal));
$("#mailClose")?.addEventListener("click", () => hide(mailModal));
// ❓ 앱 비밀번호 가져오는 법 (메일 발송 창 위에 뜨는 안내 팝업)
const appPwHelpModal = $("#appPwHelpModal");
$("#appPwHelpOpen")?.addEventListener("click", () => show(appPwHelpModal));
$("#appPwHelpClose")?.addEventListener("click", () => hide(appPwHelpModal));

$("#formGalleryClose")?.addEventListener("click", closeFormGallery);

// ---------- 🗂️ 견적서 (설정 탭) ----------
// 두 저장소를 한 목록으로 보여 준다(최신순 · 한 목록에 모두).
//   📝 작성본  : 새 견적 만들기로 직접 작성해 저장한 견적(manual_quotes.json) — 다시 열어 고칠 수 있다
//   📥 보관 파일: 카드 · 작성 창에서 Excel 내려받기 · 이메일로 만든 xlsx 사본(quote_archive/)
// 작성본에서 만든 보관 파일은 manual_id 로 원본 작성본과 이어진다(📝 원본 버튼).
let qaEntries = [];
let qaArchiveStats = { count: 0, size: 0, dir: "" };
let mqList = []; // 작성본 목록 (아래 📝 새 견적 만들기 코드와 함께 쓴다)
let hubKind = "all"; // all | manual | archive

function qaFormsLabel(e) {
  if (e.kind === "upload") return e.source_pdf ? "PDF 모양 그대로" : "올린 파일";
  const forms = Array.isArray(e.forms) ? e.forms : [];
  const formText = forms.length === 1
    ? `폼${forms[0]} ${EXCEL_FORM_LABELS[forms[0]] || ""}`.trim()
    : (forms.length ? forms.map((n) => `폼${n}`).join("·") : "전체");
  const marginText = e.margin === null || e.margin === undefined ? "" : (e.margin === 0 ? " · 원가" : ` · ${e.margin}%`);
  return formText + marginText;
}

function qaFmtSize(bytes) {
  const kb = Math.max(1, Math.round((bytes || 0) / 1024));
  return kb >= 1024 ? `${(kb / 1024).toFixed(1)}MB` : `${kb}KB`;
}

/** 보관 파일의 출처 배지: 직접 작성 / Apple / 컴퓨존 */
function hubSourceBadge(e) {
  if (e.kind === "upload") {
    return e.source_pdf
      ? `<span class="hub-src hub-src-upload" title="📤 PDF 를 올려 그 모양 그대로 바꾼 Excel (원본: ${escapeHtml(e.source_file || "")})">📤 PDF</span>`
      : `<span class="hub-src hub-src-upload" title="📤 견적서 올리기로 넣은 Excel 파일">📤 올림</span>`;
  }
  if (e.kind === "manual") return `<span class="hub-src hub-src-manual">📝 직접작성</span>`;
  if (String(e.category || "").startsWith("apple")) return `<span class="hub-src hub-src-apple">🍎 Apple</span>`;
  return `<span class="hub-src hub-src-cz">💻 컴퓨존</span>`;
}

/** 보관 파일을 만든 작성본. manual_id 가 있으면 그것으로, 예전 보관본(manual_id 없음)은 제목 · 거래처 · 금액이 같은 작성본으로 찾는다. */
function hubOriginOf(e) {
  if (e.kind !== "manual") return null;
  if (e.manual_id) return mqList.find((m) => m.id === e.manual_id) || null;
  return mqList.find((m) => (m.title || "컴퓨터 견적") === e.model && (m.customer || "") === (e.customer || "") && m.total === e.total) || null;
}

/** 작성본 · 보관 파일을 같은 모양의 행으로 합친다(날짜 문자열 YYYY-MM-DD HH:MM:SS 내림차순). */
function hubAllRows() {
  const manual = mqList.map((r) => ({
    kind: "manual",
    id: r.id,
    date: r.updated_at || r.created_at || "",
    customer: r.customer || "",
    title: r.title || "(제목 없음)",
    form: `폼${r.form} ${EXCEL_FORM_LABELS[r.form] || ""}`.trim(),
    total: r.total || 0,
    files: qaEntries.filter((e) => hubOriginOf(e)?.id === r.id).length,
    source_pdf: r.source_pdf || "",
    import_warnings: Array.isArray(r.import_warnings) ? r.import_warnings : [],
    source_file: r.source_file || "",
    search: [r.title, r.customer, r.customer_info?.manager, r.customer_info?.phone, r.source_file],
  }));
  const archive = qaEntries.map((e) => ({
    kind: "archive",
    id: e.id,
    date: e.saved_at || "",
    customer: e.customer || "",
    title: (e.kind !== "manual" && e.tab_label ? `${e.tab_label} · ` : "") + (e.model || ""),
    form: qaFormsLabel(e),
    total: e.total || 0,
    entry: e,
    search: [e.customer, e.model, e.filename, e.note, e.tab_label, e.source_file, e.source_path],
  }));
  return [...manual, ...archive].sort((a, b) => String(b.date).localeCompare(String(a.date)));
}

const HUB_STMT_BTN = (kind, id, dis) => `<button type="button" class="btn btn-xs btn-outline" data-act="stmt" data-kind="${kind}" data-id="${id}" ${dis} title="이 견적서의 품목 · 거래처로 거래명세서를 새로 만들어 🧾 거래명세서 목록에 넣습니다(발행일 = 오늘)">🧾 명세서</button>
          <button type="button" class="btn btn-xs btn-outline" data-act="sale" data-kind="${kind}" data-id="${id}" ${dis} title="이 견적서로 거래명세서를 만들어 판매관리의 매출 확정 창으로 넘깁니다 (PIN 필요)">판매처리</button>`;

function hubRowHtml(r) {
  const id = escapeHtml(r.id);
  const date = escapeHtml(String(r.date).slice(0, 16));
  if (r.kind === "manual") {
    const tip = `작성본 · 수정: ${r.date}${r.files ? `\n이 작성본에서 만든 보관 파일 ${r.files}건` : ""}`;
    return `
    <tr class="hub-row-manual" title="${escapeHtml(tip)}">
      <td>${date}</td>
      <td><span class="hub-kind hub-kind-manual">📝 작성본</span>${r.source_pdf ? `<span class="hub-src hub-src-upload" title="📤 PDF 에서 읽어 만든 작성본">📤 PDF</span>` : ""}${r.import_warnings.length ? `<span class="hub-src hub-src-warn" title="${escapeHtml("PDF 에서 읽은 내용을 확인해 주세요 (✏️ 열기 → 💾 저장하면 사라짐)\n· " + r.import_warnings.join("\n· "))}">⚠️ 확인</span>` : ""}</td>
      <td class="qa-ellip">${escapeHtml(r.customer || "-")}</td>
      <td class="qa-ellip">${escapeHtml(r.title)}${r.files ? ` <span class="hub-files" title="이 작성본에서 만든 보관 파일 수">📥${r.files}</span>` : ""}</td>
      <td class="qa-ellip">${escapeHtml(r.form)}</td>
      <td class="qa-num">${r.total ? fmt(r.total) : "-"}</td>
      <td>
        <div class="tr-list-actions">
          <button type="button" class="btn btn-xs btn-primary" data-act="edit" data-kind="manual" data-id="${id}" title="작성 창에서 열어 고치거나 미리보기 · 이메일로 보냅니다">✏️ 열기</button>
          <button type="button" class="btn btn-xs btn-outline" data-act="mail" data-kind="manual" data-id="${id}" title="이 견적서를 첨부한 메일 작성 창을 엽니다(기본 PDF, Excel · CSV 선택 가능)">✉️ 이메일</button>
          <button type="button" class="btn btn-xs btn-outline" data-act="download" data-kind="manual" data-id="${id}" title="PDF · Excel · CSV 중 골라 받습니다(Excel 은 보관 파일로도 남깁니다)">📥 내려받기</button>
          ${r.source_pdf ? `<button type="button" class="btn btn-xs btn-outline" data-act="srcpdf" data-kind="manual" data-id="${id}" title="📤 올린 원본 PDF(${escapeHtml(r.source_file || "")})를 새 탭으로 엽니다">📄 원본</button>` : ""}
          ${HUB_STMT_BTN("manual", id, "")}
          <button type="button" class="btn btn-xs btn-shutdown" data-act="del" data-kind="manual" data-id="${id}" title="작성본 삭제 (보관 파일은 남습니다)">✕ 삭제</button>
        </div>
      </td>
    </tr>`;
  }
  const e = r.entry;
  const src = hubOriginOf(e);
  const tip = [
    e.saved_at && `${e.imported_at ? "견적일" : "저장"}: ${e.saved_at}`,
    e.source_path && `📂 가져온 경로: ${e.source_path}${e.imported_at ? ` (${e.imported_at} 가져옴)` : ""}`,
    e.edited_at && `앱에서 고침: ${e.edited_at}`,
    `서식: ${qaFormsLabel(e)}`,
    e.filename && `파일: ${e.filename} (${qaFmtSize(e.size)})`,
    e.note && `메모: ${e.note}`,
    e.manual_id && !src && "※ 원본 작성본이 삭제됨",
    e.missing && "※ 보관 파일 없음",
  ].filter(Boolean).join("\n");
  const dis = e.missing ? "disabled" : "";
  const origin = e.manual_id || src
    ? `<button type="button" class="btn btn-xs btn-outline" data-act="origin" data-kind="archive" data-id="${id}" ${src ? "" : "disabled"} title="${src ? "이 파일을 만든 작성본을 작성 창에서 엽니다" : "원본 작성본이 삭제되었습니다"}">📝 원본</button>`
    : "";
  // 🧺 장바구니: 컴퓨존 카드 보관본만. 예전 맞춤자동견적 보관본은 부품 상품 번호가 없어 비활성
  const czCat = String(e.category || "");
  const czParts = ["custom", "custom-quote", "game"].includes(czCat);
  const cart = e.kind === "card" && !czCat.startsWith("apple")
    ? (czParts && !e.cz_parts?.length
      ? `<button type="button" class="btn btn-xs btn-outline" disabled title="부품별 상품 번호를 저장하기 전에 보관한 맞춤자동견적이라 담을 수 없습니다 — 같은 견적을 다시 만들어 💾 저장하면 담을 수 있습니다">🧺 장바구니</button>`
      : `<button type="button" class="btn btn-xs btn-outline" data-act="cart" data-kind="archive" data-id="${id}" title="${e.cz_parts?.length ? `견적의 부품 ${e.cz_parts.length}종을` : "이 완제품을"} 컴퓨존 장바구니에 담습니다(컴퓨존 창이 열림)">🧺 장바구니</button>`)
    : "";
  return `
    <tr class="${e.missing ? "is-missing" : ""}" title="${escapeHtml(tip)}">
      <td>${date}</td>
      <td><span class="hub-kind hub-kind-archive">📥 보관</span>${hubSourceBadge(e)}</td>
      <td class="qa-ellip">${escapeHtml(r.customer || "-")}</td>
      <td class="qa-ellip">${escapeHtml(r.title)}</td>
      <td class="qa-ellip">${escapeHtml(r.form)}</td>
      <td class="qa-num">${r.total ? fmt(r.total) : "-"}</td>
      <td>
        <div class="tr-list-actions">
          <button type="button" class="btn btn-xs btn-primary" data-act="open" data-kind="archive" data-id="${id}" ${dis} title="앱 안에서 견적서를 열어 보고, 고쳐서 저장합니다">✏️ 열기</button>
          <button type="button" class="btn btn-xs btn-outline" data-act="mail" data-kind="archive" data-id="${id}" ${dis} title="이 견적서를 첨부한 메일 작성 창을 엽니다(기본 PDF, Excel · CSV 선택 가능)">✉️ 이메일</button>
          <button type="button" class="btn btn-xs btn-outline" data-act="download" data-kind="archive" data-id="${id}" ${dis} title="PDF · Excel · CSV 중 골라 받습니다(컴퓨존 구매용 링크는 뺍니다)">📥 내려받기</button>
          ${origin}
          ${cart}
          ${e.source_pdf ? `<button type="button" class="btn btn-xs btn-outline" data-act="srcpdf" data-kind="archive" data-id="${id}" title="올린 원본 PDF(${escapeHtml(e.source_file || "")})를 새 탭으로 엽니다">📄 PDF</button>` : ""}
          <button type="button" class="btn btn-xs btn-outline" data-act="dir" data-kind="archive" data-id="${id}" ${dis} title="서버 PC 탐색기에서 이 파일을 선택해 보여 줍니다">📂 폴더</button>
          ${HUB_STMT_BTN("archive", id, e.missing && !e.items?.length && !src ? "disabled" : "")}
          <button type="button" class="btn btn-xs btn-shutdown" data-act="del" data-kind="archive" data-id="${id}" title="보관 파일 삭제">✕ 삭제</button>
        </div>
      </td>
    </tr>`;
}

function renderQuoteHub() {
  const all = hubAllRows();
  const nManual = mqList.length;
  const nArchive = qaEntries.length;
  const badge = $("#quoteArchiveCount");
  if (badge) {
    badge.textContent = String(nManual + nArchive);
    badge.classList.toggle("hidden", !(nManual + nArchive));
  }
  const counts = { all: nManual + nArchive, manual: nManual, archive: nArchive };
  document.querySelectorAll("[data-hub-count]").forEach((el) => { el.textContent = counts[el.dataset.hubCount] ?? 0; });
  document.querySelectorAll(".hub-filter-btn").forEach((b) => {
    const on = b.dataset.kind === hubKind;
    b.classList.toggle("btn-primary", on);
    b.classList.toggle("btn-outline", !on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
  const tbody = $("#qaTbody");
  if (!tbody) return;
  const q = ($("#qaSearch")?.value || "").trim().toLowerCase();
  const rows = all.filter((r) => (hubKind === "all" || r.kind === hubKind)
    && (!q || r.search.some((v) => String(v || "").toLowerCase().includes(q))));
  const stats = $("#qaStats");
  if (stats) {
    const shown = rows.length !== counts[hubKind] ? `${rows.length} / ${counts[hubKind]}건` : `${rows.length}건`;
    stats.textContent = `${shown} · 보관 파일 ${qaFmtSize(qaArchiveStats.size)}`;
    stats.title = `보관 폴더: ${qaArchiveStats.dir || ""}`;
  }
  if (!rows.length) {
    const empty = counts[hubKind]
      ? "검색 결과가 없습니다."
      : "견적서가 없습니다. ➕ 새 견적 만들기로 작성하거나, 카드의 📥 엑셀 견적서를 내려받으면 여기에 쌓입니다.";
    tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--muted);padding:14px;">${empty}</td></tr>`;
    return;
  }
  tbody.innerHTML = rows.map(hubRowHtml).join("");
}

// 예전 이름으로 부르는 곳(작성 창 · 다운로드 후 갱신)이 그대로 동작하도록 남겨 둔다
const renderQuoteArchive = renderQuoteHub;

async function loadQuoteArchive() {
  try {
    const res = await fetch("/api/quotes/archive", { cache: "no-store" });
    const data = await res.json();
    qaEntries = data.entries || [];
    qaArchiveStats = { count: data.count || 0, size: data.size || 0, dir: data.dir || "" };
  } catch (_) {
    qaEntries = [];
  }
  renderQuoteHub();
}

/** ✏️ 열기: 📥 보관 견적서를 작성 창에서 연다. 앱 서식이 아닌 파일(올린 파일 등)은 실제 모양부터 보여 준다. */
async function qaOpenInApp(id) {
  showBusy("견적서 여는 중…");
  let data;
  try {
    const res = await fetch(`/api/quotes/archive/${encodeURIComponent(id)}/edit`, { cache: "no-store" });
    data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `열기 실패 (${res.status})`);
  } catch (e) {
    alert("견적서를 열지 못했습니다: " + e.message);
    return;
  } finally {
    hideBusy();
  }
  openMqEditor(data.quote, data.quote.form, data);
  if (!data.in_place) showMqOriginal();
}

async function qaOpenFile(id) {
  let res;
  try {
    res = await postJsonRaw(`/api/quotes/archive/${encodeURIComponent(id)}/open`, {});
  } catch (_) {
    alert("서버에 연결할 수 없습니다.");
    return;
  }
  if (!res.ok) alert(res.data?.detail || "파일을 열지 못했습니다.");
}

async function qaDelete(id) {
  const e = qaEntries.find((x) => x.id === id);
  const label = e ? `${e.customer || "-"} · ${e.model || ""}${e.total ? ` · ${fmt(e.total)}` : ""}` : id;
  if (!confirm(`보관함에서 삭제할까요?\n${label}\n(보관 파일도 함께 지워집니다)`)) return;
  try {
    const res = await fetch(`/api/quotes/archive/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (!res.ok) throw new Error("삭제에 실패했습니다.");
  } catch (err) {
    alert(err.message);
  }
  loadQuoteArchive();
}

async function qaOpenDir(id = "") {
  let res;
  try {
    res = await postJsonRaw("/api/quotes/archive/open-dir", id ? { id } : {});
  } catch (_) {
    alert("서버에 연결할 수 없습니다.");
    return;
  }
  if (!res.ok) alert(res.data?.detail?.message || res.data?.detail || "폴더를 열지 못했습니다.");
}

/** 백업 폴더(작업내역서와 공용)에 ZIP 백업. 폴더가 없거나 사라졌으면 선택 창을 띄운 뒤 다시 시도한다. */
async function backupZipToFolder({ url, btnSel, busyText, doneLabel }) {
  const btn = $(btnSel);
  if (btn) btn.disabled = true;
  try {
    if (!trBackupDir) {
      const dir = await chooseTrBackupDir();
      if (!dir) return;
    }
    showBusy(busyText);
    let res;
    try {
      res = await postJsonRaw(url, {});
    } finally {
      hideBusy();
    }
    if (res.status === 428) {
      trBackupDir = "";
      syncTrBackupDirUI();
      const dir = await chooseTrBackupDir();
      if (!dir) return;
      showBusy(busyText);
      try {
        res = await postJsonRaw(url, {});
      } finally {
        hideBusy();
      }
    }
    if (!res.ok || !res.data.ok) {
      const d = res.data?.detail;
      throw new Error((d && (d.message || d)) || "백업에 실패했습니다.");
    }
    const openIt = confirm(
      `✔ 백업 완료 — ${doneLabel(res.data)}\n\n파일: ${res.data.path}\n크기: ${qaFmtSize(res.data.size)}\n\n백업 폴더를 열까요? (서버 PC 화면의 탐색기에 열립니다)`
    );
    if (openIt) await openTrBackupDir(res.data.path);
  } catch (e) {
    alert("백업 오류: " + e.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

function qaBackup() {
  return backupZipToFolder({
    url: "/api/quotes/archive/backup",
    btnSel: "#qaBtnBackup",
    busyText: "보관함을 ZIP 으로 묶는 중…",
    doneLabel: (d) => `견적서 ${d.count}건`,
  });
}

/** 🧾 명세서: 견적서 한 줄로 거래명세서를 만들어 목록에 넣는다. 같은 견적서로 만든 명세서가 있으면 한 번 묻는다 */
async function hubMakeStatement(kind, id, btn) {
  const ref = `${kind}:${id}`;
  const prev = tsList.filter((s) => s.quote_ref === ref);
  if (prev.length && !confirm(`이 견적서로 만든 거래명세서가 이미 있습니다(${prev.map((s) => s.doc_no).join(", ")}).\n하나 더 만들까요?`)) return;
  btn.disabled = true;
  showBusy("거래명세서 만드는 중…");
  let res;
  try {
    res = await postJsonRaw("/api/trade-statements/from-quote", { kind, id });
  } catch (_) {
    res = { ok: false, data: { detail: "서버에 연결할 수 없습니다." } };
  } finally {
    hideBusy();
    btn.disabled = false;
  }
  if (!res.ok) {
    alert("⚠️ " + (res.data?.detail || "거래명세서를 만들지 못했습니다."));
    return;
  }
  await loadTsList();
  const s = res.data.statement;
  const warn = (res.data.warnings || []).map((w) => `\n· ${w}`).join("");
  const msg = `✔ 거래명세서 ${s.doc_no}를 만들었습니다.\n${s.customer || "-"} · ${s.title || ""} · ${fmt(s.total)} (${s.items.length}줄)${warn ? `\n\n확인해 주세요:${warn}` : ""}\n\n🧾 거래명세서 목록으로 갈까요?`;
  if (confirm(msg)) switchSettingsTab("statement");
}

function refreshQuoteHub() {
  return Promise.all([loadMqList(), loadQuoteArchive()]);
}

$("#qaSearch")?.addEventListener("input", renderQuoteHub);
$("#qaBtnRefresh")?.addEventListener("click", refreshQuoteHub);
$("#qaBtnOpenDir")?.addEventListener("click", () => qaOpenDir());
$("#qaBtnBackup")?.addEventListener("click", qaBackup);
document.querySelectorAll(".hub-filter-btn").forEach((b) => b.addEventListener("click", () => {
  hubKind = b.dataset.kind || "all";
  renderQuoteHub();
}));
$("#mqBtnToggleForms")?.addEventListener("click", (e) => {
  const strip = $("#mqFormStrip");
  if (!strip) return;
  renderMqFormGrid();
  const open = strip.classList.contains("hidden");
  strip.classList.toggle("hidden", !open);
  e.currentTarget.setAttribute("aria-expanded", open ? "true" : "false");
  e.currentTarget.textContent = open ? "▲ 서식 접기" : "➕ 새 견적 만들기";
});
$("#qaTbody")?.addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-act]");
  if (!btn || btn.disabled) return;
  const { act, kind, id } = btn.dataset;
  if (act === "stmt") {
    hubMakeStatement(kind, id, btn);
    return;
  }
  if (act === "sale") {
    sendToSales(btn, async () => ({ kind, id }));
    return;
  }
  if (kind === "manual") {
    const rec = mqList.find((r) => r.id === id);
    if (act === "edit" && rec) openMqEditor(rec);
    else if (act === "download" && rec) openFormatMenu(btn, (fmt) => downloadMq(fmt, rec));
    else if (act === "mail" && rec) emailMq(rec);
    else if (act === "srcpdf") window.open(`/api/manual-quotes/${encodeURIComponent(id)}/source-pdf`, "_blank", "noopener");
    else if (act === "del") deleteMq(id);
    return;
  }
  if (act === "open") qaOpenInApp(id);
  else if (act === "mail") mailDoc({ kind: "archive", id });
  else if (act === "download") openFormatMenu(btn, (fmt) => downloadDoc({ kind: "archive", id }, fmt));
  else if (act === "cart") qaStartCompuzoneCart(id);
  else if (act === "dir") qaOpenDir(id);
  else if (act === "srcpdf") window.open(`/api/quotes/archive/${encodeURIComponent(id)}/source-pdf`, "_blank", "noopener");
  else if (act === "del") qaDelete(id);
  else if (act === "origin") {
    const entry = qaEntries.find((x) => x.id === id);
    const rec = entry && hubOriginOf(entry);
    if (rec) openMqEditor(rec);
  }
});
// 📤 견적서 올리기: Excel 은 보관 파일로, PDF 는 읽어서 작성본으로 (서버 app/quote_import.py)
$("#qaBtnUpload")?.addEventListener("click", () => {
  const inp = $("#qaUploadFile");
  if (!inp) return;
  inp.value = "";
  inp.click();
});
$("#qaUploadFile")?.addEventListener("change", async (e) => {
  const files = [...(e.target.files || [])];
  if (!files.length) return;
  const done = [];
  const failed = [];
  for (let i = 0; i < files.length; i += 1) {
    const f = files[i];
    const isPdf = /\.pdf$/i.test(f.name);
    const isOld = /\.(xls|xlsm)$/i.test(f.name);
    showBusy(`견적서 올리는 중… (${i + 1}/${files.length}) ${f.name}${isPdf ? " — PDF 모양 그대로 Excel 로 바꾸는 중" : isOld ? " — Excel 로 .xlsx 변환 중" : ""}`);
    try {
      // 다른 폴더의 파일은 고른 뒤 옮겨졌거나 · 다른 프로그램이 잠갔거나 · 클라우드(OneDrive 등)에만 있어 브라우저가 못 읽을 수 있다.
      // 그때 fetch 는 "Failed to fetch" 만 내므로 먼저 직접 읽어 이유를 알려 준다.
      let buf;
      try {
        buf = await f.arrayBuffer();
      } catch (readErr) {
        throw new Error("파일을 읽지 못했습니다. 다른 프로그램(Excel 등)에서 열려 있거나, 고른 뒤 옮겨졌거나, "
          + "OneDrive 처럼 이 PC 에 내려받지 않은 파일인지 확인해 주세요. 바탕화면 등 이 PC 폴더로 복사해 다시 올려 보세요.");
      }
      if (!buf.byteLength) throw new Error("빈 파일입니다(0바이트).");
      const fd = new FormData();
      fd.append("file", new Blob([buf]), f.name);
      let res;
      try {
        res = await fetch("/api/quotes/upload", { method: "POST", body: fd });
      } catch (netErr) {
        throw new Error(`서버에 보내지 못했습니다(${netErr.message}). 앱 서버가 켜져 있는지 확인해 주세요.`);
      }
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `올리기 실패 (${res.status})`);
      const en = data.entry;
      const info = [
        data.converted_from && "Excel 로 .xlsx 변환",
        isPdf && `PDF 모양 그대로 Excel · ${data.pages}쪽${data.pictures ? ` · 그림 ${data.pictures}개` : ""}`,
        en.customer && `거래처 ${en.customer}`,
        en.total && `${fmt(en.total)}원`,
      ].filter(Boolean).join(" · ");
      done.push(`📥 ${f.name} → 보관 파일${info ? ` (${info})` : ""}`);
    } catch (err) {
      failed.push(`✕ ${f.name}: ${err.message}`);
    }
  }
  hideBusy();
  await refreshQuoteHub();
  const lines = [];
  if (done.length) lines.push(`✔ ${done.length}개 올림 — 🗂️ 견적서 목록의 📥 보관 파일에서 📊 열기로 엽니다`, ...done);
  if (failed.length) lines.push("", `✕ ${failed.length}개 실패`, ...failed);
  alert(lines.join("\n"));
});

// 📂 폴더째 가져오기: 최상위 폴더를 고르면 아래 모든 견적서를 📥 보관 파일로 (서버 app/quote_folder_import.py)
const qf = { path: "", job: "", timer: 0 };
function qfSetPreview(html) {
  $("#qfPreview").innerHTML = html;
}
function qfReset() {
  qf.path = "";
  $("#qfStart").disabled = true;
  hide($("#qfProgressWrap"));
  hide($("#qfLog"));
  $("#qfLog").textContent = "";
  hide($("#qfCancel"));
  qfSetPreview("");
}
async function qfPick(typed) {
  qfReset();
  qfSetPreview(typed ? "🔍 폴더를 확인하는 중…" : "📁 서버 PC 화면에 뜬 폴더 선택 창에서 최상위 폴더를 고르세요…");
  try {
    const res = await fetch("/api/quotes/import-folder/pick", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ dir: typed || "" }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `확인 실패 (${res.status})`);
    if (!data.ok) {
      qfSetPreview(escapeHtml(data.message || "폴더를 고르지 않았습니다."));
      return;
    }
    qf.path = data.path;
    $("#qfPath").value = data.path;
    const exts = Object.entries(data.by_ext || {}).map(([k, v]) => `${k} ${v}`).join(" · ");
    if (!data.count) {
      qfSetPreview(`<span class="qf-err">이 폴더 아래에 Excel · PDF 견적서가 없습니다.</span>`);
      return;
    }
    qfSetPreview(`견적서 <b>${fmt(data.count)}</b>개 (${escapeHtml(exts)}) · 거래처 폴더 <b>${fmt(data.customers)}</b>개
      ${data.customer_sample?.length ? `<div class="qf-sample">거래처: ${escapeHtml(data.customer_sample.join(", "))}${data.customers > data.customer_sample.length ? " …" : ""}</div>` : ""}
      <div class="qf-sample">예: ${escapeHtml((data.sample || []).slice(0, 3).join("  |  "))}</div>`);
    $("#qfStart").disabled = false;
  } catch (e) {
    qfSetPreview(`<span class="qf-err">⚠️ ${escapeHtml(e.message)}</span>`);
  }
}
function qfRender(st) {
  const pct = st.total ? Math.round((st.done / st.total) * 100) : 0;
  $("#qfBarFill").style.width = `${pct}%`;
  const phase = st.state === "scanning" ? "폴더 훑는 중…" : `${fmt(st.done)} / ${fmt(st.total)} (${pct}%)`;
  $("#qfProgressText").textContent = `${phase} · 넣음 ${fmt(st.added)} · 이미 있음 ${fmt(st.skipped)} · 실패 ${fmt(st.failed_count || 0)}`
    + (st.current ? ` — ${st.current}` : "");
  if (st.failed?.length) {
    show($("#qfLog"));
    $("#qfLog").textContent = st.failed.map((f) => `✕ ${f.file}\n   ${f.error}`).join("\n");
  }
}
async function qfPoll() {
  try {
    const res = await fetch(`/api/quotes/import-folder/${qf.job}`);
    const st = await res.json();
    if (!res.ok) throw new Error(st.detail || res.status);
    qfRender(st);
    if (["done", "cancelled", "error"].includes(st.state)) {
      clearInterval(qf.timer);
      qf.timer = 0;
      qf.job = "";
      hide($("#qfCancel"));
      $("#qfStart").disabled = false;
      $("#qfBrowse").disabled = $("#qfScan").disabled = false;
      await refreshQuoteHub();
      const head = st.state === "done" ? "✔ 가져오기를 마쳤습니다." : st.state === "cancelled" ? "⏹ 멈췄습니다." : `⚠️ 중단됨: ${st.error || ""}`;
      $("#qfProgressText").textContent = `${head} 넣음 ${fmt(st.added)} · 이미 있음 ${fmt(st.skipped)} · 실패 ${fmt(st.failed_count || 0)}`
        + (st.customers_added ? ` · 거래처 ${fmt(st.customers_added)}곳 등록` : "") + ` · ${st.elapsed}초`;
    }
  } catch (e) {
    $("#qfProgressText").textContent = `⚠️ 진행 상황을 읽지 못했습니다: ${e.message}`;
  }
}
$("#qaBtnImportFolder")?.addEventListener("click", () => {
  if (!qf.job) qfReset();
  show($("#qfImportModal"));
});
$("#qfClose")?.addEventListener("click", () => hide($("#qfImportModal"))); // 닫아도 작업은 서버에서 계속된다
$("#qfBrowse")?.addEventListener("click", () => qfPick(""));
$("#qfScan")?.addEventListener("click", () => {
  const typed = $("#qfPath").value.trim();
  if (typed) qfPick(typed);
});
$("#qfPath")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("#qfScan").click();
});
$("#qfStart")?.addEventListener("click", async () => {
  if (!qf.path || qf.job) return;
  try {
    const res = await fetch("/api/quotes/import-folder", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dir: qf.path, register_customers: $("#qfRegCust").checked }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `시작 실패 (${res.status})`);
    qf.job = data.job_id;
    $("#qfStart").disabled = true;
    $("#qfBrowse").disabled = $("#qfScan").disabled = true;
    show($("#qfProgressWrap"));
    show($("#qfCancel"));
    hide($("#qfLog"));
    $("#qfLog").textContent = "";
    qf.timer = setInterval(qfPoll, 700);
    qfPoll();
  } catch (e) {
    qfSetPreview(`<span class="qf-err">⚠️ ${escapeHtml(e.message)}</span>`);
  }
});
$("#qfCancel")?.addEventListener("click", () => {
  if (qf.job) fetch(`/api/quotes/import-folder/${qf.job}/cancel`, { method: "POST" });
});

// 시작 시 견적서 탭의 건수 배지 (작성본은 아래 새 견적 만들기 코드 끝에서 읽는다)
loadQuoteArchive();

/** 모니터·무선키보드 공통 표시: "{이름} (포함됨|제외됨)" */
function extraStatusText(included) {
  return included ? "포함됨" : "제외됨";
}

function syncExtraToggleUI({ included, labelSel, btnSel, name, text, title }) {
  const status = extraStatusText(included);
  const label = $(labelSel);
  const btn = $(btnSel);
  // ③ 줄에는 고른 것만 보이므로 버튼 글자는 이름만, 말풍선은 "포함됨" / "제외됨" 그대로
  if (label) label.textContent = text || name;
  if (btn) {
    btn.classList.toggle("extra-off", !included);
    btn.classList.toggle("extra-on", included);
    btn.setAttribute("aria-pressed", included ? "true" : "false");
    btn.title = title || `${name} ${status}`;
  }
}

/** 고른 모니터 대수(모델마다 수량을 더함) */
function monitorCount() {
  return (quoteExtras.monitor || []).reduce((n, m) => n + (Number(m.qty) || 1), 0);
}

/** 고른 채로 ③ 줄에서 꺼 둔 품목인지 (모니터 · 키.마 · 세팅비) */
function extraIsOff(kind) {
  return (quoteExtras.off || []).includes(kind);
}

/** ③ 줄 버튼 말풍선: 고른 모델 · 금액 */
function extraPickTitle(kind, label) {
  const it = quoteExtras[kind];
  const mark = extraIsOff(kind) ? "X (꺼 둠)" : "O";
  const how = `클릭하면 견적${extraIsOff(kind) ? "에 다시 넣습니다" : "에서 뺍니다"} · 제품 · 금액은 ➕ 추가옵션에서`;
  if (kind === "setup") {
    return it ? `세팅비 ${mark} — ${fmt(it.price)} · ${how}`
      : "세팅비 X";
  }
  if (!it) return `${label} X`;
  if (kind === "monitor") {
    return `${label} ${mark} — ${it.map((m) => `${m.name} · ${fmt(separateMarginUnit(m.price, extraMarginPercent()))} × ${m.qty}`).join(" / ")} · ${how}`;
  }
  return `${label} ${mark} — ${it.name} · ${fmt(separateMarginUnit(it.price, extraMarginPercent()))} · ${how}`;
}

/** ③ 줄 버튼: ➕ 추가옵션에서 고른 것만 보인다(꺼 둔 것은 흐리게). 고르지 않은 것은 숨긴다. 💰 단가표시 · 💳 마진은 늘 보인다 */
function syncExtraIndicators() {
  const apple = currentStore === "apple";
  const showIf = (sel, on) => $(sel)?.classList.toggle("ind-hidden", !on);
  showIf("#btnMonitorToggle", !!quoteExtras.monitor);
  showIf("#btnKeyboardToggle", !!quoteExtras.keyboard);
  showIf("#btnRam32Toggle", !!ramPickFor(ramCard()));
  showIf("#btnSetupToggle", !!quoteExtras.setup);
  const chips = $("#customExtraChips");
  if (chips) {
    const rows = apple ? [] : quoteExtras.custom || [];
const notebook = currentCat === "price" && priceTargetType === "notebook";
    chips.innerHTML = rows.map((r, i) => `<button type="button" class="btn btn-outline btn-sm extra-toggle ${r.off ? "extra-off" : "extra-on"}${notebook ? " extra-na" : ""} custom-extra-chip" data-extra="custom" data-index="${i}" aria-pressed="${r.off ? "false" : "true"}" title="${notebook ? "이 견적 분류에는 적용되지 않습니다" : `📌 사용자 추가 품목 ${r.off ? "X (꺼 둠)" : "O"} — ${escapeHtml(r.name)} · ${fmt(r.price)} × ${r.qty} · 클릭하면 견적${r.off ? "에 다시 넣습니다" : "에서 뺍니다"}`}"><span class="btn-icon">📌</span><span class="ib-keep">${escapeHtml(r.name)}</span></button>`).join("");
  }
  renderExtraOpt();
}

/** ③ 줄 버튼: 고른 내용은 서버에 둔 채 견적에 넣기/빼기만 바꾸고 목록을 다시 불러온다 */
let extraToggleBusy = false;
async function toggleExtra(body) {
  if (extraToggleBusy) return; // 연달아 눌러 요청이 엇갈리지 않게
  extraToggleBusy = true;
  $(".nav-toggles")?.classList.add("is-busy");
  try {
    const res = await fetch("/api/quote-extras-toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    if (body.kind === "ram" && quoteData) quoteData.ramStale = true;
    applyQuoteExtras(data.extras);
    reloadQuotesForExtras(body.kind);
  } catch (e) {
    alert("⚠️ " + e.message);
    await loadQuoteExtras();
  } finally {
    extraToggleBusy = false;
    $(".nav-toggles")?.classList.remove("is-busy");
  }
}

$(".nav-toggles")?.addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (!btn || btn.classList.contains("extra-na")) return;
  if (btn.id === "btnMarginCycle") { cycleQuoteMargin(); return; }
  const kind = btn.dataset.extra;
  if (kind === "unitprice") toggleUnitPrices();
  else if (kind === "custom") {
    const index = Number(btn.dataset.index);
    const row = (quoteExtras.custom || [])[index];
    if (row) toggleExtra({ kind, index, name: row.name, on: !!row.off });
  } else if (kind === "ram32") {
    const q = ramCard();
    const saved = ramPickFor(q);
    if (!saved) return;
    if (!saved.off && !q.ram_pick?.mode && !quoteData?.ramStale) openExtraOpt(); // RAM ! — 지금 카드에 안 맞으니 다시 고르게 한다
    else toggleExtra({ kind: "ram", product_no: q.product_no, on: !!saved.off });
  } else if (kind) toggleExtra({ kind, on: extraIsOff(kind) });
});

/** 🧠 RAM 을 고를 카드: 지금 선택한 카드(완제품 · 금액대별 조립PC, 메모리 슬롯 정보가 있는 것). 없으면 null */
function ramCard() {
  if (currentStore === "apple" || currentCat === "custom") return null;
  if (currentCat === "price" && priceTargetType === "notebook") return null;
  if (quoteDataCat !== currentCat) return null; // 화면의 목록이 아직 예전 분류(다른 목록을 불러오는 중)
  const q = (quoteData?.quotes || [])[activeTab];
  return q && q.product_no && q.ram_info?.slot ? q : null;
}

function ramPickFor(q) {
  return q ? (quoteExtras.ram || {})[String(q.product_no)] || null : null;
}

/** 🧠 RAM 표시: 지금 선택한 카드의 RAM 선택 상태(O/X)와 말풍선. 카드를 바꿀 때마다(renderDetail) 다시 맞춘다 */
function syncRamButton() {
  syncRamButtonState();
  syncExtraIndicators();
}

function syncRamButtonState() {
  const btn = $("#btnRam32Toggle");
  if (!btn || currentStore === "apple") return;
  const q = ramCard();
  if (!q) {
    syncExtraToggleUI({ included: false, labelSel: "#ram32ToggleLabel", btnSel: "#btnRam32Toggle", name: "RAM" });
    const why = currentCat === "custom" ? "RAM (맞춤견적 제외)" : "RAM (해당 없음)";
    setExtraNa(btn, true, "#ram32ToggleLabel", why);
    btn.title = currentCat === "custom"
      ? "맞춤자동견적은 위자드에서 정한 램 구성을 따르므로 RAM 을 따로 고르지 않습니다"
      : "메모리 슬롯 정보가 있는 완제품 · 금액대별 조립PC 카드를 고르면 RAM 을 정할 수 있습니다";
    return;
  }
  setExtraNa(btn, false);
  const saved = ramPickFor(q);
  // O/X 는 서버가 실제로 이 카드에 적용한 결과(q.ram_pick) 기준. 저장된 선택이 지금 카드에 안 맞으면(빈 슬롯이 없어짐 ·
  // 사양 변경 선택지가 사라짐) 적용되지 않으므로 RAM ! 로 알린다
  const pick = q.ram_pick?.mode && !saved?.off ? q.ram_pick : null;
  if (saved?.off) {
    syncExtraToggleUI({
      included: false, labelSel: "#ram32ToggleLabel", btnSel: "#btnRam32Toggle", name: "RAM",
      title: `RAM X (꺼 둠) — ${q.model || ""} · ${saved.name} · 클릭하면 견적에 다시 넣습니다`,
    });
    return;
  }
  if (saved && !pick && quoteData?.ramStale) {
    // 방금 RAM 을 바꿔 새 목록을 받는 중(quoteData 가 바뀌면 ramStale 도 사라진다) — 적용 결과를 아직 모르니 ! 로 알리지 않는다
    syncExtraToggleUI({ included: true, labelSel: "#ram32ToggleLabel", btnSel: "#btnRam32Toggle", name: "RAM", title: `RAM — ${saved.name} 적용 중…` });
    return;
  }
  if (saved && !pick) {
    syncExtraToggleUI({
      included: false, labelSel: "#ram32ToggleLabel", btnSel: "#btnRam32Toggle", name: "RAM", text: "RAM !",
      title: `RAM ! — ${q.model || ""}: 저장해 둔 RAM(${saved.name})이 지금 이 카드에 맞지 않아 견적에 들어가지 않았습니다`
        + "(빈 슬롯이 없어졌거나 컴퓨존 사양 변경 선택지가 바뀜). 클릭하면 ➕ 추가옵션이 열립니다 — 다시 고르거나 빼세요",
    });
    return;
  }
  const info = q.ram_info;
  const slotTxt = info.mb_slots ? `메인보드 슬롯 ${info.used}/${info.mb_slots} 사용` : "슬롯 수 모름";
  const card = `[${q.tab_label || q.tier || ""}] ${q.model || ""}`;
  let title;
  if (!pick) title = `RAM X — ${card} · ${info.mem_type || ""} ${slotTxt}`;
  else if (pick.mode === "change") title = `RAM O (사양 변경) — ${card} · ${pick.name} × ${pick.ea} · 클릭하면 견적에서 뺍니다`;
  else title = `RAM O (추가) — ${card} · ${pick.name} × ${pick.qty} 추가 · 클릭하면 견적에서 뺍니다`;
  // (pick 은 서버 적용 결과라 수량은 빈 슬롯 수로 줄었을 수 있다)
  syncExtraToggleUI({ included: !!pick, labelSel: "#ram32ToggleLabel", btnSel: "#btnRam32Toggle", name: "RAM", title });
}

function updateExtraButtonsVisibility() {
  const apple = currentStore === "apple";
  const monitorBtn = $("#btnMonitorToggle");
  const keyboardBtn = $("#btnKeyboardToggle");
  const setupBtn = $("#btnSetupToggle");
  const unitPriceBtn = $("#btnUnitPriceToggle");
  const marginBtn = $("#btnMarginCycle");
  if (apple) {
    hide(monitorBtn);
    hide(keyboardBtn);
    hide($("#btnRam32Toggle"));
    if (isMacCategory(currentCat)) show(setupBtn);
    else hide(setupBtn);
    // Apple 견적은 세부 단가를 사양으로만 표기하므로 단가 토글·마진이 의미 없다.
    hide(unitPriceBtn);
    hide(marginBtn);
  } else {
    // 컴퓨존: 옵션 줄 배치가 바뀌지 않게 다 보이고, 이 분류에 안 맞는 것만 흐리게(extraNa) 한다.
    // 노트북 검색에는 모니터·키보드·세팅비·메모리 옵션이 적용되지 않고, RAM 은 맞춤자동견적에도 적용되지 않는다
    // (맞춤자동견적은 고른 램 구성을 따른다).
    const notebook = currentCat === "price" && priceTargetType === "notebook";
    [monitorBtn, keyboardBtn, setupBtn, $("#btnRam32Toggle"), unitPriceBtn, marginBtn].forEach(show);
    setExtraNa(monitorBtn, notebook);
    setExtraNa(keyboardBtn, notebook);
    setExtraNa(setupBtn, notebook);
    syncRamButtonState();
  }
  if (apple) [monitorBtn, keyboardBtn, setupBtn, $("#btnRam32Toggle")].forEach((b) => setExtraNa(b, false));
  syncExtraIndicators();
}

/** 이 분류에 적용되지 않는 옵션 버튼을 흐리게 한다(disabled 대신 class — 말풍선이 계속 보이게). */
function setExtraNa(btn, na, labelSel = "", naText = "") {
  if (!btn) return;
  btn.classList.toggle("extra-na", na);
  btn.setAttribute("aria-disabled", na ? "true" : "false");
  if (na) {
    btn.title = "이 견적 분류에는 적용되지 않습니다";
    if (labelSel && $(labelSel)) $(labelSel).textContent = naText;
  }
}

function updateExtrasUI() {
  // 모니터 · 키.마 · RAM: 컴퓨존에서 고른 상품이 있으면 포함, 세팅비: 금액을 넣었으면 포함
  syncExtraToggleUI({
    included: includeMonitor,
    labelSel: "#monitorToggleLabel",
    btnSel: "#btnMonitorToggle",
    name: "모니터",
    text: monitorCount() > 1 ? `모니터 ${monitorCount()}` : "모니터",
    title: extraPickTitle("monitor", "모니터"),
  });
  syncExtraToggleUI({
    included: includeKeyboard,
    labelSel: "#keyboardToggleLabel",
    btnSel: "#btnKeyboardToggle",
    name: "키.마",
    title: extraPickTitle("keyboard", "키보드+마우스"),
  });
  syncExtraToggleUI({
    included: includeSetup,
    labelSel: "#setupToggleLabel",
    btnSel: "#btnSetupToggle",
    name: "세팅비",
    title: extraPickTitle("setup", "세팅비"),
  });
  syncExtraToggleUI({
    included: showUnitPrices,
    labelSel: "#unitPriceToggleLabel",
    btnSel: "#btnUnitPriceToggle",
    name: "단가",
    text: showUnitPrices ? "단가표시" : "단가미표시",
    title: showUnitPrices
      ? "품목별 단가·금액을 표시 중입니다 — 클릭하면 숨깁니다"
      : "품목별 단가·금액을 숨기고 합계만 보여 줍니다 — 클릭하면 표시합니다",
  });
  updateExtraButtonsVisibility();
  syncMarginUI();
  if (typeof syncCzNav === "function") syncCzNav();
}

/** 서버가 돌려준 추가 품목으로 O/X 상태를 맞춘다 */
function applyQuoteExtras(extras) {
  quoteExtras = extras || {};
  includeMonitor = !!quoteExtras.monitor && !extraIsOff("monitor");
  includeKeyboard = !!quoteExtras.keyboard && !extraIsOff("keyboard");
  includeRam32 = Object.values(quoteExtras.ram || {}).some((p) => !p.off);
  includeSetup = !!quoteExtras.setup && !extraIsOff("setup");
  updateExtrasUI();
}

/** 모니터 · 키.마 공용 마진율(%) — ➕ 추가옵션 창 #xoMkSeg */
function extraMarginPercent() {
  return Number(quoteExtras.margin) || 0;
}

// ➕ 추가옵션 창의 모니터 · 키.마 마진 단추
const EXTRA_MARGIN_CYCLE = [30, 25, 20, 15, 10, 0];

/** 마진율을 저장하고, 품목은 그대로라 다시 수집하지 않고 카드 금액 · 열린 고르기 창 단가만 다시 그린다 */
let extraMarginSeq = 0;

async function saveExtraMargin(m) {
  if (m === extraMarginPercent()) return;
  // 빠르게 여러 번 눌러도 한 단계씩 넘어가게 화면부터 바꾸고, 마지막 요청의 응답만 반영한다
  quoteExtras.margin = m;
  redrawForExtraMargin();
  const seq = ++extraMarginSeq;
  try {
    const res = await fetch("/api/quote-extras-margin", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ margin: m }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    if (seq === extraMarginSeq) applyQuoteExtras(data.extras);
  } catch (e) {
    alert("모니터 · 키.마 마진율을 저장하지 못했습니다: " + e.message);
    await loadQuoteExtras();
    redrawForExtraMargin();
  }
}

function redrawForExtraMargin() {
  renderExtraOpt();
  if (quoteData?.quotes) {
    renderTabs(quoteData.quotes);
    renderDetail(quoteData.quotes);
    applyResultView();
  }
  if (!$("#czExtraModal")?.classList.contains("hidden") && xpState.kind !== "ram") {
    renderExtraCurrent();
    if (xpState.data) renderExtraList(xpState.data);
  }
}

async function loadQuoteExtras() {
  try {
    const r = await fetch("/api/quote-extras", { cache: "no-store" });
    if (r.ok) applyQuoteExtras((await r.json()).extras);
  } catch (_) { /* 못 읽으면 모두 X 로 시작 */ }
}

/** 추가 품목 하나를 고르거나(item) 뺀다(null). RAM 은 카드 상품 번호(productNo)마다. 저장한 뒤 지금 목록을 다시 불러온다 */
async function saveQuoteExtra(kind, item, productNo = 0, { reload = true } = {}) {
  const qs = productNo ? `?product_no=${encodeURIComponent(productNo)}` : "";
  const res = await fetch(`/api/quote-extras/${kind}${qs}`, item
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(item) }
    : { method: "DELETE" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  if (kind === "ram" && reload && quoteData) quoteData.ramStale = true;
  applyQuoteExtras(data.extras);
  if (reload) {
    reloadQuotesForExtras(kind);
  } else if (quoteData?.quotes) {
    // 마진만 바뀌면 품목은 그대로라 다시 수집하지 않고 화면 금액만 다시 그린다
    renderTabs(quoteData.quotes);
    renderDetail(quoteData.quotes);
    applyResultView();
  }
}

function reloadQuotesForExtras(kind = "") {
  if (!hasLoadedOnce) return;
  // 지금 목록에 적용되지 않는 품목이면 다시 불러오지 않는다(Apple 은 세팅비만, 맞춤자동견적 · 노트북은 RAM 제외)
  const notebook = currentCat === "price" && priceTargetType === "notebook";
  if (currentStore === "apple" && kind !== "setup") return;
  if (kind === "ram" && (currentCat === "custom" || notebook)) return;
  const keepProduct = (quoteData?.quotes || [])[activeTab]?.product_no || 0; // 다시 불러와도 같은 카드 선택 유지
  if (currentCat === "price" && lastPriceQuery) {
    submitPriceSearch({ keepView: true, keepProduct });
  } else if (currentCat === "custom") {
    submitCustomQuote({ keepTab: true });
  } else {
    // Apple 세팅비 토글처럼 같은 목록을 다시 불러올 때 적용해 둔 CTO 구성을 유지한다.
    fetchQuotes(currentCat, false, { ctoCarry: snapshotCto(quoteData?.quotes), keepProduct });
  }
}

// ---------- ➕ 추가옵션 창: ③ 줄 버튼들의 제품 · 금액 설정 ----------
const xoModal = $("#extraOptModal");
let xoCustomDraft = []; // 직접 추가하는 품목 줄 [{name, price, qty, off}] — 줄을 벗어나면 저장한다(saveXoCustom)
let xoCustomSavedKey = "";
let xoCustomSaving = Promise.resolve();
const XO_CUSTOM_MAX = 10; // 서버 quote_info.CUSTOM_EXTRA_MAX 와 같게

// 추가옵션 칸(.xo-body)은 하나뿐이고, 맨 위 창과 ⚙️ 설정의 ➕ 추가옵션 탭 중 지금 여는 쪽으로 옮겨 쓴다
const xoBody = xoModal?.querySelector(".xo-body");

/** 추가옵션 칸이 창이든 설정 탭이든 화면에 보이는지. 시작할 때 이 선언보다 먼저 불릴 수 있어 xoBody 를 쓰지 않는다 */
function xoOpen() {
  const b = document.querySelector(".xo-body");
  return !!b && b.offsetParent !== null;
}

function xoModalOpen() {
  return !!xoModal && !xoModal.classList.contains("hidden");
}

/** 칸을 저장된 값으로 다시 채운다 */
function xoPrepare() {
  xoCustomDraft = (quoteExtras.custom || []).map((r) => ({ ...r }));
  if (!xoCustomDraft.length) xoCustomDraft.push({ name: "", price: "", qty: 1 });
  xoCustomSavedKey = JSON.stringify(xoCustomItems());
  $("#setupFeeInput").value = xoSetupText();
  $("#xoCustomStatus").textContent = "";
  renderXoCustomRows();
  renderExtraOpt();
}

function openExtraOpt() {
  if (!xoModal || !xoBody) return;
  xoModal.querySelector(".xo-modal").appendChild(xoBody);
  show(xoModal);
  xoPrepare();
}

/** ⚙️ 설정의 ➕ 추가옵션 탭 */
function mountExtraOptInSettings() {
  const host = $("#xoSettingsHost");
  if (!host || !xoBody) return;
  hide(xoModal);
  host.appendChild(xoBody);
  xoPrepare();
}

function closeExtraOpt() {
  saveXoCustom(); // Esc 로 닫아도 적던 품목을 저장한다
  peekCost(false);
  hide(xoModal);
}

// ── 원래 금액(컴퓨존 판매가)은 숨겨 두고 [원가] 단추를 누를 때만 잠깐 같은 자리에 보인다 ──
const PEEK_AFTER_MS = 1500; // 손을 뗀 뒤 남겨 두는 시간
let peekTimer = null;

function peekCost(on, hideAfter = 0) {
  clearTimeout(peekTimer);
  document.body.classList.toggle("peek-cost", on);
  if (on && hideAfter) peekTimer = setTimeout(() => peekCost(false), hideAfter);
}

document.addEventListener("pointerdown", (e) => {
  if (e.target.closest?.("[data-peek]")) peekCost(true, 10000); // 떼는 신호를 놓쳐도 10초면 숨긴다
});
["pointerup", "pointercancel"].forEach((t) => document.addEventListener(t, () => {
  if (document.body.classList.contains("peek-cost")) peekCost(true, PEEK_AFTER_MS);
}));
document.addEventListener("keydown", (e) => {
  if ((e.key === "Enter" || e.key === " ") && e.target.closest?.("[data-peek]")) peekCost(true, PEEK_AFTER_MS);
});
window.addEventListener("blur", () => peekCost(false));

/** 금액 칸: 평소에는 견적 금액, [원가]를 누르는 동안만 컴퓨존 원래 금액 */
function costSwapHtml(quoteText, costText) {
  return `<span class="cost-swap"><b class="cost-q">${quoteText}</b><span class="cost-c" aria-hidden="true">${costText}</span></span>`;
}

function czProductLink(pno, name) {
  return `<a href="https://www.compuzone.co.kr/product/product_detail.htm?ProductNo=${encodeURIComponent(pno)}" target="_blank" rel="noopener" title="${escapeHtml(name)} — 컴퓨존 상품 페이지">${escapeHtml(name)}</a>`;
}

function monQtySelect(it) {
  return `<select class="mon-qty" data-pno="${it.pno}" title="수량">${Array.from({ length: XP_MONITOR_MAX_QTY }, (_, i) => i + 1).map((n) => `<option value="${n}"${n === it.qty ? " selected" : ""}>${n}대</option>`).join("")}</select>`;
}

/** 고르기 창 위쪽의 고른 모니터 줄들 */
function monitorRowsHtml() {
  const m = extraMarginPercent();
  return (quoteExtras.monitor || []).map((it) => `
    <div class="mon-row">
      ${czProductLink(it.pno, it.name)}
      ${monQtySelect(it)}
      <span class="mon-price">${costSwapHtml(fmt(separateMarginUnit(it.price, m) * it.qty), fmt(it.price * it.qty))}</span>
      <button type="button" class="btn btn-outline btn-sm mon-del" data-pno="${it.pno}" data-ib-skip title="이 모니터만 뺍니다">빼기</button>
    </div>`).join("");
}

/** RAM 의 견적 금액: 전체 마진 · 만원 올림을 붙인 값(본체 합계를 한 번에 올리므로 카드 금액과 1만 원쯤 다를 수 있음) */
function ramQuoteAmount(cost) {
  return displayAmount(markedUpAmount(cost, activeMarginPercent()));
}

// 수량 · ✕ 는 두 창(추가옵션 · 고르기)에서 같은 동작이라 한 곳에서 받는다
document.addEventListener("change", async (e) => {
  if (!e.target.classList?.contains("mon-qty")) return;
  const it = (quoteExtras.monitor || []).find((x) => String(x.pno) === e.target.dataset.pno);
  if (it) await changeMonitor({ ...it, qty: Number(e.target.value) || 1 });
});
document.addEventListener("click", async (e) => {
  const b = e.target.closest?.(".mon-del");
  if (b) await changeMonitor(null, b.dataset.pno);
});

async function changeMonitor(item, pno = 0) {
  try {
    await saveQuoteExtra("monitor", item, pno);
  } catch (err) {
    alert("⚠️ " + err.message);
    renderExtraOpt(); // 저장된 값으로 되돌린다
  }
  if (!$("#czExtraModal").classList.contains("hidden") && xpState.kind === "monitor") {
    renderExtraCurrent();
    if (xpState.data) renderExtraList(xpState.data);
  }
}

/** 켜기 · 끄기 스위치. 고른 것이 없으면 누를 수 없다 */
function xoSwitchHtml(kind, on, has) {
  const tip = !has ? "먼저 제품을 고르세요" : on ? "견적에 들어감 — 누르면 고른 제품은 둔 채 견적에서만 뺍니다" : "견적에서 빠짐 — 누르면 다시 넣습니다";
  return `<button type="button" class="xo-sw" role="switch" data-xo-sw="${kind}" aria-checked="${has && on}" ${has ? "" : "disabled"} title="${tip}"></button>`;
}

function setXoSwitch(el, on, has = true) {
  el.setAttribute("aria-checked", String(!!(has && on)));
  el.disabled = !has;
}

/** 부품 한 줄. 둘째 줄부터는(모니터 여러 모델) 스위치 · 이름 칸을 비운다 */
function xoLineHtml({ kind, icon, label, has, on, first = true, product, qty = "", price = "", act }) {
  return `<div class="xo-line${has && !on ? " is-off" : ""}${first ? "" : " is-more"}">
      ${first ? xoSwitchHtml(kind, on, has) : "<span></span>"}
      ${first ? `<span class="xo-kind"><i>${icon}</i>${label}</span>` : "<span></span>"}
      <span class="xo-prod">${product}</span><span>${qty}</span><span class="xo-r">${price}</span><span class="xo-act">${act}</span>
    </div>`;
}

const xoPickBtn = (kind, text, off = false) => `<button type="button" class="btn btn-primary btn-sm" data-xo-pick="${kind}" data-ib-skip ${off ? "disabled" : ""}>${text}</button>`;
const xoNone = (text) => `<span class="xo-sub">${text}</span>`;

function xoMonitorHtml() {
  const base = { kind: "monitor", icon: "🖥️", label: "모니터" };
  const list = quoteExtras.monitor || [];
  if (!list.length) return xoLineHtml({ ...base, has: false, on: false, product: xoNone("고른 제품 없음"), act: xoPickBtn("monitor", "고르기") });
  const m = extraMarginPercent();
  return list.map((it, i) => xoLineHtml({
    ...base, has: true, on: !extraIsOff("monitor"), first: !i,
    product: czProductLink(it.pno, it.name),
    qty: monQtySelect(it),
    price: costSwapHtml(fmt(separateMarginUnit(it.price, m) * it.qty), fmt(it.price * it.qty)),
    act: `${i ? "" : xoPickBtn("monitor", "추가", list.length >= XP_MONITOR_MAX)}<button type="button" class="btn btn-outline btn-sm mon-del" data-pno="${it.pno}" data-ib-skip>빼기</button>`,
  })).join("");
}

function xoKeyboardHtml() {
  const it = quoteExtras.keyboard;
  const base = { kind: "keyboard", icon: "⌨️", label: "키보드 · 마우스" };
  if (!it) return xoLineHtml({ ...base, has: false, on: false, product: xoNone("고른 제품 없음"), act: xoPickBtn("keyboard", "고르기") });
  return xoLineHtml({
    ...base, has: true, on: !extraIsOff("keyboard"),
    product: czProductLink(it.pno, it.name), qty: `<span class="xo-qty1">1개</span>`,
    price: costSwapHtml(fmt(separateMarginUnit(it.price, extraMarginPercent())), fmt(it.price)),
    act: `${xoPickBtn("keyboard", "바꾸기")}<button type="button" class="btn btn-outline btn-sm" data-xo-remove="keyboard" data-ib-skip>빼기</button>`,
  });
}

/** RAM 은 지금 선택한 카드 기준 */
function xoRamHtml() {
  const base = { kind: "ram", icon: "🧠", label: "RAM" };
  const q = ramCard();
  if (!q) {
    return xoLineHtml({ ...base, has: false, on: false, act: xoPickBtn("ram", "고르기", true),
      product: xoNone(currentCat === "custom" ? "맞춤자동견적은 견적 조건에서 정한 RAM 을 씁니다" : "메인 화면에서 완제품 카드를 먼저 고르세요") });
  }
  const saved = ramPickFor(q);
  const card = `<span class="xo-for" title="${escapeHtml(q.model || "")}">${escapeHtml(q.model || "")}</span>`;
  if (!saved) {
    return xoLineHtml({ ...base, has: false, on: false, product: `${xoNone(`고른 제품 없음 · ${escapeHtml(q.ram_info?.mem_type || "")}`)}${card}`, act: xoPickBtn("ram", "고르기") });
  }
  const pick = q.ram_pick?.mode && !saved.off ? q.ram_pick : null; // 서버가 실제로 적용한 결과
  const bad = !saved.off && !pick && !quoteData?.ramStale;
  const it = pick || saved;
  const n = it.mode === "change" ? it.ea : it.qty;
  const opt = it.mode === "change" ? (q.ram_info?.options || []).find((o) => o.pno === Number(it.pno) && o.ea === Number(it.ea)) : null;
  const cost = it.mode === "change" ? opt?.diff : (Number(saved.price) || 0) * (n || 1);
  const plus = it.mode === "change" && cost >= 0 ? "+" : "";
  return xoLineHtml({
    ...base, has: true, on: !saved.off,
    product: `<span title="${escapeHtml(it.name)}">${escapeHtml(it.name)}</span>${bad ? `<span class="xo-warn">이 카드에 맞지 않아 빠졌습니다. 다시 고르세요</span>` : card}`,
    qty: `<span class="xo-qty1">${n || 1}개${it.mode === "change" ? " 교체" : ""}</span>`,
    price: cost == null ? "" : costSwapHtml(plus + fmt(ramQuoteAmount(cost)), plus + fmt(cost)),
    act: `${xoPickBtn("ram", "바꾸기")}<button type="button" class="btn btn-outline btn-sm" data-xo-remove="ram" data-ib-skip>빼기</button>`,
  });
}

const xoSetupText = () => (quoteExtras.setup?.price ? Number(quoteExtras.setup.price).toLocaleString("ko-KR") : "");

/** 창이 열려 있을 때만 현재 상태로 다시 그린다(③ 줄 표시가 바뀔 때마다 불림). 직접 추가하는 품목 칸은 건드리지 않는다 */
function renderExtraOpt() {
  if (!xoOpen()) return;
  const apple = currentStore === "apple";
  const notebook = currentCat === "price" && priceTargetType === "notebook";
  $("#xoNotice").textContent = apple
    ? "Apple 견적에는 Mac 의 세팅비만 적용됩니다."
    : notebook ? "노트북 견적에는 아래 부품 · 세팅비 · 추가 품목이 들어가지 않습니다." : "켜 둔 것만 모든 견적에 들어갑니다. RAM 은 지금 고른 카드에만 들어갑니다.";
  $("#xoMonitor").innerHTML = xoMonitorHtml();
  $("#xoKeyboard").innerHTML = xoKeyboardHtml();
  $("#xoRam").innerHTML = xoRamHtml();
  const setup = !!quoteExtras.setup;
  setXoSwitch($("#xoSetup .xo-sw"), !extraIsOff("setup"), setup);
  $("#xoSetup").classList.toggle("is-off", setup && extraIsOff("setup"));
  $("#setupFeeClear").disabled = !setup;
  if (document.activeElement !== $("#setupFeeInput")) $("#setupFeeInput").value = xoSetupText();
  setXoSwitch($("#xoUnitToggle"), showUnitPrices);
  $("#xoUnitToggle").title = showUnitPrices ? "누르면 단가를 숨기고 합계만 보입니다" : "누르면 품목별 단가를 보입니다";
  const seg = (list, cur, label, tip) => list.map((m) => `<button type="button" data-m="${m}" aria-pressed="${m === cur}" title="${tip(m)}">${label(m)}</button>`).join("");
  $("#xoMarginSeg").innerHTML = seg(MARGIN_CYCLE, quoteMarginPercent, marginButtonLabel, marginFullLabel);
  $("#xoMkSeg").innerHTML = seg(EXTRA_MARGIN_CYCLE, extraMarginPercent(), String, (m) => `마진 ${m}%`);
}

function renderXoCustomRows() {
  const box = $("#xoCustomRows");
  if (!box) return;
  box.innerHTML = xoCustomDraft.map((r, i) => {
    const saved = !!(String(r.name || "").trim() && Number(r.price));
    return `
    <div class="xo-line${r.off ? " is-off" : ""}" data-row="${i}">
      <button type="button" class="xo-sw" role="switch" data-xo-custom-sw="${i}" aria-checked="${saved && !r.off}" ${saved ? "" : "disabled"} title="견적에 넣기 · 빼기"></button>
      <span class="xo-kind"><i>📌</i>추가 품목</span>
      <span class="xo-prod"><input type="text" class="xo-c-name" data-i="${i}" value="${escapeHtml(r.name || "")}" maxlength="200" placeholder="품명 (예: 무선 공유기)" /></span>
      <span><input type="number" class="xo-c-qty" data-i="${i}" value="${escapeHtml(String(r.qty || 1))}" min="1" max="99" title="수량" /></span>
      <span class="xo-money"><input type="text" inputmode="numeric" class="xo-c-price" data-i="${i}" value="${r.price ? Number(r.price).toLocaleString("ko-KR") : ""}" placeholder="0" title="단가(부가세 포함). 할인은 -" />원</span>
      <span class="xo-act"><button type="button" class="btn btn-outline btn-sm xo-c-del" data-i="${i}" data-ib-skip>빼기</button></span>
    </div>`;
  }).join("");
  $("#xoCustomAdd").disabled = xoCustomDraft.length >= XO_CUSTOM_MAX;
}

function xoCustomItems() {
  return xoCustomDraft
    .map((r) => ({ name: String(r.name || "").trim(), price: Math.round(Number(r.price) || 0), qty: Math.max(1, Math.round(Number(r.qty) || 1)), off: !!r.off }))
    .filter((r) => r.name && r.price);
}

/** 바뀐 것이 있을 때만 저장한다. 적던 칸을 잃지 않게 줄을 다시 그리지 않는다. 겹치면 차례로 보낸다 */
function saveXoCustom() {
  xoCustomSaving = xoCustomSaving.then(sendXoCustom);
  return xoCustomSaving;
}

async function sendXoCustom() {
  const status = $("#xoCustomStatus");
  const items = xoCustomItems();
  const key = JSON.stringify(items);
  const half = xoCustomDraft.some((r) => !!String(r.name || "").trim() !== !!Number(r.price));
  if (key === xoCustomSavedKey) {
    if (half) status.textContent = "품명과 금액을 모두 적으면 들어갑니다";
    return;
  }
  status.textContent = "저장 중…";
  try {
    const res = await fetch("/api/quote-extras-custom", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    xoCustomSavedKey = key;
    applyQuoteExtras(data.extras);
    document.querySelectorAll("#xoCustomRows [data-xo-custom-sw]").forEach((el) => {
      const r = xoCustomDraft[Number(el.dataset.xoCustomSw)];
      if (r) setXoSwitch(el, !r.off, !!(String(r.name || "").trim() && Number(r.price)));
    });
    status.textContent = half ? "품명과 금액을 모두 적으면 들어갑니다" : "✔ 저장됨";
    reloadQuotesForExtras("custom");
  } catch (e) {
    status.textContent = "⚠️ " + e.message;
  }
}

$("#btnNavExtraOpt")?.addEventListener("click", openExtraOpt);
$("#xoClose")?.addEventListener("click", closeExtraOpt);
xoBody?.addEventListener("click", async (e) => {
  const pick = e.target.closest("[data-xo-pick]");
  if (pick) { openExtraPicker(pick.dataset.xoPick); return; }
  const sw = e.target.closest("[data-xo-sw]");
  if (sw) {
    const kind = sw.dataset.xoSw;
    toggleExtra({ kind, on: sw.getAttribute("aria-checked") !== "true", ...(kind === "ram" ? { product_no: ramCard()?.product_no } : {}) });
    return;
  }
  const rm = e.target.closest("[data-xo-remove]");
  if (rm) {
    const kind = rm.dataset.xoRemove;
    try { await saveQuoteExtra(kind, null, kind === "ram" ? ramCard()?.product_no : 0); } catch (err) { alert("⚠️ " + err.message); }
    return;
  }
  const seg = e.target.closest(".xo-seg [data-m]");
  if (seg) {
    const m = Number(seg.dataset.m);
    if (seg.parentElement.id === "xoMkSeg") saveExtraMargin(m);
    else setQuoteMargin(m);
    return;
  }
  const csw = e.target.closest("[data-xo-custom-sw]");
  if (csw) {
    const r = xoCustomDraft[Number(csw.dataset.xoCustomSw)];
    if (!r) return;
    r.off = !r.off;
    setXoSwitch(csw, !r.off);
    csw.closest(".xo-line").classList.toggle("is-off", r.off);
    saveXoCustom();
    return;
  }
  const del = e.target.closest(".xo-c-del");
  if (del) {
    xoCustomDraft.splice(Number(del.dataset.i), 1);
    if (!xoCustomDraft.length) xoCustomDraft.push({ name: "", price: "", qty: 1 });
    renderXoCustomRows();
    saveXoCustom();
  }
});
/** 금액 칸: 숫자만 받아 천 단위 쉼표를 붙인다. 할인용 맨 앞 - 는 남긴다 */
function xoMoneyInput(el, allowMinus) {
  const neg = allowMinus && /^\s*-/.test(el.value);
  const d = el.value.replace(/[^\d]/g, "").slice(0, 10);
  el.value = (neg ? "-" : "") + (d ? Number(d).toLocaleString("ko-KR") : "");
  return d ? (neg ? -1 : 1) * Number(d) : 0;
}
xoBody?.addEventListener("input", (e) => {
  if (e.target.id === "setupFeeInput") { xoMoneyInput(e.target, false); return; }
  const r = xoCustomDraft[Number(e.target.dataset.i)];
  if (!r) return;
  if (e.target.classList.contains("xo-c-name")) r.name = e.target.value;
  else if (e.target.classList.contains("xo-c-price")) r.price = xoMoneyInput(e.target, true);
  else if (e.target.classList.contains("xo-c-qty")) r.qty = e.target.value;
});
// 줄을 벗어나거나 Enter 를 누르면 저장한다(같은 줄의 다음 칸으로 옮길 때는 아직)
xoBody?.addEventListener("focusout", (e) => {
  const row = e.target.closest("#xoCustomRows .xo-line");
  if (row && e.target.matches("input") && !row.contains(e.relatedTarget)) saveXoCustom();
});
xoBody?.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && e.target.closest("#xoCustomRows") && e.target.matches("input")) { e.preventDefault(); saveXoCustom(); }
});
$("#xoCustomAdd")?.addEventListener("click", () => {
  if (xoCustomDraft.length >= XO_CUSTOM_MAX) return;
  xoCustomDraft.push({ name: "", price: "", qty: 1 });
  renderXoCustomRows();
  [...$$("#xoCustomRows .xo-c-name")].pop()?.focus();
});

// 🛠️ 세팅비: 넣은 금액이 모든 카드 견적서에 '초기 세팅비' 줄로 들어간다(0 · 빈칸 = 빼기)
async function applySetupFee(remove = false) {
  const price = remove ? 0 : Math.max(0, Math.round(Number(String($("#setupFeeInput").value).replace(/[^\d]/g, "")) || 0));
  if (price === (Number(quoteExtras.setup?.price) || 0)) return; // 바뀌지 않았으면 다시 불러오지 않는다
  try {
    await saveQuoteExtra("setup", price > 0 ? { price } : null);
    if (remove) $("#setupFeeInput").value = "";
  } catch (e) {
    alert("⚠️ " + e.message);
  }
}
$("#setupFeeInput")?.addEventListener("change", () => applySetupFee(false));
$("#setupFeeClear")?.addEventListener("click", () => applySetupFee(true));
$("#setupFeeInput")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); applySetupFee(false); }
});

// 단가 표시 여부는 화면 표기만 바꾸므로 견적을 다시 불러오지 않는다.
function toggleUnitPrices() {
  showUnitPrices = !showUnitPrices;
  updateExtrasUI();
  if (quoteData?.quotes) renderDetail(quoteData.quotes);
}
$("#xoUnitToggle")?.addEventListener("click", toggleUnitPrices);

// 클릭할 때마다 이 순서대로 순환한다.
const MARGIN_CYCLE = [CONSUMER_MARGIN_PERCENT, 25, 20, 15, 10, 0];

/** 버튼 면에 들어가는 짧은 표기 */
function marginButtonLabel(m) {
  return m === CONSUMER_MARGIN_PERCENT ? "C" : String(m);
}

/** 툴팁에서 뜻을 풀어 쓰는 표기 */
function marginFullLabel(m) {
  if (m === CONSUMER_MARGIN_PERCENT) return `C (소비자견적 ${m}%)`;
  if (m === 0) return "0 (원가견적)";
  return `${m} (마진 ${m}%)`;
}

function syncMarginUI() {
  const label = $("#marginCycleLabel");
  const btn = $("#btnMarginCycle");
  if (label) label.textContent = marginButtonLabel(quoteMarginPercent);
  if (!btn) return;
  const next = MARGIN_CYCLE[(MARGIN_CYCLE.indexOf(quoteMarginPercent) + 1) % MARGIN_CYCLE.length];
  btn.classList.toggle("margin-cost", quoteMarginPercent === 0);
  btn.title = `현재 ${marginFullLabel(quoteMarginPercent)} — 클릭하면 ${marginFullLabel(next)}(으)로 바뀝니다 · ` + MARGIN_CYCLE.map(marginButtonLabel).join(" → ") + " 순으로 순환";
}

function setQuoteMargin(percent) {
  const next = parseInt(percent, 10);
  if (!MARGIN_CYCLE.includes(next)) return;
  quoteMarginPercent = next;
  syncMarginUI();
  if (quoteData?.quotes) {
    renderTabs(quoteData.quotes);
    renderDetail(quoteData.quotes);
    applyResultView();
  }
  updateExtrasUI();
}

function cycleQuoteMargin() {
  const at = MARGIN_CYCLE.indexOf(quoteMarginPercent);
  setQuoteMargin(MARGIN_CYCLE[(at + 1) % MARGIN_CYCLE.length]);
}

updateExtrasUI();

// ---------- 견적처/공급자 정보 관리 (설정 → 견적정보 · 거래처 탭) ----------
const qiFields = {
  customer_name: "#qiCustomerName",
  customer_manager: "#qiCustomerManager",
  customer_address: "#qiCustomerAddress",
  customer_phone: "#qiCustomerPhone",
  customer_email: "#qiCustomerEmail",
  quote_date: "#qiQuoteDate",
  supplier_name: "#qiSupplierName",
  supplier_business_number: "#qiSupplierBizNo",
  supplier_manager: "#qiSupplierManager",
  supplier_address: "#qiSupplierAddress",
  supplier_phone: "#qiSupplierPhone",
  supplier_email: "#qiSupplierEmail",
  bank_name: "#qiBankName",
  bank_account: "#qiBankAccount",
  bank_holder: "#qiBankHolder",
};

// 사용자가 앱 실행 후 입력 및 저장했는지 상태 관리
let isQuoteInfoSaved = false;
let isTaskReportSaved = false;

// 가짜 데이터 판별용 기준 리스트 (상호, 대표/담당자, 주소, 연락처, 이메일)
const DUMMY_VALUES = {
  names: ["대한민국주식회사", "0000", "0000 ", "하나시스템"],
  managers: ["홍길동대표", "홍길동", "애플아저씨", "김대건 대표", "김진수 실장"],
  addresses: ["서울시", "인천광역시 부평구 부개로 71-12 제2동 제1층 152호, 153호", "인천 동구 방축로 37길 30, 35동 131호"],
  phones: ["010-1234-5678", "01012345678", "010-4226-9692", "010-0000-0000", "010 - 4226 - 9692"],
  emails: ["email1234@gmail.com", "hello@example.com", "kimdaekun@gmail.com"],
};

function isDummyValue(val, dummyList) {
  if (!val || !String(val).trim()) return true;
  const clean = String(val).replace(/[\s-]/g, "").toLowerCase();
  return dummyList.some((d) => clean === String(d).replace(/[\s-]/g, "").toLowerCase());
}

// 견적처 또는 공급자가 진짜 데이터로 변경·저장되었는지 검사
function isQuoteInfoDummy(info) {
  // 사용자가 앱 실행 후 정보를 입력하고 저장을 완료했다면 깜박임 즉시 중지!
  if (isQuoteInfoSaved) return false;
  if (!info) return true;

  // 상호명이 기본 가짜 데이터(대한민국주식회사 등)이거나 비어있으면 미갱신으로 간주
  const custDummy = isDummyValue(info.customer_name, DUMMY_VALUES.names);
  const suppDummy = isDummyValue(info.supplier_name, DUMMY_VALUES.names);

  return custDummy || suppDummy;
}

// 작업내역서의 업체정보가 저장되었거나 실제 데이터인지 검사
function isTaskReportCompanyDummy(name, addr, phone) {
  // 작업내역서가 저장되었거나, 견적정보가 입력·저장되었으면 깜박임 즉시 중지!
  if (isTaskReportSaved || isQuoteInfoSaved) return false;

  // 상호명이 기본 가짜 데이터이거나 비어있으면 미갱신으로 간주
  return isDummyValue(name, DUMMY_VALUES.names);
}

// 깜박임(Blink Warning) 상태 통합 갱신 함수
function updateBlinkWarnings() {
  // 1. 견적처가 기본(가짜) 값이면 "설정" 버튼 · 경고 배너 깜박임
  const qiDummy = isQuoteInfoDummy(quoteInfo);
  qiToggleWarningBanners(qiDummy);
  $("#btnSettings")?.classList.toggle("blink-warning", qiDummy);
  $("#settingsBtnText")?.classList.toggle("blink-warning-text", qiDummy);

  // 2. 작업내역서 업체정보 영역 깜박임 처리
  const trName = $("#trCompanyName")?.value || quoteInfo?.supplier_name;
  const trAddr = $("#trCompanyAddress")?.value || quoteInfo?.supplier_address;
  const trPhone = $("#trCompanyPhone")?.value || quoteInfo?.supplier_phone;
  const trDummy = isTaskReportCompanyDummy(trName, trAddr, trPhone);

  const brandBox = $("#trBrandInfoBox");
  const bannerTr = $("#trCompanyWarningNotice");

  if (brandBox) brandBox.classList.toggle("blink-warning", trDummy);
  if (bannerTr) bannerTr.classList.toggle("hidden", !trDummy);

  // 작업내역서 모달 내부 입력칸 각각의 깜박임 효과 (저장되면 모두 해제)
  const inpName = $("#trCompanyName");
  const inpAddr = $("#trCompanyAddress");
  const inpPhone = $("#trCompanyPhone");
  if (inpName) inpName.classList.toggle("blink-warning-input", trDummy && isDummyValue(trName, DUMMY_VALUES.names));
  if (inpAddr) inpAddr.classList.toggle("blink-warning-input", trDummy && isDummyValue(trAddr, DUMMY_VALUES.addresses));
  if (inpPhone) inpPhone.classList.toggle("blink-warning-input", trDummy && isDummyValue(trPhone, DUMMY_VALUES.phones));
  syncNavCustomer();
}

// 견적정보 -> 작업내역서 업체정보 동기화
function syncQuoteInfoToTaskReport(force = false) {
  if (!quoteInfo) return;
  // 신규 작성 중이거나 강제 동기화(저장/초기화 시)인 경우 업체정보 반영
  if (!currentTrId || force) {
    if ($("#trCompanyName")) $("#trCompanyName").value = quoteInfo.supplier_name || "대한민국주식회사";
    if ($("#trCompanyAddress")) $("#trCompanyAddress").value = quoteInfo.supplier_address || "서울시";
    if ($("#trCompanyPhone")) $("#trCompanyPhone").value = quoteInfo.supplier_phone || "010-1234-5678";
  }
  updateBlinkWarnings();
}

// 견적요소 · 거래처 탭에 같은 경고 배너 · 상태 줄이 하나씩 있다(class 로 함께 갱신)
function qiToggleWarningBanners(show) {
  document.querySelectorAll(".qi-warning-banner").forEach((el) => el.classList.toggle("hidden", !show));
}

function qiSetStatus(msg, ok = true) {
  document.querySelectorAll(".qi-status").forEach((el) => {
    el.textContent = msg;
    el.style.color = ok ? "var(--accent, #4caf50)" : "#e53935";
    if (msg) setTimeout(() => { el.textContent = ""; }, 3000);
  });
}

function qiFillForm(info) {
  for (const [key, sel] of Object.entries(qiFields)) {
    const input = $(sel);
    if (input) input.value = info?.[key] ?? "";
  }
  updateBlinkWarnings();
}

function qiReloadQuotesIfNeeded() {
  if (!hasLoadedOnce) return;
  if (currentCat === "price" && lastPriceQuery) {
    submitPriceSearch({ keepView: true });
  } else if (currentCat === "custom") {
    submitCustomQuote({ keepTab: true });
  } else {
    fetchQuotes(currentCat);
  }
}

async function loadQuoteInfo() {
  try {
    const res = await fetch("/api/quote-info");
    if (res.ok) {
      quoteInfo = await res.json();
      // 기존에 저장된 데이터가 기본 더미 데이터가 아니라면 저장된 상태로 간주
      if (
        quoteInfo &&
        !isDummyValue(quoteInfo.supplier_name, DUMMY_VALUES.names) &&
        !isDummyValue(quoteInfo.customer_name, DUMMY_VALUES.names)
      ) {
        isQuoteInfoSaved = true;
      }
      syncQuoteInfoToTaskReport();
      updateBlinkWarnings();
    }
  } catch (e) {
    console.warn("quote-info 로드 실패:", e);
  }
}

// ---------- ① 견적처 (메인창 2행) ----------
// 설정 창에 가지 않고 견적처를 바꾼다. 서버의 견적정보(quoteInfo) 전체를 그대로 보내고 견적처 다섯 칸만 바꾼다
// (save_quote_info 는 안 보낸 키를 기본값으로 되돌리므로 공급자 · 계좌 등도 꼭 같이 보낸다).
// 입력하는 대로 📒 거래처 목록을 검색해 아래 목록(#navCustDrop)에 보여 주고, 고르면 그 거래처의 연락처까지 저장한다.
// 목록에 없는 상호는 목록 맨 아래 [➕ 새 거래처로 등록] → 등록 창(#navCustRegModal)에서 연락처를 적어 등록하고 바로 견적처로 쓴다.
// 비우거나 목록에 없는 글자로 칸을 벗어나면 원래 견적처로 되돌린다(잘못 저장되지 않게).
// 견적처는 견적서 표시에만 쓰이므로 컴퓨존을 다시 수집하지 않고 화면만 새로 그린다.
const NAV_CUST_MAX = 15; // 검색 목록에 보이는 최대 건수
let navCustomerBusy = false;
let navCustItems = []; // 지금 목록의 줄: {type: "cust", c} | {type: "new", name}
let navCustActive = -1;

function syncNavCustomer() {
  const input = $("#navCustomer");
  if (!input || document.activeElement === input) return;
  input.value = quoteInfo?.customer_name || "";
}

function revertNavCustomer() {
  const input = $("#navCustomer");
  if (input) input.value = quoteInfo?.customer_name || "";
}

/** 상호 · 담당자 · 전화번호로 거래처를 찾는다. 상호가 그 글자로 시작 → 상호에 포함 → 담당자 → 전화번호 순. */
const custBareName = (n) => n.replace(/^(\(주\)|㈜|주식회사)/, "");
function searchNavCustomers(text) {
  const norm = (v) => String(v || "").toLowerCase().replace(/\s+/g, "");
  const q = norm(text);
  const digits = String(text || "").replace(/\D/g, "");
  if (!q) return { list: [], total: 0 };
  const seen = new Set();
  const hits = [];
  for (const c of custList) {
    const name = (c.name || "").trim();
    if (!name || seen.has(name)) continue;
    const n = norm(name);
    let rank = -1;
    if (n.startsWith(q) || custBareName(n).startsWith(q)) rank = 0;
    else if (n.includes(q)) rank = 1;
    else if (norm(c.manager).includes(q)) rank = 2;
    else if (digits.length >= 3 && String(c.phone || "").replace(/\D/g, "").includes(digits)) rank = 3;
    if (rank < 0) continue;
    seen.add(name);
    hits.push({ c, rank, n });
  }
  hits.sort((a, b) => a.rank - b.rank || a.n.length - b.n.length || a.n.localeCompare(b.n, "ko"));
  return { list: hits.slice(0, NAV_CUST_MAX).map((h) => h.c), total: hits.length };
}

/** 상호가 입력한 글자로 시작하는 거래처만(값을 적는 거래처명 칸 attachCustNameInput). 앞의 (주) · ㈜ · 주식회사는 빼고 견줘도 된다. */
function searchCustomersByPrefix(text) {
  const norm = (v) => String(v || "").toLowerCase().replace(/\s+/g, "");
  const q = norm(text);
  if (!q) return { list: [], total: 0 };
  const bare = (c) => custBareName(norm(c.name));
  const hits = custList.filter((c) => norm(c.name).startsWith(q) || bare(c).startsWith(q));
  hits.sort((a, b) => bare(a).localeCompare(bare(b), "ko"));
  return { list: hits.slice(0, 50), total: hits.length };
}

function hideNavCustDrop() {
  hide($("#navCustDrop"));
  navCustItems = [];
  navCustActive = -1;
}

function renderNavCustDrop() {
  const input = $("#navCustomer");
  const drop = $("#navCustDrop");
  if (!input || !drop) return;
  const text = input.value.trim();
  if (!text) {
    drop.innerHTML = `<div class="ncd-hint">상호 · 담당자 · 전화번호로 검색합니다 (📒 거래처 ${custList.length.toLocaleString("ko-KR")}곳)</div>`;
    navCustItems = [];
    navCustActive = -1;
    show(drop);
    return;
  }
  const { list, total } = searchNavCustomers(text);
  navCustItems = list.map((c) => ({ type: "cust", c }));
  if (!findCustomerByName(text)) navCustItems.push({ type: "new", name: text });
  if (navCustActive >= navCustItems.length) navCustActive = navCustItems.length - 1;
  const rows = navCustItems.map((it, i) => {
    const cls = `ncd-row${i === navCustActive ? " active" : ""}`;
    if (it.type === "new") {
      return `<div class="${cls} ncd-new" data-i="${i}"><span>➕ '<strong>${escapeHtml(it.name)}</strong>' 새 거래처로 등록…</span></div>`;
    }
    const sub = [it.c.manager, it.c.phone].filter(Boolean).join(" · ");
    return `<div class="${cls}" data-i="${i}"><strong>${escapeHtml(it.c.name.trim())}</strong>${sub ? `<span class="ncd-sub">${escapeHtml(sub)}</span>` : ""}<button type="button" class="ncd-edit" data-edit="${i}" data-ib-skip title="이 거래처의 상호 · 담당자 · 연락처 · 이메일 · 주소를 고칩니다">✏️ 수정</button></div>`;
  });
  const more = total > list.length ? `<div class="ncd-hint">${total.toLocaleString("ko-KR")}건 중 ${list.length}건 — 더 입력하면 좁혀집니다</div>` : "";
  const none = !list.length ? `<div class="ncd-hint">📒 거래처 목록에 '${escapeHtml(text)}'이(가) 없습니다</div>` : "";
  drop.innerHTML = none + rows.join("") + more;
  drop.querySelectorAll(".ncd-row").forEach((row) => {
    row.addEventListener("mousedown", (e) => e.preventDefault()); // 칸에서 포커스가 빠지지 않게
    row.addEventListener("click", () => pickNavCustItem(Number(row.dataset.i)));
  });
  drop.querySelectorAll(".ncd-edit").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation(); // 줄 클릭(견적처로 고르기)과 따로
      const it = navCustItems[Number(btn.dataset.edit)];
      if (!it || it.type !== "cust") return;
      hideNavCustDrop();
      openNavCustReg(it.c.name.trim(), it.c);
    });
  });
  show(drop);
  drop.querySelector(".ncd-row.active")?.scrollIntoView({ block: "nearest" });
}

function pickNavCustItem(i) {
  const it = navCustItems[i];
  const input = $("#navCustomer");
  if (!it || !input) return;
  hideNavCustDrop();
  if (it.type === "new") {
    openNavCustReg(it.name);
    return;
  }
  input.value = it.c.name.trim();
  applyNavCustomer();
  input.blur();
}

/** 칸의 상호가 📒 거래처 목록에 있으면 그 거래처로 견적처를 저장한다. 없거나 비면 원래 견적처로 되돌린다. */
async function applyNavCustomer({ force = false } = {}) {
  const input = $("#navCustomer");
  if (!input || navCustomerBusy) return;
  const name = input.value.trim();
  if (!name) {
    revertNavCustomer(); // 목록을 보려고 칸을 비웠다가 벗어난 경우
    return;
  }
  if (!quoteInfo) await loadQuoteInfo();
  if (!quoteInfo) {
    alert("견적정보를 불러오지 못해 견적처를 바꾸지 못했습니다. 잠시 뒤 다시 시도하세요.");
    return;
  }
  if (!force && name === (quoteInfo.customer_name || "").trim()) return; // 수정한 뒤(force)는 같은 상호라도 새 연락처로 다시 저장
  navCustomerBusy = true;
  // 거래처 목록을 아직 못 읽었으면 먼저 읽는다(안 그러면 등록된 거래처를 못 찾는다)
  if (!custListLoaded) await loadCustomers();
  navCustomerBusy = false;
  const c = findCustomerByName(name);
  if (!c) {
    revertNavCustomer(); // 새 거래처는 [➕ 새 거래처로 등록] 창에서만
    return;
  }
  const payload = { ...quoteInfo };
  for (const key of Object.keys(qiFields)) payload[key] = quoteInfo[key] ?? "";
  payload.customer_name = c.name.trim();
  payload.customer_manager = c.manager || "";
  payload.customer_phone = c.phone || "";
  payload.customer_email = c.email || "";
  payload.customer_address = c.address || "";
  navCustomerBusy = true;
  input.classList.remove("nav-cust-ok", "nav-cust-err");
  try {
    const res = await fetch("/api/quote-info", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error(`저장 실패 (${res.status})`);
    quoteInfo = await res.json();
    isQuoteInfoSaved = true;
    qiFillForm(quoteInfo); // 설정 창 칸도 같은 값으로
    custResetEdit();
    syncQuoteInfoToTaskReport(true);
    updateBlinkWarnings();
    qiRerender();
    input.value = quoteInfo.customer_name || name;
    input.classList.add("nav-cust-ok");
    input.title = `견적처 '${c.name.trim()}' 저장됨`;
    if (!$("#settingsModal")?.classList.contains("hidden")) renderCustomers(); // 설정의 거래처 목록도 새로
  } catch (e) {
    input.classList.add("nav-cust-err");
    input.title = e.message;
    alert(`견적처 저장 실패: ${e.message}`);
  } finally {
    navCustomerBusy = false;
    setTimeout(() => input.classList.remove("nav-cust-ok"), 1500);
  }
}

// ➕ 새 거래처 등록 창: 상호 · 담당자 · 연락처 · 이메일 · 주소를 적어 📒 거래처 목록에 넣고 바로 견적처로 쓴다
// 같은 창을 ✏️ 수정에도 쓴다: c(기존 거래처)를 주면 그 내용을 채우고 저장할 때 그 거래처(id)를 고친다
const NCR_FIELDS = { name: "#ncrName", manager: "#ncrManager", phone: "#ncrPhone", email: "#ncrEmail", address: "#ncrAddress" };
let navCustEditId = ""; // 수정 중인 거래처 id ("" = 새 거래처)

function openNavCustReg(name = "", c = null) {
  const modal = $("#navCustRegModal");
  if (!modal) return;
  navCustEditId = c?.id || "";
  for (const [key, sel] of Object.entries(NCR_FIELDS)) {
    const el = $(sel);
    if (el) el.value = c ? (key === "name" ? name : c[key] || "") : (key === "name" ? name : "");
  }
  $("#ncrTitle").textContent = c ? "✏️ 거래처 수정" : "➕ 새 거래처 등록";
  $("#ncrSave").textContent = c ? "💾 저장하고 견적처로 적용" : "💾 등록하고 견적처로 적용";
  $("#ncrLead").innerHTML = c
    ? "📒 거래처 목록의 이 거래처를 고치고 <strong>이 견적의 견적처</strong>로 적용합니다. 상호를 바꾸면 거래처 목록의 이름도 바뀝니다."
    : "📒 거래처 목록에 등록하고 <strong>이 견적의 견적처</strong>로 바로 적용합니다. 상호 외의 칸은 비워도 되며 나중에 ✏️ 수정이나 ⚙️ 설정 → 📒 거래처에서 고칠 수 있습니다.";
  $("#ncrStatus").textContent = "";
  show(modal);
  (c ? $("#ncrName") : name ? $("#ncrManager") : $("#ncrName"))?.focus();
}

function closeNavCustReg() {
  hide($("#navCustRegModal"));
  revertNavCustomer();
}

async function saveNavCustReg() {
  const data = {};
  for (const [key, sel] of Object.entries(NCR_FIELDS)) data[key] = ($(sel)?.value || "").trim();
  data.phone = formatPhone(data.phone);
  const status = $("#ncrStatus");
  if (!data.name || isDummyValue(data.name, DUMMY_VALUES.names)) {
    status.textContent = "상호(거래처명)를 실제 이름으로 입력해 주세요.";
    $("#ncrName")?.focus();
    return;
  }
  const btn = $("#ncrSave");
  if (btn) btn.disabled = true;
  try {
    if (!custListLoaded) await loadCustomers();
    if (navCustEditId) {
      // ✏️ 수정: 다른 거래처와 상호가 겹치면 막는다(같은 상호가 두 개 생기지 않게)
      const dup = custList.find((x) => (x.name || "").trim() === data.name && x.id !== navCustEditId);
      if (dup) {
        status.textContent = `'${data.name}'은(는) 이미 다른 거래처 이름입니다. 다른 상호를 쓰거나 그 거래처를 고르세요.`;
        $("#ncrName")?.focus();
        return;
      }
      const res = await fetch("/api/customers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...data, id: navCustEditId }),
      });
      if (!res.ok) throw new Error(`거래처 수정 실패 (${res.status})`);
      const saved = (await res.json().catch(() => ({}))).customer || {};
      await loadCustomers();
      // 다시 읽은 목록에 아직 반영되지 않았으면(읽기 실패 등) 화면 목록을 직접 고친다
      const local = custList.find((x) => x.id === navCustEditId);
      if (local) Object.assign(local, data, saved);
      else if (!local) custList.push({ ...data, ...saved, id: navCustEditId });
      hide($("#navCustRegModal"));
      const input = $("#navCustomer");
      if (input) input.value = data.name;
      navCustEditId = "";
      await applyNavCustomer({ force: true });
      return;
    }
    if (findCustomerByName(data.name)) {
      // 이미 있는 상호면 덮어쓰지 않고 그 거래처를 쓴다
      status.textContent = `'${data.name}'은(는) 이미 📒 거래처 목록에 있어 그 거래처를 견적처로 적용합니다.`;
    } else {
      const res = await fetch("/api/customers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      });
      if (!res.ok) throw new Error(`거래처 등록 실패 (${res.status})`);
      const saved = (await res.json().catch(() => ({}))).customer || {};
      await loadCustomers();
      // 다시 읽은 목록에 아직 없으면(읽기 실패 등) 방금 등록한 거래처를 목록에 넣어 바로 견적처로 쓸 수 있게 한다
      if (!findCustomerByName(data.name)) custList.push({ ...data, ...saved, name: data.name });
    }
    hide($("#navCustRegModal"));
    const input = $("#navCustomer");
    if (input) input.value = data.name;
    await applyNavCustomer();
  } catch (e) {
    status.textContent = e.message;
  } finally {
    if (btn) btn.disabled = false;
  }
}

(() => {
  const input = $("#navCustomer");
  if (!input) return;
  setTimeout(() => { if (!custListLoaded) loadCustomers(); }, 0); // 시작할 때 검색 목록을 읽어 둔다
  input.addEventListener("focus", async () => {
    input.select(); // 바로 새로 입력할 수 있게
    if (!custListLoaded) await loadCustomers();
    navCustActive = -1;
    renderNavCustDrop();
  });
  input.addEventListener("input", () => {
    navCustActive = -1;
    renderNavCustDrop();
  });
  input.addEventListener("blur", () => setTimeout(hideNavCustDrop, 120));
  input.addEventListener("change", () => {
    // 칸을 벗어남: 등록 창을 열었으면 그대로 두고, 아니면 목록에 있을 때만 저장(없으면 되돌림)
    if (!$("#navCustRegModal")?.classList.contains("hidden")) return;
    applyNavCustomer();
  });
  input.addEventListener("keydown", (e) => {
    const n = navCustItems.length;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!n) return;
      e.preventDefault();
      navCustActive = e.key === "ArrowDown" ? (navCustActive + 1) % n : (navCustActive - 1 + n) % n;
      renderNavCustDrop();
    } else if (e.key === "Enter") {
      e.preventDefault();
      const text = input.value.trim();
      if (navCustActive >= 0) pickNavCustItem(navCustActive);
      else if (findCustomerByName(text)) { hideNavCustDrop(); applyNavCustomer(); input.blur(); }
      else if (n === 2 && navCustItems[0].type === "cust") pickNavCustItem(0); // 검색 결과가 하나뿐이면 그것
      else if (text) pickNavCustItem(navCustItems.findIndex((it) => it.type === "new"));
    } else if (e.key === "Escape") {
      hideNavCustDrop();
      revertNavCustomer();
      input.blur();
    }
  });
  $("#ncrSave")?.addEventListener("click", saveNavCustReg);
  $("#ncrCancel")?.addEventListener("click", closeNavCustReg);
  $("#ncrClose")?.addEventListener("click", closeNavCustReg);
  $("#navCustRegModal")?.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      closeNavCustReg();
    } else if (e.key === "Enter" && e.target.tagName === "INPUT") {
      e.preventDefault();
      saveNavCustReg();
    }
  });
})();

function qiRerender() {
  if (quoteData && quoteData.quotes) {
    renderDetail(quoteData.quotes);
  }
}

/** 지금 맨 위에 보이는 창(z-index 가 크고, 같으면 문서에서 뒤에 있는 것) */
function topOpenModal() {
  let top = null;
  let topZ = -1;
  $$(".modal-overlay:not(.hidden)").forEach((m) => {
    const z = Number(getComputedStyle(m).zIndex) || 0;
    if (z >= topZ) {
      top = m;
      topZ = z;
    }
  });
  return top;
}

// 창 바깥(어두운 빈 곳)을 눌러도 창을 닫지 않는다 — 잘못 눌러 작성하던 내용과 창이 사라지지 않게. 닫기는 ✕ 닫기 · Esc 로만.
// Esc 는 맨 위 창 하나만 닫는다(아래 창은 그대로). 거래명세표 · 전체 백업 · 자료 복구 · 거래처 등록 창은 각자 처리하고,
// 메일 발송 창은 적던 내용을 잃지 않게 Esc 로 닫지 않는다.
const ESC_CLOSERS = {
  wbViewModal: () => closeWbView(),
  czExtraModal: () => hide($("#czExtraModal")),
  extraOptModal: () => closeExtraOpt(),
  wishBasketModal: () => hide(wbModal),
  appPwHelpModal: () => hide($("#appPwHelpModal")),
  manualQuoteModal: () => closeMqEditor(),
  ctoModal: () => closeCtoModal(),
  taskReportModal: () => closeTrModal(),
  settingsModal: () => closeSettings(),
  networkModal: () => hide(netModal),
  danawaModal: () => hide(danawaModal),
  formGalleryModal: () => closeFormGallery(),
  czCartModal: () => hide($("#czCartModal")),
  qfImportModal: () => hide($("#qfImportModal")),
};
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  ESC_CLOSERS[topOpenModal()?.id]?.();
});

// 💾 저장: 견적요소(#qiElemSave) · 거래처(#quoteInfoSave) 어느 탭에서 눌러도
// 두 탭의 칸을 모두 보낸다(save_quote_info 는 안 보낸 키를 기본값으로 되돌리므로 일부만 보내면 안 됨).
document.querySelectorAll(".qi-save-btn").forEach((btn) => btn.addEventListener("click", async () => {
  const payload = {};
  for (const [key, sel] of Object.entries(qiFields)) {
    payload[key] = $(sel)?.value.trim() || "";
  }
  try {
    const res = await fetch("/api/quote-info", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error(`저장 실패 (${res.status})`);
    quoteInfo = await res.json();
    isQuoteInfoSaved = true;
    syncQuoteInfoToTaskReport(true);
    updateBlinkWarnings();
    const registered = await custUpsertFromForm({ quiet: true });
    qiSetStatus(`✔ 저장되었습니다. 모든 견적서 및 작업내역서에 적용됩니다.${registered ? " (거래처 목록에도 저장)" : custSaveNote ? ` ⚠️ ${custSaveNote}` : ""}`);
    qiRerender();
    qiReloadQuotesIfNeeded();
  } catch (e) {
    qiSetStatus(e.message, false);
  }
}));

$("#quoteInfoReset")?.addEventListener("click", async () => {
  if (!confirm("저장된 견적처/공급자 정보를 초기화할까요?")) return;
  try {
    const res = await fetch("/api/quote-info", { method: "DELETE" });
    if (!res.ok) throw new Error("초기화 실패");
    quoteInfo = await res.json();
    isQuoteInfoSaved = false;
    qiFillForm(quoteInfo);
    custResetEdit();
    syncQuoteInfoToTaskReport(true);
    updateBlinkWarnings();
    qiSetStatus("✔ 초기화되었습니다.");
    qiRerender();
    qiReloadQuotesIfNeeded();
  } catch (e) {
    qiSetStatus(e.message, false);
  }
});



// ---------- 거래처 목록 (customers.json) — 설정 → 견적정보 · 거래처 탭 ----------
// 행을 누르면 견적처 칸에 불러오고(저장 전), [✔ 적용]은 불러온 뒤 바로 견적정보로 저장한다.
// 상호명이 같으면 같은 거래처로 보고 갱신한다(이름을 바꿔 저장하면 새 거래처로 등록, 옛 항목은 그대로).
let custList = [];
let custListLoaded = false; // /api/customers 를 한 번이라도 읽었는지 (① 견적처 칸이 새 거래처인지 가릴 때)
let custEditId = ""; // 상세정보 칸에 불러와 고치고 있는 거래처(비면 새 거래처)
let custNewMode = false; // ➕ 신규를 눌러 새 거래처를 적는 중
const CUST_FORM = {
  name: "#qiCustomerName",
  manager: "#qiCustomerManager",
  address: "#qiCustomerAddress",
  phone: "#qiCustomerPhone",
  email: "#qiCustomerEmail",
  memo: "#custMemo",
};

/** 상세정보 칸이 어느 거래처 것인지 맞춘다. 고른 거래처가 없으면 칸의 상호로 목록에서 찾는다(설정 창을 연 직후 등). */
function custSyncEdit() {
  if (custEditId && !custList.some((c) => c.id === custEditId)) custEditId = "";
  if (!custEditId && !custNewMode) {
    const c = findCustomerByName($("#qiCustomerName")?.value);
    if (c) {
      custEditId = c.id;
      if ($("#custMemo") && !$("#custMemo").value) $("#custMemo").value = c.memo || "";
    }
  }
  const mode = $("#custFormMode");
  const cur = custList.find((c) => c.id === custEditId);
  if (mode) mode.textContent = cur ? `✏️ '${cur.name}' 수정` : "➕ 새 거래처";
}

/** 설정 창을 열거나 견적처를 다시 채웠을 때: 고르던 거래처를 잊고 칸의 상호로 다시 맞춘다 */
function custResetEdit() {
  custEditId = "";
  custNewMode = false;
  if ($("#custMemo")) $("#custMemo").value = "";
  custSyncEdit();
}

async function loadCustomers() {
  try {
    const res = await fetch("/api/customers", { cache: "no-store" });
    if (!res.ok) throw new Error(String(res.status));
    const data = await res.json();
    custList = data.customers || [];
    custListLoaded = true;
  } catch (_) {
    custList = [];
    custListLoaded = false;
  }
  renderCustomers();
}

// 전화번호 표기: 숫자만 쓴 번호(01012345678)를 010-1234-5678 로. app/phone_format.py 의 format_phone 과 같은 규칙.
function formatPhone(value) {
  const text = String(value ?? "").trim();
  let d = text.replace(/ /g, "");
  if (!/^\d+$/.test(d)) return text; // 이미 - 가 있거나 글자가 섞인 값은 그대로
  if (d[0] !== "0" && (d.length === 9 || d.length === 10)) d = "0" + d;
  if (d.startsWith("02") && (d.length === 9 || d.length === 10)) return `02-${d.slice(2, -4)}-${d.slice(-4)}`;
  if ((d.length === 10 || d.length === 11) && d[0] === "0") return `${d.slice(0, 3)}-${d.slice(3, -4)}-${d.slice(-4)}`;
  if (d.length === 8 && ["15", "16", "18"].includes(d.slice(0, 2))) return `${d.slice(0, 4)}-${d.slice(4)}`;
  return text;
}
const PHONE_INPUTS = '#qiSupplierPhone, #qiCustomerPhone, #trCompanyPhone, #trCustPhone, #ncrPhone, [data-ts-cust="phone"]';
// 칸을 벗어날 때(change) - 를 넣는다. 자동으로 채운 값은 fillPhoneInputs() 로 맞춘다.
document.addEventListener("change", (e) => {
  const el = e.target;
  if (el?.matches?.(PHONE_INPUTS)) {
    const v = formatPhone(el.value);
    if (v !== el.value) el.value = v;
  }
}, true);
function fillPhoneInputs() {
  document.querySelectorAll(PHONE_INPUTS).forEach((el) => { el.value = formatPhone(el.value); });
}

function findCustomerByName(name) {
  const n = String(name || "").trim();
  return n ? custList.find((c) => (c.name || "").trim() === n) || null : null;
}

/** 거래처명 칸에 등록된 상호가 들어오면 fill(거래처)를 부른다. 직접 다 적었을 때 칸을 벗어나면(change) 채운다. 목록에서 고르기는 attachCustNameInput. */
function bindCustomerAutofill(input, fill) {
  if (!input) return;
  let last = "";
  const run = () => {
    const c = findCustomerByName(input.value);
    if (!c || c.name.trim() === last) return;
    last = c.name.trim();
    fill(c);
  };
  input.addEventListener("input", () => {
    if (!findCustomerByName(input.value)) last = "";
  });
  input.addEventListener("change", run);
}

function renderCustomers() {
  const tbody = $("#custTbody");
  if (!tbody) return;
  custSyncEdit();
  const q = ($("#custSearch")?.value || "").trim().toLowerCase();
  const rows = custList.filter((c) => !q || ["name", "manager", "phone", "address", "email", "memo"].some((k) => String(c[k] || "").toLowerCase().includes(q)));
  const count = $("#custCount");
  if (count) count.textContent = q ? `${rows.length} / ${custList.length}건` : `${custList.length}건`;
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;color:var(--muted);padding:12px;">${custList.length ? "검색 결과가 없습니다." : "등록된 거래처가 없습니다. 견적처를 입력하고 💾 저장하면 등록됩니다."}</td></tr>`;
    return;
  }
  tbody.innerHTML = rows.map((c) => `
    <tr class="cust-row${c.id === custEditId ? " is-selected" : ""}" data-id="${escapeHtml(c.id)}" title="${escapeHtml([c.name, c.manager, c.phone, c.email, c.address, c.memo].filter(Boolean).join(" · "))}">
      <td><strong>${escapeHtml(c.name || "")}</strong></td>
      <td>${escapeHtml(c.manager || "")}</td>
      <td>${escapeHtml(c.phone || "")}</td>
      <td>${escapeHtml(c.email || "")}</td>
      <td>${escapeHtml(c.address || "")}</td>
      <td>
        <div class="qa-actions">
          <button type="button" class="btn btn-sm btn-primary cust-apply" data-id="${escapeHtml(c.id)}" title="불러온 뒤 바로 저장해 견적서에 적용합니다">✔ 적용</button>
          <button type="button" class="btn btn-sm btn-outline cust-del" data-id="${escapeHtml(c.id)}" title="거래처 목록에서 삭제">✕ 삭제</button>
        </div>
      </td>
    </tr>`).join("");
}

function custFillForm(c) {
  if (!c) return;
  for (const [key, sel] of Object.entries(CUST_FORM)) {
    const input = $(sel);
    if (input) input.value = c[key] || "";
  }
  custEditId = c.id || "";
  custNewMode = !c.id;
  $("#qiCustomerName")?.dispatchEvent(new Event("input"));
  renderCustomers();
}

/** 상세정보 칸을 거래처 목록에 저장. 불러온 거래처는 그 거래처를 고치고(상호 변경 포함), 아니면 새로 등록한다. 저장했으면 true.
 * 실패 까닭은 custSaveNote 에 남긴다(💾 저장의 안내 줄에 덧붙임). */
let custSaveNote = "";
async function custUpsertFromForm({ quiet = false } = {}) {
  custSaveNote = "";
  const fail = (msg) => {
    custSaveNote = msg;
    if (!quiet) qiSetStatus(msg, false);
    return false;
  };
  const data = {};
  for (const [key, sel] of Object.entries(CUST_FORM)) data[key] = $(sel)?.value.trim() || "";
  if (isDummyValue(data.name, DUMMY_VALUES.names)) {
    if (!quiet) qiSetStatus("거래처 상호명을 실제 이름으로 입력해 주세요.", false);
    return false;
  }
  if (!custListLoaded) await loadCustomers();
  custSyncEdit();
  const cur = custList.find((c) => c.id === custEditId);
  const same = findCustomerByName(data.name);
  if (same && same.id !== custEditId) {
    return fail(`'${data.name}'은(는) 이미 다른 거래처 이름이라 거래처 목록은 바꾸지 않았습니다. 목록에서 그 거래처를 눌러 고치세요.`);
  }
  if (cur) {
    const renamed = (cur.name || "").trim() !== data.name;
    // 다른 상호를 적었으면 이름을 바꾸려는 것인지, 새 거래처를 적은 것인지 알 수 없으므로 묻는다
    if (!renamed || confirm(`거래처 '${cur.name}'의 상호를 '${data.name}'(으)로 바꿀까요?\n\n[확인] 이름을 바꿉니다\n[취소] '${cur.name}'은(는) 그대로 두고 새 거래처로 등록합니다`)) data.id = cur.id;
  } else if (!data.memo) delete data.memo;
  try {
    const res = await fetch("/api/customers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    if (!res.ok) throw new Error("거래처 저장에 실패했습니다.");
    custEditId = (await res.json()).customer?.id || "";
    custNewMode = false;
    await loadCustomers();
    if (!quiet) qiSetStatus(`📒 '${data.name}' 거래처 목록에 저장했습니다. (견적서에는 💾 저장을 눌러야 적용됩니다)`);
    return true;
  } catch (e) {
    return fail(e.message);
  }
}

async function custDelete(id) {
  const c = custList.find((x) => x.id === id);
  if (!confirm(`거래처 '${c?.name || id}'을(를) 목록에서 삭제할까요?\n(현재 견적정보와 보관된 견적서는 그대로 남습니다)`)) return;
  try {
    const res = await fetch(`/api/customers/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "삭제에 실패했습니다.");
  } catch (e) {
    alert(e.message);
  }
  loadCustomers();
}

$("#custSearch")?.addEventListener("input", renderCustomers);
$("#custBtnBackup")?.addEventListener("click", () => backupZipToFolder({
  url: "/api/customers/backup",
  btnSel: "#custBtnBackup",
  busyText: "거래처 목록 · 견적정보를 ZIP 으로 묶는 중…",
  doneLabel: (d) => `거래처 ${d.count}곳 + 견적정보`,
}));
$("#custBtnBackupOpen")?.addEventListener("click", () => openTrBackupDir());

// 📤 엑셀 가져오기: 파일 → 서버가 머리글로 열을 찾아 견적처 칸 값을 뽑음(미리보기) → 확인하면 한 번에 등록
const CUST_IMPORT_LABELS = { name: "상호", manager: "담당자", phone: "연락처", email: "이메일", address: "주소", memo: "메모" };
$("#custBtnImport")?.addEventListener("click", () => {
  const inp = $("#custImportFile");
  if (!inp) return;
  inp.value = "";
  inp.click();
});
$("#custImportFile")?.addEventListener("change", async (e) => {
  const file = e.target.files?.[0];
  if (!file) return;
  let preview;
  showBusy(`거래처 목록 읽는 중… (${file.name})`);
  try {
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch("/api/customers/import/preview", { method: "POST", body: fd });
    preview = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(preview.detail || `파일을 읽지 못했습니다 (${res.status})`);
  } catch (err) {
    hideBusy();
    alert("📤 엑셀 가져오기 오류\n\n" + err.message);
    return;
  }
  hideBusy();
  const list = preview.customers || [];
  if (!list.length) {
    alert("📤 엑셀 가져오기\n\n머리글은 찾았지만 상호가 적힌 줄이 없습니다.");
    return;
  }
  const sheetLines = (preview.sheets || []).map((s) => {
    const cols = Object.entries(s.columns || {})
      .map(([k, v]) => `${CUST_IMPORT_LABELS[k] || k} ← ${v.join(", ")}`).join("\n    ");
    return `• 시트 [${s.sheet}] ${s.header_row}행 머리글 · ${s.rows}줄\n    ${cols}`;
  }).join("\n");
  const sample = list.slice(0, 8).map((c) =>
    `${c.status === "update" ? "↻" : "＋"} ${c.name}${c.manager ? ` (${c.manager})` : ""}${c.phone ? ` · ${c.phone}` : ""}`
  ).join("\n");
  const more = list.length > 8 ? `\n… 외 ${list.length - 8}곳` : "";
  const ok = confirm(
    `📤 거래처 ${list.length}곳을 찾았습니다 (신규 ${preview.new} · 갱신 ${preview.update}` +
    `${preview.skipped ? ` · 상호 없는 줄 ${preview.skipped}개 건너뜀` : ""}).\n\n` +
    `${sheetLines}\n\n${sample}${more}\n\n` +
    "등록할까요? 같은 상호가 이미 있으면 파일에 값이 있는 칸만 바꿉니다."
  );
  if (!ok) return;
  showBusy(`거래처 ${list.length}곳 등록 중…`);
  try {
    const res = await postJsonRaw("/api/customers/import", { customers: list });
    if (!res.ok) throw new Error(res.data.detail || `등록 실패 (${res.status})`);
    await loadCustomers();
    hideBusy();
    alert(`✔ 거래처 등록 완료\n\n신규 ${res.data.added}곳 · 갱신 ${res.data.updated}곳 (전체 ${res.data.total}곳)`);
  } catch (err) {
    hideBusy();
    alert("📤 엑셀 가져오기 오류\n\n" + err.message);
  }
});
$("#custBtnNew")?.addEventListener("click", () => {
  custFillForm({ name: "", manager: "", address: "", phone: "", email: "" });
  qiSetStatus("새 거래처를 입력한 뒤 💾 저장 또는 📒 거래처 목록에만 저장을 누르세요.");
  $("#qiCustomerName")?.focus();
});
$("#custBtnSaveOnly")?.addEventListener("click", () => custUpsertFromForm());
$("#custTbody")?.addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-id]");
  if (btn) {
    const id = btn.dataset.id;
    if (btn.classList.contains("cust-del")) custDelete(id);
    else if (btn.classList.contains("cust-apply")) {
      custFillForm(custList.find((x) => x.id === id));
      $("#quoteInfoSave")?.click();
    }
    return;
  }
  const row = e.target.closest("tr.cust-row");
  if (!row) return;
  const c = custList.find((x) => x.id === row.dataset.id);
  custFillForm(c);
  qiSetStatus(`'${c?.name || ""}' 불러옴 — 고친 뒤 📒 거래처 목록에만 저장, 견적서에 쓰려면 💾 저장을 누르세요.`);
});

// ---------- ⚙️ 설정 (🧩 견적요소 | 📒 거래처 · 🗂️ 견적서 · 📋 작업내역서) ----------
const settingsModal = $("#settingsModal");
let settingsTab = "elements";
// 설정 창 위쪽에 크게 보이는 현재 탭 이름 · 한 줄 설명
const SETTINGS_TAB_TITLES = {
  elements: ["🧩 견적요소", "모든 견적서에 들어가는 공급자 · 견적일 · 추가 품목 금액 · 입금 계좌"],
  customer: ["📒 거래처 목록", "거래처 상세정보 보기 · 수정, 등록 · 검색 · 엑셀 가져오기, 이번 견적서의 견적처"],
  archive: ["🗂️ 견적서 목록", "직접 작성한 견적(작성본) · 내려받은 Excel 견적서(보관 파일) · 새 견적 만들기"],
  taskreport: ["📋 작업내역서 목록", "출장 · 수리 작업내역서 작성 · 검색 · 보기 · 백업"],
  statement: ["🧾 거래명세서 목록", "거래명세표 작성 · 보기 · 인쇄 · 서명본 보관"],
  extraopt: ["➕ 추가옵션", "모니터 · 키.마 · RAM · 세팅비 · 단가표시 · 마진 · 사용자 추가 품목 (고른 것은 메인창 ③ 줄 버튼으로 켜고 끔)"],
};

function switchSettingsTab(tab) {
  if (!settingsModal) return;
  settingsTab = tab;
  settingsModal.querySelectorAll(".settings-tab").forEach((btn) => {
    const on = btn.dataset.tab === tab;
    btn.classList.toggle("active", on);
    btn.classList.toggle("btn-primary", on);
    btn.classList.toggle("btn-outline", !on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });
  settingsModal.querySelectorAll(".settings-panel").forEach((panel) => {
    panel.classList.toggle("hidden", panel.dataset.panel !== tab);
  });
  const [title, desc] = SETTINGS_TAB_TITLES[tab] || ["", ""];
  const titleEl = $("#settingsCurrentTitle");
  const descEl = $("#settingsCurrentDesc");
  if (titleEl) titleEl.textContent = title;
  if (descEl) descEl.textContent = desc;
  $("#settingsCurrent")?.setAttribute("data-tab", tab);
  if (tab === "customer") loadCustomers();
  else if (tab === "archive") {
    refreshQuoteHub();
    loadTrBackupDir();
  } else if (tab === "taskreport") {
    loadTrReportsList();
    loadTrBackupDir();
  } else if (tab === "statement") {
    loadTsList();
  } else if (tab === "extraopt") {
    mountExtraOptInSettings();
  }
}

/** 설정 창을 연다. 견적정보 칸은 열 때마다 저장된 값으로 다시 채운다(저장하지 않은 수정은 버림). */
function openSettings(tab = settingsTab) {
  if (!settingsModal) return;
  qiFillForm(quoteInfo);
  custResetEdit();
  loadCzAccount();
  loadMailSettings();
  show(settingsModal);
  switchSettingsTab(tab);
  updateBlinkWarnings();
}

function closeSettings() {
  if (xoOpen()) saveXoCustom(); // ➕ 추가옵션 탭에서 적던 품목
  peekCost(false);
  hide(settingsModal);
}

$("#btnSettings")?.addEventListener("click", () => openSettings());
// 메인창 상단 바로가기: 설정의 해당 탭을 바로 연다
$("#btnNavArchive")?.addEventListener("click", () => openSettings("archive"));
$("#btnNavTaskReport")?.addEventListener("click", () => openSettings("taskreport"));
$("#settingsClose")?.addEventListener("click", closeSettings);
settingsModal?.querySelectorAll(".settings-tab").forEach((btn) => {
  btn.addEventListener("click", () => switchSettingsTab(btn.dataset.tab));
});


// ---------- 네트워크 접속 안내 모달 ----------
let netModal = null;

function initNetworkModal() {
  netModal = $("#networkModal");
  const btnNetShare = $("#btnNetworkShare");
  const netClose = $("#networkModalClose");
  const btnCopyNet = $("#btnCopyNetUrl");
  const btnCopyLocal = $("#btnCopyLocalUrl");
  const netInput = $("#netIpInput");
  const localInput = $("#localIpInput");

  function openNetModal() {
    if (netModal) show(netModal);
  }
  function closeNetModal() {
    if (netModal) hide(netModal);
  }

  btnNetShare?.addEventListener("click", openNetModal);
  netClose?.addEventListener("click", closeNetModal);

  async function copyToClipboard(inputEl, btnEl) {
    if (!inputEl) return;
    const text = inputEl.value;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        inputEl.select();
        document.execCommand("copy");
      }
      if (btnEl) {
        const orig = btnEl.textContent;
        btnEl.textContent = "✔ 복사됨!";
        setTimeout(() => { btnEl.textContent = orig; }, 2000);
      }
    } catch {
      inputEl.select();
      document.execCommand("copy");
      if (btnEl) {
        const orig = btnEl.textContent;
        btnEl.textContent = "✔ 복사됨!";
        setTimeout(() => { btnEl.textContent = orig; }, 2000);
      }
    }
  }

  btnCopyNet?.addEventListener("click", () => copyToClipboard(netInput, btnCopyNet));
  btnCopyLocal?.addEventListener("click", () => copyToClipboard(localInput, btnCopyLocal));
}

// ---------- CTO 커스텀 모달 ----------
const ctoModal = $("#ctoModal");

async function openCtoModal(idx, tierKey) {
  if (!ctoModal) return;
  activeCtoIndex = idx;
  activeCtoTierKey = tierKey;

  const baseQ = quoteData?.quotes?.[idx];
  if (!baseQ) return;
  const original = baseQ._ctoOriginal || baseQ;
  baseQuoteForCto = JSON.parse(JSON.stringify(original));
  delete baseQuoteForCto._ctoOriginal;

  const infoEl = $("#ctoModelInfo");
  if (infoEl) {
    infoEl.innerHTML = `
      <h4 style="margin:0 0 4px 0; font-size:1.05rem; color:var(--text); font-weight:700;">${baseQ.model}</h4>
      <p style="margin:0; font-size:1rem; color:var(--muted);">${baseQ.description}</p>
    `;
  }

  showBusy("CTO 사양 옵션 불러오는 중…");
  try {
    ctoLive = null;
    // 이미 적용한 구성이 있으면 그 선택으로 다시 연다.
    const sel = baseQ._ctoSel ? `?sel=${encodeURIComponent(JSON.stringify(baseQ._ctoSel))}` : "";
    const res = await fetch(`/api/apple/cto/${encodeURIComponent(tierKey)}${sel}`);
    const data = await res.json();
    if (data.live) {
      renderLiveCto(data);
      show(ctoModal);
      return;
    }
    currentCtoOptions = data.options || [];
    if (!currentCtoOptions.length && Array.isArray(baseQ.cto_groups)) {
      currentCtoOptions = baseQ.cto_groups;
    }

    const body = $("#ctoFormContainer");
    if (!body) return;

    if (!currentCtoOptions.length) {
      body.innerHTML = '<p class="empty-state">선택 가능한 CTO 옵션이 없습니다.</p>';
      $("#ctoTotalPrice").textContent = fmt(baseQ.total);
      show(ctoModal);
      return;
    }

    body.innerHTML = currentCtoOptions
      .map((grp) => {
        const opts = grp.options || grp.choices || [];
        return `
      <div class="cto-group" style="margin-bottom: 20px;">
        <label style="display: block; font-weight: 700; margin-bottom: 8px; color: var(--accent);">${grp.name}</label>
        <select id="cto_select_${grp.id}" class="cto-select" data-group-id="${grp.id}">
          ${opts
            .map((opt, optIdx) => {
              const delta = opt.delta !== undefined ? opt.delta : (opt.delta_price || 0);
              return `<option value="${optIdx}" data-price="${delta}" data-name="${opt.name_override || ""}">${opt.label}</option>`;
            })
            .join("")}
        </select>
      </div>`;
      })
      .join("");

    currentCtoOptions.forEach((grp) => {
      $(`#cto_select_${grp.id}`)?.addEventListener("change", updateCtoTotalPrice);
    });

    updateCtoTotalPrice();
    show(ctoModal);
  } catch (e) {
    alert("CTO 옵션 정보를 가져오는데 실패했습니다: " + e.message);
  } finally {
    hideBusy();
  }
}

/** 구성하기 API 응답으로 선택 상자를 그린다. 값을 바꾸면 전체 선택으로 다시 물어 정확한 총액을 받는다. */
function renderLiveCto(data) {
  ctoLive = data;
  currentCtoOptions = data.options || [];
  const body = $("#ctoFormContainer");
  if (!body) return;
  body.innerHTML = currentCtoOptions
    .map(
      (grp) => `
      <div class="cto-group" style="margin-bottom: 20px;">
        <label style="display: block; font-weight: 700; margin-bottom: 8px; color: var(--accent);">${grp.name}</label>
        <select id="cto_select_${grp.id}" class="cto-select" data-group-id="${grp.id}">
          ${grp.options
            .map((opt) => `<option value="${opt.value}"${opt.selected ? " selected" : ""}>${opt.label}</option>`)
            .join("")}
        </select>
      </div>`
    )
    .join("");
  if (data.notice) {
    // 고른 옵션을 이 모델에서 쓸 수 없어 이전 구성을 유지한 경우 안내
    body.insertAdjacentHTML(
      "afterbegin",
      `<p class="cto-notice" style="margin:0 0 10px;padding:6px 8px;border:1px solid rgba(251,191,36,.4);background:rgba(251,191,36,.1);color:var(--warn-text);border-radius:4px;">⚠️ ${escapeHtml(data.notice)}</p>`
    );
  }
  currentCtoOptions.forEach((grp) => {
    $(`#cto_select_${grp.id}`)?.addEventListener("change", () => refreshLiveCto(null, grp.id));
  });
  showLiveCtoTotal();
}

function showLiveCtoTotal() {
  if (!ctoLive || !baseQuoteForCto) return;
  // 카드 합계에 초기 세팅비 등 Apple 본체 외 금액이 있으면 그대로 더한다.
  const extra = Math.max(0, (baseQuoteForCto.total || 0) - (ctoLive.base_total || 0));
  $("#ctoTotalPrice").textContent = fmt((ctoLive.total || 0) + extra);
}

async function refreshLiveCto(selections, changed = "") {
  if (!ctoLive) return;
  const sel = selections || {};
  if (!selections) {
    currentCtoOptions.forEach((grp) => {
      const el = $(`#cto_select_${grp.id}`);
      if (el) sel[grp.id] = el.value;
    });
  }
  $("#ctoTotalPrice").textContent = "계산 중…";
  $$(".cto-select").forEach((el) => (el.disabled = true));
  try {
    const res = await fetch(
      `/api/apple/cto/${encodeURIComponent(activeCtoTierKey)}?sel=${encodeURIComponent(JSON.stringify(sel))}&changed=${encodeURIComponent(changed)}`
    );
    const data = await res.json();
    if (!data.live) throw new Error("구성 가격을 받지 못했습니다.");
    renderLiveCto(data);
  } catch (e) {
    alert("CTO 가격 계산 실패: " + e.message);
    renderLiveCto(ctoLive);
  }
}

function updateCtoTotalPrice() {
  if (ctoLive) return showLiveCtoTotal();
  if (!baseQuoteForCto) return;
  let totalDelta = 0;

  currentCtoOptions.forEach((grp) => {
    const sel = $(`#cto_select_${grp.id}`);
    if (sel) {
      const selectedOption = sel.options[sel.selectedIndex];
      if (selectedOption) {
        const delta = parseInt(selectedOption.dataset.price, 10) || 0;
        totalDelta += delta;
      }
    }
  });

  const finalTotal = baseQuoteForCto.total + totalDelta;
  $("#ctoTotalPrice").textContent = fmt(finalTotal);
}

function applyCtoChanges() {
  if (activeCtoIndex === null || !quoteData?.quotes?.[activeCtoIndex]) return;

  const targetQ = quoteData.quotes[activeCtoIndex];
  let totalDelta = 0;
  const addedParts = [];

  if (ctoLive) {
    // 구성하기 API 가 계산한 총액과 추가 품목 행을 그대로 쓴다.
    totalDelta = (ctoLive.total || 0) - (ctoLive.base_total || 0);
    (ctoLive.parts || []).forEach((p) =>
      addedParts.push({ category: p.category, name: p.name, qty: 1, unit_price: p.amount, amount: p.amount })
    );
    targetQ._ctoSel = addedParts.length ? { ...ctoLive.selected } : null;
  }

  if (!ctoLive) currentCtoOptions.forEach((grp) => {
    const sel = $(`#cto_select_${grp.id}`);
    if (sel) {
      const opts = grp.options || grp.choices || [];
      const selectedIdx = parseInt(sel.value, 10);
      const choice = opts[selectedIdx];
      if (choice) {
        const delta = choice.delta !== undefined ? choice.delta : (choice.delta_price || 0);
        if (delta) {
          totalDelta += delta;
          addedParts.push({
            category: grp.name,
            name: choice.name_override || `[CTO 업그레이드] ${choice.label}`,
            qty: 1,
            unit_price: delta,
            amount: delta,
          });
        }
      }
    }
  });

  if (!targetQ._ctoOriginal) {
    targetQ._ctoOriginal = JSON.parse(JSON.stringify(baseQuoteForCto));
  }
  // 화면·Excel 이 같은 규칙으로 합치도록 원래 추가 품목도 따로 기억한다.
  targetQ._ctoAdded = addedParts.map((p) => ({ category: p.category, name: p.name, amount: p.amount }));
  targetQ.parts = mergeCtoParts(baseQuoteForCto.parts, targetQ._ctoAdded);
  targetQ.total = baseQuoteForCto.total + totalDelta;
  targetQ.price_source =
    totalDelta || addedParts.length ? "apple_cto" : (baseQuoteForCto.price_source || "apple_official");

  closeCtoModal();
  renderTabs(quoteData.quotes);
  renderSummaryCards(quoteData.quotes);
  renderDetail(quoteData.quotes);
}

// CTO 항목 → 같은 사양을 나타내는 기본 사양 행 (서버 main.py CTO_BASE_ROW 와 같게 유지)
const CTO_BASE_ROW = {
  "통합 메모리": "메모리", "저장장치": "SSD", "프로세서": "CPU/SoC",
  // 아래는 서버 quote_engine._build_apple_catalog_parts 의 세부사양 행과 구분명이 같다(그 행을 바꾼다)
  "전원 어댑터": "전원 어댑터", "이더넷": "이더넷", "연결": "연결", "디스플레이 마감": "디스플레이 마감", "스탠드": "스탠드",
};

/** 기본 사양 행이 있는 CTO 항목은 그 행을 업그레이드 사양으로 바꾸고 금액을 더한다. 나머지는 아래에 붙인다. */
function mergeCtoParts(baseParts, added) {
  const parts = JSON.parse(JSON.stringify(baseParts || []));
  (added || []).forEach((a) => {
    const row = parts.find((p) => p.category === CTO_BASE_ROW[a.category]);
    if (row) {
      row.name = a.name;
      row.amount = (row.amount || 0) + (a.amount || 0);
      row.unit_price = row.amount;
    } else {
      parts.push({ category: a.category, name: a.name, qty: 1, unit_price: a.amount, amount: a.amount });
    }
  });
  parts.forEach((p, i) => (p.no = i + 1));
  return parts;
}

/** 적용된 CTO(추가 부품·추가 금액)를 tier_key 별로 기억해 둔다. 옵션 토글로 다시 불러올 때 쓴다. */
function snapshotCto(quotes) {
  const carry = {};
  (quotes || []).forEach((q) => {
    const orig = q._ctoOriginal;
    if (!orig || !q.tier_key) return;
    const delta = (q.total || 0) - (orig.total || 0);
    const added = q._ctoAdded || [];
    if (!delta && !added.length) return;
    carry[q.tier_key] = {
      delta,
      parts: JSON.parse(JSON.stringify(added)),
      priceSource: q.price_source,
      sel: q._ctoSel || null,
    };
  });
  return carry;
}

/** 새로 불러온 견적에 기억해 둔 CTO 를 다시 얹는다. */
function reapplyCto(quotes, carry) {
  (quotes || []).forEach((q) => {
    const c = carry[q.tier_key];
    if (!c) return;
    q._ctoOriginal = JSON.parse(JSON.stringify(q));
    q._ctoAdded = c.parts;
    q.parts = mergeCtoParts(q.parts, c.parts);
    q.total = (q.total || 0) + c.delta;
    q.price_source = c.priceSource || "apple_cto";
    if (c.sel) q._ctoSel = c.sel;
  });
}

function closeCtoModal() {
  if (!ctoModal) return;
  hide(ctoModal);
}

$("#ctoClose")?.addEventListener("click", closeCtoModal);
$("#ctoCancelBtn")?.addEventListener("click", closeCtoModal);
$("#ctoResetBtn")?.addEventListener("click", () => {
  if (ctoLive) return refreshLiveCto({}); // 빈 선택 = 공식몰 기본 구성
  currentCtoOptions.forEach((grp) => {
    const sel = $(`#cto_select_${grp.id}`);
    if (sel) sel.value = "0";
  });
  updateCtoTotalPrice();
});
$("#ctoApplyBtn")?.addEventListener("click", applyCtoChanges);

// Store switcher handler
function switchStore(store) {
  currentStore = store;
  document.body.classList.toggle("store-apple", store === "apple");
  const btnCompuzone = $("#storeBtnCompuzone");
  const btnApple = $("#storeBtnApple");
  const groupCompuzone = $("#compuzoneCatGroup");
  const groupApple = $("#appleCatGroup");
  hidePriceResultChrome();
  hideCustomQuoteChrome();
  updateEmptyStateCopy();
  // 자동으로 여는 첫 카테고리 버튼을 선택 상태로 표시한다.
  const firstCat = store === "compuzone" ? "ai" : "apple_macbook";
  $$(".apple-cat-btn").forEach((b) => b.classList.toggle("active", b.dataset.cat === firstCat));
  if (store === "compuzone") {
    btnCompuzone?.classList.add("active");
    btnApple?.classList.remove("active");
    show(groupCompuzone);
    hide(groupApple);
    updateExtrasUI();
    fetchQuotes(firstCat);
  } else {
    btnApple?.classList.add("active");
    btnCompuzone?.classList.remove("active");
    show(groupApple);
    hide(groupCompuzone);
    updateExtrasUI();
    fetchQuotes(firstCat);
  }
}

$("#storeBtnCompuzone")?.addEventListener("click", () => switchStore("compuzone"));
$("#storeBtnApple")?.addEventListener("click", () => switchStore("apple"));

// ---------- 견적 대분류 (🏪 완제품 · 🛠️ 맞춤자동견적 · 💵 금액대별 견적) ----------
// 버튼 선택 표시 · 소분류 줄은 syncCzNav() 한 곳에서만 정한다(currentCat · priceTargetType 기준).

function czMainOf(cat) {
  if (cat === "custom") return "custom";
  if (cat === "price") return "price";
  return "product";
}

function syncCzNav() {
  if (currentStore !== "compuzone") return;
  if (PRODUCT_CATS.includes(currentCat)) lastProductCat = currentCat;
  const main = czMainOf(currentCat);
  $$(".cz-main-btn").forEach((b) => b.classList.toggle("active", b.dataset.main === main));
  $$(".cat-btn").forEach((b) => b.classList.toggle("active", main === "product" && b.dataset.cat === currentCat));
  $$(".price-cat-btn").forEach((b) => b.classList.toggle("active", main === "price" && b.dataset.type === priceTargetType));
  $("#czSubProduct")?.classList.toggle("hidden", main !== "product");
  $("#czSubPrice")?.classList.toggle("hidden", main !== "price");
}

$$(".cz-main-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const main = btn.dataset.main;
    if (main === "custom") activateCustomQuote();
    else if (main === "price") activatePriceSearch(priceTargetType);
    else fetchQuotes(lastProductCat || "ai");
  });
});

$$(".cat-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (btn.dataset.cat) fetchQuotes(btn.dataset.cat);
  });
});

$$(".price-cat-btn").forEach((btn) => {
  btn.addEventListener("click", () => activatePriceSearch(btn.dataset.type || "assembled"));
});

// ✍️ 직접 작성 = 설정 창을 거치지 않고 빈 견적 작성 창(📝 새 견적 만들기)을 연다. 서식은 마지막에 쓴 폼(없으면 폼1), 창 안에서 바꿀 수 있다.
$("#btnDirectQuote")?.addEventListener("click", () => openMqEditor(null, defaultFormNo || 1));

$$(".apple-cat-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    $$(".apple-cat-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    fetchQuotes(btn.dataset.cat);
  });
});

const btnAppleRefresh = $("#btnAppleRefresh");
if (btnAppleRefresh) {
  btnAppleRefresh.addEventListener("click", () => {
    const targetCat = currentCat && currentCat.startsWith("apple_") ? currentCat : "apple_all";
    fetchQuotes(targetCat, true);
  });
}

function extrasQuery() {
  return `monitor=${includeMonitor ? 1 : 0}&keyboard=${includeKeyboard ? 1 : 0}&ram32=${includeRam32 ? 1 : 0}&setup=${includeSetup ? 1 : 0}`;
}

function hideResultChrome() {
  hide($("#resultViewBar"));
  hide($("#resultListWrap"));
}

function hidePriceSearchBar() {
  hide($("#priceSearchBar"));
}

function hideCustomQuoteChrome() {
  hide($("#customQuoteBar"));
  hide($("#customCompareWrap"));
  hide($("#customSwapPanel"));
}

function hidePriceResultChrome() {
  hidePriceSearchBar();
  hideResultChrome();
}

/** 서버가 보낸 Apple 공식몰 수집 경고(개정 의심·접속 실패·새 제품군)를 결과 위에 보여 준다. */
function renderCatalogWarnings(warnings) {
  const box = $("#catalogWarn");
  const list = $("#catalogWarnList");
  if (!box || !list) return;
  const items = Array.isArray(warnings) ? warnings : [];
  list.innerHTML = items.map((w) => `<li>${escapeHtml(w)}</li>`).join("");
  if (items.length) show(box);
  else hide(box);
}
$("#catalogWarnClose")?.addEventListener("click", () => hide($("#catalogWarn")));

// 견적 목록 요청 번호. 새 목록을 요청할 때마다 올라가고, 응답이 왔을 때 번호가 바뀌어 있으면 버린다.
// (예: 시작 때 받는 컴퓨존 AI PC 목록(수 초)이 그 사이 누른 🍎 Apple 목록보다 늦게 와서 화면을 덮어쓰던 문제)
let quoteRequestSeq = 0;
function beginQuoteRequest() {
  quoteRequestSeq += 1;
  return quoteRequestSeq;
}
function isStaleQuoteRequest(seq) {
  return seq !== quoteRequestSeq;
}

function applyQuotePayload(data, opts = {}) {
  renderCatalogWarnings(data?.warnings);
  quoteData = data;
  quoteDataCat = currentCat; // 🧠 RAM 은 화면에 그려진 목록의 카드만 대상으로(다른 목록을 불러오는 중이면 아님)
  hasLoadedOnce = true;
  // 추가 품목을 바꿔 다시 불러올 때는 같은 카드(상품 번호)를 계속 선택한다(RAM 은 카드별이라 특히)
  const keepIdx = opts.keepProduct ? (quoteData.quotes || []).findIndex((q) => q.product_no && q.product_no === opts.keepProduct) : -1;
  if (keepIdx >= 0) activeTab = keepIdx;
  else if (!opts.keepTab || activeTab >= (quoteData.quotes?.length || 0)) {
    activeTab = 0;
  }
  renderTabs(quoteData.quotes);
  renderDetail(quoteData.quotes);
  hide($("#loading"));
  applyResultView();
  updateExtrasUI();
}

async function fetchQuotes(cat = "ai", forceRefresh = false, opts = {}) {
  const seq = beginQuoteRequest(); // 금액대 · 맞춤 화면으로 가도 진행 중인 목록 응답은 버린다
  if (cat === "price" || cat === "price-search") {
    activatePriceSearch(priceTargetType);
    return;
  }
  if (cat === "custom" || cat === "custom-quote") {
    activateCustomQuote();
    return;
  }

  currentCat = cat;
  updateExtrasUI();
  hidePriceSearchBar();
  hideCustomQuoteChrome();
  hideResultChrome();
  const loading = $("#loading");
  const errorBox = $("#error");
  const emptyState = $("#emptyState");
  const summaryCards = $("#summaryCards");
  const quoteTabs = $("#quoteTabs");

  show(loading);
  setLoadingMessage(loadingMessageFor(cat));
  hide(errorBox);
  hide(emptyState);
  hide(summaryCards);
  hide(quoteTabs);

  try {
    let endpoint = `/api/category/${cat}`;
    if (cat === "ai") {
      endpoint = `/api/today`;
    } else if (cat.startsWith("apple_") || cat === "apple") {
      const appleCat = cat.replace("apple_", "");
      endpoint = `/api/apple/${appleCat}`;
    }

    let qStr = extrasQuery();
    if (forceRefresh) {
      qStr += (qStr ? "&" : "") + "refresh=1";
    }

    const res = await fetch(`${endpoint}?${qStr}`);
    if (isStaleQuoteRequest(seq)) return;
    if (!res.ok) throw new Error(`HTTP error ${res.status}`);
    const payload = await res.json();
    if (isStaleQuoteRequest(seq)) return;
    quoteData = payload;

    if (quoteData.needs_price_wizard) {
      hide(loading);
      activatePriceSearch(priceTargetType);
      return;
    }

    if (opts.ctoCarry) reapplyCto(quoteData.quotes, opts.ctoCarry);
    applyQuotePayload(quoteData, { keepProduct: opts.keepProduct });
  } catch (e) {
    if (isStaleQuoteRequest(seq)) return;
    hide(loading);
    hide(summaryCards);
    hide(quoteTabs);
    hideResultChrome();
    show(emptyState);
    if (errorBox) {
      errorBox.textContent = `견적 수집 실패: ${e.message}. 다시 시도해주세요.`;
      show(errorBox);
    }
  }
}

// ---------- 금액대로 찾기 · 카드/리스트 보기 ----------
function parseManwonInput(raw) {
  const n = Number(String(raw || "").replace(/[^\d]/g, ""));
  return Number.isFinite(n) ? n : 0;
}

function manwonToWon(man) {
  return parseManwonInput(man) * 10000;
}

function wonToManwon(won) {
  return Math.round((Number(won) || 0) / 10000);
}

function updateManwonPreview() {
  [
    ["#priceSearchMin", "#priceSearchMinWon"],
    ["#priceSearchMax", "#priceSearchMaxWon"],
  ].forEach(([inputSel, previewSel]) => {
    const preview = $(previewSel);
    if (!preview) return;
    const man = parseManwonInput($(inputSel)?.value);
    preview.textContent = man ? `= ${(man * 10000).toLocaleString("ko-KR")}원` : "";
  });
}

function fillManwonInputs() {
  if (!lastPriceQuery) {
    updateManwonPreview();
    return;
  }
  const minEl = $("#priceSearchMin");
  const maxEl = $("#priceSearchMax");
  if (minEl) minEl.value = String(wonToManwon(lastPriceQuery.min_price) || "");
  if (maxEl) maxEl.value = String(wonToManwon(lastPriceQuery.max_price) || "");
  updateManwonPreview();
}

function priceSetStatus(msg, ok = true) {
  const el = $("#priceSearchStatus");
  if (!el) return;
  el.textContent = msg || "";
  el.style.color = ok ? "var(--accent, #4caf50)" : "#e53935";
}

function quotePartName(q, category) {
  const row = (q.parts || []).find((p) => p.category === category);
  return row ? row.name : "";
}

function isPriceSearchResult(data = quoteData) {
  return data?.event_title === "금액대로 찾기";
}

function priceSearchMetaText() {
  if (!lastPriceQuery) return "";
  const matched = Number(quoteData?.matched_count || quoteData?.quotes?.length || 0);
  const shown = quoteData?.quotes?.length || 0;
  const lo = wonToManwon(lastPriceQuery.min_price);
  const hi = wonToManwon(lastPriceQuery.max_price);
  if (matched > shown) {
    return `${lo}만 원 ~ ${hi}만 원 · 총 ${matched.toLocaleString("ko-KR")}건 중 금액 낮은 순 ${shown}건`;
  }
  return `${lo}만 원 ~ ${hi}만 원 · ${shown}건`;
}

function resultMetaText() {
  const shown = quoteData?.quotes?.length || 0;
  if (currentCat === "price") return priceSearchMetaText();
  const title = quoteData?.event_title || quoteData?.series || "";
  return title ? `${title} · ${shown}건` : `${shown}건`;
}

function renderResultListBody(quotes) {
  const tbody = $("#resultListBody");
  if (!tbody) return;
  tbody.innerHTML = quotes
    .map((q, i) => {
      const cpu = quotePartName(q, "CPU") || "-";
      const vga = quotePartName(q, "그래픽카드") || "-";
      return `
      <tr class="${i === activeTab ? "active" : ""}" data-index="${i}">
        <td class="col-rank">${escapeHtml(q.tab_label || q.tier || `${i + 1}`)}</td>
        <td class="col-model">${escapeHtml(q.model)}</td>
        <td class="col-spec">${escapeHtml(cpu)}</td>
        <td class="col-spec">${escapeHtml(vga)}</td>
        <td class="col-price">${fmt(displayTotal(q))}</td>
      </tr>`;
    })
    .join("");
  tbody.querySelectorAll("tr").forEach((row) => {
    row.addEventListener("click", () => {
      activeTab = parseInt(row.dataset.index, 10);
      if (!quoteData?.quotes) return;
      renderTabs(quoteData.quotes);
      renderDetail(quoteData.quotes);
      applyResultView();
    });
  });
}

function setResultView(mode) {
  resultView = mode === "list" ? "list" : "card";
  applyResultView();
}

function applyResultView() {
  const quotes = quoteData?.quotes;
  const bar = $("#resultViewBar");
  const meta = $("#resultViewMeta");
  const toggle = $("#btnResultViewToggle");
  const cards = $("#summaryCards");
  const list = $("#resultListWrap");

  if (!quotes?.length) {
    hide(bar);
    hide(list);
    hide(cards);
    return;
  }

  if (currentStore !== "compuzone") {
    hide(bar);
    hide(list);
    renderSummaryCards(quotes);
    show(cards);
    show($("#quoteTabs"));
    return;
  }

  const isList = resultView === "list";
  if (meta) meta.textContent = resultMetaText();
  if (toggle) toggle.textContent = isList ? "🃏 카드로보기" : "📃 리스트로보기";
  show(bar);

  if (isList) {
    hide(cards);
    show(list);
    renderResultListBody(quotes);
  } else {
    show(cards);
    hide(list);
    renderSummaryCards(quotes);
  }
  show($("#quoteTabs"));
}

const PRICE_SCOPE_TEXT = {
  assembled: "추천조립 · 아이웍스 · 프리미엄 전체를 판매가 기준으로 검색합니다.",
  notebook: "컴퓨존 노트북 전체를 판매가 기준으로 검색합니다.",
};

function activatePriceSearch(targetType = "assembled") {
  priceTargetType = targetType;
  currentCat = "price";
  const scope = $("#priceSearchScope");
  if (scope) scope.textContent = PRICE_SCOPE_TEXT[targetType] || PRICE_SCOPE_TEXT.assembled;
  updateExtrasUI();

  hideCustomQuoteChrome();
  hide($("#error"));
  hide($("#loading"));
  hide($("#emptyState"));
  show($("#priceSearchBar"));
  fillManwonInputs();
  $("#priceSearchMin")?.focus();

  if (isPriceSearchResult() && quoteData?.quotes?.length) {
    applyResultView();
    priceSetStatus("");
  } else {
    hide($("#summaryCards"));
    hide($("#quoteTabs"));
    hideResultChrome();
    priceSetStatus("");
  }
  $("#quote")?.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function submitPriceSearch(opts = {}) {
  const keepView = Boolean(opts.keepView);
  const minMan = parseManwonInput($("#priceSearchMin")?.value);
  const maxMan = parseManwonInput($("#priceSearchMax")?.value);
  if (!minMan && !maxMan) {
    priceSetStatus("최저가와 최고가를 만원 단위로 입력해주세요. 예: 50 ~ 70", false);
    return;
  }
  if (!maxMan) {
    priceSetStatus("최고가를 만원 단위로 입력해주세요.", false);
    return;
  }
  if (maxMan < minMan) {
    priceSetStatus("최고가는 최저가보다 크거나 같아야 합니다.", false);
    return;
  }

  const minPrice = manwonToWon(minMan);
  const maxPrice = manwonToWon(maxMan);
  lastPriceQuery = { min_price: minPrice, max_price: maxPrice, type: priceTargetType };
  currentCat = "price";
  if (!keepView) resultView = "card";
  updateExtrasUI();
  show($("#priceSearchBar"));
  updateManwonPreview();

  const loading = $("#loading");
  const errorBox = $("#error");
  const emptyState = $("#emptyState");
  const summaryCards = $("#summaryCards");
  const quoteTabs = $("#quoteTabs");
  const loadingText = loading?.querySelector("p");
  const submitBtn = $("#priceSearchSubmit");

  priceSetStatus(
    priceTargetType === "notebook"
      ? "노트북을 검색하는 중… 컴퓨존 노트북 목록을 확인합니다."
      : "조립PC를 검색하는 중… 추천·아이웍스·프리미엄 목록을 확인합니다."
  );
  if (submitBtn) submitBtn.disabled = true;
  show(loading);
  if (loadingText) {
    if (priceTargetType === "notebook") loadingText.textContent = "금액대에 맞는 노트북을 검색하는 중…";
    else loadingText.textContent = "금액대에 맞는 조립PC를 검색하는 중…";
  }
  hide(errorBox);
  hide(emptyState);
  hide(summaryCards);
  hide(quoteTabs);
  hideResultChrome();

  const seq = beginQuoteRequest();
  try {
    const res = await fetch("/api/price-search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        min_price: minPrice,
        max_price: maxPrice,
        target_type: priceTargetType,
        monitor: includeMonitor ? 1 : 0,
        keyboard: includeKeyboard ? 1 : 0,
        ram32: includeRam32 ? 1 : 0,
        setup: includeSetup ? 1 : 0,
      }),
    });
    const data = await res.json().catch(() => ({}));
    const detail = Array.isArray(data.detail)
      ? data.detail.map((x) => x.msg || x).join(" ")
      : data.detail;
    if (isStaleQuoteRequest(seq)) return;
    if (!res.ok) throw new Error(detail || `HTTP error ${res.status}`);
    applyQuotePayload(data, { keepProduct: opts.keepProduct });
    const shown = data.quotes?.length || 0;
    const matched = Number(data.matched_count || shown);
    priceSetStatus(
      matched > shown
        ? `총 ${matched.toLocaleString("ko-KR")}건 중 상위 ${shown}건을 표시합니다.`
        : `${shown}건을 찾았습니다.`
    );
  } catch (e) {
    if (isStaleQuoteRequest(seq)) return;
    hide(loading);
    hide(summaryCards);
    hide(quoteTabs);
    hideResultChrome();
    show($("#priceSearchBar"));
    priceSetStatus(e.message, false);
    if (errorBox) {
      errorBox.textContent = `금액대 검색 실패: ${e.message}`;
      show(errorBox);
    }
  } finally {
    if (submitBtn) submitBtn.disabled = false;
    setLoadingMessage(LOADING_TEXT_COMPUZONE);
  }
}

$("#priceSearchSubmit")?.addEventListener("click", () => submitPriceSearch());
$("#btnResultViewToggle")?.addEventListener("click", () => {
  setResultView(resultView === "list" ? "card" : "list");
});
["#priceSearchMin", "#priceSearchMax"].forEach((sel) => {
  const el = $(sel);
  el?.addEventListener("input", updateManwonPreview);
  el?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      updateManwonPreview();
      submitPriceSearch();
    }
  });
});

// ---------- 🛠️ 용도별 맞춤자동견적 (컴퓨존 추천 부품 실시간 연동 · 최저/추천/최고 3종 동시 산출) ----------
function cqSetStatus(msg, ok = true) {
  const el = $("#cqStatus");
  if (!el) return;
  el.textContent = msg || "";
  el.style.color = ok ? "var(--accent, #4caf50)" : "#e53935";
}

async function ensureCustomOptions() {
  if (customBuilderMeta) return customBuilderMeta;
  const res = await fetch("/api/custom-quote/options");
  if (!res.ok) throw new Error(`맞춤견적 옵션 로드 실패 (${res.status})`);
  customBuilderMeta = await res.json();
  return customBuilderMeta;
}

/** 게임 · 해상도 · 작업 프로그램 목록을 펼치거나 접는다. 다시 그려도 이 상태를 유지한다. */
function setCustomDetailOpen(open) {
  customState.detailOpen = Boolean(open);
  const box = $("#cqDetailBox");
  const btn = $("#cqBtnToggleDetail");
  // 고를 세부 항목이 없는 용도(최저가사무용)는 빈 상자와 펼치기 버튼을 숨긴다
  const empty = ["#cqGameCol", "#cqAppCol"].every((sel) => $(sel)?.classList.contains("hidden"));
  if (box) box.classList.toggle("hidden", empty || !customState.detailOpen);
  if (btn) {
    btn.classList.toggle("hidden", empty);
    btn.setAttribute("aria-expanded", customState.detailOpen ? "true" : "false");
    btn.textContent = customState.detailOpen ? "🎯 세부 게임 · 작업 접기 ▴" : "🎯 세부 게임 · 작업 선택 ▾";
  }
}

/** 고정 메뉴에 가리지 않게 세부 선택 목록이 화면에 남도록 스크롤한다. */
function revealCustomDetail() {
  const box = $("#cqDetailBox");
  if (!box || box.classList.contains("hidden")) return;
  const navH = document.querySelector(".nav")?.getBoundingClientRect().height || 0;
  const r = box.getBoundingClientRect();
  if (r.top >= navH + 8 && r.bottom <= window.innerHeight - 8) return;
  const top = window.scrollY + r.top - navH - 8;
  window.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
}

/** 사무용 두 용도에서만 [그래픽 없음 · 8GB 고정 · 250GB 고정]을 보이고, 다른 용도로 바꾸면 그 선택을 자동으로 되돌린다.
 *  그래픽카드를 넣지 않는 용도(최저가사무용)는 의미 없는 NVIDIA · AMD 선택지를 숨긴다. (서버 limit_office_options 와 같은 규칙) */
function syncCustomOfficeOptions(preset) {
  const office = Boolean(preset?.office_opts);
  const noGpu = Boolean(preset?.no_gpu);
  const setVisible = (opt, on) => {
    opt.hidden = !on;
    opt.disabled = !on;
  };
  document.querySelectorAll("#customQuoteBar option[data-office-only]").forEach((opt) => setVisible(opt, office));
  document.querySelectorAll('#cqGpuVendor option[value="nvidia"], #cqGpuVendor option[value="amd"]').forEach((opt) => setVisible(opt, !noGpu));
  if (!office) {
    if (customState.gpu_vendor === "none") customState.gpu_vendor = "auto";
    if (customState.ram_gb === 8) customState.ram_gb = 0;
    if (customState.ssd_gb === 250) customState.ssd_gb = 0;
  }
  if (noGpu && ["nvidia", "amd"].includes(customState.gpu_vendor)) customState.gpu_vendor = "auto";
}

function renderCustomWizardUI() {
  if (!customBuilderMeta) return;
  const presets = customBuilderMeta.presets || [];
  const pGrid = $("#cqPresetGrid");
  if (pGrid) {
    pGrid.innerHTML = presets
      .map((p) => {
        const on = p.id === customState.usage;
        return `
        <button type="button" class="cq-preset-btn ${on ? "active" : ""}" data-usage="${escapeHtml(p.id)}" title="${escapeHtml(p.desc || "")}">
          <div class="cq-preset-title">${escapeHtml(p.label)}</div>
        </button>`;
      })
      .join("");
    pGrid.querySelectorAll(".cq-preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => selectCustomPreset(btn.dataset.usage, true));
    });
  }

  const curPreset = presets.find((p) => p.id === customState.usage) || presets[0];

  // 용도에 맞는 세부 항목만: 게임 용도면 게임 + 해상도 · 주사율, 사무 · 영상 · AI 면 그 용도 작업 프로그램만 (서버 USAGE_DETAIL)
  const showGames = curPreset?.show_games !== false;
  const allowedApps = Array.isArray(curPreset?.apps) ? curPreset.apps : (customBuilderMeta.apps || []).map((a) => a.id);
  const appList = (customBuilderMeta.apps || []).filter((a) => allowedApps.includes(a.id));
  // 숨긴 항목에 남은 선택은 지운다(다른 용도에서 고른 게임 · 프로그램이 이 견적에 섞이지 않게)
  if (!showGames) customState.games = [];
  customState.apps = customState.apps.filter((id) => allowedApps.includes(id));
  // 게이밍은 함께 쓰는 프로그램(원컴 방송 등)을 게임 칩 줄 끝에 넣고 오른쪽 칸을 없애 게임 칸을 가로 전체로 쓴다
  const appsInGameRow = showGames;
  $("#cqGameCol")?.classList.toggle("hidden", !showGames);
  // 해상도 · 주사율은 모든 용도에서 보이고(선호 옵션 줄 아래), 게임 프레임 부스트만 게이밍 용도에서 보인다
  $("#cqBoostWrap")?.classList.toggle("hidden", !showGames);
  $("#cqAppCol")?.classList.toggle("hidden", appsInGameRow || !appList.length);
  $("#cqDetailBox")?.classList.toggle("cq-detail-single", appsInGameRow || !showGames || !appList.length);
  const appLabel = $("#cqAppLabel");
  if (appLabel && !appsInGameRow) {
    appLabel.textContent = `💼 ${curPreset?.short || ""} 작업 프로그램 선택 (복수 선택 가능 · 고르지 않으면 용도 기본 사양)`;
  }

  const appChipHtml = (a) => {
    const on = customState.apps.includes(a.id);
    const cls = appsInGameRow ? " cq-chip-app" : "";
    const tip = appsInGameRow ? ' title="게임하면서 함께 쓰는 프로그램 — 방송용 코어 · 메모리 · 인코더(NVENC)를 반영합니다"' : "";
    return `<button type="button" class="cq-chip${cls} ${on ? "on" : ""}" data-aid="${escapeHtml(a.id)}"${tip}>${appsInGameRow ? "🎙️ " : ""}${escapeHtml(a.label)}</button>`;
  };
  const toggleApp = (aid) => {
    const idx = customState.apps.indexOf(aid);
    if (idx >= 0) customState.apps.splice(idx, 1);
    else customState.apps.push(aid);
    customState.overrides = {};
    renderCustomWizardUI();
    scheduleCustomRebuild();
  };

  const gBox = $("#cqGameChips");
  if (gBox) {
    gBox.innerHTML = (customBuilderMeta.games || [])
      .map((g) => {
        const on = customState.games.includes(g.id);
        return `<button type="button" class="cq-chip ${on ? "on" : ""}" data-gid="${escapeHtml(g.id)}">${escapeHtml(g.label)}${g.fg ? ' <small>FG</small>' : ""}</button>`;
      })
      .join("") + (appsInGameRow ? appList.map(appChipHtml).join("") : "");
    gBox.querySelectorAll(".cq-chip[data-aid]").forEach((chip) => chip.addEventListener("click", () => toggleApp(chip.dataset.aid)));
    gBox.querySelectorAll(".cq-chip[data-gid]").forEach((chip) => {
      chip.addEventListener("click", () => {
        const gid = chip.dataset.gid;
        const idx = customState.games.indexOf(gid);
        if (idx >= 0) customState.games.splice(idx, 1);
        else customState.games.push(gid);
        customState.overrides = {};
        renderCustomWizardUI();
        scheduleCustomRebuild();
      });
    });
  }

  const aBox = $("#cqAppChips");
  if (aBox) {
    aBox.innerHTML = appsInGameRow ? "" : appList.map(appChipHtml).join("");
    aBox.querySelectorAll(".cq-chip").forEach((chip) => chip.addEventListener("click", () => toggleApp(chip.dataset.aid)));
  }

  syncCustomOfficeOptions(curPreset);
  if ($("#cqResolution")) $("#cqResolution").value = customState.resolution || "FHD";
  if ($("#cqTargetFps")) $("#cqTargetFps").value = String(customState.target_fps || 144);
  if ($("#cqBoost")) $("#cqBoost").checked = Boolean(customState.boost);
  if ($("#cqCpuVendor")) $("#cqCpuVendor").value = customState.cpu_vendor || "auto";
  if ($("#cqGpuVendor")) $("#cqGpuVendor").value = customState.gpu_vendor || "auto";
  if ($("#cqRamGb")) $("#cqRamGb").value = String(customState.ram_gb || 0);
  if ($("#cqMemType")) $("#cqMemType").value = customState.mem_type || "auto";
  if ($("#cqSsdGb")) $("#cqSsdGb").value = String(customState.ssd_gb || 0);
  if ($("#cqColor")) $("#cqColor").value = customState.color || "auto";
  if ($("#cqBudgetManwon")) {
    $("#cqBudgetManwon").value = customState.budget_manwon ? String(customState.budget_manwon) : "";
  }
  setCustomDetailOpen(customState.detailOpen);
}

function selectCustomPreset(usageId, autoSubmit = false) {
  if (!customBuilderMeta) return;
  const preset = (customBuilderMeta.presets || []).find((p) => p.id === usageId);
  if (!preset) return;
  customState.usage = preset.id;
  customState.resolution = preset.default_res || "FHD";
  customState.target_fps = preset.default_fps || 144;
  customState.games = []; // 용도를 바꾸면 게임 · 작업 프로그램 선택을 비운다(미리 골라 두지 않음)
  customState.apps = [];
  customState.overrides = {};
  customState.detailOpen = true;
  renderCustomWizardUI();
  revealCustomDetail();
  if (autoSubmit) {
    submitCustomQuote();
  }
}

function syncCustomStateFromControls() {
  customState.resolution = $("#cqResolution")?.value || customState.resolution || "FHD";
  customState.target_fps = parseInt($("#cqTargetFps")?.value || "144", 10) || 144;
  customState.boost = Boolean($("#cqBoost")?.checked);
  customState.cpu_vendor = $("#cqCpuVendor")?.value || "auto";
  customState.gpu_vendor = $("#cqGpuVendor")?.value || "auto";
  customState.ram_gb = parseInt($("#cqRamGb")?.value || "0", 10) || 0;
  customState.ssd_gb = parseInt($("#cqSsdGb")?.value || "0", 10) || 0;
  customState.color = $("#cqColor")?.value || "auto";
  customState.mem_type = $("#cqMemType")?.value || "auto";
  customState.budget_manwon = parseManwonInput($("#cqBudgetManwon")?.value);
}

function renderCustomCompareTable(quotes) {
  const wrap = $("#customCompareWrap");
  if (!wrap) return;
  if (currentCat !== "custom" || !quotes?.length || !quoteData?.custom_meta) {
    hide(wrap);
    wrap.innerHTML = "";
    renderCustomSwapPanel(null);
    return;
  }
  const cmeta = quoteData.custom_meta;
  const compareCats = ["CPU", "쿨러/특수냉각", "메인보드", "메모리", "그래픽카드", "SSD", "케이스", "파워"];
  const pct = activeMarginPercent();

  const headerCols = quotes
    .map(
      (q, i) => `
      <th class="cq-cmp-col ${i === activeTab ? "is-active" : ""}" data-idx="${i}">
        <span class="tier-badge ${badgeClass(q.tier_key)}">${escapeHtml(q.tab_label || q.tier)}</span>
        <div class="cq-cmp-price">${fmt(displayTotal(q))}</div>
        <div class="cq-cmp-diff">${escapeHtml(cmeta.tiers?.[i]?.diff_line || "")}</div>
        <button type="button" class="btn btn-sm cq-swap-open ${customState.swapTier === q.tier_key ? "is-open" : ""}" data-swap-idx="${i}" title="이 견적을 기준으로 부품을 다른 컴퓨존 추천 부품으로 바꾸고 총액 · 호환성을 다시 취합합니다">🛠️ 이 견적 선택 · 부품 교체</button>
      </th>`
    )
    .join("");

  const bodyRows = compareCats
    .map((cat) => {
      const cells = quotes
        .map((q, i) => {
          const p = (q.parts || []).find((x) => x.category === cat);
          if (!p) {
            return `<td class="${i === activeTab ? "is-active" : ""}" data-idx="${i}"><span class="cq-cmp-none">${cat === "그래픽카드" ? "내장그래픽 사용" : (cat === "쿨러/특수냉각" ? "CPU 기본 쿨러" : "-")}</span></td>`;
          }
          const shownAmt = displayAmount(markedUpAmount(p.unit_price, pct)) * (p.qty || 1);
          const qtyTag = p.qty > 1 ? ` <strong>×${p.qty}개</strong>` : "";
          const reason = cmeta.tiers?.[i]?.part_reasons?.[cat] || "";
          return `
            <td class="${i === activeTab ? "is-active" : ""}" data-idx="${i}">
              <div class="cq-cmp-part">${escapeHtml(p.name)}${qtyTag}</div>
              <div class="cq-cmp-meta">${showUnitPrices ? fmt(shownAmt) : ""}${reason ? ` · ${escapeHtml(reason)}` : ""}</div>
            </td>`;
        })
        .join("");
      return `<tr><th>${escapeHtml(cat)}</th>${cells}</tr>`;
    })
    .join("");

  const powerCells = quotes
    .map((_, i) => {
      const ps = cmeta.tiers?.[i]?.power_summary;
      if (!ps) return `<td class="${i === activeTab ? "is-active" : ""}" data-idx="${i}">-</td>`;
      return `<td class="${i === activeTab ? "is-active" : ""}" data-idx="${i}">실소비 약 ${ps.sustained_w}W · 피크 ${ps.peak_w}W (권장 ${ps.need_w}W+)</td>`;
    })
    .join("");

  const fpsCells = quotes
    .map((_, i) => {
      const fps = cmeta.tiers?.[i]?.fps_estimates || [];
      if (!fps.length) return `<td class="${i === activeTab ? "is-active" : ""}" data-idx="${i}">사무 · 작업 최적화</td>`;
      return `<td class="${i === activeTab ? "is-active" : ""}" data-idx="${i}">${fps
        .slice(0, 3)
        .map((f) => `<span class="cq-cmp-fps-chip">${escapeHtml(f.label)}: <b>${escapeHtml(f.range)}</b></span>`)
        .join(" ")}</td>`;
    })
    .join("");

  wrap.innerHTML = `
    <div class="cq-cmp-header">
      <div>
        <strong>📊 최저가 · 추천가 · 최고가 3종 한눈에 비교표</strong>
        <span class="cq-cmp-sub">열을 클릭하면 아래 상세 견적서가 해당 등급으로 전환됩니다 · 컴퓨존 추천 부품 기준 (${escapeHtml(cmeta.synced_at || "")})</span>
      </div>
    </div>
    <div class="cq-cmp-table-wrap">
      <table class="cq-cmp-table">
        <thead>
          <tr>
            <th style="width:110px;">부품 구분</th>
            ${headerCols}
          </tr>
        </thead>
        <tbody>
          ${bodyRows}
          <tr><th>전력 밸런스</th>${powerCells}</tr>
          <tr><th>예상 프레임</th>${fpsCells}</tr>
        </tbody>
      </table>
    </div>`;
  show(wrap);

  wrap.querySelectorAll("[data-idx]").forEach((el) => {
    el.addEventListener("click", () => {
      activeTab = parseInt(el.dataset.idx, 10) || 0;
      renderTabs(quotes);
      renderDetail(quotes);
      applyResultView();
    });
  });
  wrap.querySelectorAll(".cq-swap-open").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const idx = parseInt(btn.dataset.swapIdx, 10) || 0;
      customState.swapTier = quotes[idx]?.tier_key || "";
      activeTab = idx;
      renderTabs(quotes);
      renderDetail(quotes);
      applyResultView();
      $("#customSwapPanel")?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  });
  renderCustomSwapPanel(quotes);
}

const CUSTOM_SWAP_CATS = ["CPU", "쿨러/특수냉각", "메인보드", "메모리", "그래픽카드", "SSD", "케이스", "파워"];

/** 등급 하나의 부품을 바꾸고 3종을 다시 취합한다. 소켓 · 메모리 규격은 서버가 자동으로 맞춘다. */
function applyCustomOverride(tierKey, cat, pno) {
  if (!tierKey || !cat || !pno) return;
  if (!customState.overrides[tierKey]) customState.overrides[tierKey] = {};
  customState.overrides[tierKey][cat] = pno;
  // CPU를 바꾸면 소켓이 달라질 수 있으므로 메인보드/메모리 수동 고정은 해제하여 자동 호환 매칭되도록 한다
  if (cat === "CPU") {
    delete customState.overrides[tierKey]["메인보드"];
    delete customState.overrides[tierKey]["메모리"];
  } else if (cat === "메인보드") {
    delete customState.overrides[tierKey]["메모리"];
  }
  submitCustomQuote({ keepTab: true });
}

/** 교체 후보가 지금 CPU 제조사(amd | intel) 플랫폼 것인지. CPU · 메인보드 · 메모리(AMD 전용)만 가리고 나머지는 공용이다 */
function isSameCpuPlatform(cat, cand, vendor) {
  const m = cand.meta || {};
  if (!vendor) return true;
  if (cat === "CPU") return m.vendor === vendor;
  if (cat === "메인보드") return (String(m.socket || "").startsWith("AM") ? "amd" : "intel") === vendor;
  if (cat === "메모리") return vendor === "amd" || !m.amd_only;
  return true;
}

function renderCustomSwapPanel(quotes) {
  const panel = $("#customSwapPanel");
  if (!panel) return;
  const cmeta = quoteData?.custom_meta;
  const idx = (quotes || []).findIndex((q) => q.tier_key === customState.swapTier);
  if (currentCat !== "custom" || !cmeta || idx < 0) {
    hide(panel);
    panel.innerHTML = "";
    return;
  }
  const q = quotes[idx];
  const tierMeta = cmeta.tiers?.[idx] || {};
  const pct = activeMarginPercent();
  const shownPrice = (won) => displayAmount(markedUpAmount(won, pct));
  const shownNow = displayTotal(q);
  const baseTotal = q.total - ((tierMeta.body_total || 0) - (tierMeta.base_body_total || 0));
  const shownBase = displayTotal({ ...q, total: baseTotal });
  const diff = shownNow - shownBase;
  const signed = (n) => (n > 0 ? `+${fmt(n)}` : n < 0 ? `-${fmt(-n)}` : "±0원");
  const changed = new Map((tierMeta.changed_parts || []).map((c) => [c.category, c.auto]));
  const onlyOk = customState.swapCompatOnly;
  // AMD 구성이면 AMD, 인텔 구성이면 인텔 부품만 후보로 보인다(제조사는 위 'CPU 선호'에서 바꾼다)
  const cpuPno = Number(tierMeta.selected_pnos?.CPU || 0);
  const cpuVendor = (cmeta.part_candidates?.CPU || []).find((c) => Number(c.pno) === cpuPno)?.meta?.vendor || "";
  const vendorLabel = cpuVendor === "amd" ? "AMD" : cpuVendor === "intel" ? "인텔" : "";

  // 왼쪽 = 원래 견적(교체 전 부품 + 교체 선택), 오른쪽 = 재취합 견적(지금 구성). 바뀐 행은 강조한다.
  const baseParts = new Map((tierMeta.base_parts || []).map((b) => [b.category, b]));
  const noneLabel = (cat) => `<span class="cq-cmp-none">${cat === "그래픽카드" ? "내장그래픽 사용" : "CPU 기본 쿨러"}</span>`;
  let baseSum = 0;
  let nowSum = 0;
  const rows = CUSTOM_SWAP_CATS.map((cat) => {
    const cur = (q.parts || []).find((p) => p.category === cat);
    const base = baseParts.get(cat);
    const curPno = Number(tierMeta.selected_pnos?.[cat] || 0);
    const compat = tierMeta.part_compat?.[cat] || {};
    const curUnit = cur ? shownPrice(cur.unit_price) : 0;
    const curAmt = cur ? curUnit * (cur.qty || 1) : 0;
    const baseAmt = base && base.pno ? shownPrice(base.unit_price) * (base.qty || 1) : 0;
    baseSum += baseAmt;
    nowSum += curAmt;
    const cands = [...(cmeta.part_candidates?.[cat] || [])].sort((a, b) => a.price - b.price);
    const opts = cands
      .filter((c) => Number(c.pno) === curPno || isSameCpuPlatform(cat, c, cpuVendor))
      .filter((c) => !onlyOk || Number(c.pno) === curPno || (compat[String(c.pno)] || [true])[0])
      .map((c) => {
        const [ok, note] = compat[String(c.pno)] || [true, ""];
        const isCur = Number(c.pno) === curPno;
        const delta = shownPrice(c.price) - curUnit;
        const tail = isCur ? "현재" : signed(delta);
        return `<option value="${c.pno}"${isCur ? " selected" : ""} title="${escapeHtml(note)}">${ok ? "✅" : "⛔"} ${escapeHtml(c.name)} · ${fmt(shownPrice(c.price))} (${tail})</option>`;
      })
      .join("");
    const placeholder = curPno
      ? ""
      : `<option value="" selected>${cat === "그래픽카드" ? "내장그래픽 사용 (그래픽카드 없음)" : "CPU 기본 쿨러 사용"}</option>`;
    const curNote = curPno ? (compat[String(curPno)] || [true, ""])[1] : "";
    const isChanged = changed.has(cat);
    const badge = isChanged
      ? `<span class="cq-swap-badge ${changed.get(cat) ? "is-auto" : ""}">${changed.get(cat) ? "자동 연동" : "변경됨"}</span>`
      : "";
    const qtyTag = (n) => (n > 1 ? ` <strong>×${n}</strong>` : "");
    const baseName = base && base.pno ? escapeHtml(base.name) + qtyTag(base.qty) : noneLabel(cat);
    const curName = cur ? escapeHtml(cur.name) + qtyTag(cur.qty) : noneLabel(cat);
    const rowDiff = curAmt - baseAmt;
    return `
      <tr class="${isChanged ? "is-changed" : ""}">
        <th>${escapeHtml(cat)}</th>
        <td class="cq-swap-base">
          <div class="cq-swap-cur">${baseName}</div>
          <select class="cq-swap-select" data-cat="${escapeHtml(cat)}" title="교체할 부품을 고르면 오른쪽 재취합 견적에 바로 반영됩니다">${placeholder}${opts}</select>
        </td>
        <td class="cq-swap-price cq-swap-base-price">${baseAmt ? fmt(baseAmt) : "-"}</td>
        <td class="cq-swap-arrow">${isChanged ? "▶" : ""}</td>
        <td class="cq-swap-now-cell">
          <div class="cq-swap-cur">${curName} ${badge}</div>
          ${curNote ? `<div class="cq-swap-note">${escapeHtml(curNote)}</div>` : ""}
        </td>
        <td class="cq-swap-price cq-swap-now-price">${curAmt ? fmt(curAmt) : "-"}${isChanged && rowDiff ? `<div class="cq-swap-rowdiff ${rowDiff > 0 ? "is-up" : "is-down"}">${signed(rowDiff)}</div>` : ""}</td>
      </tr>`;
  }).join("");
  // 맨 아래는 위 '원래 견적 → 재취합 견적' 줄과 같은 견적 총액으로 맞춘다:
  // 부품 8종 + 조립비 · 기타(조립비 · 추가 품목 · 할인 · 만원 올림 차이) = 견적 총액
  const baseOther = shownBase - baseSum;
  const nowOther = shownNow - nowSum;
  const signCls = (n) => (n > 0 ? "is-up" : n < 0 ? "is-down" : "");
  const sumRow = `
      <tr class="cq-swap-subrow">
        <th>부품 8종</th>
        <td class="cq-swap-base">원래 부품 합계</td>
        <td class="cq-swap-price cq-swap-base-price">${fmt(baseSum)}</td>
        <td class="cq-swap-arrow"></td>
        <td class="cq-swap-now-cell">재취합 부품 합계 <span class="cq-swap-diff ${signCls(nowSum - baseSum)}">(${signed(nowSum - baseSum)})</span></td>
        <td class="cq-swap-price cq-swap-now-price">${fmt(nowSum)}</td>
      </tr>
      <tr class="cq-swap-subrow" title="조립비 · 추가 품목(모니터 등) · 번들 할인 · 만원 단위 올림으로 생기는 차이">
        <th>조립비 · 기타</th>
        <td class="cq-swap-base">조립비 · 추가 품목 · 할인 · 만원 올림</td>
        <td class="cq-swap-price cq-swap-base-price">${signed(baseOther).replace("±0원", "0")}</td>
        <td class="cq-swap-arrow"></td>
        <td class="cq-swap-now-cell">조립비 · 추가 품목 · 할인 · 만원 올림</td>
        <td class="cq-swap-price cq-swap-now-price">${signed(nowOther).replace("±0원", "0")}</td>
      </tr>
      <tr class="cq-swap-sumrow">
        <th>견적 총액</th>
        <td class="cq-swap-base">원래 견적</td>
        <td class="cq-swap-price cq-swap-base-price">${fmt(shownBase)}</td>
        <td class="cq-swap-arrow">▶</td>
        <td class="cq-swap-now-cell">재취합 견적 <span class="cq-swap-diff ${signCls(diff)}">(${signed(diff)})</span></td>
        <td class="cq-swap-price cq-swap-now-price">${fmt(shownNow)}</td>
      </tr>`;

  const issues = (tierMeta.compat_issues || []).map((t) => `<li>${escapeHtml(t)}</li>`).join("");
  const notes = (tierMeta.auto_adjust_notes || []).map((t) => `<li>${escapeHtml(t)}</li>`).join("");
  const hasOverrides = Object.keys(customState.overrides[q.tier_key] || {}).length > 0;

  panel.innerHTML = `
    <div class="cq-swap-head">
      <div>
        <strong>🛠️ 부품 교체 및 재취합 — <span class="tier-badge ${badgeClass(q.tier_key)}">${escapeHtml(q.tab_label || q.tier)}</span></strong>
        <div class="cq-swap-sum">
          원래 견적 <b>${fmt(shownBase)}</b> → 재취합 견적 <b class="cq-swap-now">${fmt(shownNow)}</b>
          <span class="cq-swap-diff ${diff > 0 ? "is-up" : diff < 0 ? "is-down" : ""}">(${signed(diff)})</span>
          · 변경 부품 ${changed.size}개
        </div>
      </div>
      <div class="cq-swap-actions">
        <label class="cq-swap-filter"><input type="checkbox" id="cqSwapCompatOnly" ${onlyOk ? "checked" : ""} /> 호환 부품만 보기</label>
        <button type="button" class="btn btn-outline btn-sm" id="cqSwapReset" ${hasOverrides ? "" : "disabled"}>↺ 원래 견적으로</button>
        <button type="button" class="btn btn-outline btn-sm" id="cqSwapClose">✕ 닫기</button>
      </div>
    </div>
    ${issues ? `<ul class="cq-swap-issues">${issues}</ul>` : ""}
    ${notes ? `<ul class="cq-swap-autonotes">${notes}</ul>` : ""}
    <div class="cq-cmp-table-wrap">
      <table class="cq-cmp-table cq-swap-table">
        <!-- 고정 폭 표: 부품 칸 두 개(원래 · 재취합)가 남은 폭을 똑같이 나눠 가진다 -->
        <colgroup><col style="width:96px;" /><col /><col style="width:118px;" /><col style="width:26px;" /><col /><col style="width:118px;" /></colgroup>
        <thead>
          <tr class="cq-swap-sides"><th></th><th colspan="2" class="cq-swap-side-base">📄 원래 견적 — 부품을 골라 교체</th><th></th><th colspan="2" class="cq-swap-side-now">🛠️ 재취합 견적 (바뀐 구성)</th></tr>
          <tr><th>부품 구분</th><th class="cq-swap-side-base">원래 부품 · 교체할 부품 선택</th><th class="cq-swap-side-base">금액</th><th></th><th class="cq-swap-side-now">재취합 부품</th><th class="cq-swap-side-now">금액</th></tr>
        </thead>
        <tbody>${rows}${sumRow}</tbody>
      </table>
    </div>
    <p class="cq-swap-hint">${vendorLabel ? `<b>${vendorLabel} 구성</b>이라 CPU · 메인보드는 ${vendorLabel}용만 나옵니다(제조사를 바꾸려면 위 <b>CPU 선호</b>에서 선택). ` : ""}왼쪽 원래 견적에서 부품을 고르면 오른쪽 재취합 견적에 바로 반영됩니다(✅ 호환 · ⛔ 호환 불가, 괄호는 지금 부품 대비 차액). 바뀐 행은 파란색, ▶ 오른쪽 아래 숫자는 그 부품의 차액입니다. CPU · 메인보드를 바꾸면 소켓 · 메모리 규격, 그래픽카드를 바꾸면 파워 용량을 자동으로 맞춥니다. 아래 견적서 · 📥 엑셀 견적서 · 🧾 거래명세서에도 바뀐 구성이 그대로 들어갑니다.</p>`;
  show(panel);

  panel.querySelectorAll(".cq-swap-select").forEach((sel) => {
    sel.addEventListener("change", () => {
      applyCustomOverride(q.tier_key, sel.dataset.cat, parseInt(sel.value, 10) || 0);
    });
  });
  $("#cqSwapCompatOnly")?.addEventListener("change", (e) => {
    customState.swapCompatOnly = e.target.checked;
    renderCustomSwapPanel(quotes);
  });
  $("#cqSwapReset")?.addEventListener("click", () => {
    delete customState.overrides[q.tier_key];
    submitCustomQuote({ keepTab: true });
  });
  $("#cqSwapClose")?.addEventListener("click", () => {
    customState.swapTier = "";
    renderCustomCompareTable(quotes);
  });
}

async function activateCustomQuote() {
  currentCat = "custom";
  updateExtrasUI();
  hidePriceSearchBar();
  hideResultChrome();
  hide($("#error"));
  hide($("#emptyState"));
  show($("#customQuoteBar"));

  try {
    await ensureCustomOptions();
    renderCustomWizardUI();
  } catch (e) {
    cqSetStatus(e.message, false);
    return;
  }

  // 이미 맞춤자동견적 결과가 있으면 바로 표시하고, 없으면 즉시 첫 3종 견적을 산출한다
  if (quoteData?.engine === "custom_405_compuzone" && quoteData?.quotes?.length) {
    applyResultView();
    renderCustomCompareTable(quoteData.quotes);
  } else {
    await submitCustomQuote();
  }
  revealCustomDetail();
}

async function submitCustomQuote(opts = {}) {
  const keepTab = Boolean(opts.keepTab);
  const forceRefresh = Boolean(opts.forceRefresh);
  // 부품 교체로 다시 취합할 때(keepTab)는 화면을 위 세부 선택 칸으로 올리지 않고, 교체 창이 화면의 같은 자리에 있게 한다
  const swapPanel = $("#customSwapPanel");
  const anchorTop = keepTab && swapPanel && !swapPanel.classList.contains("hidden")
    ? swapPanel.getBoundingClientRect().top : null;
  syncCustomStateFromControls();
  currentCat = "custom";
  updateExtrasUI();
  show($("#customQuoteBar"));

  const payload = {
    usage: customState.usage,
    games: customState.games,
    apps: customState.apps,
    resolution: customState.resolution,
    target_fps: customState.target_fps,
    boost: customState.boost,
    budget_manwon: customState.budget_manwon,
    cpu_vendor: customState.cpu_vendor,
    gpu_vendor: customState.gpu_vendor,
    ram_gb: customState.ram_gb,
    ssd_gb: customState.ssd_gb,
    color: customState.color,
    mem_type: customState.mem_type,
    overrides: customState.overrides,
    monitor: includeMonitor ? 1 : 0,
    keyboard: includeKeyboard ? 1 : 0,
    setup: includeSetup ? 1 : 0,
    force_refresh: forceRefresh,
  };
  lastCustomQuery = JSON.parse(JSON.stringify(payload));

  const loading = $("#loading");
  const errorBox = $("#error");
  const emptyState = $("#emptyState");
  const summaryCards = $("#summaryCards");
  const quoteTabs = $("#quoteTabs");
  const submitBtn = $("#cqSubmitBtn");

  cqSetStatus("컴퓨존 추천 부품으로 [최저가 · 추천가 · 최고가] 3종 맞춤 견적을 구성하는 중…");
  if (submitBtn) submitBtn.disabled = true;
  // 위쪽 전체 로딩 칸을 켜면 용도 아래 세부 선택 목록이 화면 밖으로 밀려 사라진다.
  hide(loading);
  hide(errorBox);
  hide(emptyState);
  const keepVisibleResults = currentCat === "custom" && quoteData?.engine === "custom_405_compuzone";
  if (!keepVisibleResults) {
    hide(summaryCards);
    hide(quoteTabs);
    hide($("#customCompareWrap"));
    hide($("#customSwapPanel"));
    hideResultChrome();
  }

  const seq = beginQuoteRequest();
  try {
    const res = await fetch("/api/custom-quote/build", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (isStaleQuoteRequest(seq)) return;
    if (!res.ok) throw new Error(data.detail || `HTTP error ${res.status}`);
    applyQuotePayload(data, { keepTab });
    renderCustomCompareTable(data.quotes);
    if (anchorTop !== null && !swapPanel.classList.contains("hidden")) {
      window.scrollBy(0, swapPanel.getBoundingClientRect().top - anchorTop);  // 다시 그려 높이가 바뀌어도 제자리
    } else if (!keepTab) {
      revealCustomDetail();
    }
    const notes = data.custom_meta?.why_notes || [];
    cqSetStatus(
      `✔ 최저가 · 추천가 · 최고가 3종 견적 산출 완료${notes.length ? ` (${notes.join(" · ")})` : ""}`
    );
  } catch (e) {
    if (isStaleQuoteRequest(seq)) return;
    hide(loading);
    hide(summaryCards);
    hide(quoteTabs);
    hide($("#customCompareWrap"));
    hide($("#customSwapPanel"));
    cqSetStatus(e.message, false);
    if (errorBox) {
      errorBox.textContent = `맞춤자동견적 생성 실패: ${e.message}`;
      show(errorBox);
    }
  } finally {
    if (submitBtn) submitBtn.disabled = false;
    setLoadingMessage(LOADING_TEXT_COMPUZONE);
  }
}

// 게임 · 프로그램 칩과 예산은 여러 번 연달아 바꾸는 일이 많아, 마지막으로 바꾼 뒤 잠깐 기다렸다 한 번만 다시 뽑는다.
// (다른 선택 칸은 바꾸는 즉시 다시 뽑는다 — 그래서 [3종 견적 뽑기] 버튼은 없앴다)
let customRebuildTimer = null;
function scheduleCustomRebuild(delay = 700) {
  clearTimeout(customRebuildTimer);
  customRebuildTimer = setTimeout(() => submitCustomQuote({ keepTab: true }), delay);
}
$("#cqBtnForceRefresh")?.addEventListener("click", () => submitCustomQuote({ keepTab: true, forceRefresh: true }));
$("#cqBtnResetOverrides")?.addEventListener("click", () => {
  customState.overrides = {};
  submitCustomQuote({ keepTab: true });
});
$("#cqBtnToggleDetail")?.addEventListener("click", () => {
  setCustomDetailOpen(!customState.detailOpen);
  if (customState.detailOpen) revealCustomDetail();
});
["#cqResolution", "#cqTargetFps", "#cqBoost", "#cqCpuVendor", "#cqGpuVendor", "#cqRamGb", "#cqMemType", "#cqSsdGb", "#cqColor"].forEach((sel) => {
  $(sel)?.addEventListener("change", () => {
    customState.overrides = {};
    submitCustomQuote({ keepTab: true });
  });
});
$("#cqBudgetManwon")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    clearTimeout(customRebuildTimer);
    submitCustomQuote({ keepTab: true });
  }
});
$("#cqBudgetManwon")?.addEventListener("input", () => {
  customState.overrides = {};
  scheduleCustomRebuild(1200);  // 숫자를 다 칠 때까지 기다린다
});

document.addEventListener("DOMContentLoaded", () => {
  // [종료] 후 새로고침된 페이지: 견적을 불러오지 않고 서버 종료 · 창 닫기만 한다
  if (new URLSearchParams(window.location.search).get("shutdown") === "1") {
    finishShutdown();
    return;
  }
  initNetworkModal();
  updateExtrasUI();
  loadQuoteInfo();
  loadTrReportsList();
  loadQuoteExtras().finally(() => fetchQuotes("ai"));
});

const logicSection = document.getElementById("logic");
const navLogic = document.getElementById("navLogic");
const navQuote = document.getElementById("navQuote");

function setLogicOpen(open) {
  if (open) {
    show(logicSection);
    logicSection.setAttribute("aria-hidden", "false");
    navLogic?.classList.add("is-active");
  } else {
    hide(logicSection);
    logicSection.setAttribute("aria-hidden", "true");
    navLogic?.classList.remove("is-active");
  }
}

navLogic?.addEventListener("click", (e) => {
  e.preventDefault();
  const willOpen = logicSection.classList.contains("hidden");
  setLogicOpen(willOpen);
  if (willOpen) {
    navQuote?.classList.remove("is-active");
    logicSection.scrollIntoView({ behavior: "smooth", block: "start" });
  }
});

navQuote?.addEventListener("click", (e) => {
  e.preventDefault();
  setLogicOpen(false);
  navQuote.classList.add("is-active");
  document.getElementById("quote").scrollIntoView({ behavior: "smooth", block: "start" });
});

if (window.location.hash === "#logic") {
  setLogicOpen(true);
}

// ---------- 앱 종료 (백엔드 · 포트 · 캐시 · 브라우저) ----------
async function clearClientCaches() {
  try {
    sessionStorage.clear();
  } catch (_) {}
  try {
    localStorage.clear();
  } catch (_) {}
  try {
    if (typeof caches !== "undefined") {
      const keys = await caches.keys();
      await Promise.all(keys.map((k) => caches.delete(k)));
    }
  } catch (_) {}
}

function showShutdownDonePage() {
  document.body.innerHTML = `
    <div style="min-height:100vh;display:flex;align-items:center;justify-content:center;background:var(--bg);color:var(--text);font-family:'Noto Sans KR',sans-serif;padding:24px;text-align:center;">
      <div>
        <h1 style="font-size:1.6rem;margin-bottom:12px;">서버가 종료되었습니다</h1>
        <p style="color:var(--muted);margin-bottom:8px;">백엔드 종료 · 포트 정리 · 캐시 삭제를 완료했습니다.</p>
        <p style="color:var(--muted);">이 창이 자동으로 닫히지 않으면 직접 닫아 주세요.</p>
      </div>
    </div>`;
}

// 확인 팝업 없이 바로 종료
async function shutdownApp() {
  closeCalcWindow();
  closeMemoPopup();

  const buttons = [$("#btnShutdown"), $("#btnShutdownNav")].filter(Boolean);
  buttons.forEach((b) => {
    b.disabled = true;
    b.textContent = "종료 중…";
  });

  await clearClientCaches();

  // 브라우저 새로고침 → 새로 뜬 페이지가 finishShutdown() 으로 서버 종료 후 창을 닫는다
  window.location.replace("/?shutdown=1");
}

async function finishShutdown() {
  // 주소를 "/" 로 되돌려 둔다 (탭 복원 시 다시 종료되지 않도록)
  history.replaceState(null, "", "/");
  showShutdownDonePage();

  try {
    await fetch("/api/shutdown", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      keepalive: true,
    });
  } catch (_) {
    // 서버가 바로 내려가도 정상
  }

  // 앱 전용 창이면 닫히고, 일반 탭이면 안내 페이지가 남는다
  setTimeout(() => {
    try {
      window.open("", "_self");
      window.close();
    } catch (_) {}
    showShutdownDonePage();
  }, 400);
}

$("#btnShutdown")?.addEventListener("click", shutdownApp);
$("#btnShutdownNav")?.addEventListener("click", shutdownApp);

// ==========================================================================
// 🔄 업데이트 (Update)
// ==========================================================================
// 1) GitHub 확인 → 2) 업데이트 유무 팝업 · 승인 → 3) 갱신(필요하면 백업 후 맞추기) → 4) 재시작 안내 팝업
async function updateApp() {
  let info;
  showBusy("GitHub에서 업데이트 확인 중…");
  try {
    const res = await fetch("/api/update/check", { cache: "no-store" });
    info = await res.json();
  } catch (err) {
    info = { ok: false, message: "서버에 연결할 수 없습니다." };
  } finally {
    hideBusy();
  }
  if (!info.ok) {
    alert("업데이트 확인 실패\n\n" + info.message);
    return;
  }
  if (!info.behind && !info.needs_reset) {
    alert("현재 최신 버전입니다.\n받을 업데이트가 없습니다.");
    return;
  }

  const more = info.behind > info.commits.length ? `\n… 외 ${info.behind - info.commits.length}건` : "";
  const list = (rows, max = 10) => rows.slice(0, max).map((r) => "  · " + r).join("\n") + (rows.length > max ? `\n  … 외 ${rows.length - max}개` : "");
  let ask = info.behind
    ? `새 업데이트가 ${info.behind}건 있습니다.\n\n${info.commits.join("\n")}${more}`
    : "프로그램 내용은 같지만, 다음 업데이트를 받으려면 한 번 맞춰야 합니다.";
  if (info.needs_reset) {
    // 그대로는 받을 수 없는 상태: 무엇이 바뀌는지 보이고 승인받은 뒤 백업하고 맞춘다
    ask += `\n\n⚠️ ${info.reason}\n지금 상태를 백업한 뒤 프로그램 파일을 최신 버전으로 맞춥니다.\n거래처 · 견적서 등 업무 데이터는 그대로 둡니다.`;
    if (info.files.length) ask += `\n\n이 PC에서 고친 파일(최신 버전으로 바뀜):\n${list(info.files)}`;
    if (info.local_commits.length) ask += `\n\n이 PC에만 있는 커밋(백업에만 남음):\n${list(info.local_commits)}`;
    ask += "\n\n백업하고 업데이트할까요?";
  } else {
    if (info.dirty) ask += "\n\n※ 이 PC에서 고친 파일은 그대로 둡니다.";
    ask += "\n\n지금 업데이트할까요?";
  }
  if (!confirm(ask)) return;

  let result;
  showBusy("업데이트 다운로드 중…");
  try {
    const res = await fetch("/api/update/apply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force: info.needs_reset, head: info.head, target: info.target }),
    });
    result = await res.json();
  } catch (err) {
    result = { ok: false, message: "서버에 연결할 수 없습니다." };
  } finally {
    hideBusy();
  }
  if (!result.ok) {
    alert("업데이트 실패\n\n" + result.message);
    return;
  }

  const depsNote = result.deps_changed ? "\n필요한 구성요소(의존성)도 재시작할 때 자동으로 설치됩니다." : "";
  const backupNote = result.backup ? `\n이전 상태는 백업 브랜치 ${result.backup} 에 보관했습니다.` : "";
  if (!confirm(`업데이트가 완료되었습니다. (변경 파일 ${result.changed_files}개)\n변경 내용을 적용하려면 프로그램을 재시작해야 합니다.${depsNote}${backupNote}\n\n지금 재시작할까요?`)) {
    alert("다음에 프로그램을 재시작하면 업데이트가 적용됩니다.");
    return;
  }
  try {
    await fetch("/api/update/restart", { method: "POST" });
  } catch (_) {}
  reloadWhenServerBack();
}

// 업데이트 후 재시작된 서버가 응답하면 이 창을 새로고침 (START.bat은 새 창을 열지 않음)
function reloadWhenServerBack() {
  const startedAt = Date.now();
  let wentDown = false;
  showBusy("재시작 중… 서버 응답 대기");
  const timer = setInterval(async () => {
    let up = false;
    try {
      const r = await fetch("/api/server-info", { cache: "no-store" });
      up = r.ok;
    } catch (_) {
      up = false;
    }
    if (!up) wentDown = true;
    const elapsed = Date.now() - startedAt;
    const sec = Math.round(elapsed / 1000);
    setBusyText(wentDown ? `재시작 중… 구성요소 확인 후 서버 대기 (${sec}초)` : `재시작 준비 중… (${sec}초)`);
    // 기존 서버가 내려간 뒤 다시 올라왔거나, 3분이 지나면 새로고침
    if ((wentDown && up) || elapsed > 180000) {
      clearInterval(timer);
      window.location.reload();
    }
  }, 1500);
}

$("#btnUpdateApp")?.addEventListener("click", updateApp);

// ==========================================================================
// 📋 컴퓨터 작업내역서 (Task Report) 프론트엔드 컨트롤러
// ==========================================================================
let trReportsList = [];

const trModal = $("#taskReportModal");
const trTabListBtn = $("#trTabListBtn");

// 서명 캔버스 초기화
const signCanvasCust = $("#trSignCanvasCust");
const signCanvasTech = $("#trSignCanvasTech");

function initSignCanvas(canvas) {
  if (!canvas || canvas._signInit) return; // 창을 열 때마다 불리므로 이벤트가 겹쳐 달리지 않게
  canvas._signInit = true;
  const ctx = canvas.getContext("2d");
  ctx.strokeStyle = "#0f172a";
  ctx.lineWidth = 2;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";

  let isDrawing = false;
  let lastX = 0, lastY = 0;

  /** 캔버스 내부 픽셀 크기를 화면에 보이는 크기에 맞춘다. 안 맞으면 서명이 칸의 위쪽 일부에만 그려진다.
   *  크기를 바꾸면 캔버스가 지워지므로 그려 둔 서명은 옮겨 그린다. */
  function syncSize() {
    const rect = canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.round(rect.width * dpr), h = Math.round(rect.height * dpr);
    if (!w || !h || (canvas.width === w && canvas.height === h)) return;
    const old = document.createElement("canvas");
    old.width = canvas.width; old.height = canvas.height;
    old.getContext("2d").drawImage(canvas, 0, 0);
    canvas.width = w; canvas.height = h;
    ctx.drawImage(old, 0, 0, w, h);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.strokeStyle = "#0f172a";
    ctx.lineWidth = 2;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
  }

  function getPos(e) {
    const rect = canvas.getBoundingClientRect();
    const clientX = e.touches ? e.touches[0].clientX : e.clientX;
    const clientY = e.touches ? e.touches[0].clientY : e.clientY;
    return [clientX - rect.left, clientY - rect.top];
  }

  canvas._syncSize = syncSize;
  canvas._hasInk = false;

  function startDraw(e) {
    syncSize();
    isDrawing = true;
    canvas._hasInk = true;
    [lastX, lastY] = getPos(e);
    if (e.type === "touchstart") e.preventDefault();
  }

  function draw(e) {
    if (!isDrawing) return;
    const [x, y] = getPos(e);
    ctx.beginPath();
    ctx.moveTo(lastX, lastY);
    ctx.lineTo(x, y);
    ctx.stroke();
    [lastX, lastY] = [x, y];
    if (e.type === "touchmove") e.preventDefault();
  }

  function stopDraw() {
    isDrawing = false;
  }

  canvas.addEventListener("mousedown", startDraw);
  canvas.addEventListener("mousemove", draw);
  canvas.addEventListener("mouseup", stopDraw);
  canvas.addEventListener("mouseleave", stopDraw);

  canvas.addEventListener("touchstart", startDraw, { passive: false });
  canvas.addEventListener("touchmove", draw, { passive: false });
  canvas.addEventListener("touchend", stopDraw);
}

function clearSignCanvas(type) {
  const canvas = type === "cust" ? signCanvasCust : signCanvasTech;
  if (canvas) {
    const ctx = canvas.getContext("2d");
    ctx.save();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.restore();
    canvas._hasInk = false;
  }
}

/** 그린 서명을 PNG data URL 로 돌려준다. 아무것도 안 그렸으면 "". */
function getSignImage(canvas) {
  return canvas && canvas._hasInk ? canvas.toDataURL("image/png") : "";
}

/** 저장해 둔 서명 그림을 캔버스에 다시 그린다(창이 숨어 있어도 다음 그리기 때 크기를 맞추며 옮겨 그려진다). */
function loadSignImage(canvas, dataUrl) {
  if (!canvas || !dataUrl) return;
  const img = new Image();
  img.onload = () => {
    canvas._syncSize?.();
    const ctx = canvas.getContext("2d");
    ctx.save();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    ctx.restore();
    canvas._hasInk = true;
  };
  img.src = dataUrl;
}

// 작업 행 렌더링 & 계산 (새 내역서는 기본 5행, 삭제 ✕ 는 맨 끝 조작 열이고 1행까지 줄일 수 있다)
const TR_DEFAULT_TASK_ROWS = 5; // 서버 task_report.DEFAULT_TASK_ROWS 와 같게

/** minRows 보다 적으면 빈 행으로 채운다(새 내역서 5행, 저장한 내역서는 저장할 때의 행 수) */
function renderTrTaskRows(tasks = [], minRows = 1) {
  const tbody = $("#trTasksTbody");
  if (!tbody) return;
  tbody.innerHTML = "";

  const items = tasks.map((t) => ({ ...t }));
  while (items.length < Math.max(1, minRows)) {
    items.push({ no: "", description: "", parts: "", cost: 0 });
  }

  items.forEach((task, idx) => {
    const tr = document.createElement("tr");
    tr.className = "tr-task-row";
    tr.innerHTML = `
      <td style="text-align:center;"><input type="text" class="tr-inp tr-task-no" style="text-align:center;" value="${escapeHtml(String(task.no ?? ''))}" maxlength="4" /></td>
      <td><input type="text" class="tr-inp tr-task-desc" value="${escapeHtml(task.description || '')}" placeholder="작업 내용" /></td>
      <td><input type="text" class="tr-inp tr-task-parts" value="${escapeHtml(task.parts || '')}" placeholder="부품 / 자재" /></td>
      <td class="tr-col-cost"><input type="text" inputmode="numeric" class="tr-inp tr-task-cost" style="text-align:right;" value="${task.cost ? Number(task.cost).toLocaleString("ko-KR") : ''}" placeholder="0" oninput="formatTrCostInput(this)" /></td>
      <td class="tr-col-act no-print"><button type="button" class="tr-task-del-btn" title="이 행 삭제" onclick="deleteTrTaskRow(${idx})"${items.length <= 1 ? " disabled" : ""}>삭제</button></td>
    `;
    tbody.appendChild(tr);
  });

  calcTrTotal();
}

function addTrTaskRow() {
  const currentTasks = getTrTasksFromForm({ keepEmpty: true });
  currentTasks.push({ no: "", description: "", parts: "", cost: 0 });
  renderTrTaskRows(currentTasks);
}

// ---- 작업 내용 칸: 한 행 끝까지 쓰면 다음 행으로 넘어가 이어 쓴다 ----
// 다음 행이 없으면 행을 새로 만들되, 저절로 늘리는 건 기본 5행에서 2행까지(최대 7행).
// 이어 쓴 행의 번호는 비워 두고, 번호는 사용자가 직접 적는다.
const TR_AUTO_ROW_LIMIT = 2;
let trWrapCanvas = null;

/** 입력칸 글자 폭(px). 칸 너비와 비교해 넘치는지 본다. */
function trTextWidth(inp, text) {
  trWrapCanvas = trWrapCanvas || document.createElement("canvas");
  const ctx = trWrapCanvas.getContext("2d");
  ctx.font = getComputedStyle(inp).font;
  return ctx.measureText(text).width;
}

function trInnerWidth(inp) {
  const cs = getComputedStyle(inp);
  return inp.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight) - 2;
}

/** 칸에 들어가는 앞부분 길이. 넘치는 곳 앞의 띄어쓰기에서 끊고, 띄어쓰기가 없으면 글자 단위로 끊는다. */
function trFitLength(inp, text) {
  const max = trInnerWidth(inp);
  let n = 0;
  while (n < text.length && trTextWidth(inp, text.slice(0, n + 1)) <= max) n++;
  if (n >= text.length) return n;
  const sp = text.lastIndexOf(" ", n);
  return sp > 0 ? sp + 1 : Math.max(n, 1);
}

/** 다음 행의 작업 내용 칸. 없으면(한도 안에서) 행을 하나 만든다. */
function trNextDescInput(inp) {
  const row = inp.closest("tr");
  let next = row?.nextElementSibling?.querySelector(".tr-task-desc");
  if (next) return next;
  const rows = [...document.querySelectorAll("#trTasksTbody tr")];
  if (rows.length >= TR_DEFAULT_TASK_ROWS + TR_AUTO_ROW_LIMIT) return null;
  const idx = rows.indexOf(row);
  addTrTaskRow(); // 다시 그리므로 같은 위치의 칸을 새로 찾는다
  const newRows = document.querySelectorAll("#trTasksTbody tr");
  return newRows[idx + 1]?.querySelector(".tr-task-desc") || null;
}

/** 넘친 글자를 다음 행 앞에 붙이고 커서를 그 뒤로 옮긴다. 다음 행도 넘치면 이어서 넘긴다. */
function trWrapDesc(inp) {
  const text = inp.value;
  if (!text || trTextWidth(inp, text) <= trInnerWidth(inp)) return;
  if (inp.selectionStart !== text.length) return; // 가운데를 고치는 중이면 건드리지 않는다
  const cut = trFitLength(inp, text);
  const head = text.slice(0, cut).replace(/\s+$/, "");
  const tail = text.slice(cut).replace(/^\s+/, "");
  inp.value = head; // 행을 새로 만들 때 이 값이 보존되도록 먼저 줄인다
  const next = trNextDescInput(inp);
  if (!next) { inp.value = text; return; } // 더 만들 수 없으면 그대로 둔다(칸 안에서 옆으로 밀림)
  const rest = next.value;
  next.value = tail + rest;
  next.focus();
  next.setSelectionRange(tail.length, tail.length);
  if (rest) trWrapDesc(next);
}

const trTasksTbody = $("#trTasksTbody");
trTasksTbody?.addEventListener("input", (e) => {
  if (!e.target.classList?.contains("tr-task-desc") || e.isComposing) return;
  trWrapDesc(e.target);
});
// 한글은 글자가 완성될 때(compositionend) 확인한다
trTasksTbody?.addEventListener("compositionend", (e) => {
  if (!e.target.classList?.contains("tr-task-desc")) return;
  const inp = e.target;
  setTimeout(() => trWrapDesc(inp), 0);
});
// 비어 있는 작업 내용 칸 맨 앞에서 Backspace 를 누르면 위 행 끝으로 돌아간다
trTasksTbody?.addEventListener("keydown", (e) => {
  const inp = e.target;
  if (e.key !== "Backspace" || !inp.classList?.contains("tr-task-desc") || e.isComposing) return;
  if (inp.value || inp.selectionStart !== 0) return;
  const prev = inp.closest("tr")?.previousElementSibling?.querySelector(".tr-task-desc");
  if (!prev) return;
  e.preventDefault();
  prev.focus();
  prev.setSelectionRange(prev.value.length, prev.value.length);
});

window.deleteTrTaskRow = function(idx) {
  const currentTasks = getTrTasksFromForm({ keepEmpty: true });
  if (currentTasks.length <= 1) return;
  currentTasks.splice(idx, 1);
  renderTrTaskRows(currentTasks);
};

/** 화면의 작업 행. 기본은 끝의 빈 행을 떼어 낸다(저장·Excel 에 빈 번호 행이 늘어나지 않게). keepEmpty 는 화면 편집용. */
function getTrTasksFromForm({ keepEmpty = false } = {}) {
  const rows = document.querySelectorAll("#trTasksTbody tr");
  const tasks = [];
  rows.forEach((tr) => {
    const no = tr.querySelector(".tr-task-no")?.value.trim() || "";
    const desc = tr.querySelector(".tr-task-desc")?.value.trim() || "";
    const parts = tr.querySelector(".tr-task-parts")?.value.trim() || "";
    const cost = parseInt((tr.querySelector(".tr-task-cost")?.value || "").replace(/[^\d]/g, ""), 10) || 0;
    tasks.push({ no, description: desc, parts: parts, cost: cost });
  });
  if (!keepEmpty) {
    const isEmpty = (t) => !t.no && !t.description && !t.parts && !t.cost;
    while (tasks.length && isEmpty(tasks[tasks.length - 1])) tasks.pop();
  }
  return tasks;
}

/** 보증 기간: 2주 · 1 · 3개월 중 고르거나 ( N 개월) 에 직접 적는다. 저장 값은 "2주" · "N개월" 글자. */
const TR_WARRANTY_PRESETS = ["2주", "1개월", "3개월"];

function getTrWarranty() {
  const picked = document.querySelector('input[name="trWarranty"]:checked')?.value || "3개월";
  if (picked !== "custom") return picked;
  const v = ($("#trWarrantyCustom")?.value || "").trim();
  if (!v) return "3개월";
  return /^\d+$/.test(v) ? `${v}개월` : v; // "1년" 처럼 숫자가 아니면 적은 그대로
}

function setTrWarranty(value) {
  const v = String(value || "3개월").trim();
  const custom = $("#trWarrantyCustom");
  const isPreset = TR_WARRANTY_PRESETS.includes(v);
  const radio = document.querySelector(`input[name="trWarranty"][value="${isPreset ? v : "custom"}"]`);
  if (radio) radio.checked = true;
  if (custom) custom.value = isPreset ? "" : (v.match(/^(\d+)\s*개월$/)?.[1] ?? v);
}

/** 증상 / 요청 사항: 1행으로 시작해 글이 줄을 넘으면 행이 늘어난다. */
function autoGrowTextarea(el) {
  if (!el) return;
  el.style.height = "auto";
  if (!el.scrollHeight) return; // 창이 숨어 있으면 잴 수 없다 — 창을 연 뒤 다시 맞춘다
  el.style.height = `${el.scrollHeight + (el.offsetHeight - el.clientHeight)}px`;
}
$("#trSymptoms")?.addEventListener("input", (e) => autoGrowTextarea(e.target));

// ( N 개월) 칸에 적으면 그 항목이 저절로 선택된다
$("#trWarrantyCustom")?.addEventListener("input", () => {
  const r = document.querySelector('input[name="trWarranty"][value="custom"]');
  if (r) r.checked = true;
});

/** 비용 칸: 입력하는 동안 숫자만 남기고 천 단위 콤마를 넣는다(커서는 뒤에서부터 같은 숫자 위치에 둔다). */
window.formatTrCostInput = function(inp) {
  const pos = inp.selectionStart ?? inp.value.length;
  const digitsAfter = inp.value.slice(pos).replace(/[^\d]/g, "").length;
  const digits = inp.value.replace(/[^\d]/g, "").replace(/^0+(?=\d)/, "").slice(0, 10);
  inp.value = digits ? Number(digits).toLocaleString("ko-KR") : "";
  let caret = inp.value.length, seen = 0;
  while (caret > 0 && seen < digitsAfter) {
    if (/\d/.test(inp.value[caret - 1])) seen += 1;
    caret -= 1;
  }
  inp.setSelectionRange(caret, caret);
  calcTrTotal();
};

function calcTrTotal() {
  const tasks = getTrTasksFromForm();
  const total = tasks.reduce((sum, t) => sum + (t.cost || 0), 0);
  const display = $("#trTotalCostDisplay");
  if (display) display.textContent = total.toLocaleString("ko-KR");
  return total;
}

// 폼 데이터 수집 / 채우기
function getTrFormData() {
  const companyName = $("#trCompanyName")?.value.trim() || "0000 ";
  const companyAddress = $("#trCompanyAddress")?.value.trim() || "";
  const companyPhone = $("#trCompanyPhone")?.value.trim() || "";
  const businessNumber = $("#trBusinessNumber")?.value.trim() || "";
  const docNo = $("#trDocNo")?.value.trim() || "";
  const receiptDate = $("#trReceiptDate")?.value || localTodayStr();

  const customerName = $("#trCustName")?.value.trim() || "";
  const customerPhone = $("#trCustPhone")?.value.trim() || "";
  const customerAddress = $("#trCustAddress")?.value.trim() || "";
  const customerEmail = $("#trCustEmail")?.value.trim() || "";
  const contactMethod = document.querySelector('input[name="trContactMethod"]:checked')?.value || "전화";

  const deviceType = document.querySelector('input[name="trDeviceType"]:checked')?.value || "데스크탑";
  const deviceModel = $("#trDeviceModel")?.value.trim() || "";
  const serialNumber = $("#trSerialNumber")?.value.trim() || "";
  const purchaseDate = $("#trPurchaseDate")?.value || "";

  const accessories = [];
  document.querySelectorAll(".tr-acc-check:checked").forEach((chk) => accessories.push(chk.value));
  const accessoriesCustom = $("#trAccCustom")?.value.trim() || "";

  const symptoms = $("#trSymptoms")?.value.trim() || "";
  const tasks = getTrTasksFromForm();
  const totalCost = calcTrTotal();

  const status = document.querySelector('input[name="trStatus"]:checked')?.value || "완료";
  const expectedDate = $("#trExpectedDate")?.value || receiptDate;
  const technician = $("#trTechnician")?.value.trim() || "김대건";
  const warrantyPeriod = getTrWarranty();

  const customerSign = $("#trSignTextCust")?.value.trim() || "";
  const technicianSign = $("#trSignTextTech")?.value.trim() || "";

  return {
    id: currentTrId,
    company_name: companyName,
    company_address: companyAddress,
    company_phone: companyPhone,
    business_number: businessNumber,
    doc_no: docNo,
    receipt_date: receiptDate,
    customer_name: customerName,
    customer_phone: customerPhone,
    customer_address: customerAddress,
    customer_email: customerEmail,
    contact_method: contactMethod,
    device_type: deviceType,
    device_model: deviceModel,
    serial_number: serialNumber,
    purchase_date: purchaseDate,
    accessories: accessories,
    accessories_custom: accessoriesCustom,
    symptoms: symptoms,
    tasks: tasks,
    task_rows: document.querySelectorAll("#trTasksTbody tr").length, // 빈 행까지 포함한 화면 행 수(Excel · 다시 열 때 같은 행 수)
    total_cost: totalCost,
    status: status,
    expected_date: expectedDate,
    technician: technician,
    warranty_period: warrantyPeriod,
    customer_sign: customerSign,
    technician_sign: technicianSign,
    customer_sign_img: getSignImage(signCanvasCust),
    technician_sign_img: getSignImage(signCanvasTech),
  };
}

// 컴퓨터(시스템) 기준 오늘 날짜 YYYY-MM-DD — toISOString()은 UTC라 한국 시간 오전 9시 전에는 전날로 나온다
function localTodayStr() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
let trFormDay = null; // 작업내역서 폼을 채운 날짜(날짜가 바뀌었는지 판단용)

// 프로그램을 켜 둔 채 날짜가 바뀌면 시스템 날짜로 맞춘다
function syncTrDateWithSystem() {
  const today = localTodayStr();
  const quoteDateEl = $("#quoteDate");
  if (quoteDateEl && quoteDateEl.textContent !== today) quoteDateEl.textContent = today;
  if (!trFormDay || trFormDay === today) return;
  const oldDay = trFormDay;
  if (currentTrId) {
    // 저장된 내역서는 목록에 남아 있으므로, 날짜가 바뀌면 새 내역서로 시작한다(모달이 열려 있으면 작업 방해 않음)
    if (!trModal || trModal.classList.contains("hidden")) resetTrForm();
    return;
  }
  // 작성 중인 새 내역서: 입력 내용은 두고, 이전 날짜 그대로인 칸만 오늘로 바꾼다
  if ($("#trReceiptDate")?.value === oldDay) $("#trReceiptDate").value = today;
  if ($("#trExpectedDate")?.value === oldDay) $("#trExpectedDate").value = today;
  const docNoEl = $("#trDocNo");
  const oldPrefix = `TR-${oldDay.replace(/-/g, "")}-`;
  if (docNoEl?.value.startsWith(oldPrefix)) {
    docNoEl.value = `TR-${today.replace(/-/g, "")}-${docNoEl.value.slice(oldPrefix.length)}`;
  }
  trFormDay = today;
}
setInterval(syncTrDateWithSystem, 60 * 1000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) syncTrDateWithSystem();
});

// 견적 정보의 입금 계좌를 작업내역서에 표시(계좌번호가 없으면 숨김) — Excel 견적서와 같은 문구
function renderTrBankLine() {
  const el = $("#trBankLine");
  if (!el) return;
  const account = (quoteInfo?.bank_account || "").trim();
  const bank = (quoteInfo?.bank_name || "").trim();
  const holder = (quoteInfo?.bank_holder || "").trim();
  el.textContent = account
    ? `■ 입금 계좌 : ${bank ? bank + " " : ""}${account}${holder ? `  (예금주 : ${holder})` : ""}`
    : "";
  el.classList.toggle("hidden", !account);
}

function fillTrForm(data) {
  currentTrId = data?.id || null;
  trFormDay = localTodayStr();
  const badge = $("#trCurrentStatusBadge");
  if (badge) {
    badge.textContent = currentTrId ? `작업내역서 #${data.doc_no || currentTrId}` : "신규 작성중";
  }

  // 작업내역서의 업체정보: 견적정보의 공급자 정보를 우선 기입
  if ($("#trCompanyName")) $("#trCompanyName").value = data?.company_name || quoteInfo?.supplier_name || "대한민국주식회사";
  if ($("#trCompanyAddress")) $("#trCompanyAddress").value = data?.company_address || quoteInfo?.supplier_address || "서울시";
  if ($("#trCompanyPhone")) $("#trCompanyPhone").value = data?.company_phone || quoteInfo?.supplier_phone || "010-1234-5678";
  if ($("#trBusinessNumber")) $("#trBusinessNumber").value = data?.business_number || quoteInfo?.supplier_business_number || "";

  const todayStr = trFormDay;
  if ($("#trDocNo")) $("#trDocNo").value = data?.doc_no || `TR-${todayStr.replace(/-/g, "")}-${Math.floor(Math.random()*900+100)}`;
  if ($("#trReceiptDate")) $("#trReceiptDate").value = data?.receipt_date || todayStr;

  if ($("#trCustName")) $("#trCustName").value = data?.customer_name || (!currentTrId && quoteInfo?.customer_name ? quoteInfo.customer_name : "");
  if ($("#trCustPhone")) $("#trCustPhone").value = data?.customer_phone || (!currentTrId && quoteInfo?.customer_phone ? quoteInfo.customer_phone : "");
  if ($("#trCustAddress")) $("#trCustAddress").value = data?.customer_address || (!currentTrId && quoteInfo?.customer_address ? quoteInfo.customer_address : "");
  if ($("#trCustEmail")) $("#trCustEmail").value = data?.customer_email || (!currentTrId && quoteInfo?.customer_email ? quoteInfo.customer_email : "");

  // 라디오 선택
  const cm = data?.contact_method || "전화";
  const cmRadio = document.querySelector(`input[name="trContactMethod"][value="${cm}"]`);
  if (cmRadio) cmRadio.checked = true;

  const dt = data?.device_type || "데스크탑";
  const dtRadio = document.querySelector(`input[name="trDeviceType"][value="${dt}"]`);
  if (dtRadio) dtRadio.checked = true;

  if ($("#trDeviceModel")) $("#trDeviceModel").value = data?.device_model || "";
  if ($("#trSerialNumber")) $("#trSerialNumber").value = data?.serial_number || "";
  if ($("#trPurchaseDate")) $("#trPurchaseDate").value = data?.purchase_date || "";

  // 체크박스
  const acc = data?.accessories || [];
  document.querySelectorAll(".tr-acc-check").forEach((chk) => {
    chk.checked = acc.includes(chk.value);
  });
  if ($("#trAccCustom")) $("#trAccCustom").value = data?.accessories_custom || "";

  if ($("#trSymptoms")) $("#trSymptoms").value = data?.symptoms || "";
  autoGrowTextarea($("#trSymptoms"));

  // 작업 내역 행
  renderTrTaskRows(data?.tasks || [], Number(data?.task_rows) || TR_DEFAULT_TASK_ROWS);

  const st = data?.status || "완료";
  const stRadio = document.querySelector(`input[name="trStatus"][value="${st}"]`);
  if (stRadio) stRadio.checked = true;

  if ($("#trExpectedDate")) $("#trExpectedDate").value = data?.expected_date || todayStr;
  if ($("#trTechnician")) $("#trTechnician").value = data?.technician || "김대건";
  setTrWarranty(data?.warranty_period || "3개월");

  if ($("#trSignTextCust")) $("#trSignTextCust").value = data?.customer_sign || "";
  if ($("#trSignTextTech")) $("#trSignTextTech").value = data?.technician_sign || "";

  clearSignCanvas("cust");
  clearSignCanvas("tech");
  loadSignImage(signCanvasCust, data?.customer_sign_img);
  loadSignImage(signCanvasTech, data?.technician_sign_img);
  updateBlinkWarnings();
}

function resetTrForm() {
  fillTrForm(null);
}

// 작업내역서 모달 열기/닫기
function openTrModal() {
  if (!trModal) return;
  if (!custList.length) loadCustomers(); // 거래처명 자동완성용
  initSignCanvas(signCanvasCust);
  initSignCanvas(signCanvasTech);
  syncTrDateWithSystem();
  renderTrBankLine();
  loadTrBackupDir();
  if (!currentTrId) {
    resetTrForm();
  }
  loadTrReportsList();
  show(trModal);
  autoGrowTextarea($("#trSymptoms"));
  updateBlinkWarnings();
}

function closeTrModal() {
  if (!trModal) return;
  hide(trModal);
}

// API 서버 통신
async function loadTrReportsList() {
  try {
    const res = await fetch("/api/task-reports");
    if (!res.ok) throw new Error("목록 조회 실패");
    const data = await res.json();
    trReportsList = data.reports || [];
    if (trReportsList.length > 0) {
      const hasRealReport = trReportsList.some((r) => !isDummyValue(r.company_name, DUMMY_VALUES.names));
      if (hasRealReport) {
        isTaskReportSaved = true;
      }
    } else {
      isTaskReportSaved = false;
    }
    renderTrListTable(filteredTrReports());
    const countEl = $("#trListCount");
    if (countEl) countEl.textContent = trReportsList.length;
    const statsEl = $("#trListStats");
    if (statsEl) statsEl.textContent = `${trReportsList.length}건`;
    updateBlinkWarnings();
  } catch (e) {
    console.warn("작업내역서 목록 로드 오류:", e);
  }
}

/** 목록의 처리상태 배지: 거래명세서 서명 상태와 같은 모양(끝난 일 ✅ 초록, 진행 중 ⏳ 주황) */
function trStatusBadge(status) {
  const s = status || "접수";
  const done = s === "완료" || s === "인도완료";
  return `<span class="ts-badge ${done ? "ts-badge-ok" : "ts-badge-wait"}">${done ? "✅" : "⏳"} ${escapeHtml(s)}</span>`;
}

function renderTrListTable(reports) {
  const tbody = $("#trListTbody");
  if (!tbody) return;
  tbody.innerHTML = "";

  if (reports.length === 0) {
    tbody.innerHTML = `<tr><td colspan="8" style="text-align:center; padding:32px; color:var(--muted);">${trReportsList.length ? "검색 결과가 없습니다." : "저장된 작업 내역서가 없습니다."}</td></tr>`;
    return;
  }

  reports.forEach((rep) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>${escapeHtml(rep.receipt_date || "-")}</td>
      <td><strong>${escapeHtml(rep.doc_no || rep.id)}</strong></td>
      <td>${escapeHtml(rep.customer_name || "-")}</td>
      <td>${escapeHtml(rep.customer_phone || "-")}</td>
      <td>${escapeHtml(rep.device_type || "")} ${escapeHtml(rep.device_model || "")}</td>
      <td>${trStatusBadge(rep.status)}</td>
      <td style="font-weight:700; color:var(--warn-text);">${(rep.total_cost || 0).toLocaleString("ko-KR")} 원</td>
      <td>
        <div class="tr-list-actions">
          <button type="button" class="btn btn-xs btn-primary" onclick="loadTrReportItem('${rep.id}')" title="작업내역서를 열어 보고 수정 · 인쇄합니다">👁️ 보기</button>
          <button type="button" class="btn btn-xs btn-outline" onclick="mailDoc({ kind: 'report', id: '${rep.id}' })" title="이 작업내역서를 첨부한 메일 작성 창을 엽니다(기본 PDF, Excel · CSV 선택 가능)">✉️ 이메일</button>
          <button type="button" class="btn btn-xs btn-outline" onclick="openFormatMenu(this, (fmt) => downloadDoc({ kind: 'report', id: '${rep.id}' }, fmt))" title="PDF · Excel · CSV 중 골라 받습니다">📥 내려받기</button>
          <button type="button" class="btn btn-xs btn-shutdown" onclick="deleteTrReportItem('${rep.id}')">✕ 삭제</button>
        </div>
      </td>
    `;
    tbody.appendChild(tr);
  });
}

window.loadTrReportItem = async function(id) {
  try {
    const res = await fetch(`/api/task-reports/${id}`);
    if (!res.ok) throw new Error("내역 조회 실패");
    const data = await res.json();
    fillTrForm(data.report);
    trSavedSnap = JSON.stringify(getTrFormData());
    openTrModal(); // 설정 위에 작업내역서 창이 뜬다. 닫으면 목록으로 돌아온다.
  } catch (e) {
    alert(e.message);
  }
};

window.deleteTrReportItem = async function(id) {
  if (!confirm("이 작업내역서를 삭제하시겠습니까?")) return;
  try {
    const res = await fetch(`/api/task-reports/${id}`, { method: "DELETE" });
    if (!res.ok) throw new Error("삭제 실패");
    if (currentTrId === id) resetTrForm();
    loadTrReportsList();
  } catch (e) {
    alert(e.message);
  }
};

// 마지막으로 저장하거나 연 내용. 고친 것이 없으면 [판매처리]가 다시 저장하지 않는다(저장하면 명세서에서 따로 고친 품목이 덮인다)
let trSavedSnap = "";

// 저장. quiet = 성공 알림 없이([판매처리])
async function saveTrForm({ quiet = false } = {}) {
  const data = getTrFormData();
  if (!data.customer_name) {
    alert("고객명을 입력해 주세요.");
    $("#trCustName")?.focus();
    return false;
  }

  const isUpdate = Boolean(currentTrId);
  const url = isUpdate ? `/api/task-reports/${currentTrId}` : "/api/task-reports";
  const method = isUpdate ? "PUT" : "POST";

  try {
    const btn = $("#trBtnSave");
    if (btn) { btn.disabled = true; btn.textContent = "저장 중…"; }

    const res = await fetch(url, {
      method: method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });

    if (!res.ok) throw new Error("저장에 실패했습니다.");
    const result = await res.json();
    currentTrId = result.report.id;
    isTaskReportSaved = true;
    fillTrForm(result.report);
    trSavedSnap = JSON.stringify(getTrFormData());
    loadTrReportsList();
    updateBlinkWarnings();
    // 작업내역서를 저장하면 서버가 연결된 거래명세서도 만들거나 고친다(명세서 → 작업내역서 방향은 없음).
    const stmt = result.statement;
    let stmtMsg = "";
    if (stmt?.error) stmtMsg = `\n⚠️ ${stmt.error}`;
    else if (stmt?.doc_no) stmtMsg = `\n🧾 거래명세서에도 저장했습니다 (${stmt.doc_no} · ${tsFmt(stmt.total)}원).`;
    else stmtMsg = "\n(작업 내역이 비어 있어 거래명세서는 만들지 않았습니다.)";
    if (typeof loadTsList === "function") loadTsList();
    if (result.customer_added) {
      stmtMsg += `\n📒 새 거래처 '${result.customer_added.name}'을(를) 거래처 목록에 등록했습니다.`;
      loadCustomers();
    }
    if (!quiet) alert(`✔ 작업내역서가 성공적으로 저장되었습니다.${stmtMsg}`);
    return true;
  } catch (e) {
    alert(e.message);
    return false;
  } finally {
    const btn = $("#trBtnSave");
    if (btn) { btn.disabled = false; btn.textContent = "💾 저장하기"; }
  }
}

// ---------- 백업: 지정 폴더에 Excel + JSON 으로 모아 두기 ----------
let trBackupDir = "";

async function postJsonRaw(url, body) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const data = await res.json().catch(() => ({}));
  return { status: res.status, ok: res.ok, data };
}

function syncTrBackupDirUI() {
  const btn = $("#trBtnBackupDir");
  if (btn) {
    btn.title = trBackupDir
      ? `백업 폴더: ${trBackupDir}\n눌러서 바꿉니다 (폴더 선택 창은 서버 PC 화면에 뜹니다)`
      : "백업 폴더를 지정합니다 (폴더 선택 창은 서버 PC 화면에 뜹니다)";
  }
  const backupBtn = $("#trBtnBackup");
  if (backupBtn) {
    backupBtn.title = trBackupDir
      ? `저장된 작업내역서 전체를 ZIP 한 파일로 백업합니다\n백업 폴더: ${trBackupDir}`
      : "저장된 작업내역서 전체를 ZIP 한 파일로 백업합니다. 폴더가 없으면 먼저 고릅니다";
  }
  const openBtn = $("#trBtnBackupOpen");
  if (openBtn) {
    openBtn.title = trBackupDir
      ? `백업 폴더를 서버 PC 화면의 탐색기로 엽니다\n${trBackupDir}`
      : "백업 폴더가 아직 없습니다. 💽 백업 또는 📁 로 먼저 지정하세요";
    openBtn.disabled = !trBackupDir;
  }
}

/** 백업 폴더(또는 ZIP 파일 선택 상태)를 서버 PC 탐색기로 연다. */
async function openTrBackupDir(path = "") {
  let res;
  try {
    res = await postJsonRaw("/api/task-reports/backup/open-dir", path ? { path } : {});
  } catch (_) {
    alert("서버에 연결할 수 없습니다.");
    return;
  }
  if (!res.ok) {
    const d = res.data?.detail;
    alert((d && (d.message || d)) || "폴더를 열지 못했습니다.");
  }
}

async function loadTrBackupDir() {
  try {
    const res = await fetch("/api/task-reports/backup/settings", { cache: "no-store" });
    const data = await res.json();
    trBackupDir = data.dir || "";
  } catch (_) {
    trBackupDir = "";
  }
  syncTrBackupDirUI();
}

/** 폴더 선택 창(서버 PC 화면) → 취소하면 경로 직접 입력. 정해진 폴더를 돌려주고, 없으면 "". */
async function chooseTrBackupDir() {
  const btn = $("#trBtnBackupDir");
  if (btn) btn.disabled = true;
  showBusy("백업 폴더 선택 창이 서버 PC 화면에 열렸습니다. 폴더를 고르세요…");
  let res;
  try {
    res = await postJsonRaw("/api/task-reports/backup/choose-dir", {});
  } catch (_) {
    res = { ok: false, data: { message: "서버에 연결할 수 없습니다." } };
  } finally {
    hideBusy();
    if (btn) btn.disabled = false;
  }
  if (res.ok && res.data.ok && res.data.dir) {
    trBackupDir = res.data.dir;
    syncTrBackupDirUI();
    return trBackupDir;
  }
  const typed = prompt(
    "폴더 선택 창에서 폴더를 고르지 않았습니다.\n백업 폴더 경로를 직접 입력하세요 (서버 PC 기준 경로, 없으면 새로 만듭니다).",
    res.data?.dir || trBackupDir || ""
  );
  if (!typed || !typed.trim()) return "";
  let typedRes;
  try {
    typedRes = await postJsonRaw("/api/task-reports/backup/choose-dir", { dir: typed.trim() });
  } catch (_) {
    alert("서버에 연결할 수 없습니다.");
    return "";
  }
  if (!typedRes.ok || !typedRes.data.ok) {
    alert(typedRes.data?.detail || typedRes.data?.message || "폴더를 지정하지 못했습니다.");
    return "";
  }
  trBackupDir = typedRes.data.dir;
  syncTrBackupDirUI();
  return trBackupDir;
}

async function backupTrReport() {
  const btn = $("#trBtnBackup");
  if (btn) btn.disabled = true;
  try {
    if (!trBackupDir) {
      const dir = await chooseTrBackupDir();
      if (!dir) return;
    }
    showBusy("저장된 작업내역서를 ZIP 으로 묶는 중…");
    let res;
    try {
      res = await postJsonRaw("/api/task-reports/backup", {});
    } finally {
      hideBusy();
    }
    if (res.status === 428) {
      // 폴더가 아직 없거나 사라졌다 → 다시 고르고 한 번 더
      trBackupDir = "";
      syncTrBackupDirUI();
      const dir = await chooseTrBackupDir();
      if (!dir) return;
      showBusy("저장된 작업내역서를 ZIP 으로 묶는 중…");
      try {
        res = await postJsonRaw("/api/task-reports/backup", {});
      } finally {
        hideBusy();
      }
    }
    if (!res.ok || !res.data.ok) {
      const d = res.data?.detail;
      throw new Error((d && (d.message || d)) || "백업에 실패했습니다.");
    }
    const kb = Math.max(1, Math.round((res.data.size || 0) / 1024));
    const openIt = confirm(
      `✔ 백업 완료 — 저장된 내역서 ${res.data.count}건\n\n파일: ${res.data.path}\n크기: ${kb}KB\n\n백업 폴더를 열까요? (서버 PC 화면의 탐색기에 열립니다)`
    );
    if (openIt) await openTrBackupDir(res.data.path);
  } catch (e) {
    alert("백업 오류: " + e.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

// 인쇄 / PDF 출력 (인쇄 창을 닫은 뒤 따로 안내를 띄우지 않는다)
function printTrPaper() {
  window.print();
}

// 이벤트 바인딩
$("#trModalClose")?.addEventListener("click", closeTrModal);

trTabListBtn?.addEventListener("click", () => {
  closeTrModal();
  openSettings("taskreport");
});
$("#setTrBtnNew")?.addEventListener("click", () => {
  resetTrForm();
  openTrModal();
});
$("#setTrBtnBackup")?.addEventListener("click", backupTrReport);
$("#setTrBtnBackupOpen")?.addEventListener("click", () => openTrBackupDir());

$("#trBtnNew")?.addEventListener("click", () => {
  if (confirm("새 작업내역서를 작성하시겠습니까? (현재 작성 내용 초기화)")) {
    resetTrForm();
  }
});
$("#trBtnAddTaskRow")?.addEventListener("click", addTrTaskRow);
$("#trBtnSave")?.addEventListener("click", () => saveTrForm());
$("#trBtnSale")?.addEventListener("click", (e) => sendToSales(e.currentTarget, async () => {
  const same = currentTrId && trSavedSnap === JSON.stringify(getTrFormData());
  return (same || await saveTrForm({ quiet: true })) && { kind: "report", id: currentTrId };
}));
$("#trBtnBackup")?.addEventListener("click", backupTrReport);
$("#trBtnBackupOpen")?.addEventListener("click", () => openTrBackupDir());
$("#trBtnBackupDir")?.addEventListener("click", async () => {
  const dir = await chooseTrBackupDir();
  if (dir) alert(`백업 폴더: ${dir}`);
});
$("#trBtnPrint")?.addEventListener("click", printTrPaper);
// 저장하지 않았어도 지금 화면에 적힌 내용으로 만든다
$("#trBtnDownload")?.addEventListener("click", (e) => openFormatMenu(e.currentTarget, (fmt) => downloadDoc({ kind: "report", record: getTrFormData() }, fmt)));
$("#trBtnMail")?.addEventListener("click", () => mailDoc({ kind: "report", record: getTrFormData() }));
$("#trBtnRefreshList")?.addEventListener("click", loadTrReportsList);

// 작업내역서 업체 정보 변경 시 실시간 깜박임 갱신
["#trCompanyName", "#trCompanyAddress", "#trCompanyPhone"].forEach((sel) => {
  $(sel)?.addEventListener("input", () => {
    updateBlinkWarnings();
  });
});

// ---------- 메인창 상단 추가 품목: 🖥️ 모니터 · ⌨️ 키.마 · 🧠 RAM 을 컴퓨존 분류 목록에서 고르기 ----------
// 서버 GET /api/compuzone/extras/{kind} (app/compuzone_extras.py). 고르면 이름 · 상품 번호 · 가격을 POST /api/quote-extras/{kind} 로
// 저장(app_settings.json)하고 지금 목록을 다시 불러온다. 상품 번호는 견적 품목 줄(pno)에 실려 🧺 장바구니 담기 때 같이 담긴다.
var XP_KINDS = {
  monitor: { title: "🖥️ 컴퓨존 모니터 고르기", label: "모니터" },
  keyboard: { title: "⌨️ 컴퓨존 키보드+마우스 세트 고르기", label: "키.마" },
  ram: { title: "🧠 RAM 고르기", label: "RAM" }, // 지금 선택한 카드 기준(openExtraPicker 가 제목을 카드로 바꿈)
};
var XP_MONITOR_MAX = 5; // 서버 quote_info.MONITOR_MAX 와 같게
var XP_MONITOR_MAX_QTY = 20; // 서버 quote_info.MONITOR_MAX_QTY 와 같게
const xpState = { kind: "monitor", div: "", page: 1, q: "", order: "recommand", seq: 0, card: null, mem: "", ramMode: "", data: null };

/** 고르기 창 위쪽: 지금 고른 상품 · [✕ 빼기]. RAM 은 카드 메모리 · 슬롯 정보와 (추가일 때) 수량 */
function renderExtraCurrent() {
  const box = $("#cxCurrent");
  if (!box) return;
  const kind = xpState.kind;
  const removeBtn = `<button type="button" class="btn btn-sm btn-danger-outline" id="cxRemove" data-ib-skip title="견적에서 뺍니다">빼기</button>`;
  if (kind === "ram") {
    const q = xpState.card;
    const info = q?.ram_info || {};
    const pick = ramPickFor(q);
    const maxQty = info.free == null ? 4 : Math.max(1, Math.min(4, info.free));
    const qtySel = xpState.ramMode === "add"
      ? `<label class="cx-qty" title="빈 슬롯에 몇 개 더 꽂을지(빈 슬롯 수까지). 바꾸면 고른 메모리에 바로 적용됩니다">추가 수량
          <select id="cxQty">${Array.from({ length: maxQty }, (_, i) => i + 1).map((n) => `<option value="${n}"${(pick?.mode === "add" ? pick.qty : 1) === n ? " selected" : ""}>${n}개</option>`).join("")}</select></label>`
      : "";
    const slots = info.mb_slots
      ? `메인보드 슬롯 <b>${info.mb_slots}</b>개 중 <b>${info.used}</b>개 사용 → 빈 슬롯 <b>${info.free}</b>개`
      : "메인보드 슬롯 수를 확인하지 못했습니다(추가로 진행)";
    const cur = !pick ? `<span class="cx-cur-none">선택 없음</span>`
      : pick.mode === "change"
        ? `<span class="cx-cur-label">현재: 사양 변경</span> ${escapeHtml(pick.name)} × ${pick.ea} ${removeBtn}`
        : `<span class="cx-cur-label">현재: 추가</span> <a href="https://www.compuzone.co.kr/product/product_detail.htm?ProductNo=${encodeURIComponent(pick.pno)}" target="_blank" rel="noopener">🔗 ${escapeHtml(pick.name)}</a> × ${pick.qty} ${costSwapHtml(fmt(ramQuoteAmount(pick.price * pick.qty)), fmt(pick.price * pick.qty))} ${removeBtn}`;
    box.innerHTML = `<div class="cx-ram-info">
        <span class="cx-cur-label">카드</span> ${escapeHtml(`[${q?.tab_label || ""}] ${q?.model || ""}`)}<br>
        <span class="cx-cur-label">기본 메모리</span> ${escapeHtml(info.name || "")} × ${info.ea || 1} <span class="cx-mem-type">${escapeHtml(info.mem_type || "")}</span> · ${slots}
      </div>
      <div class="cx-ram-cur">${cur}${qtySel}</div>`;
    return;
  }
  const it = quoteExtras[kind];
  const m = extraMarginPercent();
  if (kind === "monitor" && it) {
    box.innerHTML = `<div class="mon-list"><span class="cx-cur-label">고른 모니터 ${it.length}개 모델 · ${monitorCount()}대</span> <span class="cx-cur-none">아래에서 더 고를 수 있습니다(최대 ${XP_MONITOR_MAX}개 모델)</span>${monitorRowsHtml()}</div>`;
    return;
  }
  box.innerHTML = it
    ? `<span class="cx-cur-label">현재 선택</span>
       <a href="https://www.compuzone.co.kr/product/product_detail.htm?ProductNo=${encodeURIComponent(it.pno)}" target="_blank" rel="noopener" title="컴퓨존 상품 페이지 (상품 번호 ${escapeHtml(String(it.pno))})">🔗 ${escapeHtml(it.name)}</a>
       ${costSwapHtml(fmt(separateMarginUnit(it.price, m)), fmt(it.price))}${removeBtn}`
    : `<span class="cx-cur-label">선택 없음</span><span class="cx-cur-none">[선택]을 누르면 모든 카드 견적서에 들어갑니다</span>`;
}

function openExtraPicker(kind) {
  if (!XP_KINDS[kind]) return;
  Object.assign(xpState, { kind, div: "", page: 1, q: "", order: "recommand", card: null, mem: "", ramMode: "", data: null });
  let title = XP_KINDS[kind].title;
  if (kind === "ram") {
    const q = ramCard();
    if (!q) {
      alert("RAM 을 정할 카드를 먼저 고르세요(완제품 · 금액대별 조립PC). 맞춤자동견적은 위자드의 램 구성을 따릅니다.");
      return;
    }
    const info = q.ram_info;
    xpState.card = q;
    xpState.mem = info.mem_type || "";
    // 빈 슬롯이 있으면(또는 슬롯 수를 모르면) 같은 규격 메모리를 더하고, 풀뱅크면 그 완제품의 컴퓨존 '사양 변경' 메모리로 바꾼다
    xpState.ramMode = info.free === 0 ? "change" : "add";
    title = xpState.ramMode === "change"
      ? `🧠 RAM 사양 변경 (풀뱅크) — ${q.tab_label || ""} ${q.model || ""}`
      : `🧠 RAM 추가 (${info.mem_type || "메모리"} 호환만) — ${q.tab_label || ""} ${q.model || ""}`;
  }
  $("#cxTitle").textContent = title;
  $("#cxSearch").value = "";
  $("#cxDivs").innerHTML = "";
  $("#cxList").innerHTML = "";
  $("#cxPager").innerHTML = "";
  const changeMode = xpState.ramMode === "change";
  $("#czExtraModal .cx-toolbar")?.classList.toggle("hidden", changeMode);
  $("#cxPager")?.classList.toggle("hidden", changeMode);
  renderExtraCurrent();
  show($("#czExtraModal"));
  if (changeMode) renderRamChangeOptions();
  else loadExtraList();
}

/** 풀뱅크 완제품: 컴퓨존 상품 페이지의 '사양 변경' 메모리 선택지(서버 _parse_ram_info 가 읽어 둠)를 보여 준다 */
function renderRamChangeOptions() {
  const q = xpState.card;
  const info = q?.ram_info || {};
  const opts = info.options || [];
  const pick = ramPickFor(q);
  const status = $("#cxStatus");
  status.classList.remove("is-error");
  status.textContent = opts.length
    ? `메인보드 슬롯이 꽉 차 있어(풀뱅크) 더 꽂을 수 없습니다. 이 완제품의 컴퓨존 '사양 변경' 메모리 ${opts.length}가지 — [선택]하면 메모리 줄과 금액이 바뀌고, 🧺 장바구니에는 바뀐 사양으로 담깁니다`
    : "이 완제품은 컴퓨존 상품 페이지에 메모리 사양 변경 선택지가 없습니다.";
  if (!opts.length) status.classList.add("is-error");
  const isCur = (o) => pick?.mode === "change" && Number(pick.pno) === o.pno && Number(pick.ea) === o.ea;
  $("#cxList").innerHTML = opts.map((o, i) => `
    <tr class="${isCur(o) ? "is-current" : ""}">
      <td class="cx-img"></td>
      <td class="cx-name"><a href="https://www.compuzone.co.kr/product/product_detail.htm?ProductNo=${o.pno}" target="_blank" rel="noopener">${escapeHtml(o.name)}</a> <b>× ${o.ea}개</b><div class="cx-spec">${escapeHtml(o.summary || "")}</div></td>
      <td class="cx-price">${costSwapHtml((o.diff >= 0 ? "+" : "") + fmt(ramQuoteAmount(o.diff)), (o.diff >= 0 ? "+" : "") + fmt(o.diff))}</td>
      <td class="cx-act"><button type="button" class="btn btn-primary btn-sm cx-opt" data-i="${i}" data-ib-skip>${isCur(o) ? "✔ 선택됨" : "선택"}</button></td>
    </tr>`).join("") || `<tr><td colspan="4" class="cx-empty">사양 변경 선택지가 없습니다.</td></tr>`;
  $("#cxList").querySelectorAll(".cx-opt").forEach((b) => {
    const o = opts[Number(b.dataset.i)];
    b.addEventListener("click", async () => {
      try {
        await saveQuoteExtra("ram", { product_no: q.product_no, mode: "change", pno: o.pno, ea: o.ea, name: o.name, price: o.price });
        hide($("#czExtraModal"));
      } catch (e) {
        status.textContent = "⚠️ 저장하지 못했습니다: " + e.message;
        status.classList.add("is-error");
      }
    });
  });
}

async function loadExtraList() {
  const seq = ++xpState.seq;
  const { kind, div, page, q, order } = xpState;
  const status = $("#cxStatus");
  status.textContent = "⏳ 컴퓨존 목록을 불러오는 중…";
  status.classList.remove("is-error");
  let data;
  try {
    const qs = new URLSearchParams({ div, page, q, order, mem: kind === "ram" ? xpState.mem : "" });
    const res = await fetch(`/api/compuzone/extras/${kind}?${qs}`, { cache: "no-store" });
    data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  } catch (e) {
    if (seq !== xpState.seq) return;
    status.textContent = "⚠️ " + e.message;
    status.classList.add("is-error");
    return;
  }
  if (seq !== xpState.seq) return;
  xpState.data = data;
  renderExtraList(data);
}

/** 고르기 창 목록. 마진을 붙인 견적 금액으로 보여 주고, 컴퓨존 원래 금액은 [원가]를 누를 때만 같은 자리에 보인다 */
function renderExtraList(data) {
  const { kind, q } = xpState;
  const status = $("#cxStatus");
  // 소분류 탭 · 정렬
  const divs = [{ no: "", name: "전체" }, ...(data.divs || [])];
  $("#cxDivs").innerHTML = divs.map((d) => `<button type="button" class="btn btn-sm cx-div${d.no === xpState.div ? " active" : ""}" data-div="${escapeHtml(d.no)}" data-ib-skip>${escapeHtml(d.name)}</button>`).join("");
  const sel = $("#cxOrder");
  if (!sel.options.length) {
    sel.innerHTML = Object.entries(data.orders || {}).map(([v, t]) => `<option value="${escapeHtml(v)}">${escapeHtml(t)}</option>`).join("");
  }
  sel.value = xpState.order;
  const ramAdd = kind === "ram" ? ramPickFor(xpState.card) : null;
  // 지금 골라 둔 상품 번호들(모니터는 여러 개)
  const curPnos = new Set((kind === "ram" ? (ramAdd?.mode === "add" ? [ramAdd] : [])
    : kind === "monitor" ? quoteExtras.monitor || [] : quoteExtras[kind] ? [quoteExtras[kind]] : []).map((x) => String(x.pno)));
  const memNote = kind === "ram" && xpState.mem ? ` · ${xpState.mem} 데스크톱 메모리만(노트북용 · 서버용 · 다른 규격 제외)` : "";
  const m = kind === "ram" ? null : extraMarginPercent();
  status.textContent = `${data.label} ${Number(data.total || 0).toLocaleString("ko-KR")}개${memNote} · ${data.page} / ${data.pages} 쪽${q ? ` · 검색 "${q}"` : ""} — ${kind === "ram" ? "[선택]을 누르면 기존 메모리는 그대로 두고 빈 슬롯에 추가됩니다" : `[선택]을 누르면 이 금액으로 견적에 들어갑니다${kind === "monitor" ? "(여러 개 선택 가능)" : ""}`}`;
  const priceCell = (it) => costSwapHtml(fmt(m == null ? ramQuoteAmount(it.price) : separateMarginUnit(it.price, m)), fmt(it.price));
  $("#cxList").innerHTML = (data.items || []).map((it) => `
    <tr class="${curPnos.has(String(it.pno)) ? "is-current" : ""}">
      <td class="cx-img">${it.image ? `<img src="${escapeHtml(it.image)}" alt="" loading="lazy" />` : ""}</td>
      <td class="cx-name"><a href="${escapeHtml(it.url)}" target="_blank" rel="noopener" title="컴퓨존 상품 페이지 열기">${escapeHtml(it.name)}</a><div class="cx-spec">${escapeHtml(it.spec || "")}</div></td>
      <td class="cx-price">${priceCell(it)}</td>
      <td class="cx-act"><button type="button" class="btn btn-primary btn-sm cx-pick" data-pno="${it.pno}" data-ib-skip${kind === "monitor" && curPnos.has(String(it.pno)) ? " disabled" : ""}>${curPnos.has(String(it.pno)) ? "✔ 선택됨" : "선택"}</button>
        <div class="cx-wb"><button type="button" class="btn btn-outline btn-xs cx-wish" data-pno="${it.pno}" data-ib-skip title="☆ 찜 — 이 상품을 지금 단가로 ⭐ 찜 목록에 남깁니다(다시 누르면 빠짐)">☆ 찜</button><button type="button" class="btn btn-outline btn-xs cx-basket" data-pno="${it.pno}" data-ib-skip title="📦 견적 바구니에 이 단가로 한 줄 담습니다(견적 카드에는 넣지 않음)">📦 담기</button></div></td>
    </tr>`).join("") || `<tr><td colspan="4" class="cx-empty">상품이 없습니다. 검색어나 분류를 바꿔 보세요.</td></tr>`;
  $("#cxList").querySelectorAll(".cx-pick").forEach((b) => {
    const it = data.items.find((x) => String(x.pno) === b.dataset.pno);
    b.addEventListener("click", () => pickExtraItem(it));
  });
  $("#cxList").querySelectorAll(".cx-wish, .cx-basket").forEach((b) => {
    const it = data.items.find((x) => String(x.pno) === b.dataset.pno);
    b.addEventListener("click", () => {
      const w = wbFromExtra(kind, it);
      if (b.classList.contains("cx-wish")) toggleWish(w, b);
      else if (w) addToBasket([w.row], b);
    });
  });
  wbSyncWishButtons();
  // 쪽 이동: 처음 · 이전 · 앞뒤 몇 쪽 · 다음
  const p = data.page, last = data.pages;
  const nums = [];
  for (let n = Math.max(1, p - 3); n <= Math.min(last, p + 3); n++) nums.push(n);
  const btn = (n, t, cur) => `<button type="button" class="btn btn-sm btn-outline${cur ? " active" : ""}" data-page="${n}" data-ib-skip ${n < 1 || n > last ? "disabled" : ""}>${t}</button>`;
  $("#cxPager").innerHTML = [btn(1, "« 처음", false), btn(p - 1, "‹ 이전", false), ...nums.map((n) => btn(n, n, n === p)), btn(p + 1, "다음 ›", false)].join("");
}

async function pickExtraItem(it, qty) {
  if (!it) return;
  const status = $("#cxStatus");
  try {
    const item = { name: it.name, pno: it.pno, price: it.price, spec: it.spec || "" };
    if (xpState.kind === "ram") {
      Object.assign(item, { product_no: xpState.card.product_no, mode: "add", qty: qty || Number($("#cxQty")?.value) || 1 });
    }
    await saveQuoteExtra(xpState.kind, item);
    if (xpState.kind === "monitor") {
      // 모니터는 여러 개 고를 수 있게 창을 열어 둔다
      renderExtraCurrent();
      if (xpState.data) renderExtraList(xpState.data);
      return;
    }
    hide($("#czExtraModal"));
  } catch (e) {
    status.textContent = "⚠️ 저장하지 못했습니다: " + e.message;
    status.classList.add("is-error");
  }
}

$("#czExtraModal")?.addEventListener("click", async (e) => {
  if (!e.target.closest("#cxRemove")) return;
  try {
    await saveQuoteExtra(xpState.kind, null, xpState.kind === "ram" ? xpState.card?.product_no : 0);
    hide($("#czExtraModal"));
  } catch (err) {
    $("#cxStatus").textContent = "⚠️ " + err.message;
  }
});
// RAM 추가 수량을 바꾸면 이미 고른 메모리에 바로 적용한다(아직 안 골랐으면 [선택] 때 쓴다)
$("#czExtraModal")?.addEventListener("change", (e) => {
  if (e.target.id !== "cxQty") return;
  const cur = ramPickFor(xpState.card);
  if (!cur || cur.mode !== "add") return;
  saveQuoteExtra("ram", { ...cur, product_no: xpState.card.product_no, qty: Number(e.target.value) || 1 })
    .then(renderExtraCurrent)
    .catch((err) => { $("#cxStatus").textContent = "⚠️ " + err.message; });
});
$("#cxClose")?.addEventListener("click", () => { peekCost(false); hide($("#czExtraModal")); });
$("#cxDivs")?.addEventListener("click", (e) => {
  const b = e.target.closest("[data-div]");
  if (!b) return;
  Object.assign(xpState, { div: b.dataset.div, page: 1 });
  loadExtraList();
});
$("#cxPager")?.addEventListener("click", (e) => {
  const b = e.target.closest("[data-page]");
  if (!b || b.disabled) return;
  xpState.page = Number(b.dataset.page) || 1;
  $("#czExtraModal .cx-body")?.scrollTo(0, 0);
  loadExtraList();
});
$("#cxOrder")?.addEventListener("change", (e) => {
  Object.assign(xpState, { order: e.target.value, page: 1 });
  loadExtraList();
});
function runExtraSearch() {
  // 검색은 모델을 찾는 것이므로 소분류와 상관없이 전체에서 찾는다
  Object.assign(xpState, { q: $("#cxSearch").value.trim(), div: "", page: 1 });
  loadExtraList();
}
$("#cxSearchBtn")?.addEventListener("click", runExtraSearch);
$("#cxSearch")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); runExtraSearch(); }
});

// 견적 정보 입력 필드 변경 시 실시간 경고 배너 갱신
Object.values(qiFields).forEach((sel) => {
  $(sel)?.addEventListener("input", () => {
    const currentValues = {};
    for (const [key, fieldSel] of Object.entries(qiFields)) {
      currentValues[key] = $(fieldSel)?.value.trim() || "";
    }
    qiToggleWarningBanners(isQuoteInfoDummy(currentValues));
  });
});

// 검색 필터
// 검색칸에 남은 검색어로 목록을 거른다 (새로고침 후에도 필터 유지)
function filteredTrReports() {
  const q = ($("#trSearchInput")?.value || "").toLowerCase().trim();
  if (!q) return trReportsList;
  return trReportsList.filter((rep) => {
    return (
      (rep.customer_name || "").toLowerCase().includes(q) ||
      (rep.customer_phone || "").toLowerCase().includes(q) ||
      (rep.doc_no || "").toLowerCase().includes(q) ||
      (rep.device_model || "").toLowerCase().includes(q)
    );
  });
}
$("#trSearchInput")?.addEventListener("input", () => renderTrListTable(filteredTrReports()));
// 설정 목록 검색 버튼: 🔍 검색 / Enter 는 필터를 다시 적용, ✕ 는 검색어를 지우고 전체 목록으로
function runSettingsSearch(inputId, clear = false) {
  const inp = document.getElementById(inputId);
  if (!inp) return;
  if (clear) inp.value = "";
  inp.dispatchEvent(new Event("input"));
  inp.closest(".settings-panel")?.querySelector(".tr-list-table-wrap")?.scrollTo({ top: 0 });
  inp.focus();
}
document.querySelectorAll(".set-search-go").forEach((b) => b.addEventListener("click", () => runSettingsSearch(b.dataset.for)));
document.querySelectorAll(".set-search-clear").forEach((b) => b.addEventListener("click", () => runSettingsSearch(b.dataset.for, true)));
["custSearch", "qaSearch", "trSearchInput"].forEach((id) => {
  document.getElementById(id)?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); runSettingsSearch(id); }
    else if (e.key === "Escape" && e.target.value) { e.preventDefault(); e.stopPropagation(); runSettingsSearch(id, true); }
  });
});
// ---------- 📝 새 견적 만들기 (직접 작성 견적, app/manual_quote.py) ----------
// 설정 [📝 새 견적 만들기] 탭에서 폼1~8 중 하나를 고르면 빈 견적 작성 창이 열린다.
// 단가는 부가세 포함 금액 그대로 쓴다(마진 · 만원 올림 없음). Excel · PDF · 메일은 카드 견적과 같은 서버 코드를 쓴다.
const mqModal = $("#manualQuoteModal");
const MQ_MAX_ROWS = 20; // 서버 manual_quote.MAX_ITEMS 와 같게
// 종이에 처음 보이는 행 수. 실제 견적서(manual_quote.MIN_ITEM_ROWS = 20행)와 같은 칸 수로 보여 준다.
const MQ_MIN_ROWS = MQ_MAX_ROWS;
let mqCurrentId = "";
// mqList(작성본 목록)는 위 🗂️ 견적서 코드에 선언돼 있다
let mqPreviewUrl = "";
let mqPreviewSeq = 0;

function mqDigits(v) {
  return String(v ?? "").replace(/[^\d]/g, "");
}

/** 단가 칸: 할인 줄은 앞에 - 를 붙여 음수로 적는다 */
function mqSigned(v) {
  const d = mqDigits(v).slice(0, 12);
  return d ? (/^\s*-/.test(String(v ?? "")) ? -Number(d) : Number(d)) : 0;
}

function mqFmt(n) {
  return (Number(n) || 0).toLocaleString("ko-KR");
}

/** 🗂️ 견적서 탭 [➕ 새 견적 만들기]로 펼치는 서식 8개 고르기 칸 */
function renderMqFormGrid() {
  const grid = $("#mqFormGrid");
  if (!grid || grid.childElementCount) return;
  grid.innerHTML = Object.entries(EXCEL_FORM_LABELS).map(([n, label]) => `
    <button type="button" class="mq-form-card" data-form="${n}" title="폼${n} (${label}) 서식으로 빈 견적을 만듭니다">
      <img src="/static/img/forms/form${n}.png" alt="폼${n} ${label} 서식" loading="lazy" />
      <span>폼${n} · ${label}</span>
    </button>`).join("");
  grid.querySelectorAll(".mq-form-card").forEach((b) =>
    b.addEventListener("click", () => openMqEditor(null, Number(b.dataset.form))));
}

/** 작성본 목록을 읽어 🗂️ 견적서 목록에 합쳐 그린다. */
async function loadMqList() {
  try {
    const res = await fetch("/api/manual-quotes", { cache: "no-store" });
    const data = await res.json();
    mqList = data.quotes || [];
  } catch (_) {
    mqList = [];
  }
  renderQuoteHub();
}

async function deleteMq(id) {
  const rec = mqList.find((r) => r.id === id);
  if (!confirm(`작성본을 삭제할까요?\n${rec?.title || "(제목 없음)"}\n(이 작성본으로 만든 📥 보관 파일은 그대로 남습니다)`)) return;
  const res = await fetch(`/api/manual-quotes/${encodeURIComponent(id)}`, { method: "DELETE" }).catch(() => null);
  if (!res || !res.ok) {
    alert("삭제하지 못했습니다.");
    return;
  }
  if (mqCurrentId === id) mqCurrentId = "";
  loadMqList();
}

// ----- 작성 창: 고른 서식(폼1~8) 모양의 '종이' 위에서 바로 입력 -----
// 서식마다 제목 · 색 · 정보칸 · 열 머리글을 흉내 낸다(Excel 과 픽셀 단위로 같지는 않다 → 👁️ 미리보기가 실제 모양).
// 품목 행은 서식과 상관없이 같은 입력 클래스(.mq-cat/.mq-name/.mq-qty/.mq-price)를 쓴다.
// 견적처(customer_info)는 견적마다 따로 저장되고 Excel · PDF · 메일에 그대로 들어간다(견적정보 파일은 건드리지 않음).
let mqMeta = { title: "", quote_date: "", customer: { name: "", manager: "", phone: "", email: "", address: "" } };

// 열 키: no 번호 · cat 구분 · name 품명 · catname [구분] 품명 한 칸 · qty 수량 · unit 단가 · unitaux 단가(입력용, 서식엔 없음)
//        amount 금액(자동) · as 무상A/S(자동) · remark 비고(자동)
const MQ_PAPER = {
  1: { cols: ["no", "cat", "name", "qty", "unit", "amount"], heads: ["No", "구분", "품명", "수량", "단가", "금액"], th: "background:#1F4E79;color:#fff" },
  2: { cols: ["no", "cat", "name", "qty", "unit", "amount"], heads: ["No", "ITEM", "DESCRIPTION", "QTY", "RATE", "AMOUNT"], th: "background:#2C3E50;color:#fff", flat: true },
  3: { cols: ["catname", "qty", "unit", "amount"], heads: ["Description", "Qty", "Unit Price", "Amount"], th: "background:#D35400;color:#fff", flat: true, line: "#F0C9A8" },
  4: { cols: ["no", "cat", "name", "qty", "unit", "amount"], heads: ["No", "Component", "Specification", "Q'ty", "Unit", "Total"], th: "background:#27AE60;color:#fff", flat: true },
  5: { cols: ["catname", "qty", "unitaux", "amount"], heads: ["Item Description", "Qty", "단가 ✎", "Amount"], th: "background:#fff;color:#000;border-bottom:3px solid #34495E;text-align:left", flat: true },
  6: { cols: ["cat", "name", "qty", "unit", "amount", "as", "remark"], heads: ["부품 구분", "제조사 / 제품명 (상세 스펙)", "수량", "단가 (원)", "금액 (원)", "무상A/S", "비고"], th: "background:#F2F2F2;color:#000" },
  7: { cols: ["no", "cat", "name", "qty", "unitaux", "amount", "remark"], heads: ["No", "구 분", "부품 및 상세 사양", "수량", "단가 ✎", "금액", "비고"], th: "background:#D9E1F2;color:#000" },
  8: { cols: ["no", "cat", "name", "qty", "unit", "amount"], heads: ["NO", "품 목", "규격 및 상세 사양", "수 량", "단 가", "금 액"], th: "background:#1F4E79;color:#fff" },
};
const MQ_COL_WIDTH = { no: "6%", cat: "15%", qty: "7%", unit: "12%", unitaux: "12%", amount: "13%", as: "8%", remark: "11%" };
const MQ_VALID_NOTE = "▶ 견적유효기간 : 견적일로부터 24시간";

// excel_export._as_warranty_period / _spec_remark 와 같은 규칙(폼6 무상A/S, 폼6·7 비고 자동 표시용)
function mqWarranty(cat) {
  const c = (cat || "").toUpperCase();
  if (c.includes("CPU") || c.includes("메인보드") || c.includes("M.B")) return "3년";
  if (c.includes("그래픽") || c.includes("VGA") || c.includes("VIDEO")) return "3년";
  if (c.includes("SSD")) return "2~5년";
  if (c.includes("HDD")) return "2년";
  if (c.includes("파워") || c.includes("POWER")) return "5~7년";
  if (c.includes("쿨러") || c.includes("케이스") || c.includes("메모리") || c.includes("RAM")) return "1년";
  if (["조립", "공임", "기술", "소프트웨어"].some((k) => c.includes(k))) return "-";
  return "1년";
}

function mqRemark(cat, name) {
  const c = (cat || "").toUpperCase();
  const n = (name || "").toUpperCase();
  if (c.includes("RAM") || c.includes("메모리")) {
    if (n.includes("32")) return "총 32GB";
    if (n.includes("16")) return "총 16GB";
    if (n.includes("64")) return "총 64GB";
    return "";
  }
  if (c.includes("조립") || c.includes("공임")) return "초기불량 케어";
  if (c.includes("소프트웨어") || c.includes("윈도우") || n.includes("DSP")) return "정품 라이선스";
  return "";
}

function mqGet(path) {
  return path.split(".").reduce((o, k) => (o == null ? "" : o[k]), mqMeta) ?? "";
}

function mqSet(path, value) {
  const keys = path.split(".");
  const last = keys.pop();
  const obj = keys.reduce((o, k) => o[k], mqMeta);
  obj[last] = value;
}

/** 견적처 · 제목 · 날짜 입력칸(data-mq) 값을 mqMeta 와 맞춘다. except 는 지금 입력 중인 칸. */
function mqSyncBound(except = null) {
  document.querySelectorAll("#mqEditPane [data-mq]").forEach((el) => {
    if (el === except) return;
    const v = mqGet(el.dataset.mq);
    if (el.value !== v) el.value = v;
  });
  document.querySelectorAll("#mqEditPane [data-mq-text]").forEach((el) => {
    el.textContent = mqGet(el.dataset.mqText) || el.dataset.empty || "";
  });
}

function mqCustomerFromInfo() {
  const qi = quoteInfo || {};
  return {
    name: (qi.customer_name || "").trim(),
    manager: (qi.customer_manager || "").trim(),
    phone: (qi.customer_phone || "").trim(),
    email: (qi.customer_email || "").trim(),
    address: (qi.customer_address || "").trim(),
  };
}

/** 📇 거래처 불러오기 검색 칸 안내(거래처 수). 고르는 동작은 attachCustSearch. */
function renderMqCustPick() {
  const input = $("#mqCustPick");
  if (!input) return;
  input.placeholder = custList.length ? `거래처명 · 담당자 · 전화 검색 (${custList.length.toLocaleString("ko-KR")}곳)` : "저장된 거래처 없음";
}

/**
 * 📇 거래처 불러오기 검색 칸(새 견적 만들기 · 거래명세서): 입력하는 대로 📒 거래처 목록을 찾아(searchNavCustomers 와 같은 규칙)
 * 아래 목록에 보여 주고, 클릭 · Enter 로 고르면 onPick(거래처)을 부른다. 1,000곳이 넘는 목록을 드롭다운에서 찾지 않게.
 * inline: 검색 전용이 아니라 값을 적는 칸(attachCustNameInput)일 때. 목록은 body 에 띄운 것 하나(#custFloatDrop)를 같이 쓴다. 직접 입력할 때만 펼치고, 적은 글자는 지우지 않으며,
 * ↑↓ 로 고르지 않은 Enter 는 아무것도 바꾸지 않는다(새 상호를 적는 중일 수 있음).
 */
function attachCustSearch(input, onPick, { inline = false, search = searchNavCustomers } = {}) {
  if (!input || input.dataset.custSearch) return;
  input.dataset.custSearch = "1";
  let drop = inline ? $("#custFloatDrop") : null;
  if (!drop) {
    drop = document.createElement("div");
    drop.className = `nav-cust-drop cust-search-drop hidden${inline ? " cust-float-drop" : ""}`;
    drop.setAttribute("role", "listbox");
    if (inline) {
      drop.id = "custFloatDrop";
      drop.addEventListener("mousedown", (e) => e.preventDefault()); // 스크롤 막대를 눌러도 칸에서 포커스가 빠지지 않게
      document.body.append(drop);
    } else input.after(drop);
  }
  // 칸 바로 아래(자리가 모자라면 위)에 놓는다
  const place = () => {
    const r = input.getBoundingClientRect();
    const below = window.innerHeight - r.bottom - 8;
    const up = below < 180 && r.top > below;
    const width = Math.max(r.width, 300);
    drop.style.width = `${width}px`;
    drop.style.left = `${Math.max(4, Math.min(r.left, window.innerWidth - width - 8))}px`;
    drop.style.maxHeight = `${Math.min(420, up ? r.top - 8 : below)}px`;
    drop.style.top = up ? "auto" : `${r.bottom + 2}px`;
    drop.style.bottom = up ? `${window.innerHeight - r.top + 2}px` : "auto";
  };
  let items = [];
  let active = -1;
  const close = () => { hide(drop); items = []; active = -1; };
  const pick = (i) => {
    const c = items[i];
    if (!c) return;
    close();
    input.value = inline ? (c.name || "").trim() : "";
    input.blur();
    onPick(c);
  };
  const render = () => {
    const text = input.value.trim();
    if (inline && !text) { close(); return; }
    if (!text) {
      items = [];
      active = -1;
      drop.innerHTML = `<div class="ncd-hint">${custList.length ? `상호 · 담당자 · 전화번호로 검색합니다 (📒 거래처 ${custList.length.toLocaleString("ko-KR")}곳)` : "저장된 거래처가 없습니다 — ⚙️ 설정 → 📒 거래처에서 등록하세요"}</div>`;
      show(drop);
      return;
    }
    const { list, total } = search(text);
    if (inline && !list.length) { close(); return; }
    items = list;
    if (active >= items.length) active = items.length - 1;
    const rows = items.map((c, i) => {
      const sub = [c.manager, c.phone].filter(Boolean).join(" · ");
      return `<div class="ncd-row${i === active ? " active" : ""}" data-i="${i}"><strong>${escapeHtml((c.name || "").trim())}</strong>${sub ? `<span class="ncd-sub">${escapeHtml(sub)}</span>` : ""}</div>`;
    });
    const more = total > list.length ? `<div class="ncd-hint">${total.toLocaleString("ko-KR")}건 중 ${list.length}건 — 더 입력하면 좁혀집니다</div>` : "";
    const none = !list.length ? `<div class="ncd-hint">📒 거래처 목록에 '${escapeHtml(text)}'이(가) 없습니다</div>` : "";
    drop.innerHTML = none + rows.join("") + more;
    drop.querySelectorAll(".ncd-row").forEach((row) => {
      row.addEventListener("mousedown", (e) => e.preventDefault()); // 칸에서 포커스가 빠지지 않게
      row.addEventListener("click", (e) => { e.preventDefault(); pick(Number(row.dataset.i)); }); // label 안이면 칸에 다시 포커스가 가지 않게
    });
    if (inline) place();
    show(drop);
    drop.querySelector(".ncd-row.active")?.scrollIntoView({ block: "nearest" });
  };
  input.addEventListener("focus", async () => {
    if (!custListLoaded) await loadCustomers();
    if (!inline) render();
  });
  input.addEventListener("input", (e) => {
    if (inline && !e.isTrusted) return; // custFillForm 이 칸을 채우며 보낸 이벤트
    active = -1;
    render();
  });
  input.addEventListener("blur", inline ? close : () => setTimeout(close, 120));
  input.addEventListener("keydown", (e) => {
    if (inline && (e.isComposing || !items.length || drop.classList.contains("hidden"))) return; // 한글 조합 중 · 목록이 닫혀 있으면 보통 칸처럼
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!items.length) return;
      e.preventDefault();
      active = active < 0 && e.key === "ArrowUp" ? items.length - 1 : (active + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
      render();
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (inline && active < 0) { close(); return; }
      e.stopPropagation(); // 고르는 Enter 가 창의 저장(새 거래처 등록)으로 이어지지 않게
      if (items.length) pick(active >= 0 ? active : 0);
    } else if (e.key === "Escape") {
      e.stopPropagation(); // 창이 닫히지 않게 목록만 닫는다
      if (!inline) input.value = "";
      close();
    }
  });
}

// 창 · 종이를 스크롤하거나 창 크기를 바꾸면 띄운 목록이 칸에서 떨어지므로 닫는다
["scroll", "resize"].forEach((type) => window.addEventListener(type, (e) => {
  const drop = $("#custFloatDrop");
  if (drop && e.target !== drop && e.target.tagName !== "INPUT") hide(drop); // 긴 상호를 적을 때 칸 안이 밀리는 것은 제외
}, true));

/** 거래처명을 직접 적는 칸: 입력한 글자로 시작하는 거래처를 펼쳐 고르게 한다. 새 거래처명 칸을 만들면 이것을 붙인다. */
function attachCustNameInput(input, onPick) {
  attachCustSearch(input, onPick, { inline: true, search: searchCustomersByPrefix });
}

// ----- 종이(견적서 모양) 그리기 -----
function mqIn(path, ph = "", cls = "") {
  const type = path === "quote_date" ? "date" : "text";
  return `<input type="${type}" class="mqp-in ${cls}" data-mq="${path}" value="${escapeHtml(mqGet(path))}" placeholder="${escapeHtml(ph)}" />`;
}

function mqSup(key, fallback = "") {
  return `<span class="mqp-sup">${escapeHtml((quoteInfo?.[key] || "").trim() || fallback)}</span>`;
}

function mqTot(prefix = "", suffix = "") {
  return `<span data-mq-calc="total" data-prefix="${prefix}" data-suffix="${suffix}">${prefix}0${suffix}</span>`;
}

const MQ_CONTACT = () => `${mqIn("customer.phone", "연락처", "w-phone")} / ${mqIn("customer.email", "이메일", "w-email")}`;

function mqPaperTop(n) {
  const valid = `<div class="mqp-valid">${MQ_VALID_NOTE}</div>`;
  switch (n) {
    case 1:
      return `<div class="mqp-title" style="color:#1F4E79">견 &nbsp; 적 &nbsp; 서</div>
        <table class="mqp-grid mqp-info"><colgroup><col style="width:11%"><col style="width:39%"><col style="width:8%"><col style="width:11%"><col></colgroup>
          <tr><th>견 적 처</th><td>${mqIn("customer.name", "거래처 상호", "b")}</td><td class="mqp-gap"></td><th>공 급 자</th><td>${mqSup("supplier_name")}</td></tr>
          <tr><th>담 당 자</th><td>${mqIn("customer.manager", "담당자")}</td><td class="mqp-gap"></td><th>담 당 자</th><td>${mqSup("supplier_manager")}</td></tr>
          <tr><th>연 락 처</th><td>${MQ_CONTACT()}</td><td class="mqp-gap"></td><th>연 락 처</th><td>${mqSup("supplier_phone")}</td></tr>
          <tr><th>견 적 일</th><td>${mqIn("quote_date")}</td><td class="mqp-gap"></td><th>이 메 일</th><td>${mqSup("supplier_email")}</td></tr>
          <tr class="mqp-sum"><td colspan="2" class="c b">합계금액 (부가세포함)</td><td colspan="3" class="r big">${mqTot()}</td></tr>
        </table>${valid}`;
    case 2:
      return `<div class="mqp-flex"><div class="mqp-inv">INVOICE</div>
          <div class="mqp-right"><div class="mqp-supname">${mqSup("supplier_name")}</div>
            <div>Tel: ${mqSup("supplier_phone")} / 담당: ${mqSup("supplier_manager")}</div>
            <div>E-mail: ${mqSup("supplier_email")}</div>
            <div>DATE: ${mqIn("quote_date")}</div></div></div>
        <div class="b">BILL TO:</div>
        <div class="mqp-indent">${mqIn("customer.name", "거래처 상호", "b big w-name")}</div>
        <div class="mqp-indent">Attn: ${mqIn("customer.manager", "담당자", "w-mgr")} / Tel: ${mqIn("customer.phone", "연락처", "w-phone")} / E-mail: ${mqIn("customer.email", "이메일", "w-email")}</div>${valid}`;
    case 3:
      return `<div class="mqp-title l" style="color:#E67E22">PROJECT QUOTATION</div>
        <div class="mqp-box" style="border-color:#E67E22;background:#FDF2E9"><div class="mqp-box-l">
            <div class="b">To: ${mqIn("customer.name", "거래처 상호", "b w-name")} (${mqIn("customer.manager", "담당자", "w-mgr")} / ${mqIn("customer.phone", "연락처", "w-phone")} / ${mqIn("customer.email", "이메일", "w-email")})</div>
            <div>From: ${mqSup("supplier_name")} (${mqSup("supplier_manager")} / ${mqSup("supplier_phone")})</div>
            <div>E-mail: ${mqSup("supplier_email")}</div></div>
          <div class="mqp-box-r"><div class="mqp-muted">TOTAL ESTIMATE</div><div class="mqp-hero" style="color:#E67E22">${mqTot("₩ ")}</div></div></div>
        <div class="mqp-muted r">견적일 ${mqIn("quote_date")}</div>${valid}`;
    case 4:
      return `<div class="mqp-title" style="color:#27AE60">기술 명세 및 견적서 (Technical Proposal)</div>
        <div class="r">Date: ${mqIn("quote_date")} &nbsp;|&nbsp; Ref: 0</div>
        <table class="mqp-grid mqp-greenbox"><colgroup><col style="width:66%"><col></colgroup>
          <tr><td class="b">수신 (To) : ${mqIn("customer.name", "거래처 상호", "b w-name")} - ${mqIn("customer.manager", "담당자", "w-mgr")} 귀하 (${mqIn("customer.phone", "연락처", "w-phone")} / ${mqIn("customer.email", "이메일", "w-email")})</td><td class="c mqp-muted b">총 견적금액</td></tr>
          <tr><td>발신 (From): ${mqSup("supplier_name")} - ${mqSup("supplier_manager")} (${mqSup("supplier_phone")} / ${mqSup("supplier_email")})</td><td class="c mqp-hero" style="color:#27AE60">${mqTot("", " 원")}</td></tr>
        </table>${valid}`;
    case 5:
      return `<div class="mqp-title" style="color:#34495E">견 적 (ESTIMATE)</div>
        <div class="mqp-flex"><div class="b">To: ${mqIn("customer.name", "거래처 상호", "b w-name")} (${mqIn("customer.manager", "담당자", "w-mgr")} / ${mqIn("customer.phone", "연락처", "w-phone")} / ${mqIn("customer.email", "이메일", "w-email")})</div>
          <div>Date: ${mqIn("quote_date")}</div></div>${valid}`;
    case 6:
      return `<div class="mqp-banner" style="background:#1F4E79">조 립 &nbsp; 컴 퓨 터 &nbsp; 견 적 서</div>
        <div class="mqp-sec">1. 견적 개요 및 판매자 정보</div>
        <table class="mqp-grid mqp-info"><colgroup><col style="width:13%"><col style="width:41%"><col style="width:11%"><col></colgroup>
          <tr><th>견적 일자</th><td>${mqIn("quote_date")}</td><th>상 호 명</th><td>${mqSup("supplier_name")}</td></tr>
          <tr><th>고 객 명</th><td>${mqIn("customer.name", "거래처 상호", "b")}</td><th>대 표 자</th><td>${mqSup("supplier_manager")}</td></tr>
          <tr><th>담 당 자</th><td>${mqIn("customer.manager", "담당자")}</td><th>연 락 처</th><td>${mqSup("supplier_phone")}</td></tr>
          <tr><th>연 락 처</th><td>${MQ_CONTACT()}</td><th>이 메 일</th><td>${mqSup("supplier_email")}</td></tr>
          <tr><th>용 &nbsp; &nbsp; 도</th><td class="mqp-muted">□ 게이밍 &nbsp; □ 사무/인터넷 &nbsp; □ 영상편집</td><th>매장주소</th><td>${mqSup("supplier_address")}</td></tr>
        </table>
        <div class="mqp-sec">2. 조립 부품 세부 견적 내역</div>`;
    case 7:
      return `<div class="mqp-title" style="color:#1F4E79">견 &nbsp; &nbsp; 적 &nbsp; &nbsp; 서</div>
        <div class="mqp-sub">Estimate &nbsp;| &nbsp;Philippians 4:13 &nbsp;I can do all this through him who gives me strength.</div>
        <div class="mqp-flex top"><div class="mqp-lines">
            <div class="b">견적일 : ${mqIn("quote_date")}</div>
            <div class="b big">수 &nbsp;신 : ${mqIn("customer.name", "거래처 상호", "b big w-name")} (${mqIn("customer.manager", "담당자", "w-mgr")})</div>
            <div>연락처 : ${mqIn("customer.phone", "연락처", "w-phone")}</div>
            <div>이메일 : ${mqIn("customer.email", "이메일", "w-email")}</div>
            <div>아래와 같이 견적하여 드립니다.</div></div>
          <table class="mqp-grid mqp-info mqp-sup7"><colgroup><col style="width:28%"><col></colgroup>
            <tr><th>상 &nbsp; 호</th><td>${mqSup("supplier_name")} <small>(대표: ${mqSup("supplier_manager")})</small></td></tr>
            <tr><th>등록번호</th><td>${mqSup("supplier_business_number")}</td></tr>
            <tr><th>연 락 처</th><td>${mqSup("supplier_phone")}</td></tr>
            <tr><th>이 메 일</th><td>${mqSup("supplier_email")}</td></tr>
            <tr><th>주 &nbsp; 소</th><td>${mqSup("supplier_address")}</td></tr></table></div>
        <table class="mqp-grid mqp-items"><colgroup><col style="width:6%"><col style="width:17%"><col><col style="width:7%"><col style="width:13%"><col style="width:15%"></colgroup>
          <thead><tr>${["No", "구분/품명", "상세 모델명", "수량", "공급가(원)", "합계(VAT포함)"].map((h) => `<th style="background:#61D1C6;color:#fff">${h}</th>`).join("")}</tr></thead>
          <tbody><tr><td class="c">1</td><td class="c b">데스크탑 컴퓨터</td><td>${mqIn("title", "견적 제목 (모델명)")}</td><td class="c">1</td><td class="r" data-mq-calc="supply">0</td><td class="r b">${mqTot()}</td></tr>
            <tr class="mqp-sum"><td colspan="4" class="c b">합 &nbsp; 계 (VAT 포함)</td><td colspan="2" class="r b big">${mqTot("₩ ")}</td></tr></tbody></table>
        <div class="mqp-note b">■ 납품/보증: 발주 후 3~7일 이내 납품 | 모든 신품 하드웨어 1년 무상 보증 (당사 구매 제품 무상 점검 지원)</div>
        <div class="mqp-banner sm" style="background:#2E75B6">【 제 품 &nbsp; 상 세 &nbsp; S P E C 】</div>`;
    case 8:
      return `<div class="mqp-title" style="color:#1F4E79">견 &nbsp; &nbsp; 적 &nbsp; &nbsp; 서</div>
        <table class="mqp-grid mqp-info"><colgroup><col style="width:8%"><col style="width:42%"><col style="width:6%"><col style="width:11%"><col></colgroup>
          <tr><th>상 호</th><td>${mqIn("customer.name", "거래처 상호", "b")}</td><th rowspan="5" class="mqp-vert">공<br>급<br>자</th><th>등록번호</th><td>${mqSup("supplier_business_number")}</td></tr>
          <tr><th>담 당</th><td>${mqIn("customer.manager", "담당자", "w-mgr")} 귀하</td><th>상 &nbsp; 호</th><td>${mqSup("supplier_name")} <small>(대표: ${mqSup("supplier_manager")})</small></td></tr>
          <tr><th>연락처</th><td>${MQ_CONTACT()}</td><th>사 업 장</th><td>${mqSup("supplier_address")}</td></tr>
          <tr><th>내 용</th><td>${mqIn("title", "견적 제목 (비우면 '컴퓨터 견적')")}</td><th>연 락 처</th><td>${mqSup("supplier_phone")}</td></tr>
          <tr><th>일 자</th><td>${mqIn("quote_date")}</td><th>이 메 일</th><td>${mqSup("supplier_email")}</td></tr>
          <tr class="mqp-sum"><td colspan="2" class="c b" style="background:#E7E6E6">합계금액 (VAT 포함)</td><td colspan="3" class="r b big" style="color:#1F4E79">${mqTot("₩ ")}</td></tr>
        </table>`;
    default:
      return "";
  }
}

function mqPaperBottom(n, ncol) {
  const sumRow = (label, labelSpan, prefix = "") =>
    `<tr class="mqp-sum"><td colspan="${labelSpan}" class="c b">${label}</td><td colspan="${ncol - labelSpan}" class="r b big">${mqTot(prefix)}</td><td class="mqp-x"></td></tr>`;
  const right = (label, value, cls = "") =>
    `<tr class="mqp-flat-sum ${cls}"><td colspan="${ncol - 1}" class="r b">${label}</td><td class="r b">${value}</td><td class="mqp-x"></td></tr>`;
  const bank = quoteInfo?.bank_account ? `<div class="mqp-note mqp-muted">■ 입금 계좌 : ${escapeHtml([quoteInfo.bank_name, quoteInfo.bank_account].filter(Boolean).join(" "))}${quoteInfo.bank_holder ? ` (예금주 : ${escapeHtml(quoteInfo.bank_holder)})` : ""}</div>` : "";
  switch (n) {
    case 1:
      return { foot: sumRow("합계 (VAT 포함)", ncol - 1), after: `<div class="mqp-note b" style="color:#000080">※ 윈도우, 오피스 별도 · 기술지원비 별도청구</div>${bank}` };
    case 2:
      return { foot: right("SUBTOTAL", mqTot()) + right("TAX (VAT)", "Included") + right("TOTAL DUE", mqTot(), "big"), after: `${bank}<div class="mqp-note c" style="font-style:italic">Thank you for your business!</div>` };
    case 3:
    case 4:
      return { foot: "", after: `<div class="mqp-note mqp-muted">※ 윈도우, 오피스 별도 · 기술지원비 별도청구</div>${bank}` };
    case 5:
      return { foot: right("TOTAL", mqTot(), "big navy"), after: `${bank}<div class="mqp-note c">${mqSup("supplier_name")} / 담당: ${mqSup("supplier_manager")} / Tel: ${mqSup("supplier_phone")} / E-mail: ${mqSup("supplier_email")}</div>` };
    case 6:
      return { foot: sumRow("합 계 금 액 (VAT 포함)", 4, "₩ "), after: `<div class="mqp-sec">3. 유의사항 및 안내사항</div>
        <div class="mqp-note mqp-muted">1) 본 견적서는 발행일로부터 3일간 유효하며, 부품 시장 시세 변동에 따라 단가가 변경될 수 있습니다.<br>2) 모든 부품은 100% 정품/새제품만 사용하며, 조립 완료 후 남은 정품 박스 및 구성품은 모두 함께 제공해 드립니다.<br>3) 무상 A/S 기간은 부품 제조사/수입사 기준이며, 매장 자체 초기불량 보증 기간은 구매일로부터 14일입니다.<br>4) 결제 방식: 현금영수증 및 세금계산서 발행 가능 (계좌입금 / 카드결제 동일)</div>${bank}` };
    case 7:
      return { foot: "", after: `<div class="mqp-note b">※ 제품 발주시 아래 발주확인 란 작성 후 회신 바랍니다.</div>
        <div class="mqp-flex"><span>발주 일자 : &nbsp; &nbsp; 년 &nbsp; 월 &nbsp; 일</span><span>상호/성명 : <span data-mq-text="customer.name"></span></span><span>서명/직인 : &nbsp; &nbsp; &nbsp; (인)</span></div>${bank}
        <div class="mqp-note c mqp-muted">영업담당: ${mqSup("supplier_manager")} / Tel: ${mqSup("supplier_phone")} / E-mail: ${mqSup("supplier_email")}</div>` };
    case 8:
      return { foot: sumRow("TOTAL (부가세 포함)", ncol - 1, "₩ "), after: `<div class="mqp-note b">■ 첨부 및 안내사항</div><div class="mqp-note">1. 납품일자 : 기간 협의 &nbsp; | &nbsp; 2. 유효기간 : 견적일로부터 7일<br>3. 결제조건 : 선결제 (세금계산서 발행)</div>${bank}` };
    default:
      return { foot: "", after: "" };
  }
}

/** 고른 서식 모양으로 종이 전체를 다시 그린다. items 는 지금까지 입력한 품목(빈 행 포함 가능). */
function renderMqPaper(items = []) {
  const paper = $("#mqPaper");
  if (!paper) return;
  const n = Number($("#mqForm")?.value) || 1;
  const cfg = MQ_PAPER[n];
  const ncol = cfg.cols.length;
  const { foot, after } = mqPaperBottom(n, ncol);
  paper.className = `mq-paper mqp-f${n}${cfg.flat ? " mqp-flat" : ""}`;
  paper.style.setProperty("--mqp-line", cfg.line || "#dddddd");
  paper.innerHTML = `${mqPaperTop(n)}
    <table class="mqp-grid mqp-items mqp-rows"><colgroup>${cfg.cols.map((c) => `<col${MQ_COL_WIDTH[c] ? ` style="width:${MQ_COL_WIDTH[c]}"` : ""}>`).join("")}<col style="width:26px"></colgroup>
      <thead><tr>${cfg.heads.map((h, i) => `<th style="${cfg.th}"${cfg.cols[i] === "unitaux" ? ' class="mqp-aux-h" title="이 서식에는 단가 열이 없습니다. 금액(수량×단가) 계산용 입력칸입니다"' : ""}>${h}</th>`).join("")}<th class="mqp-x"></th></tr></thead>
      <tbody id="mqItemsTbody"></tbody>
      ${foot ? `<tfoot>${foot}</tfoot>` : ""}
    </table>
    <div class="mqp-addrow"><button type="button" id="mqBtnAddRow" class="btn btn-xs btn-outline" title="품목 행을 하나 더 추가합니다 (최대 ${MQ_MAX_ROWS}행)">＋ 행추가</button></div>
    ${after}`;
  paper.querySelectorAll('[data-mq="customer.name"]').forEach((el) => attachCustNameInput(el, (c) => mqApplyCustomer(c)));
  $("#mqBtnAddRow").addEventListener("click", () => {
    const cur = getMqItems({ keepEmpty: true });
    if (cur.length >= MQ_MAX_ROWS) return;
    cur.push({ category: "", name: "", qty: 1, unit_price: 0 });
    renderMqRows(cur);
  });
  renderMqRows(items);
  mqSyncBound();
}

function renderMqRows(items = []) {
  const tbody = $("#mqItemsTbody");
  if (!tbody) return;
  const cfg = MQ_PAPER[Number($("#mqForm")?.value) || 1];
  const rows = items.map((it) => ({ ...it }));
  while (rows.length < MQ_MIN_ROWS) rows.push({ category: "", name: "", qty: 1, unit_price: 0 });
  const cell = (key, it, idx) => {
    const filled = it.name || it.unit_price;
    const cat = `<input type="text" class="mqp-in mq-cat" value="${escapeHtml(it.category || "")}" placeholder="구분" />`;
    const name = `<input type="text" class="mqp-in mq-name" value="${escapeHtml(it.name || "")}" placeholder="품명 / 상세 모델명" />`;
    const price = `<input type="text" inputmode="numeric" class="mqp-in mq-price r" value="${it.unit_price ? mqFmt(it.unit_price) : ""}" placeholder="0" />`;
    switch (key) {
      case "no": return `<td class="c">${idx + 1}</td>`;
      case "cat": return `<td class="mqp-cat">${cat}</td>`;
      case "name": return `<td>${name}</td>`;
      case "catname": return `<td><div class="mqp-catname">[${cat}] ${name}</div></td>`;
      case "qty": return `<td><input type="text" inputmode="numeric" class="mqp-in mq-qty c" value="${filled ? (it.qty || 1) : ""}" placeholder="1" /></td>`;
      case "unit": return `<td>${price}</td>`;
      case "unitaux": return `<td class="mqp-aux">${price}</td>`;
      case "amount": return `<td class="r mq-amount"></td>`;
      case "as": return `<td class="c mqp-auto mq-as"></td>`;
      case "remark": return `<td class="c mqp-auto mq-remark"></td>`;
      default: return "<td></td>";
    }
  };
  tbody.innerHTML = rows.slice(0, MQ_MAX_ROWS).map((it, idx) =>
    `<tr class="mq-row">${cfg.cols.map((k) => cell(k, it, idx)).join("")}<td class="mqp-x"><button type="button" class="mqp-del" data-idx="${idx}" title="이 행 삭제">삭제</button></td></tr>`).join("");
  const addBtn = $("#mqBtnAddRow");
  if (addBtn) addBtn.disabled = rows.length >= MQ_MAX_ROWS;
  calcMqTotal();
}

function getMqItems({ keepEmpty = false } = {}) {
  const items = [...document.querySelectorAll("#mqItemsTbody .mq-row")].map((tr) => ({
    category: tr.querySelector(".mq-cat").value.trim(),
    name: tr.querySelector(".mq-name").value.trim(),
    qty: Math.max(1, Number(mqDigits(tr.querySelector(".mq-qty").value)) || 1),
    unit_price: mqSigned(tr.querySelector(".mq-price").value),
  }));
  return keepEmpty ? items : items.filter((it) => it.name);
}

function calcMqTotal() {
  let total = 0;
  document.querySelectorAll("#mqItemsTbody .mq-row").forEach((tr) => {
    const qty = Math.max(1, Number(mqDigits(tr.querySelector(".mq-qty").value)) || 1);
    const price = mqSigned(tr.querySelector(".mq-price").value);
    const cat = tr.querySelector(".mq-cat").value.trim();
    const named = tr.querySelector(".mq-name").value.trim();
    const amount = named || price ? qty * price : 0;
    tr.querySelector(".mq-amount").textContent = named || price ? mqFmt(amount) : "";
    const as = tr.querySelector(".mq-as");
    if (as) as.textContent = named ? mqWarranty(cat) : "";
    const remark = tr.querySelector(".mq-remark");
    if (remark) remark.textContent = named ? mqRemark(cat, named) : "";
    if (named) total += amount;
  });
  document.querySelectorAll("#mqPaper [data-mq-calc='total']").forEach((el) => {
    el.textContent = `${el.dataset.prefix || ""}${mqFmt(total)}${el.dataset.suffix || ""}`;
  });
  document.querySelectorAll("#mqPaper [data-mq-calc='supply']").forEach((el) => {
    el.textContent = mqFmt(Math.round(total / 1.1)); // excel_export 폼7 공급가 = round(합계 / 1.1)
  });
  return total;
}

function getMqPayloadQuote() {
  return {
    id: mqCurrentId,
    form: Number($("#mqForm").value) || 1,
    title: (mqMeta.title || "").trim(),
    quote_date: mqMeta.quote_date,
    customer_info: { ...mqMeta.customer },
    items: getMqItems(),
  };
}

function syncMqHeader() {
  const n = Number($("#mqForm")?.value) || 1;
  $("#mqTitle").textContent = `${mqArchive ? "📥 견적서 보기 · 수정" : "📝 새 견적 만들기"} — 폼${n} (${EXCEL_FORM_LABELS[n]})`;
  const badge = $("#mqStatusBadge");
  if (badge) badge.textContent = mqArchive ? (mqArchive.in_place ? "보관 견적서" : "보관 견적서 (수정하면 작성본으로 저장)") : mqCurrentId ? "저장된 견적 수정 중" : "새 견적";
}

// 📥 보관 견적서를 열었을 때 { id, in_place, rev, reason, warnings }. 작성본 · 새 견적이면 null.
// in_place 면 💾 저장이 그 보관 파일을 바꾸고, 아니면 고친 내용을 📝 작성본으로 따로 저장한다.
let mqArchive = null;
let mqSnapshot = "";

function mqState() {
  return JSON.stringify([getMqPayloadQuote(), $("#mqUnitPrice").checked]);
}

function mqDirty() {
  return mqState() !== mqSnapshot;
}

function renderMqNotice() {
  const box = $("#mqNotice");
  $("#mqBtnExcel").classList.toggle("hidden", !mqArchive);
  $("#mqPreviewBack").textContent = mqArchive && !mqArchive.in_place ? "✏️ 수정하기" : "⬅ 편집으로";
  box.classList.toggle("hidden", !mqArchive);
  if (!mqArchive) return;
  const text = mqArchive.in_place
    ? "📥 보관 견적서입니다. 고친 뒤 💾 저장하면 이 견적서가 바뀝니다(처음 파일은 보관 폴더의 '원본'에 남음). 공급자 · 계좌는 지금 🧩 견적요소 값으로 다시 찍힙니다."
    : `📥 ${mqArchive.reason} 고쳐서 💾 저장하면 📝 작성본으로 따로 저장되고, 이 파일은 그대로 둡니다.`;
  box.innerHTML = escapeHtml(text) + (mqArchive.warnings || []).map((w) => `<p class="fb-warn">⚠️ ${escapeHtml(w)}</p>`).join("");
}

/** 보관 견적서를 내보내기 전: 고친 것이 있으면 저장할지 묻는다. 계속해도 되면 true */
async function mqArchiveReady() {
  if (!mqDirty()) return true;
  if (!confirm("고친 내용을 저장한 뒤 계속할까요?")) return false;
  return saveMq({ quiet: true });
}

/** rec 이 있으면 저장된 견적을 열고, 없으면 form 서식으로 빈 견적을 연다. 견적처 기본값은 견적정보에 지정된 거래처.
 *  archive(서버 archive_edit.load 결과)를 주면 보관 견적서로 연다 — 견적처가 비어 있어도 지금 견적처로 채우지 않는다. */
async function openMqEditor(rec, form = 1, archive = null) {
  mqArchive = archive;
  const sel = $("#mqForm");
  if (sel && !sel.childElementCount) {
    sel.innerHTML = Object.entries(EXCEL_FORM_LABELS).map(([n, l]) => `<option value="${n}">폼${n} · ${l}</option>`).join("");
  }
  mqCurrentId = archive ? "" : rec?.id || "";
  sel.value = String(rec?.form || form || 1);
  const saved = rec?.customer_info;
  mqMeta = {
    title: rec?.title || "",
    quote_date: rec?.quote_date || new Date().toLocaleDateString("sv-SE"), // YYYY-MM-DD (로컬 날짜)
    // 예전 저장본(견적처 칸 없음)은 견적정보의 견적처로 연다
    customer: archive ? { ...saved } : saved && Object.values(saved).some((v) => String(v || "").trim()) ? { ...mqCustomerFromInfo(), ...saved } : mqCustomerFromInfo(),
  };
  $("#mqUnitPrice").checked = archive ? archive.show_prices : showUnitPrices;
  renderMqPaper(rec?.items || []);
  showMqEdit();
  syncMqHeader();
  renderMqNotice();
  mqSnapshot = mqState();
  renderMqCustPick();
  show(mqModal);
  $("#mqQuoteTitle").focus();
  if (!custList.length) {
    await loadCustomers();
    renderMqCustPick();
  }
}

function mqApplyCustomer(c) {
  mqMeta.customer = {
    name: (c?.name || "").trim(),
    manager: (c?.manager || "").trim(),
    phone: (c?.phone || "").trim(),
    email: (c?.email || "").trim(),
    address: (c?.address || "").trim(),
  };
  mqSyncBound();
  renderMqCustPick();
}

async function saveMqCustomer() {
  const data = { ...mqMeta.customer };
  if (!data.name) {
    alert("견적처 상호를 먼저 입력하세요.");
    return;
  }
  try {
    const res = await postJsonRaw("/api/customers", data);
    if (!res.ok) throw new Error(res.data?.detail || "거래처 저장에 실패했습니다.");
  } catch (e) {
    alert("거래처 저장 오류: " + e.message);
    return;
  }
  await loadCustomers();
  renderMqCustPick();
  alert(`📒 '${data.name}' 거래처를 목록에 저장했습니다.`);
}

// 종이 · 상단 칸 입력을 한 곳에서 받는다(다시 그려도 리스너가 남도록 위임)
$("#mqEditPane")?.addEventListener("input", (e) => {
  const el = e.target;
  if (el.dataset?.mq) {
    mqSet(el.dataset.mq, el.value);
    mqSyncBound(el);
    if (el.dataset.mq === "customer.name") renderMqCustPick();
    return;
  }
  if (el.classList.contains("mq-price")) {
    const neg = /^\s*-/.test(el.value);
    const d = mqDigits(el.value).slice(0, 12);
    el.value = d ? (neg ? "-" : "") + mqFmt(Number(d)) : neg ? "-" : "";
  } else if (el.classList.contains("mq-qty")) {
    el.value = mqDigits(el.value).slice(0, 4);
  }
  if (el.closest("#mqItemsTbody")) calcMqTotal();
});
$("#mqEditPane")?.addEventListener("click", (e) => {
  const del = e.target.closest(".mqp-del");
  if (!del) return;
  const cur = getMqItems({ keepEmpty: true });
  cur.splice(Number(del.dataset.idx), 1);
  renderMqRows(cur);
});
attachCustSearch($("#mqCustPick"), (c) => mqApplyCustomer(c));
// 📒 거래처 탭 상호명 칸: 고르면 목록 행을 누른 것처럼 상세정보에 불러온다
attachCustNameInput($("#qiCustomerName"), (c) => {
  custFillForm(c);
  qiSetStatus(`'${c.name}' 불러옴 — 고친 뒤 📒 거래처 목록에만 저장, 견적서에 쓰려면 💾 저장을 누르세요.`);
});
// ➕ 새 거래처 등록 · ✏️ 수정 창의 상호 칸: 이미 있는 거래처를 고르면 그 거래처 수정으로 바꾼다
attachCustNameInput($("#ncrName"), (c) => openNavCustReg((c.name || "").trim(), c));
$("#mqCustReset")?.addEventListener("click", () => mqApplyCustomer(mqCustomerFromInfo()));
$("#mqCustSave")?.addEventListener("click", saveMqCustomer);

function closeMqEditor() {
  if (mqArchive && mqDirty() && !confirm("고친 내용을 저장하지 않고 닫을까요?")) return;
  mqArchive = null;
  mqPreviewSeq += 1;
  hide(mqModal);
}

async function saveMq({ quiet = false } = {}) {
  const quote = getMqPayloadQuote();
  if (!quote.items.length) {
    alert("품목을 한 줄 이상 입력하세요(품명이 빈 줄은 저장되지 않습니다).");
    return false;
  }
  showBusy("견적 저장 중…");
  if (mqArchive?.in_place) {
    try {
      const res = await fetch(`/api/quotes/archive/${encodeURIComponent(mqArchive.id)}/content`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: mqExcelBody(quote, { rev: mqArchive.rev }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `저장 실패 (${res.status})`);
      mqArchive.rev = data.rev;
      mqArchive.warnings = [];
      mqSnapshot = mqState();
      renderMqNotice();
      loadQuoteArchive();
    } catch (e) {
      alert("저장 오류: " + e.message);
      return false;
    } finally {
      hideBusy();
    }
    if (!quiet) alert("✔ 보관 견적서를 저장했습니다.");
    return true;
  }
  try {
    const res = await postJsonRaw("/api/manual-quotes", quote);
    if (!res.ok) throw new Error(res.data?.detail || `저장 실패 (${res.status})`);
    mqCurrentId = res.data.quote.id;
    mqArchive = null; // 올린 파일을 고쳐 저장했으면 이제부터 📝 작성본이다
    renderMqNotice();
    mqSnapshot = mqState();
    syncMqHeader();
    loadMqList();
  } catch (e) {
    alert("저장 오류: " + e.message);
    return false;
  } finally {
    hideBusy();
  }
  if (!quiet) alert("✔ 견적을 저장했습니다. ⚙️ 설정 → 🗂️ 견적서 목록(📝 작성본)에서 다시 열 수 있습니다.");
  return true;
}

function mqExcelBody(quote, extra = {}) {
  return JSON.stringify({ quote, unitprice: $("#mqUnitPrice")?.checked === false ? 0 : 1, ...extra });
}

async function downloadMq(fmt, rec) {
  if (!rec && mqArchive && (mqArchive.in_place || !mqDirty())) {
    const id = mqArchive.id;
    if (await mqArchiveReady()) await downloadDoc({ kind: "archive", id }, fmt);
    return;
  }
  const quote = rec || getMqPayloadQuote();
  if (!quote.items?.length) {
    alert("품목을 한 줄 이상 입력하세요.");
    return;
  }
  const n = quote.form || 1;
  await downloadWithBusy("/api/manual-quotes/excel", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: mqExcelBody(quote, fmt === "xlsx" ? { archive: 1 } : { [fmt]: 1 }), // 보관함에는 Excel 만 남긴다
  }, `견적서_폼${n}.${fmt}`, `폼${n} ${EXCEL_FORM_LABELS[n]} 견적서 ${FMT_LABELS[fmt]} 만드는 중…`);
}

async function emailMq(rec) {
  if (!rec && mqArchive && (mqArchive.in_place || !mqDirty())) {
    const id = mqArchive.id;
    if (await mqArchiveReady()) await mailDoc({ kind: "archive", id });
    return;
  }
  const quote = rec || getMqPayloadQuote();
  if (!quote.items?.length) {
    alert("품목을 한 줄 이상 입력하세요.");
    return;
  }
  showBusy("견적서를 첨부한 메일 준비 중…");
  let data;
  try {
    const res = await fetch("/api/manual-quotes/excel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: mqExcelBody(quote, { email: 1, archive: 1 }),
    });
    data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `메일 준비 실패 (${res.status})`);
  } catch (e) {
    alert("이메일 오류: " + e.message);
    return;
  } finally {
    hideBusy();
  }
  openMailDraft(data);
}

function showMqEdit() {
  mqPreviewSeq += 1;
  show($("#mqEditPane"));
  hide($("#mqPreviewPane"));
}

/** 올린 파일 등 앱 서식이 아닌 보관 견적서: 보관된 파일의 실제 모양(PDF)을 이 창 안에 보여 준다. */
function showMqOriginal() {
  const { id, filename } = mqArchive;
  return showMqPdf(filename || "보관 견적서", () => fetch("/api/doc/download", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind: "archive", id, fmt: "pdf" }),
  }));
}

/** 고른 서식으로 만든 견적서 PDF 를 이 창 안에 띄운다(새 창을 열지 않는다). */
async function previewMq() {
  if (mqArchive && !mqArchive.in_place && !mqDirty()) {
    await showMqOriginal();
    return;
  }
  const quote = getMqPayloadQuote();
  if (!quote.items.length) {
    alert("품목을 한 줄 이상 입력하세요.");
    return;
  }
  const n = quote.form;
  const inPlace = mqArchive?.in_place;
  await showMqPdf(`폼${n} (${EXCEL_FORM_LABELS[n]}) 미리보기 — 인쇄는 미리보기 안의 🖨️ 버튼으로 합니다`, () => fetch(
    inPlace ? `/api/quotes/archive/${encodeURIComponent(mqArchive.id)}/content` : "/api/manual-quotes/excel", {
      method: inPlace ? "PUT" : "POST",
      headers: { "Content-Type": "application/json" },
      body: mqExcelBody(quote, { pdf: 1 }),
    }));
}

async function showMqPdf(label, request) {
  const seq = ++mqPreviewSeq;
  $("#mqPreviewLabel").textContent = label;
  const view = $("#mqPreviewView");
  view.innerHTML = `<div class="fg-detail-msg">⏳ 견적서를 만드는 중… (Excel → PDF)</div>`;
  hide($("#mqEditPane"));
  show($("#mqPreviewPane"));
  showBusy("견적서 미리보기 만드는 중…");
  try {
    const res = await request();
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `미리보기 실패 (${res.status})`);
    }
    const blob = await res.blob();
    if (seq !== mqPreviewSeq) return; // 그 사이 편집으로 돌아갔거나 창을 닫았다
    if (mqPreviewUrl) URL.revokeObjectURL(mqPreviewUrl);
    mqPreviewUrl = URL.createObjectURL(blob);
    view.innerHTML = `<iframe class="fg-pdf" src="${mqPreviewUrl}#view=FitH" title="견적서 미리보기"></iframe>`;
  } catch (e) {
    if (seq === mqPreviewSeq) {
      view.innerHTML = `<div class="fg-detail-msg fg-detail-err">⚠️ 미리보기를 만들지 못했습니다: ${escapeHtml(e.message)}<br>📥 내려받기(Excel · CSV) · ✉️ 이메일은 그대로 쓸 수 있습니다.</div>`;
    }
  } finally {
    hideBusy();
  }
}

// 서식을 바꾸면 입력한 품목 · 견적처를 그대로 둔 채 종이 모양만 바꾼다
$("#mqForm")?.addEventListener("change", () => {
  const items = getMqItems({ keepEmpty: true });
  syncMqHeader();
  showMqEdit();
  renderMqPaper(items);
});
$("#mqBtnNew")?.addEventListener("click", () => {
  if (confirm("지금 서식으로 빈 견적을 새로 쓸까요? (저장하지 않은 내용은 지워집니다)")) openMqEditor(null, Number($("#mqForm").value));
});
$("#mqBtnSave")?.addEventListener("click", () => saveMq());
$("#mqBtnSale")?.addEventListener("click", (e) => sendToSales(e.currentTarget, async () => {
  if (mqArchive && (mqArchive.in_place || !mqDirty())) {
    const id = mqArchive.id;
    return (await mqArchiveReady()) && { kind: "archive", id };
  }
  return (await saveMq({ quiet: true })) && { kind: "manual", id: mqCurrentId };
}));
$("#mqBtnExcel")?.addEventListener("click", async () => {
  const id = mqArchive?.id;
  if (!id || (mqArchive.in_place && !(await mqArchiveReady()))) return;
  await qaOpenFile(id);
});
$("#mqBtnPreview")?.addEventListener("click", previewMq);
$("#mqPreviewBack")?.addEventListener("click", showMqEdit);
$("#mqBtnDownload")?.addEventListener("click", (e) => openFormatMenu(e.currentTarget, (fmt) => downloadMq(fmt)));
$("#mqBtnEmail")?.addEventListener("click", () => emailMq());
$("#mqClose")?.addEventListener("click", closeMqEditor);
loadMqList(); // 🗂️ 견적서 탭의 건수 표시

// ---------- 독립 창 계산기 ----------
const CALC_POPUP_NAME = "quoteCalcPopup";
const CALC_POPUP_W = 280;
const CALC_POPUP_H = 540;
let calcWin = null;

function calcPopupPos() {
  const availLeft = window.screen.availLeft || 0;
  const availTop = window.screen.availTop || 0;
  const availW = window.screen.availWidth || window.screen.width;
  const availH = window.screen.availHeight || window.screen.height;
  let left = Math.round((window.screenX || 0) + (window.outerWidth || 0) + 8);
  let top = Math.round((window.screenY || 0) + 72);
  if (left + CALC_POPUP_W > availLeft + availW) left = availLeft + availW - CALC_POPUP_W - 8;
  if (left < availLeft) left = availLeft + 8;
  if (top + CALC_POPUP_H > availTop + availH) top = availTop + availH - CALC_POPUP_H - 8;
  if (top < availTop) top = availTop + 8;
  return { left, top, width: CALC_POPUP_W, height: CALC_POPUP_H };
}

function closeCalcWindow() {
  try {
    if (calcWin && !calcWin.closed) calcWin.close();
  } catch (_) {}
  calcWin = null;
}

function placeCalcWindow(win, pos) {
  if (!win || win.closed) return;
  try {
    win.resizeTo(pos.width, pos.height);
    win.moveTo(pos.left, pos.top);
  } catch (_) {}
}

async function openCalcWindow() {
  const pos = calcPopupPos();
  try {
    const res = await fetch("/api/calc/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...pos, theme: currentTheme() }),
    });
    if (res.ok) return;
  } catch (_) {}
  if (calcWin && !calcWin.closed) {
    try { calcWin.focus(); } catch (_) {}
    return;
  }
  const features = [
    "popup=true",
    "width=" + pos.width,
    "height=" + pos.height,
    "left=" + pos.left,
    "top=" + pos.top,
    "resizable=yes",
    "scrollbars=no",
  ].join(",");
  const win = window.open("/calc", CALC_POPUP_NAME, features);
  if (!win || win === window) {
    alert("계산기 창이 차단되었습니다. 브라우저에서 이 사이트의 팝업을 허용해 주세요.");
    return;
  }
  calcWin = win;
  placeCalcWindow(win, pos);
  try { calcWin.focus(); } catch (_) {}
}

$("#btnOpenCalc")?.addEventListener("click", openCalcWindow);

/* 🌓 화면 테마 (다크 ↔ 라이트). <head> 의 짧은 스크립트가 그리기 전에 data-theme 을 정하고,
 * 여기서는 버튼 글자 · 저장만 맡는다. 색은 style.css 의 html[data-theme="light"] 블록이 바꾼다. */
const THEME_KEY = "appTheme";
function currentTheme() {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}
function syncThemeButton() {
  const btn = $("#btnThemeToggle");
  if (!btn) return;
  const light = currentTheme() === "light";
  btn.textContent = light ? "🌙 다크 모드" : "☀️ 라이트 모드";
  btn.title = light ? "어두운 화면(다크 모드)으로 바꿉니다" : "밝은 화면(라이트 모드)으로 바꿉니다";
}
function setTheme(theme) {
  if (theme === "light") document.documentElement.dataset.theme = "light";
  else delete document.documentElement.dataset.theme;
  try { localStorage.setItem(THEME_KEY, currentTheme()); } catch (_) {}
  syncThemeButton();
}
$("#btnThemeToggle")?.addEventListener("click", () => setTheme(currentTheme() === "light" ? "dark" : "light"));
syncThemeButton();

// 🗒️ 메모장 — 계산기처럼 견적 창 밖의 별도 창(서버가 전용 --app 창을 띄움, 크기 조절 가능). 실패하면 팝업 창으로 연다.
const MEMO_POPUP_NAME = "aiPcQuoteMemo";
const MEMO_POPUP_W = 448; // 처음 열 때 크기(사용자가 맞춘 448×550). app/calc_window.py MEMO_W · MEMO_H 와 같게
const MEMO_POPUP_H = 550;
let memoWin = null;

function memoPopupPos() {
  const availLeft = window.screen.availLeft || 0;
  const availTop = window.screen.availTop || 0;
  const availW = window.screen.availWidth || window.screen.width;
  const availH = window.screen.availHeight || window.screen.height;
  const width = Math.min(MEMO_POPUP_W, availW - 16);
  const height = Math.min(MEMO_POPUP_H, availH - 16);
  // 메인 창 가운데쯤, 화면 밖으로 나가지 않게
  let left = Math.round((window.screenX || 0) + ((window.outerWidth || availW) - width) / 2);
  let top = Math.round((window.screenY || 0) + 80);
  left = Math.max(availLeft + 8, Math.min(left, availLeft + availW - width - 8));
  top = Math.max(availTop + 8, Math.min(top, availTop + availH - height - 8));
  return { left, top, width, height };
}

async function openMemoWindow() {
  const pos = memoPopupPos();
  try {
    const res = await fetch("/api/memo/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pos),
    });
    if (res.ok) return;
  } catch (_) {}
  if (memoWin && !memoWin.closed) {
    try { memoWin.focus(); } catch (_) {}
    return;
  }
  const features = `popup=true,width=${pos.width},height=${pos.height},left=${pos.left},top=${pos.top},resizable=yes,scrollbars=no`;
  const win = window.open("/memo", MEMO_POPUP_NAME, features);
  if (!win || win === window) {
    alert("메모장 창이 차단되었습니다. 브라우저에서 이 사이트의 팝업을 허용해 주세요.");
    return;
  }
  memoWin = win;
  try { memoWin.focus(); } catch (_) {}
}

function closeMemoPopup() {
  try {
    if (memoWin && !memoWin.closed) memoWin.close();
  } catch (_) {}
  memoWin = null;
}

$("#btnOpenMemo")?.addEventListener("click", openMemoWindow);

// 판매관리(/sales): 서버 PC 에서는 서버가 전용 창을 띄우고, 다른 PC 에서는 그 PC 의 새 창으로 연다
const onServerPc = () => ["127.0.0.1", "localhost"].includes(location.hostname);
async function openSalesWindow(statementId = "", win = null) {
  if (onServerPc()) {
    try {
      const res = await fetch("/api/sales-window/open", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ theme: currentTheme(), statement_id: statementId }),
      });
      if (res.ok) return;
    } catch (_) {}
  }
  if (win && !win.closed && win.location.pathname === "/sales") { // 이미 열린 창: 적던 것을 지키려고 새로 부르지 않고 알린다
    win.postMessage({ saleStatement: statementId }, location.origin);
    win.focus();
    return;
  }
  const url = statementId ? `/sales?confirm=${encodeURIComponent(statementId)}` : "/sales";
  if (win && !win.closed) win.location.href = url;
  else if (!window.open(url, "aiPcQuoteSales")) alert("판매관리 창이 차단되었습니다. 브라우저에서 이 사이트의 팝업을 허용해 주세요.");
}
$("#btnNavSales")?.addEventListener("click", () => openSalesWindow());

/** [판매처리]: 서류를 저장(prepare → {kind, id})하고 그 거래명세서를 찾거나 만들어 판매관리의 매출 확정 창으로 넘긴다. */
async function sendToSales(btn, prepare) {
  if (btn.disabled) return;
  btn.disabled = true;
  // 다른 PC: 저장을 기다린 뒤 열면 팝업으로 막히므로 누른 순간에 창을 잡아 둔다(열려 있으면 그 창이 그대로 온다)
  const win = onServerPc() ? null : window.open("", "aiPcQuoteSales");
  let sent = false;
  try {
    const doc = await prepare();
    if (!doc) return;
    const ask = async (extra = {}) => {
      showBusy("판매관리로 넘기는 중…");
      try {
        const res = await postJsonRaw("/api/trade-statements/for-sale", { ...doc, ...extra });
        if (!res.ok) throw new Error(res.data?.detail || "판매로 넘기지 못했습니다.");
        return res.data;
      } finally {
        hideBusy();
      }
    };
    let r = await ask();
    if (r.differs) {
      r = await ask({ update: confirm(`이 견적서로 만든 거래명세서 ${r.doc_no}가 있는데 내용이 다릅니다.${r.signed ? "\n(서명 완료로 표시된 명세서입니다)" : ""}\n\n[확인] 명세서를 지금 견적서 내용으로 바꾼 뒤 넘기기\n[취소] 명세서를 그대로 두고 넘기기`) });
    }
    loadTsList();
    if (r.created) loadCustomers();
    if (r.warnings.length) alert(`거래명세서 ${r.doc_no}를 만들었습니다. 매출을 확정하기 전에 확인해 주세요.\n\n- ${r.warnings.join("\n- ")}`);
    await openSalesWindow(r.statement_id, win);
    sent = true;
  } catch (e) {
    alert(e.message);
  } finally {
    btn.disabled = false;
    if (!sent && win && !win.closed && win.location.href === "about:blank") win.close();
  }
}


// ===================================================================
// 🧾 거래명세서 (app/trade_statement.py)
//  - 거래명세표 = 견적서 폼5(리테일) 모양에 제목만 "거 래 명 세 표", A4 한 장에 위(공급자 보관용) · 아래(공급받는자 보관용) 두 벌
//  - 목록은 ⚙️ 설정의 🧾 거래명세서 탭, 작성은 #tradeStatementModal
//  - 품목은 직접 입력하거나 견적 카드의 🧾 버튼(화면에 보이는 마진 적용 단가 그대로) · 📝 작성본에서 가져온다
// ===================================================================
// 거래명세표 품목 최대 행 수. app/trade_statement.py 의 MAX_ITEMS 와 같아야 한다(양쪽 주석에 명시).
const TS_MAX_ROWS = 30;
const TS_BLANK_ROWS = 5; // 새 명세서에 미리 깔아 두는 빈 행
const tsModal = $("#tradeStatementModal");
let tsList = [];
let tsFilter = "all"; // all | unsigned | signed
let tsCurrent = null; // 저장된 명세서(편집 중) 또는 null(새 명세서)
let tsPdfUrl = "";
let tsPendingSource = ""; // 카드 · 작성본에서 가져온 새 명세서의 출처(저장할 때 source 로)

function tsToday() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function tsNum(v) {
  const n = parseInt(String(v ?? "").replace(/[^\d-]/g, ""), 10);
  return Number.isFinite(n) ? n : 0;
}

function tsFmt(n) {
  return (Number(n) || 0).toLocaleString("ko-KR");
}

async function loadTsList() {
  try {
    const res = await fetch("/api/trade-statements", { cache: "no-store" });
    const data = await res.json();
    tsList = data.statements || [];
  } catch (_) {
    tsList = [];
  }
  renderTsList();
}

function renderTsList() {
  const tbody = $("#tsTbody");
  const signedN = tsList.filter((s) => s.signed).length;
  const counts = { all: tsList.length, signed: signedN, unsigned: tsList.length - signedN };
  document.querySelectorAll("[data-ts-count]").forEach((el) => { el.textContent = counts[el.dataset.tsCount] ?? 0; });
  const badge = $("#tsListCount");
  if (badge) badge.textContent = counts.unsigned ? `${counts.unsigned}/${counts.all}` : String(counts.all);
  document.querySelectorAll(".ts-filter-btn").forEach((b) => {
    const on = b.dataset.tsFilter === tsFilter;
    b.classList.toggle("btn-primary", on);
    b.classList.toggle("btn-outline", !on);
  });
  if (!tbody) return;
  const q = ($("#tsSearch")?.value || "").trim().toLowerCase();
  const rows = tsList.filter((s) => {
    if (tsFilter === "signed" && !s.signed) return false;
    if (tsFilter === "unsigned" && s.signed) return false;
    if (!q) return true;
    return [s.doc_no, s.customer, s.title, s.signer, s.issue_date].some((v) => String(v || "").toLowerCase().includes(q));
  });
  const stats = $("#tsStats");
  if (stats) stats.textContent = `${rows.length}건 표시 · 미서명 ${counts.unsigned}건`;
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="tr-list-empty">${tsList.length ? "검색 · 필터에 맞는 거래명세서가 없습니다." : "저장된 거래명세서가 없습니다. ➕ 새 거래명세서 또는 견적 카드의 🧾 버튼으로 만드세요."}</td></tr>`;
    return;
  }
  tbody.innerHTML = rows.map((s) => {
    const id = escapeHtml(s.id);
    const sign = s.signed
      ? `<span class="ts-badge ts-badge-ok">✅ 서명완료</span> ${escapeHtml(s.signer || "")}${s.signed_date ? ` <small>${escapeHtml(s.signed_date)}</small>` : ""}`
      : `<span class="ts-badge ts-badge-wait">⏳ 미서명</span>`;
    const file = s.signed_file
      ? `<button type="button" class="btn btn-xs btn-outline" data-ts-act="view" data-id="${id}" title="보관된 서명본(${escapeHtml(s.signed_file_orig || s.signed_file)})을 새 탭으로 엽니다">📎 서명본</button>`
      : "";
    return `<tr data-id="${id}">
      <td>${escapeHtml(s.issue_date || "")}</td>
      <td>${escapeHtml(s.doc_no || "")}</td>
      <td>${escapeHtml(s.customer || "-")}</td>
      <td>${escapeHtml(s.title || "")}</td>
      <td class="num">${tsFmt(s.total)}</td>
      <td>${sign}</td>
      <td class="tr-list-actions">
        <button type="button" class="btn btn-xs btn-primary" data-ts-act="edit" data-id="${id}" title="작성 창에서 고치거나 서명 상태 · 서명본을 정합니다">✏️ 수정</button>
        <button type="button" class="btn btn-xs btn-outline" data-ts-act="print" data-id="${id}" title="거래명세서를 열어 보고 🖨️ 인쇄합니다">👁️ 보기</button>
        <button type="button" class="btn btn-xs btn-outline" data-ts-act="mail" data-id="${id}" title="이 거래명세서를 첨부한 메일 작성 창을 엽니다(기본 PDF, Excel · CSV 선택 가능)">✉️ 이메일</button>
        <button type="button" class="btn btn-xs btn-outline" data-ts-act="download" data-id="${id}" title="PDF · Excel · CSV 중 골라 받습니다">📥 내려받기</button>
        ${file}
        <button type="button" class="btn btn-xs btn-shutdown" data-ts-act="del" data-id="${id}" title="거래명세서 삭제 (보관된 서명본 파일도 함께 지웁니다)">✕ 삭제</button>
      </td>
    </tr>`;
  }).join("");
}

$("#tsTbody")?.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-ts-act]");
  if (!btn) return;
  const rec = tsList.find((s) => s.id === btn.dataset.id);
  if (!rec) return;
  const act = btn.dataset.tsAct;
  if (act === "edit") openTsEditor(rec);
  else if (act === "print") { await openTsEditor(rec); showTsPreview(); }
  else if (act === "mail") mailDoc({ kind: "statement", record: rec });
  else if (act === "download") openFormatMenu(btn, (fmt) => downloadDoc({ kind: "statement", record: rec }, fmt));
  else if (act === "view") window.open(`/api/trade-statements/${encodeURIComponent(rec.id)}/signed`, "_blank", "noopener");
  else if (act === "del") {
    if (!confirm(`거래명세서 ${rec.doc_no || ""} (${rec.customer || "-"})를 삭제할까요?${rec.signed_file ? "\n보관된 서명본 파일도 함께 지워집니다." : ""}`)) return;
    const res = await fetch(`/api/trade-statements/${encodeURIComponent(rec.id)}`, { method: "DELETE" });
    if (!res.ok) alert((await res.json().catch(() => ({}))).detail || "삭제하지 못했습니다.");
    loadTsList();
  }
});
document.querySelectorAll(".ts-filter-btn").forEach((b) => b.addEventListener("click", () => {
  tsFilter = b.dataset.tsFilter;
  renderTsList();
}));
$("#tsSearchGo")?.addEventListener("click", renderTsList);
$("#tsSearchClear")?.addEventListener("click", () => { const i = $("#tsSearch"); if (i) i.value = ""; renderTsList(); });
$("#tsSearch")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); renderTsList(); }
  else if (e.key === "Escape" && e.target.value) { e.preventDefault(); e.stopPropagation(); e.target.value = ""; renderTsList(); }
});
$("#tsSearch")?.addEventListener("input", renderTsList);
$("#tsBtnRefresh")?.addEventListener("click", loadTsList);
$("#tsBtnNew")?.addEventListener("click", () => openTsEditor(null));
$("#btnNavStatement")?.addEventListener("click", () => openSettings("statement"));
$("#tsBtnOpenDir")?.addEventListener("click", async () => {
  const r = await postJsonRaw("/api/trade-statements/open-dir", {});
  if (!r.ok) alert(r.data?.detail || "폴더를 열지 못했습니다.");
});
$("#tsBtnBackup")?.addEventListener("click", async () => {
  showBusy("거래명세서 백업 중…");
  try {
    const r = await postJsonRaw("/api/trade-statements/backup", {});
    if (!r.ok) throw new Error(r.data?.detail?.message || r.data?.detail || `백업 실패 (${r.status})`);
    alert(`✔ 백업했습니다 (명세서 ${r.data.count}건 · 서명본 ${r.data.files}개)\n${r.data.path}`);
  } catch (e) {
    alert("백업 오류: " + e.message);
  } finally {
    hideBusy();
  }
});

// ---------- 작성 창 ----------
function tsRowHtml(it, idx) {
  const v = (k) => escapeHtml(it?.[k] ?? "");
  const unit = it && it.unit_price !== undefined && it.unit_price !== "" ? tsFmt(it.unit_price) : "";
  return `<tr class="ts-row">
    <td class="num">${idx + 1}</td>
    <td><input type="text" class="tr-inp" data-k="category" value="${v("category")}" /></td>
    <td><input type="text" class="tr-inp" data-k="name" value="${v("name")}" /></td>
    <td><input type="text" class="tr-inp num" data-k="qty" inputmode="numeric" value="${it?.qty ?? ""}" /></td>
    <td><input type="text" class="tr-inp num" data-k="unit_price" inputmode="numeric" value="${unit}" /></td>
    <td class="num ts-amount">0</td>
    <td><button type="button" class="tr-task-del-btn ts-del" data-idx="${idx}" title="이 행 삭제">삭제</button></td>
  </tr>`;
}

function getTsItems({ keepEmpty = false } = {}) {
  return Array.from(document.querySelectorAll("#tsItemsTbody .ts-row")).map((tr) => {
    const g = (k) => tr.querySelector(`[data-k="${k}"]`)?.value ?? "";
    return { category: g("category").trim(), name: g("name").trim(), qty: g("qty").trim(), unit_price: g("unit_price").trim() };
  }).filter((it) => keepEmpty || it.name).map((it) => (keepEmpty ? it : {
    ...it, qty: Math.max(1, tsNum(it.qty) || 1), unit_price: tsNum(it.unit_price),
  }));
}

function renderTsRows(items) {
  const tbody = $("#tsItemsTbody");
  if (!tbody) return;
  const rows = (items || []).slice(0, TS_MAX_ROWS);
  tbody.innerHTML = rows.map(tsRowHtml).join("");
  calcTsTotal();
}

function calcTsTotal() {
  let total = 0;
  document.querySelectorAll("#tsItemsTbody .ts-row").forEach((tr) => {
    const name = tr.querySelector('[data-k="name"]')?.value.trim();
    const qtyRaw = tr.querySelector('[data-k="qty"]')?.value;
    const qty = Math.max(1, tsNum(qtyRaw) || 1);
    const unit = tsNum(tr.querySelector('[data-k="unit_price"]')?.value);
    const amt = name ? qty * unit : 0;
    total += amt;
    const cell = tr.querySelector(".ts-amount");
    if (cell) cell.textContent = name ? tsFmt(amt) : "";
  });
  const t = $("#tsTotal");
  if (t) t.textContent = tsFmt(total);
  const n = document.querySelectorAll("#tsItemsTbody .ts-row").length;
  const hint = $("#tsRowHint");
  if (hint) hint.textContent = `${n} / 최대 ${TS_MAX_ROWS}행 · 품명이 빈 행은 빠집니다`;
  const add = $("#tsBtnAddRow");
  if (add) add.disabled = n >= TS_MAX_ROWS;
}

function tsSetCustomer(c) {
  document.querySelectorAll("[data-ts-cust]").forEach((el) => { el.value = (c?.[el.dataset.tsCust] || "").trim(); });
  fillPhoneInputs();
}

function tsGetCustomer() {
  const c = {};
  document.querySelectorAll("[data-ts-cust]").forEach((el) => { c[el.dataset.tsCust] = el.value.trim(); });
  return c;
}

function renderTsPicks() {
  const cs = $("#tsCustPick");
  if (cs) cs.placeholder = custList.length ? `거래처명 · 담당자 · 전화 검색 (${custList.length.toLocaleString("ko-KR")}곳)` : "저장된 거래처 없음";
  const ms = $("#tsManualPick");
  if (ms) {
    ms.innerHTML = `<option value="">${mqList.length ? `— 작성본 ${mqList.length}건 —` : "— 작성본 없음 —"}</option>` +
      mqList.map((m) => `<option value="${escapeHtml(m.id)}">${escapeHtml(m.quote_date || "")} ${escapeHtml(m.customer || "")} · ${escapeHtml(m.title || "(제목 없음)")} · ${tsFmt(m.total)}원</option>`).join("");
  }
}

function syncTsHeader() {
  const badge = $("#tsStatusBadge");
  const saved = !!tsCurrent?.id;
  if (badge) badge.textContent = saved ? `저장됨 · ${tsCurrent.doc_no || ""}` : "새 명세서 (저장 전)";
  const title = $("#tsTitle");
  if (title) title.textContent = saved ? `🧾 거래명세표 — ${tsCurrent.doc_no || ""}` : "🧾 새 거래명세표";
  const fileName = $("#tsSignedFileName");
  if (fileName) fileName.textContent = tsCurrent?.signed_file ? (tsCurrent.signed_file_orig || tsCurrent.signed_file) : (saved ? "없음" : "없음 (먼저 💾 저장)");
  const up = $("#tsBtnUpload");
  if (up) up.disabled = !saved;
  const view = $("#tsBtnViewSigned");
  if (view) view.disabled = !tsCurrent?.signed_file;
  const del = $("#tsBtnDelSigned");
  if (del) del.disabled = !tsCurrent?.signed_file;
}

/** 작성 창을 연다. rec 가 있으면 그 명세서(저장본이면 id 포함), 없으면 빈 명세서. */
async function openTsEditor(rec) {
  if (!tsModal) return;
  if (!custList.length) await loadCustomers();
  if (!mqList.length) await loadMqList();
  tsCurrent = rec?.id ? { ...rec } : null;
  if (!rec) tsPendingSource = "";
  $("#tsDocNo").value = rec?.doc_no || "";
  $("#tsIssueDate").value = rec?.issue_date || tsToday();
  $("#tsDocTitle").value = rec?.title || "";
  $("#tsNote").value = rec?.note || "";
  $("#tsSigned").checked = !!rec?.signed;
  // 단가 표시: 저장된 명세서는 저장한 값(예전 기록은 표시), 견적 카드 · 새 명세서는 메인창 💰 단가표시 설정을 따른다
  $("#tsUnitPrice").checked = rec?.id ? rec.show_prices !== false
    : (rec && "show_prices" in rec ? rec.show_prices !== false : showUnitPrices);
  $("#tsSigner").value = rec?.signer || "";
  $("#tsSignedDate").value = rec?.signed_date || "";
  const cust = rec?.customer_info && Object.values(rec.customer_info).some(Boolean) ? rec.customer_info : mqCustomerFromInfo();
  tsSetCustomer(cust);
  const items = (rec?.items || []).slice();
  while (items.length < TS_BLANK_ROWS) items.push({});
  renderTsRows(items);
  renderTsPicks();
  syncTsHeader();
  showTsEdit();
  show(tsModal);
}

function closeTsEditor() {
  hide(tsModal);
  showTsEdit();
}

function tsPayload() {
  return {
    id: tsCurrent?.id || "",
    doc_no: $("#tsDocNo").value.trim(),
    issue_date: $("#tsIssueDate").value || tsToday(),
    title: $("#tsDocTitle").value.trim(),
    note: $("#tsNote").value.trim(),
    signed: $("#tsSigned").checked,
    show_prices: $("#tsUnitPrice")?.checked !== false,
    signer: $("#tsSigner").value.trim(),
    signed_date: $("#tsSignedDate").value,
    customer_info: tsGetCustomer(),
    items: getTsItems(),
    source: tsCurrent?.source || tsPendingSource || "",
  };
}

let tsCustAdded = null; // 마지막 저장에서 새로 등록된 거래처(없으면 null)

async function saveTs({ quiet = false } = {}) {
  const body = tsPayload();
  if (!body.items.length) {
    alert("품목을 한 줄 이상 입력하세요(품명이 빈 줄은 저장되지 않습니다).");
    return false;
  }
  showBusy("거래명세서 저장 중…");
  try {
    const res = await postJsonRaw("/api/trade-statements", body);
    if (!res.ok) throw new Error(res.data?.detail || `저장 실패 (${res.status})`);
    tsCurrent = res.data.statement;
    tsCustAdded = res.data.customer_added || null;
    if (tsCustAdded) loadCustomers();
    tsPendingSource = "";
    $("#tsDocNo").value = tsCurrent.doc_no || "";
    $("#tsSignedDate").value = tsCurrent.signed_date || "";
    syncTsHeader();
    loadTsList();
  } catch (e) {
    alert("저장 오류: " + e.message);
    return false;
  } finally {
    hideBusy();
  }
  const custMsg = tsCustAdded ? `\n📒 새 거래처 '${tsCustAdded.name}'을(를) 거래처 목록에 등록했습니다.` : "";
  if (!quiet) alert(`✔ 거래명세서 ${tsCurrent.doc_no}를 저장했습니다. ⚙️ 설정 → 🧾 거래명세서 목록에서 다시 열 수 있습니다.${custMsg}`);
  return true;
}

/** 작성 창에 적힌 명세서(저장 전이라도). 품목이 없으면 알리고 null */
function tsDocOrWarn() {
  const record = tsPayload();
  if (record.items.length) return { kind: "statement", record };
  alert("품목을 한 줄 이상 입력하세요.");
  return null;
}

function showTsEdit() {
  show($("#tsEditPane"));
  hide($("#tsPreviewPane"));
  if (tsPdfUrl) { URL.revokeObjectURL(tsPdfUrl); tsPdfUrl = ""; }
  const view = $("#tsPreviewView");
  if (view) view.innerHTML = "";
}

async function showTsPreview() {
  const st = tsPayload();
  if (!st.items.length) { alert("품목을 한 줄 이상 입력하세요."); return; }
  showBusy("거래명세표 만드는 중… (위아래 두 벌)");
  try {
    const res = await fetch("/api/trade-statements/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ statement: st }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `미리보기 실패 (${res.status})`);
    }
    if (tsPdfUrl) URL.revokeObjectURL(tsPdfUrl);
    tsPdfUrl = URL.createObjectURL(await res.blob());
    hide($("#tsEditPane"));
    show($("#tsPreviewPane"));
    $("#tsPreviewView").innerHTML = `<iframe id="tsPreviewFrame" class="fg-pdf" src="${tsPdfUrl}#view=FitV" title="거래명세표 미리보기"></iframe>`;
  } catch (e) {
    alert("미리보기 오류: " + e.message + "\n(Excel 이 없는 PC 에서는 📥 내려받기에서 Excel 로 받아 인쇄하세요.)");
  } finally {
    hideBusy();
  }
}

// 미리보기의 거래명세표(PDF)를 바로 인쇄한다. 브라우저가 iframe 인쇄를 막으면 새 창으로 열어 거기서 인쇄하게 한다.
function printTsPreview() {
  if (!tsPdfUrl) return;
  const frame = $("#tsPreviewFrame");
  try {
    frame.contentWindow.focus();
    frame.contentWindow.print();
  } catch (_) {
    const w = window.open(tsPdfUrl, "_blank");
    if (!w) alert("인쇄 창을 열지 못했습니다. 미리보기 화면의 인쇄 버튼(또는 Ctrl+P)을 눌러 주세요.");
  }
}
$("#tsPreviewPrint")?.addEventListener("click", printTsPreview);

$("#tsItemsTbody")?.addEventListener("input", (e) => {
  const el = e.target;
  if (el.dataset.k === "unit_price") {
    const neg = el.value.trim().startsWith("-");
    const d = el.value.replace(/[^\d]/g, "");
    el.value = d ? (neg ? "-" : "") + tsFmt(Number(d)) : (neg ? "-" : "");
  } else if (el.dataset.k === "qty") {
    el.value = el.value.replace(/[^\d]/g, "").slice(0, 4);
  }
  calcTsTotal();
});
$("#tsItemsTbody")?.addEventListener("click", (e) => {
  const del = e.target.closest(".ts-del");
  if (!del) return;
  const cur = getTsItems({ keepEmpty: true });
  cur.splice(Number(del.dataset.idx), 1);
  if (!cur.length) cur.push({});
  renderTsRows(cur.map((it) => ({ ...it, unit_price: it.unit_price === "" ? "" : tsNum(it.unit_price) })));
});
$("#tsBtnAddRow")?.addEventListener("click", () => {
  const cur = getTsItems({ keepEmpty: true }).map((it) => ({ ...it, unit_price: it.unit_price === "" ? "" : tsNum(it.unit_price) }));
  if (cur.length >= TS_MAX_ROWS) return;
  cur.push({});
  renderTsRows(cur);
});
const tsFillCustomer = (c) => {
  document.querySelectorAll("[data-ts-cust]").forEach((el) => {
    const v = (c[el.dataset.tsCust] || "").trim();
    if (v) el.value = v;
  });
  fillPhoneInputs();
};
const trFillCustomer = (c) => {
  [["#trCustPhone", "phone"], ["#trCustAddress", "address"], ["#trCustEmail", "email"]].forEach(([sel, key]) => {
    const el = $(sel), v = (c[key] || "").trim();
    if (el && v) el.value = v;
  });
  fillPhoneInputs();
};
[['[data-ts-cust="name"]', tsFillCustomer], ["#trCustName", trFillCustomer]].forEach(([sel, fill]) => {
  bindCustomerAutofill($(sel), fill);
  attachCustNameInput($(sel), fill);
});
attachCustSearch($("#tsCustPick"), (c) => tsSetCustomer(c));
$("#tsManualPick")?.addEventListener("change", (e) => {
  const m = mqList.find((x) => x.id === e.target.value);
  e.target.value = "";
  if (!m) return;
  if (getTsItems().length && !confirm("지금 품목을 작성본의 품목으로 바꿀까요?")) return;
  if (!$("#tsDocTitle").value.trim()) $("#tsDocTitle").value = m.title || "";
  if (m.customer_info && Object.values(m.customer_info).some(Boolean)) tsSetCustomer(m.customer_info);
  const items = (m.items || []).slice();
  if (items.length > TS_MAX_ROWS) alert(`작성본 품목 ${items.length}개 중 앞의 ${TS_MAX_ROWS}개만 가져옵니다(거래명세표 최대 ${TS_MAX_ROWS}행).`);
  renderTsRows(items);
  tsPendingSource = `작성본: ${m.title || m.id}`;
});
$("#tsSigned")?.addEventListener("change", (e) => {
  if (e.target.checked && !$("#tsSignedDate").value) $("#tsSignedDate").value = tsToday();
});
$("#tsBtnBlank")?.addEventListener("click", () => openTsEditor(null));
$("#tsBtnSave")?.addEventListener("click", () => saveTs());
$("#tsBtnSale")?.addEventListener("click", (e) => sendToSales(e.currentTarget, async () => (await saveTs({ quiet: true })) && { kind: "statement", id: tsCurrent.id }));
$("#tsBtnPreview")?.addEventListener("click", showTsPreview);
$("#tsPreviewBack")?.addEventListener("click", showTsEdit);
$("#tsBtnDownload")?.addEventListener("click", (e) => {
  const doc = tsDocOrWarn();
  if (doc) openFormatMenu(e.currentTarget, (fmt) => downloadDoc(doc, fmt));
});
$("#tsBtnMail")?.addEventListener("click", () => {
  const doc = tsDocOrWarn();
  if (doc) mailDoc(doc);
});
$("#tsClose")?.addEventListener("click", closeTsEditor);
$("#tsBtnUpload")?.addEventListener("click", () => {
  if (!tsCurrent?.id) { alert("먼저 💾 저장하세요."); return; }
  $("#tsSignedFile")?.click();
});
$("#tsSignedFile")?.addEventListener("change", async (e) => {
  const file = e.target.files?.[0];
  e.target.value = "";
  if (!file || !tsCurrent?.id) return;
  // 화면에서 고친 내용(인수자 등)을 먼저 저장해 둔 뒤 파일을 붙인다
  if (!(await saveTs({ quiet: true }))) return;
  showBusy("서명본 올리는 중…");
  try {
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch(`/api/trade-statements/${encodeURIComponent(tsCurrent.id)}/signed`, { method: "POST", body: fd });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `올리기 실패 (${res.status})`);
    tsCurrent = data.statement;
    $("#tsSigned").checked = true;
    $("#tsSignedDate").value = tsCurrent.signed_date || tsToday();
    syncTsHeader();
    loadTsList();
    alert("✔ 서명본을 보관하고 ✅ 서명완료로 표시했습니다.");
  } catch (err) {
    alert("서명본 오류: " + err.message);
  } finally {
    hideBusy();
  }
});
$("#tsBtnViewSigned")?.addEventListener("click", () => {
  if (tsCurrent?.signed_file) window.open(`/api/trade-statements/${encodeURIComponent(tsCurrent.id)}/signed`, "_blank", "noopener");
});
$("#tsBtnDelSigned")?.addEventListener("click", async () => {
  if (!tsCurrent?.signed_file || !confirm("보관된 서명본 파일을 지울까요? (✅ 서명 받음 표시는 그대로 둡니다)")) return;
  const res = await fetch(`/api/trade-statements/${encodeURIComponent(tsCurrent.id)}/signed`, { method: "DELETE" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) { alert(data.detail || "지우지 못했습니다."); return; }
  tsCurrent = data.statement;
  syncTsHeader();
  loadTsList();
});
// Esc: 거래명세표 창만 닫는다(아래 설정는 그대로). 다른 Esc 처리보다 먼저 받는다.
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || !tsModal || tsModal.classList.contains("hidden")) return;
  if (e.target.id === "tsSearch") return;
  if (topOpenModal() !== tsModal) return; // 위에 메일 발송 창 등이 떠 있으면 작성 창은 그대로 둔다
  if (document.querySelector(".cust-search-drop:not(.hidden)")) return; // 펼친 거래처 목록만 닫는다(attachCustSearch)
  e.stopImmediatePropagation();
  if (!$("#tsPreviewPane").classList.contains("hidden")) showTsEdit();
  else closeTsEditor();
}, true);

/** 견적 카드의 🧾 버튼: 화면에 보이는 품목 · 단가(마진 · 만원 올림 적용 결과)를 그대로 새 명세서에 담는다. */
function openTsFromQuote(index) {
  const q = quoteData?.quotes?.[index];
  if (!q) return;
  const items = displayParts(q)
    .filter((p) => String(p.name || "").trim() && (p.qty > 0 || Number(p.amount)))
    .map((p) => ({
      category: p.category || "",
      name: p.name,
      qty: p.qty > 0 ? p.qty : 1,
      unit_price: p.qty > 0 ? Number(p.unit_price) || 0 : Number(p.amount) || 0,
    }));
  if (items.length > TS_MAX_ROWS) {
    // 뒤를 잘라 내면 마지막의 할인 행이 빠져 서명받을 합계가 틀어지므로 아예 만들지 않는다
    alert(`이 견적은 품목이 ${items.length}개라 거래명세표(최대 ${TS_MAX_ROWS}행)에 다 담을 수 없습니다. ➕ 새 거래명세서에서 품목을 묶어 직접 적으세요.`);
    return;
  }
  tsPendingSource = `견적카드: ${q.tab_label || q.tier || ""} ${q.model || ""}`.trim();
  openTsEditor({
    title: q.model || "",
    issue_date: tsToday(),
    items,
  });
}

// 시작 시 탭 건수 배지
loadTsList();

// ===========================================================================
// 💽 전체 백업 (#fullBackupModal, 서버 app/full_backup.py)
// ⚙️ 설정 머리줄의 [💽 전체 백업] → 항목(data/ 아래 폴더) 고르기 → 공용 백업 폴더에 ZIP 한 파일. 진행은 1초마다 읽는다.
// ===========================================================================
const fbModal = $("#fullBackupModal");
let fbItems = [];
let fbTimer = null;
let fbRunning = false;

function fbBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

function fbChosen() {
  return Array.from(document.querySelectorAll("#fbItems input[data-key]:checked")).map((el) => el.dataset.key);
}

function fbSyncSum() {
  const keys = new Set(fbChosen());
  const sel = fbItems.filter((it) => keys.has(it.key));
  $("#fbSumFiles").textContent = sel.reduce((t, it) => t + it.files, 0).toLocaleString("ko-KR");
  $("#fbSumBytes").textContent = fbBytes(sel.reduce((t, it) => t + it.bytes, 0));
  const all = $("#fbAll");
  if (all) {
    all.checked = keys.size === fbItems.length;
    all.indeterminate = keys.size > 0 && keys.size < fbItems.length;
  }
  const start = $("#fbBtnStart");
  if (start) start.disabled = fbRunning || !keys.size;
}

function fbSetDir(dir) {
  const el = $("#fbDir");
  if (el) {
    el.textContent = dir || "아직 지정하지 않음 — 백업을 시작하면 먼저 고릅니다";
    el.classList.toggle("is-empty", !dir);
  }
  const open = $("#fbBtnOpenDir");
  if (open) open.disabled = !dir;
}

function fbSetProgress(pct, text, state = "") {
  const fill = $("#fbBarFill");
  if (fill) {
    fill.style.width = `${Math.max(0, Math.min(100, pct))}%`;
    fill.classList.toggle("is-error", state === "error");
  }
  const st = $("#fbStatus");
  if (st) st.textContent = text;
}

async function openFullBackup() {
  if (!fbModal) return;
  show(fbModal);
  if (fbRunning) return; // 진행 중이면 그 화면을 그대로 보여 준다
  $("#fbResult").innerHTML = "";
  fbSetProgress(0, "항목을 읽는 중…");
  try {
    const res = await fetch("/api/backup/full/info", { cache: "no-store" });
    const data = await res.json();
    fbItems = data.items || [];
    fbSetDir(data.dir || "");
    trBackupDir = data.dir || trBackupDir;
  } catch (_) {
    fbItems = [];
    fbSetProgress(0, "서버에서 항목을 읽지 못했습니다.", "error");
    return;
  }
  $("#fbItems").innerHTML = fbItems.map((it) => `
    <tr class="${it.files ? "" : "fb-empty"}">
      <td class="fb-chk"><input type="checkbox" data-key="${escapeHtml(it.key)}" id="fb_${escapeHtml(it.key)}" ${it.default ? "checked" : ""} /></td>
      <td><label for="fb_${escapeHtml(it.key)}"><strong>${escapeHtml(it.label)}</strong> <span class="fb-desc">${escapeHtml(it.desc)}</span></label><div class="fb-folder">${escapeHtml(it.folder)}</div></td>
      <td class="fb-num">${it.files.toLocaleString("ko-KR")}</td>
      <td class="fb-num">${fbBytes(it.bytes)}</td>
    </tr>`).join("");
  fbSyncSum();
  fbSetProgress(0, "백업할 항목을 고르고 [💽 백업 시작]을 누르세요.");
}

function closeFullBackup() {
  hide(fbModal); // 진행 중이어도 창만 닫는다(백업은 서버에서 계속됨, 다시 열면 진행 화면)
}

async function startFullBackup() {
  const items = fbChosen();
  if (!items.length) {
    alert("백업할 항목을 하나 이상 고르세요.");
    return;
  }
  if (!trBackupDir) {
    const dir = await chooseTrBackupDir();
    if (!dir) return;
    fbSetDir(dir);
  }
  fbRunning = true;
  fbSyncSum();
  $("#fbResult").innerHTML = "";
  fbSetProgress(0, "백업을 시작합니다…");
  let res = await postJsonRaw("/api/backup/full", { items });
  if (res.status === 428) {
    const dir = await chooseTrBackupDir();
    if (dir) {
      fbSetDir(dir);
      res = await postJsonRaw("/api/backup/full", { items });
    }
  }
  if (!res.ok) {
    fbRunning = false;
    fbSyncSum();
    fbSetProgress(0, "✕ " + (res.data?.detail?.message || res.data?.detail || `백업을 시작하지 못했습니다 (${res.status})`), "error");
    return;
  }
  fbWatch(res.data.id);
}

function fbWatch(jobId) {
  clearInterval(fbTimer);
  const tick = async () => {
    let st;
    try {
      const r = await fetch(`/api/backup/full/${encodeURIComponent(jobId)}`, { cache: "no-store" });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      st = await r.json();
    } catch (e) {
      clearInterval(fbTimer);
      fbRunning = false;
      fbSyncSum();
      fbSetProgress(0, "✕ 진행 상황을 읽지 못했습니다: " + e.message, "error");
      return;
    }
    const pct = st.total_bytes ? (100 * st.done_bytes) / st.total_bytes : st.total ? (100 * st.done) / st.total : 0;
    if (st.state === "running") {
      fbSetProgress(pct, `${st.done.toLocaleString("ko-KR")} / ${st.total.toLocaleString("ko-KR")}개 · ${fbBytes(st.done_bytes)} / ${fbBytes(st.total_bytes)} — ${st.current || ""}`);
      return;
    }
    clearInterval(fbTimer);
    fbRunning = false;
    fbSyncSum();
    if (st.state === "done") {
      fbSetProgress(100, `✔ 백업을 마쳤습니다 — 파일 ${st.total.toLocaleString("ko-KR")}개 · ZIP ${fbBytes(st.size)}`);
      const skipped = (st.skipped || []).map((x) => `<li>⚠️ ${escapeHtml(x)}</li>`).join("");
      $("#fbResult").innerHTML = `<p class="fb-ok">💽 <code>${escapeHtml(st.path)}</code></p>
        <p class="fb-items">들어간 항목: ${escapeHtml((st.items || []).join(" · "))}</p>
        ${skipped ? `<p class="fb-warn">읽지 못해 빠진 파일 ${st.skipped.length}개(앱이 쓰는 중이었을 수 있음):</p><ul>${skipped}</ul>` : ""}
        <button type="button" class="btn btn-outline btn-sm" id="fbBtnShowZip" data-path="${escapeHtml(st.path)}">🗂️ 백업 파일 위치 열기</button>`;
    } else {
      fbSetProgress(pct, "✕ " + (st.error || "백업에 실패했습니다."), "error");
    }
  };
  tick();
  fbTimer = setInterval(tick, 700);
}

async function fbOpenDir(path = "") {
  try {
    const r = await postJsonRaw("/api/task-reports/backup/open-dir", path ? { path } : {});
    if (!r.ok) alert(r.data?.detail?.message || r.data?.detail || "탐색기를 열지 못했습니다.");
  } catch (_) {
    alert("서버에 연결할 수 없습니다.");
  }
}

$("#btnFullBackup")?.addEventListener("click", openFullBackup);
$("#fbClose")?.addEventListener("click", closeFullBackup);
$("#fbBtnStart")?.addEventListener("click", startFullBackup);
$("#fbBtnDir")?.addEventListener("click", async () => {
  const dir = await chooseTrBackupDir();
  if (dir) fbSetDir(dir);
});
$("#fbBtnOpenDir")?.addEventListener("click", () => fbOpenDir());
$("#fbItems")?.addEventListener("change", fbSyncSum);
$("#fbAll")?.addEventListener("change", (e) => {
  document.querySelectorAll("#fbItems input[data-key]").forEach((el) => { el.checked = e.target.checked; });
  fbSyncSum();
});
$("#fbResult")?.addEventListener("click", (e) => {
  const b = e.target.closest("#fbBtnShowZip");
  if (b) fbOpenDir(b.dataset.path);
});
// Esc: 전체 백업 창이 열려 있으면 그 창만 닫는다(아래 ⚙️ 설정 창은 그대로)
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || !fbModal || fbModal.classList.contains("hidden")) return;
  e.preventDefault();
  e.stopPropagation();
  closeFullBackup();
}, true);

// ===========================================================================
// ♻️ 자료 복구 (#fullRestoreModal, 서버 app/full_restore.py — 서버 PC 에서만)
// 백업 ZIP 고르기 → 항목 확인 → 확인 창 → 진행 → 앱이 다시 시작되면 화면을 새로고침한다.
// ===========================================================================
const frModal = $("#fullRestoreModal");
let frPlan = null; // 고른 ZIP 의 내용(token 포함)
let frRunning = false;

function frSetProgress(pct, text, error = false) {
  const fill = $("#frBarFill");
  fill.style.width = `${Math.max(0, Math.min(100, pct))}%`;
  fill.classList.toggle("is-error", error);
  $("#frStatus").textContent = text;
}

function frErrText(res) {
  return res.data?.detail?.message || res.data?.detail || `서버 오류 (${res.status})`;
}

function frChosen() {
  return Array.from(document.querySelectorAll("#frItems input[data-key]:checked")).map((el) => el.dataset.key);
}

function frSync() {
  const keys = frChosen();
  const boxes = document.querySelectorAll("#frItems input[data-key]");
  const all = $("#frAll");
  all.checked = keys.length > 0 && keys.length === boxes.length;
  all.indeterminate = keys.length > 0 && keys.length < boxes.length;
  const lock = frRunning;
  boxes.forEach((el) => { el.disabled = lock; });
  all.disabled = lock;
  $("#frBtnPick").disabled = lock;
  $("#frClose").disabled = lock;
  $("#frBtnStart").disabled = lock || !frPlan || !keys.length;
  const warn = [];
  if (frPlan) {
    if (frPlan.newer) warn.push(`이 백업은 더 새로운 버전(${frPlan.version})에서 만들었습니다. 먼저 [업데이트]하는 것이 안전합니다.`);
    const lost = frPlan.items.filter((it) => it.skipped).map((it) => it.label);
    if (lost.length) warn.push(`백업할 때 일부 파일이 빠진 항목: ${lost.join(" · ")}`);
    const linked = frPlan.items.filter((it) => frPlan.linked.includes(it.key));
    const on = linked.filter((it) => keys.includes(it.key));
    if (on.length && on.length < linked.length) warn.push(`${linked.map((it) => it.label).join(" · ")}은(는) 서로 연결되어 있어 함께 되돌리는 것이 안전합니다.`);
  }
  $("#frWarn").innerHTML = warn.map((w) => `<p class="fb-warn">⚠️ ${escapeHtml(w)}</p>`).join("");
}

function frClearPlan() {
  frPlan = null;
  hide($("#frInfo"));
  document.querySelectorAll("#frFiles tr.is-on").forEach((tr) => tr.classList.remove("is-on"));
  frSync();
}

async function openFullRestore() {
  if (!frModal) return;
  show(frModal);
  if (frRunning) return;
  frClearPlan();
  $("#frFiles").innerHTML = "";
  frSetProgress(0, "백업 파일을 찾는 중…");
  try {
    const r = await fetch("/api/backup/restore/list", { cache: "no-store" });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      $("#frBtnPick").disabled = true;
      frSetProgress(0, "✕ " + frErrText({ status: r.status, data }), true);
      return;
    }
    trBackupDir = data.dir || trBackupDir;
    const dir = $("#frDir");
    dir.textContent = data.dir || "아직 지정하지 않음 — [📂 ZIP 파일 불러오기]로 고르세요";
    dir.classList.toggle("is-empty", !data.dir);
    $("#frFiles").innerHTML = data.files.length
      ? data.files.map((f) => `<tr data-name="${escapeHtml(f.name)}"><td>${escapeHtml(f.name)}${f.auto ? ' <span class="fb-desc">복구하기 직전 자료</span>' : ""}</td><td class="fr-date">${escapeHtml(f.date)}</td><td class="fb-num">${fbBytes(f.size)}</td></tr>`).join("")
      : '<tr class="fb-empty"><td colspan="3">백업 폴더에 자료전체 백업 파일이 없습니다. 다른 곳에 있으면 [📂 ZIP 파일 불러오기]를 누르세요.</td></tr>';
    frSetProgress(0, "복구할 백업 파일을 고르세요.");
  } catch (_) {
    frSetProgress(0, "✕ 서버에 연결할 수 없습니다.", true);
  }
}

async function frInspect(body, row = null) {
  if (frRunning) return;
  frClearPlan();
  frRunning = true; // 확인하는 동안 다른 단추를 막는다
  frSync();
  row?.classList.add("is-on");
  frSetProgress(0, body.pick ? "서버 PC 화면에 뜬 창에서 ZIP 파일을 고르세요…" : "백업 파일을 확인하는 중…");
  let res;
  try {
    res = await postJsonRaw("/api/backup/restore/inspect", body);
  } catch (_) {
    res = { ok: false, data: { detail: "서버에 연결할 수 없습니다." } };
  }
  frRunning = false;
  if (!res.ok || res.data?.cancelled) {
    frClearPlan();
    frSetProgress(0, res.ok ? "복구할 백업 파일을 고르세요." : "✕ " + frErrText(res), !res.ok);
    return;
  }
  frPlan = res.data;
  $("#frPicked").textContent = `📦 ${frPlan.path}\n백업한 때: ${frPlan.created || "-"} · Ver ${frPlan.version || "-"}`;
  $("#frPicked").style.whiteSpace = "pre-line";
  $("#frItems").innerHTML = frPlan.items.map((it) => `
    <tr>
      <td class="fb-chk"><input type="checkbox" data-key="${escapeHtml(it.key)}" id="fr_${escapeHtml(it.key)}" ${it.default ? "checked" : ""} /></td>
      <td><label for="fr_${escapeHtml(it.key)}"><strong>${escapeHtml(it.label)}</strong></label></td>
      <td class="fr-count">${it.now_files.toLocaleString("ko-KR")}개 · ${fbBytes(it.now_bytes)}</td>
      <td class="fr-count">${it.files.toLocaleString("ko-KR")}개 · ${fbBytes(it.bytes)}</td>
    </tr>`).join("");
  show($("#frInfo"));
  frSync();
  frSetProgress(0, "되돌릴 항목을 확인하고 [♻️ 복구 시작]을 누르세요.");
}

async function startFullRestore() {
  const items = frChosen();
  if (!frPlan || !items.length || frRunning) return;
  const names = frPlan.items.filter((it) => items.includes(it.key)).map((it) => "  · " + it.label).join("\n");
  const pin = items.includes("sales") ? "\n· 판매관리 PIN 도 백업할 때의 것으로 바뀝니다." : "";
  if (!confirm(`${frPlan.created || frPlan.name} 자료로 되돌립니다.\n\n${names}\n\n· 고른 항목은 통째로 바뀌며, 백업한 뒤에 입력한 내용은 없어집니다.\n· 지금 자료는 먼저 백업 폴더에 자동으로 저장합니다.${pin}\n· 끝나면 앱이 다시 시작됩니다.\n\n메모장 · 판매관리 창과 다른 PC 의 화면을 먼저 닫아 주세요.\n\n복구할까요?`)) return;
  if (!trBackupDir) {
    const dir = await chooseTrBackupDir();
    if (!dir) return;
  }
  frRunning = true;
  frSync();
  frSetProgress(0, "복구를 시작합니다…");
  let res;
  try {
    res = await postJsonRaw("/api/backup/restore/start", { token: frPlan.token, items });
    if (res.status === 428 && (await chooseTrBackupDir())) {
      res = await postJsonRaw("/api/backup/restore/start", { token: frPlan.token, items });
    }
  } catch (_) {
    res = { ok: false, data: { detail: "서버에 연결할 수 없습니다." } };
  }
  if (!res.ok) {
    frRunning = false;
    frSync();
    frSetProgress(0, "✕ " + frErrText(res), true);
    return;
  }
  frWatch(res.data.id);
}

async function frWatch(jobId) {
  let misses = 0;
  for (;;) {
    let st = null;
    try {
      const r = await fetch(`/api/backup/restore/${encodeURIComponent(jobId)}`, { cache: "no-store" });
      if (r.ok) st = await r.json();
    } catch (_) {}
    misses = st ? 0 : misses + 1;
    if (st?.state === "error") {
      frRunning = false;
      frSync();
      frSetProgress(st.pct, "✕ " + st.error, true);
      return;
    }
    if (st) frSetProgress(st.pct, st.text + (st.safety ? `\n바꾸기 전 자료: ${st.safety}` : ""));
    if (st?.state === "done" || misses >= 5) {
      reloadWhenServerBack(); // 서버가 다시 켜지면 새로고침
      return;
    }
    await new Promise((ok) => setTimeout(ok, 600));
  }
}

$("#btnFullRestore")?.addEventListener("click", openFullRestore);
$("#frClose")?.addEventListener("click", () => { if (!frRunning) hide(frModal); });
$("#frBtnPick")?.addEventListener("click", () => frInspect({ pick: true }));
$("#frBtnStart")?.addEventListener("click", startFullRestore);
$("#frFiles")?.addEventListener("click", (e) => {
  const tr = e.target.closest("tr[data-name]");
  if (tr) frInspect({ name: tr.dataset.name }, tr);
});
$("#frItems")?.addEventListener("change", frSync);
$("#frAll")?.addEventListener("change", (e) => {
  document.querySelectorAll("#frItems input[data-key]").forEach((el) => { el.checked = e.target.checked; });
  frSync();
});
// Esc: 자료 복구 창만 닫는다. 진행 중에는 닫지 않는다.
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || !frModal || frModal.classList.contains("hidden")) return;
  e.preventDefault();
  e.stopPropagation();
  if (!frRunning) hide(frModal);
}, true);
