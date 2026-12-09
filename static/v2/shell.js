// 全部の画面で同じ「左のナビ」と「上の帯（ヘッダー）」。
//  左のナビ＝行き先（作る・作品・制作リスト／使用量・組織・アカウント／管理者の道具／ヘルプ・報告）。どの画面でも同じ項目・同じ順・同じアイコン。
//  上の帯＝今の状態の知らせだけ（動かし方・工場の進み具合・生成リソース・ログイン中の人）。
// 作品画面（index.html）も同じ NAV と同じ状態の読み込み（/api/status）を使う。項目を足すときはここの NAV だけを直す。
(() => {
  const {t, esc} = window.V2;
  // side＝作品画面の中で開くもの（作品画面では sideGo(side)、ほかの画面では /#side に移る）。mob＝スマホの下のタブにも出す
  const NAV = [
    // 使う場面で分ける：ダッシュボード／制作（手で作る・作った作品）／自動制作（原作ライブラリ → 制作ライン）／自分（使用量・アカウント・組織）／管理
    {k: 'overview', href: '/overview', ic: 'gauge', l: 'nav.overview', login: true, mob: true},
    {sep: true, label: 'nav.make_group'},
    {k: 'create', href: '/', ic: 'sparkles', l: 'nav.create', side: 'create'},
    {k: 'works', href: '/#works', ic: 'clapperboard', l: 'nav.works', side: 'works', mob: true},
    {sep: true, login: true, label: 'nav.auto_group'},
    {k: 'library', href: '/library', ic: 'book-open', l: 'lib.title', login: true, mob: true},
    {k: 'factory', href: '/factory', ic: 'layers-2', l: 'nav.factory', login: true, mob: true},
    {sep: true, login: true, label: 'nav.me_group'},
    {k: 'usage', href: '/usage', ic: 'activity', l: 'nav.usage', login: true},
    {k: 'account', href: '/account', ic: 'circle-user', l: 'nav.account', login: true, mob: true},
    {k: 'teams', href: '/#teams', ic: 'users', l: 'nav.teams', side: 'teams', login: true},
    {sep: true, admin: true, label: 'nav.admin_group'},
    {k: 'admin', href: '/admin', ic: 'sliders', l: 'nav.admin', admin: true},
    {k: 'eff', href: '/#eff', ic: 'clock', l: 'nav.eff', side: 'eff', admin: true},
  ];
  const FOOT = [
    {k: 'help', href: '/#help', ic: 'circle-help', l: 'nav.help', side: 'help'},
    {k: 'feedback', href: '/#feedback', ic: 'message-square', l: 'nav.feedback', side: 'feedback'},
  ];
  const SIDE_KEYS = [...NAV, ...FOOT].filter((x) => x.side).map((x) => x.side);

  // ---- 左のナビ -------------------------------------------------------------
  // 細いナビ（アイコンだけ）が既定。広げると文字つき（motto.rail に覚える）
  function rail() { try { return localStorage.getItem('motto.rail') !== '0'; } catch (e) { return true; } }
  function setRail(on) { try { localStorage.setItem('motto.rail', on ? '1' : '0'); } catch (e) {} document.body.classList.toggle('rail', on); }
  function item(x, active, st) {
    const cnt = x.k === 'feedback' && st && st.feedback_open ? `<span class="cnt">${st.feedback_open}</span>` : '';
    return `<a class="sd-item${x.k === active ? ' on' : ''}${x.mob ? ' mob' : ''}" href="${x.href}" data-k="${x.k}" data-tip="${esc(t(x.l))}" aria-label="${esc(t(x.l))}"${x.side ? ` data-side="${x.side}"` : ''}><i class="ic ic-${x.ic}"></i><span>${esc(t(x.l))}</span>${cnt}</a>`;
  }
  function setMore(on) {                            // スマホの「その他」の開け閉め（開いている間はナビをお知らせの列より前に出す）
    const more = document.querySelector('#sd-more'), pop = document.querySelector('#sd-more-pop');
    if (!more || !pop || pop.hidden === !on) return;
    pop.hidden = !on; more.setAttribute('aria-expanded', on ? 'true' : 'false'); document.body.classList.toggle('sd-more-open', on);
  }
  function renderNav(el, {active, me, auth, sub, onSide, status} = {}) {
    // me：ログイン中の人（無ければ null）。auth：ログインのあるサーバーか。sub：管理画面の中の項目（管理の下に入れる要素）
    const admin = !auth || !!(me && me.admin), logged = !auth || !!me;
    const show = (x) => (!x.admin || admin) && (!x.login || logged);   // ログインなしのサーバー（試験場・mock）でも本番と同じ項目を出す
    el.id = 'side';
    document.body.classList.toggle('rail', rail());
    el.setAttribute('aria-label', t('nav.menu'));
    el.innerHTML = `<a class="sd-brand" href="/"><span class="mark"><i class="ic ic-clapperboard"></i></span><span>Motto Studio</span></a>`
      + NAV.filter(show).map((x) => x.sep ? `<div class="sd-sep">${x.label ? `<span>${esc(t(x.label))}</span>` : ''}</div>` : item(x, active, status) + (x.k === 'admin' && sub ? '<div class="sd-sub" id="sd-sub"></div>' : '')).join('')
      + `<div class="sd-foot">${FOOT.filter(show).map((x) => item(x, active, status)).join('')}<button type="button" class="sd-item" id="sd-rail" data-tip="${esc(t(rail() ? 'nav.expand' : 'nav.collapse'))}" aria-label="${esc(t(rail() ? 'nav.expand' : 'nav.collapse'))}"><i class="ic ic-${rail() ? 'panel-left-open' : 'panel-left-close'}"></i><span>${esc(t('nav.collapse'))}</span></button><div id="sd-quota"></div></div>`;
    // スマホの下のタブ：mob でない行き先（使用量・組織・管理者の道具・ヘルプ・報告）は「その他」にまとめる（入口が無くなっていた）
    const rest = [...NAV, ...FOOT].filter((x) => !x.sep && !x.mob && show(x) && (logged || x.k !== 'feedback'));
    if (rest.length) {
      el.insertAdjacentHTML('beforeend', `<button type="button" class="sd-item mob" id="sd-more" aria-haspopup="true" aria-expanded="false"><i class="ic ic-ellipsis"></i><span>${esc(t('nav.more'))}</span></button>`
        + `<div class="sd-more-pop" id="sd-more-pop" hidden>${rest.map((x) => `<a class="sd-more-item${x.k === active ? ' on' : ''}" href="${x.href}" data-k="${x.k}"${x.side ? ` data-side="${x.side}"` : ''}><i class="ic ic-${x.ic}"></i><span>${esc(t(x.l))}</span></a>`).join('')}</div>`);
      const more = el.querySelector('#sd-more'), pop = el.querySelector('#sd-more-pop');
      more.onclick = (e) => { e.stopPropagation(); setMore(pop.hidden); };
      pop.onclick = () => setMore(false);
      if (!renderNav.moreBound) { renderNav.moreBound = true; document.addEventListener('click', (e) => { if (!e.target.closest('#sd-more-pop')) setMore(false); }); }
    }
    el.querySelector('#sd-rail').onclick = () => { setRail(!rail()); renderNav(el, arguments[1]); };
    const holder = el.querySelector('#sd-sub');
    if (sub && holder) holder.appendChild(sub);                  // 管理画面の項目は「管理画面」の下（管理者と分かってから）
    if (onSide) el.querySelectorAll('[data-side]').forEach((a) => a.onclick = (e) => { e.preventDefault(); onSide(a.dataset.side); });
    if (!logged) el.querySelectorAll('[data-k="feedback"]').forEach((a) => a.remove());
  }
  function renderQuota(el, q) {                     // 今月の上限（左のナビの下）。押すと使用量の画面
    if (!el) return;
    if (!q || !q.quota || (q.quota.gen_month == null && q.quota.usd_month == null)) { el.innerHTML = ''; el.className = ''; return; }
    const parts = [], ratios = [];
    if (q.quota.gen_month != null) { parts.push(t('quota.left_gens', `<b>${q.left.gens}</b>`)); ratios.push(q.quota.gen_month ? q.used.gens / q.quota.gen_month : 1); }
    if (q.quota.usd_month != null) { parts.push(t('quota.left_usd', `<b>$${(+q.left.usd).toFixed(2)}</b>`)); ratios.push(q.quota.usd_month ? q.used.usd / q.quota.usd_month : 1); }
    const r = Math.min(1, Math.max(...ratios));
    el.className = r >= 1 ? 'ng' : r >= 0.8 ? 'warn' : '';
    el.title = t('quota.tip');
    el.innerHTML = (r >= 1 ? `<b>${esc(t('quota.used_up'))}</b>` : parts.join('<br>')) + `<div class="bar"><span style="width:${Math.round(r * 100)}%"></span></div>`;
    el.onclick = () => { location.href = '/usage'; };
  }

  // ---- 上の帯の状態（胶囊：丸い点＋文字） ------------------------------------
  const PHASES = ['script', 'assets', 'prompts', 'video', 'fixing', 'done', 'finished'];
  const pill = (el, cls, html, tip) => { el.className = 'tb-pill ' + cls; el.innerHTML = html; el.title = tip || ''; el.style.display = ''; };
  function modeBadge(el, st) {
    if (!el || !st) return;
    const k = st.mode === 'mock' ? 'mock' : st.mode === 'dry' ? 'dry' : st.dev ? 'dev' : 'real';
    pill(el, k === 'real' ? 'ok' : 'warn', `<span class="dot"></span>${esc(t('hdr.mode.' + k))}`, t('hdr.mode.' + k + '_tip'));
  }
  function factoryBadge(el, f) {                    // 自分の工場が今作っている 1 本（押すと流水線）
    if (!el) return;
    if (!f) { el.style.display = 'none'; return; }
    const bits = [t('lib.state.' + f.state)];
    if (f.state === 'producing' && f.ep) bits.push(t('hdr.ep', f.ep) + (f.phase && PHASES.includes(f.phase) ? ' ' + t('hdr.phase.' + f.phase) : ''));
    if (f.eta_min) bits.push(t('hdr.eta', f.eta_min));
    pill(el, f.state === 'fixing' ? 'warn' : 'acc', `<span class="dot"></span>${esc(t('hdr.factory', bits.join(' · ')))}`, t('hdr.factory_tip', f.title || ''));
    el.style.cursor = 'pointer'; el.onclick = () => { location.href = '/factory'; };
  }
  // 上の帯の「生成リソース」：足した生成リソースを 1 つの印に。乗せる（スマホは押す）と 言語モデル・動画・画像 ごとの状態
  function resourceBadge(el, r, _unused, admin) {   // 3 つ目の引数は旧い呼び方との互換のため（使わない）
    if (!el) return;
    if (!r || !r.groups || !r.groups.some((g) => g.total)) { el.style.display = 'none'; return; }
    const cls = r.state === 'ng' ? 'ng' : r.state === 'warn' ? 'warn' : 'ok';
    const nAl = r.alert_count || 0, svT = (x) => x;   // 預警の数
    pill(el, cls, `<span class="dot"></span><span class="lbl">${esc(t('hdr.res'))}</span><b>${esc(nAl ? t('hdr.res_alerts', nAl) : r.bad ? t('hdr.res_bad', r.bad) : t('hdr.res_ok'))}</b><i class="ic ic-chevron-down solo"></i>`, '');
    el.setAttribute('aria-haspopup', 'true');
    const L = V2.lang, lbl = (o) => typeof o === 'string' ? o : (o[L] || o.ja);
    const CLS = {ok: 'ok', busy: 'busy', warn: 'warn', down: 'ng', off: 'off', unset: 'warn', unknown: ''};
    const alertsHtml = (r.alerts || []).length ? `<div class="res-al">${r.alerts.map((a) => `<div class="res-a ${a.level === 'error' ? 'ng' : 'warn'}"><i class="ic ic-triangle-alert"></i><span>${esc(t('alert.' + a.code, ...(a.args || []).map(svT)))}</span></div>`).join('')}</div>` : '';
    const panel = () => `<div class="res-pop" role="dialog" aria-label="${esc(t('hdr.res'))}">${alertsHtml}${r.groups.filter((g) => g.items.length).map((g) => `<div class="res-g">
        <div class="res-gh"><span class="dot ${g.state}"></span><b>${esc(t('hdr.res_g.' + g.key))}</b><span class="n">${g.ok}/${g.total}</span></div>
        ${g.items.map((x) => `<div class="res-i"><span class="dot ${CLS[x.state] || ''}"></span><span class="nm">${esc(lbl(x.name))}</span><span class="st">${esc(t('mon.state.' + x.state))}</span>${x.detail ? `<span class="dt">${esc(lbl(x.detail)).slice(0, 48)}</span>` : ''}</div>`).join('')}</div>`).join('')}
      ${admin ? `<div class="res-more"><a href="/admin#infra">${esc(t('hdr.res_more'))}</a></div>` : ''}</div>`;
    let pop = null, hideT = null;
    const show = () => { clearTimeout(hideT); if (pop) return; pop = document.createElement('div'); pop.innerHTML = panel(); pop = pop.firstElementChild; document.body.appendChild(pop);
      const b = el.getBoundingClientRect(); pop.style.top = (b.bottom + 6) + 'px'; pop.style.right = Math.max(8, innerWidth - b.right) + 'px';
      pop.onmouseenter = () => clearTimeout(hideT); pop.onmouseleave = hide; };
    const hide = () => { hideT = setTimeout(() => { if (pop) { pop.remove(); pop = null; } }, 180); };
    el.onmouseenter = show; el.onmouseleave = hide; el.onfocus = show; el.onblur = hide;
    el.onclick = (e) => { e.stopPropagation(); if (pop) { pop.remove(); pop = null; } else show(); };
    document.querySelectorAll('.res-pop').forEach((x) => x.remove());   // 描き直したら古い窓は閉じる
  }
  function menu(anchor, rows, onPick) {             // 小さな下に開く選択（ユーザー）
    document.querySelectorAll('.v2menu').forEach((m) => m.remove());
    const m = document.createElement('div'); m.className = 'v2menu'; m.setAttribute('role', 'menu');
    m.innerHTML = rows.map((r) => r.hr ? '<hr>' : r.text ? `<div class="v2menu-note">${esc(r.text)}</div>` : `<button type="button" role="menuitem" data-k="${esc(r.k)}"${r.danger ? ' class="danger"' : ''}${r.cur ? ' aria-checked="true"' : ''}>${r.ic ? `<i class="ic ic-${r.ic}"></i>` : ''}${esc(r.label)}${r.cur ? '<i class="ic ic-check solo" style="margin-left:auto"></i>' : ''}</button>`).join('');
    document.body.appendChild(m);
    let b = anchor.getBoundingClientRect();
    if (!b.width) { const u = document.querySelector('#tb-user, #hdr-user'); b = u && u.getBoundingClientRect().width ? u.getBoundingClientRect() : {bottom: 54, right: innerWidth - 8}; }   // 隠れたボタンから開いたときは、人のボタンの下に
    m.style.top = (b.bottom + 6) + 'px'; m.style.right = Math.max(8, innerWidth - b.right) + 'px';
    m.onclick = (e) => { const x = e.target.closest('button[data-k]'); if (!x) return; m.remove(); onPick(x.dataset.k); };
    const first = m.querySelector('button'); if (first) first.focus();
    m.onkeydown = (e) => { if (e.key === 'Escape') { m.remove(); anchor.focus(); } };
    setTimeout(() => document.addEventListener('click', function off(e) { if (!m.contains(e.target)) { m.remove(); document.removeEventListener('click', off); } }), 0);
  }
  function userButton(el, me, extra = []) {         // ログイン中の人（胶囊：名前＋役割）。押すと アカウント・自分の報告・（作品画面の追加）・ログアウト
    if (!el) return;
    if (!me) { el.style.display = 'none'; return; }
    el.className = 'tb-pill'; el.style.display = '';
    el.innerHTML = `<i class="ic ic-circle-user"></i><b>${esc(me.name || me.id)}</b><span class="lbl">${esc(me.admin ? t('users.admin') : t('users.member'))}</span><i class="ic ic-chevron-down solo"></i>`;
    el.title = t('hdr.user_tip');
    el.onclick = (e) => {
      e.stopPropagation();
      const prefs = [{k: 'theme', ic: 'contrast', label: t(window.mottoTheme && mottoTheme.get() === 'light' ? 'hdr.theme_dark' : 'hdr.theme_light')}];   // スマホは上の帯に色のボタンを出さないので、ここから
      menu(el, [{text: 'ID: ' + me.id}, {k: 'account', ic: 'circle-user', label: t('nav.account')}, ...prefs, {k: 'fblist', ic: 'message-square', label: t(me.admin ? 'nav.all_feedback' : 'nav.my_feedback')}, ...extra, {hr: true}, {k: 'logout', ic: 'log-out', label: t('nav.logout'), danger: true}],
        async (k) => {
          if (k === 'theme') { if (window.mottoTheme) mottoTheme.toggle(); }
          else if (k === 'account') location.href = '/account';
          else if (k === 'fblist') location.href = '/#fblist';
          else if (k === 'logout') { try { await fetch('/api/logout', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'}); } catch (x) {} location.href = '/login'; }
          else { const x = extra.find((r) => r.k === k); if (x && x.run) x.run(); }
        });
    };
  }
  function themeButton(el) {                        // 深色・浅色（theme.js）
    if (!el || !window.mottoTheme) return;
    const draw = () => { el.innerHTML = '<i class="ic ic-contrast"></i>'; el.title = t(mottoTheme.get() === 'light' ? 'hdr.theme_dark' : 'hdr.theme_light'); el.setAttribute('aria-label', el.title); };
    draw(); el.onclick = () => { mottoTheme.toggle(); draw(); };
  }

  // ---- 検索（Ctrl K）：行き先・作品・脚本 --------------------------------------
  let WORKS = null;
  async function works() {
    if (WORKS) return WORKS;
    try { const r = await fetch('/api/projects'); const d = await r.json(); WORKS = (d.projects || []).map((p) => ({title: p.title_ja || p.slug, slug: p.slug})); } catch (e) { WORKS = []; }
    return WORKS;
  }
  function openSearch(onSide) {
    if (document.querySelector('.cmdk-bg')) return;
    const bg = document.createElement('div'); bg.className = 'cmdk-bg';
    bg.innerHTML = `<div class="cmdk" role="dialog" aria-modal="true" aria-label="${esc(t('hdr.search'))}"><div class="cmdk-in"><i class="ic ic-search"></i><input id="cmdk-q" placeholder="${esc(t('hdr.search_ph'))}" autocomplete="off" aria-label="${esc(t('hdr.search'))}"><span class="kbd">Esc</span></div><div class="cmdk-list" id="cmdk-list" role="listbox"></div></div>`;
    document.body.appendChild(bg);
    const q = bg.querySelector('#cmdk-q'), list = bg.querySelector('#cmdk-list');
    const me = ST && ST.me, admin = !(ST && ST.auth) || !!(me && me.admin);
    const pages = [...NAV, ...FOOT].filter((x) => !x.sep && (!x.admin || admin)).map((x) => ({grp: 'nav', ic: x.ic, label: t(x.l), go: () => { if (onSide && x.side) { close(); onSide(x.side); } else location.href = x.href; }}));
    let sel = 0, rows = [];
    const close = () => { bg.remove(); document.removeEventListener('keydown', key, true); };
    const draw = (ws) => {
      const s = q.value.trim().toLowerCase(), hit = (x) => !s || x.label.toLowerCase().includes(s);
      rows = pages.filter(hit).concat((ws || []).filter((w) => !s || w.title.toLowerCase().includes(s)).slice(0, 8).map((w) => ({grp: 'works', ic: 'play', label: w.title, small: w.slug, go: () => { location.href = '/?slug=' + encodeURIComponent(w.slug); }})));
      sel = Math.min(sel, Math.max(0, rows.length - 1));
      let html = '', g = null;
      rows.forEach((r, i) => { if (r.grp !== g) { g = r.grp; html += `<div class="cmdk-grp">${esc(t('hdr.search_' + g))}</div>`; } html += `<button type="button" class="cmdk-item${i === sel ? ' sel' : ''}" data-i="${i}" role="option" aria-selected="${i === sel}"><i class="ic ic-${r.ic}"></i>${esc(r.label)}${r.small ? `<small class="notr">${esc(r.small)}</small>` : ''}</button>`; });
      list.innerHTML = html || `<div class="cmdk-empty">${esc(t('hdr.search_none'))}</div>`;
      const cur = list.querySelector('.sel'); if (cur) cur.scrollIntoView({block: 'nearest'});
    };
    const key = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); close(); }
      else if (e.key === 'ArrowDown') { e.preventDefault(); sel = Math.min(rows.length - 1, sel + 1); draw(WORKS); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); sel = Math.max(0, sel - 1); draw(WORKS); }
      else if (e.key === 'Enter' && rows[sel]) { e.preventDefault(); rows[sel].go(); }
    };
    document.addEventListener('keydown', key, true);
    bg.onclick = (e) => { if (e.target === bg) close(); const b = e.target.closest('.cmdk-item'); if (b) rows[+b.dataset.i].go(); };
    q.oninput = () => { sel = 0; draw(WORKS); };
    draw(null); q.focus();
    works().then((ws) => { if (document.body.contains(bg)) draw(ws); });
  }
  function bindSearch(btn, onSide) {                // 検索の入口と Ctrl K（⌘K）
    if (btn) { btn.innerHTML = `<i class="ic ic-search"></i><span>${esc(t('hdr.search_ph'))}</span><span class="kbd">${/Mac|iPhone|iPad/.test(navigator.platform) ? '⌘K' : 'Ctrl K'}</span>`; btn.onclick = () => openSearch(onSide); btn.setAttribute('aria-label', t('hdr.search')); btn.dataset.tip = t('hdr.search_tip'); }
    document.addEventListener('keydown', (e) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openSearch(onSide); } });
  }

  // ---- 悬停の説明（左のナビのアイコン・上の帯のボタンと胶囊）。ナビの中に置くと縦のスクロールで切れるので、画面の一番上に浮かせる
  let tipEl = null, tipFor = null;
  function hideTip() { if (tipEl) tipEl.hidden = true; tipFor = null; }
  function showTip(el) {
    if (el.title) { el.dataset.tip = el.title; el.removeAttribute('title'); }          // ブラウザの遅い説明と二重にしない
    const txt = el.dataset.tip; if (!txt) return;
    if (!tipEl) { tipEl = document.createElement('div'); tipEl.className = 'v2tip'; tipEl.setAttribute('role', 'tooltip'); document.body.appendChild(tipEl); }
    tipEl.textContent = txt; tipEl.hidden = false; tipFor = el;
    const r = el.getBoundingClientRect(), side = !!el.closest('#side'), w = tipEl.offsetWidth, h = tipEl.offsetHeight;
    if (side && innerWidth >= 900) { tipEl.style.left = (r.right + 10) + 'px'; tipEl.style.top = Math.max(6, r.top + r.height / 2 - h / 2) + 'px'; tipEl.dataset.side = 'right'; }
    else { tipEl.style.left = Math.max(6, Math.min(innerWidth - w - 6, r.left + r.width / 2 - w / 2)) + 'px'; tipEl.style.top = (r.bottom + 8) + 'px'; tipEl.dataset.side = 'bottom'; }
  }
  const TIP_SEL = '[data-tip]:not(#side *), .topbar [title], body > header [title]';   // 左のナビは説明を出さない（乗せると全部広がって文字が見えるので）
  document.addEventListener('mouseover', (e) => {
    const el = e.target.closest && e.target.closest(TIP_SEL);
    if (!el) { if (tipFor) hideTip(); return; }
    if (el === tipFor) return;
    showTip(el);
  });
  document.addEventListener('scroll', hideTip, true);
  document.addEventListener('mousedown', hideTip, true);

  let ST = null;
  async function loadStatus() {
    try { const r = await fetch('/api/status'); if (r.ok) ST = await r.json(); } catch (e) {}
    return ST;
  }

  // ---- v2 の画面（総覧・制作リスト・使用量・アカウント・管理画面）に組み立てる ------------
  // <aside class="side"> を左のナビに置き換え、<main> の上に上の帯を足す。管理画面の項目（nav.tabs）は「管理画面」の下に入れる
  async function mount({active, title} = {}) {
    const aside = document.querySelector('aside.side');
    const sub = aside && aside.querySelector('nav.tabs');
    const phone = matchMedia('(max-width:899px)').matches;
    if (sub && phone) { sub.classList.add('tabs-strip'); document.querySelector('main').prepend(sub); }   // スマホ：管理画面の項目は本文の上に横並び（下のタブには入りきらない）
    else if (sub) { const park = document.createElement('div'); park.hidden = true; park.appendChild(sub); document.body.appendChild(park); }   // 管理者と分かるまで画面の中に置いておく（管理画面がボタンを探せるように）
    const nav = document.createElement('nav');
    if (aside) aside.replaceWith(nav);
    document.body.classList.toggle('rail', rail());
    const top = document.createElement('header');
    top.className = 'topbar';
    const item = NAV.find((x) => x.k === active);
    top.innerHTML = `<a class="tb-brand" href="/"><span class="mark"><i class="ic ic-clapperboard"></i></span>Motto Studio</a><span class="tb-title">${esc(title || (item ? t(item.l) : ''))}</span><span class="spacer"></span>
      <button type="button" class="tb-search" id="tb-search"></button>
      <span id="tb-mode" style="display:none"></span><span id="tb-factory" style="display:none"></span>
      <button type="button" id="tb-res" style="display:none"></button>
      <button type="button" id="tb-user" style="display:none"></button><button type="button" id="tb-theme" class="tb-btn"></button>`;
    document.body.insertBefore(top, document.querySelector('main'));
    themeButton(top.querySelector('#tb-theme'));
    bindSearch(top.querySelector('#tb-search'));
    let navKey = null;
    const draw = (st) => {
      const me = st ? st.me : null, auth = st ? st.auth : true;
      const nk = JSON.stringify([me && me.id, me && me.admin, auth, st && st.feedback_open]);
      if (nk !== navKey) { navKey = nk; renderNav(nav, {active, me, auth, sub: phone ? null : sub, status: st}); }   // 人・管理者・報告の数が変わったときだけ描き直す
      renderQuota(nav.querySelector('#sd-quota'), st && st.quota);
      if (!st) return;
      modeBadge(top.querySelector('#tb-mode'), st);
      factoryBadge(top.querySelector('#tb-factory'), st.factory);
      resourceBadge(top.querySelector('#tb-res'), st.resources, null, !st.auth || (me && me.admin));
      userButton(top.querySelector('#tb-user'), me);
    };
    draw(null);
    draw(await loadStatus());
    setInterval(async () => { if (!document.hidden) draw(await loadStatus()); }, 15000);
    return ST;
  }

  window.V2Shell = {NAV, FOOT, SIDE_KEYS, renderNav, renderQuota, modeBadge, factoryBadge, resourceBadge, userButton, themeButton, bindSearch, openSearch, loadStatus, mount, menu};
})();
