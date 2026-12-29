/* 스테이지 — 와인스테인 주봉 앱 (데이터: data/summary.json, data/t/<티커>.json) */
"use strict";

/* ---------- 공통 ---------- */
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = v => (v === null || v === undefined || v === "" || isNaN(+v)) ? null : +v;
const fmt = (v, d = 2) => { const n = num(v); if (n === null) return "–"; return n >= 1000 ? n.toLocaleString("en-US", { maximumFractionDigits: d }) : (+n.toFixed(d)).toString(); };
const pct = (v, d = 1) => { const n = num(v); return n === null ? "–" : (n > 0 ? "+" : "") + n.toFixed(d) + "%"; };
const sgn = (v, d = 1) => { const n = num(v); return n === null ? "–" : `<span class="${n > 0 ? "pos" : n < 0 ? "neg" : ""}">${pct(n, d)}</span>`; };
const stageKey = n => [1, 2, 3, 4].includes(+n) ? +n : 0;
const pill = (n, label) => { const k = stageKey(n); return `<span class="pill st${k}">${esc(label || (k ? k + "단계" : "미확인"))}</span>`; };
const band = s => s == null ? "var(--s0)" : s >= 80 ? "var(--s2)" : s >= 65 ? "#5f8a2c" : s >= 50 ? "var(--s3)" : "var(--s4)";
const today = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
const uid = () => Math.random().toString(36).slice(2, 10);
function go(h) { if (location.hash === h) route(); else location.hash = h; }
function toast(msg) { const t = $("#toast"); t.textContent = msg; t.hidden = false; clearTimeout(toast.h); toast.h = setTimeout(() => t.hidden = true, 2200); }

function ring(score, size = 44) {
  const s = num(score), r = 40, C = 2 * Math.PI * r, arc = C * .75, val = s == null ? 0 : Math.max(0, Math.min(100, s)) / 100 * arc;
  return `<svg width="${size}" height="${size}" viewBox="0 0 100 100" role="img" aria-label="점수 ${s ?? "없음"}">
    <circle cx="50" cy="50" r="${r}" fill="none" stroke="var(--sunk)" stroke-width="11" stroke-linecap="round" stroke-dasharray="${arc} ${C}" transform="rotate(135 50 50)"/>
    <circle cx="50" cy="50" r="${r}" fill="none" stroke="${band(s)}" stroke-width="11" stroke-linecap="round" stroke-dasharray="${val} ${C}" transform="rotate(135 50 50)"/>
    <text x="50" y="${s == null ? 57 : 61}" text-anchor="middle" font-family="ui-monospace,Menlo,monospace" font-weight="800" font-size="${s == null ? 22 : 34}" fill="var(--fg)">${s == null ? "–" : s}</text></svg>`;
}
function grade9(label, g) {
  const lit = g == null ? 0 : 10 - g, c = g == null ? "var(--s0)" : g <= 3 ? "var(--s2)" : g <= 6 ? "var(--s3)" : "var(--s4)";
  return `<div class="brow"><span>${label}</span><div class="seg9">${Array.from({ length: 9 }, (_, i) => `<i style="${i < lit ? "background:" + c : ""}"></i>`).join("")}</div><span class="v"><b style="color:${c}">${g ?? "–"}</b>등급</span></div>`;
}

/* ---------- 저장 (이 기기에만) ---------- */
const STORE_KEY = "stage_app_v1";
const store = (() => {
  let d = { settings: { account: 10000000, riskPct: 1, maxPos: 6 }, holdings: [], trades: [], baskets: [], watch: [], fills: [] };
  try { const raw = localStorage.getItem(STORE_KEY); if (raw) d = Object.assign(d, JSON.parse(raw)); } catch (e) { }
  return {
    get: () => d,
    save() { try { localStorage.setItem(STORE_KEY, JSON.stringify(d)); return true; } catch (e) { toast("저장하지 못했습니다. 백업을 받아 두세요."); return false; } },
    replace(n) { d = Object.assign({ settings: {}, holdings: [], trades: [], baskets: [], watch: [], fills: [] }, n); this.save(); }
  };
})();

/* ---------- 데이터 ---------- */
let SUM = null;
const tcache = {};
async function loadSummary() {
  const r = await fetch("data/summary.json?t=" + Date.now(), { cache: "no-store" });
  if (!r.ok) throw new Error("summary");
  SUM = await r.json();
  const u = new Date(SUM.updated);
  $("#updated").innerHTML = `${u.toLocaleString("ko-KR", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })} 갱신<br>${SUM.weekComplete ? "이번 주봉 확정" : "주중 · 주봉 미확정"}`;
}
function fileOf(t) { const it = SUM?.index.find(x => x.t === t); return it ? it.f : t.replace(/[^A-Za-z0-9._-]/g, "_"); }
async function loadT(t) {
  if (tcache[t]) return tcache[t];
  const r = await fetch(`data/t/${encodeURIComponent(fileOf(t))}.json?u=${encodeURIComponent(SUM?.updated || "")}`);
  if (!r.ok) throw new Error("no data");
  return tcache[t] = await r.json();
}
const isKRW = t => /\.(KS|KQ)$/.test(t);
const fxRate = () => (SUM && SUM.fx) || 1400;
const toKRW = (v, t) => isKRW(t) ? v : v * fxRate();
const W = { d: 0, o: 1, h: 2, l: 3, c: 4, v: 5, ma: 6, rs: 7 };

/* ---------- 손절선 계산 (초기 → 본전 → 추적) ---------- */
function weekIndex(w, date) { // date가 들어 있는 주봉 인덱스
  let k = -1;
  for (let i = 0; i < w.length; i++) { if (w[i][W.d] <= date) k = i; else break; }
  return k;
}
function trailStop(w, h) {
  /* 백테스트에서 가장 나았던 규칙: 초기 손절(돌파 -5%, 풀백 = 3주 저점·30주선 아래)만 두고 4단계가 될 때까지 보유 */
  const buy = +h.buyPrice, s0 = +h.initStop;
  let broke = null;
  const k = weekIndex(w, h.buyDate);
  if (k < 0) return { stop: s0, phase: "초기 손절", broke, held: 0, risk: buy - s0 };
  for (let j = k + 1; j < w.length; j++) if (w[j][W.l] <= s0) { broke = w[j][W.d]; break; }
  return { stop: s0, phase: "초기 손절 · 4단계까지 보유", broke, held: w.length - 1 - k, risk: buy - s0 };
}
function holdStatus(td, h) {
  const w = td.w, last = w[w.length - 1], close = last[W.c];
  const tr = trailStop(w, h);
  const dist = (close - tr.stop) / close * 100;
  let st = { t: "정상", c: "st2" };
  if (tr.broke) st = { t: "손절 이탈", c: "st4" };
  else if (td.stage === 4) st = { t: "4단계 · 매도", c: "st4" };
  else if (dist < 3) st = { t: "손절 근접", c: "st3" };
  else if (td.stage === 3) st = { t: "3단계 경고", c: "st3" };
  const ref = tr.broke ? tr.stop : close;     // 손절을 깼으면 손절가에 판 것으로 계산
  const pl = (ref / h.buyPrice - 1) * 100, R = tr.risk > 0 ? (ref - h.buyPrice) / tr.risk : null;
  return { ...tr, close, dist, st, pl, R };
}

/* ---------- 규칙 점검 (매수 기록 시) ---------- */
/* 시가총액: 원화(조·억)로, 환율 없으면 달러 */
function mcTxt(mc) {
  if (!mc) return "";
  const fx = SUM && SUM.fx;
  if (!fx) return mc >= 1e9 ? `$${(mc / 1e9).toFixed(mc >= 1e11 ? 0 : 1)}B` : `$${Math.round(mc / 1e6)}M`;
  const k = mc * fx;
  return k >= 1e12 ? `${(k / 1e12).toFixed(k >= 1e13 ? 0 : 1)}조` : `${Math.round(k / 1e8).toLocaleString()}억`;
}
function capTag(cap, mc) {
  const c = cap && cap !== "기타" ? `<b class="capt">${esc(cap)}</b> ` : "";
  const m = mcTxt(mc);
  return c + (m ? `<span class="muted">시총 ${m}</span> · ` : "");
}
/* 업종 ETF 화면: 그 업종에 속한 종목 (점수 순) */
let secCapAll = false;
function secMembers(t) {
  const sec = (SUM.sectors || []).find(x => x.etf === t);
  if (!sec || !sec.mem || !sec.mem.length) return "";
  const rows = sec.mem.filter(m => secCapAll || m[4] !== "소형");
  const nSmall = sec.mem.filter(m => m[4] === "소형").length;
  return `<section class="card" id="secmem"><div class="row between"><h2>${esc(sec.name)} 종목 ${rows.length}</h2>
    ${nSmall ? `<button class="btn sm" id="secsmall">${secCapAll ? "소형주 숨기기" : `소형주 ${nSmall}개 보기`}</button>` : ""}</div>
    <p class="note">점수 순 · 업종 ${sec.stage}단계${sec.stage === 2 ? " (좋음)" : sec.stage >= 3 ? " (조심)" : ""}</p>
    <div class="list">${rows.map(([tk, sc, st, sg, cap, ext, nm, mc]) => `<a class="item" href="#stock/${encodeURIComponent(tk)}">${pill(st)}
      <span style="min-width:0"><span class="t">${esc(tk)}</span> ${sg ? `<span class="pill st2">${esc(sg)}</span>` : ""}
      <div class="n">${capTag(cap, mc)}${esc(nm)} · 이격 ${ext ?? "–"}%</div></span>
      <span class="r"><b>${sc}</b><span class="muted" style="font-size:11px">점</span></span></a>`).join("")}</div></section>`;
}
/* 점수가 낮은 항목의 이유 (점수 구성 아래 한 줄) */
function lowWhy(td) {
  const bd = td.breakdown || {}, out = [], ext = td.ext;
  if (bd.stock != null && bd.stock <= 3) out.push(td.stage !== 2 && td.stage !== 1 ? `진입 위치 ${bd.stock}: ${td.stage}단계라 매수 자리 아님` : num(ext) !== null && ext > 15 ? `진입 위치 ${bd.stock}: 30주선보다 ${Math.round(ext)}% 위라 너무 올라 있음 (돌파 직후나 30주선 근처가 아님)` : `진입 위치 ${bd.stock}: 돌파·풀백 자리가 아님`);
  if (bd.risk != null && bd.risk <= 2) out.push(`손절폭 ${bd.risk}: 지금 사면 손절선(${fmt(td.stop)})까지 ${td.close && td.stop ? Math.round((1 - td.stop / td.close) * 100) : "?"}%나 떨어져야 해서 위험이 큼`);
  if (bd.sector != null && bd.sector <= 3) out.push(`업종 ${bd.sector}: 업종 ETF가 ${td.sectorStage ?? "?"}단계`);
  if (bd.volume != null && bd.volume <= 5) out.push(`거래량 ${bd.volume}: 오르는 주보다 내리는 주 거래량이 많음`);
  if (bd.rs != null && bd.rs <= 3) out.push(`RS ${bd.rs}: 시장보다 약함`);
  return out;
}
/* 백테스트로 성과가 갈린 셋업 표시 (screener.setup_tags): [이름, 1=좋음/-1=주의, 근거] */
const tagPills = tags => (tags || []).map(([n, g, why]) => `<span class="pill ${g > 0 ? "st2" : "st4"}" title="${esc(why)}">${g > 0 ? "★ " : "⚠ "}${esc(n)}</span>`).join(" ");
/* 매수 점수 기준: 백테스트(2006~)에서 80점 이상만 산 경우가 70점보다 앞·뒤 기간 모두 나았음 */
const BUY_SCORE = 80;
/* 이미 돌파한 종목: 돌파선 +3%까지 되돌림을 지정가로 삼 (bkBuy = 지정가 상한, 그 아래면 바로 매수 가능) */
const isRt = td => /^돌파선 되돌림|^돌파함 · 되돌림/.test(td?.bkStatus || "");
/* 지금 신호의 매수가·손절 (풀백이면 현재가와 풀백 손절, 되돌림이면 지정가, 아니면 돌파 매수가와 돌파 손절) */
function entryStop(td) {
  const usePb = td.signal === "풀백" && td.pbStop;
  const entry = usePb ? td.close : isRt(td) ? Math.min(td.close, td.bkBuy) : (td.bkBuy && td.close < td.bkBuy ? td.bkBuy : td.close);
  return { entry, stop: usePb ? td.pbStop : (td.bkStop || td.stop) };
}
function ruleCheck(td) {
  const v = [];
  if (SUM && SUM.worst === 4) v.push("시장 4단계");
  if (td.score == null || td.score < BUY_SCORE) v.push(`점수 ${BUY_SCORE} 미만`);
  if (td.stage !== 2) v.push("2단계 아님");
  if ([3, 4].includes(td.sectorStage)) v.push("업종 " + td.sectorStage + "단계");
  if (num(td.ext) !== null && td.ext >= 20) v.push("과열(이격 20%+)");
  if (td.cap === "소형" && td.signal === "돌파" && !(td.brkVr >= 2)) v.push("소형주 돌파 거래량 2배 미만");
  /* 백테스트는 손절폭 20% 넘는 자리는 사지 않았음 */
  const st_ = td.signal === "풀백" ? td.pbStop : td.signal === "돌파" ? td.bkStop : null;
  const en_ = td.signal === "돌파" && td.bkBuy && td.close < td.bkBuy && !isRt(td) ? td.bkBuy : isRt(td) ? Math.min(td.close, td.bkBuy) : td.close;
  if (num(st_) !== null && en_ > 0 && (1 - st_ / en_) * 100 > 20) v.push(`손절폭 ${Math.round((1 - st_ / en_) * 100)}% (20% 초과 · 매수 부적합)`);
  return v;
}

/* ---------- 차트 (SVG) ---------- */
/* 보이는 구간: n주, end = 마지막 주 다음 인덱스 (null = 최신까지). 확대·이동은 이 값만 바꾸고 다시 그림 */
const CHART_MIN = 12;
function chartWin(td, view) {
  const total = td.w.length, n = Math.max(Math.min(CHART_MIN, total), Math.min(total, Math.round(view.n)));
  const end = Math.max(n, Math.min(total, view.end == null ? total : Math.round(view.end)));
  return { n, end, start: end - n, total };
}
function drawChart(box, td, view) {
  const cw = chartWin(td, view);
  const w = td.w.slice(cw.start, cw.end), n = w.length;
  const plain = !!td.plain;           /* 환율처럼 거래량·RS가 없는 차트: 가격과 30주선만 */
  const W_ = Math.max(300, box.clientWidth), H = plain ? 260 : 300, RH = plain ? 0 : 86, pr = 48, pt = 8;
  const plotW = W_ - pr - 2, priceH = H - 24, volH = plain ? 0 : 54;
  let lo = Infinity, hi = -Infinity, vmax = 0, rlo = 0, rhi = 0;
  for (const r of w) { lo = Math.min(lo, r[W.l], r[W.ma] ?? Infinity); hi = Math.max(hi, r[W.h], r[W.ma] ?? -Infinity); vmax = Math.max(vmax, r[W.v]); if (r[W.rs] != null) { rlo = Math.min(rlo, r[W.rs]); rhi = Math.max(rhi, r[W.rs]); } }
  const padv = (hi - lo) * .06; lo -= padv; hi += padv;
  const x = i => 2 + (i + .5) * plotW / n, bw = Math.max(1, plotW / n * .62);
  const y = v => pt + (hi - v) / (hi - lo) * (priceH - pt - volH * .35);
  const vy = v => priceH - v / (vmax || 1) * volH;
  const rr = Math.max(Math.abs(rlo), Math.abs(rhi), 5) * 1.1;
  const ry = v => H + 10 + (rr - v) / (2 * rr) * (RH - 12);
  let s = `<svg viewBox="0 0 ${W_} ${H + RH + 14}" height="${H + RH + 14}" role="img" aria-label="${esc(td.t)} 주봉 차트">`;
  // 격자 + 가격 눈금
  for (let g = 0; g <= 4; g++) {
    const v = lo + (hi - lo) * (g + .5) / 5, yy = y(v);
    if (yy < pt || yy > priceH - volH * .35) continue;
    s += `<line x1="2" x2="${plotW + 2}" y1="${yy}" y2="${yy}" stroke="var(--line)" stroke-width="1"/><text x="${W_ - 4}" y="${yy + 4}" text-anchor="end" font-size="10" fill="var(--muted)" font-family="ui-monospace,Menlo,monospace">${fmt(v, v < 10 ? 2 : 1)}</text>`;
  }
  // 연·월 눈금
  let lastY = "";
  w.forEach((r, i) => { const yy = r[W.d].slice(0, 4), m = r[W.d].slice(5, 7); const key = n > 70 ? yy : yy + m; if (key !== lastY && i > 0 && (n > 70 ? true : ["01", "04", "07", "10"].includes(m))) { s += `<line x1="${x(i)}" x2="${x(i)}" y1="${pt}" y2="${priceH}" stroke="var(--line)" stroke-dasharray="2 3"/><text x="${x(i) + 3}" y="${priceH + 14}" font-size="10" fill="var(--muted)">${n > 70 ? yy : yy.slice(2) + "." + m}</text>`; } lastY = key; });
  // 거래량
  if (!plain) w.forEach((r, i) => { s += `<rect x="${x(i) - bw / 2}" y="${vy(r[W.v])}" width="${bw}" height="${priceH - vy(r[W.v])}" fill="var(--vol)"/>`; });
  // 캔들
  w.forEach((r, i) => {
    const up = r[W.c] >= r[W.o], col = up ? "var(--up)" : "var(--dn)";
    const yo = y(r[W.o]), yc = y(r[W.c]);
    s += `<line x1="${x(i)}" x2="${x(i)}" y1="${y(r[W.h])}" y2="${y(r[W.l])}" stroke="${col}" stroke-width="1"/>`;
    s += `<rect x="${x(i) - bw / 2}" y="${Math.min(yo, yc)}" width="${bw}" height="${Math.max(1, Math.abs(yc - yo))}" fill="${up ? "var(--surface)" : col}" stroke="${col}" stroke-width="1"/>`;
  });
  // 30주선
  const mp = w.map((r, i) => r[W.ma] == null ? null : `${x(i).toFixed(1)},${y(r[W.ma]).toFixed(1)}`).filter(Boolean).join(" ");
  if (mp) s += `<polyline points="${mp}" fill="none" stroke="var(--ma)" stroke-width="2.2"/>`;
  // 기준선(매수 스톱·손절)
  const pb = td.signal === "풀백" && td.pbStop;     /* 매수 계획 칸과 같은 값: 풀백이면 풀백 손절, 아니면 돌파 매수가·돌파 손절 */
  const lines = [[pb ? null : (td.bkBuy || td.buyStop), "var(--s2)", isRt(td) ? "되돌림 지정가" : "매수"], [pb ? td.pbStop : (td.bkStop || td.stop), "var(--s4)", "손절"]];
  for (const [v, c, lab] of lines) {
    if (num(v) === null || v < lo || v > hi) continue;
    s += `<line x1="2" x2="${plotW + 2}" y1="${y(v)}" y2="${y(v)}" stroke="${c}" stroke-dasharray="5 4" stroke-width="1.2"/><text x="6" y="${y(v) - 3}" font-size="10" font-weight="700" fill="${c}">${lab} ${fmt(v)}</text>`;
  }
  // 마지막 가격
  const lc = w[n - 1][W.c];
  s += `<rect x="${plotW + 4}" y="${y(lc) - 8}" width="${pr - 4}" height="16" rx="3" fill="var(--fg)"/><text x="${W_ - 4}" y="${y(lc) + 4}" text-anchor="end" font-size="10" font-weight="700" fill="var(--bg)" font-family="ui-monospace,Menlo,monospace">${fmt(lc, lc < 10 ? 2 : 1)}</text>`;
  // RS
  if (!plain) s += `<text x="4" y="${H + 8}" font-size="10" fill="var(--muted)">맨스필드 RS</text><line x1="2" x2="${plotW + 2}" y1="${ry(0)}" y2="${ry(0)}" stroke="var(--muted)" stroke-width="1"/>`;
  const rp = plain ? [] : w.map((r, i) => r[W.rs] == null ? null : [x(i), ry(r[W.rs]), r[W.rs]]).filter(Boolean);
  if (rp.length) {
    const base = ry(0);
    s += `<path d="M${rp[0][0]},${base} ${rp.map(p => `L${p[0].toFixed(1)},${Math.min(p[1], base).toFixed(1)}`).join(" ")} L${rp[rp.length - 1][0]},${base}Z" fill="var(--s2)" opacity=".18"/>`;
    s += `<path d="M${rp[0][0]},${base} ${rp.map(p => `L${p[0].toFixed(1)},${Math.max(p[1], base).toFixed(1)}`).join(" ")} L${rp[rp.length - 1][0]},${base}Z" fill="var(--s4)" opacity=".18"/>`;
    s += `<polyline points="${rp.map(p => p[0].toFixed(1) + "," + p[1].toFixed(1)).join(" ")}" fill="none" stroke="var(--fg)" stroke-width="1.4"/>`;
    s += `<text x="${W_ - 4}" y="${rp[rp.length - 1][1] + 4}" text-anchor="end" font-size="10" font-family="ui-monospace,Menlo,monospace" fill="var(--fg)">${fmt(rp[rp.length - 1][2], 1)}</text>`;
  }
  s += `<line id="xh" x1="0" x2="0" y1="${pt}" y2="${H + RH}" stroke="var(--fg)" stroke-width="1" opacity="0"/></svg>`;
  box.innerHTML = s;
  const info = box.parentElement.querySelector(".chartinfo");
  const show = i => {
    const r = w[i]; if (!r) return;
    $("#xh", box).setAttribute("x1", x(i)); $("#xh", box).setAttribute("x2", x(i)); $("#xh", box).setAttribute("opacity", ".35");
    const ch = i > 0 ? (r[W.c] / w[i - 1][W.c] - 1) * 100 : null;
    info.innerHTML = `<span>${r[W.d]}</span><span>종가 <b>${fmt(r[W.c])}</b> ${ch === null ? "" : sgn(ch)}</span><span>30주선 <b>${fmt(r[W.ma])}</b></span>` +
      (plain ? "" : `<span>RS <b>${fmt(r[W.rs], 1)}</b></span><span>거래량 <b>${(r[W.v] / 1e6).toFixed(1)}M</b></span>`);
  };
  box._geo = { W_, plotW, n, show };
  show(n - 1);
}
/* 확대·이동: 두 손가락 벌리기/오므리기(+옆으로 끌면 이동), 마우스 휠, 버튼. 한 손가락은 지금처럼 그 주 값 보기 */
function bindChartZoom(box, td, view, redraw) {
  const pts = new Map();
  let pinch = null, raf = 0;
  const frac = clientX => { const b = box.getBoundingClientRect(), g = box._geo; return Math.max(0, Math.min(1, ((clientX - b.left) * g.W_ / b.width - 2) / g.plotW)); };
  const schedule = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; redraw(); }); };
  const setWin = (n, anchorIdx, anchorFrac) => {
    const total = td.w.length;
    n = Math.max(Math.min(CHART_MIN, total), Math.min(total, n));
    let end = anchorIdx - anchorFrac * n + n;
    end = Math.max(n, Math.min(total, end));
    view.n = n; view.end = end >= total - 0.5 ? null : end;
  };
  const pick = e => { const g = box._geo; if (g) g.show(Math.max(0, Math.min(g.n - 1, Math.floor(frac(e.clientX) * g.n)))); };
  box.addEventListener("pointerdown", e => {
    pts.set(e.pointerId, e.clientX);
    if (pts.size === 2) {
      const [a, b] = [...pts.values()], cw = chartWin(td, view), mid = (a + b) / 2;
      pinch = { d0: Math.max(20, Math.abs(a - b)), n0: cw.n, anchor: cw.start + frac(mid) * cw.n };
    } else pick(e);
  });
  box.addEventListener("pointermove", e => {
    if (!pts.has(e.pointerId)) { if (e.pointerType === "mouse") pick(e); return; }
    pts.set(e.pointerId, e.clientX);
    if (pinch && pts.size === 2) {
      const [a, b] = [...pts.values()];
      setWin(pinch.n0 * pinch.d0 / Math.max(20, Math.abs(a - b)), pinch.anchor, frac((a + b) / 2));
      schedule();
    } else if (!pinch) pick(e);
  });
  const up = e => { pts.delete(e.pointerId); if (pts.size < 2) pinch = null; };
  box.addEventListener("pointerup", up); box.addEventListener("pointercancel", up); box.addEventListener("pointerleave", e => { if (e.pointerType === "mouse") up(e); });
  box.addEventListener("wheel", e => {
    e.preventDefault();
    const cw = chartWin(td, view), f = frac(e.clientX);
    if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) setWin(cw.n, cw.start + f * cw.n + e.deltaX / 40, f);      // 가로 스크롤 = 이동
    else setWin(cw.n * (e.deltaY > 0 ? 1.15 : 1 / 1.15), cw.start + f * cw.n, f);
    schedule();
  }, { passive: false });
}
function chartStep(td, view, act) {
  const cw = chartWin(td, view), total = td.w.length;
  if (act === "in" || act === "out") { const n = Math.round(cw.n * (act === "in" ? 0.67 : 1.5)); view.n = Math.max(Math.min(CHART_MIN, total), Math.min(total, n)); if (view.end != null) view.end = Math.min(total, Math.max(view.n, cw.end)); }
  else if (act === "left" || act === "right") { const step = Math.max(1, Math.round(cw.n / 3)), end = cw.end + (act === "left" ? -step : step); view.end = end >= total ? null : Math.max(cw.n, end); }
  else if (act === "now") view.end = null;
}

/* ---------- 화면: 홈 ---------- */
/* 시장 위험 신호 (참고): 30주선 위 종목 비율, 신고가-신저가, 업종 단계 분포. 매매 규칙에는 쓰지 않음 */
/* 공포 바구니: 시장 3·4단계 + 업종 ETF 30주선 -20% 아래 (백테스트 2006~: 시장 3·4단계일 때만 통함) */
function fearBuyCard() {
  const w = SUM?.worst;
  if (w !== 3 && w !== 4) return "";
  const c = (SUM.sectors || []).filter(s => s.ext != null && s.ext <= -20).sort((a, b) => a.ext - b.ext);
  return `<section class="card"><div class="row between"><h3>공포 바구니 (업종 ETF)</h3><span class="tag">${c.length ? `후보 ${c.length}개` : "후보 없음"}</span></div>
    ${c.length ? `<div class="list">${c.map(s => `<a class="item" href="#stock/${encodeURIComponent(s.etf)}">${pill(s.stage)}<span style="min-width:0"><b>${esc(s.name)}</b> <span class="mono muted" style="font-size:12px">${esc(s.etf)}</span></span><span class="r"><span class="muted" style="font-size:11px">30주선</span><b class="neg">${pct(s.ext)}</b></span></a>`).join("")}</div>`
      : `<p class="note">시장이 ${w}단계예요. 30주선보다 20% 넘게 빠진 업종 ETF가 생기면 여기에 떠요.</p>`}
    <p class="note">규칙(시험용): 시장 3·4단계 + 업종 ETF 주봉 종가가 30주선 -20% 아래 → 계좌의 5~10% 안에서 지금·4주 뒤·8주 뒤 3번 나눠 사고 손절 없이 1년 보유. 같은 ETF는 반년에 한 번. 백테스트(2006~, 업종 ETF 55개): 1년 뒤 중앙값 +25%, 76% 이익 · 그 사이 평균 -27% 더 빠짐 · 2008·2020·2022에 몰림. 시장 1·2단계에서 한 업종만 빠진 건 손해(중앙값 -4.5%)라 안 사요.</p></section>`;
}
function breadthCard(b) {
  if (!b) return "";
  const h = (b.hist || []).filter(x => x != null), W = 300, H = 90;
  const y = x => H - 4 - x / 100 * (H - 8), dx = h.length > 1 ? W / (h.length - 1) : 0;
  const path = h.map((x, i) => `${i ? "L" : "M"}${(i * dx).toFixed(1)},${y(x).toFixed(1)}`).join("");
  const svg = h.length > 1 ? `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="width:100%;height:90px" aria-label="30주선 위 종목 비율 52주">
    <line x1="0" x2="${W}" y1="${y(40)}" y2="${y(40)}" stroke="var(--s4)" stroke-dasharray="4 4" stroke-width="1"/>
    <line x1="0" x2="${W}" y1="${y(60)}" y2="${y(60)}" stroke="var(--s2)" stroke-dasharray="4 4" stroke-width="1"/>
    <path d="${path}" fill="none" stroke="var(--fg)" stroke-width="1.6"/></svg>` : "";
  const tone = b.warn && b.warn.length ? "warn" : "ok";
  return `<section class="card"><div class="row between"><h3>시장 위험 신호</h3><span class="tag ${tone === "ok" ? "good" : ""}">${tone === "ok" ? "특이 신호 없음" : `경고 ${b.warn.length}개`}</span></div>
    <div class="kv"><div><span>30주선 위 종목</span><b>${b.pa ?? "–"}%</b><small>10주 평균 ${b.pa10 ?? "–"}%</small></div>
      <div><span>신고가−신저가</span><b>${b.nhnl4 == null ? "–" : (b.nhnl4 > 0 ? "+" : "") + b.nhnl4}%</b><small>4주 평균</small></div>
      <div><span>업종 2단계/4단계</span><b>${b.sec2}/${b.sec4}</b><small>전체 ${b.secN}개</small></div></div>
    ${svg}<p class="note">30주선 위 종목 비율 52주 (점선: 위 60%, 아래 40%)</p>
    ${(b.warn || []).map(w => `<div class="warn">${esc(w)}</div>`).join("")}
    <p class="note">와인스타인이 시장을 볼 때 쓴 '시장 폭' 지표예요. 참고용이며 매매 규칙에는 쓰지 않아요. 백테스트에서 이 지표로 QQQ를 미리 사고팔면 지금 규칙(지수 4단계면 매도)보다 일관되게 낫지 않았어요. 여러 경고가 함께 뜨면 새 매수를 조심스럽게 보세요.</p></section>`;
}
/* 지수 30주선 반등 실패 매도 신호 (build_site.index_exit) */
const exitOn = () => Object.values(SUM?.exitSig || {}).some(x => x && x.out);
function exitWarn() {
  const E = Object.entries(SUM?.exitSig || {}).filter(([, x]) => x && x.out);
  if (!E.length) return "";
  return `<div class="warn">${E.map(([t, x]) => `${esc(t)} 30주선 반등 실패 · 매도 신호${x.since ? ` (${esc(x.since)}부터)` : ""}`).join(" · ")}<br>
    <span style="font-weight:500">30주선이 평평한데 아래에서 30주선까지 반등했다가 밀렸어요. QQQ(남는 돈)는 팔고, 주봉 종가가 30주선 위로 돌아오면 다시 사요. 백테스트(QQQ): 4단계까지 기다릴 때보다 최대낙폭 -46% → -30%.</span></div>`;
}
/* 공포 지표 (VIX · 하이일드 스프레드) — 참고용 */
function fearRow(F) {
  if (!F || F.vix == null) return "";
  const cls = { "낮음": "st2", "보통": "st1", "높음": "st3", "극단": "st4" }[F.vixLvl] || "st1";
  const hy = F.cr != null ? `<div class="row between"><span>신용 시장 <span class="muted" style="font-size:11px">하이일드÷국채 ETF</span></span><span class="row"><span class="mono muted" style="font-size:12px">13주 ${F.crChg13 > 0 ? "+" : ""}${fmt(F.crChg13, 1)}%</span>${F.crWarn ? `<span class="pill st4">경고</span>` : `<span class="pill st2">정상</span>`}</span></div>` : "";
  return `<div class="row between"><span>공포 지수 VIX</span><span class="row"><span class="pill ${cls}">${esc(F.vixLvl)}</span><span class="mono">${fmt(F.vix, 1)}</span><span class="mono muted" style="font-size:12px">52주 최고 ${fmt(F.vixHi52, 1)}</span></span></div>${hy}
    <p class="note">VIX 15 미만 낮음 · 15~25 보통 · 25~35 높음 · 35 이상 극단. 신용 시장은 하이일드 채권(HYG)이 국채(IEF)보다 26주 평균 대비 3% 넘게 약하면 경고 — 회사채 위험이 커진다는 뜻. 참고용이에요 — 와인스테인 규칙과 섞었을 때 나은지는 백테스트로 확인 중.</p>`;
}
async function viewHome(v) {
  const mk = SUM.market, worst = SUM.worst;
  const mrow = Object.entries(mk).filter(([, m]) => m).map(([t, m]) => `<div class="row between"><span>${esc(m.name)}</span><span class="row">${pill(m.stage, m.label)}<span class="mono muted" style="font-size:12px">30주선 ${pct(m.ext)}</span></span></div>`).join("");
  const top = SUM.candidates.filter(c => c.signal && c.cap !== "소형").sort((a, b) => b.score - a.score).slice(0, 5);
  const secs = SUM.sectors;
  v.innerHTML = `
  <button class="card item" id="fomoBtn" style="text-align:left;width:100%;font:inherit;color:inherit;cursor:pointer"><span class="pill st3">FOMO</span><span style="min-width:0"><b>사고 싶은 종목이 있나요?</b><div class="n">티커를 넣으면 규칙 통과 여부와 추천 수량을 바로 보여줘요</div></span><span class="r">›</span></button>
  <a class="card item" href="#check" style="text-decoration:none"><span class="pill st2">점검</span><span style="min-width:0"><b>주간 점검표</b><div class="n">보유 종목 손절선 거리 · 월요일 시가 매수 대상 · 보유 경고</div></span><span class="r">›</span></a>
  <a class="card item" href="#baskets" style="text-decoration:none"><span class="pill st1">바구니</span><span style="min-width:0"><b>바구니 (나만의 ETF)</b><div class="n">${(() => { const g = (SUM.baskets || []).filter(bStrong); return g.length ? `★ 2단계 초기 + RS 플러스: ${g.slice(0, 3).map(b => esc(b.name)).join(" · ")}${g.length > 3 ? ` 외 ${g.length - 3}` : ""}` : "같은 비중 지수의 단계·30주선·상대강도, 바구니 안 종목 순위"; })()}</div></span><span class="r">›</span></a>
  <a class="card item" href="#guide" style="text-decoration:none"><span class="pill st1">정리</span><span style="min-width:0"><b>원칙·백테스트 정리</b><div class="n">4단계, 매수·매도 원칙, 백테스트로 확인한 것</div></span><span class="r">›</span></a>
  <section class="card"><h3>시장</h3>${mrow}${fxRow()}
    ${worst === 4 ? `<div class="warn">시장 4단계: 와인스테인 원칙상 신규 매수 보류</div>` : worst === 3 ? `<div class="warn">시장 3단계: 매수 규모 축소, 손절 좁히기</div>` : ""}
    ${exitWarn()}
    ${fearRow(SUM.fear)}
  </section>
  ${fearBuyCard()}
  ${breadthCard(SUM.breadth)}
  <section class="card" id="alerts" hidden></section>
  <section class="card"><div class="row between"><h2>지금 볼 후보</h2><a class="btn sm" href="#cands">전체</a></div>
    ${top.length ? `<div class="list">${top.map((c, i) => candItem(c, i + 1)).join("")}</div>` : `<p class="note">이번 주 돌파·풀백 신호가 없습니다.</p>`}
  </section>
  <section class="card"><h2>업종 단계</h2><p class="note">업종이 종목만큼 중요합니다. 2단계 업종의 선두 종목부터 보세요.</p>
    <div class="list" id="seclist">${secs.map((s, i) => `<a class="item"${i >= 10 ? " hidden" : ""} href="#stock/${encodeURIComponent(s.etf)}">
      ${pill(s.stage)}<span style="min-width:0"><b>${esc(s.name)}</b> <span class="mono muted" style="font-size:12px">${esc(s.etf)}</span>
      <div class="n">${s.top.length ? "선두: " + s.top.map(m => `${esc(m.t)} ${m.sc}`).join(" · ") : esc(s.label)}</div></span>
      <span class="r"><span class="muted" style="font-size:11px">RS</span><b class="${(s.rs ?? 0) >= 0 ? "pos" : "neg"}">${fmt(s.rs, 1)}</b></span></a>`).join("")}</div>
    ${secs.length > 10 ? `<button class="btn sm" id="moresec">업종 ${secs.length - 10}개 더 보기</button>` : ""}
  </section>`;
  $("#fomoBtn", v).onclick = () => fomoSheet();
  const ms = $("#moresec", v); if (ms) ms.onclick = () => { v.querySelectorAll("#seclist [hidden]").forEach(e => e.hidden = false); ms.remove(); };
  renderAlerts();
}
async function renderAlerts() {
  const H = store.get().holdings; const el = $("#alerts"); if (!el || !H.length) return;
  const out = [];
  for (const h of H) { try { const td = await loadT(h.t); const st = holdStatus(td, h); if (st.st.t !== "정상") out.push(`<a class="item" href="#hold"><span class="pill ${st.st.c}">${esc(st.st.t)}</span><span><b class="mono">${esc(h.t)}</b> <span class="muted" style="font-size:12px">손절 ${fmt(st.stop)} · 현재 ${fmt(st.close)}</span></span><span></span></a>`); } catch (e) { } }
  if (!document.body.contains(el)) return;
  el.hidden = false;
  const HW = await holdWarnings();
  if (!document.body.contains(el)) return;
  el.innerHTML = `<h2>보유 종목 점검</h2>${out.length ? `<div class="list">${out.join("")}</div>` : `<div class="ok">보유 ${H.length}종목 모두 정상</div>`}
    ${HW.out.map(x => `<a class="warn" href="#check" style="display:block;text-decoration:none">${esc(x)}</a>`).join("")}`;
}
function planLines(c) {
  const out = [];
  if (c.bkBuy && isRt(c)) out.push(`<span>돌파선 되돌림 매수 <b>${fmt(c.bkBuy)}</b> 이하 · 손절 <b>${fmt(c.bkStop)}</b>${c.bkStatus.startsWith("돌파선") ? " <span class='tag good'>지금</span>" : ""}</span>`);
  else if (c.bkBuy) out.push(`<span>돌파 매수 <b>${fmt(c.bkBuy)}</b>~${fmt(c.bkMax)} · 손절 <b>${fmt(c.bkStop)}</b>${c.bkStatus === "추격 한도 넘음" ? " <span class='tag'>추격 금지</span>" : ""}</span>`);
  if (c.pbZone) out.push(`<span>풀백 매수 <b>${fmt(c.pbZone[0])}~${fmt(c.pbZone[1])}</b> · 손절 <b>${fmt(c.pbStop)}</b>${c.pbNow ? " <span class='tag good'>지금</span>" : ""}</span>`);
  return out.join("");
}
function candItem(c, rank) {
  return `<a class="item" href="#stock/${encodeURIComponent(c.t)}">
    <span class="row" style="gap:6px;flex-wrap:nowrap">${rank ? `<span class="rank">${rank}</span>` : ""}${ring(c.score, 42)}</span>
    <span style="min-width:0"><span class="t">${esc(c.t)}</span> ${c.signal ? `<span class="pill st2">${esc(c.kind || c.signal)}</span>` : ""}${c.mvOk ? ` <span class="pill st2" title="미너비니 트렌드 템플릿 충족">미너비니</span>` : ""}${c.tags?.length ? " " + tagPills(c.tags) : ""}<div class="n">${capTag(c.cap, c.mc)}${esc(c.n)}${c.s ? " · " + esc(c.s) : ""}</div></span>
    <span class="r"><b>${fmt(c.close)}</b><span class="muted" style="font-size:11px">${pct(c.ext)} 이격</span></span>
    <span class="sub" style="display:grid;gap:2px">${planLines(c)}<span>거래량 <b>${c.volGrade}</b> · RS <b>${c.rsGrade}</b>등급${c.brkVr ? ` · 돌파 주 거래량 <b>${fmt(c.brkVr, 1)}배</b>` : ""}</span></span></a>`;
}

/* ---------- 화면: 후보 ---------- */
let candTab = "1→2 돌파", capTab = "대·중형";
function viewCands(v) {
  const buyTab = `매수 ${BUY_SCORE}+`;
  const tabs = [buyTab, "1→2 돌파", "돌파", "풀백", "베이스 대기", "65점+"];
  const inTab = (c, t) => t === buyTab ? !!c.signal && c.score >= BUY_SCORE : t === "65점+" ? c.score >= 65 : t === "1→2 돌파" ? c.kind === "1→2 돌파" : c.signal === t;
  /* 소형주(러셀2000)는 백테스트 성적이 나빠 기본 목록에서 빼고, '소형(참고)'·'내 종목'에서만 보여줌 */
  const capOk = c => capTab === "대·중형" ? c.cap !== "소형" : capTab === "소형(참고)" ? c.cap === "소형" : capTab === "내 종목" ? c.mine : c.cap === capTab;
  const list = SUM.candidates.filter(c => capOk(c) && inTab(c, candTab)).sort((a, b) => b.score - a.score);
  const desc = { "1→2 돌파": "1단계 기저(15주+)에서 막 2단계로 넘어가는 돌파 · 와인스테인의 최우선 매수 자리 (+10점)", "돌파": "최근 3주 안에 26주 고점을 거래량과 함께 종가 돌파", "풀백": "2단계 중 30주선 풀백(-3~+5%) 또는 돌파선 되돌림(±3%)", "베이스 대기": "1단계 베이스 상단 5% 이내, RS 개선 중", "65점+": "신호와 관계없이 주봉 점수 65점 이상", [buyTab]: `돌파·풀백 신호 + 점수 ${BUY_SCORE}점 이상 · 백테스트 매수 기준` }[candTab];
  v.innerHTML = `<h1>후보</h1>
    <div class="seg" role="group">${tabs.map(t => `<button data-ct="${t}" aria-pressed="${t === candTab}">${t} ${SUM.candidates.filter(c => capOk(c) && inTab(c, t)).length}</button>`).join("")}</div>
    <div class="seg" role="group">${["대·중형", "대형", "중형", "소형(참고)", "내 종목"].map(t => `<button data-cap="${t}" aria-pressed="${t === capTab}">${t}</button>`).join("")}</div>
    ${capTab === "소형(참고)" ? `<div class="warn">소형주는 백테스트에서 승률 6%·평균 손실로 성적이 나빴어요. 참고만 하고, 산다면 돌파 주 거래량이 평균 2배 이상일 때만 · 손절은 ATR×2(수량은 자동으로 줄어요).</div>` : ""}
    <p class="note">${desc} · 점수 순${SUM.worst === 4 ? " · <b style='color:var(--s4)'>시장 4단계라 신규 매수 보류</b>" : ""}</p>
    ${list.length ? `<div class="list">${list.map(c => candItem(c)).join("")}</div>` : `<div class="empty">해당 종목이 없습니다.</div>`}`;
  v.querySelectorAll("[data-ct]").forEach(b => b.onclick = () => { candTab = b.dataset.ct; viewCands(v); });
  v.querySelectorAll("[data-cap]").forEach(b => b.onclick = () => { capTab = b.dataset.cap; viewCands(v); });
}

/* ---------- 화면: 종목 ---------- */
let chartWeeks = 104;
function searchBox(val = "") {
  return `<div class="search"><input id="q" type="search" placeholder="티커 또는 이름 (예: NVDA)" autocomplete="off" autocapitalize="characters" value="${esc(val)}" aria-label="종목 검색"></div><div class="sugg list" id="sugg"></div>`;
}
function bindSearch(v) {
  const q = $("#q", v), sg = $("#sugg", v);
  const run = () => {
    const s = q.value.trim().toUpperCase(); if (!s) { sg.innerHTML = ""; return; }
    const rank = x => { const t = x.t.toUpperCase(); return t === s ? 0 : t.startsWith(s) ? 1 : (x.n || "").toUpperCase().includes(s) ? 2 : 9; };   // 티커가 정확히 같은 종목을 맨 앞에 (예: NET이 'Internet' 이름들에 밀리지 않게)
    const hits = SUM.index.map(x => [rank(x), x]).filter(([r]) => r < 9).sort((a, b) => a[0] - b[0]).slice(0, 12).map(([, x]) => x);
    sg.innerHTML = hits.map(x => `<a class="item" href="#stock/${encodeURIComponent(x.t)}">${pill(x.st)}<span style="min-width:0"><span class="t">${esc(x.t)}</span><div class="n">${capTag(x.cap, x.mc)}${esc(x.n)}</div></span><span class="r"><b>${fmt(x.c)}</b>${sgn(x.w1)}</span></a>`).join("") || `<p class="note">찾는 종목이 없습니다. 목록에 없는 종목은 저장소의 my_tickers.txt에 추가하세요.</p>`;
  };
  q.oninput = run;
  q.onkeydown = e => { if (e.key === "Enter") { const a = $("a", sg); if (a) location.hash = a.getAttribute("href"); } };
}
async function viewStock(v, t) {
  if (!t) {
    v.innerHTML = `<h1>종목</h1>${searchBox()}<p class="note">S&P500·나스닥100 전 종목과 업종 ETF를 찾을 수 있어요.</p>`;
    bindSearch(v); $("#q", v).focus(); return;
  }
  v.innerHTML = `${searchBox()}<div class="empty">${esc(t)} 불러오는 중…</div>`;
  bindSearch(v);
  let td;
  try { td = await loadT(t); } catch (e) { v.querySelector(".empty").textContent = `${t} 데이터가 없습니다.`; return; }
  const w = td.w, last = w[w.length - 1], prev = w[w.length - 2];
  const s = store.get().settings;
  /* 추천 수량: 지금 신호의 매수가·손절 기준 (풀백이면 현재가와 풀백 손절, 아니면 돌파 매수가와 돌파 손절) */
  const { entry, stop: stopFor } = entryStop(td);
  const risk = num(stopFor) ? entry - stopFor : null;
  const acct = isKRW(t) ? s.account : s.account / fxRate();   // 계좌(원)를 종목 통화로
  const qtyRisk = risk > 0 ? Math.floor(acct * s.riskPct / 100 / risk) : null;
  const qtyCap = entry > 0 ? Math.floor(acct * 0.25 / entry) : null;      // 한 종목 최대 계좌 25%
  const capped = qtyRisk != null && qtyCap != null && qtyRisk > qtyCap;
  const qty = capped ? qtyCap : qtyRisk;
  const qtyAmt = qty ? Math.round(toKRW(qty * entry, t)) : null;
  const viol = td.score != null ? ruleCheck(td) : [];
  const bd = td.breakdown, parts = [["market", "시장", 10], ["sector", "업종", 20], ["stock", "진입 위치", 25], ["volume", "거래량", 25], ["rs", "RS", 10], ["risk", "손절폭", 10]];
  const held = store.get().holdings.find(h => h.t === t);
  v.innerHTML = `${searchBox()}
  <section class="card">
    <div class="row between" style="align-items:flex-start;flex-wrap:nowrap">
      <div style="min-width:0"><h1 class="mono">${esc(td.t)}</h1><div class="muted" style="font-size:13px">${esc(td.name)}${td.sector ? " · " + esc(td.sector) : ""}${td.mc ? " · 시총 " + mcTxt(td.mc) : ""}</div>
        <div class="row" style="margin-top:6px">${pill(td.stage, td.label)}${td.signal ? `<span class="pill st2">${esc(td.kind || td.signal)}</span>` : ""}${tagPills(td.tags)}</div></div>
      ${td.score != null ? ring(td.score, 76) : ""}
    </div>
    <div class="row"><b class="mono" style="font-size:22px">${fmt(last[W.c])}</b>${sgn(prev ? (last[W.c] / prev[W.c] - 1) * 100 : null)}<span class="muted" style="font-size:12px">주간 · ${last[W.d]} 주</span></div>
    <div class="seg" role="group">${[[52, "1년"], [104, "2년"], [156, "3년"]].map(([n, l]) => `<button data-wk="${n}" aria-pressed="${n === chartWeeks}">${l}</button>`).join("")}</div>
    <div class="row zoombar" role="group" aria-label="차트 확대·이동"><button class="btn sm" data-z="left" aria-label="과거로">◀</button><button class="btn sm" data-z="out" aria-label="축소">－</button><button class="btn sm" data-z="in" aria-label="확대">＋</button><button class="btn sm" data-z="right" aria-label="최근 쪽으로">▶</button><button class="btn sm" data-z="now">최근</button></div>
    <div><div class="chartinfo"></div><div class="chartbox" id="chart"></div></div>
    <p class="note"><span style="color:var(--ma)">━</span> 30주선 · 회색 막대 거래량 · 차트를 누르거나 끌면 그 주 값이 위에 나와요 · 두 손가락으로 벌리면 확대, 옆으로 끌면 이동 (PC는 마우스 휠)</p>
  </section>
  ${(() => { const bs = basketsOf(td.t), wt = watchList().find(x => x.t === td.t);
    return `<section class="card"><div class="row between"><h3>바구니 · 관심</h3><button class="btn sm" id="watchBtn">${wt ? "관심 고치기" : "관심 추가"}</button></div>
      ${bs.length ? `<div class="row" style="gap:6px">${bs.map(b => `<a class="pill st1" style="text-decoration:none" href="${b.href}">${esc(b.name)}</a>`).join("")}</div>` : `<p class="note">이 종목이 들어 있는 바구니가 없어요. <a href="#baskets">바구니</a>에서 직접 만들 수 있어요.</p>`}
      ${wt ? `<p class="note">관심 종목 · 돌파선 ${fmt(wt.line ?? lineOf(td))}${wt.note ? " · " + esc(wt.note) : ""} → 금요일 종가가 이 위면 주간 점검표에 매수 대상으로 떠요.</p>` : ""}
      <div id="conf"></div></section>`; })()}
  <div id="infoc"></div>
  ${secMembers(t)}
  ${td.score != null ? `<section class="card"><h3>매수 계획</h3>
    <div class="kv">
      <div><span>${isRt(td) ? "되돌림 지정가" : "돌파 매수가"}</span><b style="color:var(--s2)">${td.bkBuy ? fmt(td.bkBuy) : "–"}</b><small>${td.bkStatus ? esc(td.bkStatus) : ""}</small></div>
      <div><span>${isRt(td) ? "돌파선" : "추격 한도"}</span><b>${isRt(td) ? fmt(td.bkLine) : td.bkMax ? fmt(td.bkMax) : "–"}</b><small>${isRt(td) ? "이미 돌파함 · 새 돌파가를 잡지 않음" : "이 위면 사지 않기"}</small></div>
      <div><span>돌파 손절 (${td.small ? "ATR×2" : "-5%"})</span><b style="color:var(--s4)">${td.bkStop ? fmt(td.bkStop) : "–"}</b></div>
      <div><span>풀백 매수 구간</span><b style="color:var(--s2)">${td.pbZone ? fmt(td.pbZone[0]) + "~<wbr>" + fmt(td.pbZone[1]) : "–"}</b><small>${td.pbNow ? "지금 구간 안" : "30주선~+5%"}</small></div>
      <div><span>풀백 손절</span><b style="color:var(--s4)">${td.pbStop ? fmt(td.pbStop) : "–"}</b><small>${td.small ? "ATR×2까지 넓힘" : td.pbNow ? "3주 저점·30주선 아래" : "30주선 -2%"}</small></div>
      ${td.mhBuy ? `<div><span>잔고점 돌파가</span><b style="color:var(--s2)">${fmt(td.mhBuy)}</b><small>손절 ${fmt(td.mhStop)} · 전고점 ${fmt(td.mhMajor)} 앞에서 꺾이면 매도</small></div>` : ""}
      ${td.rtZone ? `<div><span>돌파 지점 되돌림</span><b style="color:var(--s2)">${fmt(td.rtZone[0])}~<wbr>${fmt(td.rtZone[1])}</b></div>` : ""}
      <div><span>30주선 이격</span><b style="${td.ext >= 20 ? "color:var(--s4)" : ""}">${pct(td.ext)}</b></div>
      <div><span>추천 수량 (${s.riskPct}% 위험)</span><b>${qty ? qty.toLocaleString() + "주" : "–"}</b><small>${qtyAmt ? "약 " + (qtyAmt / 10000).toFixed(0) + "만원" : ""}</small></div>
    </div>
    ${td.small ? `<div class="warn">소형주: 백테스트에서 성적이 나빴던 그룹이에요. 돌파는 그 주 거래량이 평균 2배 이상일 때만${td.brkVr ? ` (지금 ${fmt(td.brkVr, 1)}배)` : ""}, 손절은 주간 평균 변동폭(${fmt(td.atr)})×2로 넓히고 수량을 줄였어요.</div>` : ""}
    ${isRt(td) ? `<p class="note"><b>이미 돌파한 종목</b>이라 새 고점으로 돌파 매수가를 다시 잡지 않아요. 돌파선 ${fmt(td.bkLine)} +3% (${fmt(td.bkBuy)}) 이하에서 <b>지정가</b>로 사고, 손절은 ${fmt(td.bkStop)} (돌파 매수와 같은 자리). 백테스트: 돌파 뒤 13주 안 93%가 이 구간까지 되돌아왔고, 체결된 것은 평균 2.44R로 돌파 매수와 같았어요.</p>` : ""}
    <p class="note">주문 요령 (백테스트 근거): 돌파 매수는 <b>스톱 지정가</b>로 · 지정가는 돌파 매수가 +2%${td.bkBuy ? ` (${fmt(td.bkBuy * 1.02)})` : ""}까지만 → 갭으로 그 위에서 시작하면 체결 안 됨 (갭 위 매수 0.96R vs 보통 1.93R). 손절은 금요일 종가가 손절가 아래면 매도 + 손절가 -3%${td.bkStop ? ` (${fmt(td.bkStop * 0.97)})` : ""}에 비상 자동 매도.</p>
    <p class="note">추천 수량: ${isKRW(t) ? "" : "환율 " + fmt(fxRate(), 0) + "원 기준, "}손절 시 계좌 ${Math.round(s.account / 10000).toLocaleString()}만원의 ${s.riskPct}%만 잃는 수량${capped ? " · 손절폭이 좁아 계좌의 25%로 줄였어요" : ""}</p>
    ${td.mvN != null ? `<p class="note">미너비니 트렌드 템플릿 <b style="color:${td.mvOk ? "var(--s2)" : "var(--muted)"}">${td.mvOk ? "충족" : "미충족"} (${td.mvN}/6)</b> · 30·40주선 위, 30주선 > 40주선, 40주선 상승, 52주 저점 +30% 이상, 52주 고점 -25% 이내. 참고용이에요 (백테스트: 충족 종목만 샀을 때 한 번은 연 +2%p, 다시 돌리면 차이 없음).</p>` : ""}
    ${viol.length ? `<div class="warn">규칙 점검: ${viol.map(esc).join(" · ")}</div>` : `<div class="ok">와인스테인 기본 조건 통과</div>`}
    <div class="btns">${held ? `<a class="btn" href="#hold">보유 중 · 손절 관리 보기</a>` : `<button class="btn primary" id="buyBtn">매수 기록</button>`}</div>
  </section>
  <section class="card"><h3>점수 구성</h3>
    <div class="bars">${parts.map(([k, l, m]) => { const val = bd?.[k], wd = val == null ? 0 : Math.min(1, val / m) * 100, c = wd >= 75 ? "var(--s2)" : wd >= 50 ? "#5f8a2c" : wd >= 25 ? "var(--s3)" : "var(--s4)"; return `<div class="brow"><span>${l}</span><div class="track"><div class="fill" style="width:${wd}%;background:${c}"></div></div><span class="v"><b>${val ?? "–"}</b>/${m}</span></div>`; }).join("")}
    ${lowWhy(td).length ? `<p class="note">낮은 항목: ${lowWhy(td).map(esc).join(" · ")}</p>` : ""}
    ${td.tags?.length ? `<p class="note">백테스트로 본 셋업 (점수와 별개 · 2006~ 신호 통계): ${td.tags.map(([n, g, why]) => `<b style="color:var(${g > 0 ? "--s2" : "--s4"})">${g > 0 ? "★" : "⚠"} ${esc(n)}</b> ${esc(why)}`).join(" · ")}</p>` : ""}
    ${grade9("거래량", td.volGrade)}${grade9("RS", td.rsGrade)}</div>
    ${td.caps?.length ? `<p class="note">가감점·상한: ${td.caps.map(esc).join(", ")}</p>` : ""}
    <p class="note">자동 계산 점수입니다. 사기 전에 프로젝트에 차트를 보내 최종 확인하세요.</p>
  </section>` : `<section class="card"><p class="note">업종 ETF·지수는 단계만 표시합니다. 30주선 이격 ${pct(td.ext)}</p></section>`}`;
  bindSearch(v);
  const box = $("#chart", v);
  const view = { n: chartWeeks, end: null };
  const draw = () => { drawChart(box, td, view); v.querySelectorAll("[data-wk]").forEach(x => x.setAttribute("aria-pressed", view.end == null && Math.round(view.n) === +x.dataset.wk)); };
  draw();
  bindChartZoom(box, td, view, draw);
  v.querySelectorAll("[data-z]").forEach(b => b.onclick = () => { chartStep(td, view, b.dataset.z); draw(); });
  const ssb = $("#secsmall", v); if (ssb) ssb.onclick = () => { secCapAll = !secCapAll; route(); };
  v.querySelectorAll("[data-wk]").forEach(b => b.onclick = () => { chartWeeks = +b.dataset.wk; view.n = chartWeeks; view.end = null; draw(); });
  window.onresize = () => { if (document.body.contains(box)) draw(); };
  const bb = $("#buyBtn", v); if (bb) bb.onclick = () => buySheet(td, qty, viol);
  $("#watchBtn", v).onclick = () => watchSheet(td.t, lineOf(td));
  loadExtra().then(() => { const el = $("#infoc", v); if (el && document.body.contains(el)) el.outerHTML = infoCard(td.t); });
  if (!held && td.score != null && !INDEX_T.has(td.t)) portfolioMix().then(M => { const c = buyConflicts(td.t, td.sector, M), el = $("#conf", v); if (el && c.length && document.body.contains(el)) el.innerHTML = `<div class="warn">보유 규칙: ${c.map(esc).join(" · ")}</div>`; });
}

/* ---------- 시트(입력창) ---------- */
function openSheet(html, bind) {
  const sh = $("#sheet"); sh.innerHTML = `<div class="panel" role="dialog" aria-modal="true">${html}</div>`; sh.hidden = false;
  sh.onclick = e => { if (e.target === sh) closeSheet(); };
  bind(sh);
  const f = $("input", sh); if (f) setTimeout(() => f.focus(), 50);
}
function closeSheet() { const sh = $("#sheet"); sh.hidden = true; sh.innerHTML = ""; }
function buySheet(td, qty, viol, edit) {
  const defStop = td.signal === "돌파" ? (td.small && td.bkStop ? Math.min(td.bkStop, td.close - 2 * td.atr) : td.close * 0.95) : td.signal === "풀백" && td.pbStop ? td.pbStop : td.stop;
  const h = edit || { buyDate: today(), buyPrice: td.close, initStop: +(+defStop).toFixed(2), shares: qty || "" };
  openSheet(`<h2>${edit ? "보유 수정" : "매수 기록"} · <span class="mono">${esc(td.t)}</span></h2>
    ${viol?.length && !edit ? `<div class="warn">${td.score != null && td.score >= 60 && td.score < BUY_SCORE ? `<b>회색지대 (${Math.round(td.score)}점)</b> · ` : ""}규칙 점검: ${viol.map(esc).join(" · ")}<br>관심 종목에 두고 ${BUY_SCORE}점이 되면 사세요. 그래도 기록하면 일지에 '규칙 위반'으로 따로 집계돼요.</div>` : ""}
    <form class="form" id="bf">
      <div class="grid2"><label>매수일<input id="f_date" type="date" required value="${esc(h.buyDate)}"></label>
      <label>매수가<input id="f_price" type="number" step="any" inputmode="decimal" required value="${esc(h.buyPrice)}"></label></div>
      <div class="grid2"><label>초기 손절가<input id="f_stop" type="number" step="any" inputmode="decimal" required value="${esc(fmt(h.initStop).replace(/,/g, ""))}"></label>
      <label>수량<input id="f_sh" type="number" step="any" inputmode="decimal" required value="${esc(h.shares)}"></label></div>
      <label>메모<input id="f_note" type="text" maxlength="80" value="${esc(h.note || "")}" placeholder="예: 돌파 매수 절반"></label>
      <div class="note" id="f_risk"></div>
      ${viol?.length && !edit ? `<label class="note" style="display:flex;gap:8px;align-items:center"><input id="f_ack" type="checkbox"> 규칙 밖 매수인 걸 알고 기록해요</label>` : ""}
      <p class="note" id="f_err" style="color:var(--s4)"></p>
      <div class="btns"><button class="btn primary" type="submit">${edit ? "저장" : "보유에 추가"}</button><button class="btn" type="button" id="f_cancel">취소</button></div>
    </form>`, sh => {
    $("#f_cancel", sh).onclick = closeSheet;
    const st = store.get().settings;
    const riskInfo = () => {   // 손절까지 갔을 때 계좌 손실 (원·%)와 1% 규칙 수량
      const price = +$("#f_price", sh).value, stop = +$("#f_stop", sh).value, n = +$("#f_sh", sh).value;
      if (!(price > stop) || !(st.account > 0)) { $("#f_risk", sh).textContent = ""; return; }
      const loss = toKRW((price - stop) * (n || 0), td.t), lp = loss / st.account * 100, q = orderQty(td.t, price, stop, st);
      $("#f_risk", sh).innerHTML = `손절가까지 가면 <b class="${lp > st.riskPct ? "neg" : ""}">-${Math.round(loss).toLocaleString()}원 (계좌의 ${lp.toFixed(1)}%)</b>`
        + `${lp > st.riskPct ? ` · <b class="neg">${st.riskPct}% 규칙 초과</b>` : ""}<br>${st.riskPct}% 규칙 수량: ${q ?? "–"}주`;
    };
    ["#f_price", "#f_stop", "#f_sh"].forEach(k => $(k, sh).oninput = riskInfo);
    riskInfo();
    $("#bf", sh).onsubmit = e => {
      e.preventDefault();
      const ack = $("#f_ack", sh);
      if (ack && !ack.checked) { $("#f_err", sh).textContent = "규칙 밖 매수예요. 정말 기록하려면 체크하세요."; return; }
      const price = +$("#f_price", sh).value, stop = +$("#f_stop", sh).value, sh_ = +$("#f_sh", sh).value;
      if (!(stop < price)) { $("#f_err", sh).textContent = "손절가는 매수가보다 낮아야 해요."; return; }
      if (!(sh_ > 0)) { $("#f_err", sh).textContent = "수량을 입력하세요."; return; }
      const d = store.get();
      const rec = { id: edit?.id || uid(), t: td.t, buyDate: $("#f_date", sh).value, buyPrice: price, initStop: stop, shares: sh_, note: $("#f_note", sh).value.trim(), violations: edit ? edit.violations : (viol || []), scoreAtBuy: edit ? edit.scoreAtBuy : td.score,
        recQty: edit ? edit.recQty : orderQty(td.t, price, stop, st) };
      if (edit) d.holdings = d.holdings.map(x => x.id === edit.id ? rec : x); else d.holdings.push(rec);
      store.save(); closeSheet(); toast(edit ? "저장했어요" : "보유에 추가했어요"); go("#hold");
    };
  });
}
function sellSheet(h, close) {
  openSheet(`<h2>매도 기록 · <span class="mono">${esc(h.t)}</span></h2>
    <form class="form" id="sf">
      <div class="grid2"><label>매도일<input id="s_date" type="date" required value="${today()}"></label>
      <label>매도가<input id="s_price" type="number" step="any" inputmode="decimal" required value="${esc(fmt(close).replace(/,/g, ""))}"></label></div>
      <label>수량 (일부 매도 가능)<input id="s_sh" type="number" step="any" inputmode="decimal" required value="${esc(h.shares)}"></label>
      <label>이유<select id="s_why"><option>손절</option><option>추적 손절</option><option>4단계 진입</option><option>일부 차익</option><option>규칙 외 매도</option></select></label>
      <p class="note" id="s_err" style="color:var(--s4)"></p>
      <div class="btns"><button class="btn primary" type="submit">일지로 옮기기</button><button class="btn" type="button" id="s_cancel">취소</button></div>
    </form>`, sh => {
    $("#s_cancel", sh).onclick = closeSheet;
    $("#sf", sh).onsubmit = e => {
      e.preventDefault();
      const n = +$("#s_sh", sh).value; if (!(n > 0 && n <= h.shares)) { $("#s_err", sh).textContent = `수량은 0보다 크고 ${h.shares} 이하로 입력하세요.`; return; }
      const d = store.get();
      d.trades.push({ ...h, id: uid(), shares: n, sellDate: $("#s_date", sh).value, sellPrice: +$("#s_price", sh).value, reason: $("#s_why", sh).value });
      if (n >= h.shares) d.holdings = d.holdings.filter(x => x.id !== h.id); else d.holdings = d.holdings.map(x => x.id === h.id ? { ...x, shares: +(x.shares - n).toFixed(6) } : x);
      store.save(); closeSheet(); toast("일지에 기록했어요"); route();
    };
  });
}
function confirmSheet(msg, onYes) {
  openSheet(`<h2>${esc(msg)}</h2><div class="btns"><button class="btn danger" id="c_yes">삭제</button><button class="btn" id="c_no">취소</button></div>`, sh => {
    $("#c_no", sh).onclick = closeSheet; $("#c_yes", sh).onclick = () => { onYes(); closeSheet(); };
  });
}

/* ---------- 화면: 보유 ---------- */
async function viewHold(v) {
  const d = store.get(), H = d.holdings;
  v.innerHTML = `<div class="row between"><h1>보유</h1><a class="btn sm" href="#settings">설정·백업</a></div>
    <p class="note">백테스트에서 가장 나았던 규칙을 써요: 초기 손절(돌파 매수 -5%, 풀백 매수 = 3주 저점·30주선 아래)만 지키고, 그 뒤엔 종목이 4단계가 될 때까지 보유해요. 4단계가 되면 '4단계 · 매도'로 표시돼요.</p>
    <section class="card"><h3>종목 바로 추가</h3>
      <form class="form" id="qa">
        <div class="grid2"><label>티커<input id="qa_t" required autocapitalize="characters" placeholder="예: NVDA" style="text-transform:uppercase"></label>
        <label>매수가<input id="qa_p" type="number" step="any" inputmode="decimal" required></label></div>
        <div class="grid2"><label>수량<input id="qa_n" type="number" step="any" inputmode="decimal" required></label>
        <label>매수일<input id="qa_d" type="date" value="${today()}" required></label></div>
        <p class="note" id="qa_err" style="color:var(--s4)"></p>
        <button class="btn primary" type="submit">추가하고 평가</button>
      </form><p class="note">손절가는 그 종목의 지금 신호로 자동으로 정해져요(돌파 -5%, 풀백 = 3주 저점·30주선 아래, 그 외 매수가 -5%). 카드의 '수정'에서 바꿀 수 있어요.</p></section>
    <section class="card" id="pf"${H.length ? "" : " hidden"}><h3>포트폴리오 평가</h3><div class="muted">계산 중…</div></section>
    <section class="card" id="hw"><h2>보유 경고</h2><div class="muted">계산 중…</div></section>
    <div class="list" id="hl">${H.length ? H.map(h => `<div class="card" data-id="${h.id}"><div class="muted">${esc(h.t)} 계산 중…</div></div>`).join("") : `<div class="empty">보유 종목이 없습니다.<br>종목 화면에서 '매수 기록'을 누르면 여기서 손절선을 관리해요.</div>`}</div>`;
  for (const h of H) {
    const el = v.querySelector(`[data-id="${h.id}"]`);
    try {
      const td = await loadT(h.t), st = holdStatus(td, h);
      if (!document.body.contains(el)) return;
      el.innerHTML = `<div class="row between"><a href="#stock/${encodeURIComponent(h.t)}" class="row" style="text-decoration:none"><b class="mono" style="font-size:17px">${esc(h.t)}</b>${pill(td.stage, td.label)}</a><span class="pill ${st.st.c}">${esc(st.st.t)}</span></div>
        <div class="kv kv4">
          <div><span>현재가</span><b>${fmt(st.close)}</b><small>매수 대비 ${pct((st.close / h.buyPrice - 1) * 100)}</small></div>
          <div><span>${st.broke ? "깬 손절선" : "지금 손절선"}</span><b style="color:var(--s4)">${fmt(st.stop)}</b><small>${esc(st.phase)}</small></div>
          <div><span>${st.broke ? "손절가 매도 시" : "손절까지"}</span><b>${st.broke ? sgn(st.pl) : pct(-st.dist)}</b><small>${st.broke ? "" : "현재가 기준"}</small></div>
          <div><span>손익(R)</span><b class="${st.R >= 0 ? "pos" : "neg"}">${st.R == null ? "–" : st.R.toFixed(2) + "R"}</b><small>${st.held}주 보유</small></div>
        </div>
        ${st.broke ? `<div class="warn">${st.broke} 주에 손절선 ${fmt(st.stop)}을 깼어요. 팔았다면 매도 기록을 남기세요.</div>` : ""}
        <p class="note">매수 ${esc(h.buyDate)} · ${fmt(h.buyPrice)} × ${h.shares} · 초기 손절 ${fmt(h.initStop)}${h.note ? " · " + esc(h.note) : ""}</p>
        <div class="btns"><button class="btn sm primary" data-sell>매도 기록</button><button class="btn sm" data-edit>수정</button><button class="btn sm danger" data-del>삭제</button></div>`;
      $("[data-sell]", el).onclick = () => sellSheet(h, st.close);
      $("[data-edit]", el).onclick = () => buySheet(td, null, null, h);
      $("[data-del]", el).onclick = () => confirmSheet(`${h.t} 보유 기록을 삭제할까요?`, () => { const d2 = store.get(); d2.holdings = d2.holdings.filter(x => x.id !== h.id); store.save(); route(); });
    } catch (e) { el.innerHTML = `<b class="mono">${esc(h.t)}</b><p class="note">이 종목 데이터가 없습니다. 저장소의 my_tickers.txt에 추가하면 다음 갱신부터 계산돼요.</p>`; }
  }
  bindQuickAdd(v);
  holdWarnings().then(x => { const el = $("#hw", v); if (el && document.body.contains(el)) el.innerHTML = warnCard(x) + `<div class="btns"><a class="btn sm" href="#check">주간 점검표</a></div>`; });
  if (H.length) renderPortfolio(v, H, d.settings);
}

function bindQuickAdd(v) {
  const f = $("#qa", v); if (!f) return;
  f.onsubmit = async e => {
    e.preventDefault();
    const t = $("#qa_t", v).value.trim().toUpperCase(), price = +$("#qa_p", v).value, n = +$("#qa_n", v).value, date = $("#qa_d", v).value;
    const err = $("#qa_err", v);
    if (!t || !(price > 0) || !(n > 0)) { err.textContent = "티커, 매수가, 수량을 확인하세요."; return; }
    let td = null; try { td = await loadT(t); } catch (_) { }
    if (!td) { err.textContent = `${t} 데이터가 없어요. S&P500·나스닥100·S&P400·러셀2000에 없는 종목은 저장소의 my_tickers.txt에 추가하면 다음 갱신부터 돼요.`; return; }
    const stop = td.signal === "풀백" && td.pbStop && td.pbStop < price ? td.pbStop : td.small && td.atr ? Math.min(price * 0.95, price - 2 * td.atr) : price * 0.95;
    const d = store.get();
    d.holdings.push({ id: uid(), t: td.t, buyDate: date, buyPrice: price, initStop: +stop.toFixed(2), shares: n, note: "", violations: ruleCheck(td), scoreAtBuy: td.score });
    store.save(); toast(`${td.t} 추가했어요`); route();
  };
}

/* 포트폴리오 평가: 종목 질 40 · 단계 20 · 섹터 분산 20 · 손절 위험 20 */
async function renderPortfolio(v, H, set) {
  const el = $("#pf", v); if (!el) return;
  const rows = [];
  for (const h of H) {
    try {
      const td = await loadT(h.t), st = holdStatus(td, h);
      const val = toKRW(st.close * h.shares, h.t), riskAmt = st.broke ? 0 : Math.max(0, toKRW((st.close - st.stop) * h.shares, h.t));
      rows.push({ h, td, st, val, riskAmt, sector: td.sector || "기타", score: td.score ?? null });
    } catch (_) { }
  }
  if (!document.body.contains(el) || !rows.length) return;
  const total = rows.reduce((a, r) => a + r.val, 0) || 1;
  const w = r => r.val / total;
  // 종목 질: 평가금액 가중 평균 점수
  const scored = rows.filter(r => r.score != null), sw = scored.reduce((a, r) => a + w(r), 0);
  const avgScore = sw ? scored.reduce((a, r) => a + r.score * w(r), 0) / sw : 0;
  const pQual = Math.round(avgScore * 0.4);
  // 단계: 2단계 비중
  const stageW = k => rows.filter(r => r.td.stage === k).reduce((a, r) => a + w(r), 0);
  const pStage = Math.round(20 * (stageW(2) + 0.5 * stageW(1) + 0.25 * stageW(3)));
  // 섹터 분산
  const secs = {}; rows.forEach(r => secs[r.sector] = (secs[r.sector] || 0) + w(r));
  const secList = Object.entries(secs).sort((a, b) => b[1] - a[1]);
  const top = secList[0][1] * 100;
  let pDiv = top <= 30 ? 20 : top <= 40 ? 15 : top <= 50 ? 10 : top <= 70 ? 5 : 0;
  if (rows.length >= 3 && secList.length === 1) pDiv = 0;
  // 손절 위험: 모든 종목이 손절될 때 계좌 손실 %
  const acct = set.account || total;
  const riskPct = rows.reduce((a, r) => a + r.riskAmt, 0) / acct * 100;
  const broken = rows.filter(r => r.st.broke || r.td.stage === 4).length;
  let pRisk = riskPct <= 5 ? 20 : riskPct <= 8 ? 15 : riskPct <= 12 ? 10 : riskPct <= 20 ? 5 : 0;
  pRisk = Math.max(0, pRisk - broken * 5);
  let score = pQual + pStage + pDiv + pRisk;
  const notes = [];
  if (SUM && SUM.worst === 4) { score = Math.min(score, 50); notes.push("시장 4단계: 신규 매수 보류, 보유 종목 손절 엄수"); }
  if (top > 40) notes.push(`${secList[0][0]} 비중 ${top.toFixed(0)}% · 한 업종 쏠림`);
  if (broken) notes.push(`손절 이탈·4단계 종목 ${broken}개 정리 필요`);
  if (riskPct > 12) notes.push(`전부 손절되면 계좌 -${riskPct.toFixed(1)}% · 손절 위험이 커요`);
  const weak = rows.filter(r => r.score != null && r.score < 50).map(r => r.h.t);
  if (weak.length) notes.push(`50점 미만: ${weak.join(", ")}`);
  if (rows.length > set.maxPos) notes.push(`최대 ${set.maxPos}종목 초과`);
  const bar = (lab, val, max) => { const p = Math.min(1, val / max) * 100, c = p >= 75 ? "var(--s2)" : p >= 50 ? "#5f8a2c" : p >= 25 ? "var(--s3)" : "var(--s4)"; return `<div class="brow"><span>${lab}</span><div class="track"><div class="fill" style="width:${p}%;background:${c}"></div></div><span class="v"><b>${val}</b>/${max}</span></div>`; };
  const palette = ["var(--s2)", "var(--s1)", "var(--s3)", "#8e5cc8", "#2a9db0", "var(--s4)", "var(--s0)"];
  el.innerHTML = `<h3>포트폴리오 평가</h3>
    <div class="row" style="flex-wrap:nowrap;gap:14px">${ring(Math.round(score), 76)}
      <div style="min-width:0"><b>${score >= 80 ? "튼튼해요" : score >= 65 ? "괜찮아요 · 보완점 있음" : score >= 50 ? "점검이 필요해요" : "위험해요"}</b>
      <div class="muted" style="font-size:12px">${rows.length}종목 · 평가금액 약 ${Math.round(total / 10000).toLocaleString()}만원 · 평균 점수 ${avgScore.toFixed(0)} · <a href="#fx">환율 ${fmt(fxRate(), 0)}원 기준</a></div></div></div>
    <div class="bars">${bar("종목 질", pQual, 40)}${bar("단계", pStage, 20)}${bar("섹터 분산", pDiv, 20)}${bar("손절 위험", pRisk, 20)}</div>
    <div><div style="display:flex;height:12px;border-radius:6px;overflow:hidden">${secList.map(([n, x], i) => `<span title="${esc(n)}" style="width:${x * 100}%;background:${palette[i % palette.length]}"></span>`).join("")}</div>
    <div class="row" style="gap:4px 12px;margin-top:6px;font-size:12px">${secList.map(([n, x], i) => `<span><span style="color:${palette[i % palette.length]}">●</span> ${esc(n)} ${(x * 100).toFixed(0)}%</span>`).join("")}</div></div>
    <p class="note">전부 손절되면 계좌 손실 약 ${riskPct.toFixed(1)}% (계좌 ${Math.round(acct / 10000).toLocaleString()}만원 기준)</p>
    ${notes.length ? `<div class="warn">${notes.map(esc).join("<br>")}</div>` : `<div class="ok">분산과 손절 위험 모두 양호해요</div>`}`;
}

/* ---------- 화면: 일지 ---------- */
async function benchRet(t, from, to) {
  try { const td = await loadT(t), w = td.w; const a = weekIndex(w, from), b = weekIndex(w, to); if (a < 0 || b < 0) return null; return (w[b][W.c] / w[a][W.c] - 1) * 100; } catch (e) { return null; }
}
async function viewJournal(v) {
  const T = store.get().trades.slice().sort((a, b) => b.sellDate.localeCompare(a.sellDate));
  v.innerHTML = `<div class="row between"><h1>매매일지</h1><span class="btns"><a class="btn sm" href="#perf">내 성적 비교</a><button class="btn sm" id="jimp">기록 붙여넣기</button></span></div><div id="js"><div class="empty">계산 중…</div></div>`;
  $("#jimp", v).onclick = importSheet;
  if (!T.length) { $("#js", v).innerHTML = `${qtyHabitCard()}<div class="empty">아직 매도한 거래가 없습니다.<br>보유 화면에서 '매도 기록'을 하면 여기에 쌓여요.</div>`; return; }
  const rows = [];
  for (const t of T) {
    const ret = (t.sellPrice / t.buyPrice - 1) * 100, risk = t.buyPrice - t.initStop, R = risk > 0 ? (t.sellPrice - t.buyPrice) / risk : null;
    const spy = await benchRet("SPY", t.buyDate, t.sellDate), qqq = await benchRet("QQQ", t.buyDate, t.sellDate);
    rows.push({ ...t, ret, R, pnl: toKRW((t.sellPrice - t.buyPrice) * t.shares, t.t), spy, qqq, bad: (t.violations || []).length > 0 || t.reason === "규칙 외 매도" });
  }
  const avg = a => a.length ? a.reduce((x, y) => x + y, 0) / a.length : null;
  const wins = rows.filter(r => r.ret > 0), Rs = rows.map(r => r.R).filter(x => x != null);
  const good = rows.filter(r => !r.bad), bad = rows.filter(r => r.bad);
  const sw = wins.reduce((s, r) => s + (r.R || 0), 0), sl = rows.filter(r => r.ret <= 0).reduce((s, r) => s + (r.R || 0), 0);
  const aS = avg(rows.map(r => r.spy).filter(x => x != null)), aQ = avg(rows.map(r => r.qqq).filter(x => x != null));
  $("#js", v).innerHTML = `
    <div class="stat">
      <div><span>거래 수 · 승률</span><b>${rows.length} · ${Math.round(wins.length / rows.length * 100)}%</b></div>
      <div><span>평균 손익</span><b>${Rs.length ? avg(Rs).toFixed(2) + "R" : "–"}</b></div>
      <div><span>평균 수익률</span><b>${sgn(avg(rows.map(r => r.ret)))}</b></div>
      <div><span>수익 팩터</span><b>${sl < 0 ? (sw / -sl).toFixed(2) : "–"}</b></div>
      <div><span>실현 손익 (원, 현재 환율)</span><b class="${rows.reduce((s, r) => s + r.pnl, 0) >= 0 ? "pos" : "neg"}">${Math.round(rows.reduce((s, r) => s + r.pnl, 0)).toLocaleString()}</b></div>
    </div>
    ${qtyHabitCard()}
    <section class="card"><h3>같은 기간 지수를 들고 있었다면</h3>
      <div class="kv"><div><span>내 거래 평균</span><b>${sgn(avg(rows.map(r => r.ret)))}</b></div><div><span>SPY 평균</span><b>${sgn(aS)}</b></div><div><span>QQQ 평균</span><b>${sgn(aQ)}</b></div></div>
      <p class="note">각 거래의 매수일~매도일 동안 SPY·QQQ 수익률을 주봉 종가로 근사해 평균했어요.</p></section>
    <section class="card"><h3>규칙을 지켰을 때 vs 어겼을 때</h3>
      <div class="kv">${[["지킨 거래", good], ["어긴 거래", bad]].map(([lab, g]) => `<div><span>${lab} ${g.length}건 · 승률 ${g.length ? Math.round(g.filter(r => r.ret > 0).length / g.length * 100) : "–"}%</span><b>${g.length ? avg(g.map(r => r.R ?? 0)).toFixed(2) + "R · " : ""}<span class="${g.reduce((x, r) => x + r.pnl, 0) >= 0 ? "pos" : "neg"}">${Math.round(g.reduce((x, r) => x + r.pnl, 0)).toLocaleString()}원</span></b></div>`).join("")}</div>
      ${(() => { const bk = [["80점+", r => r.scoreAtBuy >= 80], ["회색지대 60~79점", r => r.scoreAtBuy >= 60 && r.scoreAtBuy < 80], ["60점 미만", r => r.scoreAtBuy < 60]].map(([lab, f]) => [lab, rows.filter(r => r.scoreAtBuy != null && f(r))]).filter(([, g]) => g.length);
        return bk.length ? `<div class="kv" style="margin-top:8px">${bk.map(([lab, g]) => `<div><span>${lab} ${g.length}건</span><b class="${g.reduce((x, r) => x + r.pnl, 0) >= 0 ? "pos" : "neg"}">${Math.round(g.reduce((x, r) => x + r.pnl, 0)).toLocaleString()}원</b></div>`).join("")}</div>` : ""; })()}
      <p class="note">매수할 때 점수 기준. 점수 없이 직접 추가한 거래는 빠져요.</p></section>
    <div class="list">${rows.map(r => `<div class="item"><span class="mono" style="font-weight:800">${esc(r.t)}</span>
      <span style="min-width:0"><span class="muted" style="font-size:12px">${esc(r.buyDate)} → ${esc(r.sellDate)} · ${esc(r.reason)}</span>${r.bad ? ` <span class="tag">규칙 위반</span>` : ""}</span>
      <span class="r"><b>${sgn(r.ret)}</b><span class="muted" style="font-size:11px">${r.R == null ? "" : r.R.toFixed(2) + "R"}</span></span>
      <span class="sub"><span>${fmt(r.buyPrice)} → ${fmt(r.sellPrice)} × ${r.shares}</span><span>SPY ${pct(r.spy)} · QQQ ${pct(r.qqq)}</span><button class="btn sm danger" data-deltr="${r.id}" style="padding:2px 8px">삭제</button></span></div>`).join("")}</div>`;
  v.querySelectorAll("[data-deltr]").forEach(b => b.onclick = () => confirmSheet("이 거래 기록을 삭제할까요?", () => { const d = store.get(); d.trades = d.trades.filter(x => x.id !== b.dataset.deltr); store.save(); route(); }));
}


/* ---------- 화면: 원칙·백테스트 정리 ---------- */
const GUIDE = [
  { h: "4단계 한눈에", open: true, items: [
    ["1단계 바닥", "30주선 평평, 주가가 그 위아래로 오르내림. 아직 사지 않고 관심종목에 둠"],
    ["2단계 상승", "주가가 30주선 위, 30주선이 올라감. 유일하게 사는 구간"],
    ["3단계 천장", "30주선이 평평해지고 자주 깨짐. 새로 사지 않음, 손절 좁히기"],
    ["4단계 하락", "주가가 30주선 아래, 30주선이 내려감. 보유 종목은 팔고 절대 사지 않음"]] },
  { h: "매수 원칙", items: [
    ["시장·업종 먼저", "시장(나스닥·S&P 중 나쁜 쪽)이 4단계면 신규 매수 없음, 업종 ETF도 2단계가 좋음"],
    ["돌파 매수", "1단계 박스(저항선)를 주봉 종가로 넘을 때, 돌파 주 거래량이 평소의 2배 이상이면 가장 좋음"],
    ["풀백 매수", "2단계에서 올라가는 30주선이나 돌파선까지 거래량이 줄며 내려왔을 때"],
    ["RS (맨스필드)", "0 위로 올라오는 중이거나 0 이상인 종목. 시장보다 약한 종목은 피함"],
    ["추격 금지", "돌파 지점보다 7% 넘게 올라가 있으면 사지 않고 되돌림을 기다림"]] },
  { h: "매도·손절 원칙", items: [
    ["손절 기준", "금요일 종가가 손절가 아래면 월요일에 매도, 장중에는 손절가 -3%(비상 손절)만 자동 매도"],
    ["4단계", "종목이 4단계로 들어가면 매도"],
    ["손절선 올리기", "수익이 나면 30주선·최근 저점 아래로 손절선을 따라 올림. 트레일링 스톱처럼 일찍 파는 규칙은 백테스트에서 모두 손해"],
    ["30주선 이탈", "실적 급락 뒤 30주선을 지킨 종목도 58%는 나중에 깨짐 → 30주선 이탈 매도 규칙이 핵심"]] },
  { h: "돈 관리", items: [
    ["1% 위험", "한 번 손절 시 계좌의 1%만 잃도록 수량 결정 (수량 = 계좌×1% ÷ (매수가-손절가))"],
    ["종목 수", "최대 6종목, 한 종목 최대 17%(= 100% ÷ 6)"],
    ["남는 돈은 QQQ", "현금으로 두면 연 11.4%, QQQ로 채우면 15.2%. 목표와 차이가 계좌의 25% 넘을 때만 맞추면 연 5회 매매"],
    ["QQQ도 4단계면 매도", "안 팔면 수익은 비슷한데 최대 낙폭이 -26% → -50%"],
    ["레버리지", "TQQQ 보유는 연 27%지만 최대 낙폭 -94%. 감당하기 어려워 쓰지 않음"]] },
  { h: "백테스트로 확인한 것 (2006년~, 대·중형주)", items: [
    ["전체 성과", "전략 연평균 약 15.4%, 최대 낙폭 약 -26% (SPY 그냥 보유 11.0%)"],
    ["1→2단계 돌파", "평균 1.61R vs 2단계 중간 돌파 1.37R → 1→2 돌파에 +10점"],
    ["기저 길이", "26주 이상 기저 돌파 1.54R vs 짧은 기저 1.10R → 긴 기저 +4, 짧은 기저 -8"],
    ["돌파 거래량", "2배 이상 2.87R vs 1배 미만 1.27R. 다만 거래량 부족하다고 바로 파는 규칙은 오히려 손해"],
    ["대박 종목 조합", "대·중형 + 기저 26주+ + 돌파 거래량 2배+ + RS 0 이상 → 평균 3.2R, 5건 중 1건은 3R 이상"],
    ["2단계 후반", "30주선이 40주 넘게 올랐거나 52주 +60% 이상이면 1.44R vs 1.62R → -8점"],
    ["돌파 실패 후 재돌파", "13주 안에 돌파 실패 뒤 다시 돌파하면 0.19R, 승률 11% → -20점"],
    ["풀백 전 30주선 이탈", "최근 13주 안에 30주선을 깬 뒤의 풀백 1.33R vs 1.72R → -10점"],
    ["헤드앤숄더 천장", "천장 패턴 완성 뒤 신호 0.78R vs 1.55R → -10점. 다른 차트 패턴(이중바닥, 역헤드앤숄더 등)은 효과 거의 없음"],
    ["바로 위 전고점 매물", "위 10% 안에 2년 내 전고점이 쌓이면 -8점 → 연평균 14.2 → 15.4%, 2008·2022 손실도 줄어듦 (큰 하락 뒤 긴 기저는 예외)"],
    ["소형주", "신호 성과가 크게 낮아 매수 신호에서 제외 (참고용으로만 표시)"],
    ["해외 ADR", "넣으면 연평균 15.4 → 12.1%로 낮아져 매수 신호 제외"],
    ["시장 약할 때", "방어 업종보다 경기민감 업종의 대·중형·RS 0 이상 종목이 대박 비율이 더 높음"]] },
  { h: "효과 없거나 나빴던 것", items: [
    ["60주선 터치 매수", "전체 평균은 30주선 터치보다 약함. RS 0 이상일 때만 좋음(3.5R), 30주선을 깬 상태면 평범"],
    ["30주선 회복 매수", "깨졌다 다시 올라선 주에 사면 대·중형 약 1.9R이지만 2016년 이후 약해짐"],
    ["횡보장 박스 매매", "박스 아래에서 사고 위에서 파는 방식, 횡보장 전환 규칙 모두 지금 전략보다 나쁨"],
    ["볼린저 수축 가점", "신호는 조금 좋아도 포트폴리오 수익 개선 없이 낙폭만 커져서 사용 안 함"],
    ["30주선 들락날락·급락 이력 감점", "효과가 없어 사용 안 함"],
    ["상승/하락 거래량 비율", "그것만으로는 차이 없음"],
    ["실적 급락 후 30주선 유지", "다른 신호와 성과 비슷, 특별히 좋지 않음"]] },
  { h: "꼭 알아둘 한계", items: [
    ["생존 편향", "지금 지수에 남아 있는 회사들로 과거를 돌려서 실제보다 좋게 나옴"],
    ["거래 수", "포트폴리오 실제 거래는 약 100건이라 1~2%p 차이는 우연일 수 있음"],
    ["이벤트 거래량", "인수합병·주식교환 때문에 늘어난 거래량은 수요가 아님 (SEC 공시 확인 기능은 SEC_UA 설정 후 작동)"],
    ["투자 조언 아님", "규칙을 기계적으로 적용한 결과이며 수익을 보장하지 않음"]] },
];
function viewGuide(v) {
  v.innerHTML = `<h1>원칙·백테스트 정리</h1>
  <p class="note">스탠 와인스타인의 단계 분석 원칙과, 이 앱의 점수·규칙을 정할 때 쓴 백테스트 결과를 모았어요. 숫자는 최근 백테스트 기준이며, 규칙이 바뀌면 함께 고쳐요.</p>
  ${GUIDE.map(g => `<details class="card guide"${g.open ? " open" : ""}><summary><h3>${esc(g.h)}</h3></summary>
    <div class="glist">${g.items.map(([k, d]) => `<div><b>${esc(k)}</b><span>${esc(d)}</span></div>`).join("")}</div></details>`).join("")}
  <div class="btns"><a class="btn" href="backtest/">전체 백테스트 결과 보기</a></div>`;
}

/* ---------- 화면: 설정·백업 ---------- */
function viewSettings(v) {
  const s = store.get().settings;
  v.innerHTML = `<h1>설정·백업</h1>
  <section class="card"><form class="form" id="setf">
    <label>계좌 금액 (원)<input id="g_acc" type="number" inputmode="numeric" value="${esc(s.account)}"></label>
    <div class="grid2"><label>한 번 손절 시 계좌 손실<select id="g_risk">${[0.5, 1, 1.5, 2].map(x => `<option value="${x}" ${+s.riskPct === x ? "selected" : ""}>${x}%</option>`).join("")}</select></label>
    <label>최대 보유 종목<input id="g_max" type="number" min="1" max="20" value="${esc(s.maxPos)}"></label></div>
    <div class="grid2"><label>QQQ 보유 수량<input id="g_qqq" type="number" inputmode="numeric" min="0" value="${esc(s.qqqShares || 0)}"></label>
    <label>VOO 보유 수량<input id="g_voo" type="number" inputmode="numeric" min="0" value="${esc(s.vooShares || 0)}"></label></div>
    <label>현금 (원 · 달러 예수금은 원으로 바꿔서)<input id="g_cash" type="number" inputmode="numeric" min="0" value="${esc(s.cash ?? "")}" placeholder="비우면 현금 비중 점검 안 함"></label>
    <p class="note">현금·QQQ·VOO를 넣으면 보유 경고에서 현금 20% 유지·지수 50% 이상을 점검해요.</p>
    <button class="btn primary" type="submit">저장</button></form></section>
  <section class="card"><h3>백업</h3>
    <p class="note">보유 종목과 매매일지는 이 휴대폰 브라우저에만 저장돼요. 앱을 지우거나 브라우저 데이터를 지우면 사라지니 가끔 백업 파일을 받아 두세요.</p>
    <div class="btns"><button class="btn" id="exp">백업 파일 받기</button><label class="btn" for="imp">백업 불러오기</label><input id="imp" type="file" accept="application/json,.json" hidden></div></section>
  <section class="card"><h3>원칙·백테스트 정리</h3><div class="btns"><a class="btn" href="#guide">정리 보기</a></div></section>
  <section class="card"><h3>백테스트</h3>
    <p class="note" id="btinfo">결과 확인 중…</p>
    <div class="btns"><a class="btn" id="btlink" href="backtest/" hidden>백테스트 결과 보기</a></div>
    <p class="note">새로 돌리려면 GitHub 저장소 → Actions → backtest → Run workflow. 시작일과 점수 기준을 바꿔 돌릴 수 있고, 15~30분 뒤 여기에 결과가 바뀌어요.</p></section>
  <section class="card"><h3>이 앱</h3><p class="note">시세는 Yahoo Finance 무료 데이터로, 미국장 마감 후 하루 한 번 갱신돼요. 점수는 와인스테인 규칙을 기계적으로 적용한 값이며 투자 조언이 아니고 수익을 보장하지 않습니다.</p></section>`;
  fetch("backtest/", { method: "HEAD", cache: "no-store" }).then(r => {
    const el = $("#btinfo", v); if (!el) return;
    if (r.ok) { const lm = r.headers.get("last-modified"); el.textContent = "최근 결과" + (lm ? " · " + new Date(lm).toLocaleDateString("ko-KR") : ""); $("#btlink", v).hidden = false; }
    else el.textContent = "아직 백테스트 결과가 없어요.";
  }).catch(() => { const el = $("#btinfo", v); if (el) el.textContent = "결과를 확인하지 못했어요."; });
  $("#setf", v).onsubmit = e => { e.preventDefault(); const d = store.get(); d.settings = { ...d.settings, account: +$("#g_acc", v).value || 0, riskPct: +$("#g_risk", v).value, maxPos: +$("#g_max", v).value || 6, qqqShares: +$("#g_qqq", v).value || 0, vooShares: +$("#g_voo", v).value || 0, cash: $("#g_cash", v).value === "" ? null : +$("#g_cash", v).value }; store.save(); toast("저장했어요"); };
  $("#exp", v).onclick = () => { const blob = new Blob([JSON.stringify(store.get(), null, 1)], { type: "application/json" }); const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = `stage-backup-${today()}.json`; document.body.appendChild(a); a.click(); a.remove(); };
  $("#imp", v).onchange = async e => { const f = e.target.files[0]; if (!f) return; try { const d = JSON.parse(await f.text()); if (!Array.isArray(d.holdings) || !Array.isArray(d.trades)) throw 0; store.replace(d); toast(`불러왔어요 · 보유 ${d.holdings.length} · 거래 ${d.trades.length}`); } catch (_) { toast("백업 파일 형식이 아니에요"); } };
}

/* ---------- 화면: 이번 주 주문 ---------- */
/* 백테스트 규칙 그대로: 매수는 신호 + 80점 이상(소형주 제외) · 빈자리만큼 점수 순 · 손절 시 계좌 riskPct% · 한 종목 최대 100/최대종목수%(25% 이하)
   매도는 4단계 진입 또는 금요일 종가가 손절가 아래 → 월요일 매도, 나머지는 손절 주문 유지 */
function orderQty(t, entry, stop, s) {
  const acct = isKRW(t) ? s.account : s.account / fxRate(), risk = entry - stop;
  if (!(risk > 0) || !(entry > 0)) return null;
  const capPct = Math.min(25, 100 / (s.maxPos || 6));
  return Math.max(0, Math.min(Math.floor(acct * s.riskPct / 100 / risk), Math.floor(acct * capPct / 100 / entry)));
}
async function weekOrders() {
  const d = store.get(), s = d.settings, H = d.holdings, sells = [], keeps = [];
  for (const h of H) {
    try {
      const td = await loadT(h.t), st = holdStatus(td, h);
      if (td.stage === 4) sells.push({ h, why: "4단계 진입", close: st.close });
      else if (st.close < st.stop) sells.push({ h, why: `금요일 종가 ${fmt(st.close)} < 손절 ${fmt(st.stop)}`, close: st.close });
      else keeps.push({ h, stop: st.stop, close: st.close });
    } catch (e) { keeps.push({ h, stop: +h.initStop, close: null, nodata: true }); }
  }
  const held = new Set(H.map(h => h.t));
  const slots = Math.max(0, (s.maxPos || 6) - (H.length - sells.length));
  const pool = SUM.worst === 4 ? [] : SUM.candidates.filter(c => c.signal && c.score >= BUY_SCORE && c.cap !== "소형" && !held.has(c.t)).sort((a, b) => b.score - a.score);
  const buys = [];
  for (const c of pool) {
    if (buys.length >= slots) break;
    let o = null;
    if (c.signal === "돌파" && c.bkBuy && (c.bkStatus === "돌파 대기")) {
      o = { kind: "스톱 지정가", stopPx: c.bkBuy, limit: Math.min(c.bkBuy * 1.02, c.bkMax || 1e12), entry: c.bkBuy, sl: c.bkStop, note: "가격이 스톱가에 닿으면 지정가로 매수 · 시가가 지정가 위면 체결 안 됨(갭 추격 금지)" };
    } else if (c.signal === "돌파" && c.bkBuy && isRt(c)) {
      o = c.close <= c.bkBuy ? { kind: "지정가", limit: c.bkBuy, entry: c.close, sl: c.bkStop, note: `돌파선 되돌림 · 월요일 ${fmt(c.bkBuy)} 이하에서 매수` } : null;
    } else if (c.signal === "돌파" && c.bkBuy && c.bkStatus === "돌파함 · 매수 가능") {
      o = { kind: "지정가", limit: c.bkMax, entry: Math.min(c.close, c.bkMax), sl: c.bkStop, note: `이미 돌파함 · 월요일 ${fmt(c.bkMax)} 이하에서만 매수 (추격 한도)` };
    } else if (c.signal === "풀백" && c.pbNow && c.pbStop) {
      o = { kind: "지정가", limit: c.pbZone ? c.pbZone[1] : c.close, entry: c.close, sl: c.pbStop, note: `30주선 풀백 · 월요일 시가 근처 매수, ${fmt(c.pbZone ? c.pbZone[1] : c.close)} 위로 뛰면 보류` };
    }
    if (!o || !(o.entry > o.sl)) continue;
    o.qty = orderQty(c.t, o.entry, o.sl, s);
    if (!o.qty) continue;
    buys.push({ c, ...o, emerg: o.sl * 0.97, amt: Math.round(toKRW(o.qty * o.entry, c.t)) });
  }
  return { sells, keeps, buys, slots, more: pool.length - buys.length, s, q: await qqqPlan(s, keeps, buys) };
}
/* 남는 돈은 QQQ로: 목표(계좌 - 개별주, 시장 4단계면 0)와 차이가 계좌의 25% 넘을 때만 맞춤
   백테스트: 현금으로 두면 연 11.4% · QQQ 10%폭 15.4%(연 9회 매매) · 25%폭 15.2%(연 5회) · 4단계에도 안 팔면 낙폭 -50% */
const QQQ_BAND = 25;
async function qqqPlan(s, keeps, buys) {
  try {
    const qd = await loadT("QQQ"), px = qd.w[qd.w.length - 1][W.c], pxK = toKRW(px, "QQQ");
    const held = +s.qqqShares || 0;
    const stk = keeps.reduce((a, k) => a + (k.close ? toKRW(k.close * +k.h.shares, k.h.t) : 0), 0) + buys.reduce((a, b) => a + b.amt, 0);
    const cur = held * pxK, target = SUM.worst === 4 || exitOn() ? 0 : Math.max(0, (+s.account || 0) - stk);
    const diff = target - cur;
    let sh = 0;
    if (target === 0 && held > 0) sh = -held;
    else if (Math.abs(diff) > (+s.account || 0) * QQQ_BAND / 100) sh = diff > 0 ? Math.floor(diff / pxK) : -Math.min(held, Math.ceil(-diff / pxK));
    return { px, held, cur, target, sh, stk };
  } catch (e) { return null; }
}
/* 키움 자동감시주문(서버 감시)에 옮겨 넣을 값: 보유·신규 매수 종목의 비상 손절(스탑로스), 돌파 대기 종목의 매수 감시 */
const WATCH_DAYS = 30;     // 미국 주식 자동감시주문 유효기간 (키움 화면에서 실제 값 확인)
function watchRows(O) {
  const sl = O.keeps.map(k => ({ t: k.h.t, side: "매도", trig: k.stop * 0.97, cond: "이하", qty: +k.h.shares, price: "시장가 (안 되면 감시가격 -1% 지정가)" }));
  const by = O.buys.filter(b => b.stopPx).map(b => ({ t: b.c.t, side: "매수", trig: b.stopPx, cond: "이상", qty: b.qty, price: `지정가 ${fmt(b.limit)}` }));
  const bsl = O.buys.map(b => ({ t: b.c.t, side: "매도", trig: b.emerg, cond: "이하", qty: b.qty, price: "시장가 (안 되면 감시가격 -1% 지정가)", after: true }));
  return { sl, by, bsl };
}
function watchAge(s) {
  if (!s.watchSetAt) return null;
  return Math.floor((Date.now() - new Date(s.watchSetAt + "T00:00:00").getTime()) / 86400000);
}
function ordersText(O) {
  const L = [`[와인스테인 이번 주 주문] ${SUM.updated ? new Date(SUM.updated).toLocaleDateString("ko-KR") : ""} 데이터`];
  if (O.sells.length) { L.push("", "■ 매도 (월요일 장 시작)"); O.sells.forEach(x => L.push(`- ${x.h.t} ${x.h.shares}주 매도 · ${x.why}`)); }
  if (O.buys.length) {
    L.push("", "■ 매수");
    O.buys.forEach(b => L.push(`- ${b.c.t} (${b.c.kind || b.c.signal} · ${b.c.score}점) ${b.stopPx ? `스톱 ${fmt(b.stopPx)} · 지정가` : "지정가"} ${fmt(b.limit)} · ${b.qty}주`,
      `  손절: 금요일 종가 ${fmt(b.sl)} 아래면 매도 · 비상 자동 매도 ${fmt(b.emerg)}`));
  }
  if (O.keeps.length) { L.push("", "■ 보유 유지 (손절 주문 확인)"); O.keeps.forEach(k => L.push(`- ${k.h.t}: 금요일 종가 ${fmt(k.stop)} 아래면 매도 · 비상 ${fmt(k.stop * 0.97)}`)); }
  if (O.q && O.q.sh) L.push("", `■ QQQ (남는 돈)`, `- QQQ ${O.q.sh > 0 ? "매수" : "매도"} ${Math.abs(O.q.sh)}주 (월요일 시가 근처)`);
  if (!O.sells.length && !O.buys.length && !(O.q && O.q.sh)) L.push("", "이번 주 새 주문 없음");
  const R = watchRows(O), line = r => `- ${r.t} ${r.side}: 현재가 ${fmt(r.trig)} ${r.cond} → ${r.price} · ${r.qty}주${r.after ? " (매수 체결 뒤)" : ""}`;
  if (R.sl.length || R.by.length || R.bsl.length) {
    L.push("", `■ 키움 자동감시주문 (유효 ${WATCH_DAYS}일)`);
    [...R.sl, ...R.by, ...R.bsl].forEach(r => L.push(line(r)));
  }
  return L.join("\n");
}
async function viewOrders(v) {
  v.innerHTML = `<h1>이번 주 주문</h1><div class="muted">계산 중…</div>`;
  const O = await weekOrders();
  if (!document.body.contains(v)) return;
  const s = O.s;
  v.innerHTML = `<h1>이번 주 주문</h1>
  ${SUM.weekComplete ? "" : `<div class="warn">이번 주봉이 아직 확정되지 않았어요(주중 데이터). 주문은 금요일 미국장 마감 뒤, 토요일에 확정해서 넣으세요.</div>`}
  ${SUM.worst === 4 ? `<div class="warn">시장 4단계: 신규 매수 없음 (매도·손절만)</div>` : ""}
  <section class="card"><h3>매도 ${O.sells.length}건</h3>
    ${O.sells.length ? `<div class="list">${O.sells.map(x => `<a class="item" href="#stock/${encodeURIComponent(x.h.t)}"><span class="pill st4">매도</span><span style="min-width:0"><b class="mono">${esc(x.h.t)}</b> ${x.h.shares}주<div class="n">${esc(x.why)} · 월요일 장 시작에 매도</div></span><span class="r"><b>${fmt(x.close)}</b></span></a>`).join("")}</div>` : `<p class="note">팔 종목이 없어요.</p>`}
  </section>
  <section class="card"><h3>매수 ${O.buys.length}건 <span class="muted" style="font-size:12px;font-weight:400">빈자리 ${O.slots} · ${BUY_SCORE}점+ 신호 · 소형주 제외</span></h3>
    ${O.buys.length ? `<div class="list">${O.buys.map(b => `<a class="item" href="#stock/${encodeURIComponent(b.c.t)}">${ring(b.c.score, 42)}
      <span style="min-width:0"><b class="mono">${esc(b.c.t)}</b> <span class="pill st2">${esc(b.c.kind || b.c.signal)}</span>${b.c.mvOk ? ` <span class="pill st2">미너비니</span>` : ""}
        <div class="n">${b.stopPx ? `스톱 지정가 · 스톱 <b>${fmt(b.stopPx)}</b> · 지정가` : "지정가"} <b>${fmt(b.limit)}</b> · <b>${b.qty}주</b> (약 ${(b.amt / 10000).toFixed(0)}만원)</div>
        <div class="n">손절: 금요일 종가 <b style="color:var(--s4)">${fmt(b.sl)}</b> 아래면 매도 · 비상 자동 매도 <b style="color:var(--s4)">${fmt(b.emerg)}</b></div>
        <div class="n muted">${esc(b.note)}</div></span><span></span></a>`).join("")}</div>`
      : `<p class="note">${O.slots ? "조건에 맞는 매수 신호가 없어요." : `빈자리가 없어요 (최대 ${s.maxPos}종목).`}</p>`}
    ${O.more > 0 && O.buys.length ? `<p class="note">자리가 없어 빠진 ${BUY_SCORE}점+ 신호 ${O.more}개는 '후보 → 매수 ${BUY_SCORE}+'에서 볼 수 있어요.</p>` : ""}
  </section>
  ${O.q ? `<section class="card"><h3>QQQ (남는 돈) ${O.q.sh ? `<span class="pill ${O.q.sh > 0 ? "st2" : "st4"}">${O.q.sh > 0 ? "매수" : "매도"} ${Math.abs(O.q.sh)}주</span>` : `<span class="pill">그대로</span>`}</h3>
    <div class="n">보유 ${O.q.held}주 (약 ${Math.round(O.q.cur / 10000).toLocaleString()}만원) · 목표 약 ${Math.round(O.q.target / 10000).toLocaleString()}만원 · 현재가 ${fmt(O.q.px)}</div>
    <p class="note">${SUM.worst === 4 ? "시장 4단계라 QQQ는 모두 팔아요." : exitOn() ? "지수 30주선 반등 실패 신호라 QQQ는 모두 팔아요. 주봉 종가가 30주선 위로 돌아오면 다시 채워요." : `계좌에서 개별주(약 ${Math.round(O.q.stk / 10000).toLocaleString()}만원)를 뺀 나머지를 QQQ로 채워요. 목표와 차이가 계좌의 ${QQQ_BAND}%를 넘을 때만 사고팔아서 1년에 5번 정도만 손대면 돼요.`}
    QQQ 보유 수량은 설정에서 입력해요. 개별주를 살 돈이 모자라면 QQQ를 팔아서 마련하세요.</p></section>` : ""}
  ${O.keeps.length ? `<section class="card"><h3>보유 유지 ${O.keeps.length}종목</h3><p class="note">증권사에 걸어 둔 손절 주문이 맞는지 확인하세요.</p>
    <div class="list">${O.keeps.map(k => `<a class="item" href="#stock/${encodeURIComponent(k.h.t)}"><span class="pill st2">유지</span><span style="min-width:0"><b class="mono">${esc(k.h.t)}</b> ${k.h.shares}주<div class="n">금요일 종가 ${fmt(k.stop)} 아래면 매도 · 비상 자동 매도 ${fmt(k.stop * 0.97)}</div></span><span class="r"><b>${fmt(k.close)}</b></span></a>`).join("")}</div></section>` : ""}
  ${(() => {
    const R = watchRows(O), age = watchAge(s);
    if (!R.sl.length && !R.by.length && !R.bsl.length) return "";
    const row = r => `<div class="item"><span class="pill ${r.side === "매수" ? "st2" : "st4"}">${r.side}</span><span style="min-width:0"><b class="mono">${esc(r.t)}</b> ${r.qty}주${r.after ? ` <span class="tag">매수 체결 뒤</span>` : ""}
      <div class="n">감시 조건: 현재가 <b>${fmt(r.trig)}</b> ${r.cond}</div><div class="n">주문: ${esc(r.price)}</div></span><span></span></div>`;
    return `<section class="card"><h3>키움 자동감시주문 설정값</h3>
      <p class="note">키움 서버가 대신 가격을 감시해요(휴대폰이 꺼져 있어도 됨). 영웅문S# → 해외주식 → 자동감시주문에서 아래 값을 그대로 넣으세요.</p>
      ${age == null ? `<div class="warn">설정한 날짜가 기록돼 있지 않아요. 키움에 넣은 뒤 아래 '오늘 설정함'을 눌러 두면 만료 전에 알려 드려요.</div>`
        : age >= WATCH_DAYS - 5 ? `<div class="warn">마지막 설정 ${age}일 전 · 유효기간(${WATCH_DAYS}일)이 곧 끝나요. 다시 설정하세요.</div>`
        : `<p class="note">마지막 설정 ${age}일 전 (${esc(s.watchSetAt)}) · ${WATCH_DAYS - age}일 남음</p>`}
      ${R.sl.length ? `<h4>보유 종목 비상 손절 (스탑로스)</h4><div class="list">${R.sl.map(row).join("")}</div>` : ""}
      ${R.by.length ? `<h4>돌파 매수 감시</h4><p class="note">미국 주식에서 '매수' 감시가 되는지 키움 화면에서 확인하세요. 안 되면 위 매수 목록대로 스톱 지정가나 직접 주문으로 넣으세요.</p><div class="list">${R.by.map(row).join("")}</div>` : ""}
      ${R.bsl.length ? `<h4>새로 산 종목 비상 손절</h4><div class="list">${R.bsl.map(row).join("")}</div>` : ""}
      <p class="note">금요일 종가 손절과 4단계 매도는 가격 감시로 걸 수 없어요. 토요일에 이 화면의 '매도'를 보고 월요일에 직접 파세요. 트레일링 스탑은 쓰지 마세요(백테스트에서 일찍 파는 규칙은 모두 손해).</p>
      <div class="btns"><button class="btn sm" id="wset">오늘 설정함</button></div></section>`;
  })()}
  <section class="card"><div class="btns"><button class="btn primary" id="oshare">주문 목록 보내기·복사</button></div>
    <p class="note">수량은 계좌 ${Math.round(s.account / 10000).toLocaleString()}만원 · 손절 시 ${s.riskPct}% 손실 · 한 종목 최대 ${Math.min(25, 100 / (s.maxPos || 6)).toFixed(0)}% 기준이에요(설정에서 바꿀 수 있어요). 자동 계산 결과라 주문 전에 차트를 한 번 더 확인하세요. 투자 조언이 아니며 수익을 보장하지 않습니다.</p></section>`;
  const ws = $("#wset", v); if (ws) ws.onclick = () => { const d = store.get(); d.settings.watchSetAt = today(); store.save(); toast("설정 날짜를 기록했어요"); viewOrders(v); };
  $("#oshare", v).onclick = async () => {
    const text = ordersText(O);
    try { if (navigator.share) { await navigator.share({ title: "이번 주 주문", text }); return; } } catch (e) { if (e && e.name === "AbortError") return; }
    try { await navigator.clipboard.writeText(text); toast("주문 목록을 복사했어요"); } catch (e) { toast("복사하지 못했어요"); }
  };
}

/* ---------- 바구니 (나만의 ETF) ---------- */
/* 미리 만든 바구니(docs/baskets.json)는 build_site.build_baskets가 계산, 앱에서 만든 바구니는 같은 방식으로 이 앱이 계산.
   같은 비중 지수: 매주 종목마다 지난주 종가 대비 시·고·저·종 비율을 평균 (매주 같은 비중으로 다시 맞춤) */
const FLAT = 0.8;
const sma = (a, n) => a.map((_, i) => { if (i < n - 1) return null; let s = 0; for (let k = i - n + 1; k <= i; k++) { if (a[k] == null) return null; s += a[k]; } return s / n; });
/* screener.classify를 옮긴 것: 주봉 배열의 마지막 주 단계 */
function stageW(w) {
  const n = w.length, i = n - 1, c = w.map(r => r[W.c]), h = w.map(r => r[W.h]), ma = sma(c, 30);
  if (n < 41 || ma[i] == null || ma[i - 10] == null) return null;
  const slope = (ma[i] / ma[i - 10] - 1) * 100, prior = ma[i - 26] != null ? (ma[i] / ma[i - 26] - 1) * 100 : 0;
  const peak = Math.max(...ma.slice(Math.max(0, i - 99), i + 1).filter(x => x != null));
  const above = c.map((x, k) => ma[k] != null && x > ma[k]);
  let crosses = 0; for (let k = i - 14; k <= i; k++) crosses += Math.abs(above[k] - above[k - 1]);
  const res = k => k >= 26 ? Math.max(...h.slice(k - 26, k)) : null;
  const brk = k => { const r = res(k); return r != null && c[k] > r && c[k - 1] <= r; };
  const brkWeek = [1, 2, 3].find(k => brk(i - k + 1)) || null;
  let wa = 0; for (let k = i; k >= 0 && above[k]; k--) wa++;
  const slopeAt = k => ma[k] != null && ma[k - 10] != null ? (ma[k] / ma[k - 10] - 1) * 100 : null;
  let upW = 0; for (let k = i; k >= 10 && slopeAt(k) > FLAT; k--) upW++;
  const m52 = ma.slice(Math.max(0, i - 51), i + 1).filter(x => x != null);
  const rise52 = m52.length >= 20 ? (ma[i] / Math.min(...m52) - 1) * 100 : null;
  const up13 = ma[i - 13] != null ? (ma[i] / ma[i - 13] - 1) * 100 : null;
  const ab = above[i], ext = (c[i] / ma[i] - 1) * 100, nearBelow = !ab && c[i] >= ma[i] * 0.97, bottom = ma[i] < peak * 0.85 || prior < -3;
  let st;
  if (crosses >= 3 && Math.abs(slope) < 2 * FLAT) st = bottom ? 1 : 3;
  else if (slope > FLAT && (ab || nearBelow)) st = 2;
  else if (slope < -FLAT && !ab) st = 4;
  else st = bottom ? 1 : 3;
  let label = st + "단계";
  const late = upW >= 40 || (rise52 != null && rise52 >= 60), r_ = res(i);
  if (st === 1 && brkWeek && ab && slope >= -FLAT) { st = 2; label = "1단계→2단계 돌파"; }
  else if (st === 1 && r_ != null && c[i] >= r_ * 0.95) label = "1단계 후반 (저항 근접)";
  else if (st === 2 && ext >= 20) label = "2단계 (과열)";
  else if (st === 2 && late) label = "2단계 후반";
  else if (st === 2 && up13 != null && up13 < 1 && !brkWeek) label = "2단계? (30주선 평평)";
  else if (st === 2 && brkWeek) label = "2단계 돌파";
  else if (st === 2 && !ab) label = "2단계 (30주선 시험)";
  else if (st === 2 && Math.min(wa, 30) <= 12) label = "2단계 초기";
  else if (st === 3 && ab) label = "3단계 가능성 (30주선 평평)";
  return { stage: st, label, ext, slope, ma30: ma[i], close: c[i], wa: Math.min(wa, 30) };
}
/* 맨스필드 RS: (종목÷S&P500) ÷ 그 52주 평균 - 1 */
function mansfieldW(w, bw) {
  const bm = new Map(bw.map(r => [r[W.d], r[W.c]])), bd = bw.map(r => r[W.d]);
  let j = -1;
  const rs = w.map(r => { while (j + 1 < bd.length && bd[j + 1] <= r[W.d]) j++; const b = j >= 0 ? bm.get(bd[j]) : null; return b ? r[W.c] / b : null; });
  const m = sma(rs, 52);
  return rs.map((x, i) => x != null && m[i] ? (x / m[i] - 1) * 100 : null);
}
function basketW(tds) {
  const dates = [...new Set(tds.flatMap(td => td.w.map(r => r[W.d])))].sort();
  const maps = tds.map(td => { const m = new Map(); td.w.forEach((r, k) => { const p = k > 0 ? td.w[k - 1][W.c] : null; if (p > 0) m.set(r[W.d], [r[W.o] / p, r[W.h] / p, r[W.l] / p, r[W.c] / p, r[W.c] * r[W.v]]); }); return m; });
  const out = []; let prev = 100;
  dates.forEach((d, j) => {
    const xs = maps.map(m => m.get(d)).filter(Boolean);
    const avg = k => xs.length ? xs.reduce((a, x) => a + Math.min(3, Math.max(0.3, x[k] || 1)), 0) / xs.length : 1;
    const c = j ? prev * avg(3) : 100, o = j ? prev * avg(0) : 100;
    if (j) out.push([d, o, Math.max(prev * avg(1), o, c), Math.min(prev * avg(2), o, c), c, xs.reduce((a, x) => a + (x[4] || 0), 0), null, null]);
    prev = c;
  });
  const ma = sma(out.map(r => r[W.c]), 30);
  out.forEach((r, i) => r[W.ma] = ma[i]);
  return out;
}
const retW = (w, n) => w.length > n ? (w[w.length - 1][W.c] / w[w.length - 1 - n][W.c] - 1) * 100 : null;
const r1 = x => x == null || isNaN(x) ? null : Math.round(x * 10) / 10;
/* 앱에서 만든 바구니 계산 (서버 바구니와 같은 모양으로) */
const bcache = {};
async function calcBasket(b) {
  const key = b.id + ":" + b.tickers.join(",") + ":" + (SUM?.updated || "");
  if (bcache[key]) return bcache[key];
  const tds = [], miss = [];
  for (const t of b.tickers) { try { tds.push(await loadT(t)); } catch (e) { miss.push(t); } }
  if (!tds.length) return null;
  const w = basketW(tds);
  let bench = null; try { bench = await loadT("^GSPC"); } catch (e) { }
  if (bench) { const rs = mansfieldW(w, bench.w); w.forEach((r, i) => r[W.rs] = rs[i] == null ? null : r1(rs[i])); }
  const st = stageW(w), n = w.length;
  const b13 = retW(w, 13), b26 = retW(w, 26);
  const mem = tds.map(td => { const m13 = retW(td.w, 13), m26 = retW(td.w, 26), ix = SUM.index.find(x => x.t === td.t) || {};
    return [td.t, td.score ?? null, td.stage ?? null, r1(td.ext), r1(m13), m13 != null && b13 != null ? r1(m13 - b13) : null, m26 != null && b26 != null ? r1(m26 - b26) : null, td.signal || "", td.cap || ix.cap || "", td.name || td.t]; })
    .sort((a, b) => (b[5] ?? -999) - (a[5] ?? -999));
  return bcache[key] = { custom: true, id: b.id, name: b.name, tickers: b.tickers, miss, w, t: b.name,
    stage: st?.stage ?? null, label: st?.label || "데이터 부족", ext: r1(st?.ext), slope: r1(st?.slope), wa: st?.wa ?? 0,
    rs: n ? w[n - 1][W.rs] : null, rs4: n > 4 ? w[n - 5][W.rs] : null, r4: r1(retW(w, 4)), r13: r1(b13), r26: r1(b26), mem };
}
const myBaskets = () => store.get().baskets || [];
/* 이 종목이 들어 있는 바구니 (미리 만든 것 + 내가 만든 것) */
function basketsOf(t) {
  return [...(SUM?.baskets || []).map(b => ({ name: b.name, href: `#basket/p${b.i}`, tk: b.tickers || b.mem.map(m => m[0]) })),
    ...myBaskets().map(b => ({ name: b.name, href: `#basket/c${b.id}`, tk: b.tickers }))].filter(b => b.tk.includes(t));
}
/* '2단계 초기 + 상대강도 플러스' = 제2의 보안주 후보 */
const bStrong = b => b.stage === 2 && (b.rs ?? -1) > 0 && !/후반|과열/.test(b.label || "") && (b.wa <= 12 || /초기|돌파/.test(b.label || ""));
const bOrder = b => ({ 2: 0, 1: 1, 3: 2, 4: 3 }[b.stage] ?? 4);
function basketItem(b, href) {
  const lead = (b.mem || []).slice(0, 2).map(m => m[0]).join(" · ");
  const better = b.rs != null && b.rs4 != null && b.rs > b.rs4;
  return `<a class="item" href="${href}">${pill(b.stage, b.label)}
    <span style="min-width:0"><b>${esc(b.name)}</b>${bStrong(b) ? ` <span class="pill st2">★ 2단계 초기 + RS</span>` : ""}
      <div class="n">${(b.mem || []).length}종목 · 30주선 ${pct(b.ext)} · 13주 ${pct(b.r13)}${lead ? " · 선두 " + esc(lead) : ""}</div></span>
    <span class="r"><span class="muted" style="font-size:11px">RS${better ? " ↑" : ""}</span><b class="${(b.rs ?? 0) >= 0 ? "pos" : "neg"}">${fmt(b.rs, 1)}</b></span></a>`;
}
async function viewBaskets(v) {
  const P = (SUM.baskets || []).slice().sort((a, b) => bOrder(a) - bOrder(b) || (b.rs ?? -99) - (a.rs ?? -99));
  const mine = myBaskets();
  v.innerHTML = `<h1>바구니 (나만의 ETF)</h1>
    <p class="note">비슷한 종목을 같은 비중으로 묶어 지수처럼 본 거예요. 바구니도 종목처럼 단계·30주선·상대강도(RS)를 봐요. 바구니가 2단계 초기이고 RS가 플러스면, 그 안에서 바구니보다 강한 선두 종목을 찾아보세요.</p>
    <section class="card"><div class="row between"><h2>내가 만든 바구니</h2><button class="btn sm primary" id="bnew">새로 만들기</button></div>
      <div class="list" id="mylist">${mine.length ? mine.map(b => `<div class="item" data-cb="${esc(b.id)}"><span></span><span class="muted">${esc(b.name)} 계산 중…</span><span></span></div>`).join("") : `<p class="note">아직 없어요. '새로 만들기'로 티커를 넣거나, 아래 바구니를 열어 '복사해서 고치기'를 누르세요.</p>`}</div></section>
    <section class="card"><div class="row between"><h2>바구니 순위</h2><span class="tag good">★ ${P.filter(bStrong).length}개</span></div>
      <p class="note">단계 순(2→1→3→4), 같은 단계는 상대강도 순 · RS 옆 ↑는 4주 전보다 좋아짐</p>
      ${P.length ? `<div class="list">${P.map(b => basketItem(b, `#basket/p${b.i}`)).join("")}</div>` : `<div class="empty">아직 바구니 데이터가 없어요. 다음 데이터 갱신 뒤에 보여요.</div>`}</section>`;
  $("#bnew", v).onclick = () => basketSheet();
  for (const b of mine) {
    const el = v.querySelector(`[data-cb="${CSS.escape(b.id)}"]`);
    const B = await calcBasket(b);
    if (!el || !document.body.contains(el)) return;
    el.outerHTML = B ? basketItem(B, `#basket/c${b.id}`) : `<div class="item"><span></span><span>${esc(b.name)} · 데이터가 있는 종목이 없어요</span><span></span></div>`;
  }
}
async function findBasket(key) {
  if (!key) return null;
  if (key[0] === "p") { const b = (SUM.baskets || []).find(x => "p" + x.i === key); if (!b) return null; const td = await loadT(b.f); return { ...b, w: td.w, t: b.name }; }
  const c = myBaskets().find(x => "c" + x.id === key);
  return c ? calcBasket(c) : null;
}
async function viewBasket(v, key) {
  v.innerHTML = `<div class="empty">바구니 계산 중…</div>`;
  let B = null; try { B = await findBasket(key); } catch (e) { }
  if (!B) { v.innerHTML = `<div class="empty">바구니를 찾지 못했어요. <a href="#baskets">바구니 목록</a></div>`; return; }
  const held = new Set(store.get().holdings.map(h => h.t));
  const mem = B.mem || [], n = mem.length;
  const row = (m, i) => { const [t, sc, st, ext, r13, rel, rel26, sg, cap] = m;
    return `<tr><td class="l"><a href="#stock/${encodeURIComponent(t)}" class="mono" style="font-weight:800">${esc(t)}</a>${held.has(t) ? ` <span class="pill st2">보유</span>` : ""}${cap === "소형" ? ` <b class="capt">소형</b>` : ""}${sg ? ` <span class="pill st2">${esc(sg)}</span>` : ""}${n >= 4 && i < 2 && (rel ?? 0) > 0 ? ` <span class="tag good">끌고 감</span>` : n >= 4 && i >= n - 2 && (rel ?? 0) < 0 ? ` <span class="tag">처짐</span>` : ""}</td>
      <td><b>${sgn(rel)}</b></td><td>${sgn(r13)}</td><td>${sc ?? "–"}</td><td>${st ? pill(st) : "–"}</td><td>${pct(ext)}</td><td>${sgn(rel26)}</td></tr>`; };
  v.innerHTML = `<div class="row between"><a class="btn sm" href="#baskets">‹ 바구니</a>${B.custom ? `<span class="btns"><button class="btn sm" id="bedit">고치기</button><button class="btn sm danger" id="bdel">삭제</button></span>` : `<button class="btn sm" id="bcopy">복사해서 고치기</button>`}</div>
  <section class="card">
    <div class="row between" style="align-items:flex-start"><div style="min-width:0"><h1>${esc(B.name)}</h1><div class="muted" style="font-size:13px">${n}종목 같은 비중${B.custom ? " · 내가 만든 바구니" : ""}</div>
      <div class="row" style="margin-top:6px">${pill(B.stage, B.label)}${bStrong(B) ? `<span class="pill st2">★ 2단계 초기 + RS 플러스</span>` : ""}</div></div></div>
    <div class="kv">
      <div><span>30주선 이격</span><b>${pct(B.ext)}</b></div>
      <div><span>30주선 기울기</span><b>${pct(B.slope)}</b><small>10주 변화</small></div>
      <div><span>상대강도 RS</span><b class="${(B.rs ?? 0) >= 0 ? "pos" : "neg"}">${fmt(B.rs, 1)}</b><small>4주 전 ${fmt(B.rs4, 1)}</small></div>
      <div><span>4주</span><b>${sgn(B.r4)}</b></div><div><span>13주</span><b>${sgn(B.r13)}</b></div><div><span>26주</span><b>${sgn(B.r26)}</b></div>
    </div>
    <div class="seg" role="group">${[[52, "1년"], [104, "2년"], [156, "3년"]].map(([k, l]) => `<button data-wk="${k}" aria-pressed="${k === chartWeeks}">${l}</button>`).join("")}</div>
    <div><div class="chartinfo"></div><div class="chartbox" id="chart"></div></div>
    <p class="note"><span style="color:var(--ma)">━</span> 30주선 · 회색 막대는 종목 거래대금 합($) · 시작 100 · RS는 S&P500 대비</p>
  </section>
  <section class="card"><h3>바구니 안 종목 순위</h3>
    <p class="note">'바구니 대비'는 최근 13주 수익률에서 바구니 13주 수익률을 뺀 값(%p)이에요. 플러스면 바구니를 끌고 가는 종목, 마이너스면 처지는 종목. 살 때는 바구니보다 강한 종목 + 80점 이상.</p>
    <div class="tw"><table><thead><tr><th class="l">종목</th><th>바구니 대비</th><th>13주</th><th>점수</th><th>단계</th><th>이격</th><th>26주 대비</th></tr></thead>
    <tbody>${mem.map(row).join("")}</tbody></table></div>
    ${B.miss?.length ? `<p class="note">데이터가 없어 빠진 종목: ${B.miss.map(esc).join(", ")}</p>` : ""}
  </section>`;
  const box = $("#chart", v), td = { t: B.name, w: B.w }, view = { n: chartWeeks, end: null };
  const draw = () => { drawChart(box, td, view); v.querySelectorAll("[data-wk]").forEach(x => x.setAttribute("aria-pressed", view.end == null && Math.round(view.n) === +x.dataset.wk)); };
  draw(); bindChartZoom(box, td, view, draw);
  v.querySelectorAll("[data-wk]").forEach(b => b.onclick = () => { chartWeeks = +b.dataset.wk; view.n = chartWeeks; view.end = null; draw(); });
  window.onresize = () => { if (document.body.contains(box)) draw(); };
  const cb = $("#bcopy", v); if (cb) cb.onclick = () => basketSheet({ name: B.name + " (내 것)", tickers: B.tickers || mem.map(m => m[0]) }, true);
  const eb = $("#bedit", v); if (eb) eb.onclick = () => basketSheet(myBaskets().find(x => x.id === B.id));
  const db = $("#bdel", v); if (db) db.onclick = () => confirmSheet(`'${B.name}' 바구니를 삭제할까요?`, () => { const d = store.get(); d.baskets = myBaskets().filter(x => x.id !== B.id); store.save(); go("#baskets"); });
}
function basketSheet(b, copy) {
  const edit = b && !copy ? b : null;
  openSheet(`<h2>${edit ? "바구니 고치기" : "새 바구니"}</h2>
    <form class="form" id="bf2">
      <label>이름<input id="b_name" required maxlength="30" value="${esc(b?.name || "")}" placeholder="예: 내 AI 반도체"></label>
      <label>티커 (띄어쓰기나 쉼표로 구분, 2~20개)<textarea id="b_tk" rows="3" style="border:1px solid var(--line);background:var(--bg);border-radius:10px;padding:10px;font-size:16px;color:var(--fg);font-family:var(--mono);text-transform:uppercase">${esc((b?.tickers || []).join(" "))}</textarea></label>
      <p class="note" id="b_err" style="color:var(--s4)"></p>
      <div class="btns"><button class="btn primary" type="submit">저장</button><button class="btn" type="button" id="b_cancel">취소</button></div>
      <p class="note">앱 데이터에 있는 종목만 넣을 수 있어요(종목 화면에서 검색되는 종목). 이 휴대폰에만 저장되고 백업 파일에 같이 들어가요.</p>
    </form>`, sh => {
    $("#b_cancel", sh).onclick = closeSheet;
    $("#bf2", sh).onsubmit = e => {
      e.preventDefault();
      const name = $("#b_name", sh).value.trim(), tk = [...new Set($("#b_tk", sh).value.toUpperCase().split(/[\s,]+/).filter(Boolean))];
      const known = new Set(SUM.index.map(x => x.t)), bad = tk.filter(t => !known.has(t));
      if (!name) { $("#b_err", sh).textContent = "이름을 넣으세요."; return; }
      if (bad.length) { $("#b_err", sh).textContent = `앱 데이터에 없는 종목: ${bad.join(", ")} · 빼고 저장하세요 (my_tickers.txt에 추가하면 다음 갱신부터 생겨요).`; return; }
      if (tk.length < 2 || tk.length > 20) { $("#b_err", sh).textContent = "종목은 2~20개로 넣으세요."; return; }
      const d = store.get(); d.baskets = myBaskets();
      const id = edit ? edit.id : uid();
      if (edit) d.baskets = d.baskets.map(x => x.id === id ? { ...x, name, tickers: tk } : x); else d.baskets.push({ id, name, tickers: tk });
      store.save(); closeSheet(); toast("바구니를 저장했어요"); go(`#basket/c${id}`);
    };
  });
}

/* ---------- 보유 경고 ---------- */
/* 사용자 규칙: 개별 종목 최대 6개, 업종당 1종목(같은 바구니도 1종목), 지수(QQQ·VOO) 50% 이상, 현금 20% 유지 */
const INDEX_T = new Set(["QQQ", "VOO", "SPY", "QQQM", "IVV", "SPLG"]);
const CASH_MIN = 20, INDEX_MIN = 50;
async function lastClose(t) { try { const td = await loadT(t); return td.w[td.w.length - 1][W.c]; } catch (e) { return null; } }
async function portfolioMix() {
  const d = store.get(), s = d.settings, rows = [];
  let idx = 0, idxMiss = [];
  for (const h of d.holdings) {
    try {
      const td = await loadT(h.t), close = td.w[td.w.length - 1][W.c], val = toKRW(close * h.shares, h.t);
      if (INDEX_T.has(h.t)) idx += val; else rows.push({ h, td, close, val, sector: td.sector || null });
    } catch (e) { if (!INDEX_T.has(h.t)) rows.push({ h, td: null, close: null, val: 0, sector: null }); }
  }
  for (const [t, n] of [["QQQ", +s.qqqShares || 0], ["VOO", +s.vooShares || 0]]) {
    if (!n) continue;
    const px = await lastClose(t);
    if (px == null) idxMiss.push(t); else idx += toKRW(px * n, t);
  }
  const stk = rows.reduce((a, r) => a + r.val, 0), cash = s.cash == null || s.cash === "" ? null : +s.cash;
  const total = stk + idx + (cash || 0);
  return { rows, stk, idx, cash, total, idxMiss, cashPct: cash != null && total > 0 ? cash / total * 100 : null, idxPct: total > 0 ? idx / total * 100 : null };
}
/* 같은 업종·바구니로 묶이는 보유 종목 */
function groupsOf(rows) {
  const sec = {}, bk = {};
  for (const r of rows) {
    if (r.sector) (sec[r.sector] = sec[r.sector] || []).push(r.h.t);
    for (const b of basketsOf(r.h.t)) (bk[b.name] = bk[b.name] || []).push(r.h.t);
  }
  return { sec, bk };
}
async function holdWarnings(M) {
  M = M || await portfolioMix();
  const s = store.get().settings, max = +s.maxPos || 6, out = [];
  if (M.rows.length > max) out.push(`개별 종목 ${M.rows.length}개 · 최대 ${max}개를 넘었어요`);
  const G = groupsOf(M.rows);
  for (const [k, ts] of Object.entries(G.sec)) if (ts.length >= 2) out.push(`같은 업종 ${ts.length}개: ${k} (${ts.join(", ")}) · 업종당 1종목`);
  for (const [k, ts] of Object.entries(G.bk)) if (ts.length >= 2) out.push(`같은 바구니 ${ts.length}개: ${k} (${ts.join(", ")})`);
  if (M.cashPct != null && M.cashPct < CASH_MIN) out.push(`현금 ${M.cashPct.toFixed(0)}% · ${CASH_MIN}% 미만`);
  if (M.cash != null && M.idxPct != null && M.idxPct < INDEX_MIN) out.push(`지수(QQQ·VOO) ${M.idxPct.toFixed(0)}% · ${INDEX_MIN}% 미만`);
  return { out, M, setup: M.cash == null };
}
/* 새로 살 종목이 규칙과 겹치는지: 업종·바구니 중복, 종목 수, 현금 */
function buyConflicts(t, sector, M) {
  const s = store.get().settings, max = +s.maxPos || 6, v = [];
  if (M.rows.some(r => r.h.t === t)) return ["이미 보유"];
  if (M.rows.length >= max) v.push(`종목 수 ${M.rows.length}/${max} · 빈자리 없음`);
  const sameSec = sector ? M.rows.filter(r => r.sector === sector).map(r => r.h.t) : [];
  if (sameSec.length) v.push(`같은 업종 보유: ${sameSec.join(", ")}`);
  const mb = basketsOf(t).map(b => b.name);
  const sameB = M.rows.filter(r => basketsOf(r.h.t).some(b => mb.includes(b.name))).map(r => r.h.t).filter(x => !sameSec.includes(x));
  if (sameB.length) v.push(`같은 바구니 보유: ${sameB.join(", ")}`);
  if (M.cashPct != null && M.cashPct < CASH_MIN) v.push(`현금 ${M.cashPct.toFixed(0)}% · 지수(QQQ·VOO)를 팔아 마련`);
  return v;
}
function warnCard(W_, title = "보유 경고") {
  const { out, M, setup } = W_;
  const mix = M.total > 0 && !setup ? `<div class="kv"><div><span>개별 종목</span><b>${M.rows.length}개</b><small>${Math.round(M.stk / M.total * 100)}%</small></div><div><span>지수 QQQ·VOO</span><b class="${M.idxPct < INDEX_MIN ? "neg" : ""}">${M.idxPct.toFixed(0)}%</b><small>${INDEX_MIN}% 이상</small></div><div><span>현금</span><b class="${M.cashPct < CASH_MIN ? "neg" : ""}">${M.cashPct.toFixed(0)}%</b><small>${CASH_MIN}% 유지</small></div></div>` : "";
  return `<h2>${title}</h2>${mix}
    ${out.length ? out.map(x => `<div class="warn">${esc(x)}</div>`).join("") : `<div class="ok">종목 수·업종·바구니${setup ? "" : "·현금"} 모두 규칙 안이에요</div>`}
    ${setup ? `<p class="note">설정에서 현금(원)과 QQQ·VOO 수량을 넣으면 현금 20%·지수 50% 비중도 점검해요. <a href="#settings">설정</a></p>` : ""}
    ${M.idxMiss.length ? `<p class="note">${M.idxMiss.join(", ")} 시세가 아직 없어 지수 비중에서 빠졌어요(다음 갱신부터 계산).</p>` : ""}`;
}

/* ---------- 관심 종목 (돌파선 직접 지정) ---------- */
/* ---------- 사고 싶어 (FOMO 점검) ---------- */
/* 사용자 규칙: 80점+ · 이격 15% 미만 · 2단계 · 추격 한도 안 · 업종당 1종목. 통과하면 추천 수량, 아니면 관심 추가를 권함 */
function fomoSheet(t0 = "") {
  openSheet(`<h2>사고 싶은 종목 점검</h2>
    <form class="form" id="ff"><label>티커<input id="ff_t" autocapitalize="characters" autocomplete="off" maxlength="12" value="${esc(t0)}" placeholder="예: PANW"></label>
      <div class="btns"><button class="btn primary" type="submit">규칙 점검</button><button class="btn" type="button" id="ff_x">닫기</button></div></form>
    <div id="ff_out"></div>`, sh => {
    $("#ff_x", sh).onclick = closeSheet;
    $("#ff", sh).onsubmit = async e => {
      e.preventDefault();
      const t = $("#ff_t", sh).value.trim().toUpperCase(), out = $("#ff_out", sh);
      if (!t) return;
      out.innerHTML = `<p class="note">${esc(t)} 불러오는 중…</p>`;
      let td; try { td = await loadT(t); } catch (err) { out.innerHTML = `<div class="warn">${esc(t)} 데이터가 없어요. S&P500·나스닥100·중소형 목록에 있는 종목만 점검할 수 있어요.</div>`; return; }
      out.innerHTML = await fomoResult(td);
      const wb = $("#ff_w", out); if (wb) wb.onclick = () => watchSheet(td.t, lineOf(td));
      out.querySelectorAll("[data-close]").forEach(x => x.addEventListener("click", closeSheet));
    };
    if (t0) $("#ff", sh).requestSubmit();
  });
}
async function fomoResult(td) {
  if (td.score == null) return `<div class="warn">${esc(td.t)}는 지수·업종 ETF라 점수가 없어요. 지수는 시장 4단계나 반등 실패 신호 때만 팔고, 사는 건 비중 규칙(지수 50%+)대로 해요.</div>`;
  const s = store.get().settings, { entry, stop } = entryStop(td);
  const chk = [
    [`점수 ${BUY_SCORE}점 이상`, td.score >= BUY_SCORE, `${Math.round(td.score)}점`],
    [`이격 ${EXT_MAX}% 미만`, num(td.ext) != null && td.ext < EXT_MAX, `30주선 ${pct(td.ext)}`],
    ["2단계", td.stage === 2, td.label || "–"],
    ["시장 4단계 아님", !(SUM && SUM.worst === 4), SUM ? Object.values(SUM.market || {}).filter(Boolean).map(m => m.label).join(" · ") : "–"],
    ["추격 한도 안", !/추격 한도 넘음|되돌림 기다림/.test(td.bkStatus || ""), td.bkStatus || "신호 없음"],
    ["매수 신호 있음", !!td.signal, td.kind || td.signal || "돌파·풀백 신호 없음"],
  ];
  let conf = [];
  if (!INDEX_T.has(td.t)) { try { conf = buyConflicts(td.t, td.sector, await portfolioMix()); } catch (e) { conf = []; } }
  const extra = ruleCheck(td).filter(x => !/^점수|^2단계 아님|^시장 4단계|^과열/.test(x));
  const ok = chk.every(c => c[1]) && !extra.length && !conf.some(x => /이미 보유|빈자리 없음|같은 업종/.test(x));
  const q = ok ? orderQty(td.t, entry, stop, s) : null;
  return `<section class="card"><div class="row between"><h3 class="mono">${esc(td.t)}</h3><span class="tag ${ok ? "good" : ""}">${ok ? "살 수 있어요" : "지금은 아니에요"}</span></div>
    <div class="list">${chk.map(([n, p, why]) => `<div class="item"><b style="color:var(${p ? "--s2" : "--s4"})">${p ? "✓" : "✗"}</b><span style="min-width:0">${esc(n)}<div class="n">${esc(why)}</div></span></div>`).join("")}</div>
    ${extra.length ? `<div class="warn">그 밖의 규칙: ${extra.map(esc).join(" · ")}</div>` : ""}
    ${conf.length ? `<div class="warn">보유 규칙: ${conf.map(esc).join(" · ")}</div>` : ""}
    ${ok ? `<div class="ok">매수가 ${fmt(entry)} · 손절 ${fmt(stop)} (${pct((stop / entry - 1) * 100)}) → <b>추천 ${q ?? "–"}주</b><br>손절 시 계좌의 ${s.riskPct}%만 잃는 수량이에요. 줄이지도 늘리지도 말고 이대로 사세요.</div>
      <div class="btns"><a class="btn primary" href="#stock/${encodeURIComponent(td.t)}" data-close>종목 화면에서 매수 기록</a></div>`
    : `<p class="note">놓친 것 같아도 규칙 밖 자리예요. 다음 좋은 자리는 또 와요. 관심 종목에 넣어두면 돌파선 위로 금요일 종가가 마감할 때 주간 점검표에 떠요.${td.bkLine ? ` (돌파선 ${fmt(td.bkLine)})` : ""}</p>
      <div class="btns"><button class="btn primary" id="ff_w">관심 종목에 넣기</button><a class="btn" href="#stock/${encodeURIComponent(td.t)}" data-close>차트 보기</a></div>`}
  </section>`;
}
/* 수량 습관: 매수 기록의 실제 수량 ÷ 그때 규칙 수량(recQty). 보유 + 매도 거래 (같은 매수는 한 번만) */
function qtyHabit() {
  const d = store.get(), seen = new Set(), rows = [];
  for (const r of [...d.holdings, ...d.trades]) {
    if (!(r.recQty > 0)) continue;
    const k = r.t + "|" + r.buyDate + "|" + r.buyPrice; if (seen.has(k)) continue; seen.add(k);
    const sh = d.trades.filter(x => x.t === r.t && x.buyDate === r.buyDate && x.buyPrice === r.buyPrice).reduce((a, x) => a + x.shares, 0)
      + d.holdings.filter(x => x.t === r.t && x.buyDate === r.buyDate && x.buyPrice === r.buyPrice).reduce((a, x) => a + x.shares, 0);
    rows.push({ t: r.t, d: r.buyDate, n: sh, q: r.recQty, ratio: sh / r.recQty });
  }
  return rows.sort((a, b) => b.d.localeCompare(a.d));
}
function qtyHabitCard() {
  const R = qtyHabit();
  if (!R.length) return `<section class="card"><h3>수량 습관</h3><p class="note">앞으로 매수 기록을 하면 그때의 규칙 수량을 같이 저장해서, 내가 덜 사는지 더 사는지 보여줘요.</p></section>`;
  const under = R.filter(r => r.ratio < 0.7).length, over = R.filter(r => r.ratio > 1.3).length, avgR = R.reduce((a, r) => a + r.ratio, 0) / R.length;
  return `<section class="card"><h3>수량 습관</h3>
    <div class="kv"><div><span>규칙 수량 대비 평균</span><b class="${avgR < 0.7 || avgR > 1.3 ? "neg" : "pos"}">${Math.round(avgR * 100)}%</b></div>
      <div><span>덜 산 매수 (70% 미만)</span><b>${under}건</b></div><div><span>더 산 매수 (130% 초과)</span><b>${over}건</b></div></div>
    <div class="list">${R.slice(0, 8).map(r => `<div class="item"><span class="mono" style="font-weight:800">${esc(r.t)}</span><span class="muted" style="font-size:12px">${esc(r.d)}</span><span class="r"><b>${fmt(r.n, 4)} / ${r.q}주</b><span class="muted" style="font-size:11px">${Math.round(r.ratio * 100)}%</span></span></div>`).join("")}</div>
    <p class="note">좋은 자리에서 겁나서 덜 사고, 오른 뒤 FOMO로 쫓아가는 습관을 숫자로 보는 칸이에요. 100% 근처가 목표.</p></section>`;
}
const watchList = () => store.get().watch || [];
const lineOf = c => num(c.bkLine) ?? (num(c.bkBuy) ? c.bkBuy / 1.005 : null);
function watchSheet(t, line, note) {
  const ex = watchList().find(x => x.t === t);
  openSheet(`<h2>관심 종목 · <span class="mono">${esc(t)}</span></h2>
    <form class="form" id="wf">
      <label>돌파선 (금요일 종가가 이 위면 월요일 시가 매수 대상)<input id="w_line" type="number" step="any" inputmode="decimal" value="${esc(ex?.line ?? (line ? (+line).toFixed(2) : ""))}" placeholder="비우면 앱이 계산한 돌파선"></label>
      <label>메모<input id="w_note" maxlength="60" value="${esc(ex?.note ?? note ?? "")}" placeholder="예: 돌파 후 되돌림 대기"></label>
      <div class="btns"><button class="btn primary" type="submit">저장</button>${ex ? `<button class="btn danger" type="button" id="w_del">관심 해제</button>` : ""}<button class="btn" type="button" id="w_cancel">취소</button></div>
    </form>`, sh => {
    $("#w_cancel", sh).onclick = closeSheet;
    const del = $("#w_del", sh); if (del) del.onclick = () => { const d = store.get(); d.watch = watchList().filter(x => x.t !== t); store.save(); closeSheet(); toast("관심 해제했어요"); route(); };
    $("#wf", sh).onsubmit = e => {
      e.preventDefault();
      const d = store.get(), l = num($("#w_line", sh).value), rec = { t, line: l, note: $("#w_note", sh).value.trim(), added: ex?.added || today() };
      d.watch = ex ? watchList().map(x => x.t === t ? rec : x) : [...watchList(), rec];
      store.save(); closeSheet(); toast("관심 종목에 저장했어요"); route();
    };
  });
}

/* ---------- 화면: 주간 점검표 ---------- */
/* 금요일 주봉 종가 기준: 보유 종목 손절선 거리 + 월요일 시가 매수 대상(금요일 종가가 돌파선 위).
   매수는 80점+ · 이격 15% 미만 · 지정가 상한 돌파선 +3% (월요일 시가 매수가 장중 스톱과 비슷하거나 약간 나음 · 백테스트) */
const CHASE_LIM = 3, EXT_MAX = 15;
async function weekCheck() {
  const d = store.get(), s = d.settings;
  await loadExtra();
  const W_ = await holdWarnings(), M = W_.M;
  const hold = [];
  for (const r of M.rows) {
    if (!r.td) { hold.push({ t: r.h.t, nodata: true }); continue; }
    const st = holdStatus(r.td, r.h), close = st.close, stop = st.stop, dist = (close - stop) / close * 100;
    const act = r.td.stage === 4 ? ["매도", "4단계", "st4"] : close < stop ? ["매도", "종가 < 손절선", "st4"] : dist < 5 ? ["주의", "손절선 5% 안", "st3"] : r.td.stage === 3 ? ["유지", "3단계 · 지켜보기", "st3"] : ["유지", "", "st2"];
    hold.push({ t: r.h.t, close, stop, dist, stage: r.td.stage, label: r.td.label, act, shares: r.h.shares, earn: earnOf(r.h.t) });
  }
  const ord = h => h.nodata ? 3 : h.act[0] === "매도" ? 0 : h.act[0] === "주의" ? 1 : 2;
  hold.sort((a, b) => ord(a) - ord(b) || (a.dist ?? 999) - (b.dist ?? 999));
  const idx = Object.entries({ QQQ: "QQQ", VOO: "SPY" }).map(([t, k]) => ({ t, k, x: SUM.exitSig?.[k] })).filter(o => o.x);
  // 월요일 시가 매수 대상: 80점+ 돌파 신호(대·중형) + 관심 종목, 금요일 종가가 돌파선 위
  const heldT = new Set(d.holdings.map(h => h.t)), seen = new Set(), buys = [], waits = [];
  const judge = (t, n, sector, line, close, score, ext, cap, src, stopPx, note, rt) => {
    if (line == null || close == null) return;
    const over = (close / line - 1) * 100, v = [];
    if (rt && over > CHASE_LIM) { waits.push({ t, n, line, close, over, score, src, note: `이미 돌파 · ${fmt(line * (1 + CHASE_LIM / 100))} 이하 되돌림 기다림` }); return; }
    if (close <= line && !(rt && close > (stopPx ?? 0))) { waits.push({ t, n, line, close, over, score, src, note }); return; }
    if (SUM.worst === 4) v.push("시장 4단계");
    if (score == null || score < BUY_SCORE) v.push(`점수 ${score ?? "–"} (${BUY_SCORE} 미만)`);
    if (ext != null && ext >= EXT_MAX) v.push(`이격 ${Math.round(ext)}% (${EXT_MAX}% 이상)`);
    if (over > CHASE_LIM) v.push(`돌파선 +${over.toFixed(1)}% · 추격 금지`);
    if (cap === "소형") v.push("소형주");
    v.push(...buyConflicts(t, sector, M));
    const limit = line * (1 + CHASE_LIM / 100), stop = stopPx ?? close * 0.95;
    const e = earnOf(t), info = [e && e.n <= EARN_WARN ? `실적 발표 ${e.n}일 뒤 (${e.d})` : "", raiseOf(t) ? `⚠ 증자 공시 ${raiseOf(t)[0][0]}` : ""].filter(Boolean);
    buys.push({ t, n, line, close, over, score, ext, src, note: [note, ...info].filter(Boolean).join(" · "), v, limit, limit2: line * 1.02, stop, qty: orderQty(t, Math.min(close, limit), stop, s) });
  };
  for (const w of watchList()) {
    if (heldT.has(w.t)) continue;
    seen.add(w.t);          // 관심 종목은 내가 정한 돌파선이 먼저
    let td = null; try { td = await loadT(w.t); } catch (e) { }
    if (!td) { waits.push({ t: w.t, n: "", line: w.line, close: null, src: "관심", note: "데이터 없음" }); continue; }
    const line = num(w.line) ?? lineOf(td), close = td.w[td.w.length - 1][W.c];
    const en = Math.min(close, (line || close) * (1 + CHASE_LIM / 100));      // 월요일 시가 매수 → 손절 -5% (소형주는 ATR×2까지)
    judge(w.t, td.name, td.sector, line, close, td.score, td.ext, td.cap, "관심", td.small && td.atr ? Math.min(en * 0.95, en - 2 * td.atr) : en * 0.95, w.note);
  }
  for (const c of SUM.candidates.filter(c => c.signal === "돌파" && c.score >= BUY_SCORE && c.cap !== "소형" && !heldT.has(c.t) && !seen.has(c.t)))
    judge(c.t, c.n, c.s, lineOf(c), c.close, c.score, c.ext, c.cap, isRt(c) ? `${BUY_SCORE}점+ 돌파선 되돌림` : `${BUY_SCORE}점+ 돌파`, c.bkStop, "", isRt(c));
  buys.sort((a, b) => a.v.length - b.v.length || (b.score ?? 0) - (a.score ?? 0));
  waits.sort((a, b) => (b.over ?? -99) - (a.over ?? -99));
  const near = SUM.candidates.filter(c => c.signal === "돌파" && c.score >= BUY_SCORE && c.cap !== "소형" && !heldT.has(c.t) && (c.bkStatus === "돌파 대기" || c.bkStatus === "돌파함 · 되돌림 기다림")).length;
  return { W_, hold, idx, buys, waits, s, near };
}
function checkText(C) {
  const L = [`[주간 점검표] ${SUM.lastBar || ""} 주 · 금요일 종가 기준`];
  L.push("", "■ 보유 종목 손절선");
  C.hold.forEach(h => L.push(h.nodata ? `- ${h.t}: 데이터 없음` : `- ${h.t} ${fmt(h.close)} · 손절 ${fmt(h.stop)} (${h.dist < 0 ? "이탈" : pct(-h.dist)}) → ${h.act[0]}${h.act[1] ? " (" + h.act[1] + ")" : ""}`));
  if (!C.hold.length) L.push("- 없음");
  C.idx.forEach(o => L.push(`- ${o.t}: ${o.x.out ? "매도 신호 (4단계·반등 실패)" : "유지"}`));
  const ok = C.buys.filter(b => !b.v.length), no = C.buys.filter(b => b.v.length);
  L.push("", "■ 월요일 시가 매수 대상");
  ok.forEach(b => L.push(`- ${b.t} (${b.src} · ${b.score ?? "–"}점) 돌파선 ${fmt(b.line)} · 금요일 ${fmt(b.close)} · 지정가 상한 ${fmt(b.limit)} · ${b.qty ?? "–"}주 · 손절 ${fmt(b.stop)}`));
  if (!ok.length) L.push("- 없음");
  if (no.length) { L.push("", "■ 돌파했지만 규칙상 보류"); no.forEach(b => L.push(`- ${b.t}: ${b.v.join(" · ")}`)); }
  if (C.W_.out.length) { L.push("", "■ 보유 경고"); C.W_.out.forEach(x => L.push("- " + x)); }
  return L.join("\n");
}
async function viewCheck(v) {
  v.innerHTML = `<h1>주간 점검표</h1><div class="muted">계산 중…</div>`;
  const C = await weekCheck();
  if (!document.body.contains(v)) return;
  const ok = C.buys.filter(b => !b.v.length), no = C.buys.filter(b => b.v.length);
  const buyItem = b => `<a class="item wrapn" href="#stock/${encodeURIComponent(b.t)}">${ring(b.score, 42)}
    <span style="min-width:0"><b class="mono">${esc(b.t)}</b> <span class="pill ${b.src === "관심" ? "st1" : "st2"}">${esc(b.src)}</span>
      <div class="n">돌파선 <b>${fmt(b.line)}</b> · 금요일 종가 <b>${fmt(b.close)}</b> (${pct(b.over)}) · 이격 ${pct(b.ext)}</div>
      ${b.v.length ? `<div class="n" style="color:var(--s4)">${b.v.map(esc).join(" · ")}</div>`
        : `<div class="n">월요일 시가 매수 · 지정가 상한 <b>${fmt(b.limit2)}~${fmt(b.limit)}</b> (돌파선 +2~3%) · <b>${b.qty ?? "–"}주</b></div><div class="n">손절: 금요일 종가 <b style="color:var(--s4)">${fmt(b.stop)}</b> 아래면 매도</div>`}
      ${b.note ? `<div class="n muted">${esc(b.note)}</div>` : ""}</span><span></span></a>`;
  v.innerHTML = `<div class="row between"><h1>주간 점검표</h1><button class="btn sm" id="cshare">보내기·복사</button></div>
  <p class="note">${esc(SUM.lastBar || "")} 주 · 금요일 주봉 종가 기준. 매도는 손절선·4단계·반등 실패 신호만, 점수 하락으로는 팔지 않아요.</p>
  ${SUM.weekComplete ? "" : `<div class="warn">이번 주봉이 아직 확정되지 않았어요(주중 데이터). 금요일 미국장 마감 뒤 토요일에 다시 보세요.</div>`}
  ${SUM.worst === 4 ? `<div class="warn">시장 4단계: 신규 매수 없음, 지수도 매도</div>` : SUM.worst === 3 ? `<div class="warn">시장 3단계: 새 매수는 조심 (점수에 -10 반영됨)</div>` : ""}
  <section class="card"><h2>1. 보유 종목 손절선</h2>
    ${C.hold.length ? `<div class="tw"><table><thead><tr><th class="l">종목</th><th>금요일 종가</th><th>손절선</th><th>거리</th><th>단계</th><th class="l">판단</th></tr></thead><tbody>
      ${C.hold.map(h => h.nodata ? `<tr><td class="l mono">${esc(h.t)}</td><td colspan="5" class="l muted">데이터 없음</td></tr>` : `<tr><td class="l"><a class="mono" style="font-weight:800" href="#stock/${encodeURIComponent(h.t)}">${esc(h.t)}</a></td><td>${fmt(h.close)}</td><td style="color:var(--s4)">${fmt(h.stop)}</td><td><b class="${h.dist < 5 ? "neg" : ""}">${h.dist < 0 ? "이탈" : pct(-h.dist)}</b></td><td>${pill(h.stage)}</td><td class="l" style="white-space:normal"><span class="pill ${h.act[2]}">${h.act[0]}</span>${h.act[1] ? `<div class="muted" style="font-size:11px">${esc(h.act[1])}</div>` : ""}${h.earn && h.earn.n <= EARN_WARN ? `<div style="font-size:11px;color:var(--s3);font-weight:700">실적 ${h.earn.n}일 뒤</div>` : ""}</td></tr>`).join("")}
    </tbody></table></div><p class="note">거리 = 손절선까지 얼마나 떨어져야 하는지(금요일 종가 기준). '이탈'은 금요일 종가가 손절선 아래 → 월요일 매도. 5% 안이면 '주의'. 손절선은 보유 화면의 '수정'에서 바꿔요.</p>` : `<p class="note">보유 종목이 없어요.</p>`}
    ${C.idx.map(o => `<div class="row between"><span><b class="mono">${o.t}</b> <span class="muted" style="font-size:12px">${o.t === "VOO" ? "S&P500(SPY) 기준 · " : ""}30주선 ${fmt(o.x.ma30)} · 종가 ${fmt(o.x.close)}</span></span><span class="pill ${o.x.out ? "st4" : "st2"}">${o.x.out ? "매도 신호" : "유지"}</span></div>`).join("")}
  </section>
  <section class="card"><h2>2. 월요일 시가 매수 대상 ${ok.length}</h2>
    <p class="note">금요일 종가가 돌파선 위인 ${BUY_SCORE}점+ 돌파 종목(대·중형)과 관심 종목. 이미 돌파한 종목은 새 돌파가를 잡지 않고 돌파선 +3% 이하로 되돌아왔을 때(손절선 위) 사요. 월요일 시가에 지정가로 사고, 상한은 돌파선 +2~3% (갭으로 그 위에서 열리면 안 삼).</p>
    ${ok.length ? `<div class="list">${ok.map(buyItem).join("")}</div>` : `<p class="note">이번 주는 규칙을 모두 통과한 대상이 없어요.</p>`}
    ${no.length ? `<h4>돌파했지만 규칙상 보류 ${no.length}</h4><div class="list">${no.map(buyItem).join("")}</div>` : ""}
    ${C.near ? `<p class="note">아직 돌파선 아래인 ${BUY_SCORE}점+ 후보 ${C.near}개는 금요일 종가가 돌파선 위로 마감하면 주간 점검표의 월요일 매수 대상에 나와요.</p>` : ""}
  </section>
  <section class="card"><div class="row between"><h2>3. 관심 종목</h2><a class="btn sm" href="#stock">종목 찾기</a></div>
    ${watchList().length ? `<div class="list">${watchList().map(w => { const x = C.waits.find(q => q.t === w.t), b = C.buys.find(q => q.t === w.t);
      return `<div class="item"><span class="pill ${b ? (b.v.length ? "st3" : "st2") : "st1"}">${b ? (b.v.length ? "보류" : "매수 대상") : "대기"}</span>
        <span style="min-width:0"><a class="mono" style="font-weight:800" href="#stock/${encodeURIComponent(w.t)}">${esc(w.t)}</a> <span class="muted" style="font-size:12px">돌파선 ${fmt(w.line ?? b?.line ?? x?.line)}${x && x.close != null ? ` · 종가 ${fmt(x.close)} (돌파선까지 ${pct((x.line / x.close - 1) * 100)})` : ""}</span>${w.note ? `<div class="n">${esc(w.note)}</div>` : ""}</span>
        <button class="btn sm" data-wedit="${esc(w.t)}">고치기</button></div>`; }).join("")}</div>`
      : `<p class="note">종목 화면에서 '관심 추가'를 누르고 돌파선을 넣어 두면, 금요일 종가가 그 위일 때 여기서 매수 대상으로 알려 줘요.</p>`}
  </section>
  <section class="card">${warnCard(C.W_, "4. 보유 경고")}</section>
  <p class="note">자동 계산이에요. 주문 전에 차트를 한 번 더 보세요. 투자 조언이 아니며 수익을 보장하지 않습니다.</p>`;
  v.querySelectorAll("[data-wedit]").forEach(b => b.onclick = () => watchSheet(b.dataset.wedit));
  $("#cshare", v).onclick = async () => {
    const text = checkText(C);
    try { if (navigator.share) { await navigator.share({ title: "주간 점검표", text }); return; } } catch (e) { if (e && e.name === "AbortError") return; }
    try { await navigator.clipboard.writeText(text); toast("점검표를 복사했어요"); } catch (e) { toast("복사하지 못했어요"); }
  };
}

/* ---------- 참고 정보: 회사 소개·실적 발표일·SEC (data/extra.json, desc.json) ---------- */
let EXTRA = null, DESC = null;
async function loadExtra() {
  if (EXTRA && DESC) return;
  const get = async (u, d) => { try { const r = await fetch(u); return r.ok ? await r.json() : d; } catch (e) { return d; } };
  [EXTRA, DESC] = await Promise.all([EXTRA || get(`data/extra.json?u=${encodeURIComponent(SUM?.updated || "")}`, {}), DESC || get("desc.json", {})]);
}
const daysTo = d => Math.round((new Date(d + "T00:00:00") - new Date(today() + "T00:00:00")) / 86400000);
const usd = x => x >= 1e6 ? `$${(x / 1e6).toFixed(1)}M` : x >= 1e3 ? `$${Math.round(x / 1e3)}K` : `$${Math.round(x)}`;
const EARN_WARN = 14;
function earnOf(t) { const d = EXTRA?.earn?.[t]; if (!d) return null; const n = daysTo(d); return n < 0 ? null : { d, n }; }
function raiseOf(t) { const r = EXTRA?.sec?.[t]?.raise; return r && r.length ? r : null; }
/* 종목 화면 '회사 소개·일정·공시' 카드 */
function infoCard(t) {
  const ko = DESC?.[t], en = EXTRA?.desc?.[t], e = earnOf(t), sec = EXTRA?.sec?.[t] || {}, ins = sec.ins;
  if (!ko && !en && !e && !sec.raise && !ins) return "";
  return `<section class="card"><h3>회사 소개 · 일정 · 공시</h3>
    ${ko ? `<p style="margin:0">${esc(ko)}</p>` : en ? `<p class="note" lang="en">${esc(en)} <span class="muted">(한국어 소개가 아직 없어 영어 자동 소개)</span></p>` : ""}
    ${e ? `<div class="${e.n <= EARN_WARN ? "warn" : "ok"}" style="font-weight:600">다음 실적 발표 ${esc(e.d)} (${e.n === 0 ? "오늘" : e.n + "일 뒤"})${e.n <= EARN_WARN ? " · 2주 안: 발표 주에는 갭이 커서 손절선보다 더 잃을 수 있어요" : ""}</div>` : ""}
    ${sec.raise ? `<div class="warn">⚠ 최근 증자 관련 공시: ${sec.raise.slice(0, 3).map(([d, f]) => `${esc(d)} ${esc(f)}`).join(" · ")}<br><span style="font-weight:500">S-3·S-1은 주식을 새로 팔 수 있게 등록하는 서류, 424B는 실제 발행 조건이에요. 주식 수가 늘어 주가가 눌릴 수 있어요. 시총 100억 달러 미만 종목만 표시하고, 채권 발행도 섞일 수 있으니 참고만.</span></div>` : ""}
    ${ins ? `<div class="${ins.buyN >= 2 ? "ok" : ""}" style="font-size:13px">내부자 장내 거래 (최근 90일): 매수 ${ins.buyN}명 ${ins.buy ? usd(ins.buy) : "–"} · 매도 ${ins.sell ? usd(ins.sell) : "–"}${ins.buyN >= 2 ? " · 여러 임원이 직접 삼(클러스터 매수)" : ""}
      <div class="muted" style="font-size:12px">${ins.last.slice(0, 4).map(x => `${esc(x[0])} ${esc(x[1])}${x[2] ? " (" + esc(x[2]) + ")" : ""} ${x[3] ? "매수 " + usd(x[3]) : ""}${x[4] ? " 매도 " + usd(x[4]) : ""}`).join("<br>")}</div></div>` : ""}
    <p class="note">참고용이에요 (SEC 공시·야후 자료, 매매 규칙에는 안 씀). 임원 매도는 세금·보상 때문인 경우가 많아 매수보다 의미가 약해요.</p></section>`;
}

/* ---------- 기록 붙여넣기 (키움 엑셀/CSV, 또는 Claude가 스크린샷에서 만든 텍스트) ---------- */
/* 체결: 날짜, 티커, 매수/매도, 수량, 가격 / 잔고: 티커, 보유수량, 매입가. 첫 줄이 제목이면 열 이름으로, 아니면 한 줄씩 알아서 읽음 */
const COLS = { date: /일자|날짜|체결일|거래일|date/i, t: /티커|종목코드|코드|심볼|symbol|ticker/i, name: /종목명|name/i, side: /구분|매매|매수.?매도|side|type/i,
  hold: /보유수량|잔고수량|보유/i, avg: /매입가|평균단가|매입단가|평균가|avg/i, qty: /^(체결)?수량$|qty|shares|quantity|체결수량|매매수량/i, price: /단가|가격|체결가|price/i };   // 평균단가가 '가격'으로 잡히지 않게 매입가를 먼저
const normDate = s => { const m = String(s).match(/(20\d\d)[.\-/년\s]*(\d{1,2})[.\-/월\s]*(\d{1,2})/); return m ? `${m[1]}-${m[2].padStart(2, "0")}-${m[3].padStart(2, "0")}` : null; };
const numOf = s => { const x = String(s ?? "").replace(/[,$₩원주\s]/g, ""); return x === "" || isNaN(+x) ? null : +x; };
const sideOf = s => /매수|buy|^b$/i.test(s) ? "buy" : /매도|sell|^s$/i.test(s) ? "sell" : null;
function tickerOf(s) {
  const x = String(s || "").trim().toUpperCase().replace(/^US/, "");
  if (SUM.index.some(i => i.t === x)) return x;
  const n = String(s || "").trim().toUpperCase();
  const hit = n.length >= 4 && SUM.index.find(i => (i.n || "").toUpperCase().startsWith(n));
  return hit ? hit.t : null;
}
function parseRecords(text) {
  const lines = text.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
  const split = l => l.includes("\t") ? l.split("\t") : l.includes(",") && !/^\d[\d,]*$/.test(l) ? l.split(",") : l.split(/\s+/);
  const out = { fills: [], hold: [], bad: [] };
  if (!lines.length) return out;
  const head = split(lines[0]).map(x => x.trim());
  const col = {}; Object.entries(COLS).forEach(([k, re]) => { const i = head.findIndex(h => re.test(h) && !Object.values(col).includes(head.indexOf(h))); if (i >= 0) col[k] = i; });
  const hasHead = Object.keys(col).length >= 2 && !normDate(lines[0]);
  for (const l of hasHead ? lines.slice(1) : lines) {
    const c = split(l).map(x => x.trim());
    let r = null;
    if (hasHead) {
      const t = tickerOf(c[col.t]) || tickerOf(c[col.name]);
      if (col.hold != null && col.date == null) { const q = numOf(c[col.hold]), a = numOf(c[col.avg]); if (t && q > 0 && a > 0) r = { kind: "hold", t, qty: q, avg: a }; }
      else { const d = normDate(c[col.date]), s = sideOf(c[col.side] || ""), q = numOf(c[col.qty]), p = numOf(c[col.price]); if (t && d && s && q > 0 && p > 0) r = { kind: "fill", date: d, t, side: s, qty: q, price: p }; }
    } else {
      const d = normDate(l), s = c.map(sideOf).find(Boolean), t = c.map(tickerOf).find(Boolean);
      const nums = c.filter(x => !normDate(x) && !tickerOf(x) && !sideOf(x)).map(numOf).filter(x => x != null && x > 0);
      if (t && d && s && nums.length >= 2) r = { kind: "fill", date: d, t, side: s, qty: nums[0], price: nums[1] };
      else if (t && !d && nums.length >= 2) r = { kind: "hold", t, qty: nums[0], avg: nums[1] };
    }
    if (!r) out.bad.push(l); else if (r.kind === "hold") out.hold.push(r); else out.fills.push(r);
  }
  return out;
}
function importSheet() {
  openSheet(`<h2>기록 붙여넣기</h2>
    <p class="note">키움 엑셀(체결내역·잔고)을 복사해 붙이거나, 체결내역 스크린샷을 Claude에게 보내 "앱 붙여넣기 형식으로" 바꿔 달라고 한 텍스트를 붙이세요. 이 휴대폰에만 저장돼요.</p>
    <p class="note mono">체결: 2026-09-01, ILMN, 매수, 10, 200<br>잔고: ILMN, 10, 200 (티커, 보유수량, 매입가)</p>
    <form class="form" id="impf"><textarea id="imp_t" rows="8" style="border:1px solid var(--line);background:var(--bg);border-radius:10px;padding:10px;font-size:14px;color:var(--fg);font-family:var(--mono)"></textarea>
      <div id="imp_prev" class="note"></div>
      <div class="btns"><button class="btn" type="button" id="imp_chk">읽어 보기</button><button class="btn primary" type="submit" id="imp_ok" disabled>저장</button><button class="btn" type="button" id="imp_x">취소</button></div></form>`, sh => {
    let P = null;
    $("#imp_x", sh).onclick = closeSheet;
    $("#imp_chk", sh).onclick = () => {
      P = parseRecords($("#imp_t", sh).value);
      $("#imp_prev", sh).innerHTML = `체결 <b>${P.fills.length}</b>건 · 잔고 <b>${P.hold.length}</b>종목${P.bad.length ? ` · 못 읽은 줄 <b class="neg">${P.bad.length}</b> (예: ${esc(P.bad[0].slice(0, 40))})` : ""}
        ${P.fills.slice(0, 5).map(f => `<br>${esc(f.date)} ${esc(f.t)} ${f.side === "buy" ? "매수" : "매도"} ${f.qty} × ${fmt(f.price)}`).join("")}
        ${P.hold.slice(0, 5).map(h => `<br>잔고 ${esc(h.t)} ${h.qty}주 · 매입가 ${fmt(h.avg)}`).join("")}
        ${P.hold.length ? `<br>잔고는 보유 화면에 반영돼요(이미 있는 종목은 수량·매입가만 바꿈, 새 종목 손절은 매입가 -5%로 넣으니 꼭 고치세요).` : ""}`;
      $("#imp_ok", sh).disabled = !(P.fills.length || P.hold.length);
    };
    $("#impf", sh).onsubmit = e => {
      e.preventDefault(); if (!P) return;
      const d = store.get(); d.fills = d.fills || [];
      const key = f => [f.date, f.t, f.side, f.qty, f.price].join("|"), have = new Set(d.fills.map(key));
      const add = P.fills.filter(f => !have.has(key(f)));
      d.fills.push(...add.map(f => ({ date: f.date, t: f.t, side: f.side, qty: f.qty, price: f.price })));
      for (const h of P.hold) {
        const ex = d.holdings.find(x => x.t === h.t);
        if (ex) { ex.shares = h.qty; ex.buyPrice = h.avg; }
        else d.holdings.push({ id: uid(), t: h.t, buyDate: today(), buyPrice: h.avg, initStop: +(h.avg * 0.95).toFixed(2), shares: h.qty, note: "붙여넣기", violations: [], scoreAtBuy: null });
      }
      store.save(); closeSheet(); toast(`체결 ${add.length}건${P.hold.length ? ` · 잔고 ${P.hold.length}종목` : ""} 저장했어요`); route();
    };
  });
}

/* ---------- 화면: 내 성적 비교 (내 계좌 vs 같은 날 같은 돈을 QQQ·SPY에) ---------- */
/* 매수할 때 계좌 안 현금(매도 대금)이 모자란 만큼을 '새로 넣은 돈'으로 보고, QQQ·SPY 쪽은 그 돈을 같은 주에 지수에 넣었다고 계산. 주봉 종가 · 달러 기준 */
function fillsFromJournal() {
  const d = store.get(), F = [];
  for (const h of d.holdings) F.push({ date: h.buyDate, t: h.t, side: "buy", qty: +h.shares, price: +h.buyPrice });
  for (const x of d.trades) { F.push({ date: x.buyDate, t: x.t, side: "buy", qty: +x.shares, price: +x.buyPrice }); F.push({ date: x.sellDate, t: x.t, side: "sell", qty: +x.shares, price: +x.sellPrice }); }
  return F;
}
async function perfCalc(F) {
  F = F.filter(f => f.date && f.qty > 0 && f.price > 0 && !isKRW(f.t)).sort((a, b) => a.date.localeCompare(b.date) || (a.side === "sell" ? -1 : 1));
  if (!F.length) return null;
  const [spy, qqq] = [await loadT("SPY"), await loadT("QQQ")];
  const cal = spy.w.map(r => r[W.d]), k0 = Math.max(0, weekIndex(spy.w, F[0].date));
  const px = {}, miss = new Set();
  for (const t of new Set(F.map(f => f.t))) { try { const td = await loadT(t); px[t] = new Map(td.w.map(r => [r[W.d], r[W.c]])); } catch (e) { miss.add(t); } }
  const qm = new Map(qqq.w.map(r => [r[W.d], r[W.c]])), sm = new Map(spy.w.map(r => [r[W.d], r[W.c]]));
  const sh = {}, last = {}; let cash = 0, dep = 0, qs = 0, ss = 0, idx = 1, prevV = 0, j = 0;
  const rows = [];
  while (j < F.length && weekIndex(spy.w, F[j].date) < k0) j++;
  for (let k = k0; k < cal.length; k++) {
    let nd = 0;
    while (j < F.length && weekIndex(spy.w, F[j].date) <= k) {
      const f = F[j++]; if (miss.has(f.t)) continue;
      const amt = f.qty * f.price; last[f.t] = f.price;
      if (f.side === "buy") { const use = Math.min(cash, amt); cash -= use; nd += amt - use; sh[f.t] = (sh[f.t] || 0) + f.qty; }
      else { const q = Math.min(f.qty, sh[f.t] || 0); sh[f.t] = (sh[f.t] || 0) - q; cash += q * f.price; }
    }
    const d = cal[k];
    dep += nd; qs += nd / qm.get(d); ss += nd / sm.get(d);
    let V = cash;
    for (const [t, n] of Object.entries(sh)) { if (!n) continue; const p = px[t]?.get(d); if (p) last[t] = p; V += n * (last[t] || 0); }
    if (prevV > 0) idx *= (V - nd) / prevV;
    prevV = V;
    rows.push({ d, V, Q: qs * qm.get(d), S: ss * sm.get(d), dep, idx });
  }
  const mdd = a => { let pk = -Infinity, m = 0; for (const x of a) { pk = Math.max(pk, x); m = Math.min(m, x / pk - 1); } return m * 100; };
  const twr = key => { const out = []; let ix = 1; rows.forEach((r, i) => { if (i) { const nd = r.dep - rows[i - 1].dep; if (rows[i - 1][key] > 0) ix *= (r[key] - nd) / rows[i - 1][key]; } out.push(ix); }); return out; };
  const L = rows[rows.length - 1];
  const st = key => ({ val: L[key], ret: (L[key] / L.dep - 1) * 100, mdd: mdd(key === "V" ? rows.map(r => r.idx) : twr(key)) });
  return { rows, miss: [...miss], n: F.length, my: st("V"), q: st("Q"), s: st("S"), dep: L.dep };
}
let perfKRW = false;
function perfChart(rows) {
  const Wd = 340, H = 180, k = perfKRW ? fxRate() : 1, all = rows.flatMap(r => [r.V, r.Q, r.S, r.dep]).map(x => x * k);
  const lo = Math.min(...all) * 0.97, hi = Math.max(...all) * 1.03, n = rows.length;
  const x = i => n > 1 ? i / (n - 1) * (Wd - 50) : 0, y = v => 8 + (hi - v * k) / (hi - lo || 1) * (H - 26);
  const line = (key, col, dash) => `<polyline points="${rows.map((r, i) => `${x(i).toFixed(1)},${y(r[key]).toFixed(1)}`).join(" ")}" fill="none" stroke="${col}" stroke-width="${key === "V" ? 2.4 : 1.6}"${dash ? ` stroke-dasharray="4 4"` : ""}/>`;
  const lab = v => perfKRW ? `${Math.round(v / 1e4).toLocaleString()}만` : `$${v >= 1e4 ? Math.round(v / 1e3) + "K" : Math.round(v)}`;
  return `<svg viewBox="0 0 ${Wd} ${H}" style="width:100%;height:auto" role="img" aria-label="내 계좌와 QQQ·SPY 비교">
    ${[0, 1, 2].map(g => { const v = lo + (hi - lo) * (g + 0.5) / 3; return `<line x1="0" x2="${Wd - 50}" y1="${y(v / k)}" y2="${y(v / k)}" stroke="var(--line)"/><text x="${Wd - 2}" y="${y(v / k) + 4}" text-anchor="end" font-size="10" fill="var(--muted)">${lab(v)}</text>`; }).join("")}
    ${line("dep", "var(--muted)", true)}${line("S", "var(--s1)")}${line("Q", "var(--ma)")}${line("V", "var(--s2)")}
    <text x="0" y="${H - 2}" font-size="10" fill="var(--muted)">${esc(rows[0].d)}</text><text x="${Wd - 50}" y="${H - 2}" font-size="10" text-anchor="end" fill="var(--muted)">${esc(rows[n - 1].d)}</text></svg>
    <div class="row" style="gap:4px 14px;font-size:12px"><span><b style="color:var(--s2)">━</b> 내 계좌</span><span><b style="color:var(--ma)">━</b> QQQ였다면</span><span><b style="color:var(--s1)">━</b> SPY였다면</span><span class="muted">┅ 넣은 돈</span></div>`;
}
async function viewPerf(v) {
  const d = store.get(), own = (d.fills || []).length > 0, F = own ? d.fills : fillsFromJournal();
  v.innerHTML = `<div class="row between"><h1>내 성적 비교</h1><button class="btn sm" id="pimp">기록 붙여넣기</button></div><div class="muted">계산 중…</div>`;
  const P = F.length ? await perfCalc(F) : null;
  if (!document.body.contains(v)) return;
  const money = x => perfKRW ? `${Math.round(x * fxRate() / 1e4).toLocaleString()}만원` : `$${Math.round(x).toLocaleString()}`;
  v.innerHTML = `<div class="row between"><h1>내 성적 비교</h1><button class="btn sm" id="pimp">기록 붙여넣기</button></div>
    <p class="note">내 실제 매매와 '같은 날 같은 돈을 QQQ·SPY에 넣었다면'을 비교해요. ${own ? `붙여넣은 체결 기록 ${d.fills.length}건 기준.` : "보유·일지 기록으로 계산했어요(체결 기록을 붙여넣으면 더 정확해요)."}</p>
    ${!P ? `<div class="empty">아직 기록이 없어요. '기록 붙여넣기'로 키움 체결내역을 넣거나, 보유·일지에 매수를 기록하세요.</div>` : `
    <section class="card"><div class="row between"><h3>계좌 가치</h3><div class="seg" role="group"><button data-cur="usd" aria-pressed="${!perfKRW}">달러</button><button data-cur="krw" aria-pressed="${perfKRW}">원화</button></div></div>
      ${perfChart(P.rows)}</section>
    <section class="card"><div class="tw"><table><thead><tr><th class="l"></th><th>지금 가치</th><th>수익률</th><th>최대낙폭</th><th>내 계좌 − 이것</th></tr></thead><tbody>
      ${[["내 계좌", P.my], ["QQQ였다면", P.q], ["SPY였다면", P.s]].map(([n, s], i) => `<tr><td class="l"><b>${n}</b></td><td>${money(s.val)}</td><td>${sgn(s.ret)}</td><td class="neg">${pct(s.mdd)}</td><td>${i ? `<b>${sgn(P.my.ret - s.ret)}</b>` : "–"}</td></tr>`).join("")}
    </tbody></table></div>
    <p class="note">넣은 돈 ${money(P.dep)} · ${esc(P.rows[0].d)}부터 ${P.rows.length}주 · 수익률 = 지금 가치 ÷ 넣은 돈 − 1 · 최대낙폭은 돈을 더 넣은 효과를 뺀 값. 매도 대금은 계좌 현금으로 두고(수익 0), 지수 쪽은 판 적 없이 계속 보유로 봐요.${perfKRW ? " 원화는 현재 환율로 바꾼 값(환율 변화 미반영)." : ""}</p>
    ${P.miss.length ? `<p class="note">앱 데이터에 없어 빠진 종목: ${P.miss.map(esc).join(", ")}</p>` : ""}</section>`}
    ${own ? `<div class="btns"><button class="btn sm danger" id="pclr">붙여넣은 체결 기록 지우기</button></div>` : ""}
    <section class="card" id="fwd"><h3>규칙의 실제 성적</h3><p class="note">불러오는 중…</p></section>`;
  fwdCard($("#fwd", v));
  $("#pimp", v).onclick = importSheet;
  v.querySelectorAll("[data-cur]").forEach(b => b.onclick = () => { perfKRW = b.dataset.cur === "krw"; viewPerf(v); });
  const c = $("#pclr", v); if (c) c.onclick = () => confirmSheet("붙여넣은 체결 기록을 모두 지울까요?", () => { const d2 = store.get(); d2.fills = []; store.save(); route(); });
}

/* 실제 성적 기록 (forward.py가 매주 토요일 docs/forward.json에 씀): 금요일 신호 → 그 뒤 실제 결과 */
async function fwdCard(el) {
  let F = null;
  try { const r = await fetch("forward.json?t=" + Date.now(), { cache: "no-store" }); if (r.ok) F = await r.json(); } catch (e) { }
  if (!el || !document.body.contains(el)) return;
  if (!F || !F.weeks) { el.innerHTML = `<h3>규칙의 실제 성적</h3><p class="note">매주 금요일 신호와 그 뒤 결과를 쌓고 있어요. 첫 기록은 금요일 장 마감 뒤 토요일에 생겨요.</p>`; return; }
  const t = F.trades || {}, R = x => x == null ? "–" : (x > 0 ? "+" : "") + x.toFixed(2) + "R";
  const row = g => `<tr><td class="l">${esc(g.label)}</td><td>${g.n}</td>${[4, 12, 26].map(h => `<td>${g["n" + h] ? sgn(g["x" + h]) : "–"}</td>`).join("")}</tr>`;
  el.innerHTML = `<h3>규칙의 실제 성적</h3>
    <p class="note">${esc(F.first)}~${esc(F.last)} 금요일 신호 ${F.weeks}주. 과거 데이터로 다시 시험한 백테스트가 아니라 규칙을 정한 뒤 실제로 나온 신호예요. 20건 안쪽이면 우연이 커요.</p>
    <div class="tw"><table><thead><tr><th class="l">규칙대로 샀다면</th><th>체결</th><th>끝난 거래</th><th>승률</th><th>평균 R</th><th>보유 중</th></tr></thead><tbody>
      <tr><td class="l">80점+ 돌파·풀백</td><td>${t.n ?? 0}</td><td>${t.closed ?? 0}</td><td>${t.win == null ? "–" : t.win + "%"}</td><td>${R(t.avgR)}</td><td>${t.open ?? 0}건 ${R(t.openR)}</td></tr></tbody></table></div>
    <div class="tw"><table><thead><tr><th class="l">SPY 대비 평균</th><th>신호</th><th>4주</th><th>12주</th><th>26주</th></tr></thead><tbody>
      ${[...(F.groups || []), ...(F.bySignal || []), ...(F.sells || [])].map(row).join("")}</tbody></table></div>
    <p class="note">매수는 앱 매수 계획 그대로, 매도는 금요일 종가 손절선·4단계. 매도 신호 줄은 마이너스면 판 게 맞았다는 뜻이에요.</p>`;
}

/* ---------- 화면: 원·달러 환율 (build_site.fx_payload → data/fx.json) ---------- */
let FXD = null;
async function loadFx() {
  if (FXD) return FXD;
  const r = await fetch(`data/fx.json?u=${encodeURIComponent(SUM?.updated || "")}`);
  if (!r.ok) throw new Error("no fx");
  return FXD = await r.json();
}
function fxRow() {
  if (!SUM || !SUM.fx) return "";
  return `<a class="row between" href="#fx" style="text-decoration:none;color:inherit"><span>원·달러 환율</span><span class="row"><b class="mono">${fmt(SUM.fx, 1)}원</b>${SUM.fxW1 != null ? `<span class="mono muted" style="font-size:12px">1주 ${pct(SUM.fxW1)}</span>` : ""}<span class="muted">›</span></span></a>`;
}
let fxWeeks = 52;
async function viewFx(v) {
  v.innerHTML = `<h1>원·달러 환율</h1><div class="empty">불러오는 중…</div>`;
  let td;
  try { td = await loadFx(); } catch (e) { v.innerHTML = `<h1>원·달러 환율</h1><div class="empty">환율 데이터가 아직 없어요.<br>다음 데이터 갱신 뒤에 보여요.${SUM?.fx ? `<br>지금 앱이 쓰는 환율: ${fmt(SUM.fx, 1)}원` : ""}</div>`; return; }
  const w = td.w, last = w[w.length - 1];
  const up = u => new Date(u).toLocaleString("ko-KR", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
  const chg = (lab, x) => `<div><span>${lab}</span><b>${sgn(x)}</b><small>${x == null ? "" : `${x > 0 ? "원화 약세 (달러 비싸짐)" : x < 0 ? "원화 강세 (달러 싸짐)" : "그대로"}`}</small></div>`;
  v.innerHTML = `<section class="card">
    <h1>원·달러 환율</h1><div class="muted" style="font-size:13px">1달러 = 원 · USD/KRW</div>
    <div class="row"><b class="mono" style="font-size:24px">${fmt(td.close, 1)}원</b>${sgn(td.w1)}<span class="muted" style="font-size:12px">1주 · ${esc(last[W.d])} 주</span></div>
    <div class="seg" role="group">${[[26, "6개월"], [52, "1년"], [104, "2년"], [156, "3년"]].map(([n, l]) => `<button data-wk="${n}" aria-pressed="${n === fxWeeks}">${l}</button>`).join("")}</div>
    <div class="row zoombar" role="group" aria-label="차트 확대·이동"><button class="btn sm" data-z="left" aria-label="과거로">◀</button><button class="btn sm" data-z="out" aria-label="축소">－</button><button class="btn sm" data-z="in" aria-label="확대">＋</button><button class="btn sm" data-z="right" aria-label="최근 쪽으로">▶</button><button class="btn sm" data-z="now">최근</button></div>
    <div><div class="chartinfo"></div><div class="chartbox" id="chart"></div></div>
    <p class="note"><span style="color:var(--ma)">━</span> 30주선 · 주봉 · 차트를 누르거나 끌면 그 주 값이 위에 나와요 · 두 손가락으로 벌리면 확대, 옆으로 끌면 이동</p>
  </section>
  <section class="card"><h3>얼마나 움직였나</h3>
    <div class="kv">${chg("4주", td.w4)}${chg("13주", td.w13)}${chg("52주", td.w52)}
      <div><span>52주 최고</span><b>${fmt(td.hi52, 1)}</b><small>${esc(td.hi52d || "")}</small></div>
      <div><span>52주 최저</span><b>${fmt(td.lo52, 1)}</b><small>${esc(td.lo52d || "")}</small></div>
      <div><span>30주선</span><b>${fmt(td.ma30, 1)}</b><small>${td.ext == null ? "" : `지금 ${pct(td.ext)}`}</small></div></div>
  </section>
  <section class="card" id="fxmine" hidden></section>
  <p class="note">${SUM?.updated ? `${up(SUM.updated)} 데이터 갱신 기준이라 실시간 환율은 아니에요(보통 화~토요일 아침 6시 40분쯤 갱신). ` : ""}야후 파이낸스 KRW=X 주봉이에요. 앱의 원화 금액(보유 평가액·추천 수량·성적의 원화 보기)은 이 환율로 계산해요. 참고용이고 매매 규칙에는 쓰지 않아요.</p>`;
  const box = $("#chart", v), view = { n: fxWeeks, end: null };
  const draw = () => { drawChart(box, td, view); v.querySelectorAll("[data-wk]").forEach(x => x.setAttribute("aria-pressed", view.end == null && Math.min(Math.round(view.n), w.length) === Math.min(+x.dataset.wk, w.length))); };
  draw();
  bindChartZoom(box, td, view, draw);
  v.querySelectorAll("[data-z]").forEach(b => b.onclick = () => { chartStep(td, view, b.dataset.z); draw(); });
  v.querySelectorAll("[data-wk]").forEach(b => b.onclick = () => { fxWeeks = +b.dataset.wk; view.n = fxWeeks; view.end = null; draw(); });
  window.onresize = () => { if (document.body.contains(box)) draw(); };
  /* 내 달러 자산이 환율에 얼마나 흔들리는지 (보유 종목 + 설정의 QQQ·VOO 수량, 한국 주식 제외) */
  portfolioMix().then(M => {
    const el = $("#fxmine", v); if (!el || !document.body.contains(el)) return;
    const usdK = M.rows.filter(r => !isKRW(r.h.t)).reduce((a, r) => a + r.val, 0) + M.idx;
    if (!(usdK > 0)) return;
    const usd = usdK / fxRate(), man = x => `${Math.round(x / 1e4).toLocaleString()}만원`;
    el.innerHTML = `<h3>내 달러 자산</h3><div class="kv"><div><span>미국 주식·ETF</span><b>$${Math.round(usd).toLocaleString()}</b><small>약 ${man(usdK)}</small></div>
      <div><span>환율 10원 오르면</span><b class="pos">+${man(usd * 10)}</b><small>내리면 그만큼 줄어요</small></div></div>
      <p class="note">보유 종목과 설정의 QQQ·VOO 수량으로 계산했어요. 달러 예수금은 설정에서 원화로 넣기 때문에 빠져 있어요.</p>`;
    el.hidden = false;
  }).catch(() => { });
}

/* ---------- 라우터 ---------- */
async function route() {
  const v = $("#view");
  const [tab, arg] = (location.hash.slice(1) || "home").split("/");
  document.querySelectorAll(".tabs a").forEach(a => a.toggleAttribute("aria-current", false));
  const cur = document.querySelector(`.tabs a[data-tab="${tab === "settings" ? "hold" : ["guide", "orders", "check", "baskets", "basket", "fx"].includes(tab) ? "home" : tab === "perf" ? "journal" : tab}"]`); if (cur) cur.setAttribute("aria-current", "page");
  if (!SUM) { try { await loadSummary(); } catch (e) { v.innerHTML = `<div class="empty">데이터를 불러오지 못했어요.<br>아직 첫 갱신 전이거나 인터넷 연결이 끊겼어요.</div>`; $("#updated").textContent = "데이터 없음"; return; } }
  window.onresize = null;
  try {
    if (tab === "cands") viewCands(v);
    else if (tab === "orders") await viewCheck(v);     // 예전 '이번 주 주문' 화면은 없앴고 주간 점검표로 대신해요
    else if (tab === "check") await viewCheck(v);
    else if (tab === "perf") await viewPerf(v);
    else if (tab === "fx") await viewFx(v);
    else if (tab === "baskets") await viewBaskets(v);
    else if (tab === "basket") await viewBasket(v, arg ? decodeURIComponent(arg) : "");
    else if (tab === "stock") await viewStock(v, arg ? decodeURIComponent(arg).toUpperCase() : "");
    else if (tab === "hold") await viewHold(v);
    else if (tab === "journal") await viewJournal(v);
    else if (tab === "settings") viewSettings(v);
    else if (tab === "guide") viewGuide(v);
    else await viewHome(v);
  } catch (e) { console.error(e); v.innerHTML = `<div class="empty">화면을 그리다 문제가 생겼어요. 새로고침해 보세요.</div>`; }
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", route);
route();
if ("serviceWorker" in navigator && location.protocol === "https:") navigator.serviceWorker.register("sw.js").catch(() => { });
