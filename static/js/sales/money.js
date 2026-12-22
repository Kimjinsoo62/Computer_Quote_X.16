/* 판매관리 장부 화면: 홈 · 매출 · 입출금 · 매입 · 거래처 잔액(원장) · 보고서 · 설정. 계산은 모두 서버(app/sales/money.py)가 한다. */
"use strict";
const tag = (text, kind = "") => `<span class="sl-tag ${kind}">${h(text)}</span>`;
const btn = (act, text, id = "") => `<button type="button" class="btn btn-outline btn-sm" data-act="${act}" data-id="${h(id)}">${text}</button>`;
/** data-act 버튼을 한곳에서 처리하고, 실패하면 알린다 */
function onAct(el, map) {
  el.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-act]"); if (!b || !map[b.dataset.act]) return;
    try { await map[b.dataset.act](b.dataset.id, b); } catch (x) { if (!x.locked) alert(x.message); }
  });
}
const accountOpts = (cur) => SL.setup.accounts.filter((a) => a.active).map((a) => `<option value="${a.id}"${a.id === cur ? " selected" : ""}>${h(a.name)}</option>`).join("");
const DOWN = `<span class="sl-seg"><button type="button" data-act="down" data-id="pdf">PDF</button><button type="button" data-act="down" data-id="xlsx">Excel</button><button type="button" data-act="down" data-id="csv">CSV</button></span>`;

// ── 홈 ──
SL.tabs.home = async (el) => {
  const d = await api("/home"), m = d.month;
  const kpi = (n, v, s = "") => `<div class="sl-kpi"><span>${n}</span><b class="${v < 0 ? "sl-red" : ""}">${won(v)}</b><small>${s}</small></div>`;
  el.innerHTML = `${needStart()}
    ${d.changed.length ? `<div class="sl-note">확정한 뒤 명세서가 바뀐 매출: ${h(d.changed.join(", "))} — 매출 탭에서 [명세서 반영]을 눌러 주세요.</div>` : ""}
    <div class="sl-kpis">${kpi("오늘 매출", d.today.sales, `${d.today.count}건`)}${kpi("오늘 수금", d.today.cash["수금"])}${kpi("이번 달 매출", m.sales, `${m.count}건`)}
      ${kpi("이번 달 순이익(추정)", m.net, m.missing_count ? `원가 미입력 ${m.missing_count}건 제외` : "원가 · 경비를 뺀 금액")}${kpi("받을 돈(미수금)", m.ar_total)}${kpi("줄 돈(미지급금)", m.ap_total)}</div>
    <div class="sl-cols">
      <section class="sl-box"><h3>진행 중인 AS ${d.open_tickets.length}건 <span class="sl-gap"></span>${btn("newTicket", "AS 접수")}</h3><div class="sl-scroll">${table(["거래처", "증상", "상태", ">경과"],
        d.open_tickets.map((t) => `<tr><td class="n"><button type="button" class="sl-link" data-act="ticket" data-id="${t.id}">${h(t.customer_name)}</button></td><td class="t">${h(t.symptom)}</td><td>${tag(SL.setup.as.status[t.status])}</td><td class="r">${t.days}일</td></tr>`), "진행 중인 AS 가 없습니다.")}</div></section>
      <section class="sl-box"><h3>30일 안에 끝나는 보증 ${d.expiring.length}대</h3><div class="sl-scroll">${table(["거래처", "장비", "만료일", ">남음"],
        d.expiring.map((a) => `<tr><td class="n">${h(a.customer_name)}</td><td class="t">${h(a.name)}</td><td class="n">${a.warranty_end}</td><td class="r">${a.days_left}일</td></tr>`), "곧 끝나는 보증이 없습니다.")}</div></section>
      <section class="sl-box"><h3>30일 넘은 미수금 <span class="sl-gap"></span>${d.pending ? btn("tab", `확정 대기 명세서 ${d.pending}건`, "sales") : ""}</h3><div class="sl-scroll">${table(["거래처", ">31~60일", ">61~90일", ">90일 초과"],
        d.overdue.map((p) => `<tr><td class="t"><button type="button" class="sl-link" data-act="ledger" data-id="${h(p.customer_id)}">${h(p.name)}</button></td><td class="r">${won(p.aging.d30)}</td><td class="r">${won(p.aging.d60)}</td><td class="r sl-red">${won(p.aging.d90)}</td></tr>`), "30일 넘은 미수금이 없습니다.")}</div></section>
    </div>`;
  onAct(el, { tab: (t) => go(t), ledger: (id) => openLedger(id, "ar"), newTicket: () => openTicket(), ticket: async (id) => openTicket((await api("/tickets")).items.find((t) => t.id === Number(id))) });
};

// ── 매출 ──
SL.tabs.sales = async (el) => {
  const [p, d] = await Promise.all([api("/pending"), api(`/sales?${rangeQ()}`)]);
  const live = d.items.filter((s) => s.status === "confirmed");
  el.innerHTML = `${needStart()}
    <section class="sl-box"><h3>확정 대기 거래명세서 ${p.items.length}건 <small class="sl-mut">견적서와 작업내역서도 거래명세서를 거쳐 여기에 나옵니다.${p.before_start && SL.setup.start_date ? ` 도입일 전 ${p.before_start}건은 뺐습니다.` : ""}</small></h3>
      <div class="sl-scroll" style="max-height:215px">${table(["발행일", "번호", "거래처", "제목", ">합계", ""], p.items.map((s) => `<tr><td class="n">${h(s.issue_date)}</td><td class="n">${h(s.doc_no)}</td>
        <td class="n">${h(s.customer_name || "(없음)")} ${s.customer_id ? "" : tag("거래처 고르기 필요", "warn")}</td><td class="t">${h(s.title)}</td><td class="r">${won(s.total)}</td><td class="r"><button type="button" class="btn btn-primary btn-sm" data-act="confirm" data-id="${h(s.id)}">매출 확정</button></td></tr>`), "확정할 거래명세서가 없습니다. 메인 창에서 거래명세서를 저장하면 여기에 나옵니다.")}</div></section>
    <div class="sl-bar"><h2>매출</h2>${rangeBar()}<input type="search" placeholder="거래처 · 제목 · 번호" data-find aria-label="매출 찾기" />
      <span class="sl-gap"></span><span>합계 <b>${won(live.reduce((a, s) => a + s.total, 0))}</b> · 미수 <b class="sl-red">${won(live.reduce((a, s) => a + s.open, 0))}</b></span></div>
    <div class="sl-box sl-fill">${table(["매출일", "번호", "거래처", "제목", ">합계", ">받은 돈", ">미수", ">원가", ">이익(공급가)", "상태", ""], d.items.map((s) => {
      const ret = s.kind === "return", off = s.status !== "confirmed";
      const state = off ? tag("취소") : ret ? tag("반품", "warn") : s.open === 0 ? tag("완납", "good") : s.paid ? tag("일부", "warn") : tag("미수", "bad");
      return `<tr class="${off ? "off" : ""}" data-text="${h(`${s.customer_name} ${s.title} ${s.doc_no} ${s.statement_no}`.toLowerCase())}"><td class="n">${s.sale_date}</td><td class="n"><button type="button" class="sl-link" data-act="view" data-id="${s.id}">${h(s.doc_no)}</button></td><td class="n">${h(s.customer_name)}</td><td class="t">${h(s.title)}</td>
        <td class="r">${won(s.total)}</td><td class="r">${ret ? "" : won(s.paid)}</td><td class="r">${ret ? "" : won(s.open)}</td><td class="r">${s.cost_total === null ? (off ? "" : tag("미입력", "warn")) : won(s.cost_total)}</td><td class="r ${s.profit < 0 ? "sl-red" : ""}">${s.profit === null ? "" : won(s.profit)}</td>
        <td class="n">${state}${s.returned ? " " + tag(`반품 ${won(s.returned)}`, "warn") : ""}</td><td class="r">${s.changed ? btn("refresh", "명세서 반영", s.id) : ""} ${!off && !ret && s.open ? btn("pay", "수금", s.id) : ""} ${btn("view", "보기", s.id)}</td></tr>`;
    }), "이 기간에 매출이 없습니다.")}</div>`;
  bindRange(el, () => go());
  $("[data-find]", el).oninput = (e) => { const q = e.target.value.trim().toLowerCase(); $$("[data-text]", el).forEach((r) => r.classList.toggle("hidden", !r.dataset.text.includes(q))); };
  onAct(el, {
    confirm: (id) => openConfirm(id), view: (id) => openSale(id),
    pay: (id) => { const s = d.items.find((x) => x.id === Number(id)); openCash("receipt", { customer_id: s.customer_id, amount: s.open, only: `sale:${s.id}` }); },
    refresh: async (id) => { const s = d.items.find((x) => x.id === Number(id)); if (!confirm(`${s.doc_no} 매출을 지금 거래명세서 내용으로 바꿉니다. 받은 돈은 그대로 두고, 금액이 줄면 넘친 만큼 선수금이 됩니다.`)) return; await api(`/sales/${id}/refresh`, "POST"); toast("명세서 내용을 반영했습니다."); go(); },
  });
};

async function openConfirm(id) {
  if ($$(".sl-modal").some((m) => m.dataset.stmt === id)) return; // 같은 명세서의 확정 창이 이미 떠 있다
  const d = await api(`/pending/${encodeURIComponent(id)}`), st = d.statement;
  if (d.sale_id) { toast(`${st.doc_no} 은(는) 이미 매출로 확정했습니다.`); await openSale(d.sale_id); return; }
  if (d.before_start) throw new Error(`${st.doc_no} 은(는) 도입일(${SL.setup.start_date}) 전에 발행한 명세서라 매출로 확정할 수 없습니다. 그 전 거래는 시작 잔액에 넣습니다.`);
  modal({
    title: `매출 확정 · ${st.doc_no}`, size: "wide", saveText: "매출 확정",
    body: `<div class="sl-grid"><label class="w2">거래처 (명세서: ${h(st.customer || "없음")})${custField(d.customer_id, d.customer_id ? "" : st.customer)}</label>
        <label>매출일<input type="date" name="sale_date" value="${h(st.issue_date)}" /></label><label>입금 예정일<input type="date" name="due_date" /></label>
        <label>원가 (부가세 포함, 모르면 비움)<input class="won num" name="cost" inputmode="numeric" /></label><label class="sl-check"><input type="checkbox" name="cost_no_vat" /> 부가세 없는 매입</label><label class="w2">메모<input name="memo" maxlength="500" /></label></div>
      <div class="sl-scroll" style="max-height:190px">${table(["구분", "품명", ">수량", ">단가", ">금액"], st.items.map((i) => `<tr><td class="n">${h(i.category)}</td><td class="t">${h(i.name)}</td><td class="r">${i.qty}</td><td class="r">${won(i.unit_price)}</td><td class="r">${won(i.qty * i.unit_price)}</td></tr>`), "")}</div>
      <div style="text-align:right">합계 <b>${won(st.total)}</b>원 (부가세 포함)</div>
      <div class="sl-sec">보증 대장에 등록할 장비 <small>${st.task_report_id ? "작업내역서에서 온 명세서라 꺼 두었습니다." : "PC 부품은 한 대로 묶었습니다. 대수만큼 따로 등록됩니다."}</small></div>
      <div data-assets>${d.assets.map((a, i) => `<div class="sl-asset ${a.on ? "" : "off"}" data-i="${i}"><input type="checkbox" class="on" aria-label="등록" ${a.on ? "checked" : ""} /><label class="sl-f">장비 이름<input data-k="name" value="${h(a.name)}" /></label>
        <label class="sl-f">대수<input data-k="count" type="number" min="1" max="100" value="${a.count}" /></label><label class="sl-f">보증(개월)<input data-k="months" type="number" min="0" max="120" value="12" /></label><label class="sl-f">시리얼 (여러 대는 쉼표로)<input data-k="serials" data-scan /></label>
        ${a.components.length ? `<div class="parts">구성: ${a.components.map((p) => h(`${p.category} ${p.name}${p.qty > 1 ? ` x${p.qty}` : ""}`)).join(" / ")}</div>` : ""}</div>`).join("") || `<div class="sl-mut">등록할 만한 장비가 없습니다. 필요하면 보증 대장에서 직접 등록하세요.</div>`}</div>`,
    onOpen: (m) => { m.dataset.stmt = id; $("[data-assets]", m).addEventListener("change", (e) => { if (e.target.matches(".on")) e.target.closest(".sl-asset").classList.toggle("off", !e.target.checked); }); },
    save: async (m) => {
      if (!custId(m)) throw new Error("거래처를 목록에서 골라 주세요. 목록에 없으면 이름을 적고 [새 거래처로 등록]을 누르세요.");
      const assets = $$(".sl-asset", m).filter((x) => $(".on", x).checked).map((x) => { const g = (k) => $(`[data-k=${k}]`, x).value.trim(); return { name: g("name"), count: num(g("count")), warranty_months: num(g("months")), serials: g("serials").split(",").map((s) => s.trim()).filter(Boolean), components: d.assets[x.dataset.i].components }; });
      const r = await api("/sales", "POST", { ...values(m), statement_id: id, customer_id: custId(m), assets });
      toast(`매출 ${r.doc_no} 을(를) 확정했습니다.`); go();
    },
  });
}

async function openSale(id) {
  const d = await api(`/sales/${id}`), s = d.sale, live = s.status === "confirmed", sale = s.kind === "sale";
  const m = modal({
    title: `${sale ? "매출" : "반품"} ${s.doc_no}${live ? "" : " (취소됨)"}`, size: "wide", save: live && sale ? async (x) => { await api(`/sales/${id}`, "PUT", values(x)); toast("저장했습니다."); go(); } : null,
    extra: live ? `${btn("cancel", sale ? "매출 취소" : "반품 취소")}${sale ? btn("ret", "반품") + (s.open ? btn("pay", "수금") : "") : ""}` : "",
    body: `<div><b>${h(s.customer_name)}</b> · ${h(s.title)} ${s.statement_no ? `<span class="sl-mut">명세서 ${h(s.statement_no)}</span>` : ""}</div>
      <div class="sl-kpis" style="grid-template-columns:repeat(4,1fr)"><div class="sl-kpi"><span>합계</span><b>${won(s.total)}</b></div><div class="sl-kpi"><span>받은 돈</span><b>${won(s.paid)}</b></div><div class="sl-kpi"><span>미수</span><b>${won(s.open)}</b></div><div class="sl-kpi"><span>이익(공급가)</span><b>${s.profit === null ? "원가 미입력" : won(s.profit)}</b><small>${h(s.cost_source)}</small></div></div>
      ${live && sale ? `<div class="sl-grid"><label>매출일<input type="date" name="sale_date" value="${s.sale_date}" /></label><label>입금 예정일<input type="date" name="due_date" value="${s.due_date}" /></label><label>원가 직접 입력<input class="won num" name="cost" inputmode="numeric" value="${s.cost === null ? "" : won(s.cost)}" placeholder="비우면 연결한 매입" /></label><label class="sl-check"><input type="checkbox" name="cost_no_vat" ${s.cost_no_vat ? "checked" : ""} /> 부가세 없는 매입</label><label class="w4">메모<input name="memo" value="${h(s.memo)}" /></label></div>` : ""}
      ${d.items.length ? `<div class="sl-scroll" style="max-height:200px">${table(["구분", "품명", ">수량", ">단가", ">금액"], d.items.map((i) => `<tr><td class="n">${h(i.category)}</td><td class="t">${h(i.name)}</td><td class="r">${i.qty}</td><td class="r">${won(i.unit_price)}</td><td class="r">${won(i.qty * i.unit_price)}</td></tr>`), "")}</div>` : ""}
      ${d.payments.length ? `<div class="sl-sec">받은 돈</div>${table(["날짜", "종류", ">이 매출에 배분", "메모"], d.payments.map((p) => `<tr><td>${p.tx_date}</td><td>${h(SL.setup.cash_types[p.type])}</td><td class="r">${won(p.amount)}</td><td class="t">${h(p.memo)}</td></tr>`), "")}` : ""}
      ${d.purchases.length ? `<div class="sl-sec">연결한 매입</div>${table(["날짜", "번호", "매입처", "내용", ">합계"], d.purchases.map((p) => `<tr><td>${p.purchase_date}</td><td>${h(p.doc_no)}</td><td>${h(p.customer_name)}</td><td class="t">${h(p.title)}</td><td class="r">${won(p.total)}</td></tr>`), "")}` : ""}
      ${d.returns.length ? `<div class="sl-sec">반품</div>${table(["날짜", "번호", ">금액", "메모"], d.returns.map((p) => `<tr><td>${p.sale_date}</td><td>${h(p.doc_no)}</td><td class="r">${won(p.total)}</td><td class="t">${h(p.memo)}</td></tr>`), "")}` : ""}
      ${d.assets.length ? `<div class="sl-sec">보증 등록한 장비</div><div>${d.assets.map((a) => h(`${a.asset_code} ${a.name}${a.serial_no ? ` (${a.serial_no})` : ""} ~ ${a.warranty_end}`)).join("<br>")}</div>` : ""}
      <div class="sl-log">${d.log.map((l) => h(logText(l))).join("<br>")}</div>`,
  });
  onAct(m, {
    cancel: async () => {
      if (!confirm(`${s.doc_no} 을(를) 취소할까요?\n${sale ? "받은 돈은 지우지 않고 선수금으로 남습니다. 거래명세서는 다시 확정 대기가 됩니다." : "반품 금액만큼 미수금이 다시 늘어납니다."}`)) return;
      try { await api(`/sales/${id}/cancel`, "POST", {}); } catch (e) { if (e.code !== "confirm" || !confirm(e.message)) { if (e.code !== "confirm") throw e; return; } await api(`/sales/${id}/cancel`, "POST", { force: true }); }
      m.close(); toast("취소했습니다."); go();
    },
    pay: () => { m.close(); openCash("receipt", { customer_id: s.customer_id, amount: s.open, only: `sale:${s.id}` }); },
    ret: () => modal({
      title: `반품 · ${s.doc_no}`, size: "small", saveText: "반품 저장",
      body: `<label class="sl-f">반품일<input type="date" name="sale_date" value="${today()}" /></label><label class="sl-f">반품 금액 (최대 ${won(s.total - s.returned)}원)<input class="won num" name="amount" inputmode="numeric" value="${won(s.total - s.returned)}" /></label>
        <label class="sl-f sl-check"><input type="checkbox" name="goods_back" checked /> 물건을 돌려받음 (원가도 같은 비율로 되돌림)</label><label class="sl-f">메모<input name="memo" /></label><div class="sl-mut">이미 받은 돈을 돌려줬으면 입출금에서 [고객 환불]도 넣어 주세요.</div>`,
      save: async (x) => { await api(`/sales/${id}/return`, "POST", values(x)); m.close(); toast("반품을 저장했습니다."); go(); },
    }),
  });
}

// ── 입출금 ──
const SIGN = { receipt: 1, refund_in: 1, other_in: 1, transfer: 0, offset: 0 };
SL.tabs.cash = async (el) => {
  const d = await api(`/cash?${rangeQ()}`); SL.setup.accounts = d.accounts;
  el.innerHTML = `${needStart()}<div class="sl-bar"><h2>입출금</h2>${rangeBar()}<span class="sl-gap"></span>
      ${btn("new", "수금", "receipt")}${btn("new", "지급", "payment")}${btn("new", "경비", "expense")}${btn("new", "그 밖의 거래", "transfer")}</div>
    <div class="sl-bar">${d.accounts.filter((a) => a.active || a.balance).map((a) => `<span class="sl-tag">${h(a.name)} <b class="${a.balance < 0 ? "sl-red" : ""}">${won(a.balance)}</b></span>`).join("") || `<span class="sl-mut">설정에서 통장 · 현금 · 카드를 먼저 등록하세요.</span>`}</div>
    <div class="sl-box sl-fill">${table(["날짜", "종류", "거래처 · 구분", "계좌", ">금액", "메모", "배분", ""], d.items.map((t) => { const off = t.status !== "confirmed", sg = SIGN[t.type] ?? -1;
      return `<tr class="${off ? "off" : ""}"><td class="n">${t.tx_date}</td><td class="n">${h(t.type_name)}</td><td class="t">${h(t.customer_name || t.category)}</td><td class="n">${h([t.account, t.to_account].filter(Boolean).join(" → "))}</td><td class="r ${sg < 0 ? "sl-red" : ""}">${sg < 0 ? "-" : ""}${won(t.amount)}</td><td class="t">${h(t.memo)}</td>
        <td class="n">${off || !["receipt", "payment", "offset"].includes(t.type) ? "" : t.unallocated ? tag(`${t.type === "payment" ? "선급" : "선수"} ${won(t.unallocated)}`, "warn") : tag("전표에 배분됨", "good")}</td>
        <td class="r">${off ? "" : `${["receipt", "payment"].includes(t.type) ? btn("alloc", "배분", t.id) : ""} ${btn("cancel", "취소", t.id)}`}</td></tr>`; }), "이 기간에 입출금이 없습니다.")}</div>`;
  bindRange(el, () => go());
  onAct(el, {
    new: (type) => openCash(type),
    cancel: async (id) => { const t = d.items.find((x) => x.id === Number(id)); if (!confirm(`${t.tx_date} ${t.type_name} ${won(t.amount)}원을 취소할까요? 기록은 취소로 남습니다.`)) return; await api(`/cash/${id}/cancel`, "POST"); toast("취소했습니다."); go(); },
    alloc: (id) => openAlloc(d.items.find((x) => x.id === Number(id))),
  });
};
async function allocTable(customer, side, cashId, picked) {
  const d = await api(`/open-items?${new URLSearchParams({ customer_id: customer, side, cash_id: cashId || 0 })}`);
  const cur = new Map((picked || []).map((a) => [`${a.target}:${a.target_id ?? ""}`, a.amount]));
  return { balance: d.balance, html: table(["날짜", "번호", "내용", ">남은 금액", ">이번에 배분"], d.items.map((i) => { const k = `${i.target}:${i.target_id ?? ""}`;
    return `<tr><td class="n">${i.date}</td><td class="n">${h(i.doc_no)}</td><td class="t">${h(i.title)}</td><td class="r">${won(i.open)}</td><td class="r"><input class="won num" style="width:120px" inputmode="numeric" data-alloc="${k}" data-open="${i.open}" value="${cur.get(k) ? won(cur.get(k)) : ""}" /></td></tr>`; }), "남은 전표가 없습니다. 넣는 금액은 모두 선수금(선급금)이 됩니다.") };
}
const readAlloc = (el) => $$("[data-alloc]", el).map((x) => { const [target, id] = x.dataset.alloc.split(":"); return { target, target_id: id ? Number(id) : null, amount: num(x.value) }; }).filter((a) => a.amount);
async function openAlloc(t) {
  const a = await allocTable(t.customer_id, t.type === "receipt" ? "ar" : "ap", t.id, t.allocations);
  const m = modal({ title: `배분 · ${t.customer_name} ${won(t.amount)}원`, body: `<div class="sl-scroll" style="max-height:50vh">${a.html}</div>`, extra: btn("auto", "오래된 것부터 자동"),
    save: async (x) => { await api(`/cash/${t.id}/allocations`, "POST", { allocations: readAlloc(x) }); toast("배분했습니다."); go(); } });
  onAct(m, { auto: async () => { await api(`/cash/${t.id}/allocations`, "POST", {}); m.close(); toast("오래된 것부터 배분했습니다."); go(); } });
}
function openCash(type = "receipt", pre = {}) {
  if (!SL.setup.accounts.some((a) => a.active)) { alert("설정에서 통장 · 현금 · 카드를 먼저 등록해 주세요."); go("setup"); return; }
  modal({
    title: "입출금 넣기",
    body: `<div class="sl-grid"><label>종류<select name="type">${opts(SL.setup.cash_types, type)}</select></label><label>날짜<input type="date" name="tx_date" value="${today()}" /></label><label class="w2">금액<input class="won num" name="amount" inputmode="numeric" value="${pre.amount ? won(pre.amount) : ""}" autofocus /></label>
        <label class="w2" data-for="cust">거래처${custField(pre.customer_id || "")}</label><label class="w2" data-for="cat">경비 구분<select name="category"><option value="">고르세요</option>${SL.setup.expense_categories.map((x) => `<option>${h(x)}</option>`).join("")}</select></label>
        <label class="w2" data-for="acc"><span data-accname>계좌</span><select name="account_id">${accountOpts()}</select></label><label class="w2" data-for="to">받는 계좌<select name="to_account_id">${accountOpts()}</select></label><label class="w4">메모<input name="memo" /></label></div>
      <div data-for="alloc"><div class="sl-sec">전표에 배분 <span data-bal class="sl-mut"></span><span class="sl-gap"></span><label class="sl-check" style="font-weight:400"><input type="checkbox" data-manual ${pre.only ? "checked" : ""} /> 직접 나누기 (끄면 오래된 것부터 자동)</label></div><div data-list class="sl-scroll" style="max-height:230px"></div></div>
      <div class="sl-mut" data-help></div>`,
    onOpen: (m) => {
      const HELP = { offset: "같은 거래처의 받을 돈과 줄 돈을 서로 지웁니다. 통장 잔액은 바뀌지 않습니다.", other_in: "대표자 입금 · 대출처럼 매출이 아닌 돈입니다. 손익에 넣지 않습니다.", other_out: "대표자 인출 · 대출 상환처럼 경비가 아닌 돈입니다. 손익에 넣지 않습니다.", refund_out: "고객에게 돌려준 돈입니다. 먼저 매출에서 반품을 넣어 주세요.", refund_in: "매입처에서 돌려받은 돈입니다. 반품한 매입은 단가를 음수로 넣어 주세요." };
      let seq = 0;
      const sync = async () => {
        const t = $("[name=type]", m).value, show = (k, on) => $(`[data-for=${k}]`, m).classList.toggle("hidden", !on);
        const cust = ["receipt", "payment", "refund_out", "refund_in", "offset"].includes(t), split = t === "receipt" || t === "payment", id = custId(m), manual = $("[data-manual]", m).checked;
        show("cust", cust); show("cat", t === "expense"); show("acc", t !== "offset"); show("to", t === "transfer"); show("alloc", split && !!id);
        $("[data-accname]", m).textContent = t === "transfer" ? "보내는 계좌" : "계좌"; $("[data-help]", m).textContent = HELP[t] || "";
        if (!split || !id) return;
        const no = ++seq, a = await allocTable(id, t === "receipt" ? "ar" : "ap", 0, pre.only && t === type && id === pre.customer_id ? [{ target: pre.only.split(":")[0], target_id: pre.only.split(":")[1], amount: pre.amount }] : []).catch((e) => { m.fail(e); return null; });
        if (!a || no !== seq) return;
        $("[data-list]", m).innerHTML = a.html; $("[data-list]", m).classList.toggle("hidden", !manual); $("[data-bal]", m).textContent = `지금 ${t === "receipt" ? "미수금" : "미지급금"} ${won(a.balance)}원`;
        follow();
      };
      // 한 전표에서 연 창: 배분 칸을 직접 고치기 전까지는 금액을 따라간다(일부만 받거나 줄 때)
      let touched = false;
      const follow = () => { const x = pre.only && !touched && $(`[data-alloc="${pre.only}"]`, m); if (x) x.value = won(Math.min(num($("[name=amount]", m).value), num(x.dataset.open))); };
      $("[data-list]", m).addEventListener("input", () => { touched = true; }); $("[name=amount]", m).addEventListener("input", follow);
      m.addEventListener("cust", sync); $("[name=type]", m).onchange = sync; $("[data-manual]", m).onchange = () => $("[data-list]", m).classList.toggle("hidden", !$("[data-manual]", m).checked); sync();
    },
    save: async (m) => {
      const v = values(m), split = v.type === "receipt" || v.type === "payment";
      if (v.type !== "expense") v.category = "";
      await api("/cash", "POST", { ...v, customer_id: custId(m), ...(split && $("[data-manual]", m).checked ? { allocations: readAlloc(m) } : {}) }); toast("저장했습니다."); go();
    },
  });
}

// ── 매입 ──
SL.tabs.purchases = async (el) => {
  const d = await api(`/purchases?${rangeQ()}`), live = d.items.filter((p) => p.status === "confirmed");
  el.innerHTML = `${needStart()}<div class="sl-bar"><h2>매입</h2>${rangeBar()}<span class="sl-gap"></span><span>합계 <b>${won(live.reduce((a, p) => a + p.total, 0))}</b> · 미지급 <b class="sl-red">${won(live.reduce((a, p) => a + p.open, 0))}</b></span>${btn("new", "매입 넣기")}</div>
    <div class="sl-box sl-fill">${table(["매입일", "번호", "매입처", "내용", ">합계", ">지급", ">미지급", "연결한 매출", ""], d.items.map((p) => { const off = p.status !== "confirmed";
      return `<tr class="${off ? "off" : ""}"><td class="n">${p.purchase_date}</td><td class="n">${h(p.doc_no)}</td><td class="n">${h(p.customer_name)}</td><td class="t">${h(p.title)}${p.items.length > 1 ? ` 외 ${p.items.length - 1}` : ""}</td><td class="r">${won(p.total)}</td><td class="r">${won(p.paid)}</td><td class="r">${won(p.open)}</td><td class="n">${h(p.sale_no || "")}</td>
        <td class="r">${off ? "" : `${p.open ? btn("pay", "지급", p.id) : ""} ${btn("edit", "고치기", p.id)} ${btn("cancel", "취소", p.id)}`}</td></tr>`; }), "이 기간에 매입이 없습니다.")}</div>`;
  bindRange(el, () => go());
  const get = (id) => d.items.find((x) => x.id === Number(id));
  onAct(el, { new: () => openPurchase(), edit: (id) => openPurchase(get(id)), pay: (id) => openCash("payment", { customer_id: get(id).customer_id, amount: get(id).open, only: `purchase:${id}` }),
    cancel: async (id) => { if (!confirm(`매입 ${get(id).doc_no} 을(를) 취소할까요? 지급한 돈은 선급금으로 남습니다.`)) return; await api(`/purchases/${id}/cancel`, "POST"); toast("취소했습니다."); go(); } });
};
/** Excel 이나 웹 표에서 복사한 줄 → 품목. 탭으로 나뉜 줄에서 글자가 가장 긴 칸이 품명, 뒤에 나오는 숫자 두 개가 수량 · 단가다. */
function parsePaste(text) {
  const out = [];
  for (const line of text.split(/\r?\n/)) {
    const cells = line.split("\t").map((s) => s.trim()).filter(Boolean); if (!cells.length) continue;
    const isNum = (s) => /^-?[\d,]+\s*(원|개|EA)?$/i.test(s), words = cells.filter((s) => !isNum(s)); if (!words.length) continue;
    const name = words.reduce((a, b) => (b.length > a.length ? b : a)), nums = cells.slice(cells.indexOf(name) + 1).filter(isNum).map((s) => num(s.replace(/(원|개|EA)$/i, "")));
    if (!nums.length && cells.length > 1) continue; // 머리글 줄
    const [a, b] = nums; out.push(b === undefined ? { name, qty: 1, unit_price: a || 0 } : a > 0 && a < 1000 ? { name, qty: a, unit_price: b } : { name, qty: b > 0 && b < 1000 ? b : 1, unit_price: a });
  }
  return out;
}
async function openPurchase(p) {
  const all = SL.setup.start_date ? (await api(`/sales?start=${SL.setup.start_date}&end=9999-12-31`)).items.filter((s) => s.kind === "sale" && s.status === "confirmed") : [];
  const row = (i = {}) => `<tr><td style="width:110px"><input data-k="category" value="${h(i.category || "")}" aria-label="구분" /></td><td><input data-k="name" value="${h(i.name || "")}" aria-label="품명" /></td><td style="width:70px"><input data-k="qty" class="num" type="number" min="1" value="${i.qty || 1}" aria-label="수량" /></td><td style="width:130px"><input data-k="unit_price" class="won num" inputmode="numeric" value="${i.unit_price ? won(i.unit_price) : ""}" aria-label="단가" /></td><td style="width:60px"><button type="button" class="btn btn-outline btn-sm" data-act="del">빼기</button></td></tr>`;
  const m = modal({
    title: p ? `매입 고치기 · ${p.doc_no}` : "매입 넣기", size: "wide",
    body: `<div class="sl-grid"><label class="w2">매입처${custField(p?.customer_id, p?.customer_name)}</label><label>매입일<input type="date" name="purchase_date" value="${p?.purchase_date || today()}" /></label><label>지급 예정일<input type="date" name="due_date" value="${p?.due_date || ""}" /></label>
        <label class="w3">어느 매출의 원가인가요 (바로 납품한 물건이면 고르기)<select name="sale_id"><option value="">연결 안 함</option>${all.map((s) => `<option value="${s.id}"${s.id === p?.sale_id ? " selected" : ""}>${h(`${s.sale_date} ${s.customer_name} · ${s.title} (${won(s.total)})`)}</option>`).join("")}</select></label>
        <label class="sl-check"><input type="checkbox" name="no_vat" ${p?.no_vat ? "checked" : ""} /> 부가세 없는 매입(개인 등)</label><label class="w2">제목<input name="title" value="${h(p?.title || "")}" placeholder="비우면 첫 품목 이름" /></label><label class="w2">메모<input name="memo" value="${h(p?.memo || "")}" /></label></div>
      <div class="sl-sec">품목 <small>단가는 부가세 포함. 반품한 매입은 단가를 음수로.</small><span class="sl-gap"></span>${btn("paste", "붙여넣기")}${btn("add", "줄 더하기")}</div>
      <table class="sl-table sl-items"><thead><tr><th>구분</th><th>품명</th><th>수량</th><th>단가</th><th></th></tr></thead><tbody>${(p?.items || [{}]).map(row).join("")}</tbody></table><div style="text-align:right">합계 <b data-sum>0</b>원</div>`,
    save: async (x) => { await api("/purchases", "POST", { ...values(x), id: p?.id, customer_id: custId(x), items: read() }); toast("매입을 저장했습니다."); go(); },
  });
  const read = () => $$(".sl-items tbody tr", m).map((r) => Object.fromEntries($$("[data-k]", r).map((x) => [x.dataset.k, x.value.trim()]))).filter((i) => i.name);
  const sum = () => { $("[data-sum]", m).textContent = won(read().reduce((a, i) => a + num(i.qty) * num(i.unit_price), 0)); };
  m.addEventListener("input", sum); sum();
  onAct(m, {
    add: () => { $("tbody", m).insertAdjacentHTML("beforeend", row()); $("tbody tr:last-child [data-k=name]", m).focus(); }, del: (_i, b) => { b.closest("tr").remove(); sum(); },
    paste: () => modal({ title: "품목 붙여넣기", saveText: "넣기", body: `<div class="sl-mut">Excel 이나 컴퓨존 주문내역 표에서 품명 · 수량 · 단가 줄을 복사해 붙여넣으세요. 넣은 뒤 수량과 단가를 꼭 확인해 주세요.</div><textarea rows="10" name="t" style="width:100%"></textarea>`,
      save: (x) => { const items = parsePaste($("textarea", x).value); if (!items.length) throw new Error("읽을 수 있는 품목이 없습니다. 품명 · 수량 · 단가가 있는 줄을 복사해 주세요."); $$(".sl-items tbody tr", m).forEach((r) => { if (!$("[data-k=name]", r).value.trim()) r.remove(); }); $("tbody", m).insertAdjacentHTML("beforeend", items.map(row).join("")); sum(); } }),
  });
}

// ── 거래처 잔액 · 원장 ──
SL.tabs.partners = async (el) => {
  const d = await api("/partners"), sum = (f) => won(d.items.reduce((a, p) => a + f(p), 0));
  el.innerHTML = `${needStart()}<div class="sl-bar"><h2>거래처 잔액</h2><input type="search" data-find placeholder="거래처 찾기" aria-label="거래처 찾기" /><label class="sl-check" style="display:flex"><input type="checkbox" data-zero /> 잔액 0원도 보기</label><span class="sl-gap"></span>
      <span>미수금 <b class="sl-red">${sum((p) => p.ar)}</b> · 미지급금 <b>${sum((p) => p.ap)}</b></span>${btn("open", "시작 잔액 넣기")}</div>
    <div class="sl-box sl-fill">${table(["거래처", "전화", ">미수금", ">30일 이내", ">31~60일", ">61~90일", ">90일 초과", ">미지급금", "마지막 거래", ""], d.items.map((p) => `<tr data-text="${h(`${p.name} ${p.phone}`.toLowerCase())}" data-empty="${!p.ar && !p.ap}"><td class="t"><button type="button" class="sl-link" data-act="ledger" data-id="${h(p.customer_id)}">${h(p.name)}</button></td><td class="n">${h(p.phone)}</td>
      <td class="r"><b>${won(p.ar)}</b></td><td class="r">${won(p.aging.d0)}</td><td class="r">${won(p.aging.d30)}</td><td class="r">${won(p.aging.d60)}</td><td class="r ${p.aging.d90 ? "sl-red" : ""}">${won(p.aging.d90)}</td><td class="r">${won(p.ap)}</td><td class="n">${p.last}</td><td class="r">${btn("ledger", "원장", p.customer_id)} ${btn("open", "시작 잔액", p.customer_id)}</td></tr>`), "거래나 시작 잔액이 있는 거래처가 없습니다.")}</div>`;
  const filter = () => { const q = $("[data-find]", el).value.trim().toLowerCase(), z = $("[data-zero]", el).checked; $$("[data-text]", el).forEach((r) => r.classList.toggle("hidden", !r.dataset.text.includes(q) || (!z && r.dataset.empty === "true"))); };
  $("[data-find]", el).oninput = filter; $("[data-zero]", el).onchange = filter; filter();
  onAct(el, { ledger: (id) => { const p = d.items.find((x) => x.customer_id === id); openLedger(id, p.ar || !p.ap ? "ar" : "ap"); }, open: (id) => openPartner(d.items.find((x) => x.customer_id === id), d.items) });
};
function openPartner(p, all) {
  modal({
    title: "거래처 시작 잔액", body: `<div class="sl-mut">도입일(${h(SL.setup.start_date || "미정")}) 아침에 남아 있던 금액을 적습니다.</div><div class="sl-grid"><label class="w2">거래처${custField(p?.customer_id)}</label><label class="w2">사업자번호<input name="biz_no" value="${h(p?.biz_no || "")}" /></label>
      <label class="w2">받을 돈(미수금)<input class="won num" name="opening_ar" inputmode="numeric" value="${won(p?.opening_ar)}" /></label><label class="w2">줄 돈(미지급금)<input class="won num" name="opening_ap" inputmode="numeric" value="${won(p?.opening_ap)}" /></label><label class="w4">메모<input name="memo" value="${h(p?.memo || "")}" /></label></div>`,
    onOpen: (m) => m.addEventListener("cust", () => { const x = all.find((y) => y.customer_id === custId(m)) || {}; for (const k of ["biz_no", "memo"]) $(`[name=${k}]`, m).value = x[k] || ""; for (const k of ["opening_ar", "opening_ap"]) $(`[name=${k}]`, m).value = won(x[k]); }),
    save: async (m) => { if (!custId(m)) throw new Error("거래처를 골라 주세요."); await api(`/partners/${encodeURIComponent(custId(m))}`, "PUT", values(m)); toast("저장했습니다."); go(); },
  });
}
function openLedger(id, side) {
  let q = { customer_id: id, side, start: SL.setup.start_date || monthOf(0)[0], end: today() };
  if (q.end < q.start) q.end = q.start; // 도입일이 앞날일 때
  const m = modal({ title: "거래처 원장", size: "wide", body: `<div data-led></div>` });
  const draw = async () => {
    const d = await api(`/ledger?${new URLSearchParams(q)}`), n = q.side === "ar";
    $("[data-led]", m).innerHTML = `<div class="sl-bar" style="margin-bottom:8px"><b>${h(d.name)}</b><span class="sl-seg"><button type="button" data-act="side" data-id="ar" class="${n ? "active" : ""}">받을 돈</button><button type="button" data-act="side" data-id="ap" class="${n ? "" : "active"}">줄 돈</button></span>
        <input type="date" data-a aria-label="시작일" value="${q.start}" /> ~ <input type="date" data-b aria-label="끝일" value="${q.end}" /><span class="sl-gap"></span>${DOWN}${btn("mail", "이메일")}</div>
      <div class="sl-scroll" style="max-height:60vh">${table(["날짜", "구분", "번호", "내용", ">증가", ">감소", ">잔액"], [`<tr><td>${d.start}</td><td>이월</td><td></td><td></td><td></td><td></td><td class="r">${won(d.carried)}</td></tr>`, ...d.rows.map((r) => `<tr><td class="n">${r.date}</td><td class="n">${h(r.kind)}</td><td class="n">${h(r.doc_no)}</td><td class="t">${h(r.title)}</td><td class="r">${r.plus ? won(r.plus) : ""}</td><td class="r">${r.minus ? won(r.minus) : ""}</td><td class="r">${won(r.balance)}</td></tr>`),
        `<tr><td colspan="4"><b>합계</b></td><td class="r"><b>${won(d.plus)}</b></td><td class="r"><b>${won(d.minus)}</b></td><td class="r"><b>${won(d.balance)}</b></td></tr>`], "")}</div>`;
    $$("[data-a], [data-b]", m).forEach((x) => (x.onchange = () => { const a = $("[data-a]", m).value, b = $("[data-b]", m).value; if (a && b && a <= b) { q = { ...q, start: a, end: b }; draw().catch(m.fail); } }));
  };
  onAct(m, { side: (s) => { q = { ...q, side: s }; return draw(); }, down: (fmt, b) => download({ kind: "ledger", fmt, ...q }, b), mail: () => openMail(q) });
  draw().catch((e) => { if (!e.locked) m.fail(e); });
}
async function openMail(q) {
  const d = await api("/ledger/mail-draft", "POST", q);
  modal({
    title: "거래처 원장 이메일", saveText: "보내기",
    body: `${d.account.configured ? `<div class="sl-mut">보내는 계정: ${h(d.account.user)}</div>` : `<div class="sl-note">보내는 Gmail 계정이 없습니다. 메인 창의 설정 → 견적요소에서 이메일 설정을 먼저 해 주세요.</div>`}
      <label class="sl-f">받는 사람<input name="to" value="${h(d.to)}" /></label><label class="sl-f">참조<input name="cc" value="${h(d.cc)}" /></label><label class="sl-f">제목<input name="subject" value="${h(d.subject)}" /></label><label class="sl-f">본문<textarea name="body" rows="10">${h(d.body)}</textarea></label>
      <div class="sl-bar">첨부: ${[["pdf", "PDF"], ["xlsx", "Excel"], ["csv", "CSV"]].map(([k, n]) => `<label class="sl-check" style="display:flex"><input type="checkbox" data-at="${k}" ${k === "pdf" ? "checked" : ""} /> ${n}</label>`).join("")}</div>`,
    save: async (m) => { await api("/api/mail/send", "POST", { ...values(m), draft_id: d.draft_id, attach: $$("[data-at]:checked", m).map((x) => x.dataset.at).concat($("[data-at]:checked", m) ? [] : ["none"]) }); toast("메일을 보냈습니다."); },
  });
}

// ── 보고서 ──
SL.tabs.report = async (el) => {
  const d = await api(`/report?${rangeQ()}`), line = (n, v, b) => `<tr><td>${b ? `<b>${n}</b>` : n}</td><td class="r ${v < 0 ? "sl-red" : ""}">${b ? `<b>${won(v)}</b>` : won(v)}</td></tr>`;
  const box = (t, rows, note = "") => `<section class="sl-box"><h3>${t}</h3><div class="sl-scroll">${table(["항목", ">금액"], rows, "없음")}${note}</div></section>`;
  el.innerHTML = `<div class="sl-bar"><h2>보고서</h2>${rangeBar()}<span class="sl-gap"></span>${DOWN}</div>
    ${d.missing_count ? `<div class="sl-note">원가를 모르는 매출 ${d.missing_count}건(공급가 ${won(d.missing_supply)}원)은 이익에 넣지 않았습니다. 매출을 열어 원가를 적거나 매입을 연결하면 들어갑니다.</div>` : ""}
    <div class="sl-cols">${box("손익 (부가세 뺀 금액)", [line("매출 (부가세 포함)", d.sales), line("매출 공급가", d.sales_supply), line("원가를 아는 매출 공급가", d.known_supply), line("원가 공급가", -d.cost_supply), line("매출총이익", d.gross, 1), ...Object.entries(d.expense).sort((a, b) => b[1] - a[1]).map(([k, v]) => line(`경비 · ${h(k)}`, -v)), line("순이익 (추정)", d.net, 1)], `<div class="sl-empty">경비는 적은 금액 그대로 뺍니다. 세금 신고용 숫자가 아닙니다.</div>`)}
      ${box("돈의 흐름", [...Object.entries(d.cash).filter((x) => x[1]).map(([k, v]) => line(h(k), v)), line("매입 합계", d.purchases), ...d.accounts.map((a) => line(`잔액 · ${h(a.name)}`, a.balance, 1)), line("지금 미수금", d.ar_total), line("지금 미지급금", d.ap_total)])}
      <section class="sl-box"><h3>거래처별 매출 (많은 순 20곳)</h3><div class="sl-scroll">${table(["거래처", ">매출", ">이익(공급가)"], d.customers.map((c) => `<tr><td class="t">${h(c.name)}</td><td class="r">${won(c.total)}</td><td class="r">${won(c.profit)}${c.missing ? " " + tag(`원가 미입력 ${c.missing}`, "warn") : ""}</td></tr>`), "이 기간에 매출이 없습니다.")}</div></section></div>`;
  bindRange(el, () => go());
  onAct(el, { down: (fmt, b) => download({ kind: "report", fmt, start: SL.range[0], end: SL.range[1] }, b) });
};

// ── 설정 ──
SL.tabs.setup = async (el) => {
  await loadSetup(); const s = SL.setup, kinds = { bank: "통장", cash: "현금", card: "카드" };
  el.innerHTML = `<div class="sl-set">
    <section class="sl-box"><h3>1. 도입일</h3><div class="sl-in"><div class="sl-mut">이 날부터의 거래만 장부에 넣습니다. 그 전 거래는 옮기지 않고 도입일 아침의 잔액만 적습니다. 지금 바로 시험해 보려면 오늘 날짜로 정하세요.</div>
      <div class="sl-bar"><input type="date" data-start aria-label="도입일" value="${s.start_date || monthOf(1)[0]}" />${btn("start", s.start_date ? "바꾸기" : "정하기")}${s.start_date ? "" : tag("아직 안 정함", "warn")}</div></div></section>
    <section class="sl-box"><h3>2. 통장 · 현금 · 카드 <span class="sl-gap"></span>${btn("acc", "더하기")}</h3><div class="sl-scroll">${table(["이름", "종류", ">시작 잔액", ">지금 잔액", ""], s.accounts.map((a) => `<tr><td>${h(a.name)} ${a.active ? "" : tag("안 씀")}</td><td>${kinds[a.type]}</td><td class="r">${won(a.opening_balance)}</td><td class="r">${won(a.balance)}</td><td class="r">${btn("acc", "고치기", a.id)}</td></tr>`), "등록한 계좌가 없습니다.")}</div></section>
    <section class="sl-box"><h3>3. 거래처 시작 잔액</h3><div class="sl-in"><div class="sl-mut">도입일에 받을 돈이나 줄 돈이 남아 있던 거래처만 넣으면 됩니다.</div><div class="sl-bar">${btn("partners", "거래처 잔액으로 가기")}</div></div></section>
    <section class="sl-box"><h3>월 마감</h3><div class="sl-in"><div class="sl-mut">숫자를 다 맞춘 달을 잠급니다. 마감한 달의 매출 · 매입 · 입출금은 고치거나 취소할 수 없습니다.</div>
      <div class="sl-bar"><input type="month" data-ym aria-label="마감할 달" value="${monthOf(-1)[0].slice(0, 7)}" />${btn("close", "마감하기")}</div><div class="sl-bar">${s.closings.map((y) => `${tag(y, "good")}${btn("reopen", "풀기", y)}`).join("") || `<span class="sl-mut">마감한 달이 없습니다.</span>`}</div></div></section>
    <section class="sl-box"><h3>PIN</h3><div class="sl-in"><div class="sl-mut">서버 PC 에서만 바꿀 수 있습니다. 바꾸면 다른 PC 의 로그인이 풀립니다.</div><div class="sl-bar">${btn("pin", "PIN 바꾸기")}</div></div></section>
    <section class="sl-box"><h3>자료 보관</h3><div class="sl-in"><div>장부는 서버 PC 의 data\\sales\\sales.db 한 파일입니다. 하루에 한 번 data\\sales\\backup 에 자동으로 사본을 남기고(최근 30개), 메인 창의 전체 백업에도 들어갑니다.</div><div class="sl-mut">PC 마다 프로그램을 따로 켜면 장부가 나뉩니다. 서버 PC 한 대에서만 켜고 다른 PC 는 그 주소로 접속하세요.</div></div></section></div>`;
  onAct(el, {
    start: async () => { await api("/start-date", "POST", { start_date: $("[data-start]", el).value }); toast("도입일을 정했습니다."); go(); },
    partners: () => go("partners"),
    close: async () => { const ym = $("[data-ym]", el).value; if (!confirm(`${ym} 을(를) 마감할까요?`)) return; await api("/closings", "POST", { ym, closed: true }); go(); },
    reopen: async (ym) => { if (!confirm(`${ym} 마감을 풀까요?`)) return; await api("/closings", "POST", { ym, closed: false }); go(); },
    pin: () => modal({ title: "PIN 바꾸기", size: "small", body: `<label class="sl-f">새 PIN (숫자 4~12자리)<input type="password" inputmode="numeric" name="pin" /></label><label class="sl-f">한 번 더<input type="password" inputmode="numeric" name="again" /></label>`,
      save: async (m) => { const v = values(m); if (v.pin !== v.again) throw new Error("두 번 적은 PIN 이 다릅니다."); await api("/pin", "POST", { pin: v.pin }); toast("PIN 을 바꿨습니다."); } }),
    acc: (id) => { const a = s.accounts.find((x) => x.id === Number(id)); modal({ title: a ? "계좌 고치기" : "계좌 더하기", size: "small", body: `<label class="sl-f">이름<input name="name" value="${h(a?.name || "")}" placeholder="예: 국민은행, 매장 현금" /></label><label class="sl-f">종류<select name="type">${opts(kinds, a?.type || "bank")}</select></label><label class="sl-f">도입일 시작 잔액<input class="won num" name="opening_balance" inputmode="numeric" value="${won(a?.opening_balance)}" /></label><label class="sl-f">메모<input name="memo" value="${h(a?.memo || "")}" /></label><label class="sl-f sl-check"><input type="checkbox" name="active" ${a?.active === 0 ? "" : "checked"} /> 사용 중</label>`,
      save: async (m) => { await api("/accounts", "POST", { ...values(m), id: a?.id }); toast("저장했습니다."); go(); } }); },
  });
};
