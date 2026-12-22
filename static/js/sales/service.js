/* 판매관리 보증 대장 · AS 화면. 유상 AS 의 매출은 작업내역서 → 거래명세서 → [매출 확정] 한 길로만 만든다. */
"use strict";
const partsText = (list) => list.map((p) => [p.category, p.name, p.qty, p.serial_no].join(" | ")).join("\n");
const readParts = (text) => text.split(/\r?\n/).filter((l) => l.trim()).map((l) => { const c = l.split("|").map((s) => s.trim()); return c.length === 1 ? { category: "", name: c[0], qty: 1 } : { category: c[0], name: c[1], qty: num(c[2]) || 1, serial_no: c[3] || "" }; });
const warrantyTag = (a) => (a.status === "cancelled" ? tag("매출 취소") : a.status === "retired" ? tag("사용 종료") : a.days_left < 0 ? tag("보증 끝남", "bad") : a.days_left <= 30 ? tag(`${a.days_left}일 남음`, "warn") : tag("보증 중", "good"));

let assetFilter = "live", assetFind = "";
SL.tabs.assets = async (el) => {
  const { items } = await api("/assets");
  const F = { live: ["보증 중", (a) => a.status === "active" && a.days_left >= 0], soon: ["30일 이내 만료", (a) => a.status === "active" && a.days_left >= 0 && a.days_left <= 30], over: ["끝남", (a) => a.status === "active" && a.days_left < 0], all: ["전체", () => true] };
  el.innerHTML = `<div class="sl-bar"><h2>보증 대장</h2><span class="sl-seg">${Object.entries(F).map(([k, [n, f]]) => `<button type="button" data-act="filter" data-id="${k}">${n} ${items.filter(f).length}</button>`).join("")}</span>
      <input type="search" data-find placeholder="거래처 · 장비 · 시리얼 · 부품" aria-label="장비 찾기" value="${h(assetFind)}" style="width:260px" /><span class="sl-gap"></span>${btn("new", "예전 장비 등록")}</div><div class="sl-box sl-fill" data-list></div>`;
  const draw = () => {
    const q = assetFind.trim().toLowerCase();
    $$("[data-act=filter]", el).forEach((b) => b.classList.toggle("active", b.dataset.id === assetFilter));
    const list = items.filter(F[assetFilter][1]).filter((a) => !q || `${a.customer_name} ${a.name} ${a.serial_no} ${a.asset_code} ${a.location} ${a.components.map((p) => `${p.name} ${p.serial_no}`).join(" ")}`.toLowerCase().includes(q));
    $("[data-list]", el).innerHTML = table(["번호", "거래처", "장비", "시리얼", "위치 · 사용자", "납품일", "보증 끝", "상태", ">AS", ""], list.map((a) => `<tr class="${a.status === "cancelled" ? "off" : ""}"><td class="n"><button type="button" class="sl-link" data-act="edit" data-id="${a.id}">${h(a.asset_code)}</button></td><td class="n">${h(a.customer_name)}</td><td class="t" title="${h(partsText(a.components))}">${h(a.name)}</td><td class="n">${h(a.serial_no)}</td><td class="t">${h(a.location)}</td><td class="n">${a.delivered_date}</td><td class="n">${a.warranty_end}</td><td>${warrantyTag(a)}</td><td class="r">${a.tickets || ""}</td>
      <td class="r">${a.status === "cancelled" ? "" : `${btn("as", "AS 접수", a.id)} ${btn("edit", "보기", a.id)}`}</td></tr>`), items.length ? "맞는 장비가 없습니다. 다른 구분이나 [전체]에서 찾아보세요." : "등록한 장비가 없습니다. 매출을 확정할 때 등록되고, 예전에 판 장비는 [예전 장비 등록]으로 넣습니다.");
  };
  $("[data-find]", el).oninput = (e) => { assetFind = e.target.value; draw(); }; draw();
  const get = (id) => items.find((a) => a.id === Number(id));
  onAct(el, { filter: (k) => { assetFilter = k; draw(); }, new: () => openAsset(), edit: (id) => openAsset(get(id)), as: (id) => openTicket(null, get(id)) });
};
function openAsset(a, customerId = "", done) {
  const ro = a?.status === "cancelled";
  modal({
    title: a ? `장비 ${a.asset_code}` : "예전 장비 등록",
    body: `${a ? `<div><b>${h(a.customer_name)}</b> ${a.sale_no ? `<span class="sl-mut">매출 ${h(a.sale_no)}</span>` : ""}</div>` : `<div class="sl-mut">판매관리를 쓰기 전에 판 장비를 넣습니다. 매출에는 잡히지 않습니다.</div>`}
      <div class="sl-grid">${a ? "" : `<label class="w2">거래처${custField(customerId)}</label><label class="w2">대수<input type="number" name="count" min="1" max="100" value="1" /></label>`}
        <label class="w2">장비 이름<input name="name" value="${h(a?.name || "")}" /></label><label class="w2">${a ? "시리얼" : "시리얼 (여러 대는 쉼표로)"}<input name="serial_no" ${a ? "" : "data-scan"} value="${h(a?.serial_no || "")}" /></label>
        <label>납품일<input type="date" name="delivered_date" value="${a?.delivered_date || today()}" /></label><label>보증(개월)<input type="number" name="warranty_months" min="0" max="120" value="${a?.warranty_months ?? 12}" /></label><label class="w2">설치 위치 · 사용자<input name="location" value="${h(a?.location || "")}" /></label>
        <label class="w4">구성 부품 (한 줄에 하나: 구분 | 품명 | 수량 | 시리얼)<textarea name="parts" rows="6">${h(partsText(a?.components || []))}</textarea></label><label class="w4">메모<input name="memo" value="${h(a?.memo || "")}" /></label>
        ${a ? `<label class="sl-check w4"><input type="checkbox" name="retired" ${a.status === "retired" ? "checked" : ""} /> 사용 종료 (폐기 · 교체)</label>` : ""}</div>`,
    save: ro ? null : async (m) => {
      const v = values(m), rec = { ...v, components: readParts(v.parts) };
      if (a) await api(`/assets/${a.id}`, "PUT", rec);
      else { if (!custId(m)) throw new Error("거래처를 골라 주세요."); const r = await api("/assets", "POST", { ...rec, customer_id: custId(m), serials: v.serial_no.split(",").map((s) => s.trim()).filter(Boolean) }); if (done) { toast("장비를 등록했습니다."); done(r.ids[0]); return; } }
      toast("저장했습니다."); go();
    },
  });
}

let ticketFilter = "open", ticketFind = "";
SL.tabs.tickets = async (el) => {
  const { items } = await api("/tickets"), A = SL.setup.as, done = (t) => A.done.includes(t.status);
  const F = { open: ["진행 중", (t) => !done(t)], rma: ["불량교환 중", (t) => ["collected", "sent", "received"].includes(t.rma_status)], bill: ["매출 확정 전", (t) => t.statement && t.statement.total > 0 && !t.statement.sale_no], done: ["완료", done], all: ["전체", () => true] };
  el.innerHTML = `<div class="sl-bar"><h2>AS</h2><span class="sl-seg">${Object.entries(F).map(([k, [n, f]]) => `<button type="button" data-act="filter" data-id="${k}">${n} ${items.filter(f).length}</button>`).join("")}</span><input type="search" data-find placeholder="거래처 · 증상 · 번호" aria-label="AS 찾기" value="${h(ticketFind)}" /><span class="sl-gap"></span><button type="button" class="btn btn-primary btn-sm" data-act="new">AS 접수</button></div><div class="sl-box sl-fill" data-list></div>`;
  const draw = () => {
    const q = ticketFind.trim().toLowerCase(); $$("[data-act=filter]", el).forEach((b) => b.classList.toggle("active", b.dataset.id === ticketFilter));
    $("[data-list]", el).innerHTML = table(["접수일", "번호", "거래처", "장비", "증상", "방법", "비용", "상태", "불량교환", "작업내역서 · 매출", ""], items.filter(F[ticketFilter][1]).filter((t) => !q || `${t.customer_name} ${t.symptom} ${t.ticket_no} ${t.asset_name || t.device_text} ${t.asset_serial || ""}`.toLowerCase().includes(q)).map((t) => `<tr><td class="n">${t.receipt_date}${t.days ? ` <span class="${t.days > 7 ? "sl-red" : "sl-mut"}">${t.days}일째</span>` : ""}</td><td class="n"><button type="button" class="sl-link" data-act="edit" data-id="${t.id}">${h(t.ticket_no)}</button></td><td class="n">${h(t.customer_name)}</td><td class="t" style="max-width:220px">${h(t.asset_name || t.device_text)}</td><td class="t" style="max-width:300px">${h(t.symptom)}</td><td class="n">${h(A.visit[t.visit_type])}</td><td>${t.is_free ? tag("무상", "good") : tag("유상")}</td><td>${tag(A.status[t.status], done(t) ? "good" : "warn")}</td><td class="n">${t.rma_status === "none" ? "" : h(A.rma[t.rma_status])}</td>
      <td class="n">${t.report ? h(t.report.doc_no) : ""} ${t.statement ? (t.statement.sale_no ? tag(`매출 ${t.statement.sale_no}`, "good") : t.statement.total > 0 ? tag("매출 확정 전", "warn") : "") : ""}</td><td class="r">${btn("edit", "보기", t.id)}</td></tr>`), "해당하는 AS 가 없습니다.");
  };
  $("[data-find]", el).oninput = (e) => { ticketFind = e.target.value; draw(); }; draw();
  onAct(el, { filter: (k) => { ticketFilter = k; draw(); }, new: () => openTicket(), edit: (id) => openTicket(items.find((t) => t.id === Number(id))) });
};

async function openTicket(t = null, asset = null) {
  const A = SL.setup.as; let assets = (await api("/assets")).items, freeTouched = !!t;
  const cid = t?.customer_id || asset?.customer_id || "", picked = t?.asset_id || asset?.id || "";
  const m = modal({
    title: t ? `AS ${t.ticket_no}` : "AS 접수", size: "wide",
    extra: t ? `${t.report ? btn("unlink", "작업내역서 연결 풀기") : btn("report", "작업내역서 만들기") + btn("link", "있는 작업내역서 연결")}${btn("del", "삭제")}` : "",
    body: `<div class="sl-grid"><label class="w2">거래처${custField(cid)}</label><label>연락처<input name="contact" value="${h(t ? t.contact : SL.setup.customers.find((c) => c.id === cid)?.phone || "")}" /></label><label>접수일<input type="date" name="receipt_date" value="${t?.receipt_date || today()}" /></label>
        <label class="w2">장비<select name="asset_id"></select></label><label class="w2" data-dev>장비 설명 (대장에 없을 때)<input name="device_text" value="${h(t?.device_text || "")}" /></label>
        <div class="w4" data-war></div>
        <label>방법<select name="visit_type">${opts(A.visit, t?.visit_type || "shop")}</select></label><label>비용<select name="is_free"><option value="1">무상</option><option value="">유상</option></select></label><label class="w2">무상 · 유상을 보증과 다르게 정한 사유<input name="free_reason" value="${h(t?.free_reason || "")}" placeholder="예: 고객 과실, 서비스 제공" /></label>
        <label class="w4">증상 · 요청 내용<textarea name="symptom" rows="3">${h(t?.symptom || "")}</textarea></label><label class="w4">조치 내용<textarea name="action_taken" rows="3">${h(t?.action_taken || "")}</textarea></label>
        <label>진행 상태<select name="status">${opts(A.status, t?.status || "received")}</select></label><label>완료일<input type="date" name="completed_date" value="${t?.completed_date || ""}" /></label><label>담당자<input name="technician" value="${h(t?.technician || "")}" /></label><label>메모<input name="memo" value="${h(t?.memo || "")}" /></label>
        <label>컴퓨존 불량교환<select name="rma_status">${opts(A.rma, t?.rma_status || "none")}</select></label><label class="w2">교환할 부품<input name="rma_item" value="${h(t?.rma_item || "")}" /></label><label>교환 접수 · 송장 번호<input name="rma_no" value="${h(t?.rma_no || "")}" /></label></div>
      ${t?.report ? `<div class="sl-sec">작업내역서 ${h(t.report.doc_no)} <small>${won(t.report.total)}원 ${t.statement ? `· 거래명세서 ${h(t.statement.doc_no)} ${t.statement.sale_no ? `· 매출 ${h(t.statement.sale_no)}` : t.statement.total > 0 ? "· 매출 탭에서 [매출 확정]을 해야 미수금에 들어갑니다" : ""}` : ""}</small></div>` : ""}
      ${t?.log.length ? `<div class="sl-log">${t.log.map((l) => h(logText(l))).join("<br>")}</div>` : ""}`,
    onOpen: (x) => {
      const sel = $("[name=asset_id]", x), free = $("[name=is_free]", x);
      const fill = (cur) => { const id = custId(x); sel.innerHTML = `<option value="">${id ? "대장에 없는 장비" : "거래처를 먼저 고르세요"}</option>` + assets.filter((a) => a.customer_id === id && (a.status !== "cancelled" || a.id === cur)).map((a) => `<option value="${a.id}"${a.id === cur ? " selected" : ""}>${h(`${a.name}${a.serial_no ? ` (${a.serial_no})` : ""} · ${a.delivered_date}${a.location ? ` · ${a.location}` : ""}`)}</option>`).join("") + (id ? `<option value="new">+ 예전 장비를 대장에 등록</option>` : ""); };
      const sync = () => {
        const a = assets.find((y) => y.id === Number(sel.value)), day = $("[name=receipt_date]", x).value, inside = !!a && a.status === "active" && a.delivered_date <= day && day <= a.warranty_end;
        if (!freeTouched) free.value = inside ? "1" : "";
        $("[data-dev]", x).classList.toggle("hidden", !!a);
        $("[data-war]", x).innerHTML = a ? `${inside ? tag("무상 보증 기간", "good") : tag("보증 기간 아님", "bad")} ${a.delivered_date} ~ ${a.warranty_end} <span class="sl-mut">${h(a.components.map((p) => p.name).join(" / "))}</span>` : `<span class="sl-mut">대장에 없는 장비는 유상으로 제안합니다.</span>`;
      };
      if (t) free.value = t.is_free ? "1" : "";
      fill(picked); sync();
      x.addEventListener("cust", () => { fill(""); const c = SL.setup.customers.find((y) => y.id === custId(x)), box = $("[name=contact]", x); if (!box.value) box.value = c?.phone || ""; sync(); });
      free.onchange = () => { freeTouched = true; }; $("[name=receipt_date]", x).onchange = sync;
      sel.onchange = () => { if (sel.value === "new") { sel.value = ""; openAsset(null, custId(x), async (id) => { assets = (await api("/assets")).items; fill(id); sync(); }); } sync(); };
    },
    save: async (x) => { if (!custId(x)) throw new Error("거래처를 골라 주세요."); const v = values(x); await api("/tickets", "POST", { ...v, is_free: v.is_free === "1", id: t?.id, customer_id: custId(x) }); toast(t ? "저장했습니다." : "접수했습니다."); go(); },
  });
  const again = () => { m.close(); go(); };
  onAct(m, {
    del: async () => { if (!confirm(`${t.ticket_no} 접수를 지울까요? 되돌릴 수 없습니다.`)) return; await api(`/tickets/${t.id}`, "DELETE"); toast("지웠습니다."); again(); },
    unlink: async () => { if (!confirm("작업내역서와의 연결만 풉니다. 작업내역서와 거래명세서는 그대로 남습니다.")) return; await api(`/tickets/${t.id}/report`, "POST", { report_id: "" }); again(); },
    link: async () => {
      const { items } = await api(`/reports-for?customer_id=${encodeURIComponent(t.customer_id)}`);
      if (!items.length) { alert("이 거래처 이름으로 저장한 작업내역서가 없습니다."); return; }
      modal({ title: "작업내역서 연결", saveText: "연결", body: `<label class="sl-f">작업내역서<select name="report_id">${items.map((r) => `<option value="${h(r.id)}">${h(`${r.date} ${r.doc_no} · ${r.device || r.symptoms} · ${won(r.total)}원`)}</option>`).join("")}</select></label>`, save: async (x) => { await api(`/tickets/${t.id}/report`, "POST", values(x)); toast("연결했습니다."); again(); } });
    },
    report: () => {
      const row = (d = "") => `<tr><td><input data-k="description" value="${h(d)}" aria-label="작업 내용" /></td><td style="width:200px"><input data-k="parts" aria-label="부품" /></td><td style="width:120px"><input data-k="cost" class="won num" inputmode="numeric" ${t.is_free ? "disabled" : ""} aria-label="비용" /></td></tr>`;
      const w = modal({ title: "작업내역서 만들기", saveText: "만들기", body: `<div class="sl-mut">저장된 접수 내용으로 만듭니다. 방금 고친 것이 있으면 먼저 저장해 주세요. ${t.is_free ? "무상이라 비용은 0원입니다." : "비용을 적으면 거래명세서도 같이 만들어져 매출 탭의 확정 대기에 나옵니다."} 서명은 메인 창의 작업내역서에서 받습니다.</div>
        <table class="sl-table sl-items"><thead><tr><th>작업 내용</th><th>부품 · 자재</th><th>비용 (부가세 포함)</th></tr></thead><tbody>${row(t.action_taken.split("\n")[0])}${row()}${row()}</tbody></table>${btn("add", "줄 더하기")}`,
        save: async (x) => { const tasks = $$("tbody tr", x).map((r) => Object.fromEntries($$("[data-k]", r).map((i) => [i.dataset.k, i.value.trim()]))); const r = await api(`/tickets/${t.id}/report`, "POST", { tasks }); toast(`작업내역서 ${r.report_no}${r.statement_no ? ` · 거래명세서 ${r.statement_no}` : ""} 을(를) 만들었습니다.`); again(); } });
      onAct(w, { add: () => $("tbody", w).insertAdjacentHTML("beforeend", row()) });
    },
  });
}
