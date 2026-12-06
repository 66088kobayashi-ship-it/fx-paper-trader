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
  let mode = "paper"; // FX v1 sub-view: paper | backtest
  let tab = "home";   // home | etf | fx | research
  try {
    mode = localStorage.getItem("fxp.mode") || "paper";
    tab = localStorage.getItem("fxp.tab") || "home";
  } catch (_) {}
  if (!["paper", "backtest"].includes(mode)) mode = "paper";
  if (!["home", "etf", "fx", "research"].includes(tab)) tab = "home";
  let range = null;
  let tradeLimit = 30;
  let priceLines = [];
  let R = null;
  let E = null;
  let etfChart = null, etfLines = null;
  let EP = null, epChart = null, epLines = null;
  let PP = null, ppChart = null, ppLines = null;
  let AL = null, alChart = null, alLines = null;
  let GT = null, gtChart = null, gtLine = null;
  let EF = null, efChart = null, efLine = null;
  let ML = null, mlChart = null, mlLines = null;
  let RPL = null, rpChart = null, rpLines = null;
  let EMO = null, ERT = null, emChart = null, emLines = null;
  let GHI = null, ghChart = null, ghLines = null;
  let EVI = null, evChart = null, evLines = null;
  let rs = { lb: null, side: null, sel: null, target: "usdjpy" };
  let pfChart = null, pfSeries = null;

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
  function setStale(ageH, limitH, what) {
    const st = $("#stale");
    st.hidden = !(ageH >= limitH);
    if (!st.hidden) st.textContent = `⚠ ${what}の最終更新から${Math.floor(ageH)}時間経過。GitHub Actions の実行状況を確認してください。`;
  }

  function renderHeader() {
    document.querySelectorAll(".seg button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
    document.querySelectorAll("#fx-mode button").forEach((b) => b.classList.toggle("on", b.dataset.mode === mode));
    const chg = $("#chg");
    if (tab === "home") {
      $("#title").textContent = "まとめ";
      $("#strat").textContent = "フォワード記録";
      $("#px").textContent = "";
      $("#px").className = "px";
      chg.textContent = " ";
      chg.className = "chg";
      const ts = [EP, GT, EF].filter((x) => x && x.updated_at).map((x) => x.updated_at).sort();
      $("#updated").textContent = ts.length ? `最終更新 ${jst(ts[ts.length - 1])}` : "読み込み中…";
      $("#stale").hidden = true;
      return;
    }
    if (tab === "etf") {
      $("#title").textContent = "ETF v2";
      $("#strat").textContent = "60/40＋トレンド20%";
      const S2 = EP && EP.summary && EP.summary.blend ? EP.summary : null;
      if (S2) {
        $("#px").textContent = pct(S2.blend.ret, true, 2);
        $("#px").className = "px " + cls(S2.blend.ret);
        const d = S2.blend.ret - S2.sixty40.ret;
        chg.textContent = `60/40比 ${pct(d, true, 2)}`;
        chg.className = "chg " + cls(d);
      } else {
        $("#px").textContent = "開始待ち";
        $("#px").className = "px";
        chg.textContent = "\u00a0";
        chg.className = "chg";
      }
      $("#updated").textContent = EP ? `更新 ${jst(EP.updated_at)}${EP.last_date ? ` ・ 終値 ${ymd(EP.last_date)}` : ""}` : "データなし";
      setStale(EP ? (Date.now() - new Date(EP.updated_at).getTime()) / 3.6e6 : 0, 80, "ETF");
      return;
    }
    if (tab === "research") {
      $("#title").textContent = "検証";
      $("#strat").textContent = "";
      $("#px").textContent = "";
      chg.textContent = "\u00a0";
      $("#updated").textContent = R && R.generated_at ? `計算 ${jst(R.generated_at)}（毎週月曜に更新）` : "読み込み中…";
      $("#stale").hidden = true;
      return;
    }
    $("#title").textContent = "USD/JPY";
    $("#px").className = "px";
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
    setStale((Date.now() - new Date(D.generated_at).getTime()) / 3.6e6, STALE_HOURS, "FX");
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
          <div><span>スワップ累計</span><b class="${cls(pos.swap)}">${yen(pos.swap, true)}</b></div>
          <div><span>金利差（現在）</span><b>${D.signal && D.signal.carry != null ? pct(D.signal.carry, true, 2) : "—"}</b></div>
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
      kpi("損益", pct(ret, true, 2), cls(ret), `${yen(eq - D.strategy.initial_capital, true)}・うちスワップ ${yen(s.swap, true)}`),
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
        <span class="s">${px(t.entry_price)} → ${px(t.exit_price)} ・ ${sign(t.pips)}${Math.abs(t.pips).toFixed(1)}pips${t.swap ? ` ・ スワップ ${yen(t.swap, true)}` : ""} ・ <b class="${cls(t.r)}">${sign(t.r)}${Math.abs(t.r).toFixed(2)}R</b></span>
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
      p.swap
        ? `<b>スワップ</b>：米国3ヶ月金利 − 日銀政策金利 を日割り計上（業者の取り分 ${(p.swap_markup * 100).toFixed(1)}% を控除、買いは受取・売りは支払い）${D.signal && D.signal.carry != null ? `。現在の金利差 ${pct(D.signal.carry, true, 2)}` : ""}`
        : `<b>スワップ</b>：計上しない`,
      `<b>データ</b>：日足（確定足のみで判定）。ペーパー口座は確定した足ごとに状態を保存して積み上げ、過去の記録は書き換えません`,
    ];
    $("#rules").innerHTML = items.map((x) => `<li>${x}</li>`).join("");
  }

  function render() {
    const view = { home: "home", etf: "etf", fx: "trade", research: "research" }[tab];
    document.querySelectorAll("[data-view]").forEach((el) => (el.hidden = el.dataset.view !== view));
    document.querySelectorAll(".seg button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
    if (tab === "home") { renderHeader(); return renderHome(); }
    if (tab === "etf") { renderHeader(); return renderEtfPaper(); }
    if (tab === "research") { renderHeader(); return renderResearch(); }
    renderEvidence();
    renderGotobi();
    renderEconFwd();
    if (!D) return;
    renderHeader();
    const S = D[mode];
    renderPosition(S);
    renderKpis(S);
    renderChart(S);
    renderEquity(S);
    renderTrades(S);
  }


  // ---------- research tab
  const DIV = { pos: [0x33, 0x8c, 0xed], neg: [0xeb, 0x62, 0x63], mid: [0x38, 0x38, 0x38] };
  const SER = { both: "#338ced", long: "#e76624" };
  const mixc = (a, b, t) => "rgb(" + a.map((v, i) => Math.round(v + (b[i] - v) * t)).join(",") + ")";
  const diverge = (v) => {
    if (v == null) return "#262c38";
    const t = Math.max(-1, Math.min(1, v / 0.6));
    return t >= 0 ? mixc(DIV.mid, DIV.pos, t) : mixc(DIV.mid, DIV.neg, -t);
  };
  const sh = (v) => (v == null ? "—" : `${v < 0 ? "−" : ""}${Math.abs(v).toFixed(2)}`);
  const sideName = (x) => (x === "both" ? "売買両方" : "買いのみ");
  const lbName = (x) => (x ? `${x}日` : "なし");
  const comboName = (x) => `SMA${x.sma}・ATR×${x.atr_mult}・ブレイク${lbName(x.lookback)}・${sideName(x.side)}`;
  const comboDetail = (x) =>
    `<b>${comboName(x)}</b>：シャープ <b>${sh(x.sharpe)}</b>（前半 ${sh(x.sharpe_h1)} / 後半 ${sh(x.sharpe_h2)}）、年率 ${pct(x.cagr, true, 2)}、最大DD ${pct(x.max_dd, false, 1)}、${x.n_trades}トレード、PF ${num(x.pf, 2)}`;

  async function loadResearch() {
    try {
      const re = await fetch(`research/etf.json?t=${Date.now()}`, { cache: "no-store" });
      E = re.ok ? await re.json() : null;
    } catch (_) {
      E = null;
    }
    [ML, RPL, EMO, GHI, ERT] = await Promise.all(["ml", "replicate", "econmom", "gotobi_history", "econmom_rt"].map((n) => getJSON(`research/${n}.json`)));
    try {
      const r = await fetch(`research/research.json?t=${Date.now()}`, { cache: "no-store" });
      if (!r.ok) throw new Error(r.status);
      R = await r.json();
    } catch (e) {
      R = { error: e.message };
    }
  }

  function renderResearch() {
    if (!R) { $("#rs-verdict").innerHTML = "<p>読み込み中…</p>"; loadResearch().then(() => { if (tab === "research") { renderHeader(); renderResearch(); } }); return; }
    if (R.error) {
      document.querySelectorAll('[data-view="research"]').forEach((el, i) => (el.hidden = i > 0));
      $("#rs-verdict").innerHTML = "<p>検証結果がまだありません。GitHub Actions の <b>research</b> ワークフローの完了後に表示されます。</p>";
      return;
    }
    const v = Object.fromEntries(R.variants.map((x) => [x.key, x]));
    const b = R.base, S = R.summary, sd = R.sides;
    $("#rs-period").textContent = `${ymd(R.period.start)}〜${ymd(R.period.end)}・${jst(R.generated_at)} 計算`;

    // verdict
    const cur = v.current, lo = v.long_only, bh = v.bh, ns = v.current_noswap;
    const lines = [];
    lines.push(`現行ルールのシャープは <b>${sh(cur.sharpe)}</b>（スワップなしなら ${sh(ns.sharpe)}）、年率 ${pct(cur.cagr, true, 2)}。`);
    const shortTxt = `売りは${sd.short.n}回で ${yen(sd.short.pnl, true)}（うちスワップ ${yen(sd.short.swap, true)}）、買いは${sd.long.n}回で ${yen(sd.long.pnl, true)}（うちスワップ ${yen(sd.long.swap, true)}）。`;
    if (lo.sharpe != null && cur.sharpe != null && lo.sharpe > cur.sharpe + 0.05)
      lines.push(`${shortTxt}売りをやめた「買いのみ」はシャープ <b>${sh(lo.sharpe)}</b> に改善。`);
    else lines.push(`${shortTxt}「買いのみ」はシャープ ${sh(lo.sharpe)} で、売りをやめても大きくは改善しない。`);
    lines.push(`比較：USD/JPYを1倍で買って持つだけでシャープ <b>${sh(bh.sharpe)}</b>、年率 ${pct(bh.cagr, true, 1)}（最大DD ${pct(bh.max_dd, false, 0)}）。`);
    const rc = S.rank_corr_halves;
    const rcTxt = rc == null ? "" : rc < 0.2 ? "前半で良かった設定が後半も良いとは言えず、<b>パラメータを選び直して勝てる根拠は弱い</b>。" : rc < 0.5 ? "前半と後半の相関は弱く、設定選びの効果は限定的。" : "設定の良し悪しは期間をまたいで比較的安定。";
    lines.push(`USD/JPYでは、パラメータ${S.n}通り中 <b>${pct(S.pct_sharpe_pos, false, 0)}</b> がシャープ>0（中央値 ${sh(S.median_sharpe)}）。前半と後半の順位相関は ${sh(rc)}。${rcTxt}`);
    const P = R.portfolio;
    if (P) {
      const c = P.current, ps = P.summary;
      const posPairs = P.pairs.filter((x) => (x.sharpe ?? 0) > 0).length;
      const strong = c.sharpe != null && c.sharpe >= 0.5 && (c.sharpe_h1 ?? 0) > 0.2 && (c.sharpe_h2 ?? 0) > 0.2;
      const weak = c.sharpe == null || c.sharpe < 0.3 || (c.sharpe_h1 ?? 0) <= 0 || (c.sharpe_h2 ?? 0) <= 0;
      const pv = strong ? "分散するとタイミングの優位性が<b>前半・後半とも</b>見える。トレンドフォロー自体は機能している可能性が高い。"
        : weak ? "分散しても<b>タイミングの優位性は確認できない</b>。"
        : "分散で一定の改善はあるが、優位性は弱い。";
      lines.push(`${P.pairs.length}ペアのポートフォリオ（スワップ除く）では、現行ルールのシャープ <b>${sh(c.sharpe)}</b>（前半 ${sh(c.sharpe_h1)} / 後半 ${sh(c.sharpe_h2)}）。プラスのペアは ${posPairs}/${P.pairs.length}、パラメータ${ps.n}通りの中央値 ${sh(ps.median_sharpe)}、順位相関 ${sh(ps.rank_corr_halves)}。${pv}`);
    }
    const Cy = R.carry;
    if (Cy) {
      const c = Cy.current, sm = Cy.summary;
      const y08 = (Cy.yearly.find((y) => y.year === 2008) || {}).ret;
      const robust = (c.sharpe ?? 0) >= 0.4 && (c.sharpe_h1 ?? 0) > 0.2 && (c.sharpe_h2 ?? 0) > 0.2 && (sm.rank_corr_halves ?? 0) >= 0.3;
      const ok = (c.sharpe ?? 0) > 0.2 && (c.sharpe_h1 ?? 0) > 0 && (c.sharpe_h2 ?? 0) > 0;
      const cv = robust ? "前半・後半とも機能し、設定を変えても崩れにくい。<b>ここまでで初めて優位性の候補と言える結果</b>。"
        : ok ? "プラスではあるが、強さ・再現性ともに確信できる水準ではない。"
        : "<b>キャリーでも安定した優位性は確認できない</b>。";
      lines.push(`キャリー（基本形、${ymd(Cy.period.start)}〜）はシャープ <b>${sh(c.sharpe)}</b>（前半 ${sh(c.sharpe_h1)} / 後半 ${sh(c.sharpe_h2)}）、年率 ${pct(c.cagr, true, 1)}、最大DD ${pct(c.max_dd, false, 0)}${y08 != null ? `、2008年 ${pct(y08, true, 0)}` : ""}。金利収入 ${pct(Cy.decomp.carry, true, 0)} に対し為替損益 ${pct(Cy.decomp.spot, true, 0)}。設定${sm.n}通りの中央値 ${sh(sm.median_sharpe)}、順位相関 ${sh(sm.rank_corr_halves)}。${cv}`);
    } else if (R.carry_error) {
      lines.push(`キャリーの検証は金利データの取得に失敗しました（${esc(R.carry_error.slice(0, 80))}）。`);
    }
    let pastLine = null;
    if (PP) {
      const x = PP.results;
      pastLine = (`<b>v2 を未使用の過去期間（1975〜2006）で検証</b>：${PP.verdict.pass ? '<b class="pass">合格</b>' : '<b class="fail">不合格</b>'}。シャープ ${sh(x.v2.main.sharpe)}（60/40 は ${sh(x.sixty40.main.sharpe)}）、最大DD ${pct(x.v2.main.max_dd, false, 0)}（60/40 は ${pct(x.sixty40.main.max_dd, false, 0)}）。長い下げ相場で効き、急落では効かない、という予想どおりの動き。`);
    }
    if (E) {
      const va = E.verdict.A, vb = E.verdict.B, A = E.results.A.main, Bm = E.results.B.main;
      const ok = (v) => (v.pass ? `<b class="pass">合格</b>` : `<b class="fail">不合格</b>`);
      lines.unshift(`<b>事前登録したETFトレンドフォロー</b>（${ymd(E.periods.main[0])}〜${ymd(E.periods.main[1])}）：A 売買両方は${ok(va)}（シャープ ${sh(A.sharpe)}、最大DD ${pct(A.max_dd, false, 0)}）、B 買いのみは${ok(vb)}（シャープ ${sh(Bm.sharpe)}、60/40は ${sh(E.bench.sixty40.main.sharpe)}）。`);
    }
    if (pastLine) lines.unshift(pastLine);
    if (RPL) lines.unshift(`<b>論文の予測ルール4つ</b>（ドルキャリー・FOMC発表日・通貨バリュー・ゴトー日を、論文の期間の後で検証）：${RPL.any_pass ? '<b class="pass">合格あり</b>' : '<b class="fail">すべて不合格</b>'}。ゴトー日は論文と逆向きだったため、売りをフォワードで記録中（FX タブ）。`);
    if (GHI && GHI.peak) lines.unshift(`<b>ゴトー日の長期の推移</b>（${GHI.years[0].year}年〜、記述的）：日本時間4時→10時のドル円の累積は ${ymd(GHI.peak.gotobi.day)} が最大で、その後は1回あたり ${sen(GHI.peak.gotobi.after_mean)}（${GHI.peak.gotobi.after_n}回、コスト前）。`);
    if (EMO) lines.unshift(`<b>経済モメンタム</b>（景気とインフレの流れで8通貨を売買、論文の期間の後で検証）：${EMO.result.pass ? '<b class="pass">合格</b>' : '<b class="fail">不合格</b>'}（シャープ ${sh(EMO.result.sharpe)}、p ${num(EMO.result.p, 2)}）。${ERT ? `当時の公表値でのやり直しも${ERT.result.pass ? '<b class="pass">合格</b>' : '<b class="fail">不合格</b>'}（シャープ ${sh(ERT.result.sharpe)}）。` : ""}`);
    if (ML) lines.unshift(`<b>機械学習フィルター</b>（fx_mom_v1 の候補を LightGBM で選別）：${ML.pass ? '<b class="pass">合格</b>' : '<b class="fail">不合格</b>'}。予測の当たり具合は AUC ${num(ML.reference.auc, 2)}（0.5 がでたらめと同じ）。`);
    $("#rs-verdict").innerHTML = lines.map((x) => `<p>${x}</p>`).join("");

    // variants
    $("#rs-variants").innerHTML = R.variants.map((x) => `
      <div class="v ${x.key === "current" ? "cur" : ""}">
        <div class="lab">${esc(x.label)}</div>
        <div class="m">
          <div><span>シャープ</span><b class="${cls(x.sharpe)}">${sh(x.sharpe)}</b></div>
          <div><span>年率</span><b class="${cls(x.cagr)}">${pct(x.cagr, true, 1)}</b></div>
          <div><span>最大DD</span><b>${pct(x.max_dd, false, 1)}</b></div>
          <div><span>取引数</span><b>${x.key.startsWith("bh") ? "保有" : x.n_trades}</b></div>
        </div>
      </div>`).join("");

    // sides
    $("#rs-sides").innerHTML = ["long", "short"].map((k) => {
      const x = sd[k];
      return `<div class="col"><h3 class="${k === "long" ? "up" : "down"}">${k === "long" ? "買い" : "売り"}</h3>
        <div><span>取引数</span><b>${x.n}</b></div>
        <div><span>勝率</span><b>${x.win_rate == null ? "—" : pct(x.win_rate, false, 0)}</b></div>
        <div><span>損益</span><b class="${cls(x.pnl)}">${yen(x.pnl, true)}</b></div>
        <div><span>うち値幅</span><b>${yen(x.price_pnl, true)}</b></div>
        <div><span>うちスワップ</span><b>${yen(x.swap, true)}</b></div>
        <div><span>平均R</span><b>${x.avg_r == null ? "—" : sh(x.avg_r)}</b></div></div>`;
    }).join("");

    renderReplicate();
    renderGotobiHistory();
    renderEconMom();
    renderMl();
    renderPortfolio();
    renderEtf();
    renderPast();

    renderCarry();

    // ---- parameter grid (target-aware)
    const FREQ = { W: "毎週", M: "毎月", Q: "四半期" };
    const momName = (v) => (v ? `${Math.round(v / 21)}か月` : "なし");
    const modeName = (v) => (v === "neutral" ? "高金利買い・低金利売り" : "円で調達");
    const carryName = (x) => `上位${x.k}・${FREQ[x.freq]}入替・モメンタム${momName(x.mom)}・${modeName(x.mode)}`;
    const carryDetail = (x) =>
      `<b>${carryName(x)}</b>：シャープ <b>${sh(x.sharpe)}</b>（前半 ${sh(x.sharpe_h1)} / 後半 ${sh(x.sharpe_h2)}）、年率 ${pct(x.cagr, true, 1)}、最大DD ${pct(x.max_dd, false, 1)}、最悪の月 ${pct(x.worst_month, true, 1)}、平均金利差 ${pct(x.avg_carry, true, 2)}`;
    const curSide = b.allow_short ? "both" : "long";
    const trendCur = (side) => (x) => x.sma === b.sma_period && x.atr_mult === b.atr_mult && x.lookback === b.breakout_lookback && x.side === side;
    const trendAxes = { row: { key: "sma", fmt: (v) => `SMA${v}` }, col: { key: "atr_mult", fmt: (v) => `×${v}` }, axesLabel: "行 SMA × 列 ATR倍率" };
    const TG = {
      usdjpy: { label: "USD/JPY", data: { grid: R.grid, summary: R.summary, period: R.period }, ...trendAxes,
        chips: [{ key: "lookback", label: "ブレイク期間", fmt: lbName }, { key: "side", label: "方向", fmt: sideName }],
        isCur: trendCur(curSide), detail: comboDetail, curLabel: "現行ルール" },
    };
    if (R.portfolio) TG.pf = { label: `${R.portfolio.pairs.length}ペア`, data: { ...R.portfolio, period: R.period }, ...trendAxes,
      chips: [{ key: "lookback", label: "ブレイク期間", fmt: lbName }], isCur: trendCur("both"), detail: comboDetail, curLabel: "現行ルール" };
    if (R.carry) TG.carry = { label: "キャリー", data: R.carry, row: { key: "k", fmt: (v) => `上位${v}` }, col: { key: "freq", fmt: (v) => FREQ[v] },
      axesLabel: "行 売買する通貨数 × 列 入れ替え頻度",
      chips: [{ key: "mom", label: "モメンタム", fmt: momName }, { key: "mode", label: "方式", fmt: modeName }],
      isCur: (x) => Object.entries(R.carry.base).every(([k, v]) => x[k] === v), detail: carryDetail, curLabel: "基本形" };
    if (!TG[rs.target]) rs.target = "usdjpy";
    const T = TG[rs.target];
    const G = T.data;
    const ax = G.grid.axes;
    const fixed = rs.target === "pf" ? { side: "both" } : {};
    rs.f = rs.f || {};
    if (!rs.f[rs.target]) {
      const cur = G.grid.rows.find(T.isCur) || G.grid.rows[0];
      rs.f[rs.target] = Object.fromEntries(T.chips.map((c) => [c.key, cur[c.key]]));
    }
    const F = { ...rs.f[rs.target], ...fixed };

    $("#rs-axes").textContent = T.axesLabel;
    $("#rs-target").innerHTML = `<span class="lbl">対象</span>` + Object.entries(TG).map(([k, t]) => `<button data-t="${k}" class="${rs.target === k ? "on" : ""}">${t.label}</button>`).join("");
    $("#rs-target").querySelectorAll("button").forEach((el) => el.addEventListener("click", () => { rs.target = el.dataset.t; rs.sel = null; renderResearch(); }));
    const chipBoxes = [$("#rs-lb"), $("#rs-side")];
    chipBoxes.forEach((box, ci) => {
      const c = T.chips[ci];
      if (!c) { box.innerHTML = ""; return; }
      const vals = ax[c.key];
      box.innerHTML = `<span class="lbl">${c.label}</span>` + vals.map((v, vi) => `<button data-vi="${vi}" class="${v === F[c.key] ? "on" : ""}">${c.fmt(v)}</button>`).join("");
      box.querySelectorAll("button").forEach((el) => el.addEventListener("click", () => { rs.f[rs.target][c.key] = vals[+el.dataset.vi]; rs.sel = null; renderResearch(); }));
    });

    const rows = G.grid.rows;
    const isCur = T.isCur;
    const heat = $("#rs-heat");
    const rvals = ax[T.row.key], cvals = ax[T.col.key];
    heat.style.gridTemplateColumns = `56px repeat(${cvals.length}, 1fr)`;
    let h = `<div class="h"></div>` + cvals.map((v) => `<div class="h">${T.col.fmt(v)}</div>`).join("");
    for (const rv of rvals) {
      h += `<div class="h row">${T.row.fmt(rv)}</div>`;
      for (const cv of cvals) {
        const x = rows.find((q) => q[T.row.key] === rv && q[T.col.key] === cv && Object.entries(F).every(([k, v]) => q[k] === v));
        if (!x) { h += `<div></div>`; continue; }
        const i = rows.indexOf(x);
        h += `<button data-i="${i}" class="${isCur(x) ? "cur" : ""} ${rs.sel === i ? "sel" : ""}" style="background:${diverge(x.sharpe)}" aria-label="シャープ ${sh(x.sharpe)}">${sh(x.sharpe)}</button>`;
      }
    }
    heat.innerHTML = h;
    heat.querySelectorAll("button").forEach((el) => el.addEventListener("click", () => { rs.sel = +el.dataset.i; renderResearch(); }));
    const selRow = rs.sel != null ? rows[rs.sel] : rows.find(isCur);
    $("#rs-cell").innerHTML = selRow ? T.detail(selRow) + (isCur(selRow) ? `（${T.curLabel}）` : "") : `セルをタップすると詳細を表示（白枠＝${T.curLabel}）`;

    // robustness
    $("#rs-split").textContent = `${T.label}・${ymd(G.period.start)}〜${ymd(G.period.split)} / ${ymd(G.period.split)}〜`;
    const SS = G.summary;
    $("#rs-robust").innerHTML = [
      kpi("シャープ>0 の割合", pct(SS.pct_sharpe_pos, false, 0), "", `${SS.n}通り・中央値 ${sh(SS.median_sharpe)}`),
      kpi("前半・後半とも>0", pct(SS.pct_both_halves_pos, false, 0)),
      kpi("順位相関（前半↔後半）", sh(SS.rank_corr_halves), "", "1に近いほど再現性あり"),
      kpi(`${T.curLabel}の順位`, SS.current_rank ? `${SS.current_rank}位` : "—", "", `${SS.n}通り中`),
    ].join("");
    $("#rs-cur-lg").textContent = T.curLabel;
    const sideKey = rs.target === "carry" ? "mode" : "side";
    $("#rs-sc-lg").innerHTML = rs.target === "carry"
      ? `<span><i class="dot both"></i>高金利買い・低金利売り</span><span><i class="dot long"></i>円で調達</span>`
      : `<span><i class="dot both"></i>売買両方</span><span><i class="dot long"></i>買いのみ</span>`;
    renderScatter(rows, isCur, T.detail, T.curLabel, (x) => (x[sideKey] === "both" || x[sideKey] === "neutral" ? "both" : "long"));
  }

  function renderEtf() {
    $("#etf-card").hidden = !E;
    if (!E) return;
    $("#etf-sub").textContent = `事前登録 ${E.prereg ? E.prereg.split(" ")[0] : ""}・${E.offline ? "合成データ（テスト用）" : "実データ"}・米ドル建て`;
    const chk = (c) => `<li><span>${c.ok ? "✓" : "✗"} ${esc(c.name)}</span><b>${c.name.includes("DD") ? pct(c.value, false, 1) : sh(c.value)} <small>${c.op === ">=" ? "≥" : ">"} ${c.name.includes("DD") ? pct(c.threshold, false, 0) : sh(c.threshold)}</small></b></li>`;
    $("#etf-verdict").innerHTML = [["A", "v1 A 売買両方"], ["B", "v1 B 買いのみ"], ["v2", "v2 60/40 80%＋A 20%（主期間は既知）"]].filter(([k]) => E.verdict[k]).map(([k, t]) => {
      const v = E.verdict[k];
      return `<div class="vd ${k === "v2" ? "wide" : ""}"><h3>${t}<span class="badge ${v.pass ? "ok" : "ng"}">${v.pass ? "合格" : "不合格"}</span></h3><ul>${v.checks.map(chk).join("")}${chk(v.holdout)}</ul></div>`;
    }).join("");
    const rowsT = [
      ["A 売買両方", E.results.A], ["B 買いのみ", E.results.B],
      ...(E.blend ? [["v2 ブレンド（60/40 80%＋A 20%）", E.blend.result]] : []),
      ["SPY 買い持ち", E.bench.spy], ["60/40（SPY・IEF）", E.bench.sixty40], ["20本の均等買い持ち", E.bench.ew],
    ];
    $("#etf-table").innerHTML = rowsT.map(([t, x], i) => `
      <div class="v ${i < (E.blend ? 3 : 2) ? "reg" : ""}">
        <div class="lab">${t}</div>
        <div class="m">
          <div><span>シャープ</span><b class="${cls(x.main.sharpe)}">${sh(x.main.sharpe)}</b></div>
          <div><span>年率</span><b class="${cls(x.main.cagr)}">${pct(x.main.cagr, true, 1)}</b></div>
          <div><span>最大DD</span><b>${pct(x.main.max_dd, false, 1)}</b></div>
          <div><span>2024〜</span><b class="${cls(x.holdout.sharpe)}">${sh(x.holdout.sharpe)}</b></div>
        </div>
      </div>`).join("");
    if (!etfChart) {
      etfChart = LC.createChart($("#etf-chart"), { ...base, timeScale: { ...base.timeScale, fixRightEdge: true }, handleScroll: false, handleScale: false, rightPriceScale: { borderVisible: false, mode: LC.PriceScaleMode.Logarithmic } });
      const fmt = { type: "custom", minMove: 0.01, formatter: (v) => v.toFixed(2) };
      etfLines = ["#338ced", "#e76624", "#00a888"].map((color) => etfChart.addSeries(LC.LineSeries, { color, lineWidth: 2, priceLineVisible: false, priceFormat: fmt }));
    }
    etfLines[0].setData(E.results.A.equity);
    etfLines[1].setData(E.blend ? E.blend.result.equity : E.results.B.equity);
    etfLines[2].setData(E.bench.sixty40.equity);
    etfChart.timeScale().fitContent();
    $("#etf-cls").innerHTML = Object.entries(E.results.A.class_contrib).map(([k, v]) => `<div><span>${k}</span><b class="${cls(v)}">${pct(v, true, 0)}</b></div>`).join("");
    const rb = E.robustness;
    $("#etf-rob").innerHTML = `<tr><th>シグナル期間</th><th>A シャープ</th><th>A 前半 / 後半</th><th>B シャープ</th></tr>` +
      rb.lookback.map((x) => `<tr><td>${x.months}か月${x.months === 12 ? "（登録）" : ""}</td><td class="${cls(x.A)}"><b>${sh(x.A)}</b></td><td><small>${sh(x.A_h1)} / ${sh(x.A_h2)}</small></td><td class="${cls(x.B)}">${sh(x.B)}</td></tr>`).join("") +
      `<tr><td>コスト2倍</td><td><b>${sh(rb.cost2x.A)}</b></td><td></td><td>${sh(rb.cost2x.B)}</td></tr>` +
      rb.leave_out.map((x) => `<tr><td>${x.class}を除く</td><td><b>${sh(x.A)}</b></td><td></td><td></td></tr>`).join("");
    $("#etf-blend").innerHTML = E.blend
      ? `<tr><th>Aの比率</th><th>シャープ</th><th>前半 / 後半</th><th>最大DD</th><th>2024〜</th></tr>` +
        `<tr><td>0%（60/40）</td><td><b>${sh(E.bench.sixty40.main.sharpe)}</b></td><td><small>${sh(E.bench.sixty40.h1.sharpe)} / ${sh(E.bench.sixty40.h2.sharpe)}</small></td><td>${pct(E.bench.sixty40.main.max_dd, false, 1)}</td><td>${sh(E.bench.sixty40.holdout.sharpe)}</td></tr>` +
        E.blend.posthoc.map((x) => `<tr><td>${Math.round(x.a_share * 100)}%${Math.abs(x.a_share - E.blend.a_share) < 1e-9 ? "（登録）" : ""}</td><td><b>${sh(x.main)}</b></td><td><small>${sh(x.h1)} / ${sh(x.h2)}</small></td><td>${pct(x.dd, false, 1)}</td><td>${sh(x.holdout)}</td></tr>`).join("")
      : "";
    const wA = Object.entries(E.results.A.latest.weights).sort((a2, b2) => Math.abs(b2[1]) - Math.abs(a2[1])).slice(0, 8).map(([k, v]) => `${k} ${v > 0 ? "+" : "−"}${Math.abs(v * 100).toFixed(0)}%`).join("・");
    const wB = Object.entries(E.results.B.latest.weights).sort((a2, b2) => b2[1] - a2[1]).map(([k, v]) => `${k} ${(v * 100).toFixed(0)}%`).join("・");
    $("#etf-note").innerHTML = `${E.blend ? `A と 60/40 の日次相関 ${sh(E.blend.corr_a_6040)}。` : ""}最新の判定（${ymd(E.results.A.latest.as_of)}）A：${wA || "なし"}<br>B：${wB || "全額現金"}<br>A の平均グロス ${num(E.results.A.avg_gross, 2)}倍・平均ネット ${num(E.results.A.avg_net, 2)}倍。損益は米ドル建て（円の為替変動を含まない）。寄与は日次超過リターンの単純合計。`;
  }

  async function getJSON(url) {
    try {
      const r = await fetch(`${url}?t=${Date.now()}`, { cache: "no-store" });
      return r.ok ? await r.json() : null;
    } catch (_) {
      return null;
    }
  }

  async function loadEtfPaper() {
    [EP, E, PP, AL, GT, EF, EVI] = await Promise.all([getJSON("research/etf_paper.json"), getJSON("research/etf.json"), getJSON("research/past.json"), getJSON("research/alpaca.json"), getJSON("research/gotobi_paper.json"), getJSON("research/econmom_paper.json"), getJSON("data/evidence.json")]);
  }

  const CLS = { SPY: "株式", IWM: "株式", EFA: "株式", EEM: "株式", EWJ: "株式", TLT: "債券", IEF: "債券", LQD: "債券", TIP: "債券", EMB: "債券",
    GLD: "商品", SLV: "商品", USO: "商品", DBC: "商品", DBA: "商品", UUP: "通貨", FXE: "通貨", FXY: "通貨", FXA: "通貨", VNQ: "不動産" };
  const preregUrl = () => {
    const h = location.hostname;
    if (h.endsWith(".github.io")) return `https://github.com/${h.split(".")[0]}/${location.pathname.split("/")[1]}/blob/main/PREREGISTRATION.md`;
    return "https://github.com/66088kobayashi-ship-it/fx-paper-trader/blob/main/PREREGISTRATION.md";
  };

  function renderAlloc() {
    const share = EP ? EP.a_share : 0.2;
    const a = (EP && EP.current_a && EP.current_a.weights) || {};
    const eff = {};
    for (const [k, v] of Object.entries({ SPY: 0.6, IEF: 0.4 })) eff[k] = (eff[k] || 0) + (1 - share) * v;
    for (const [k, v] of Object.entries(a)) eff[k] = (eff[k] || 0) + share * v;
    const rows = Object.entries(eff).filter(([, v]) => Math.abs(v) >= 0.0005).sort((x, y) => y[1] - x[1]);
    const mx = Math.max(...rows.map(([, v]) => Math.abs(v)), 0.01);
    const gross = rows.reduce((t, [, v]) => t + Math.abs(v), 0), net = rows.reduce((t, [, v]) => t + v, 0);
    $("#ep-alloc-sub").textContent = EP && EP.current_a.signal_date ? `${ymd(EP.current_a.signal_date)} 判定・グロス ${num(gross, 2)}倍・ネット ${num(net, 2)}倍` : "";
    $("#ep-alloc-bars").innerHTML = `<div class="hd"><span></span><span>売り</span><span>買い</span><span></span></div>` + rows.map(([k, v]) => {
      const w = (Math.abs(v) / mx) * 100;
      return `<div class="r" title="${k} ${pct(v, true, 1)}"><span class="k">${k}<small>${CLS[k] || ""}</small></span>
        <span class="neg">${v < 0 ? `<i style="width:${w}%"></i>` : ""}</span><span class="pos">${v > 0 ? `<i style="width:${w}%"></i>` : ""}</span>
        <span class="v">${pct(v, true, 1)}</span></div>`;
    }).join("");
    $("#ep-alloc-note").innerHTML = `資産全体に対する比率。60/40部分（80%）とトレンド部分（20%）を合算した実質の持ち高です。マイナスは売り（空売り）で、現物の買いだけでは再現できません。トレンド部分は毎月末に判定し、翌営業日から入れ替えます。`;
  }

  function renderEtfBacktest() {
    if (!E || !E.blend) { $("#ep-bt-table").innerHTML = ""; $("#ep-bt-note").textContent = "検証結果を読み込めませんでした。"; return; }
    const rows = [["v2 ブレンド", E.blend.result], ["60/40", E.bench.sixty40], ["SPY 買い持ち", E.bench.spy]];
    $("#ep-bt-table").innerHTML = `<tr><th></th><th>シャープ<br><small>2007〜23</small></th><th>最大DD<br><small>2007〜23</small></th><th>シャープ<br><small>2024〜</small></th></tr>` +
      rows.map(([t, x]) => `<tr><td>${t}</td><td><b>${sh(x.main.sharpe)}</b></td><td>${pct(x.main.max_dd, false, 0)}</td><td><b>${sh(x.holdout.sharpe)}</b></td></tr>`).join("");
    const v = E.verdict.v2;
    $("#ep-bt-note").innerHTML = `事前登録の判定：${v.pass ? '<b class="pass">合格</b>' : '<b class="fail">不合格</b>'}。ただし2007〜2023年は登録前に結果が見えていた期間なので弱い証拠です。本当の検証は 2024年以降とこのフォワードです。詳細は「検証」タブ。`;
  }

  function renderEtfRules() {
    $("#ep-rules").innerHTML = [
      `<b>配分</b>：60/40（SPY 60%・IEF 40%）を 80%、トレンドフォロー（A）を 20%`,
      `<b>トレンド部分</b>：株・債券・商品・通貨・不動産の ETF 20本。過去12か月のリターン（無リスク金利を差し引き）がプラスなら買い、マイナスなら売り。値動きの小さい ETF ほど多く持ち、全体の振れ幅を年10%に保つ（上限2倍）`,
      `<b>売買</b>：毎月末の終値で判定し、翌営業日から適用。入れ替えコスト 5bp、売りの貸株料 年0.5%`,
      `<b>記録</b>：2026/12/02 の米国終値を 1 として、毎営業日の終値で基準価額を追記（過去は書き換えない）。平日の日本時間 朝7:41ごろ更新`,
      `<b>評価</b>：2027/12/31 と 2028/12/31。2年時点でシャープが 60/40 より 0.2 以上低い、または最大DDが 60/40 より深ければ採用しない`,
      `<b>事前登録</b>：<a href="${preregUrl()}" target="_blank" rel="noopener">PREREGISTRATION.md</a>（結果を見る前に固定したルールと基準）`,
    ].map((x) => `<li>${x}</li>`).join("");
  }

  function renderEtfPast() {
    $("#ep-past").hidden = !PP;
    if (!PP) return;
    const R2 = PP.results;
    const rows = [["v2 ブレンド", R2.v2], ["60/40", R2.sixty40], ["S&P500（配当込み）", R2.spx]];
    $("#ep-past-table").innerHTML = `<tr><th></th><th>シャープ</th><th>前半 / 後半</th><th>最大DD</th></tr>` +
      rows.map(([t, x]) => `<tr><td>${t}</td><td><b>${sh(x.main.sharpe)}</b></td><td><small>${sh(x.h1.sharpe)} / ${sh(x.h2.sharpe)}</small></td><td>${pct(x.main.max_dd, false, 0)}</td></tr>`).join("");
    $("#ep-past-note").innerHTML = `事前登録の判定：${PP.verdict.pass ? '<b class="pass">合格</b>' : '<b class="fail">不合格</b>'}（一度も見ていない期間）。ただし当時はETFがないため指数などで代用し、為替は金利差を含まない。トレンド部分の効果はこの時代のほうがずっと大きかった（A単体のシャープ ${sh(R2.A.main.sharpe)}、2007〜2023年は ${E ? sh(E.results.A.main.sharpe) : "—"}）。詳細は「検証」タブ。`;
  }

  // ---------- fx_replicate_v1 / fx_meta_v1 (research tab)
  const bp = (v) => (v == null ? "—" : `${sign(v)}${Math.abs(v).toFixed(1)}bp`);
  const RP_NAME = { H1: "ドルキャリー", H2: "FOMC発表日", H3: "通貨バリュー", H4: "ゴトー日の買い" };
  function renderReplicate() {
    $("#rp-card").hidden = !RPL;
    if (!RPL) return;
    const X = RPL.results;
    $("#rp-sub").textContent = `論文の期間の後・事前登録 fx_replicate_v1・${jst(RPL.generated_at)} 計算`;
    $("#rp-verdict").innerHTML = ["H1", "H2", "H3", "H4"].map((h) => {
      const x = X[h];
      const detail = h === "H2" ? `1回 ${bp(x.mean_event_bps)}（コスト前 ${bp(x.mean_event_gross_bps)}）・${x.n_events}回`
        : h === "H4" ? `1回 ${sen(x.mean_event_pips)}・勝率 ${pct(x.win_rate, false, 0)}・${x.n_events}回`
        : `年率 ${pct(x.ann_return, true, 1)}・最大DD ${pct(x.max_dd, false, 0)}`;
      return `<div class="vd"><h3>${RP_NAME[h]}<span class="badge ${x.pass ? "ok" : "ng"}">${x.pass ? "合格" : "不合格"}</span></h3><ul>
        <li><span>シャープ</span><b class="${cls(x.sharpe)}">${sh(x.sharpe)}</b></li>
        <li><span>前半 / 後半</span><b><small>${sh(x.sharpe_h1)} / ${sh(x.sharpe_h2)}</small></b></li>
        <li><span>p（補正後）</span><b>${num(x.p_holm, 2)}</b></li>
        <li><span>${ymd(x.start)}〜</span><b><small>${detail}</small></b></li></ul></div>`;
    }).join("");
    if (!rpChart) {
      rpChart = LC.createChart($("#rp-chart"), { ...base, timeScale: { ...base.timeScale, fixRightEdge: true }, handleScroll: false, handleScale: false });
      const fmt = { type: "custom", minMove: 0.001, formatter: (v) => v.toFixed(2) };
      rpLines = ["#338ced", "#e76624", "#00a888"].map((color) => rpChart.addSeries(LC.LineSeries, { color, lineWidth: 2, priceLineVisible: false, priceFormat: fmt }));
    }
    ["H1", "H2", "H3"].forEach((h, i) => rpLines[i].setData(RPL.equity[h] || []));
    rpChart.timeScale().fitContent();
    const ins = (h) => (X[h].in_sample ? `${sh(X[h].in_sample.sharpe)}（${X[h].in_sample.period[0].slice(0, 4)}〜${X[h].in_sample.period[1].slice(0, 4)}）` : "—");
    $("#rp-note").innerHTML = `論文：ドルキャリー Lustig ほか（2014、データ 1983〜2010年）、FOMC Mueller ほか（2017、1994〜2010年）、通貨バリュー Asness ほか（2013、〜2011年）、ゴトー日 秋山ほか（2021、2003〜2019年）。どれも論文のルールを変えず、論文の期間より後のデータだけで判定し、4つ同時に検定したので Holm 法で補正。シャープと累積（グラフ、1が起点）はコスト控除後。論文の期間と重なる部分（参考）のシャープ：ドルキャリー ${ins("H1")}、通貨バリュー ${ins("H3")}。ゴトー日は、ゴトー日以外の日（${sen(X.H4.other_days_mean_pips)}・${X.H4.other_days_n}日）と比べて逆向きに下がっていたため、売りを gotobi_short_v1 として 2026/12/04 から記録中。`;
  }

  // ---------- gotobi long-run history (descriptive) / fx_econmom_v1
  function renderGotobiHistory() {
    $("#gh-card").hidden = !GHI;
    if (!GHI) return;
    const P = Object.fromEntries(GHI.periods.map((p) => [p.label, p]));
    const pk = GHI.peak.gotobi, cc = GHI.crosscheck;
    $("#gh-sub").textContent = `${GHI.source}・${ymd(GHI.hours.first.slice(0, 10))}〜${ymd(GHI.hours.last.slice(0, 10))}・記述的（判定には使わない）`;
    const pv = (p) => (p ? `${sen(p.mean_g)}` : "—");
    const ps = (p) => (p ? `${p.n_g}回・t ${num(p.t_g, 1)}・ほかの日 ${sen(p.mean_o)}` : "");
    $("#gh-kpis").innerHTML = [
      kpi("論文の期間（〜2019/6）", pv(P["論文の期間"]), cls(P["論文の期間"] && P["論文の期間"].mean_g), ps(P["論文の期間"])),
      kpi("論文の後（2019/7〜）", pv(P["論文の後"]), cls(P["論文の後"] && P["論文の後"].mean_g), ps(P["論文の後"])),
      kpi("累積が最大だった日", ymd(pk.day), "", `その後 1回 ${sen(pk.after_mean)}（${pk.after_n}回）`),
      kpi("yfinance との一致", cc && cc.corr_ex_monday != null ? `相関 ${num(cc.corr_ex_monday, 2)}` : "—", "", cc ? `${cc.n}日・月曜を除く` : ""),
    ].join("");
    if (!ghChart) {
      ghChart = LC.createChart($("#gh-chart"), { ...base, timeScale: { ...base.timeScale, fixRightEdge: true }, handleScroll: false, handleScale: false });
      const fmt = { type: "custom", minMove: 1, formatter: (v) => `${Math.round(v)}銭` };
      ghLines = ["#338ced", "#e76624"].map((color) => ghChart.addSeries(LC.LineSeries, { color, lineWidth: 2, priceLineVisible: false, priceFormat: fmt }));
    }
    ghLines[0].setData(GHI.cum.map((x) => ({ time: x.time, value: x.g })));
    ghLines[1].setData(GHI.cum.map((x) => ({ time: x.time, value: x.x })));
    ghChart.timeScale().fitContent();
    $("#gh-years").innerHTML = `<tr><th>年</th><th>ゴトー日</th><th>ほかの日</th><th>差</th></tr>` +
      GHI.years.map((y) => `<tr><td>${y.year}</td><td class="${cls(y.mean_g)}"><b>${sen(y.mean_g)}</b> <small>${y.n_g}回</small></td><td><small>${sen(y.mean_o)}</small></td><td class="${cls(y.diff)}">${sen(y.diff)}</td></tr>`).join("");
    const xk = GHI.peak.excess;
    $("#gh-note").innerHTML = `ゴトー日（5・10日、休日なら前の営業日）に日本時間4時に買って10時に売った場合の値動き（スプレッドなどのコストは引いていない）。オレンジは同じ年のほかの営業日の平均を引いた「ゴトー日らしさ」で、最大は ${ymd(xk.day)}、その後は1回あたり ${sen(xk.after_mean)}。データは Dukascopy の公開1時間足（BID）。月曜は市場が開く時刻が違うため、yfinance との比較から除いた。いま記録中の gotobi_short_v1 は登録後のデータだけで判定するので、この集計で判定は変わらない。`;
  }

  function renderEconMom() {
    $("#em-card").hidden = !EMO;
    if (!EMO) return;
    const x = EMO.result, rf = EMO.reference;
    $("#em-sub").textContent = `8通貨・${ymd(x.start)}〜${ymd(x.end)}・事前登録 fx_econmom_v1`;
    const vd = (title, y) => `<div class="vd wide"><h3>${title}<span class="badge ${y.pass ? "ok" : "ng"}">${y.pass ? "合格" : "不合格"}</span></h3><ul>${y.criteria.map((c) => `<li><span>${c.pass ? "✓" : "✗"} ${esc(c.label)}</span></li>`).join("")}</ul></div>`;
    $("#em-verdict").innerHTML = vd("Dahlquist & Hasseltoft（2020）", x) +
      (ERT ? vd(`当時の公表値でやり直し（シャープ ${sh(ERT.result.sharpe)}・p ${num(ERT.result.p, 2)}）`, ERT.result) : "");
    $("#em-kpis").innerHTML = [
      kpi("シャープ（コスト控除後）", sh(x.sharpe), cls(x.sharpe), `年率 ${pct(x.ann_return, true, 1)}・前半 ${sh(x.sharpe_h1)} / 後半 ${sh(x.sharpe_h2)}`),
      kpi("p（片側）", num(x.p, 2), "", `t ${num(x.t, 2)}・コスト前のシャープ ${sh(x.gross_sharpe)}`),
      kpi("景気だけ / インフレだけ", `${sh(rf.activity.sharpe)} / ${sh(rf.inflation.sharpe)}`, "", "シャープ（参考）"),
      kpi("論文の期間と重なる部分", sh(rf.in_sample.sharpe), cls(rf.in_sample.sharpe), `${rf.in_sample.period[0].slice(0, 4)}〜${rf.in_sample.period[1].slice(0, 7).replace("-", "/")}（参考）`),
    ].join("");
    if (!emChart) {
      emChart = LC.createChart($("#em-chart"), { ...base, timeScale: { ...base.timeScale, fixRightEdge: true }, handleScroll: false, handleScale: false });
      const fmt = { type: "custom", minMove: 0.001, formatter: (v) => v.toFixed(2) };
      emLines = ["#338ced", "#e76624", "#00a888"].map((color) => emChart.addSeries(LC.LineSeries, { color, lineWidth: 2, priceLineVisible: false, priceFormat: fmt }));
    }
    ["all", "activity", "inflation"].forEach((k, i) => emLines[i].setData(EMO.equity[k] || []));
    emChart.timeScale().fitContent();
    const used = [...new Set((EMO.coverage || []).filter((c) => c.freq === "Q").map((c) => c.ccy))];
    const lw = EMO.latest_weights;
    const legs = (pos) => (lw ? Object.entries(lw).filter(([k, v]) => k !== "date" && k !== "JPY" && (pos ? v > 0.005 : v < -0.005)).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1])).map(([k, v]) => `${k} ${Math.round(Math.abs(v) * 100)}%`).join("・") : "");
    $("#em-note").innerHTML = `景気（鉱工業生産・小売販売・失業率）とインフレ（消費者物価）の1〜60か月の流れが強い半分の通貨を買い、弱い半分を売る120通りを、値動きの大きさの逆数で合成（OECD の経済指標、毎月入れ替え）。論文のデータは2017年3月までなので、2017年4月以降だけで判定。累積（1が起点）とシャープはコスト控除後。論文との違い：生産者物価なし（OECD が公表をやめた）、8通貨、フォワードの代わりに政策金利。${used.length ? `四半期の指標を使う通貨：${used.join("・")}。` : ""}キャリーとの日次相関 ${sh(rf.corr_carry)}（同じ方向に賭けている部分が大きい）。${lw ? `${ymd(lw.date)} の配分（資産に対する割合、残りは円）：買い ${legs(true) || "なし"}／売り ${legs(false) || "なし"}。` : ""}${ERT ? `当時の公表値（OECD の改定履歴、${ERT.reference.editions[0].slice(0, 4)}〜${ERT.reference.editions[1].slice(0, 4)}年の各月の版）で景気の指標を置き換えたやり直しは${ERT.result.pass ? "合格" : "不合格"}（改定後の値との日次相関 ${sh(ERT.reference.corr_v1)}、景気だけのシャープ ${sh(ERT.reference.activity_sharpe)}／改定後 ${sh(ERT.reference.v1_activity_sharpe)}）。` : ""}合格したので、FX タブでフォワード（fx_econmom_fwd_v1）を記録中。`;
  }

  function renderMl() {
    $("#ml-card").hidden = !ML;
    if (!ML) return;
    const f = ML.filtered, u = ML.unfiltered, n = ML.null, ref = ML.reference;
    $("#ml-sub").textContent = `8ペア・${ymd(ML.period.start)}〜${ymd(ML.period.end)}・事前登録 fx_meta_v1`;
    $("#ml-verdict").innerHTML = `<div class="vd wide"><h3>fx_mom_v1 の候補を LightGBM で選別<span class="badge ${ML.pass ? "ok" : "ng"}">${ML.pass ? "合格" : "不合格"}</span></h3><ul>${ML.criteria.map((c) => `<li><span>${c.pass ? "✓" : "✗"} ${esc(c.label)}</span></li>`).join("")}</ul></div>`;
    $("#ml-kpis").innerHTML = [
      kpi("シャープ（フィルター後）", sh(f.sharpe), cls(f.sharpe), `フィルターなし ${sh(u.sharpe)}`),
      kpi("採用したトレード", `${f.n_trades}回`, "", `候補の ${pct(ML.accept_rate, false, 1)}・なしなら ${u.n_trades}回`),
      kpi("予測の当たり具合", `AUC ${num(ref.auc, 2)}`, ref.auc != null && ref.auc < 0.5 ? "down" : "", "0.5 = でたらめと同じ"),
      kpi("ランダムに選んだ場合", `${pct(n.beat, false, 0)}に勝ち`, "", `同じ採用率で${n.runs}回・中央値 ${sh(n.median)}`),
    ].join("");
    if (!mlChart) {
      mlChart = LC.createChart($("#ml-chart"), { ...base, timeScale: { ...base.timeScale, fixRightEdge: true }, handleScroll: false, handleScale: false });
      const fmt = { type: "custom", minMove: 1, formatter: (v) => `${Math.round(v / 1e4)}万` };
      mlLines = ["#e76624", "#00a888"].map((color) => mlChart.addSeries(LC.LineSeries, { color, lineWidth: 2, priceLineVisible: false, priceFormat: fmt }));
    }
    mlLines[0].setData(ML.equity.filtered); mlLines[1].setData(ML.equity.unfiltered);
    mlChart.timeScale().fitContent();
    $("#ml-q").innerHTML = `<tr><th>予測確率</th><th>回数</th><th>勝率</th><th>平均R</th></tr>` +
      ref.quintiles.map((q) => `<tr><td>${num(q.p_lo, 2)}〜${num(q.p_hi, 2)}</td><td>${q.n}</td><td>${pct(q.win, false, 0)}</td><td class="${cls(q.avg_r)}"><b>${sh(q.avg_r)}</b></td></tr>`).join("");
    $("#ml-note").innerHTML = `候補 ${ML.n_candidates.main} 回を、その時点で決済済みの過去の候補だけで毎年学習したモデルで判定（未来の情報は使わない）。シャープがフィルターなしより良く見えるのは、ほとんど取引しなかったため。予測確率が高い候補ほど平均R が悪く、過去に見つけたパターンがその後の期間では逆に出た。グラフは8ペアの合計（各ペア100万円）。`;
  }

  function renderPast() {
    $("#past-card").hidden = !PP;
    if (!PP) return;
    const v = PP.verdict, R2 = PP.results;
    const chk = (c) => `<li><span>${c.ok ? "✓" : "✗"} ${esc(c.name)}</span><b>${c.name.includes("DD") ? pct(c.value, false, 1) : sh(c.value)} <small>≥ ${c.name.includes("DD") ? pct(c.threshold, false, 1) : sh(c.threshold)}</small></b></li>`;
    $("#past-verdict").innerHTML = `<div class="vd wide"><h3>v2（60/40 80%＋A 20%）・1975〜2006<span class="badge ${v.pass ? "ok" : "ng"}">${v.valid ? (v.pass ? "合格" : "不合格") : "無効"}</span></h3><ul>${v.checks.map(chk).join("")}</ul></div>`;
    const rows = [["v2 ブレンド", R2.v2, true], ["60/40", R2.sixty40], ["A（トレンド）単体", R2.A], ["S&P500（配当込み）", R2.spx]];
    $("#past-table").innerHTML = rows.map(([t, x, reg]) => `
      <div class="v ${reg ? "reg" : ""}"><div class="lab">${t}</div><div class="m">
        <div><span>シャープ</span><b class="${cls(x.main.sharpe)}">${sh(x.main.sharpe)}</b></div>
        <div><span>年率</span><b class="${cls(x.main.cagr)}">${pct(x.main.cagr, true, 1)}</b></div>
        <div><span>最大DD</span><b>${pct(x.main.max_dd, false, 1)}</b></div>
        <div><span>前半/後半</span><b><small>${sh(x.h1.sharpe)}/${sh(x.h2.sharpe)}</small></b></div>
      </div></div>`).join("");
    if (!ppChart) {
      ppChart = LC.createChart($("#past-chart"), { ...base, timeScale: { ...base.timeScale, fixRightEdge: true }, handleScroll: false, handleScale: false, rightPriceScale: { borderVisible: false, mode: LC.PriceScaleMode.Logarithmic } });
      const fmt = { type: "custom", minMove: 0.01, formatter: (x) => x.toFixed(1) };
      ppLines = ["#338ced", "#e76624", "#00a888"].map((color) => ppChart.addSeries(LC.LineSeries, { color, lineWidth: 2, priceLineVisible: false, priceFormat: fmt }));
    }
    ppLines[0].setData(PP.equity.A); ppLines[1].setData(PP.equity.v2); ppLines[2].setData(PP.equity.sixty40);
    ppChart.timeScale().fitContent();
    $("#past-crises").innerHTML = `<tr><th>局面</th><th>v2</th><th>60/40</th><th>A</th><th>S&P</th></tr>` +
      PP.crises.map((c) => `<tr><td>${esc(c.label)}</td><td class="${cls(c.v2 - c.sixty40)}"><b>${pct(c.v2, true, 1)}</b></td><td>${pct(c.sixty40, true, 1)}</td><td><small>${pct(c.A, true, 0)}</small></td><td><small>${pct(c.spx, true, 0)}</small></td></tr>`).join("");
    $("#past-cls").innerHTML = Object.entries(PP.class_contrib_A).map(([k, x]) => `<div><span>${k}</span><b class="${cls(x)}">${pct(x, true, 0)}</b></div>`).join("");
    const used = PP.assets.map((a2) => a2.name).join("・");
    $("#past-note").innerHTML = `v2 の色は 60/40 との比較（v2 が上回れば緑）。使用資産（${PP.assets.length}）：${used}。${PP.data_info && PP.data_info.fallback ? "FRED に接続できなかったため、米国債利回りは Yahoo、為替は BIS を使用（結果を見る前に事前登録へ追記）。" : ""}為替は金利差を含まず、米国以外の株価指数は配当を含まない。A と 60/40 の日次相関 ${sh(PP.corr_A_6040)}。`;
  }

  const usd = (v, s = false) => (v == null ? "—" : (s ? sign(v) : v < 0 ? "−" : "") + "$" + nf0.format(Math.abs(Math.round(v))));
  function renderAlpaca() {
    const on = AL && AL.status && AL.status !== "not_configured";
    ["#al-kpis", "#al-lg", "#al-chart", "#al-pos", "#al-ord-h", "#al-orders"].forEach((q) => ($(q).style.display = on ? "" : "none"));
    if (!on) {
      $("#al-sub").textContent = "未設定";
      $("#al-note").innerHTML = `Alpaca のペーパー口座の API キーを GitHub の Secrets（<code>ALPACA_API_KEY_ID</code>・<code>ALPACA_API_SECRET_KEY</code>）に登録すると、平日の米国市場終了後に v2 の配分どおり自動で発注し、ここに実際の約定と理論値のズレを表示します。`;
      return;
    }
    const ac = AL.account || {}, sl = AL.slippage || {};
    const last = AL.equity.length ? AL.equity[AL.equity.length - 1].value : null;
    const th = AL.theoretical.length ? AL.theoretical[AL.theoretical.length - 1].value : null;
    $("#al-sub").textContent = `${AL.status === "disabled" ? "停止中（TRADING_DISABLED）" : "稼働中"}・${ymd(AL.signal)} 判定の配分・${jst(AL.updated_at)} 更新`;
    $("#al-kpis").innerHTML = [
      kpi("口座残高", usd(ac.equity), "", `現金 ${usd(ac.cash)}`),
      kpi("開始からの損益", last == null ? "—" : pct(last - 1, true, 2), cls(last - 1), AL.baseline ? `${ymd(AL.baseline.date)} 起点` : ""),
      kpi("理論値との差", last == null || th == null ? "—" : pct(last - th, true, 2), cls(last - th), "約定・端数・入れ替え頻度の差"),
      kpi("約定コスト", sl.avg_bps == null ? "—" : `${sign(sl.avg_bps)}${Math.abs(sl.avg_bps).toFixed(1)}bp`, sl.avg_bps > 0 ? "down" : "", `${sl.n_filled}件・${usd(sl.cost_usd, true)}${sl.n_rejected ? `・拒否 ${sl.n_rejected}` : ""}`),
    ].join("");
    if (!alChart) {
      alChart = LC.createChart($("#al-chart"), { ...base, timeScale: { ...base.timeScale, fixRightEdge: true }, handleScroll: false, handleScale: false });
      const fmt = { type: "custom", minMove: 0.0001, formatter: (v) => v.toFixed(3) };
      alLines = ["#338ced", "#e76624"].map((color) => alChart.addSeries(LC.LineSeries, { color, lineWidth: 2, priceLineVisible: false, priceFormat: fmt }));
    }
    alLines[0].setData(AL.equity);
    alLines[1].setData(AL.theoretical);
    alChart.timeScale().fitContent();
    $("#al-pos").innerHTML = `<tr><th>銘柄</th><th>保有 / 目標</th><th>比率</th><th>目標比率</th></tr>` +
      AL.positions.filter((p) => p.qty || p.target).sort((a2, b2) => Math.abs(b2.w_target) - Math.abs(a2.w_target)).map((p) =>
        `<tr><td>${esc(p.symbol)}</td><td>${nf0.format(p.qty)} / ${nf0.format(p.target)}${p.qty !== p.target ? " ⏳" : ""}</td><td>${pct(p.w_actual, true, 1)}</td><td><small>${pct(p.w_target, true, 1)}</small></td></tr>`).join("");
    const st = { filled: "約定", new: "受付", accepted: "受付", rejected: "拒否", canceled: "取消", expired: "失効", partially_filled: "一部約定" };
    $("#al-orders").innerHTML = `<tr><th>銘柄</th><th>売買</th><th>状態</th><th>コスト</th></tr>` +
      AL.orders.slice().reverse().slice(0, 12).map((o) => `<tr><td>${esc(o.symbol)}</td><td>${o.side === "buy" ? "買" : "売"} ${nf0.format(o.qty)}</td><td>${st[o.status] || esc(o.status || "")}</td><td><small>${o.slippage_bps == null ? "—" : `${sign(o.slippage_bps)}${Math.abs(o.slippage_bps).toFixed(1)}bp`}</small></td></tr>`).join("");
    const us = Object.keys(AL.unshortable || {});
    $("#al-note").innerHTML = `${us.length ? `<b>空売りできず目標から外した銘柄</b>：${us.map((k) => `${esc(k)}（目標 ${pct(AL.unshortable[k].weight, true, 1)}）`).join("・")}。理論値とのズレの原因の一つ。<br>` : ""}注文は米国市場終了後に出し、翌営業日の寄り付きで約定します。コストは「判定日の終値」と「実際の約定価格」の差（プラスは不利）。売り⇔買いの入れ替えは2日に分けて行います。止めるときはリポジトリに <code>state/TRADING_DISABLED</code> を作成。`;
  }

  function renderEtfPaper() {
    renderAlpaca();
    renderAlloc();
    renderEtfBacktest();
    renderEtfPast();
    renderEtfRules();
    if (!EP || !EP.nav || EP.nav.length < 2) {
      $("#etfp-sub").textContent = "60/40 80%＋トレンド 20%";
      $("#etfp-kpis").innerHTML = "";
      $("#etfp-chart").style.display = "none";
      $("#etfp-lg").style.display = "none";
      $("#etfp-note").innerHTML = `2026/12/02 の米国市場の終値を起点に記録を始めます。最初の成績が出るのは日本時間 12/4 朝 7:41 ごろの更新からです。`;
      return;
    }
    const S2 = EP.summary;
    $("#etfp-chart").style.display = "";
    $("#etfp-lg").style.display = "";
    $("#etfp-sub").textContent = `${ymd(EP.start)}〜${ymd(EP.last_date)}・${EP.days}営業日`;
    const diff = S2.blend.ret - S2.sixty40.ret;
    $("#etfp-kpis").innerHTML = [
      kpi("v2 ブレンド", pct(S2.blend.ret, true, 2), cls(S2.blend.ret), `最大DD ${pct(S2.blend.max_dd, false, 1)}`),
      kpi("60/40", pct(S2.sixty40.ret, true, 2), cls(S2.sixty40.ret), `最大DD ${pct(S2.sixty40.max_dd, false, 1)}`),
      kpi("差（ブレンド − 60/40）", pct(diff, true, 2), cls(diff), "短期の差に意味はない"),
      kpi("トレンド部分（A）単体", pct(S2.a.ret, true, 2), cls(S2.a.ret), `最大DD ${pct(S2.a.max_dd, false, 1)}`),
    ].join("");
    if (!epChart) {
      epChart = LC.createChart($("#etfp-chart"), { ...base, timeScale: { ...base.timeScale, fixRightEdge: true }, handleScroll: false, handleScale: false });
      const fmt = { type: "custom", minMove: 0.0001, formatter: (v) => v.toFixed(3) };
      epLines = ["#e76624", "#00a888"].map((color) => epChart.addSeries(LC.LineSeries, { color, lineWidth: 2, priceLineVisible: false, priceFormat: fmt }));
    }
    epLines[0].setData(EP.nav.map((x) => ({ time: x.time, value: x.blend })));
    epLines[1].setData(EP.nav.map((x) => ({ time: x.time, value: x.sixty40 })));
    epChart.timeScale().fitContent();
    const w = Object.entries(EP.current_a.weights || {}).sort((a2, b2) => Math.abs(b2[1]) - Math.abs(a2[1])).slice(0, 10)
      .map(([k, v]) => `${k} ${v > 0 ? "+" : "−"}${Math.abs(v * 100).toFixed(0)}%`).join("・");
    $("#etfp-note").innerHTML = `基準価額は開始日を 1 とした値（米ドル建て）。数週間〜数か月の差はほぼ偶然で、判断に使えるのは評価日（${EP.next_review.map(ymd).join("・")}）の結果です。`;
  }

  // ---------- gotobi_short_v1 forward (FX tab)
  const sen = (v, s = true) => (v == null ? "—" : `${s ? sign(v) : v < 0 ? "−" : ""}${Math.abs(v).toFixed(1)}銭`);
  function renderEconFwd() {
    $("#ef-rules").innerHTML = [
      `<b>中身</b>：景気（鉱工業生産・小売販売・失業率）とインフレ（消費者物価）の1〜60か月の流れが強い半分の通貨を買い、弱い半分を売る120通りを、値動きの大きさの逆数で合成（8通貨・円建て）。2017〜2026年の検証で合格（シャープ 0.44）`,
      `<b>判定</b>：月の最後の平日が過ぎたあとの最初の実行（平日10時53分ごろ）で、その時点で公表されている OECD のデータで計算。新しい配分はその日（ロンドンの日付）の終値から`,
      `<b>記録</b>：日足が確定するたびに損益（為替の値動き＋金利差−コスト）を追記し、過去は書き換えない。元本100万円`,
      `<b>評価</b>：2028/12/31 にシャープが −0.5 未満なら中止。2029/12/31 にシャープ > 0 なら続ける（3年では効果の有無までは判定できない）`,
      `<b>事前登録</b>：<a href="${preregUrl()}" target="_blank" rel="noopener">PREREGISTRATION.md</a>`,
    ].map((x) => `<li>${x}</li>`).join("");
    if (!EF) {
      $("#ef-sub").textContent = "フォワード";
      ["#ef-kpis", "#ef-w"].forEach((q) => ($(q).innerHTML = ""));
      $("#ef-chart").style.display = "none";
      $("#ef-note").textContent = "記録を読み込めませんでした。";
      return;
    }
    const cur = EF.current, s = EF.stats || {};
    const legs = (pos) => (cur ? Object.entries(cur.weights).filter(([k, v]) => k !== "JPY" && (pos ? v > 0.005 : v < -0.005))
      .sort((a, b) => Math.abs(b[1]) - Math.abs(a[1])).map(([k, v]) => `${k} ${Math.round(Math.abs(v) * 100)}%`).join("・") : "");
    $("#ef-sub").textContent = EF.last_date ? `${ymd(EF.equity[0].time)}〜${ymd(EF.last_date)}・${EF.equity.length}日` : "フォワード・記録開始前";
    $("#ef-kpis").innerHTML = [
      kpi("損益（開始から）", pct(EF.nav - 1, true, 2), cls(EF.nav - 1), EF.last_date ? `${yen(EF.pnl_yen, true)}（元本100万円）` : "まだ記録なし"),
      kpi("シャープ", sh(s.sharpe), cls(s.sharpe), s.n >= 20 ? `${s.n}日・年率 ${pct(s.ann_return, true, 1)}` : "20日分たまったら表示"),
      kpi("いまの配分", cur ? `${ymd(cur.month)}末の判定` : "—", "", cur ? `買い ${legs(true) || "なし"}／売り ${legs(false) || "なし"}` : ""),
      kpi("次の判定", ymd(EF.next_decision), EF.pending ? "down" : "", EF.pending ? `⚠ ${ymd(EF.pending.month)}末の判定待ち（データ取得に失敗）` : "月末のあとの最初の実行"),
    ].join("");
    const show = EF.equity.length >= 2;
    $("#ef-chart").style.display = show ? "" : "none";
    if (show) {
      if (!efChart) {
        efChart = LC.createChart($("#ef-chart"), { ...base, timeScale: { ...base.timeScale, fixRightEdge: true }, handleScroll: false, handleScale: false });
        efLine = efChart.addSeries(LC.BaselineSeries, {
          baseValue: { type: "price", price: 0 },
          topLineColor: C.up, topFillColor1: "rgba(34,197,94,0.28)", topFillColor2: "rgba(34,197,94,0.02)",
          bottomLineColor: C.down, bottomFillColor1: "rgba(239,68,68,0.02)", bottomFillColor2: "rgba(239,68,68,0.28)",
          lineWidth: 2, priceLineVisible: false, priceFormat: { type: "custom", minMove: 0.01, formatter: (v) => v.toFixed(2) + "%" },
        });
      }
      efLine.setData(EF.equity.map((x) => ({ time: x.time, value: (x.value - 1) * 100 })));
      efChart.timeScale().fitContent();
    }
    $("#ef-w").innerHTML = cur
      ? `<tr><th>通貨</th><th>配分（資産に対する割合）</th></tr>` +
        Object.entries(cur.weights).sort((a, b) => b[1] - a[1]).map(([k, v]) => `<tr><td>${k}${k === "JPY" ? "（口座の通貨）" : ""}</td><td class="${cls(v)}"><b>${v > 0 ? "買い" : v < 0 ? "売り" : "—"} ${pct(Math.abs(v), false, 1)}</b></td></tr>`).join("")
      : "";
    const sm = EF.sum || {};
    const dr = cur && cur.drift_of_earlier && cur.drift_of_earlier.length ? `前の月の配分を最新のデータで作り直すと、平均 ${pct(cur.drift_of_earlier.reduce((t, x) => t + x.half_l1, 0) / cur.drift_of_earlier.length, false, 1)} 入れ替わる（データの改定の影響）。` : "";
    $("#ef-note").innerHTML = cur
      ? `${ymd(cur.month)}末の判定は ${jst(EF.signals[EF.signals.length - 1].decided_at)} に計算し、${ymd(cur.effective_after)} の終値から適用。` +
        (EF.last_date ? `損益の内訳：為替 ${pct(sm.spot, true, 2)}・金利差 ${pct(sm.carry, true, 2)}・コスト ${pct((sm.fee || 0) + (sm.cost || 0), true, 2)}。` : "") + dr
      : "最初の判定（2026年11月末）を待っています。";
  }

  // ---------- evidence meters (testing by betting; evidence_board.py)
  const EV_COLORS = ["#60a5fa", "#f59e0b", "#22c55e"];
  const times = (v) => (v == null ? "—" : v >= 100 ? `${Math.round(v)}倍` : v >= 10 ? `${v.toFixed(1)}倍` : `${v.toFixed(2)}倍`);

  function renderEvidence() {
    if (!EVI || !EVI.meters) {
      $("#ev-kpis").innerHTML = "";
      $("#ev-chart").style.display = "none";
      $("#ev-note").textContent = "メーターを読み込めませんでした。";
      return;
    }
    const P = EVI.pass;
    $("#ev-kpis").innerHTML = EVI.meters.map((m, i) => {
      const status = m.passed_on ? `✓ ${ymd(m.passed_on)}に${P}倍に到達` : m.n ? `${m.n}件・最高 ${times(m.max)}` : (m.note || "記録待ち");
      const c = m.passed_on ? "up" : m.value != null && m.value < 1 ? "down" : "";
      return kpi(`<span style="color:${EV_COLORS[i % EV_COLORS.length]}">●</span> ${esc(m.label)}`, times(m.value), c, status);
    }).join("") + kpi("合格の目安", `${P}倍`, "", "優位性がないのに届く確率は5%以下");
    const shown = EVI.meters.filter((m) => m.history && m.history.length >= 2);
    $("#ev-chart").style.display = shown.length ? "" : "none";
    if (shown.length) {
      if (!evChart) {
        evChart = LC.createChart($("#ev-chart"), { ...base, timeScale: { ...base.timeScale, fixRightEdge: true }, handleScroll: false, handleScale: false,
          rightPriceScale: { borderVisible: false, mode: LC.PriceScaleMode.Logarithmic } });
        const fmt = { type: "custom", minMove: 0.001, formatter: (v) => (v >= 10 ? v.toFixed(0) : v.toFixed(2)) + "倍" };
        // keep the pass line (and a little below the start) in view whatever the data
        const keep = (orig) => { const r = orig(); return r ? { ...r, priceRange: { minValue: Math.min(r.priceRange.minValue, 0.5), maxValue: Math.max(r.priceRange.maxValue, P * 1.5) } } : r; };
        evLines = EVI.meters.map((_, i) => evChart.addSeries(LC.LineSeries, { color: EV_COLORS[i % EV_COLORS.length], lineWidth: 2, priceLineVisible: false, priceFormat: fmt, autoscaleInfoProvider: keep }));
        evLines[0].createPriceLine({ price: 1, color: C.text, lineWidth: 1, lineStyle: LC.LineStyle.Dotted, axisLabelVisible: true, title: "出発点" });
        evLines[0].createPriceLine({ price: P, color: C.up, lineWidth: 1, lineStyle: LC.LineStyle.Dashed, axisLabelVisible: true, title: "合格" });
      }
      EVI.meters.forEach((m, i) => evLines[i].setData((m.history || []).map((x) => ({ time: x.time, value: Math.max(x.value, 1e-3) }))));
      evChart.timeScale().fitContent();
    }
    $("#ev-sub").textContent = `更新 ${jst(EVI.generated_at)}`;
    $("#ev-note").innerHTML =
      `各戦略に1倍から賭けさせ、記録が1件増えるたびに「優位性がある」側に一定の割合を賭けた結果の資金です（賭け方を4通り試した平均）。` +
      `優位性がない戦略では資金は平均して増えないので、<b>${P}倍に一度でも届く確率は5%以下</b>。毎日見ても、いつ止めてもこの保証は崩れません。` +
      `賭けの1単位は、記録を始める前のデータで決めた1件あたりのばらつきです（` + EVI.meters.map((m) => `${esc(m.label)}：${esc(m.outcome)} ${esc(m.unit_label)}`).join("、") +
      `）。合否は各戦略の事前登録の評価日のとおりで、これは参考表示です。`;
  }

  function renderGotobi() {
    $("#gt-rules").innerHTML = [
      `<b>ゴトー日</b>：毎月5・10・15・20・25・30日（2月は末日）。銀行の休業日（土日・祝日・12/31〜1/3）なら前の営業日`,
      `<b>売買</b>：日本時間4時の1時間足の始値でドル円を売り、10時（9時台の足の終値）に買い戻す。1回ごとにスプレッド0.3銭を差し引く`,
      `<b>背景</b>：論文（2003〜2019年）ではゴトー日の朝はドル円が上がりやすかったが、2024〜2026年の200回では平均 −4.5銭と逆向きだった。結果を見てから立てた仮説なので、登録日（2026/12/02）より後のデータだけで判定する`,
      `<b>記録</b>：各営業日の10時30分以降に1回だけ追記し、過去は書き換えない。ゴトー日以外の営業日も同じ時間帯の売りを参考として記録`,
      `<b>評価</b>：2028/12/31 に平均が0銭以下なら中止。2029/12/31 に平均 > 0 かつ片側 p ≤ 0.05 なら合格（効果が4銭でも、3年で合格する確率は約57%）`,
      `<b>事前登録</b>：<a href="${preregUrl()}" target="_blank" rel="noopener">PREREGISTRATION.md</a>`,
    ].map((x) => `<li>${x}</li>`).join("");
    if (!GT) {
      $("#gt-sub").textContent = "フォワード";
      ["#gt-kpis", "#gt-trades"].forEach((q) => ($(q).innerHTML = ""));
      $("#gt-chart").style.display = "none";
      $("#gt-note").textContent = "記録を読み込めませんでした。";
      return;
    }
    const g = GT.gotobi, o = GT.other_days;
    $("#gt-sub").textContent = g.n ? `${ymd(GT.start)}〜${ymd(GT.last_day)}・${g.n}回` : "フォワード・記録開始前";
    $("#gt-kpis").innerHTML = [
      kpi("累計", sen(g.total_pips), cls(g.total_pips), g.n ? `1万通貨あたり ${yen(g.yen_per_10k, true)}` : "まだ記録なし"),
      kpi("1回あたり", sen(g.mean_pips), cls(g.mean_pips), g.n ? `勝率 ${pct(g.win_rate, false, 0)}` : ""),
      kpi("ゴトー日以外（参考）", sen(o.mean_pips), cls(o.mean_pips), o.n ? `${o.n}日の平均` : ""),
      kpi("次のゴトー日", ymd(GT.next_gotobi), "", "4時売り・10時買い戻し"),
    ].join("");
    const show = GT.cum_pips.length >= 2;
    $("#gt-chart").style.display = show ? "" : "none";
    if (show) {
      if (!gtChart) {
        gtChart = LC.createChart($("#gt-chart"), { ...base, timeScale: { ...base.timeScale, fixRightEdge: true }, handleScroll: false, handleScale: false });
        gtLine = gtChart.addSeries(LC.BaselineSeries, {
          baseValue: { type: "price", price: 0 },
          topLineColor: C.up, topFillColor1: "rgba(34,197,94,0.28)", topFillColor2: "rgba(34,197,94,0.02)",
          bottomLineColor: C.down, bottomFillColor1: "rgba(239,68,68,0.02)", bottomFillColor2: "rgba(239,68,68,0.28)",
          lineWidth: 2, priceLineVisible: false, priceFormat: { type: "custom", minMove: 0.1, formatter: (v) => v.toFixed(1) + "銭" },
        });
      }
      gtLine.setData(GT.cum_pips);
      gtChart.timeScale().fitContent();
    }
    const recent = GT.trades.slice(-10).reverse();
    $("#gt-trades").innerHTML = recent.length
      ? `<tr><th>ゴトー日</th><th>売り → 買い戻し</th><th>損益</th></tr>` +
        recent.map((x) => `<tr><td>${ymd(x.day)}</td><td><small>${x.entry.toFixed(3)} → ${x.exit.toFixed(3)}</small></td><td class="${cls(x.pips)}"><b>${sen(x.pips)}</b></td></tr>`).join("")
      : "";
    const miss = GT.missing && GT.missing.length ? `データが欠けて記録できなかった日：${GT.missing.map(ymd).join("・")}。` : "";
    $("#gt-note").innerHTML = g.n
      ? `損益はスプレッド0.3銭を引いた後（1銭 = 1万通貨あたり100円）。数十回の結果はほぼ偶然に左右されるので、判断は評価日（${GT.reviews.slice(1).map(ymd).join("・")}）だけで行います。${miss}`
      : `${ymd(GT.start)}（金）から記録します。各営業日の10時47分・13時47分ごろに更新。${miss}`;
  }

  // ---------- home tab: the three forward records, their review dates, monthly results
  // The dates and criteria below are fixed in PREREGISTRATION.md (v2 forward,
  // gotobi_short_v1, fx_econmom_fwd_v1). This tab only displays them.
  const REVIEW = ["2027-12-31", "2028-12-31", "2029-12-31"];
  const todayJst = () => new Date(Date.now() + 9 * 3.6e6).toISOString().slice(0, 10);
  const daysTo = (s) => Math.round((Date.parse(s + "T00:00:00Z") - Date.parse(todayJst() + "T00:00:00Z")) / 864e5);
  const left = (s) => { const n = daysTo(s); return n > 0 ? `あと${nf0.format(n)}日` : n === 0 ? "今日" : "判定日を過ぎました"; };
  const dailyRets = (vals) => vals.slice(1).map((v, i) => v / vals[i] - 1);
  function sharpeOf(r) {
    if (r.length < 20) return null;
    const m = r.reduce((t, x) => t + x, 0) / r.length;
    const sd = Math.sqrt(r.reduce((t, x) => t + (x - m) ** 2, 0) / (r.length - 1));
    return sd > 0 ? (m / sd) * Math.sqrt(252) : null;
  }
  // month (YYYY-MM) -> return over that month, from NAV levels [{time, v}] that start at `base`
  function byMonth(rows, base = 1) {
    const last = new Map();
    for (const x of rows) last.set(x.time.slice(0, 7), x.v);
    const out = new Map();
    let prev = base;
    for (const [m, v] of [...last.entries()].sort()) { out.set(m, v / prev - 1); prev = v; }
    return out;
  }

  function renderHome() {
    const T = todayJst();
    const cellv = (label, value, c = "", sub = "") => `<div><span>${label}</span><b class="${c}">${value}</b>${sub ? `<small>${sub}</small>` : ""}</div>`;
    const block = (title, go, cells) => `<div class="v"><div class="lab"><span>${title}</span><button class="go" data-go="${go}">詳しく</button></div><div class="m">${cells.join("")}</div></div>`;

    // ETF v2 (60/40 80% + trend 20%)
    const etfOn = !!(EP && EP.nav && EP.nav.length >= 2);
    let etfNow = null;
    if (etfOn) {
      const S2 = EP.summary;
      const shB = sharpeOf(dailyRets(EP.nav.map((x) => x.blend))), sh6 = sharpeOf(dailyRets(EP.nav.map((x) => x.sixty40)));
      etfNow = { ret: S2.blend.ret, ret6: S2.sixty40.ret, diff: S2.blend.ret - S2.sixty40.ret, shd: shB != null && sh6 != null ? shB - sh6 : null, ddd: S2.blend.max_dd - S2.sixty40.max_dd, n: EP.days };
    }
    const etf = [
      cellv("経過", etfOn ? `${EP.days}営業日` : "開始待ち", "", EP ? `${ymd(EP.start)}から` : "読み込めません"),
      cellv("ブレンド", etfOn ? pct(etfNow.ret, true, 2) : "—", etfOn ? cls(etfNow.ret) : "", etfOn ? `60/40 ${pct(etfNow.ret6, true, 2)}` : ""),
      cellv("60/40との差", etfOn ? pct(etfNow.diff, true, 2) : "—", etfOn ? cls(etfNow.diff) : "", etfOn && etfNow.shd != null ? `シャープ差 ${sh(etfNow.shd)}` : "シャープは20日から"),
      cellv("次の評価", left(REVIEW[0]), "", ymd(REVIEW[0])),
    ];

    // gotobi_short_v1
    const g = (GT && GT.gotobi) || { n: 0 };
    const gt = [
      cellv("回数", `${g.n}回`, "", GT ? `${ymd(GT.start)}から` : "読み込めません"),
      cellv("1回あたり", sen(g.mean_pips), cls(g.mean_pips), g.n ? `累計 ${sen(g.total_pips)}` : "まだ記録なし"),
      cellv("片側p", g.p_one_sided != null ? num(g.p_one_sided, 3) : "—", "", g.p_one_sided != null ? `t ${num(g.t, 2)}` : "3回から"),
      cellv("次のゴトー日", GT && GT.next_gotobi ? md(GT.next_gotobi) : "—", "", GT && GT.next_gotobi ? left(GT.next_gotobi) : ""),
    ];

    // fx_econmom_fwd_v1
    const s = (EF && EF.stats) || {};
    const efOn = !!(EF && EF.last_date);
    const efSh = s.n >= 20 && s.sharpe != null;
    const ef = [
      cellv("記録", efOn ? `${EF.equity.length}日` : "開始待ち", "", EF ? `${ymd(EF.start)}から` : "読み込めません"),
      cellv("損益", efOn ? pct(EF.nav - 1, true, 2) : "—", efOn ? cls(EF.nav - 1) : "", efOn ? yen(EF.pnl_yen, true) : ""),
      cellv("シャープ", efSh ? sh(s.sharpe) : "—", efSh ? cls(s.sharpe) : "", efSh ? `${s.n}日` : "20日から"),
      cellv("次の入れ替え", EF && EF.next_decision ? md(EF.next_decision) : "—", EF && EF.pending ? "down" : "",
        EF && EF.pending ? `⚠ ${ymd(EF.pending.month)}末の判定待ち` : EF && EF.next_decision ? left(EF.next_decision) : ""),
    ];

    $("#hm-sub").textContent = `今日 ${ymd(T)}`;
    $("#hm-recs").innerHTML = [
      block("ETF v2 <small>60/40＋トレンド20%</small>", "etf#ep-status", etf),
      block("ゴトー日の売り <small>朝4時→10時</small>", "fx#gt-card", gt),
      block("経済モメンタム <small>8通貨・月1回</small>", "fx#ef-card", ef),
    ].join("");
    $("#hm-note").innerHTML = "数週間〜数か月の成績は、ほとんど偶然で決まります。続けるか・やめるかは、下の判定日にだけ決めます。";

    // review dates (pre-registered)
    const now = (txt) => `いま ${txt}`;
    const gNow = g.n ? now(`平均 ${sen(g.mean_pips)}（${g.n}回）`) : now("記録なし");
    const gNowP = g.p_one_sided != null ? now(`平均 ${sen(g.mean_pips)}・p ${num(g.p_one_sided, 3)}（${g.n}回）`) : gNow;
    const eNow = efSh ? now(`シャープ ${sh(s.sharpe)}（${s.n}日）`) : now(`—（${s.n || 0}日・20日から）`);
    const tNow = etfOn ? now(`シャープの差 ${etfNow.shd != null ? sh(etfNow.shd) : "—"}・最大DDの差 ${pct(etfNow.ddd, true, 1)}（${etfNow.n}営業日）`) : now("記録なし");
    const items = [
      { d: REVIEW[0], tag: "1年", rows: [["3つとも", "途中経過を見るだけ。判断はしない", ""]] },
      { d: REVIEW[1], tag: "2年", rows: [
        ["ETF v2", "シャープが60/40より0.2以上低い、または最大DDが60/40より深い → 採用しない", tNow],
        ["ゴトー日の売り", "1回あたりの平均（コスト控除後）が0銭以下 → 中止", gNow],
        ["経済モメンタム", "シャープ（コスト控除後）が −0.5 未満 → 中止", eNow],
      ] },
      { d: REVIEW[2], tag: "3年", rows: [
        ["ゴトー日の売り", "平均が0銭より上、かつ片側 p ≤ 0.05 → 合格", gNowP],
        ["経済モメンタム", "シャープが0より上 → 続ける（0以下なら中止）", eNow],
      ] },
    ];
    $("#hm-dates").innerHTML = items.map((x) => {
      const n = daysTo(x.d);
      const st = n <= 0 ? "due" : n <= 60 ? "soon" : "";
      return `<div class="d ${st}"><div class="dh"><b>${ymd(x.d)}</b><span class="${st}">${x.tag}・${left(x.d)}</span></div><ul>` +
        x.rows.map(([who, rule, nw]) => `<li><span class="who">${who}</span><span class="rule">${rule}</span>${nw ? `<span class="now">${nw}</span>` : ""}</li>`).join("") +
        `</ul></div>`;
    }).join("");
    $("#hm-dnote").innerHTML = `「いま」は参考の値です。判定はその日の値だけで行い、途中でルールや基準は変えません。基準の全文は <a href="${preregUrl()}" target="_blank" rel="noopener">PREREGISTRATION.md</a>。`;

    // monthly results
    const etfM = etfOn ? [byMonth(EP.nav.map((x) => ({ time: x.time, v: x.blend }))), byMonth(EP.nav.map((x) => ({ time: x.time, v: x.sixty40 })))] : [new Map(), new Map()];
    const efM = efOn ? byMonth(EF.equity.map((x) => ({ time: x.time, v: x.value }))) : new Map();
    const gtM = new Map();
    for (const x of (GT && GT.trades) || []) {
      const m = x.day.slice(0, 7), o = gtM.get(m) || { n: 0, s: 0 };
      o.n += 1; o.s += x.pips;
      gtM.set(m, o);
    }
    const months = [...new Set([...etfM[0].keys(), ...efM.keys(), ...gtM.keys()])].sort().reverse();
    const pc = (r) => (r == null ? "<td>—</td>" : `<td class="${cls(r)}">${pct(r, true, 2)}</td>`);
    const gc = (o) => (o ? `<td class="${cls(o.s)}">${sen(o.s)}<small> ${o.n}回</small></td>` : "<td>—</td>");
    const head = "<tr><th>月</th><th>ETF v2</th><th>60/40</th><th>ゴトー日<br>の売り</th><th>経済<br>モメンタム</th></tr>";
    const rows = months.map((m) => `<tr><td>${m.replace("-", "/")}${m === T.slice(0, 7) ? "<small> 途中</small>" : ""}</td>${pc(etfM[0].get(m))}${pc(etfM[1].get(m))}${gc(gtM.get(m))}${pc(efM.get(m))}</tr>`);
    const total = `<tr class="tot"><td>開始から</td>${pc(etfOn ? etfNow.ret : null)}${pc(etfOn ? etfNow.ret6 : null)}${gc(g.n ? { n: g.n, s: g.total_pips } : null)}${pc(efOn ? EF.nav - 1 : null)}</tr>`;
    $("#hm-months").innerHTML = head + (rows.length ? rows.join("") + total : `<tr><td colspan="5">まだ記録がありません</td></tr>`);
    $("#hm-mnote").innerHTML = "ETF は米ドル建ての基準価額、経済モメンタムは円建て（元本100万円）の変化率、ゴトー日は1回ごとの損益の合計（1銭 = 1万通貨あたり100円）。月の途中の値は前月末からの変化です。";
  }

  let cyChart = null, cySeries = null, cyBench = null;
  function renderCarry() {
    const Cy = R.carry;
    const card = $("#cy-card");
    card.hidden = !Cy && !R.carry_error;
    if (!Cy) {
      if (R.carry_error) $("#cy-sub").textContent = "取得に失敗：" + R.carry_error.slice(0, 120);
      ["#cy-kpis", "#cy-decomp", "#cy-years", "#cy-hold"].forEach((q) => ($(q).innerHTML = ""));
      return;
    }
    const c = Cy.current, bb = Cy.bench, dc = Cy.decomp;
    const FREQ = { W: "毎週", M: "毎月", Q: "四半期" };
    $("#cy-sub").textContent = `基本形：上位${Cy.base.k}通貨買い・下位${Cy.base.k}通貨売り、${FREQ[Cy.base.freq]}入替・${ymd(Cy.period.start)}〜`;
    $("#cy-kpis").innerHTML = [
      kpi("シャープ", sh(c.sharpe), cls(c.sharpe), `前半 ${sh(c.sharpe_h1)} / 後半 ${sh(c.sharpe_h2)}`),
      kpi("年率", pct(c.cagr, true, 1), cls(c.cagr), `円売りバスケット ${pct(bb.cagr, true, 1)}`),
      kpi("最大ドローダウン", pct(c.max_dd, false, 1), "down", `バスケット ${pct(bb.max_dd, false, 1)}`),
      kpi("最悪の月", pct(c.worst_month, true, 1), "down", `平均金利差 ${pct(c.avg_carry, true, 2)}/年`),
    ].join("");
    if (!cyChart) {
      cyChart = LC.createChart($("#cy-chart"), { ...base, timeScale: { ...base.timeScale, fixRightEdge: true }, handleScroll: false, handleScale: false, rightPriceScale: { borderVisible: false, mode: LC.PriceScaleMode.Logarithmic } });
      const fmt = { type: "custom", minMove: 1, formatter: (v) => nf0.format(Math.round(v)) };
      cySeries = cyChart.addSeries(LC.LineSeries, { color: SER.both, lineWidth: 2, priceLineVisible: false, priceFormat: fmt });
      cyBench = cyChart.addSeries(LC.LineSeries, { color: SER.long, lineWidth: 2, priceLineVisible: false, priceFormat: fmt });
    }
    cySeries.setData(Cy.equity);
    cyBench.setData(Cy.bench_equity);
    cyChart.timeScale().fitContent();
    $("#cy-decomp").innerHTML = [["金利収入", dc.carry], ["為替損益", dc.spot], ["コスト", dc.costs]]
      .map(([l, v]) => `<div><span>${l}</span><b class="${cls(v)}">${pct(v, true, 0)}</b></div>`).join("");
    $("#cy-years").innerHTML = Cy.yearly.map((y) => `<div><span>${y.year}</span><b class="${cls(y.ret)}">${pct(y.ret, true, 1)}</b><small>${pct(y.bench, true, 1)}</small></div>`).join("");
    const rl = Object.entries(Cy.rates_latest).sort((a, b2) => b2[1] - a[1]).map(([k, v]) => `${k} ${(v * 100).toFixed(2)}%`).join("・");
    $("#cy-hold").innerHTML = `現在の基本形の保有（${ymd(Cy.holdings.as_of)}判定）：<b class="up">買い ${Cy.holdings.long.join("・") || "なし"}</b>／<b class="down">売り ${Cy.holdings.short.join("・") || "なし"}</b><br>政策金利：${rl}（${esc(Cy.rates_source)}）。分解は日次リターンの単純合計。年別の小さい数字は円売りバスケット。`;
  }

  function renderPortfolio() {
    const P = R.portfolio;
    $("#pf-card").hidden = !P;
    if (!P) return;
    const c = P.current;
    $("#pf-kpis").innerHTML = [
      kpi("シャープ", sh(c.sharpe), cls(c.sharpe), `前半 ${sh(c.sharpe_h1)} / 後半 ${sh(c.sharpe_h2)}`),
      kpi("最大ドローダウン", pct(c.max_dd, false, 1), c.max_dd < 0 ? "down" : ""),
      kpi("損益（元本100万円）", pct(c.return, true, 1), cls(c.return), `年率 ${pct(c.cagr, true, 1)}`),
      kpi("取引数", `${c.n_trades}`, "", `ペア間の日次相関 ${sh(P.avg_pair_corr)}`),
    ].join("");
    if (!pfChart) {
      pfChart = LC.createChart($("#pf-chart"), { ...base, timeScale: { ...base.timeScale, fixRightEdge: true }, handleScroll: false, handleScale: false });
      pfSeries = pfChart.addSeries(LC.BaselineSeries, {
        baseValue: { type: "price", price: 1000000 },
        topLineColor: C.up, topFillColor1: "rgba(34,197,94,0.28)", topFillColor2: "rgba(34,197,94,0.02)",
        bottomLineColor: C.down, bottomFillColor1: "rgba(239,68,68,0.02)", bottomFillColor2: "rgba(239,68,68,0.28)",
        lineWidth: 2, priceLineVisible: false,
        priceFormat: { type: "custom", minMove: 1, formatter: (v) => nf0.format(Math.round(v)) },
      });
    }
    pfSeries.applyOptions({ baseValue: { type: "price", price: R.base.initial_capital } });
    pfSeries.setData(P.equity);
    pfChart.timeScale().fitContent();
    $("#pf-pairs").innerHTML = `<tr><th>ペア</th><th>シャープ</th><th>前半 / 後半</th><th>取引</th><th>買い持ち</th></tr>` +
      P.pairs.slice().sort((x, y) => (y.sharpe ?? -9) - (x.sharpe ?? -9)).map((x) => `
        <tr><td>${esc(x.name)}</td><td class="${cls(x.sharpe)}"><b>${sh(x.sharpe)}</b></td>
        <td><small>${sh(x.sharpe_h1)} / ${sh(x.sharpe_h2)}</small></td><td>${x.n_trades}</td><td><small>${sh(x.bh_sharpe)}</small></td></tr>`).join("");
    $("#pf-note").innerHTML = `買い持ちは各ペアを1倍で買って持った場合のシャープ（現地通貨）。通貨ペアの表記の向きで符号が変わるので、0付近なら「方向に賭けても儲からないペア」。そこでトレンドフォローがプラスなら、利益は相場の偏りではなくタイミングから来ている。${P.missing && P.missing.length ? `取得できなかったペア：${P.missing.join("、")}` : ""}`;
  }

  function renderScatter(rows, isCur, detail = comboDetail, curLabel = "現行ルール", group = (x) => x.side) {
    const W = 340, H = 300, L = 34, Rr = 10, T = 10, B = 34;
    const pts = rows.filter((x) => x.sharpe_h1 != null && x.sharpe_h2 != null);
    const vals = pts.flatMap((x) => [x.sharpe_h1, x.sharpe_h2]);
    const lo = Math.floor(Math.min(-0.5, ...vals) * 2) / 2, hi = Math.ceil(Math.max(0.5, ...vals) * 2) / 2;
    const X = (v) => L + ((v - lo) / (hi - lo)) * (W - L - Rr);
    const Y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
    let g = "";
    for (let t = lo; t <= hi + 1e-9; t += 0.5) {
      g += `<line x1="${X(t)}" x2="${X(t)}" y1="${T}" y2="${H - B}" stroke="rgba(148,163,184,${t === 0 ? 0.35 : 0.08})" ${t === 0 ? 'stroke-dasharray="3 3"' : ""}/>`;
      g += `<line x1="${L}" x2="${W - Rr}" y1="${Y(t)}" y2="${Y(t)}" stroke="rgba(148,163,184,${t === 0 ? 0.35 : 0.08})" ${t === 0 ? 'stroke-dasharray="3 3"' : ""}/>`;
      g += `<text x="${X(t)}" y="${H - B + 14}" text-anchor="middle">${t.toFixed(1)}</text><text x="${L - 6}" y="${Y(t) + 3}" text-anchor="end">${t.toFixed(1)}</text>`;
    }
    g += `<line x1="${X(lo)}" y1="${Y(lo)}" x2="${X(hi)}" y2="${Y(hi)}" stroke="rgba(148,163,184,0.25)"/>`;
    g += `<text x="${(L + W - Rr) / 2}" y="${H - 4}" text-anchor="middle">前半のシャープ →</text>`;
    g += `<text transform="translate(10 ${(T + H - B) / 2}) rotate(-90)" text-anchor="middle">後半のシャープ →</text>`;
    const cur = pts.find(isCur);
    g += pts.map((x) => `<circle cx="${X(x.sharpe_h1).toFixed(1)}" cy="${Y(x.sharpe_h2).toFixed(1)}" r="4.5" fill="${SER[group(x)]}" fill-opacity="0.85" stroke="#121826" stroke-width="1.5"/>`).join("");
    if (cur) g += `<circle cx="${X(cur.sharpe_h1)}" cy="${Y(cur.sharpe_h2)}" r="8" fill="none" stroke="#f1f5f9" stroke-width="2"/>`;
    g += `<circle id="sc-hl" r="8" fill="none" stroke="#60a5fa" stroke-width="2" visibility="hidden"/>`;
    const el = $("#rs-scatter");
    el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="前半と後半のシャープの散布図">${g}</svg>`;
    const svg = el.querySelector("svg");
    svg.addEventListener("pointerdown", (ev) => {
      const box = svg.getBoundingClientRect();
      const sx = ((ev.clientX - box.left) / box.width) * W, sy = ((ev.clientY - box.top) / box.height) * H;
      let best = null, bd = 18 * 18;
      for (const x of pts) {
        const d = (X(x.sharpe_h1) - sx) ** 2 + (Y(x.sharpe_h2) - sy) ** 2;
        if (d < bd) { bd = d; best = x; }
      }
      const hl = svg.querySelector("#sc-hl");
      if (!best) { hl.setAttribute("visibility", "hidden"); return; }
      hl.setAttribute("cx", X(best.sharpe_h1)); hl.setAttribute("cy", Y(best.sharpe_h2)); hl.setAttribute("visibility", "visible");
      $("#rs-pt").innerHTML = detail(best) + (isCur(best) ? `（${curLabel}）` : "");
    });
  }

  async function load(first = false) {
    try {
      const r = await fetch(`${DATA_URL}?t=${Date.now()}`, { cache: "no-store" });
      if (!r.ok) throw new Error(r.status);
      D = await r.json();
    } catch (e) {
      D = null;
      if (first && tab === "fx") $("#updated").textContent = "データの読み込みに失敗しました（" + e.message + "）";
    }
    await loadEtfPaper();
    if (D) {
      candle.setData(D.candles);
      smaSeries.setData(D.sma);
      renderRules();
    }
    if (!first && tab === "research") await loadResearch();
    render();
  }

  // ---------- events
  function goTab(t, anchor = null) {
    tab = t;
    try { localStorage.setItem("fxp.tab", tab); } catch (_) {}
    window.scrollTo(0, 0);
    render();
    const el = anchor && document.getElementById(anchor);
    if (el) el.scrollIntoView({ block: "start" });
  }
  document.querySelectorAll(".seg button").forEach((b) => b.addEventListener("click", () => goTab(b.dataset.tab)));
  $("#hm-recs").addEventListener("click", (e) => {
    const b = e.target.closest(".go");
    if (!b) return;
    const [t, id] = b.dataset.go.split("#");
    goTab(t, id);
  });
  document.querySelectorAll("#fx-mode button").forEach((b) =>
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
