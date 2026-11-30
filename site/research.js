// Scanners tab: Research Scanners & Paper Trackers.
//   CBB Alt-Spread Lag  (PAPER)   - forward paper ledger toward the 200-bet pass bar.
//   NFL Wind Unders     (SCANNER) - open-air games with 15+ mph kickoff wind and the Kalshi Under price.
// Data: state.json "research" block from kil_capital/research/{cbb_alt_paper,nfl_wind}.py.
// Uses app.js globals ($, esc, pct, cents, usd, startsIn, S). Recommend-only: nothing here places an order.
"use strict";

document.head.insertAdjacentHTML(
  "beforeend",
  `<style>.mode.scan{color:#c08bff}.rs-card{border:1px solid var(--line);border-radius:10px;margin:0 16px 16px;padding:14px 16px}
.rs-card h3{margin:0 0 4px;font-size:17px;display:flex;align-items:center;gap:6px;flex-wrap:wrap}.rs-card h4{margin:14px 0 6px;font-size:14px}
.rs-rule{margin:0 0 10px;font-size:13px;color:var(--muted)}.rs-kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px;margin:8px 0}
.rs-kpis div{border:1px solid var(--line2);border-radius:6px;padding:8px 10px}.rs-kpis span{display:block;font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
.rs-kpis b{font:700 20px/1.2 var(--disp,inherit);font-variant-numeric:tabular-nums}.rs-kpis small{display:block;font-size:11.5px;color:var(--muted)}
.rs-bar{height:10px;border-radius:5px;background:var(--line2);overflow:hidden;margin:4px 0 2px}.rs-bar i{display:block;height:100%;background:var(--accent)}
.rs-tag{display:inline-block;font:700 10.5px/1 var(--mono,monospace);letter-spacing:.05em;padding:3px 6px;border-radius:4px;border:1px solid currentColor}
.rs-tag.hi{color:var(--pos)}.rs-tag.far{color:var(--muted)}.rs-tag.flag{color:var(--neg)}tr.rs-hi td{background:color-mix(in srgb,var(--pos) 9%,transparent)}
tr.rs-flag td{background:color-mix(in srgb,var(--neg) 9%,transparent)}.rs-none{margin:8px 0;padding:10px 12px;border:1px dashed var(--line);border-radius:6px;font-size:14px}
.rs-foot{font-size:12px;color:var(--muted);margin:10px 0 0}.rs-err{color:var(--warn)}</style>`,
);

const rsCT = (ts) =>
  ts == null
    ? "never"
    : new Date(ts * 1000).toLocaleString(undefined, { timeZone: "America/Chicago", weekday: "short", hour: "numeric", minute: "2-digit" }) + " CT";
const rsTip = (iso) =>
  !iso
    ? "–"
    : new Date(iso).toLocaleString(undefined, { timeZone: "America/Chicago", weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) + " CT";
const rsSide = (b) => `<span class="side-${b}">${String(b).toUpperCase()}</span>`;

window.renderResearch = function renderResearch() {
  const el = document.getElementById("research");
  if (!el || !S) return;
  const R = S.research;
  if (!R) {
    el.innerHTML = `<p class="empty">The research scanners have not run yet. They fill in on the next rebuild.</p>`;
    return;
  }
  const cbb = R.cbb_alt || {}, nfl = R.nfl_wind || {};
  const cnt = document.getElementById("rsCount");
  const nAct = (cbb.active || []).length + (nfl.flagged || []).length;
  if (cnt) cnt.textContent = nAct || "";
  el.innerHTML = rsCbb(cbb) + rsNfl(nfl);
};

function rsCbb(c) {
  const pb = c.pass_bar || { need: 200, n: 0, progress: 0 };
  const act = c.active || [], rec = c.recent || [];
  const hi = act.filter((r) => r.priority === "HIGH-PRIORITY").length;
  const bt = c.backtest || {};
  const bp = c.by_priority || {};
  const pri = (k) => { const o = bp[k] || {}; return o.n ? `${o.wins}-${o.n - o.wins}, ${pct(o.roi, 1, true)}` : "none yet"; };
  const kpis = `<div class="rs-kpis">
    <div><span>Pass bar</span><b>${pb.n ?? 0}/${pb.need ?? 200}</b><div class="rs-bar"><i style="width:${Math.round(100 * (pb.progress || 0))}%"></i></div><small>graded · ROI ${pb.roi_ok ? "✓" : "✗"} · CLV ${pb.clv_ok ? "✓" : "✗"}${pb.passed ? " · <b class=pos>PASSED</b>" : ""}</small></div>
    <div><span>Win rate</span><b>${pct(c.win_rate, 1)}</b><small>${c.n_graded ? `${c.wins}-${c.n_graded - c.wins}` : "no graded bets yet"}</small></div>
    <div><span>Realized ROI</span><b class="${c.roi > 0 ? "pos" : c.roi < 0 ? "neg" : ""}">${pct(c.roi, 1, true)}</b><small>${usd(c.pnl, 2)} on ${usd(c.cost, 2)} after fees</small></div>
    <div><span>Avg CLV</span><b class="${c.avg_clv > 0 ? "pos" : c.avg_clv < 0 ? "neg" : ""}">${c.avg_clv == null ? "–" : (c.avg_clv > 0 ? "+" : "") + (c.avg_clv * 100).toFixed(1) + "¢"}</b><small>${c.clv_n ? `${pct(c.clv_pos_share, 0)} of ${c.clv_n} beat the close` : "vs last pre-tip Kalshi mid"}</small></div>
    <div><span>Open paper bets</span><b>${c.n_open ?? 0}</b><small>${c.n_signals ?? 0} logged since Nov 30</small></div>
    <div><span>Within 6 pts / far</span><b style="font-size:15px">${esc(pri("HIGH-PRIORITY"))}</b><small>far: ${esc(pri("FAR"))}</small></div>
  </div>`;
  const actRows = act.length
    ? `<div class="tablewrap"><table><thead><tr><th>Priority</th><th>Game</th><th>Paper bet</th><th class="r">Kalshi ask</th><th class="r">Fair</th><th class="r">Edge after fee</th><th class="r">Depth</th><th class="r">DK line</th><th class="r">Tip</th></tr></thead><tbody>${act
        .map((r) => `<tr class="${r.priority === "HIGH-PRIORITY" ? "rs-hi" : ""}"><td><span class="rs-tag ${r.priority === "HIGH-PRIORITY" ? "hi" : "far"}" title="${r.priority === "HIGH-PRIORITY" ? "Strike within 6 points of the DraftKings line" : "Strike more than 6 points from the DraftKings line"}">${esc(r.priority)}</span></td>
        <td>${esc(r.matchup)}</td><td>Buy ${rsSide(r.bet)} · ${esc(r.label)}<br><small class="muted">${esc(r.ticker)}</small></td>
        <td class="r">${cents(r.price)}</td><td class="r">${pct(r.fair, 1)}</td><td class="r pos">${(r.edge_after_fee * 100).toFixed(1)}¢</td>
        <td class="r">${usd(r.depth_usd, 0)}</td><td class="r">${r.dk_home_spread > 0 ? "+" : ""}${r.dk_home_spread} home · ${r.dist_from_line} pts away</td><td class="r">${rsTip(r.start)}</td></tr>`)
        .join("")}</tbody></table></div>`
    : `<p class="rs-none">No active paper signals right now. The scan runs every ${Math.round((c.scan_every_s || 1800) / 60)} min on games tipping within ${c.window_h ?? 6}h.</p>`;
  const recRows = rec.length
    ? `<div class="tablewrap"><table><thead><tr><th>Graded</th><th>Game</th><th>Paper bet</th><th class="r">Entry</th><th class="r">CLV</th><th class="r">P/L</th><th>Result</th></tr></thead><tbody>${rec
        .map((r) => `<tr><td><span class="rs-tag ${r.priority === "HIGH-PRIORITY" ? "hi" : "far"}">${esc(r.priority)}</span></td><td>${esc(r.matchup)}</td><td>${rsSide(r.bet)} · ${esc(r.label)}</td>
        <td class="r">${cents(r.price)}</td><td class="r">${r.clv == null ? "–" : (r.clv > 0 ? "+" : "") + (r.clv * 100).toFixed(1) + "¢"}</td>
        <td class="r ${r.pnl > 0 ? "pos" : "neg"}">${usd(r.pnl, 2)}</td><td>${r.win ? '<b class="pos">Won</b>' : '<b class="neg">Lost</b>'}</td></tr>`)
        .join("")}</tbody></table></div>`
    : `<p class="rs-none">No graded paper bets yet. Bets grade after Kalshi settles the game.</p>`;
  return `<article class="rs-card"><h3>CBB Alt-Spread Lag <span class="mode paper" title="Paper only: logged at real Kalshi prices, no money, no orders.">PAPER</span>${hi ? `<span class="rs-tag hi">${hi} within 6 pts</span>` : ""}</h3>
    <p class="rs-rule">${esc(c.rule || "")} Backtest: ${bt.n ?? 93} bets, ${pct(bt.win_rate, 1)} won, ${pct(bt.roi, 1, true)} ROI (90% CI ${pct(bt.ci90?.[0], 1, true)} to ${pct(bt.ci90?.[1], 1, true)}). Not significant after multiple-testing correction, so it has to prove itself forward: <b>200+ graded bets, ROI &gt; 0 after fees, CLV &gt; 0</b>.</p>
    ${kpis}<h4>Active signals today <span class="count">${act.length || ""}</span></h4>${actRows}<h4>Recent graded paper bets</h4>${recRows}
    <p class="rs-foot">Last scan ${rsCT(c.last_scan)}. Student-t model (df ${c.model?.df ?? "–"}, scale ${c.model?.scale ?? "–"}) frozen ${esc((c.model?.frozen_at || "").slice(0, 10))}, never refit. One $10 paper bet per strike and side.${c.last_error ? ` <span class="rs-err">Last run note: ${esc(c.last_error)}</span>` : ""}</p></article>`;
}

function rsNfl(n) {
  const fl = n.flagged || [], gm = n.games || [];
  const thr = n.threshold_mph ?? 15;
  const u = (r) => r.under || {};
  const row = (r, flag) => `<tr class="${flag ? "rs-flag" : ""}"><td>${flag ? `<span class="rs-tag flag">${thr}+ MPH</span>` : `<span class="muted small">${esc(r.roof)}</span>`}</td>
    <td><b>${esc(r.game)}</b><br><small class="muted">${esc(r.venue)}</small></td><td>${esc(r.kickoff_ct)}</td>
    <td class="r">${r.wind_mph == null ? `<span class="muted" title="${esc(r.wx_error || "")}">–</span>` : `<b>${Math.round(r.wind_mph)} mph</b>`}${r.gust_mph != null ? `<br><small class="muted">gust ${Math.round(r.gust_mph)}</small>` : ""}</td>
    <td class="r">${r.dk_total ?? "–"}</td>
    <td>${r.under ? `Under ${u(r).strike}<br><small class="muted">${esc(u(r).ticker)}</small>` : `<span class="muted">${r.kalshi_event ? "no quote" : "no Kalshi total open"}</span>`}</td>
    <td class="r">${r.under ? `${cents(u(r).under_ask)} / ${cents(u(r).under_bid)}` : "–"}</td>
    <td class="r">${r.under ? pct(u(r).taker_breakeven, 1) : "–"}</td>
    <td class="r">${r.under && u(r).depth_usd != null ? `${usd(u(r).depth_usd, 0)}<br><small class="muted">${Math.round(u(r).depth_contracts)} contracts</small>` : "–"}</td></tr>`;
  const head = `<thead><tr><th></th><th>Game</th><th>Kickoff (CT)</th><th class="r">Wind</th><th class="r">DK total</th><th>Kalshi Under</th><th class="r" title="Ask to buy the Under now / best Under bid">Ask / bid</th><th class="r" title="Win rate needed to break even after Kalshi's taker fee at the ask">Breakeven</th><th class="r" title="Contracts resting at the Under ask">Depth</th></tr></thead>`;
  const mw = n.max_wind;
  const flagged = fl.length
    ? `<div class="tablewrap"><table>${head}<tbody>${fl.map((r) => row(r, true)).join("")}</tbody></table></div>`
    : `<p class="rs-none">No ${thr}+ mph games this week — highest forecast wind: <b>${mw ? `${Math.round(mw.wind_mph)} mph` : "–"}</b>${mw ? ` (${esc(mw.game)}, ${esc(mw.kickoff_ct)})` : ""}.</p>`;
  const rest = gm.length
    ? `<h4>Windiest outdoor games on the slate</h4><div class="tablewrap"><table>${head}<tbody>${gm.map((r) => row(r, false)).join("")}</tbody></table></div>`
    : "";
  const ev = n.evidence || {};
  return `<article class="rs-card"><h3>NFL ${thr}+ mph Wind Unders <span class="mode scan" title="Scanner only: flags games, logs nothing as a bet and never places orders.">SCANNER</span>${fl.length ? `<span class="rs-tag flag">${fl.length} flagged</span>` : ""}</h3>
    <p class="rs-rule">${esc(n.rule || "")} Evidence: ${pct(ev.kilcap_hit, 1)} on ${ev.kilcap_n ?? 267} out-of-sample games (${pct(ev.kilcap_roi, 1, true)} at −110); independent study ${pct(ev.fourth_value_roi, 1, true)} at closing prices. The bet only pays if the Under's breakeven sits below ~55%.</p>
    <h4>Flagged games <span class="count">${fl.length || ""}</span></h4>${flagged}${rest}
    <p class="rs-foot">${n.n_games ?? 0} NFL games in the next ${n.days ?? 7} days, ${n.n_outdoor ?? 0} outdoor or retractable. Last scan ${rsCT(n.last_scan)} (hourly).${n.last_error ? ` <span class="rs-err">Last run note: ${esc(n.last_error)}</span>` : ""}${(n.scan_errors || []).length ? ` <span class="rs-err">${esc(n.scan_errors.join(", "))}</span>` : ""}</p></article>`;
}
