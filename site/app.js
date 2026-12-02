(() => {
  "use strict";
  const LC = window.LightweightCharts;
  const $ = (s) => document.querySelector(s);
  const DATA_URL = "data/dashboard.json";
  const REFRESH_MS = 10 * 60 * 1000;
  const STALE_HOURS = 3;

  // ---------- formatting
  const nf0 = new Intl.NumberFormat("ja-JP", { maximumFractionDigits: 0 });
  const sign = (v) => (v > 0 ? "+" : v < 0 ? "−" : "");
  const yen = (v, s = false) => (v == null ? "—" : (s ? sign(v) : v < 0 ? "−" : "") + nf0.format(Math.abs(Math.round(v))) + "円");
  const pct = (v, s = true, d = 1) => (v == null ? "—" : (s ? sign(v) : v < 0 ? "−" : "") + Math.abs(v * 100).toFixed(d) + "%");
  const px = (v) => (v == null ? "—" : v.toFixed(3));
  const num = (v, d = 2) => (v == null ? "—" : v.toFixed(d));
  const cls = (v) => (v == null ? "" : v > 0 ? "up" : v < 0 ? "down" : "");
  const md = (s) => { if (!s) return "—"; const [y, m, d] = s.split("-"); return `${+m}/${+d}`; };
  const ymd = (s) => (s ? s.replaceAll("-", "/") : "—");
  const jst = (iso) => new Date(iso).toLocaleString("ja-JP", { timeZone: "Asia/Tokyo", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
  const units = (u) => nf0.format(u) + "通貨";
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const addMonths = (s, m) => { const d = new Date(s + "T00:00:00Z"); d.setUTCMonth(d.getUTCMonth() - m); return d.toISOString().slice(0, 10); };

  // ---------- state
  let D = null;
  let mode = "paper";
  try { mode = localStorage.getItem("fxp.mode") || "paper"; } catch (_) {}
  let range = null;
  let tradeLimit = 30;
  let priceLines = [];

  // ---------- charts
  const C = { text: "#8b95a7", grid: "rgba(148,163,184,0.07)", up: "#22c55e", down: "#ef4444", sma: "#f59e0b", stop: "#f472b6", accent: "#60a5fa" };
  const base = {
    autoSize: true,
    layout: { background: { type: "solid", color: "transparent" }, textColor: C.text, fontSize: 11, fontFamily: "-apple-system, BlinkMacSystemFont, 'Hiragino Sans', 'Noto Sans JP', Roboto, sans-serif" },
    grid: { vertLines: { color: C.grid }, horzLines: { color: C.grid } },
    rightPriceScale: { borderVisible: false },
    timeScale: { borderVisible: false, rightOffset: 4, fixLeftEdge: true },
    crosshair: { mode: LC.CrosshairMode.Normal },
    localization: { locale: "ja-JP", dateFormat: "yyyy/MM/dd" },
  };
  const priceChart = LC.createChart($("#price-chart"), base);
  const candle = priceChart.addSeries(LC.CandlestickSeries, {
    upColor: C.up, downColor: C.down, borderVisible: false, wickUpColor: C.up, wickDownColor: C.down,
    priceFormat: { type: "price", precision: 3, minMove: 0.001 },
  });
  const smaSeries = priceChart.addSeries(LC.LineSeries, { color: C.sma, lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
  const stopSeries = priceChart.addSeries(LC.LineSeries, {
    color: C.stop, lineWidth: 1, lineStyle: LC.LineStyle.Dashed, lineType: LC.LineType.WithSteps,
    priceLineVisible: false, lastValueVisible: true, crosshairMarkerVisible: false,
    priceFormat: { type: "price", precision: 3, minMove: 0.001 },
  });
  const markers = LC.createSeriesMarkers(candle, []);

  const eqChart = LC.createChart($("#equity-chart"), {
    ...base,
    timeScale: { ...base.timeScale, fixRightEdge: true },
    handleScroll: false,
    handleScale: false,
  });
  const eqSeries = eqChart.addSeries(LC.BaselineSeries, {
    baseValue: { type: "price", price: 1000000 },
    topLineColor: C.up, topFillColor1: "rgba(34,197,94,0.28)", topFillColor2: "rgba(34,197,94,0.02)",
    bottomLineColor: C.down, bottomFillColor1: "rgba(239,68,68,0.02)", bottomFillColor2: "rgba(239,68,68,0.28)",
    lineWidth: 2, priceLineVisible: false,
    priceFormat: { type: "custom", minMove: 1, formatter: (v) => nf0.format(Math.round(v)) },
  });

  // ---------- render
  function renderHeader() {
    $("#strat").textContent = D.strategy.name;
    const last = D.price.value;
    const ref = D.price.ref;
    $("#px").textContent = px(last);
    if (ref) {
      const d = last - ref;
      const el = $("#chg");
      el.textContent = `${sign(d)}${Math.abs(d).toFixed(3)} (${pct(d / ref, true, 2)})`;
      el.className = "chg " + cls(d);
    }
    $("#updated").textContent = `更新 ${jst(D.generated_at)} ・ 日足確定 ${ymd(D.last_complete_bar)}`;
    const ageH = (Date.now() - new Date(D.generated_at).getTime()) / 3.6e6;
    const st = $("#stale");
    st.hidden = ageH < STALE_HOURS;
    if (!st.hidden) st.textContent = `⚠ 最終更新から${Math.floor(ageH)}時間経過。GitHub Actions の実行状況を確認してください。`;
    document.querySelectorAll(".seg button").forEach((b) => b.classList.toggle("on", b.dataset.mode === mode));
    $("#lg-sma").textContent = D.strategy.sma_period;
  }

  function signalNote() {
    const s = D.signal, p = D.strategy;
    if (!s || s.sma == null) return "";
    const tr = s.trend === 1 ? `<b class="up">上昇トレンド</b>` : s.trend === -1 ? `<b class="down">下降トレンド</b>` : "トレンド中立";
    let txt = `${tr}（終値 ${px(s.close)} / SMA${p.sma_period} ${px(s.sma)}）。`;
    if (p.breakout_lookback > 0 && s.next_hh != null) {
      if (s.trend === 1) txt += `終値が直近${p.breakout_lookback}日高値 <b>${px(s.next_hh)}</b> を上抜けたら翌日始値で買い。`;
      else if (s.trend === -1 && p.allow_short) txt += `終値が直近${p.breakout_lookback}日安値 <b>${px(s.next_ll)}</b> を下抜けたら翌日始値で売り。`;
      else txt += "エントリー条件待ち。";
    }
    return txt;
  }

  function renderPosition(S) {
    const el = $("#pos");
    const pos = S.position, pend = S.pending;
    const isPaper = mode === "paper";
    let html = "";
    const pendHtml = pend
      ? `<p class="note"><span class="badge pend">予約</span> ${pend.type === "entry" ? `次の足の始値で <b>${pend.dir === 1 ? "買い" : "売り"}</b> エントリー` : `次の足の始値で <b>決済</b>（${pend.reason === "trend" ? "トレンド反転" : esc(pend.reason)}）`}（シグナル ${md(pend.signal_date)} 終値）</p>`
      : "";
    if (pos) {
      const u = pos.unrealized;
      html = `
        <div class="head">
          <h2 style="margin:0">${isPaper ? "保有ポジション" : "バックテスト終了時のポジション"}</h2>
          <span class="badge ${pos.dir}">${pos.dir === "long" ? "買い" : "売り"} ${units(pos.units)}</span>
        </div>
        <div class="big ${cls(u)}">${yen(u, true)}<small>${pos.r_now != null ? `${sign(pos.r_now)}${Math.abs(pos.r_now).toFixed(2)}R` : ""}</small></div>
        <div class="grid">
          <div><span>建値</span><b>${px(pos.entry_price)}</b></div>
          <div><span>${isPaper ? "現在値" : "終了時の値"}</span><b>${px(pos.mark)}</b></div>
          <div><span>ストップ</span><b>${px(pos.stop)}</b></div>
          <div><span>ストップまで</span><b>${num(pos.stop_distance_pips, 1)} pips</b></div>
          <div><span>エントリー</span><b>${ymd(pos.entry_date)}</b></div>
          <div><span>保有</span><b>${pos.bars}日</b></div>
          <div><span>初期リスク</span><b>${yen(pos.risk_jpy)}</b></div>
          <div><span>初期ストップ</span><b>${px(pos.init_stop)}</b></div>
        </div>
        ${pos.stop_breached && isPaper ? `<p class="note warn">⚠ 現在値がストップを越えています。日足確定時にストップ決済として記録されます。</p>` : ""}
        ${pendHtml}`;
    } else {
      html = `
        <div class="head">
          <h2 style="margin:0">${isPaper ? "ポジション" : "バックテスト終了時"}</h2>
          <span class="badge ${pend ? "pend" : "flat"}">${pend ? "注文予約あり" : "ノーポジション"}</span>
        </div>
        ${pendHtml}
        ${isPaper ? `<p class="note">${signalNote()}</p>` : ""}`;
    }
    el.innerHTML = html;
  }

  function kpi(label, value, c = "", sub = "") {
    return `<div class="kpi"><span>${label}</span><b class="${c}">${value}</b>${sub ? `<em>${sub}</em>` : ""}</div>`;
  }

  function renderKpis(S) {
    const s = S.stats;
    const isPaper = mode === "paper";
    const eq = isPaper ? s.live_equity : s.equity;
    const ret = isPaper ? s.live_return : s.return;
    const items = [
      kpi(isPaper ? "評価額（含み益込み）" : "最終資産", yen(eq), "", `確定 ${yen(S.cash)}`),
      kpi("損益", pct(ret, true, 2), cls(ret), yen(eq - D.strategy.initial_capital, true)),
      kpi("最大ドローダウン", pct(s.max_dd, false, 1), s.max_dd < 0 ? "down" : ""),
      kpi("勝率", s.win_rate == null ? "—" : pct(s.win_rate, false, 0), "", `${s.n_trades}トレード`),
      kpi("プロフィットファクター", num(s.profit_factor, 2)),
      kpi("平均R", s.avg_r == null ? "—" : `${sign(s.avg_r)}${Math.abs(s.avg_r).toFixed(2)}R`, cls(s.avg_r), s.avg_bars ? `平均保有 ${Math.round(s.avg_bars)}日` : ""),
    ];
    if (!isPaper) {
      items.push(kpi("年率（CAGR）", pct(s.cagr, true, 1), cls(s.cagr), `シャープ ${num(s.sharpe, 2)}`));
      items.push(kpi("USD/JPY 買い持ち", pct(s.bench_return, true, 1), cls(s.bench_return), `ポジション保有率 ${pct(s.exposure, false, 0)}`));
    } else {
      items.push(kpi("開始日", ymd(S.start), "", `${S.equity.length}営業日経過`));
      items.push(kpi("同期間の買い持ち", pct(s.bench_return, true, 2), cls(s.bench_return), "USD/JPY 1倍・スワップ除く"));
    }
    $("#kpis").innerHTML = items.join("");
  }

  function buildMarkers(S) {
    const m = [];
    const entry = (dir, time, id) =>
      m.push(dir === "long"
        ? { time, position: "belowBar", color: C.up, shape: "arrowUp", text: "買", id: `e${id}` }
        : { time, position: "aboveBar", color: C.down, shape: "arrowDown", text: "売", id: `e${id}` });
    for (const t of S.trades) {
      entry(t.dir, t.entry_date, t.id);
      m.push({ time: t.exit_date, position: t.dir === "long" ? "aboveBar" : "belowBar", color: t.pnl >= 0 ? "#a3e635" : "#fb923c", shape: "circle", text: `${sign(t.r)}${Math.abs(t.r).toFixed(1)}R`, id: `x${t.id}` });
    }
    if (S.position) entry(S.position.dir, S.position.entry_date, S.position.id);
    if (mode === "paper" && S.start) {
      const first = D.candles.find((c) => c.time >= S.start);
      if (first) m.push({ time: first.time, position: "aboveBar", color: C.accent, shape: "square", text: "ペーパー開始" });
    }
    m.sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0));
    // dense history: keep labels only on the most recent markers
    if (m.length > 16) m.slice(0, m.length - 16).forEach((x) => (x.text = ""));
    return m;
  }

  function setRange(months) {
    range = months;
    document.querySelectorAll("#ranges button").forEach((b) => b.classList.toggle("on", +b.dataset.r === months));
    const S = D[mode];
    const last = mode === "backtest" && S.last_bar ? S.last_bar : D.candles[D.candles.length - 1].time;
    if (!months) { priceChart.timeScale().fitContent(); return; }
    priceChart.timeScale().setVisibleRange({ from: addMonths(last, months), to: last });
  }

  function renderChart(S) {
    stopSeries.setData(S.stops);
    stopSeries.applyOptions({ lastValueVisible: mode === "paper" && !!S.position });
    markers.setMarkers(buildMarkers(S));
    priceLines.forEach((l) => candle.removePriceLine(l));
    priceLines = [];
    if (S.position && mode === "paper") {
      priceLines.push(candle.createPriceLine({ price: S.position.entry_price, color: C.accent, lineWidth: 1, lineStyle: LC.LineStyle.Dotted, axisLabelVisible: true, title: "建値" }));
    }
    setRange(mode === "paper" ? 6 : 36);
  }

  function renderEquity(S) {
    const has = S.equity.length > 0;
    $("#eq-empty").hidden = has;
    $("#equity-chart").style.display = has ? "" : "none";
    $("#eq-sub").textContent = has ? `${ymd(S.equity[0].time)} 〜` : "";
    eqSeries.applyOptions({ baseValue: { type: "price", price: D.strategy.initial_capital } });
    eqSeries.setData(S.equity);
    if (has) eqChart.timeScale().fitContent();
  }

  function renderTrades(S) {
    const list = S.trades.slice().reverse();
    $("#tr-sub").textContent = list.length ? `${list.length}件` : "";
    if (!list.length) {
      $("#trades").innerHTML = `<li><span class="s" style="grid-column:1/-1">まだ決済済みのトレードはありません。</span></li>`;
      $("#more").hidden = true;
      return;
    }
    $("#trades").innerHTML = list.slice(0, tradeLimit).map((t) => `
      <li>
        <span class="d badge ${t.dir}">${t.dir === "long" ? "買" : "売"}</span>
        <span class="t">${ymd(t.entry_date)} → ${md(t.exit_date)} <em>${t.bars}日・${t.reason === "stop" ? "ストップ" : "トレンド反転"}</em></span>
        <span class="p ${cls(t.pnl)}">${yen(t.pnl, true)}</span>
        <span class="s">${px(t.entry_price)} → ${px(t.exit_price)} ・ ${sign(t.pips)}${Math.abs(t.pips).toFixed(1)}pips ・ <b class="${cls(t.r)}">${sign(t.r)}${Math.abs(t.r).toFixed(2)}R</b></span>
      </li>`).join("");
    $("#more").hidden = list.length <= tradeLimit;
  }

  function renderRules() {
    const p = D.strategy;
    const items = [
      `<b>トレンド</b>：終値と SMA${p.sma_period} の位置関係で方向を判定`,
      p.breakout_lookback > 0
        ? `<b>エントリー</b>：トレンド方向に直近${p.breakout_lookback}日の高値/安値を終値でブレイク → 翌日始値で約定${p.allow_short ? "（売りも可）" : "（買いのみ）"}`
        : `<b>エントリー</b>：トレンド方向へ翌日始値で約定（ストップ後は反転まで同方向を見送り）`,
      `<b>決済</b>：ATR(${p.atr_period})×${p.atr_mult} のトレーリングストップ（含み益方向にのみ移動）${p.exit_on_trend_flip ? "／終値が SMA を逆方向に抜けたら翌日始値" : ""}`,
      `<b>サイズ</b>：1回の損失が資金の${(p.risk_per_trade * 100).toFixed(1)}%になるよう ${nf0.format(p.lot_size)}通貨単位、最大${p.max_leverage}倍`,
      `<b>コスト</b>：スプレッド ${p.spread_pips}pips、ストップ時スリッページ ${p.stop_slippage_pips}pips。初期資金 ${yen(p.initial_capital)}`,
      `<b>データ</b>：日足（確定足のみで判定）。ペーパー口座は確定した足ごとに状態を保存して積み上げ、過去の記録は書き換えません`,
    ];
    $("#rules").innerHTML = items.map((x) => `<li>${x}</li>`).join("");
  }

  function render() {
    const S = D[mode];
    renderHeader();
    renderPosition(S);
    renderKpis(S);
    renderChart(S);
    renderEquity(S);
    renderTrades(S);
  }

  async function load(first = false) {
    try {
      const r = await fetch(`${DATA_URL}?t=${Date.now()}`, { cache: "no-store" });
      if (!r.ok) throw new Error(r.status);
      D = await r.json();
    } catch (e) {
      if (first) $("#updated").textContent = "データの読み込みに失敗しました（" + e.message + "）";
      return;
    }
    candle.setData(D.candles);
    smaSeries.setData(D.sma);
    renderRules();
    render();
  }

  // ---------- events
  document.querySelectorAll(".seg button").forEach((b) =>
    b.addEventListener("click", () => {
      mode = b.dataset.mode;
      try { localStorage.setItem("fxp.mode", mode); } catch (_) {}
      tradeLimit = 30;
      if (D) render();
    }));
  document.querySelectorAll("#ranges button").forEach((b) => b.addEventListener("click", () => D && setRange(+b.dataset.r)));
  $("#more").addEventListener("click", () => { tradeLimit += 50; renderTrades(D[mode]); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
  setInterval(() => { if (!document.hidden) load(); }, REFRESH_MS);

  load(true);
})();
