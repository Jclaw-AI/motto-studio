// v2 の管理画面・アカウント画面・新規登録の共通部品。
// 文はキー方式（locales/ui.ja.json）。画面は日本語だけ。
(() => {
  const D = window.V2_LOCALES || {};                   // 文は locales/ui.ja.json（tools/i18n_build.py が static/v2/locales.js にまとめる）
  const lang = 'ja';
  function t(k, ...args) {
    const s = (D.ja || {})[k] ?? k;
    return s.replace(/\{(\d+)\}/g, (_, i) => args[+i] ?? '');
  }
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  async function api(path, body) {
    const opt = body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)};
    const r = await fetch(path, opt);
    const d = await r.json().catch(() => ({}));
    if (r.status === 401 && d.login) { location.href = '/login'; throw new Error('login'); }
    if (!r.ok) throw Object.assign(new Error(d.error || `HTTP ${r.status}`), {status: r.status, raw: d.error});
    return d;
  }
  const nf = (n, d = 0) => (n == null ? '—' : Number(n).toLocaleString('ja-JP', {minimumFractionDigits: d, maximumFractionDigits: d}));
  const usd = (n) => (n == null ? t('common.unlimited') : '$' + nf(n, 2));
  function toast(msg) {
    const el = document.createElement('div'); el.className = 'toast'; el.setAttribute('role', 'status'); el.textContent = msg;
    document.body.appendChild(el); setTimeout(() => el.remove(), 2200);
  }
  function applyText(root = document) {             // data-t="キー" の要素に訳を入れる（placeholder は data-tp）
    root.querySelectorAll('[data-t]').forEach((el) => { el.textContent = t(el.dataset.t); });
    root.querySelectorAll('[data-tp]').forEach((el) => { el.placeholder = t(el.dataset.tp); });
  }
  function groupFields(box) {                     // 「ラベル → 入力 → 説明」を 1 つの .field に包む（どのダイアログも同じ間隔・同じ幅）
    let cur = null;
    [...box.childNodes].forEach((n) => {
      if (n.nodeType === 3 && !n.textContent.trim()) { n.remove(); return; }
      if (n.nodeType === 1 && n.matches('label.f')) { cur = document.createElement('div'); cur.className = 'field'; box.insertBefore(cur, n); cur.appendChild(n); return; }
      if (n.nodeType === 1 && (n.matches('label.check, .picks, .need, .standalone') || n.tagName === 'P' && !cur)) { cur = null; return; }
      if (cur) cur.appendChild(n);
    });
  }
  function openDialog(title, fieldsHtml, onSubmit, opts = {}) {   // 見出し・本文・下の帯（ページに <dialog id="dlg"><form id="dlg-form"> が要る）
    const dlg = document.getElementById('dlg'), f = document.getElementById('dlg-form');
    f.innerHTML = `<div class="dlg-head"><h2>${esc(title)}</h2><button type="button" class="icon" id="dlg-x" aria-label="${esc(t('common.cancel'))}"><i class="ic ic-x"></i></button></div>
      <div class="dlg-body"><div class="fields" id="dlg-fields">${fieldsHtml}</div><div class="msg err" id="dlg-err"></div></div>
      <div class="dlg-foot">${opts.danger ? `<button type="button" class="danger ghost" id="dlg-danger">${esc(opts.danger)}</button>` : ''}<span class="sp"></span>
        <button type="button" id="dlg-cancel">${esc(t('common.cancel'))}</button>${opts.alt ? `<button type="button" id="dlg-alt">${esc(opts.alt)}</button>` : ''}<button class="primary" id="dlg-ok" value="ok">${esc(opts.ok || t('common.save'))}</button></div>`;
    groupFields(document.getElementById('dlg-fields'));
    const close = () => dlg.close();
    document.getElementById('dlg-x').onclick = close; document.getElementById('dlg-cancel').onclick = close;
    if (opts.alt) document.getElementById('dlg-alt').onclick = async () => { try { await opts.onAlt(new FormData(f)); close(); } catch (err) { document.getElementById('dlg-err').textContent = err.message; } };   // 2 つ目の行い（「条件だけ保存」など）
    if (opts.danger) document.getElementById('dlg-danger').onclick = async () => { try { if (await opts.onDanger()) close(); } catch (err) { document.getElementById('dlg-err').textContent = err.message; } };
    f.onsubmit = async (e) => {
      e.preventDefault();
      const ok = document.getElementById('dlg-ok'); ok.disabled = true;
      try { await onSubmit(new FormData(f)); close(); } catch (err) { document.getElementById('dlg-err').textContent = err.message; ok.disabled = false; }
    };
    dlg.showModal();
    const first = f.querySelector('.dlg-body input:not([readonly]):not([type=hidden]),.dlg-body select,.dlg-body textarea'); if (first) first.focus();
  }
  function taskName(k) {                            // 使用量の種類（gen.video・ai.assist.script…）を画面の名前に。辞書に無い AI の作業は「AI：」＋名前
    const key = 'usage.task.' + k, v = t(key);
    if (v !== key) return v;
    if (k.startsWith('ai.judge')) return t('usage.task.ai.judge') + k.slice(8).replace(/^\./, ' · ');
    if (k.startsWith('ai.')) return 'AI: ' + k.replace(/^ai\.(assist\.)?/, '');
    return k;
  }
  window.V2 = {lang, t, esc, api, nf, usd, toast, applyText, openDialog, groupFields, taskName};
})();
