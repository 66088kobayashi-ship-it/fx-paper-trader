import { clean, extract, links, refs, parseLinks, parseInvites, idTime, rank, forClaude, short } from './lib.js?v=3';

const API = 'https://discord.com/api/v10', DAY = 86400e3, GAP = 900, EVERY = 600e3;   // EVERY: 自動更新の間隔
const MAX_RUN = 60, PER_SV = 80, MAX_ALL = 500, KEEP = 60 * DAY, MAX_MSG = 5000;   // 1回に読む数、1サーバーの数、全体の数、保存期間、保存件数
const BASE = ['identify', 'guilds', 'messages.read'], WIDE = [...BASE, 'guilds.channels.read'];
const sleep = ms => new Promise(r => setTimeout(r, ms));

// ---------- Discordとの通信 ----------
// 公式の Embedded App SDK と同じ公開プロトコル。SDKは想定外の項目があると返事を捨てて待ち続けるため、時間切れ付きで自前にしている。
class Fail extends Error { constructor(message, code) { super(message); this.code = code; } }
class Bridge {
  constructor() {
    const q = new URLSearchParams(location.search);
    this.frame = q.get('frame_id'); this.channel = q.get('channel_id'); this.guild = q.get('guild_id'); this.platform = q.get('platform') || '';
    this.app = (/^(\d{17,20})\.discordsays\.com$/.exec(location.hostname) || [])[1];
    this.wait = new Map();
    this.inside = !!(this.frame && this.app);
  }
  open() {
    const ok = new Set([location.origin, 'null', ...['', 'ptb.', 'canary.'].flatMap(p => [`https://${p}discord.com`, `https://${p}discordapp.com`])]);
    this.to = window.parent.opener || window.parent; this.origin = document.referrer || '*';
    return new Promise((yes, no) => {
      const t = setTimeout(() => no(new Fail('Discordの応答がありません。一度閉じて、もう一度起動してください。', 'handshake')), 20000);
      window.addEventListener('message', e => {
        if (!ok.has(e.origin) || !Array.isArray(e.data)) return;
        const [op, d] = e.data;
        if (op === 2) { const err = new Fail(`Discordとの接続が切れました${d && d.message ? `（${d.message}）` : ''}`, d && d.code); this.dead = err; clearTimeout(t); no(err); for (const p of this.wait.values()) p.no(err); this.wait.clear(); return; }
        if (op !== 1 || !d || typeof d !== 'object' || 'args' in d) return;   // args付きは自分が送った命令（スマホ版で同じ窓に返ってくる場合）
        if (d.cmd === 'DISPATCH') { if (d.evt === 'READY') { clearTimeout(t); yes(d.data); } return; }
        const p = this.wait.get(d.nonce); if (!p) return;
        this.wait.delete(d.nonce);
        if (d.evt === 'ERROR') p.no(new Fail((d.data && d.data.message) || 'unknown', d.data && d.data.code)); else p.ok(d.data);
      });
      this.to.postMessage([0, { v: 1, encoding: 'json', client_id: this.app, frame_id: this.frame }], this.origin);
    });
  }
  call(cmd, args, ms = 12000) {
    if (this.dead) return Promise.reject(this.dead);
    return new Promise((yes, no) => {
      const nonce = crypto.randomUUID ? crypto.randomUUID() : String(Math.random()) + Date.now();
      const t = setTimeout(() => { this.wait.delete(nonce); no(new Fail('時間切れ', 'timeout')); }, ms);
      const end = f => v => { clearTimeout(t); f(v); };
      this.wait.set(nonce, { ok: end(yes), no: end(no) });
      this.to.postMessage([1, { cmd, args, nonce }], this.origin);
    });
  }
}
const dc = new Bridge();

// ---------- 保存（この端末のDiscordの中だけ） ----------
// sv: 読むサーバー、ch: 読むチャンネル（auto=1 は自動で見つけたもの）、hide: 外したもの、bad: 見られなかったもの、wide: 一覧の許可（1=あり 0=断られた）、live: 自動更新（0=しない）
const EMPTY = () => ({ ch: [], msg: [], done: {}, at: 0, hide: {}, bad: {}, sv: null });
let db = (() => {
  let d = {}; try { d = JSON.parse(localStorage.getItem('matome1') || '{}'); } catch { /* 保存できない環境 */ }
  d = { ...EMPTY(), ...d };
  if (!d.sv) { d.sv = {}; for (const c of d.ch) if (c.gid && c.on) d.sv[c.gid] = 1; }              // 前の版（チャンネル単位）からの引き継ぎ
  return d;
})();
let kept = true;                                                  // 端末に保存できたか
function save() {
  const now = Date.now(), ids = new Set(db.ch.map(c => c.id));
  for (const k in db.bad) if (now - db.bad[k] > 14 * DAY) delete db.bad[k];
  db.msg = db.msg.filter(m => m.ts > now - KEEP && ids.has(m.cid)).sort((a, b) => b.ts - a.ts).slice(0, MAX_MSG);
  let msg = db.msg; kept = false;                                  // 容量が足りなければ、保存する分だけ古いものから減らす（表示中の分は減らさない）
  for (let i = 0; i < 5 && !kept; i++) { try { localStorage.setItem('matome1', JSON.stringify({ ...db, msg })); kept = true; } catch { msg = msg.slice(0, msg.length >> 1); } }
}

let me = '', bearer = '', asking = null, guilds = new Map(), state = 'start', note = '', err = null, tab = 'sum', days = 14, flt = '', run = null, draft = '', info = [], openPaste = false;
const full = new Set(), opened = new Set(), BUSY = '読み取りが終わってから、もう一度押してください';
const gname = id => guilds.get(String(id)) || (db.ch.find(c => c.gid === String(id) && c.gname) || {}).gname || `サーバー…${String(id).slice(-4)}`;

// ---------- 許可 ----------
const b64 = b => btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
/** 秘密キーを使わない認証（PKCE）。トークンはメモリーだけに置き、保存しない。 */
async function authorize(scope) {
  const verifier = b64(crypto.getRandomValues(new Uint8Array(48))), challenge = b64(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier)));
  let code, j;
  try {
    ({ code } = await dc.call('AUTHORIZE', { client_id: dc.app, response_type: 'code', state: '', prompt: 'none', scope, code_challenge: challenge, code_challenge_method: 'S256' }, 300000));
  } catch (e) {
    throw new Fail(/denied|cancel/i.test(e.message) ? '許可がキャンセルされました。「もう一度」を押して「認証」を選んでください。'
      : /redirect/i.test(e.message) ? 'Developer Portal の OAuth2 → Redirects に https://127.0.0.1 を追加して保存してから、もう一度開いてください。'
      : `Discordが許可を出しませんでした（${e.message}）`, e.code);
  }
  const body = new URLSearchParams({ client_id: dc.app, grant_type: 'authorization_code', code, code_verifier: verifier });
  try { j = await (await fetch('https://discord.com/api/oauth2/token', { method: 'POST', body })).json(); } catch (e) { throw new Fail('ログイン先に届きませんでした。通信を確認して、もう一度お試しください。', 'token ' + e.message); }
  if (j.access_token) return j.access_token;
  throw new Fail(/invalid_client|unauthorized_client/.test(j.error) ? 'Developer Portal の OAuth2 で「Public Client」をONにして保存してから、もう一度開いてください。' : `ログインに失敗しました（${j.error || '不明'}${j.error_description ? ': ' + j.error_description : ''}）`, 'token ' + j.error);
}
async function signIn() {
  step('Discordに接続しています'); await dc.open();
  step('許可を確認しています。画面が出たら「認証」を押してください');
  let token = '';
  if (db.wide === 1) { try { bearer = token = await authorize(WIDE); } catch (e) { db.wide = 0; db.wideErr = e.message; info.push('wide ' + e.message); } }
  if (!token) token = await authorize(BASE);
  const auth = await dc.call('AUTHENTICATE', { access_token: token }, 20000);
  if (auth && auth.scopes && !auth.scopes.includes('messages.read')) throw new Fail('投稿を読む許可（messages.read）が付きませんでした。', 'scope');
  me = String((auth && auth.user && auth.user.id) || '');
  try { const j = await (await fetch(API + '/users/@me/guilds', { headers: { Authorization: 'Bearer ' + token } })).json(); guilds = new Map(j.map(g => [String(g.id), g.name])); } catch (e) { info.push('guilds ' + e.message); }
}
/** サーバーのチャンネル一覧を読む許可を、一度だけ頼む。Discordが認めていなければ断られるので、その場合は投稿からたどる方法で読む。 */
function askWide(again) {
  if (bearer || asking || (db.wide !== undefined && !again)) return asking;
  toast('チャンネル一覧の許可を確認しています。画面が出たら「認証」を押してください', 60000);
  asking = authorize(WIDE).then(t => { bearer = t; db.wide = 1; delete db.wideErr; toast('サーバーの全チャンネルを読めるようになりました'); }, e => { db.wide = 0; db.wideErr = String(e.message).slice(0, 200); info.push(`wide ${e.code} ${e.message}`); toast(again ? '一覧の許可は出ませんでした' : ''); }).then(() => { asking = null; save(); });
  return asking;
}

// ---------- 読み取り ----------
const NOREAD = { 2: 'ボイス', 4: 'カテゴリ', 13: 'ステージ', 14: 'ディレクトリ', 15: 'フォーラム', 16: 'メディア' };
const active = c => c.on && (db.sv[c.gid] || !c.gid);
const enroll = (x, auto) => { const c = { id: String(x.id), gid: String(x.gid || ''), name: x.name || '', gname: x.gid ? gname(x.gid) : '', on: 1, auto }; db.ch.push(c); return c; };
/** 選んだサーバーの中で新しく見つけたチャンネルなら読む。一覧が取れたサーバーではたどる必要がない。 */
const want = x => x.gid && db.sv[x.gid] && !full.has(x.gid) && (!guilds.size || guilds.has(x.gid)) && x.id !== dc.channel && !db.hide[x.id] && !db.bad[x.id] && !db.ch.some(c => c.id === x.id) && db.ch.length < MAX_ALL && db.ch.filter(c => c.gid === x.gid).length < PER_SV;
/** 自動で見つけたが読めなかったものは、しばらく試さない。 */
const drop = c => { db.ch = db.ch.filter(x => x !== c); db.bad[c.id] = Date.now(); };
/** 今読むべきか。静かなチャンネルほど間隔をあける。 */
function due(c, force) {
  const now = Date.now(), age = now - (c.at || 0), quiet = now - (c.last || 0);
  if (!c.at) return true;
  if (c.err) return age > 7 * DAY || (force && !c.auto);
  if (full.has(c.gid)) return c.last > c.at;                       // 一覧があるサーバーは、新着のあるところだけ
  return (force && !c.auto) || age > (quiet < 14 * DAY ? 3e5 : quiet < KEEP ? DAY : 7 * DAY);
}
/** サーバーのチャンネル一覧（許可がある場合だけ）。 */
async function listChannels(gid) {
  for (let i = 0; i < 2; i++) {
    const r = await fetch(`${API}/guilds/${gid}/channels?permissions=true`, { headers: { Authorization: 'Bearer ' + bearer } }), j = await r.json();
    if (Array.isArray(j)) return j;
    if (r.status !== 429) throw new Fail(j.message || 'unknown', r.status);
    await sleep(Math.min(10, j.retry_after || 1) * 1000);
  }
  throw new Fail('混み合っています', 429);
}
function takeList(gid, list) {
  const by = new Map(db.ch.map(c => [c.id, c])), old = Date.now() - KEEP;
  const can = c => { try { return c.permissions == null || (BigInt(c.permissions) & 66560n) === 66560n; } catch { return true; } };   // 見る + 履歴を読む
  const l = list.filter(c => (c.type === 0 || c.type === 5) && can(c) && !db.hide[c.id]).map(c => ({ id: String(c.id), gid, name: c.name, type: c.type, last: c.last_message_id ? idTime(c.last_message_id) : 0 }))
    .filter(c => c.last > old || by.has(c.id)).sort((a, b) => rank(a) - rank(b) || b.last - a.last).slice(0, PER_SV);
  for (const c of l) Object.assign(by.get(c.id) || enroll(c, 1), { name: c.name, type: c.type, last: c.last });
  full.add(gid);
}
/** 1チャンネル読む。Discordが直近の投稿（約30件）を返す。戻り値は、投稿に出てきた他のチャンネル。 */
async function readOne(c) {
  const get = () => dc.call('GET_CHANNEL', { channel_id: c.id }, c.auto ? (run.mute < 3 ? 8000 : 4000) : 12000);   // 返事のないものが続くときは早めに見切る
  let d = await get(); run.mute = 0;
  // 一度開いたチャンネルでは、Discordは手元の古い内容を先に返し、新しい投稿はその後で取りに行く。少し待って、もう一度聞く。
  if ((c.at || (!c.auto && !(d.messages || []).length)) && !NOREAD[d.type] && !run.stop) { await sleep(GAP); sent = Date.now(); d = await get().catch(() => d); }
  c.name = d.name || c.name; c.type = d.type; c.gid = String(d.guild_id || c.gid || ''); c.gname = gname(c.gid); c.err = NOREAD[d.type] ? `${NOREAD[d.type]}は読めません` : '';
  if (!c.auto && c.gid) db.sv[c.gid] = 1;                          // 自分で教えたチャンネルのサーバーは、読む対象に入れる
  const raw = (d.messages || []).map(m => ({ ...m, guild_id: m.guild_id || c.gid })), got = raw.map(clean).filter(Boolean).map(m => ({ ...m, cid: c.id })), ts = raw.map(m => Date.parse(m.timestamp)).filter(Number.isFinite);
  if (ts.length) {                                                // 取り直した範囲は置き換える（編集・削除を反映）
    const from = Math.min(...ts), ids = new Set(got.map(m => m.id)); c.last = Math.max(c.last || 0, ...ts);
    db.msg = db.msg.filter(m => m.cid !== c.id || (m.ts < from && !ids.has(m.id))).concat(got);
  }
  c.n = raw.length; c.at = Date.now();
  return [{ content: d.topic || '', guild_id: c.gid }, ...raw].flatMap(links);
}
let sent = 0;                                                     // 最後に読み取りを頼んだ時刻
/** 選んだサーバーを読む。only を渡すと、そのサーバー（またはチャンネル）だけ。quiet なら、画面を動かさずに裏で読む。 */
async function readServers(force, only, quiet) {
  const self = run = { i: 0, n: 0, name: 'サーバーを確認しています', stop: false, mute: 0, quiet }; let bad = 0; if (!quiet) draw();
  const mine = c => !only || only.has(c.gid) || only.has(c.id);
  if (bearer) for (const g of Object.keys(db.sv)) {
    if (run.stop || (only && !only.has(g))) continue;
    run.name = `${gname(g)} の一覧を確認しています`; tick();
    try { takeList(g, await listChannels(g)); } catch (e) { bad++; info.push(`list ${g} ${e.code} ${e.message}`); }
    await sleep(250);
  }
  // 自動のときは、しばらく読んでいない順。数が多くても、回を重ねれば全部に届く
  const q = db.ch.filter(c => active(c) && mine(c) && due(c, force)).sort((a, b) => (force ? 0 : (a.at || 0) - (b.at || 0)) || !!a.auto - !!b.auto || rank(a) - rank(b) || (b.last || 0) - (a.last || 0));
  let i = 0, ok = 0;
  for (; i < q.length && i < MAX_RUN && !run.stop && !dc.dead; i++) {
    const c = q[i]; run.i = i + 1; run.n = Math.min(q.length, MAX_RUN); run.name = `${c.gname || ''}${c.name ? ' #' + c.name : ''}`; tick();
    const w = sent + GAP - Date.now(); if (w > 0) await sleep(w); sent = Date.now();
    try {
      const l = await readOne(c); for (const x of l) if (want(x)) q.push(enroll(x, 1));
      if (!c.err) ok++; else if (c.auto) drop(c);                   // 自動で見つけたフォーラムなどは、一覧に残さない
    } catch (e) {
      info.push(`${c.id} ${e.code} ${e.message}`);
      if (e.code === 'timeout') run.mute++;
      if (c.auto && !c.at) drop(c);
      else { c.err = e.code === 'timeout' ? '応答なし（見る権限がない可能性）' : e.code === 4005 ? '見つかりません（権限がないか削除済み）' : e.message; c.at = c.at || Date.now(); }
    }
  }
  run = null; if (ok || (!q.length && !bad && !dc.dead && db.ch.some(c => c.at))) db.at = Date.now(); save();   // 新着がないと分かったときも「確認した」とする
  return { ok, left: Math.max(0, q.length - i), quiet: self.quiet };
}
/** 選んだのに、読み始める入口（チャンネル）がまだないサーバー。 */
const lacking = () => Object.keys(db.sv).filter(g => !full.has(g) && !db.ch.some(c => c.gid === g && c.on && !c.err));
async function go(force, only) {
  if (run && run.quiet) { run.quiet = false; return draw(); }              // 裏で読んでいる途中なら、進み具合を見せる
  if (run) return toast(BUSY);
  if (!Object.keys(db.sv).length) return toast('読みたいサーバーにチェックを入れてください');
  const p = askWide(); if (p) await Promise.race([p, sleep(25000)]);         // 許可の確認中なら少し待つ（返事がなければ先に進む）
  if (run) return;
  const r = await readServers(force, only); draw();
  toast(dc.dead ? 'Discordとの接続が切れました。一度閉じて、もう一度起動してください' : r.ok ? `${r.ok}チャンネルを読み取りました${r.left ? `。残り${r.left}は、もう一度押すと続きを読みます` : ''}` : lacking().length ? '読み始めるには、投稿を1つ転送してください' : '新しい投稿はありませんでした');
}
/** 教えてもらったチャンネルを入口にして、そのサーバーを読む。 */
async function learn(list) {
  const only = new Set(), cs = [];
  for (const x of list) {
    delete db.hide[x.id]; delete db.bad[x.id]; let c = db.ch.find(o => o.id === x.id); if (!c) c = enroll(x, 0); c.auto = 0; c.on = 1; c.err = ''; cs.push(c); only.add(c.id);
    if (x.gid) { db.sv[x.gid] = 1; only.add(x.gid); }
  }
  save(); const r = await readServers(true, only); draw();
  const ng = cs.filter(c => c.err).length, names = [...new Set(cs.filter(c => !c.err && c.gid).map(c => gname(c.gid)))];
  toast(dc.dead ? 'Discordとの接続が切れました。一度閉じて、もう一度起動してください' : names.length ? `${names.slice(0, 3).join('、')}${names.length > 3 ? 'など' + names.length + 'サーバー' : ''}の${r.ok}チャンネルを読み取りました${ng ? `（${ng}個は読めませんでした）` : ''}` : `${ng}個は読めませんでした`);
}
let here = false;
/** 起動したチャンネルに自分が転送・投稿したものを、入口として登録する。 */
async function pickHere(again) {
  if (run) return again && toast(BUSY);
  if (!dc.channel || !dc.guild) return again && toast('自分用サーバーのチャンネルから起動すると使えます');
  const got = new Map();
  try {
    const get = () => dc.call('GET_CHANNEL', { channel_id: dc.channel }, 12000); let d = await get();
    if (here) { await sleep(GAP); d = await get().catch(() => d); } here = true;      // 2回目からは古い内容が先に返るので、もう一度聞く
    for (const m of d.messages || []) if (String((m.author || {}).id) === me) for (const x of refs({ ...m, guild_id: m.guild_id || dc.guild })) if (x.id !== dc.channel && !db.hide[x.id] && !db.ch.some(c => c.id === x.id)) got.set(x.id, x);
  } catch (e) { info.push('here ' + e.code + ' ' + e.message); return again && toast('読み取れませんでした'); }
  if (run) return again && toast(BUSY);
  if (got.size) await learn([...got.values()]); else if (again) toast('新しく転送されたものはありません');
}
/** 貼られたリンク（チャンネル・投稿・招待）から登録する。 */
async function addText(text) {
  const l = parseLinks(text), inv = parseInvites(text).slice(0, 20); let out = 0;
  if (!l.length && !inv.length) return toast(/@me/.test(text) ? 'DMは読めません。サーバーのリンクを貼ってください' : 'サーバーやチャンネルのリンクが見つかりません');
  if (run) return toast(BUSY);
  draft = '';
  for (const code of inv) {
    try { const j = await (await fetch(`${API}/invites/${encodeURIComponent(code)}`)).json(), g = String(j.guild_id || (j.guild || {}).id || ''); if (g && j.channel && (!guilds.size || guilds.has(g))) l.push({ gid: g, id: String(j.channel.id), name: j.channel.name }); else out++; } catch { out++; }
    await sleep(250);
  }
  if (l.length) await learn(l); else toast(out ? '参加していないサーバーか、期限切れの招待です' : '登録できませんでした');
}

// ---------- 画面 ----------
const root = document.getElementById('app'), tip = document.getElementById('toast');
function el(t, a, ...kids) { const e = document.createElement(t); for (const k in a || {}) { if (k === 'on') e.addEventListener('click', a[k]); else if (k in e) e[k] = a[k]; else e.setAttribute(k, a[k]); } e.append(...kids.flat().filter(x => x !== null && x !== undefined && x !== false)); return e; }
function toast(s, ms = 6000) { tip.textContent = s; tip.hidden = !s; clearTimeout(toast.t); toast.t = setTimeout(() => { tip.hidden = true; }, ms); }
function step(s) { note = s; state = 'wait'; draw(); }
const btn = (text, on, cls = '') => el('button', { className: cls, textContent: text, on });
const openIn = m => { const c = db.ch.find(x => x.id === m.cid); if (c) dc.call('OPEN_EXTERNAL_LINK', { url: `https://discord.com/channels/${c.gid}/${c.id}/${m.id}` }, 60000).catch(() => toast('開けませんでした')); };

const shown = () => db.ch.filter(c => active(c) && (!flt || c.gid === flt));
const memo = new WeakMap(), parsed = (m, c) => { let v = memo.get(m); if (!v) memo.set(m, v = extract(m, c)); return v; };
function items() {
  const from = Date.now() - days * 86400e3, now = Date.now(), today = new Date().setHours(0, 0, 0, 0), out = { up: [], task: [], info: [], old: [] }, seen = new Set(), ch = new Map(shown().map(c => [c.id, c]));
  for (const m of db.msg) {
    const c = ch.get(m.cid); if (!c) continue;
    parsed(m, c).forEach((it, i) => {
      if (m.ts < from && !(it.at >= today)) return;                // 期間より前の投稿でも、これからの予定・締切は残す
      const k = it.type + it.text + (it.at || ''); if (seen.has(k)) return; seen.add(k);
      const o = { ...it, m, c, k: `${m.id}:${i}` };
      if (it.type === 'schedule') (it.at >= today ? out.up : out.old).push(o); else out[it.type === 'task' ? 'task' : 'info'].push(o);
    });
  }
  out.up.sort((a, b) => a.at - b.at); out.old.sort((a, b) => b.at - a.at); out.info.sort((a, b) => b.m.ts - a.m.ts);
  out.task.sort((a, b) => !!db.done[a.k] - !!db.done[b.k] || (a.at || 9e15) - (b.at || 9e15) || b.m.ts - a.m.ts);
  out.task.forEach(t => { t.late = t.at && (t.time ? t.at < now : t.at < today); }); return out;
}
function row(o) {
  const done = db.done[o.k], box = o.type === 'task' && el('input', { type: 'checkbox', checked: !!done, 'aria-label': '完了' });
  const r = el('div', { className: 'it' + (done ? ' done' : '') }, box, el('div', { className: 'tx' }, o.at && el('div', { className: 'd' + (o.late && !done ? ' late' : ''), textContent: short(o.at, o.time) + (o.type === 'task' ? ' まで' : '') }), el('div', { className: 't', textContent: o.text }),
    el('button', { className: 'src', on: () => openIn(o.m), 'aria-label': 'Discordで開く', textContent: `${o.c.gname} #${o.c.name}・${o.m.by}・${short(o.m.ts)} ›` })));
  if (box) box.addEventListener('change', () => { if (box.checked) db.done[o.k] = 1; else delete db.done[o.k]; save(); r.classList.toggle('done', box.checked); });
  return r;
}
const section = (name, a, none) => [el('h2', {}, name, el('span', { textContent: `${a.length}件` })), a.length ? el('div', { className: 'list' }, a.slice(0, 80).map(row)) : el('p', { className: 'none', textContent: none })];
const at = () => run.n ? `読み取り中 ${run.i}/${run.n}　${run.name}` : run.name;
function progress() { run.p = el('p', { textContent: at() }); run.bar = el('progress', { max: run.n || 1, value: Math.max(0, run.i - 1) }); return el('div', { className: 'card', role: 'status' }, run.p, run.bar, btn('止める', () => { run.stop = true; })); }
function tick() { if (run.p) { run.p.textContent = at(); run.bar.max = run.n || 1; run.bar.value = Math.max(0, run.i - 1); } }

const picked = () => Object.keys(db.sv).length, busy = () => run && !run.quiet;   // busy: 進み具合を画面に出して読んでいる
function liveBox() {
  const b = el('input', { type: 'checkbox', checked: db.live !== 0 }); b.addEventListener('change', () => { db.live = b.checked ? 1 : 0; save(); if (b.checked) refresh(); });
  return el('label', { className: 'live' }, b, `自動更新（開いている間、${EVERY / 60e3}分ごと）`);
}
function viewSum() {
  const v = [], n = picked();
  if (!n && !busy()) return [el('div', { className: 'card' }, el('p', {}, el('b', { textContent: 'まず、読みたいサーバーを選びます' })), el('p', { textContent: 'チェックを入れたサーバーの投稿から、予定・タスク・お知らせをまとめます。' }), btn('サーバーを選ぶ', () => { tab = 'sv'; draw(); }, 'main'))];
  v.push(busy() ? progress() : el('div', { className: 'top' }, btn(`${n}サーバーを読み取る`, () => go(true), 'main'), el('p', { className: 'sub', textContent: db.at ? `前回 ${short(db.at)}・保存中の投稿 ${db.msg.length}件` : '' }), liveBox()));
  const miss = busy() ? [] : lacking();
  if (miss.length) v.push(el('div', { className: 'card' }, el('p', { textContent: `${names(miss)}は、まだ読み始めていません。` }), btn('読み始める', () => { tab = 'sv'; draw(); scrollTo(0, 0); })));
  if (!db.msg.length) return v.concat(el('p', { className: 'none', textContent: busy() || miss.length ? '' : db.at && db.ch.some(c => c.at) ? 'Discordから投稿が1件も返りませんでした。対象のチャンネルを一度開いてから、もう一度読み取ってください。変わらなければ「サーバー」→「データと診断」→「診断をコピー」の内容をClaudeに送ってください。' : 'まだ投稿がありません。「読み取る」を押してください。' }));
  const cnt = count(), gs = Object.keys(db.sv).filter(g => cnt.get(g)); if (flt && !gs.includes(flt)) flt = '';
  if (gs.length > 1) v.push(el('div', { className: 'chips', 'aria-label': 'サーバーで絞り込む' }, ['', ...gs].map(g => el('button', { className: g === flt ? 'on' : '', 'aria-pressed': g === flt, textContent: g ? gname(g) : 'すべて', on: () => { flt = g; draw(); } }))));
  v.push(el('div', { className: 'chips' }, [7, 14, 30, 60].map(d => el('button', { className: d === days ? 'on' : '', 'aria-pressed': d === days, textContent: `${d}日`, on: () => { days = d; draw(); } }))));
  v.push(el('div', { className: 'card' }, el('p', { textContent: '下の一覧は自動の判定です。Claudeに渡すと、文脈まで読んで整理します。' }), btn(flt ? 'このサーバーだけコピーしてClaudeを開く' : 'コピーしてClaudeを開く', toClaude)));
  const a = items();
  v.push(...section('予定', a.up, 'これからの予定は見つかりませんでした'), ...section('タスク', a.task, 'タスクは見つかりませんでした'), ...section('お知らせ', a.info, 'お知らせは見つかりませんでした'));
  if (a.old.length) { const d = el('details', { open: opened.has('old') }, el('summary', { textContent: `過ぎた予定（${a.old.length}件）` }), el('div', { className: 'list' }, a.old.slice(0, 40).map(row))); d.addEventListener('toggle', () => { if (d.open) opened.add('old'); else opened.delete('old'); }); v.push(d); }
  return v;
}
const names = l => l.slice(0, 5).map(gname).join('、') + (l.length > 5 ? `など${l.length}サーバー` : '');
/** サーバーごとの投稿数。 */
function count() { const g = new Map(db.ch.map(c => [c.id, c.gid])), n = new Map(); for (const m of db.msg) { const k = g.get(m.cid); n.set(k, (n.get(k) || 0) + 1); } return n; }

function viewSv() {
  const v = [], cnt = count(), miss = new Set(lacking()), ids = [...new Set([...guilds.keys(), ...db.ch.map(c => c.gid).filter(Boolean)])].sort((a, b) => !!db.sv[b] - !!db.sv[a] || gname(a).localeCompare(gname(b), 'ja'));      // 選んだものを上に
  const label = () => picked() ? `選んだ${picked()}サーバーを読み取る` : '読みたいサーバーにチェックを入れてください', main = btn(label(), () => go(true), 'main');
  v.push(busy() ? progress() : el('div', { className: 'top' }, main));
  if (miss.size && !busy() && (db.wide === 0 || bearer)) v.push(el('div', { className: 'card' }, el('p', {}, el('b', { textContent: 'あと少し: ' }), `${names([...miss])}は、どの投稿でもいいので1つ教えてください。`),
    el('ol', {}, ['そのサーバーの投稿を1つ長押しして「転送」', '送り先に、このアプリを起動したチャンネルを選んで送る', '全部送ったら、下のボタンを押す'].map(t => el('li', { textContent: t }))), btn('転送した分を登録', () => pickHere(true), 'main'), el('p', { className: 'sub', textContent: 'そのサーバーの中でリンクされているチャンネルを、自動でたどって読みます。' })));
  const say = g => { if (!db.sv[g]) return ''; const n = db.ch.filter(c => c.gid === g && c.on && !c.err && c.at).length; return n ? `${n}チャンネル・投稿${cnt.get(g) || 0}件` : miss.has(g) && (db.wide === 0 || bearer) ? '投稿を1つ転送してください' : 'まだ読んでいません'; };
  const rows = ids.map(g => {
    const box = el('input', { type: 'checkbox', checked: !!db.sv[g], 'aria-label': `${gname(g)}を読む` }), sub = el('div', { className: 'sub', textContent: say(g) });
    box.addEventListener('change', () => { if (box.checked) db.sv[g] = 1; else delete db.sv[g]; save(); sub.textContent = box.checked ? say(g) || 'まだ読んでいません' : ''; main.textContent = label(); if (box.checked) askWide(); });
    return el('label', { className: 'it' }, box, el('div', { className: 'tx' }, el('div', { className: 't', textContent: gname(g) }), sub));
  });
  v.push(el('h2', {}, 'サーバー', el('span', { textContent: `${ids.length}` })));
  if (ids.length > 12) { const f = el('input', { type: 'search', placeholder: '名前で探す', 'aria-label': 'サーバーを名前で探す' }); f.addEventListener('input', () => rows.forEach((r, i) => { r.hidden = !gname(ids[i]).toLowerCase().includes(f.value.trim().toLowerCase()); })); v.push(f); }
  v.push(ids.length ? el('div', { className: 'list' }, rows) : el('p', { className: 'none', textContent: 'サーバーの一覧を取得できませんでした。下の「リンクで登録する」を使ってください。' }));

  const box = el('textarea', { value: draft, rows: 4, placeholder: 'https://discord.gg/…\nhttps://discord.com/channels/…', 'aria-label': 'サーバーやチャンネルのリンク' }); box.addEventListener('input', () => { draft = box.value; });
  const paste = el('details', { open: openPaste || !!draft }, el('summary', { textContent: 'リンクで登録する' }), el('p', { className: 'sub', textContent: 'サーバーの招待リンクや、チャンネル・投稿のリンクを貼ると、そのサーバーを読み始めます。何個でもまとめて貼れます。' }), box,
    el('div', { className: 'act' }, btn('追加', () => addText(box.value), 'main'), navigator.clipboard && navigator.clipboard.readText ? btn('貼り付け', async () => { try { box.value += (box.value ? '\n' : '') + await navigator.clipboard.readText(); draft = box.value; } catch { toast('入力欄を長押しして「貼り付け」を選んでください'); } }) : null));
  paste.addEventListener('toggle', () => { openPaste = paste.open; }); v.push(paste);

  const has = ids.filter(g => db.sv[g] && db.ch.some(c => c.gid === g));
  if (has.length) v.push(el('details', { open: opened.has('*') }, el('summary', { textContent: '読んでいるチャンネルを見る・外す' }), has.map(g => {
    const cs = db.ch.filter(c => c.gid === g).sort((a, b) => !!a.err - !!b.err || (b.last || 0) - (a.last || 0)), in1 = el('div', { className: 'list' }), d = el('details', { open: opened.has(g) }, el('summary', { textContent: `${gname(g)}（${cs.filter(c => c.on && !c.err).length}）` }), in1);
    const fill = () => { if (!in1.childNodes.length) in1.append(...cs.map(chRow)); }; if (d.open) fill();
    d.addEventListener('toggle', () => { if (d.open) { opened.add(g); fill(); } else opened.delete(g); }); return d;
  })));
  if (has.length) v[v.length - 1].addEventListener('toggle', e => { if (e.target === e.currentTarget) { if (e.target.open) opened.add('*'); else opened.delete('*'); } });
  if (!kept) v.push(el('p', { className: 'sub late', textContent: 'この端末では登録を保存できません。自分用サーバーのチャンネルに投稿を転送しておき、そこから起動すると、毎回自動で読み込みます。' }));
  v.push(el('p', { className: 'sub', textContent: `1チャンネルにつき直近約30件を、1回に${MAX_RUN}チャンネルまで読みます。読むたびに貯まります。フォーラムとDMは読めません。` }),
    el('details', {}, el('summary', { textContent: 'データと診断' }), el('p', { className: 'sub', textContent: '投稿はこの端末のDiscord内にだけ保存され、60日で消えます。Claudeに渡るのは、コピーして貼り付けた分だけです。' }),
      el('p', { className: 'sub', textContent: `チャンネル一覧の許可: ${bearer ? 'あり' : db.wide === 0 ? 'なし（投稿からたどって読みます）' : 'まだ確認していません'}` }),
      el('div', { className: 'act' }, bearer ? null : btn('一覧の許可を頼む', async () => { await askWide(true); draw(); }), btn('診断をコピー', () => copy(diag()).then(ok => toast(ok ? 'コピーしました（本文は含みません）' : 'コピーできませんでした'))), btn('すべて消す', e => { if (run) return toast(BUSY); const b = e.currentTarget; if (b.dataset.y) { db = { ...EMPTY(), sv: {}, ...(db.wide !== undefined && { wide: db.wide }), ...(db.live !== undefined && { live: db.live }) }; full.clear(); opened.clear(); flt = ''; save(); draw(); toast('消しました'); } else { b.dataset.y = 1; b.textContent = '本当に消す'; } }))));
  return v;
}
function chRow(c) {
  const on = el('input', { type: 'checkbox', checked: !!c.on, 'aria-label': `${c.gname} ${c.name}を読む` }); on.addEventListener('change', () => { c.on = on.checked ? 1 : 0; save(); });
  const r = el('div', { className: 'it' }, on, el('div', { className: 'tx' }, el('div', { className: 't', textContent: `#${c.name || '…' + c.id.slice(-4)}` }), el('div', { className: 'sub' + (c.err ? ' late' : ''), textContent: c.err || (c.at ? `${c.n || 0}件` : 'まだ読んでいません') })), btn('外す', () => { db.ch = db.ch.filter(x => x !== c); db.msg = db.msg.filter(m => m.cid !== c.id); db.hide[c.id] = 1; save(); r.remove(); }));
  return r;
}
const diag = () => JSON.stringify({ v: 3, live: db.live, at: db.at, app: dc.app, platform: dc.platform, state, err: err && [err.code, err.message], wide: [db.wide, !!bearer, db.wideErr], guilds: guilds.size, sv: Object.keys(db.sv).map(g => [g.slice(-4), full.has(g) ? 1 : 0, db.ch.filter(c => c.gid === g).length, db.ch.filter(c => c.gid === g && c.err).length]), ch: db.ch.slice(0, 60).map(c => [c.id.slice(-6), c.type, c.n, c.auto, c.err]), bad: Object.keys(db.bad).length, msg: db.msg.length, info: info.slice(-25) });

async function copy(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* 許可がない環境 */ }
  const t = el('textarea', { value: text, readOnly: true, className: 'off' }); document.body.append(t); t.focus(); t.select(); t.setSelectionRange(0, text.length);
  let ok = false; try { ok = document.execCommand('copy'); } catch { /* 下で手動に切り替え */ } t.remove(); return ok;
}
async function toClaude() {
  const from = Date.now() - days * 86400e3, ch = new Map(shown().map(c => [c.id, c])), l = db.msg.filter(m => ch.has(m.cid) && m.ts >= from).map(m => ({ ...m, gname: ch.get(m.cid).gname, cname: ch.get(m.cid).name }));
  if (!l.length) return toast('この期間の投稿がありません');
  const text = forClaude(l);
  if (!await copy(text)) { const t = el('textarea', { value: text, readOnly: true, rows: 8 }); root.prepend(el('div', { className: 'card' }, el('p', { textContent: '自動でコピーできませんでした。下の文章を長押しして「すべて選択」→「コピー」し、Claudeに貼り付けてください。' }), t)); scrollTo(0, 0); return; }
  toast(`${l.length}件をコピーしました。Claudeに貼り付けて送ってください`);
  dc.call('OPEN_EXTERNAL_LINK', { url: 'https://claude.ai/new' }, 60000).catch(() => {});
}

function draw() {
  root.textContent = '';
  if (state === 'out') return root.append(el('div', { className: 'card' }, el('h1', { textContent: 'Discordまとめ' }), el('p', { textContent: 'このページは、スマホのDiscordの中で開いて使います。Developer Portalで設定したあと、自分用サーバーのチャンネルから起動してください。' })));
  if (state === 'wait') return root.append(el('h1', { textContent: 'Discordまとめ' }), el('div', { className: 'card', role: 'status' }, el('p', { textContent: note })));
  if (state === 'error') return root.append(el('h1', { textContent: 'Discordまとめ' }), el('div', { className: 'card' }, el('p', {}, el('b', { textContent: '接続できませんでした' })), el('p', { textContent: err.message }), el('div', { className: 'act' }, btn('もう一度', () => location.reload(), 'main'), btn('診断をコピー', () => copy(diag()).then(ok => toast(ok ? 'コピーしました' : diag()))))));
  root.append(el('h1', { textContent: 'Discordまとめ' }), el('div', { className: 'tabs', role: 'tablist' }, [['sum', 'まとめ'], ['sv', 'サーバー']].map(([k, n]) => el('button', { role: 'tab', 'aria-selected': tab === k, className: tab === k ? 'on' : '', textContent: n, on: () => { tab = k; draw(); } }))), ...(tab === 'sum' ? viewSum() : viewSv()));
}

/** 起動時: 転送された分を登録し、前回から10分たっていれば選んだサーバーを読み直す。 */
async function start() {
  const old = db.live !== 0 && Date.now() - db.at > EVERY, had = picked();
  if (had && db.wide === undefined) await Promise.race([askWide(), sleep(25000)]);
  await pickHere(); draw();
  if (old && had && !run) { const r = await readServers(false); draw(); if (r.ok) toast('最新の投稿を読み取りました'); }
  tried = old && had ? Date.now() : 0; setInterval(refresh, 30e3);
  for (const [o, e] of [[document, 'visibilitychange'], [window, 'focus'], [window, 'pageshow']]) o.addEventListener(e, refresh);   // Discordに戻ってきたとき
}
let tried = 0, going = false;
const typing = () => { const a = document.activeElement; return !!a && a.matches('textarea,input:not([type=checkbox])'); };
/** 自動更新: 画面に出ている間だけ、10分ごとに裏で読み直す。見ている位置は動かさない。 */
async function refresh() {
  if (db.live === 0 || going || run || asking || dc.dead || document.hidden || typing() || !picked() || Date.now() - Math.max(db.at, tried) < EVERY) return;
  going = true; tried = Date.now(); info = info.slice(-200);
  try {
    const had = new Set(db.msg.map(m => m.cid + m.id)); await pickHere(); if (run) return;
    const r = await readServers(false, null, true), ch = new Map(db.ch.map(c => [c.id, c])), fresh = db.msg.filter(m => !had.has(m.cid + m.id) && ch.has(m.cid)), hit = fresh.filter(m => parsed(m, ch.get(m.cid)).length).length;
    if (!r.quiet) draw(); else if (tab === 'sum') { const y = scrollY; draw(); scrollTo(0, y); }      // 「サーバー」タブは入力中かもしれないので描き直さない
    if (dc.dead) toast('Discordとの接続が切れました。一度閉じて、もう一度起動してください', 60000);
    else if (fresh.length) toast(`自動更新: 新しい投稿${fresh.length}件${hit ? `（予定・タスク・お知らせ ${hit}件）` : ''}`);
  } finally { going = false; tried = Date.now(); }
}

(async () => {
  if (!dc.inside) { state = 'out'; return draw(); }
  try { await signIn(); state = 'ok'; for (const c of db.ch) if (c.gid) c.gname = gname(c.gid); if (!picked()) tab = 'sv'; draw(); await start(); } catch (e) { err = e instanceof Fail ? e : new Fail(e.message, e.name); state = 'error'; draw(); }
})();
