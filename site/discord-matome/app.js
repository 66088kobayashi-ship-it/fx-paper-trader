import { clean, extract, links, refs, parseLinks, forClaude, short } from './lib.js?v=1';

const GAP = 900, MAX_CH = 60, KEEP = 60 * 86400e3, MAX_MSG = 3000;
const SCOPE = ['identify', 'guilds', 'messages.read'];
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

const b64 = b => btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
/** 秘密キーを使わない認証（PKCE）。トークンはメモリーだけに置き、保存しない。 */
async function signIn() {
  step('Discordに接続しています'); await dc.open();
  const verifier = b64(crypto.getRandomValues(new Uint8Array(48))), challenge = b64(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier)));
  step('許可を確認しています。画面が出たら「認証」を押してください');
  let code;
  try {
    ({ code } = await dc.call('AUTHORIZE', { client_id: dc.app, response_type: 'code', state: '', prompt: 'none', scope: SCOPE, code_challenge: challenge, code_challenge_method: 'S256' }, 300000));
  } catch (e) {
    throw new Fail(/denied|cancel/i.test(e.message) ? '許可がキャンセルされました。「もう一度」を押して「認証」を選んでください。'
      : /redirect/i.test(e.message) ? 'Developer Portal の OAuth2 → Redirects に https://127.0.0.1 を追加して保存してから、もう一度開いてください。'
      : `Discordが許可を出しませんでした（${e.message}）`, e.code);
  }
  step('ログインしています');
  const token = await exchange(code, verifier);
  const auth = await dc.call('AUTHENTICATE', { access_token: token }, 20000);
  if (auth && auth.scopes && !auth.scopes.includes('messages.read')) throw new Fail('投稿を読む許可（messages.read）が付きませんでした。', 'scope');
  me = String((auth && auth.user && auth.user.id) || '');
  guilds = await loadGuilds(token);
}
async function exchange(code, verifier) {
  const body = new URLSearchParams({ client_id: dc.app, grant_type: 'authorization_code', code, code_verifier: verifier });
  let j = null;
  try { j = await (await fetch('https://discord.com/api/oauth2/token', { method: 'POST', body })).json(); } catch (e) { throw new Fail('ログイン先に届きませんでした。通信を確認して、もう一度お試しください。', 'token ' + e.message); }
  if (j.access_token) return j.access_token;
  throw new Fail(/invalid_client|unauthorized_client/.test(j.error) ? 'Developer Portal の OAuth2 で「Public Client」をONにして保存してから、もう一度開いてください。' : `ログインに失敗しました（${j.error || '不明'}${j.error_description ? ': ' + j.error_description : ''}）`, 'token ' + j.error);
}
async function loadGuilds(token) {
  try { const j = await (await fetch('https://discord.com/api/v10/users/@me/guilds', { headers: { Authorization: 'Bearer ' + token } })).json(); return new Map(j.map(g => [String(g.id), g.name])); } catch (e) { info.push('guilds ' + e.message); return new Map(); }
}

// ---------- 保存（この端末のDiscordの中だけ） ----------
const EMPTY = { ch: [], msg: [], done: {}, at: 0, hide: {} };
let db = (() => { try { return { ...EMPTY, ...JSON.parse(localStorage.getItem('matome1') || '{}') }; } catch { return { ...EMPTY }; } })();
let kept = true;                                                  // 端末に保存できたか
function save() {
  const old = Date.now() - KEEP, ids = new Set(db.ch.map(c => c.id)); db.msg = db.msg.filter(m => m.ts > old && ids.has(m.cid)).sort((a, b) => b.ts - a.ts).slice(0, MAX_MSG);
  let msg = db.msg; kept = false;                                  // 容量が足りなければ、保存する分だけ古いものから減らす（表示中の分は減らさない）
  for (let i = 0; i < 5 && !kept; i++) { try { localStorage.setItem('matome1', JSON.stringify({ ...db, msg })); kept = true; } catch { msg = msg.slice(0, msg.length >> 1); } }
}

let me = '', guilds = new Map(), state = 'start', note = '', err = null, tab = 'sum', days = 14, run = null, draft = '', found = new Map(), info = [], openPaste = false;
const gname = id => guilds.get(String(id)) || (db.ch.find(c => c.gid === String(id)) || {}).gname || `サーバー…${String(id).slice(-4)}`;
const NOREAD = { 4: 'カテゴリ', 14: 'ディレクトリ', 15: 'フォーラム', 16: 'メディア' };

/** 1チャンネル読む。Discordが直近の投稿（約30件）を返す。 */
async function readOne(c) {
  let d = await dc.call('GET_CHANNEL', { channel_id: c.id }, 12000);
  if (!c.at && !NOREAD[d.type] && !(d.messages || []).length) { await sleep(GAP); d = await dc.call('GET_CHANNEL', { channel_id: c.id }, 12000); }
  c.name = d.name || c.name; c.type = d.type; c.gid = String(d.guild_id || c.gid || ''); c.gname = gname(c.gid); c.err = NOREAD[d.type] ? `${NOREAD[d.type]}は読めません` : '';
  const raw = d.messages || [], got = raw.map(m => clean({ guild_id: c.gid, ...m })).filter(Boolean).map(m => ({ ...m, cid: c.id }));
  for (const m of [{ content: d.topic || '' }, ...raw]) for (const l of links({ guild_id: c.gid, ...m })) if (l.gid && (!found.has(l.id) || l.name)) found.set(l.id, l);
  if (raw.length) {                                               // 取り直した範囲は置き換える（編集・削除を反映）
    const from = Math.min(...raw.map(m => Date.parse(m.timestamp)).filter(Number.isFinite)), ids = new Set(got.map(m => m.id));
    db.msg = db.msg.filter(m => m.cid !== c.id || (m.ts < from && !ids.has(m.id))).concat(got);
  }
  c.n = raw.length; c.at = Date.now(); return got.length;
}
async function readList(list) {
  run = { i: 0, n: list.length, name: '', stop: false }; let last = 0, ok = 0;
  for (const c of list) {
    if (run.stop || dc.dead) break;
    run.i++; run.name = c.gname || ''; if (run.i === 1) draw(); else tick();
    const w = last + GAP - Date.now(); if (w > 0) await sleep(w); last = Date.now();
    try { await readOne(c); ok++; } catch (e) { c.err = e.code === 'timeout' ? '応答なし（見る権限がない可能性）' : e.code === 4005 ? '見つかりません（権限がないか削除済み）' : e.message; info.push(`${c.id} ${e.code} ${e.message}`); }
  }
  run = null; if (ok) db.at = Date.now(); save();
  if (dc.dead) setTimeout(() => toast('Discordとの接続が切れました。一度閉じて、もう一度起動してください'), 0);
  return ok;
}
async function add(list) {
  if (run) return toast('読み取りが終わってから、もう一度押してください');
  const fresh = list.filter(x => !db.ch.some(c => c.id === x.id)).slice(0, MAX_CH - db.ch.length);
  if (!fresh.length) return toast(db.ch.length >= MAX_CH ? `登録は${MAX_CH}個までです` : '登録済みです');
  const cs = fresh.map(x => ({ id: x.id, gid: x.gid, name: x.name || '', gname: gname(x.gid), on: 1 })); db.ch.push(...cs); save();
  await readList(cs);
  const ng = cs.filter(c => c.err); toast(ng.length ? `${cs.length - ng.length}個を追加、${ng.length}個は読めませんでした` : `${cs.length}個を追加しました`); draw();
}
/** 起動したチャンネルに自分が転送・投稿したものから、読みたいチャンネルを登録する。 */
async function pickHere(again) {
  if (run) return toast('読み取りが終わってから、もう一度押してください');
  if (!dc.channel || !dc.guild) return again && toast('自分用サーバーのチャンネルから起動すると使えます');
  try {
    const d = await dc.call('GET_CHANNEL', { channel_id: dc.channel }, 12000), got = new Map();
    for (const m of d.messages || []) if (String((m.author || {}).id) === me) for (const x of refs(m)) if (x.id !== dc.channel && !db.hide[x.id]) got.set(x.id, x);
    const fresh = [...got.values()].filter(x => !db.ch.some(c => c.id === x.id));
    if (fresh.length) await add(fresh); else if (again) toast('新しく転送されたものはありません');
  } catch (e) { info.push('here ' + e.code + ' ' + e.message); if (again) toast('読み取れませんでした'); }
}

// ---------- 画面 ----------
const root = document.getElementById('app'), tip = document.getElementById('toast');
function el(t, a, ...kids) { const e = document.createElement(t); for (const k in a || {}) { if (k === 'on') e.addEventListener('click', a[k]); else if (k in e) e[k] = a[k]; else e.setAttribute(k, a[k]); } e.append(...kids.flat().filter(x => x !== null && x !== undefined && x !== false)); return e; }
function toast(s) { tip.textContent = s; tip.hidden = !s; clearTimeout(toast.t); toast.t = setTimeout(() => { tip.hidden = true; }, 5000); }
function step(s) { note = s; state = 'wait'; draw(); }
const btn = (text, on, cls = '') => el('button', { className: cls, textContent: text, on });
const openIn = m => { const c = db.ch.find(x => x.id === m.cid); if (c) dc.call('OPEN_EXTERNAL_LINK', { url: `https://discord.com/channels/${c.gid}/${c.id}/${m.id}` }, 60000).catch(() => toast('開けませんでした')); };

const memo = new WeakMap(), parsed = (m, c) => { let v = memo.get(m); if (!v) memo.set(m, v = extract(m, c)); return v; };
function items() {
  const from = Date.now() - days * 86400e3, now = Date.now(), today = new Date().setHours(0, 0, 0, 0), out = { up: [], task: [], info: [], old: [] }, seen = new Set(), ch = new Map(db.ch.filter(c => c.on).map(c => [c.id, c]));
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
const at = () => `読み取り中 ${run.i}/${run.n}　${run.name}`;
function progress() { run.p = el('p', { textContent: at() }); run.bar = el('progress', { max: run.n, value: run.i - 1 }); return el('div', { className: 'card', role: 'status' }, run.p, run.bar, btn('止める', () => { run.stop = true; })); }
function tick() { if (run.p) { run.p.textContent = at(); run.bar.value = run.i - 1; } }

function viewSum() {
  const on = db.ch.filter(c => c.on), v = [];
  if (!db.ch.length && !run) return [el('div', { className: 'card' }, el('p', {}, el('b', { textContent: 'まず、読みたいチャンネルを登録します' })), howto(), btn('チャンネルを登録する', () => { tab = 'ch'; draw(); }, 'main'))];
  v.push(run ? progress() : el('div', { className: 'top' }, btn(`${on.length}チャンネルを読み取る`, async () => { const ok = await readList(on); toast(ok ? '読み取りました' : '読み取れませんでした'); draw(); }, 'main'), el('p', { className: 'sub', textContent: db.at ? `前回 ${short(db.at)}・保存中の投稿 ${db.msg.length}件` : '' })));
  v.push(el('div', { className: 'chips' }, [7, 14, 30, 60].map(d => el('button', { className: d === days ? 'on' : '', 'aria-pressed': d === days, textContent: `${d}日`, on: () => { days = d; draw(); } }))));
  if (!db.msg.length) return v.concat(el('p', { className: 'none', textContent: run ? '' : db.at && db.ch.some(c => c.at) ? 'Discordから投稿が1件も返りませんでした。対象のチャンネルを一度開いてから、もう一度読み取ってください。変わらなければ「チャンネル」→「データと診断」→「診断をコピー」の内容をClaudeに送ってください。' : 'まだ投稿がありません。「読み取る」を押してください。' }));
  v.push(el('div', { className: 'card' }, el('p', { textContent: '下の一覧は自動の判定です。Claudeに渡すと、文脈まで読んで整理します。' }), btn('コピーしてClaudeを開く', toClaude)));
  const a = items();
  v.push(...section('予定', a.up, 'これからの予定は見つかりませんでした'), ...section('タスク', a.task, 'タスクは見つかりませんでした'), ...section('お知らせ', a.info, 'お知らせは見つかりませんでした'));
  if (a.old.length) v.push(el('details', {}, el('summary', { textContent: `過ぎた予定（${a.old.length}件）` }), el('div', { className: 'list' }, a.old.slice(0, 40).map(row))));
  return v;
}
const howto = () => el('ol', {}, ['Discordで読みたいチャンネルを開き、投稿をどれか1つ長押しして「転送」', '送り先に、このアプリを起動したチャンネルを選んで送る', '下の「転送した分を登録」を押す（次に起動したときは自動）'].map(t => el('li', { textContent: t })));
function viewCh() {
  const v = [], box = el('textarea', { value: draft, rows: 4, placeholder: 'https://discord.com/channels/…', 'aria-label': 'チャンネルのリンク' }); box.addEventListener('input', () => { draft = box.value; });
  const paste = el('div', {}, el('p', { className: 'sub', textContent: 'チャンネルを長押しして「リンクをコピー」か「チャンネルIDをコピー」を選び、ここに貼り付けます。何個でもまとめて貼れます。' }), box,
    el('div', { className: 'act' }, btn('追加', () => { const l = parseLinks(box.value); if (!l.length) return toast(/@me/.test(box.value) ? 'DMは登録できません。サーバーのチャンネルのリンクを貼ってください' : 'チャンネルのリンクが見つかりません'); if (!run) draft = ''; for (const x of l) delete db.hide[x.id]; add(l); }, 'main'), navigator.clipboard && navigator.clipboard.readText ? btn('貼り付け', async () => { try { box.value += (box.value ? '\n' : '') + await navigator.clipboard.readText(); draft = box.value; } catch { toast('入力欄を長押しして「貼り付け」を選んでください'); } }) : null));
  const more = el('details', { open: openPaste || !!draft }, el('summary', { textContent: 'リンクを貼って登録する' }), paste); more.addEventListener('toggle', () => { openPaste = more.open; });
  v.push(el('div', { className: 'card' }, howto(), btn('転送した分を登録', () => pickHere(true), 'main'), more));
  if (run) v.push(progress());
  const sug = [...found.values()].filter(x => !db.ch.some(c => c.id === x.id) && !db.hide[x.id] && (guilds.size === 0 || guilds.has(x.gid))).slice(0, 12);
  if (sug.length) v.push(el('h2', {}, '投稿に出てきたチャンネル'), el('div', { className: 'chips wrap' }, sug.map(x => btn(`＋ ${gname(x.gid)} #${x.name || '…' + x.id.slice(-4)}`, () => add([x])))));
  v.push(el('h2', {}, '登録済み', el('span', { textContent: `${db.ch.length}/${MAX_CH}` })));
  if (!db.ch.length) v.push(el('p', { className: 'none', textContent: 'まだありません' }));
  else v.push(el('div', { className: 'list' }, [...db.ch].sort((a, b) => (a.gname || '').localeCompare(b.gname || '', 'ja')).map(c => {
    const on = el('input', { type: 'checkbox', checked: !!c.on, 'aria-label': `${c.gname} ${c.name}を読む` }); on.addEventListener('change', () => { c.on = on.checked ? 1 : 0; save(); });
    return el('div', { className: 'it' }, on, el('div', { className: 'tx' }, el('div', { className: 't', textContent: `#${c.name || '…' + c.id.slice(-4)}` }), el('div', { className: 'sub' + (c.err ? ' late' : ''), textContent: c.err || `${c.gname}・${c.n || 0}件` })), btn('外す', () => { db.ch = db.ch.filter(x => x !== c); db.msg = db.msg.filter(m => m.cid !== c.id); db.hide[c.id] = 1; save(); draw(); }));
  })));
  if (!kept) v.push(el('p', { className: 'sub late', textContent: 'この端末では登録を保存できません。自分用サーバーのチャンネルにリンクを貼っておき、そこから起動すると、毎回自動で読み込みます。' }));
  v.push(el('p', { className: 'sub', textContent: '1チャンネルにつき直近約30件を読みます。読むたびに貯まるので、忙しいチャンネルはこまめに読み取ってください。フォーラムとDMは読めません。' }),
    el('details', {}, el('summary', { textContent: 'データと診断' }), el('p', { className: 'sub', textContent: '投稿はこの端末のDiscord内にだけ保存され、60日で消えます。Claudeに渡るのは、コピーして貼り付けた分だけです。' }), el('div', { className: 'act' }, btn('診断をコピー', () => copy(diag()).then(ok => toast(ok ? 'コピーしました（本文は含みません）' : 'コピーできませんでした'))), btn('すべて消す', e => { if (run) return toast('読み取りが終わってから、もう一度押してください'); const b = e.currentTarget; if (b.dataset.y) { db = { ch: [], msg: [], done: {}, at: 0, hide: {} }; found.clear(); save(); draw(); toast('消しました'); } else { b.dataset.y = 1; b.textContent = '本当に消す'; } }))));
  return v;
}
const diag = () => JSON.stringify({ v: 1, app: dc.app, platform: dc.platform, state, err: err && [err.code, err.message], guilds: guilds.size, ch: db.ch.map(c => [c.id, c.type, c.n, c.err]), msg: db.msg.length, info: info.slice(-20) });

async function copy(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* 許可がない環境 */ }
  const t = el('textarea', { value: text, readOnly: true, className: 'off' }); document.body.append(t); t.focus(); t.select(); t.setSelectionRange(0, text.length);
  let ok = false; try { ok = document.execCommand('copy'); } catch { /* 下で手動に切り替え */ } t.remove(); return ok;
}
async function toClaude() {
  const from = Date.now() - days * 86400e3, ch = new Map(db.ch.filter(c => c.on).map(c => [c.id, c])), l = db.msg.filter(m => ch.has(m.cid) && m.ts >= from).map(m => ({ ...m, gname: ch.get(m.cid).gname, cname: ch.get(m.cid).name }));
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
  root.append(el('h1', { textContent: 'Discordまとめ' }), el('div', { className: 'tabs', role: 'tablist' }, [['sum', 'まとめ'], ['ch', 'チャンネル']].map(([k, n]) => el('button', { role: 'tab', 'aria-selected': tab === k, className: tab === k ? 'on' : '', textContent: n, on: () => { tab = k; draw(); } }))), ...(tab === 'sum' ? viewSum() : viewCh()));
}

/** 起動時: 転送された分を登録し、前回から10分たっていれば登録済みのチャンネルを読み直す。 */
async function start() {
  const due = Date.now() - db.at > 600e3, before = db.ch.filter(c => c.on);
  await pickHere(); draw();
  if (due && before.length && !run) { await readList(before); draw(); toast('最新の投稿を読み取りました'); }
}

(async () => {
  if (!dc.inside) { state = 'out'; return draw(); }
  try { await signIn(); state = 'ok'; for (const c of db.ch) c.gname = gname(c.gid); if (!db.ch.length) tab = 'ch'; draw(); await start(); } catch (e) { err = e instanceof Fail ? e : new Fail(e.message, e.name); state = 'error'; draw(); }
})();
