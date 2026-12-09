// Film Studio：素材・シーン・動画・音を 1 枚のキャンバスと Timeline で組み立てる画面。
// キャンバスの部品は React Flow（@xyflow/react、MIT）。React・htm も MIT（static/vendor/LICENSES.md）。ビルドはしない（htm で書く）。
// 中身のデータ・保存・生成は Motto Studio 本体と共通（S・api・post・runVideo などは index.html の関数を使う。UI とコマンドは同じ関数＝film.py）。
import React from 'react';
import { createRoot } from 'react-dom/client';
import { ReactFlow, ReactFlowProvider, Background, MiniMap, Handle, Position, NodeToolbar, useNodesState, useReactFlow, applyNodeChanges } from '@xyflow/react';
import htm from 'htm';

const html = htm.bind(React.createElement);
const { useState, useEffect, useMemo, useRef, useCallback, createContext, useContext } = React;
const Ctx = createContext(null);
const KIND_JA = {character: '人物', location: '舞台', prop: '小道具', style: 'スタイル', scene: 'シーン', storyboard: '絵コンテ', video: '動画',
  text: 'テキスト', image: '画像', audio: '音', whiteboard: '手描き', shot3d: '3D の配置', refvideo: '参考動画'};
const ASSET_KIND = {character: 'characters', location: 'locations', prop: 'props'};
const W = {style: 340, character: 340, location: 340, prop: 340, scene: 340, storyboard: 340, video: 340, text: 300, image: 300, audio: 300, whiteboard: 300, shot3d: 300, refvideo: 300};
const DIR_JA = {   // 演出のプリセットの日本語（中身の英語は film.py）
  body: ['カメラ', {'': '指定なし', arri_alexa: 'ARRI Alexa 35', arri_lf: 'ARRI Alexa LF', red_v: 'RED V-Raptor', sony_venice: 'Sony Venice 2', imax: 'IMAX 70mm', film16: '16mm フィルム', vhs: '90 年代の VHS', phone: 'スマホ'}],
  lens: ['レンズ', {'': '指定なし', spherical: '標準（球面）', anamorphic: 'アナモルフィック', vintage: 'オールドレンズ', macro: 'マクロ', fisheye: '魚眼'}],
  focal: ['焦点距離', null], aperture: ['絞り', null],
  move: ['カメラの動き', {'': '指定なし', static: '固定', push_in: 'ゆっくり寄る', pull_out: 'ゆっくり引く', pan_left: '左へパン', pan_right: '右へパン', tilt_up: '上へティルト', tilt_down: '下へティルト',
    truck_left: '左へ横移動', truck_right: '右へ横移動', dolly_in: 'ドリーイン', orbit_180: '180 度回り込み', orbit_360: '360 度回り込み', crane_up: 'クレーンで上がる', handheld: '手持ち',
    tracking: '後ろから追う', hitchcock: 'ヒッチコックズーム', crash_zoom: 'クラッシュズーム', fpv: 'FPV ドローン'}],
  rhythm: ['リズム', {'': '指定なし', slow: 'ゆったり', steady: '一定', quick: '速いカット', build: 'だんだん速く'}],
  light: ['照明', {'': '指定なし', golden: '夕方の金色の光', blue_hour: '日没後の青い光', low_key: '暗めで陰影が強い', high_key: '明るく柔らかい', neon: 'ネオン', window: '窓の光', rim: '逆光の縁取り', candle: 'ろうそく', overcast: '曇りの日', moon: '月明かり'}],
  color: ['色', {'': '指定なし', teal_orange: 'ティール＆オレンジ', bleach: '銀残し', kodak: 'コダック調', fuji: 'フジ調', mono: '白黒', pastel: 'パステル', noir: 'ノワール', vivid: '鮮やか'}],
  vstyle: ['画風', {'': '指定なし', thriller: 'サスペンス', romance: '恋愛ドラマ', documentary: 'ドキュメンタリー', wes: '左右対称のパステル', noir: 'フィルムノワール', anime: 'アニメ', pixar: '3D アニメ映画'}],
};

const g = () => window;
const S = () => g().S;                                                // index.html の関数（S・api・post・toast・fileUrl・openModal …）
// 動画のモデルはサーバーが返す一覧（S.data.video_models か S.data.models：[{key, name|name_ja, per_sec}]）だけを使う。モデルの key は画面に書かない（index.html の videoModels と同じ）
const videoModels = () => { const d = S().data || {}; return d.video_models || d.models || []; };
const modelOf = (key) => videoModels().find(m => m.key === key) || null;
const routeOf = (c) => (c && c.route) || ((S().data || {}).project?.settings || {}).video_model || (videoModels()[0] || {}).key || '';
const modelName = (key) => { const m = modelOf(key) || {}; return m.name || m.name_ja || key || '—'; };
const imgOff = () => { const ig = (S().data || {}).image_gen; return ig && !ig.ok ? (ig.why || '画像の自動生成は止まっています') : ''; };   // 画像を自動で作れないときの理由
const proj = () => S().data.project;
const canvasOf = (p) => p.canvas || {nodes: [], edges: [], timeline: {video: [], audio: []}};
const cutById = (p, id) => (p.cuts || []).find(c => c.id === id);
const assetById = (p, kind, id) => (p.assets[kind] || []).find(a => a.id === id);
const anyAsset = (p, ref) => { const id = String(ref || '').replace(/^@/, '').split(':')[0]; for (const k of ['characters', 'locations', 'props']) { const a = (p.assets[k] || []).find(x => x.id === id); if (a) return [k, a]; } return null; };
const primaryImg = (a) => a && a.images && a.images.length ? a.images[Math.min(a.primary || 0, a.images.length - 1)] : null;
const op = (body, quiet) => g().post(`/api/project/${S().slug}/canvas`, body, false).then((d) => { g().render(); return d; }).catch((e) => { if (!quiet) throw e; });
const fileUrl = (p, w) => g().fileUrl(p, w);
const selV = (vs, sel) => (vs && vs.length ? vs[(sel === null || sel === undefined) ? vs.length - 1 : Math.min(sel, vs.length - 1)] : null);

// ---------------------------------------------------------------------- 札の中身
function Head({kind, title, right, sub}) {
  return html`<div class="fs-head"><span class=${'fs-kind k-' + kind}>${KIND_JA[kind]}</span><strong class="fs-title" title=${title}>${title}</strong>${sub ? html`<span class="fs-sub">${sub}</span>` : null}<span class="fs-sp"></span>${right}</div>`;
}
const running = (d) => !!d && d.status === 'running' && Date.now() / 1000 - (d.started_at || 0) < 20 * 60;   // 20 分を過ぎた「作っています」は止まったものとみなす（film.py の is_running と同じ）
function Prog({prog, label}) {   // 進捗バー＋残り時間の目安
  return prog ? html`<div class="fs-prog nodrag" dangerouslySetInnerHTML=${{__html: g().progressBar(prog, label || '')}}></div>` : null;
}
function Busy({data}) {
  if (!running(data)) return data && data.status === 'failed' ? html`<div class="fs-err"><i class="ic ic-triangle-alert"></i>${data.error || '失敗しました'}</div>` : null;
  return html`<${Prog} prog=${{started_at: data.started_at, stage: 'in_progress', expected: data.expected || 60}} />`;
}
function Ports() {
  return html`<${Handle} type="target" position=${Position.Top} /><${Handle} type="source" position=${Position.Bottom} />`;
}

function whereOf(p, c) {   // どの話（章）のどのビートか
  const ep = (p.episodes || []).find(e => e.id === c.episode);
  return [ep ? g().epName(ep.label || ep.n, p) : '', `ビート ${c.label || c.n}`].filter(Boolean).join(' · ');   // 「シーン 2 · ビート 3」
}
const sceneNo = (c) => { const [a, b] = String(c.label || c.n).split('-'); return a.padStart(2, '0') + (b ? '-' + b : ''); };   // 札の見出しの番号（表示の番号。足しても他は変わらない）
const bref = (c) => c.label && String(c.label) !== String(c.n) ? `ビート ${c.label}（番号 ${c.n}）` : `ビート ${c.n}`;   // アシストに渡す呼び名：表示の番号と、コマンドで使う並び順の番号
function Where({p, c}) { return html`<div class="fs-where" title=${c.scene_title || ''}>${whereOf(p, c)}</div>`; }

function toAsset(nid) {   // 画像の札 → 素材・外見の画像
  const p = proj(), KJ = {characters: '人物', locations: '舞台', props: '小道具'}, rows = [];
  for (const k of Object.keys(KJ)) for (const a of p.assets[k] || []) { rows.push([a.id, `${KJ[k]}：${a.name_ja || a.id}`]); for (const lk of a.looks || []) rows.push([lk.id, `${KJ[k]}：${a.name_ja || a.id} の外見「${lk.name_ja || lk.id}」`]); }
  g().openModal(`<h3>どの素材の画像にしますか</h3><p class="small muted">選んだ素材（外見）の画像に足して代表にします。前の画像は消えません。</p><div class="fs-pick">${rows.map(([id, t]) => `<button data-aid="${g().esc(id)}">${g().esc(t)} <span class="muted">@${g().esc(id)}</span></button>`).join('')}</div><div class="row" style="margin-top:10px"><button id="ta-close">閉じる</button></div>`, () => {
    document.getElementById('ta-close').onclick = g().closeModal;
    document.querySelectorAll('.fs-pick [data-aid]').forEach(b => b.onclick = () => { g().closeModal(); op({op: 'to_asset', id: nid, aid: b.dataset.aid}).then(() => g().toast('素材の画像にしました')).catch(() => {}); });
  });
}

function ImgBtns({x, has}) {   // 素材・外見の画像の道具：作る（画像が無いとき）・プロンプトをコピー・取り込む
  return html`${has ? null : html`<button class="fs-mini" disabled=${x.status === 'running' || !!imgOff()} title=${imgOff()} onClick=${() => g().post(`/api/project/${S().slug}/assets/generate`, {id: x.id}, false).then(() => g().toast('画像を作り始めました')).catch(() => {})}><i class="ic ic-sparkles"></i>画像を作る</button>`}
    <button class="fs-mini" title="この素材の生成プロンプト全文をコピーする（よそのツールにそのまま貼って画像を作れる）" onClick=${() => g().copyAssetPrompt(x.id)}><i class="ic ic-copy"></i>プロンプトをコピー</button>
    <button class="fs-mini" title="よそのツールで作った画像などを、この素材の画像として取り込む（PNG・JPG・WebP）" onClick=${() => g().openUpload(x.id)}><i class="ic ic-upload"></i>画像を取り込む</button>
    <button class="fs-mini" title="ボードからインポート：他の作品の人物などの画像を、この素材の画像として取り込む（名前・説明はこのまま。生成中でも使える）" onClick=${() => g().openImportAssets(x.id)}><i class="ic ic-folder-input"></i>ボードから</button>`;
}

function AssetNode({data}) {
  const {p} = useContext(Ctx);
  const kind = ASSET_KIND[data.n.type], a = assetById(p, kind, data.n.ref);
  if (!a) return html`<div class="fs-card">（素材がありません）</div>`;
  const im = primaryImg(a);
  const desc = a.description_ja || a.personality_ja || a.description_en || '';
  return html`<div class="fs-card">
    <${Ports} />
    <${Head} kind=${data.n.type} title=${a.name_ja || a.id} sub=${'@' + a.id} right=${html`<${ChatBtn} text=${'@' + a.id} /><button class="fs-mini nodrag" title="名前・説明・外見を直す" onClick=${() => g().openAssetEditor(a.id)}><i class="ic ic-pencil"></i>直す</button>`} />
    <div class="fs-desc">${desc}</div>
    ${im ? html`<img class="fs-img" src=${fileUrl(im.path, 640)} loading="lazy" />` : a.status === 'running' ? html`<div class="fs-empty fs-empty-run">画像を作っています<${Prog} prog=${a.progress} /></div>` : html`<div class="fs-empty">画像なし</div>`}
    <div class="fs-row nodrag">
      <${ImgBtns} x=${a} has=${!!im} />
      ${(a.images || []).length > 1 ? html`<span class="fs-muted">${a.images.length} 枚</span>` : null}
    </div>
    ${(a.looks || []).length ? html`<div class="fs-looks nodrag">${a.looks.map(lk => { const li = primaryImg(lk); return html`<div class="fs-look">
      ${li ? html`<img src=${fileUrl(li.path, 160)} loading="lazy" />` : html`<span class="fs-look-empty">${lk.status === 'running' ? html`<span class="spin sm"></span>` : '画像なし'}</span>`}
      <div class="fs-look-b"><div><span class="fs-lbl">外見</span> <b>${lk.name_ja || lk.id}</b> <span class="fs-muted">@${lk.id}</span></div>${lk.status === 'running' ? html`<${Prog} prog=${lk.progress} />` : html`<div class="fs-row"><${ImgBtns} x=${lk} has=${!!li} /></div>`}</div>
    </div>`; })}</div>` : null}
    ${kind === 'characters' ? html`<div class="fs-voice nodrag"><span class="fs-lbl">声</span>${a.voice ? html`<audio controls preload="none" src=${fileUrl(a.voice.path)}></audio>` : html`<button class="fs-mini" onClick=${() => g().uploadVoice(a.id)}><i class="ic ic-upload"></i>声の見本を付ける</button>`}</div>` : null}
  </div>`;
}

function StyleNode() {
  const {p} = useContext(Ctx);
  const st = p.style || {}, samples = st.samples || [], pal = st.palette || [];
  return html`<div class="fs-card">
    <${Ports} />
    <${Head} kind="style" title=${st.art_style || 'スタイル'} right=${html`<button class="fs-mini nodrag" onClick=${() => { S().view = 'settings'; g().render(); }}><i class="ic ic-pencil"></i>直す</button>`} />
    <div class="fs-desc">${st.visual_en || 'まだ決まっていません。アシストに「スタイルを提案して」と頼むか、設定で選びます'}</div>
    ${samples.length ? html`<div class="fs-grid4">${samples.map(s => html`<img src=${fileUrl(s, 320)} loading="lazy" />`)}</div>` : html`<div class="fs-muted fs-pad">見本の画像：画像の札を選んで「スタイルの見本にする」</div>`}
    ${pal.length ? html`<div class="fs-pal">${pal.map(c => html`<span style=${{background: c}} title=${c}></span>`)}</div>` : null}
  </div>`;
}

function chipsText(p, text) {     // 本文の @id を名前のチップに
  const parts = String(text || '').split(/(@[a-z][a-z0-9_]*(?::[a-z0-9_]+)?)/g);
  return parts.map((t, i) => { if (i % 2 === 0) return t; const f = anyAsset(p, t); return f ? html`<span class="fs-chip">${f[1].name_ja || f[1].id}</span>` : t; });
}

// ---------------------------------------------------------------------- 生成の欄（参照の列・画風／カメラ／色／照明の選択・本文・モデルと枚数と生成）
const LIGHT_JA = {...DIR_JA.light[1], soft_cross: '両側からの柔らかい光', contre_jour: '逆光（光源が奥）', overhead: '真上からの光', practicals: '画面の中の照明だけ', silhouette: 'シルエット', rembrandt: 'レンブラント光', hard_split: '顔の半分だけ光', blinds: 'ブラインド越しの光'};
const LENS_FX = [['', 'レンズ効果なし', {focal: '', lens: ''}], ['14', '14mm 超広角', {focal: '14'}], ['24', '24mm 広角', {focal: '24'}], ['35', '35mm やや広角', {focal: '35'}], ['50', '50mm 標準', {focal: '50'}],
  ['85', '85mm ポートレート', {focal: '85'}], ['135', '135mm 望遠', {focal: '135'}], ['200', '200mm 超望遠', {focal: '200'}], ['ana', 'アナモルフィック', {lens: 'anamorphic'}], ['sph', '球面レンズ', {lens: 'spherical'}],
  ['fish', '魚眼', {lens: 'fisheye'}], ['tilt', 'ティルトシフト', {lens: 'tiltshift'}]];
const COLOR_SW = {teal_orange: 'linear-gradient(90deg,#1f6f78,#e08a3c)', bleach: 'linear-gradient(90deg,#3a3a3a,#bdbdbd)', kodak: 'linear-gradient(90deg,#c9772f,#f3d18a)', fuji: 'linear-gradient(90deg,#2f5d50,#cfe3c8)',
  mono: 'linear-gradient(90deg,#000,#fff)', pastel: 'linear-gradient(90deg,#f6c5d5,#c5dff6)', noir: 'linear-gradient(90deg,#000,#444)', vivid: 'linear-gradient(90deg,#e3342f,#3490dc,#38c172)'};
const LIGHT_SW = {golden: 'radial-gradient(circle at 80% 30%,#ffd27a,#6b3a12 75%)', blue_hour: 'linear-gradient(#1b2a4a,#4a6fa5)', low_key: 'radial-gradient(circle at 30% 40%,#8a8a8a,#000 60%)',
  high_key: 'radial-gradient(circle at 50% 40%,#fff,#bdbdbd)', neon: 'linear-gradient(90deg,#ff2bd6,#3b0a45 50%,#20e3ff)', window: 'linear-gradient(90deg,#fff 0 18%,#9a9a9a 55%,#2a2a2a)',
  rim: 'radial-gradient(circle at 50% 55%,#000 32%,#fff 36%,#151515 60%)', candle: 'radial-gradient(circle at 50% 72%,#ffb347,#2a1505 68%)', overcast: 'linear-gradient(#c9cdd1,#80868c)',
  moon: 'radial-gradient(circle at 72% 25%,#d6e4ff 0 10%,#22324f 25%,#070c18 70%)', soft_cross: 'linear-gradient(90deg,#f5f5f5,#4a4a4a 50%,#f5f5f5)', contre_jour: 'radial-gradient(circle at 50% 50%,#fff 18%,#d9d9d9 26%,#1a1a1a 70%)',
  overhead: 'linear-gradient(#fff,#3a3a3a 70%)', practicals: 'radial-gradient(circle at 25% 50%,#ffd27a 0 8%,transparent 28%),radial-gradient(circle at 75% 40%,#ffd27a 0 8%,#1b1408 40%)',
  silhouette: 'radial-gradient(ellipse 18% 40% at 50% 70%,#000 98%,transparent),linear-gradient(#f3a96b,#fde3b6)', rembrandt: 'radial-gradient(circle at 35% 35%,#e8c9a0,#2b1d12 65%)',
  hard_split: 'linear-gradient(90deg,#e0e0e0 50%,#111 50%)', blinds: 'repeating-linear-gradient(170deg,#ead9b0 0 6px,#2a2014 6px 12px)'};
const STYLE_SW = {thriller: 'linear-gradient(135deg,#1d2a36,#5a6a78)', romance: 'linear-gradient(135deg,#f6c1c8,#ffe9d6)', documentary: 'linear-gradient(135deg,#6f6c5f,#c8c2b0)',
  wes: 'linear-gradient(90deg,#f4c7c3 0 33%,#f9e4b7 33% 66%,#c6e2e9 66%)', noir: 'repeating-linear-gradient(160deg,#000 0 8px,#9a9a9a 8px 11px)', anime: 'linear-gradient(135deg,#7ec8ff,#ffd1f0)', pixar: 'linear-gradient(135deg,#ffb703,#219ebc)'};
const MOVE_GLYPH = {static: '■', push_in: '→●←', pull_out: '←●→', pan_left: '⟲', pan_right: '⟳', tilt_up: '↑', tilt_down: '↓', truck_left: '⇐', truck_right: '⇒', dolly_in: '⇒●', orbit_180: '◠', orbit_360: '◯',
  crane_up: '⇡⇡', handheld: '〰', tracking: '⇢⇢', hitchcock: '⇔', crash_zoom: '⊕', fpv: 'FPV'};
const PICKERS = {
  vstyle: {ja: '画風', icon: 'ic-sparkles', items: DIR_JA.vstyle[1]},
  camera: {ja: 'カメラ', icon: 'ic-clapperboard'},
  color: {ja: '色', icon: 'ic-layers-2', items: DIR_JA.color[1]},
  light: {ja: '照明', icon: 'ic-lightbulb', items: LIGHT_JA},
  move: {ja: 'カメラの動き', icon: 'ic-arrow-right', items: DIR_JA.move[1], video: true},
};
function curLabel(key, dir) {
  if (key === 'camera') { const fx = LENS_FX.find(([, , p]) => (p.focal && p.focal === dir.focal) || (p.lens && p.lens === dir.lens)); const parts = [dir.body && DIR_JA.body[1][dir.body], fx && fx[1], dir.aperture && 'f/' + dir.aperture].filter(Boolean); return parts.join('・'); }
  return dir[key] ? (PICKERS[key].items || {})[dir[key]] || dir[key] : '';
}
function Picker({k, dir, onPick, onClose}) {      // カード並びの選択（レンズ効果・照明・色をカードで選ぶ）
  const pk = PICKERS[k], [tab, setTab] = useState('fx');
  const Card = ({on, label, sw, glyph, onClick}) => html`<button class=${'fs-pcard' + (on ? ' on' : '')} onClick=${onClick}><span class="fs-psw" style=${sw ? {background: sw} : null}>${sw ? null : glyph ? html`<b class="fs-glyph">${glyph}</b>` : html`<i class=${'ic ' + pk.icon + ' solo'}></i>`}</span><span>${label}</span></button>`;
  const swOf = (v) => !v ? null : k === 'color' ? COLOR_SW[v] : k === 'light' ? LIGHT_SW[v] : k === 'vstyle' ? STYLE_SW[v] : null;
  return html`<div class="fs-picker nodrag nowheel">
    <div class="fs-row" style=${{justifyContent: 'space-between'}}><strong>${pk.ja}</strong>${k === 'camera' ? html`<div class="fs-seg"><button class=${tab === 'fx' ? 'on' : ''} onClick=${() => setTab('fx')}>レンズ効果</button><button class=${tab === 'adv' ? 'on' : ''} onClick=${() => setTab('adv')}>詳細</button></div>` : null}<button class="fs-mini" onClick=${onClose}><i class="ic ic-x solo"></i></button></div>
    ${k !== 'camera' ? html`<div class="fs-pgrid">${Object.entries(pk.items).map(([v, ja]) => html`<${Card} on=${(dir[k] || '') === v} label=${v ? ja : 'なし'} sw=${swOf(v)} glyph=${k === 'move' ? MOVE_GLYPH[v] : null} onClick=${() => onPick({[k]: v})} />`)}</div>`
      : tab === 'fx' ? html`<div class="fs-pgrid">${LENS_FX.map(([id, ja, p]) => html`<${Card} on=${id ? ((p.focal && p.focal === dir.focal) || (p.lens && p.lens === dir.lens)) : !dir.focal && !dir.lens} label=${ja} glyph=${p.focal ? p.focal + 'mm' : id === 'ana' ? '2.39:1' : id === 'fish' ? '◉' : id === 'tilt' ? '⫽' : id === 'sph' ? '○' : null} onClick=${() => onPick(p)} />`)}</div>`
      : html`<div class="fs-adv">${['body', 'lens', 'focal', 'aperture'].map(kk => html`<label><span>${DIR_JA[kk][0]}</span><select value=${dir[kk] || ''} onChange=${(e) => onPick({[kk]: e.target.value})}>
          ${(DIR_JA[kk][1] ? Object.entries(DIR_JA[kk][1]) : (kk === 'focal' ? ['', '14', '24', '35', '50', '85', '135', '200'] : ['', '1.4', '2.0', '2.8', '4', '5.6', '8', '11']).map(v => [v, v ? (kk === 'focal' ? v + 'mm' : 'f/' + v) : '指定なし'])).map(([v, t]) => html`<option value=${v}>${t}</option>`)}</select></label>`)}
          <div class="fs-muted">カメラ本体・レンズの指定は効きが弱めです。動き・照明・色・画風はよく効きます。</div></div>`}
  </div>`;
}
function GenPanel({kind, n, c, refs, onAddRef}) {   // kind: image（自由な画像の札）／ video（シーン札）
  const {p, d} = useContext(Ctx);
  const dd = (n && n.data) || {};
  const dir = (kind === 'video' ? c.direction : dd.direction) || {};
  const [open, setOpen] = useState(null), [prompt, setPrompt] = useState(dd.prompt || ''), [cnt, setCnt] = useState(dd.count || 1), [addOpen, setAddOpen] = useState(false);
  useEffect(() => { setPrompt(dd.prompt || ''); }, [dd.prompt]);
  const pick = (patch) => (kind === 'video' ? op({op: 'direction', cut: c.id, patch}) : op({op: 'update', id: n.id, patch: {data: {direction: {...dir, ...patch}}}})).catch(e => g().toast(e.message, 'ng'));
  const chips = Object.keys(PICKERS).filter(k => kind === 'video' || !PICKERS[k].video);
  const route = c ? routeOf(c) : null, models = videoModels();
  const cost = c ? ((modelOf(route) || {}).per_sec || 0) * (c.seconds || 5) : 0;   // 単価はサーバーの一覧から（無ければ出さない）
  const gen = async () => {
    if (kind === 'image') { op({op: 'gen_image', id: n.id, prompt, count: cnt}).then(() => g().toast('画像を作り始めました')).catch(e => g().toast(e.message, 'ng')); return; }
    if (!(c.prompt_en || '').trim()) { g().askInput(`${bref(c)} の生成プロンプトを書いてください`, `生成プロンプトを書く（${bref(c)}）`); return; }
    const r = await g().runVideo({step: 'video', cuts: [c.n], force: true}); if (r) g().toast('動画の生成を順番待ちに入れました');
  };
  return html`<div class="fs-gen nodrag nowheel">
    ${open ? html`<${Picker} k=${open} dir=${dir} onPick=${pick} onClose=${() => setOpen(null)} />` : null}
    <div class="fs-refs">${refs.map(r => html`<span class="fs-ref" title=${r.label}>${r.img ? html`<img src=${fileUrl(r.img, 160)} />` : html`<i class="ic ic-image solo"></i>`}<em>${r.label}</em></span>`)}
      <span class="fs-ref add" title="参照をつなぐ" onClick=${() => setAddOpen(!addOpen)}><i class="ic ic-plus solo"></i></span>
      ${addOpen ? html`<div class="fs-addref">${onAddRef.list.map(x => html`<button onClick=${() => { setAddOpen(false); onAddRef.pick(x.id); }}>${x.label}</button>`)}${onAddRef.list.length ? null : html`<span class="fs-muted">つなげる札がありません</span>`}</div>` : null}</div>
    <div class="fs-chips">${chips.map(k => html`<button class=${'fs-pchip' + (curLabel(k, dir) ? ' set' : '') + (open === k ? ' open' : '')} onClick=${() => setOpen(open === k ? null : k)}><i class=${'ic ' + PICKERS[k].icon}></i>${curLabel(k, dir) || PICKERS[k].ja}</button>`)}</div>
    ${kind === 'image' ? html`<textarea class="fs-ta sm" value=${prompt} placeholder="作りたい画像（@id で人物・舞台）" onChange=${(e) => setPrompt(e.target.value)} onBlur=${() => prompt !== (dd.prompt || '') && op({op: 'update', id: n.id, patch: {data: {prompt}}}, true)}></textarea>`
      : html`<div class="fs-gp-body">${chipsText(p, (c.prompt_ja && c.prompt_ja !== '…') ? c.prompt_ja : (c.prompt_en && c.prompt_en !== '…' ? '（英語の生成プロンプトあり）' : 'まだ生成プロンプトがありません。アシストに「書いて」と頼むか「直す」で書きます'))}</div>`}
    <div class="fs-gen-foot">
      ${kind === 'image' ? html`${imgOff() ? html`<span class="fs-muted">画像の自動生成は止まっています</span>` : (d.key || {}).mode === 'mock' ? html`<span class="fs-muted">疑似</span>`
        : html`<select title="画像を作る機械（この作品の素材の画像にも使います）" value=${(d.image_gen || {}).model ? 'openai:' + d.image_gen.model : ''} onChange=${(e) => op({op: 'image_engine', engine: e.target.value}).catch(() => {})}>${((d.film || {}).image_engines || []).map(x => html`<option value=${x.key}>${x.ja}</option>`)}</select>`}
        <select value=${dd.aspect || p.settings.aspect_ratio || '16:9'} onChange=${(e) => op({op: 'update', id: n.id, patch: {data: {aspect: e.target.value}}})}>${['16:9', '9:16', '1:1'].map(x => html`<option value=${x}>${x}</option>`)}</select>
        <select value=${cnt} onChange=${(e) => setCnt(+e.target.value)}>${[1, 2, 3, 4].map(x => html`<option value=${x}>${x} 枚</option>`)}</select>`
      : html`${models.length > 1 ? html`<select value=${route} title="動画のモデル" onChange=${(e) => g().post(`/api/project/${S().slug}/route`, {n: c.n, route: e.target.value}, false).then(() => g().render()).catch(err => g().toast(err.message, 'ng'))}>${models.map(m => html`<option value=${m.key}>${m.name || m.key}</option>`)}</select>` : html`<span class="fs-muted">${modelName(route)}</span>`}
        <span class="fs-muted">${c.seconds} 秒</span>
        <select value=${c.res || '480p'} onChange=${(e) => op({op: 'res', cut: c.id, res: e.target.value})}><option value="480p">下書き 480p</option><option value="720p">本番 720p</option></select>`}
      <span class="fs-sp"></span>
      ${kind === 'video' && cost ? html`<span class="fs-muted">${'約 $' + cost.toFixed(2)}</span>` : null}
      <button class="primary" disabled=${kind === 'image' && (running(dd) || !!imgOff())} title=${kind === 'image' ? imgOff() : ''} onClick=${gen}><i class=${'ic ' + (kind === 'image' ? 'ic-sparkles' : 'ic-play')}></i>${kind === 'image' ? '生成' : '動画を生成'}</button>
    </div>
  </div>`;
}

function SceneNode({data, selected}) {
  const {p} = useContext(Ctx);
  const c = cutById(p, data.n.ref);
  if (!c) return html`<div class="fs-card">（ビートがありません）</div>`;
  const idx = (p.cuts || []).indexOf(c) + 1, loc = anyAsset(p, c.location);
  const body = (c.prompt_ja && c.prompt_ja !== '…') ? c.prompt_ja : (c.action_ja || '');
  const dir = c.direction || {}, dirs = Object.keys(PICKERS).map(k => curLabel(k, dir)).filter(Boolean);
  const route = routeOf(c), busy = (c.video.pending || []).length;
  const refs = [c.location, ...(c.characters || []), ...(c.props || [])].map(r => anyAsset(p, r)).filter(Boolean).map(([, a]) => ({label: a.name_ja || a.id, img: (primaryImg(a) || {}).path}))
    .concat((c.film_refs || []).map(r => ({label: '配置', img: r.path})));
  const free = canvasOf(p).nodes.filter(m => ['image', 'shot3d', 'whiteboard'].includes(m.type)).map(m => ({id: m.id, label: (m.title || KIND_JA[m.type])}));
  return html`<div class="fs-card fs-scene">
    <${Ports} />
    <${Head} kind="scene" title=${'Scene ' + sceneNo(c)} sub=${c.seconds + ' 秒'} right=${html`<${ChatBtn} text=${`${bref(c)}（Scene ${sceneNo(c)}）`} /><button class="fs-mini nodrag" title="動画制作の画面でこのビートを開く（細かい編集）" onClick=${() => { S().prod = {ep: c.episode, n: c.n}; S().nav = (S().nav || 0) + 1; g().openProduce(c.episode); }}><i class="ic ic-pencil"></i>直す</button>`} />
    <${Where} p=${p} c=${c} />
    <div class="fs-sh">${c.scene_title || ''}${loc ? html` <span class="fs-chip">${loc[1].name_ja || loc[1].id}</span>` : null}</div>
    <div class="fs-body">${chipsText(p, body) || html`<span class="fs-muted">まだ書かれていません</span>`}</div>
    ${(c.dialogue || []).length ? html`<div class="fs-dlg">${c.dialogue.map(x => { const f = anyAsset(p, x.char); return html`<div><span class="fs-chip">${f ? f[1].name_ja : x.char}</span>「${x.ja}」</div>`; })}</div>` : null}
    <div class="fs-tags">${route ? html`<span class="fs-tag sd">${modelName(route)}${c.res === '720p' ? ' 720p' : ''}</span>` : null}${dirs.map(x => html`<span class="fs-tag">${x}</span>`)}${(c.film_refs || []).length ? html`<span class="fs-tag on">配置の参照 ${c.film_refs.length}</span>` : null}${busy ? html`<span class="fs-tag run">生成中 ${busy}</span>` : null}</div>
    <div class="fs-foot nodrag"><button disabled=${!!imgOff()} title=${imgOff() || '複数コマの絵コンテを 1 枚作る'} onClick=${() => op({op: 'storyboard', cut: c.id}).then(() => g().toast('絵コンテを作り始めました')).catch(e => g().toast(e.message, 'ng'))}><i class="ic ic-layout-grid"></i>絵コンテ</button><button class="primary" title="下の欄で演出を選んでから作れます" onClick=${() => g().runVideo && (c.prompt_en || '').trim() ? g().runVideo({step: 'video', cuts: [c.n], force: true}).then(r => r && g().toast('動画の生成を順番待ちに入れました')) : g().askInput(`${bref(c)} の生成プロンプトを書いてください`, `生成プロンプトを書く（${bref(c)}）`)}><i class="ic ic-play"></i>動画を生成</button></div>
    <${NodeToolbar} position=${Position.Bottom} isVisible=${!!selected}>
      <${GenPanel} kind="video" c=${c} refs=${refs} onAddRef=${{list: free, pick: (id) => op({op: 'edge_add', from: id, to: data.n.id}).then(() => g().toast('配置の参照につなぎました'))}} />
    <//>
  </div>`;
}

function StoryboardNode({data}) {
  const dd = data.n.data || {}, v = selV(dd.versions, dd.selected);
  return html`<div class="fs-card">
    <${Ports} />
    <${Head} kind="storyboard" title="絵コンテ" sub=${(dd.versions || []).length ? 'v' + (dd.versions.length) : ''} right=${html`<${DelBtn} id=${data.n.id} />`} />
    <${Busy} data=${dd} />
    ${v ? html`<img class="fs-img" src=${fileUrl(v.path, 800)} loading="lazy" onClick=${() => window.open(fileUrl(v.path), '_blank')} />` : null}
  </div>`;
}

function VideoNode({data}) {
  const {p} = useContext(Ctx);
  const c = cutById(p, data.n.ref), ref = useRef(null);
  if (!c) return html`<div class="fs-card">（ビートがありません）</div>`;
  const vs = c.video.versions || [], sel = c.video.selected, v = selV(vs, sel), pend = c.video.pending || [];
  const k = v ? vs.indexOf(v) : null;
  const t = () => (ref.current ? ref.current.currentTime : 0);
  const pendOp = (e, o) => {                                   // 順番待ちの取り消し・生成の中止・失敗の表示を消す（Drama Studio の動画制作画面と同じ受け口）
    if (o === 'cancel' && !confirm(e.status === 'waiting' ? '順番待ちから取り消しますか？' : 'この生成を中止しますか？')) return;
    g().post(`/api/project/${S().slug}/video_pending`, {op: o, n: c.n, id: e.id}, false).then(() => { g().toast(o === 'cancel' ? '取り消しました' : '消しました'); g().render(); }).catch(() => {});   // 失敗の知らせは post が出す
  };
  return html`<div class="fs-card">
    <${Ports} />
    <${Head} kind="video" title=${'Scene ' + sceneNo(c)} sub=${v ? `v${k + 1}${v.duration ? ' · ' + v.duration.toFixed(1) + 's' : ''}` : ''} />
    <${Where} p=${p} c=${c} />
    ${pend.map(e => ['waiting', 'submitted'].includes(e.status)
      ? html`<div class="fs-busy nodrag"><span class="spin sm"></span>${e.status === 'waiting' ? '順番待ち' : '生成中'}<span class="fs-sp"></span><button class="fs-mini" title=${e.status === 'waiting' ? 'まだ送っていないので、その場で取り消します' : '生成を中止します'} onClick=${() => pendOp(e, 'cancel')}><i class="ic ic-x"></i>${e.status === 'waiting' ? '取り消す' : '中止'}</button></div><${Prog} prog=${e.progress} />`
      : ['failed', 'cancelled'].includes(e.status) ? html`<div class="fs-err nodrag"><i class="ic ic-triangle-alert"></i>${e.error || (e.status === 'cancelled' ? '中止しました' : '失敗しました')}<span class="fs-sp"></span><button class="fs-mini" title="この表示を消す" onClick=${() => pendOp(e, 'delete')}><i class="ic ic-x solo"></i></button></div>` : null)}
    ${v ? html`<video ref=${ref} class="fs-vid nodrag" src=${fileUrl(v.path)} poster=${fileUrl(v.path, 480)} controls preload="none" playsinline></video>` : null}
    ${v ? html`<div class="fs-dragtl nodrag" draggable="true" title="Timeline の映像のトラックへドラッグして並べる" onDragStart=${(e) => { e.dataTransfer.setData('text/x-motto-cut', c.id); e.dataTransfer.effectAllowed = 'copy'; }}><i class="ic ic-scissors"></i>Timeline へドラッグ</div>` : null}
    ${vs.length > 1 ? html`<div class="fs-vers nodrag">${vs.map((x, i) => html`<button class=${i === k ? 'on' : ''} onClick=${() => g().post(`/api/project/${S().slug}/select`, {n: c.n, kind: 'video', idx: i}, false).then(() => g().render())}>v${i + 1}</button>`)}</div>` : null}
    <${NodeToolbar} position=${Position.Bottom} className="fs-tb nodrag">
      <button disabled=${!v} onClick=${() => op({op: 'capture', cut: c.id, t: t(), ver: k}).then(() => g().toast('今のコマを画像の札にしました'))}><i class="ic ic-image"></i>コマを切り出す</button>
      <button onClick=${() => { S().prod = {ep: c.episode, n: c.n}; S().nav = (S().nav || 0) + 1; g().openProduce(c.episode); }}><i class="ic ic-scissors"></i>一部を直す</button>
      <button disabled=${!v} onClick=${() => op({op: 'split_audio', cut: c.id, ver: k}).then(() => g().toast('音を分けて音の札にしました')).catch(e => g().toast(e.message, 'ng'))}><i class="ic ic-music"></i>音を分ける</button>
      <button disabled title="延長は今の動画モデルの受付が未対応です"><i class="ic ic-fast-forward"></i>延長</button>
      <button disabled title="4K への拡大は未対応です（モデルが無い）"><i class="ic ic-arrow-up"></i>高画質化</button>
      <a class="btn" href=${v ? fileUrl(v.path) : '#'} download><i class="ic ic-download"></i>保存</a>
      <button disabled=${!v} onClick=${() => g().addToChat(`${bref(c)} の動画 v${k + 1}`)}><i class="ic ic-message-square"></i>会話に入れる</button>
      <button class="primary" disabled=${!v} onClick=${() => op({op: 'timeline_add', cut: c.id}).then(() => g().toast('Timeline に足しました'))}><i class="ic ic-plus"></i>Timeline に足す</button>
    <//>
  </div>`;
}

function TextNode({data}) {
  const n = data.n, [txt, setTxt] = useState((n.data || {}).text || '');
  useEffect(() => setTxt((n.data || {}).text || ''), [(n.data || {}).text]);
  return html`<div class="fs-card">
    <${Ports} />
    <${Head} kind="text" title=${n.title || 'メモ'} right=${html`<${ChatBtn} text=${`［札 ${n.id}：${n.title || KIND_JA[n.type]}］`} /><${DelBtn} id=${n.id} />`} />
    <textarea class="fs-ta nodrag nowheel" value=${txt} placeholder="あらすじ・脚本・メモ（アシストも読めます）" onChange=${(e) => setTxt(e.target.value)} onBlur=${() => txt !== ((n.data || {}).text || '') && op({op: 'update', id: n.id, patch: {data: {text: txt}}})}></textarea>
  </div>`;
}

function ChatBtn({text}) {        // 会話に入れる
  return html`<button class="fs-mini nodrag" title="この札をアシストとの会話に入れる" onClick=${() => g().addToChat(text)}><i class="ic ic-message-square"></i></button>`;
}
function DelBtn({id}) {
  return html`<button class="fs-mini nodrag" title="この札を消す" onClick=${() => confirm('この札を消します。よろしいですか？') && op({op: 'delete', id})}><i class="ic ic-trash-2"></i></button>`;
}

function ImageNode({data, selected}) {
  const {p} = useContext(Ctx);
  const n = data.n, dd = n.data || {}, v = selV(dd.versions, dd.selected), k = v ? dd.versions.indexOf(v) : null;
  const [more, setMore] = useState(false);
  const inc = canvasOf(p).edges.filter(e => e.to === n.id).map(e => canvasOf(p).nodes.find(m => m.id === e.from)).filter(Boolean);
  const refs = inc.map(m => { if (ASSET_KIND[m.type]) { const a = assetById(p, ASSET_KIND[m.type], m.ref); return {label: a ? (a.name_ja || a.id) : m.ref, img: (primaryImg(a) || {}).path}; }
    const md = m.data || {}; return {label: m.title || KIND_JA[m.type], img: m.type === 'whiteboard' ? md.path : (selV(md.versions, md.selected) || {}).path}; });
  const cand = canvasOf(p).nodes.filter(m => m.id !== n.id && (ASSET_KIND[m.type] || ['image', 'shot3d', 'whiteboard', 'storyboard'].includes(m.type)) && !inc.includes(m))
    .map(m => ({id: m.id, label: ASSET_KIND[m.type] ? ((assetById(p, ASSET_KIND[m.type], m.ref) || {}).name_ja || m.ref) : (m.title || KIND_JA[m.type])}));
  const run = (mode, text) => op({op: 'gen_image', id: n.id, prompt: text === undefined ? (dd.prompt || '') : text, count: 1, mode}).then(() => g().toast('画像を作り始めました')).catch(e => g().toast(e.message, 'ng'));
  const newFrom = (type) => op({op: 'add', type, x: (n.x || 0) + 380, y: n.y || 0, title: type === 'image' ? (n.title || '画像') + ' から' : '', data: {}}).then((r) => {
    return r.node_id ? op({op: 'edge_add', from: n.id, to: r.node_id}) : null; });
  return html`<div class="fs-card">
    <${Ports} />
    <${Head} kind="image" title=${n.title || '画像'} sub=${(dd.versions || []).length ? `v${k + 1}/${dd.versions.length}` : ''} right=${html`<${ChatBtn} text=${`［札 ${n.id}：${n.title || '画像'}］`} /><${DelBtn} id=${n.id} />`} />
    <${Busy} data=${dd} />
    ${v ? html`<img class="fs-img" src=${fileUrl(v.path, 640)} loading="lazy" />` : html`<div class="fs-empty">選ぶと下に生成の欄が出ます</div>`}
    ${(dd.versions || []).length > 1 ? html`<div class="fs-vers nodrag">${dd.versions.map((x, i) => html`<button class=${i === k ? 'on' : ''} onClick=${() => op({op: 'update', id: n.id, patch: {data: {selected: i}}})}>v${i + 1}</button>`)}</div>` : null}
    ${(dd.palette || []).length ? html`<div class="fs-pal nodrag">${dd.palette.map(c => html`<span style=${{background: c}} title=${c}></span>`)}<button class="fs-mini" onClick=${() => op({op: 'apply_palette', colors: dd.palette}).then(() => g().toast('この色をスタイルに足しました'))}>スタイルに使う</button></div>` : null}
    <${NodeToolbar} position=${Position.Top} isVisible=${!!selected} className="fs-tb nodrag">
      <button onClick=${() => newFrom('image')} title="この画像を参照にして新しい画像の札を作る"><i class="ic ic-image"></i>画像を作る</button>
      <button disabled=${!v} onClick=${() => g().askInput(`［札 ${n.id}：${n.title || '画像'}］の画像から動画を作りたいです。合うシーン札（ビート）を提案して、この画像を配置の参照につないでください`, 'この画像から動画を作る')}><i class="ic ic-play"></i>動画を作る</button>
      <button disabled=${!v || running(dd) || !!imgOff()} title=${imgOff()} onClick=${() => { const t = prompt('どう直しますか？（例：背景を夜にする、右の人の服を赤に）'); if (t) run('edit', t); }}><i class="ic ic-pencil"></i>指示で直す</button>
      <button disabled=${!v || running(dd) || !!imgOff()} title=${imgOff()} onClick=${() => run('portrait')}><i class="ic ic-user"></i>顔の質感を整える</button>
      <button disabled title="高画質化（4K）は未対応です（モデルが無い）"><i class="ic ic-arrow-up"></i>高画質化</button>
      <span class="fs-more"><button onClick=${() => setMore(!more)}><i class="ic ic-ellipsis"></i>その他</button>${more ? html`<div class="fs-menu">
        <button disabled=${!v} onClick=${() => { setMore(false); op({op: 'palette', id: n.id}); }}>色を取り出す</button>
        <button disabled=${!v || running(dd) || !!imgOff()} title=${imgOff()} onClick=${() => { setMore(false); const t = prompt('どんな照明にしますか？（例：夕方の窓の光、ろうそく）'); if (t !== null) run('relight', t); }}>照明を変える</button>
        <button disabled=${!v} onClick=${() => { setMore(false); g().askInput(`［札 ${n.id}：${n.title || '画像'}］（${v ? v.path : ''}）の画像を見て、同じ画を作れる生成プロンプト（英語）を書いて、この札の本文に入れてください`, '画像から生成プロンプトを作る'); }}>画像から生成プロンプト</button>
        <button disabled=${!v} title="この画像を、人物・舞台・小道具・外見の画像にする（代表になり、動画の参照に使われる）" onClick=${() => { setMore(false); toAsset(n.id); }}>素材・外見の画像にする</button>
        <button disabled=${!v} onClick=${() => { setMore(false); op({op: 'style_samples', ids: [...new Set([...(proj().style?.samples_nodes || []), n.id])].slice(-4)}).then(() => g().toast('スタイルの見本にしました')); }}>スタイルの見本にする</button>
      </div>` : null}</span>
      ${v ? html`<a class="btn" href=${fileUrl(v.path)} download title="保存"><i class="ic ic-download solo"></i></a>` : null}
    <//>
    <${NodeToolbar} position=${Position.Bottom} isVisible=${!!selected}>
      <${GenPanel} kind="image" n=${n} refs=${refs} onAddRef=${{list: cand, pick: (id) => op({op: 'edge_add', from: id, to: n.id})}} />
    <//>
  </div>`;
}

function AudioNode({data}) {
  const {p} = useContext(Ctx);
  const n = data.n, dd = n.data || {};
  const [who, setWho] = useState('');
  return html`<div class="fs-card">
    <${Ports} />
    <${Head} kind="audio" title=${n.title || '音'} sub=${dd.seconds ? dd.seconds.toFixed(1) + ' 秒' : ''} right=${html`<${ChatBtn} text=${`［札 ${n.id}：${n.title || KIND_JA[n.type]}］`} /><${DelBtn} id=${n.id} />`} />
    ${dd.path ? html`<audio class="nodrag" controls preload="none" src=${fileUrl(dd.path)}></audio>` : null}
    <div class="fs-dragtl nodrag" draggable="true" title="Timeline の音のトラックへドラッグ" onDragStart=${(e) => { e.dataTransfer.setData('text/x-motto-audio', n.id); e.dataTransfer.effectAllowed = 'copy'; }}><i class="ic ic-music"></i>Timeline へドラッグ</div>
    <div class="fs-row nodrag"><select value=${who} onChange=${(e) => setWho(e.target.value)}><option value="">人物を選ぶ</option>${(p.assets.characters || []).map(a => html`<option value=${a.id}>${a.name_ja || a.id}</option>`)}</select>
      <button disabled=${!who} title="この音の最初の 30 秒までを、その人物の声の見本にします" onClick=${() => op({op: 'voice', id: n.id, aid: who}).then(() => g().toast('声の見本にしました')).catch(e => g().toast(e.message, 'ng'))}>声の見本にする</button>
      <button onClick=${() => op({op: 'timeline_add', node: n.id}).then(() => g().toast('Timeline の音に足しました'))}>Timeline に足す</button></div>
  </div>`;
}

function SketchNode({data}) {      // 手描き・3D の配置（画を参照としてシーン札や画像の札につなぐ）
  const n = data.n, dd = n.data || {};
  const img = n.type === 'whiteboard' ? dd.path : (selV(dd.versions, dd.selected) || {}).path;
  return html`<div class="fs-card">
    <${Ports} />
    <${Head} kind=${n.type} title=${n.title || KIND_JA[n.type]} right=${html`<${ChatBtn} text=${`［札 ${n.id}：${n.title || KIND_JA[n.type]}］`} /><${DelBtn} id=${n.id} />`} />
    ${img ? html`<img class="fs-img" src=${fileUrl(img, 640)} loading="lazy" />` : html`<div class="fs-empty">${n.type === 'whiteboard' ? 'まだ描いていません' : 'まだ配置していません'}</div>`}
    <div class="fs-row nodrag"><button class="primary" onClick=${() => n.type === 'whiteboard' ? openWhiteboard(n) : openBuilder(n)}><i class="ic ic-pencil"></i>${n.type === 'whiteboard' ? '描く' : '3D Builder を開く'}</button><span class="fs-muted">シーン札につなぐと動画の参照になります</span></div>
  </div>`;
}

function RefVideoNode({data}) {
  const n = data.n, dd = n.data || {};
  return html`<div class="fs-card">
    <${Ports} />
    <${Head} kind="refvideo" title=${n.title || '参考動画'} right=${html`<${ChatBtn} text=${`［札 ${n.id}：${n.title || KIND_JA[n.type]}］`} /><${DelBtn} id=${n.id} />`} />
    ${dd.path ? html`<video class="fs-vid nodrag" src=${fileUrl(dd.path)} controls preload="metadata" playsinline></video>` : null}
    <div class="fs-row nodrag"><button onClick=${() => g().askInput(`キャンバスの参考動画「${n.title || ''}」（${dd.path}）をショットごとに分析して、構図・カメラの動き・テンポ・見た目の決めごとを表にしてください。この作品に生かす点も添えてください`, '参考動画を分析してもらう')}><i class="ic ic-sparkles"></i>分析してもらう</button></div>
  </div>`;
}

const FREE_TYPES = ['text', 'image', 'audio', 'whiteboard', 'shot3d', 'refvideo'];
const NODE_TYPES = {character: AssetNode, location: AssetNode, prop: AssetNode, style: StyleNode, scene: SceneNode, storyboard: StoryboardNode, video: VideoNode,
  text: TextNode, image: ImageNode, audio: AudioNode, whiteboard: SketchNode, shot3d: SketchNode, refvideo: RefVideoNode};

// ---------------------------------------------------------------------- 線（中身から決まる線＋自由につないだ線）
function edgesOf(p) {
  const cv = canvasOf(p), byRef = {};
  cv.nodes.forEach(n => { if (n.ref) byRef[n.type + ':' + n.ref] = n.id; });
  const out = [], add = (a, b, cls) => a && b && out.push({id: `auto:${a}:${b}`, source: a, target: b, className: cls, selectable: false, deletable: false});
  for (const c of p.cuts || []) {
    const sid = byRef['scene:' + c.id];
    const refs = [c.location, ...(c.characters || []), ...(c.props || [])].filter(Boolean);
    for (const r of refs) { const f = anyAsset(p, r); if (f) add(byRef[{characters: 'character', locations: 'location', props: 'prop'}[f[0]] + ':' + f[1].id], sid, 'auto'); }
    add(byRef['style:style'], sid, 'auto faint');
    add(sid, byRef['storyboard:' + c.id], 'auto');
    add(sid, byRef['video:' + c.id], 'auto');
  }
  for (const e of cv.edges) out.push({id: e.id, source: e.from, target: e.to, className: 'manual'});
  return out;
}

// ---------------------------------------------------------------------- キャンバス
function Canvas() {
  const {p} = useContext(Ctx);
  const rf = useReactFlow();
  const cv = canvasOf(p);
  const [nodes, setNodes] = useNodesState([]);
  const dragging = useRef(false);
  const [mini, setMini] = useState(true);
  const [snap, setSnap] = useState(true), [lineage, setLineage] = useState(true), [mats, setMats] = useState(false), [keys, setKeys] = useState(false);
  useEffect(() => {                                 // ショートカット（Shift+1 全体、Shift+2 選んだ札へ）
    const h = (e) => { if ((e.target instanceof Element) && e.target.closest('input,textarea,select,[contenteditable]')) return;
      if (e.shiftKey && e.code === 'Digit1') { e.preventDefault(); rf.fitView({padding: 0.1, duration: 300}); }
      if (e.shiftKey && e.code === 'Digit2') { e.preventDefault(); const sel = rf.getNodes().filter(n => n.selected); if (sel.length) rf.fitView({nodes: sel, padding: 0.3, duration: 300, maxZoom: 1.2}); } };
    window.addEventListener('keydown', h); return () => window.removeEventListener('keydown', h); }, []);
  useEffect(() => {                                 // 作品の札 → React Flow の札（大きさ・選択・ドラッグ中の位置は手元を残す）
    setNodes(prev => {
      const old = Object.fromEntries(prev.map(n => [n.id, n]));
      return cv.nodes.filter(n => n.x !== null && n.x !== undefined).map(n => {
        const o = old[n.id];
        return {id: n.id, type: n.type, data: {n}, position: (dragging.current && o) ? o.position : {x: n.x, y: n.y}, deletable: FREE_TYPES.includes(n.type) || n.type === 'storyboard',
          style: {width: W[n.type] || 300}, selected: o ? o.selected : false, measured: o ? o.measured : undefined};
      });
    });
  }, [cv.nodes]);
  useEffect(() => {                                 // 札の実寸をサーバーに覚えさせる
    const t = setTimeout(() => {
      const ac = S().data.access || {}; if (dragging.current || ac.peek || ac.can_edit === false) return;
      const known = cv.sizes || {}, diff = {};
      nodes.forEach(n => { if (!n.measured || !n.measured.width) return; const w = Math.round(n.measured.width), h = Math.round(n.measured.height), k = known[n.id];
        if (!k || Math.abs(k[0] - w) > 16 || Math.abs(k[1] - h) > 16) diff[n.id] = [w, h]; });
      if (Object.keys(diff).length) g().post(`/api/project/${S().slug}/canvas`, {op: 'sizes', sizes: {...known, ...diff}}, false).catch(() => {});
    }, 2500);
    return () => clearTimeout(t);
  }, [nodes, cv.sizes]);
  const selIds = nodes.filter(n => n.selected).map(n => n.id).join(',');
  const [selEdges, setSelEdges] = useState(() => new Set());
  const onEdgesChange = useCallback((ch) => setSelEdges(prev => { const nx = new Set(prev); ch.forEach(c => { if (c.type === 'select') { if (c.selected) nx.add(c.id); else nx.delete(c.id); } }); return nx; }), []);
  const edges0 = useMemo(() => { const es = edgesOf(p); if (!lineage || !selIds) return es;   // 由来の表示：選んだ札につながる線（上流・下流）を目立たせる
    const sel = new Set(selIds.split(',')), up = new Set(sel), down = new Set(sel);
    for (let i = 0; i < 6; i++) es.forEach(e => { if (up.has(e.target)) up.add(e.source); if (down.has(e.source)) down.add(e.target); });
    return es.map(e => ((up.has(e.target) && up.has(e.source)) || (down.has(e.source) && down.has(e.target))) ? {...e, className: (e.className || '') + ' lin', animated: true} : {...e, className: (e.className || '') + ' dim'}); }, [p.cuts, cv.nodes, cv.edges, selIds, lineage]);
  const edges = useMemo(() => edges0.map(e => selEdges.has(e.id) ? {...e, selected: true} : e), [edges0, selEdges]);   // 手で引いた線は選んで Delete で外せる
  const onNodesChange = useCallback((ch) => setNodes(nds => applyNodeChanges(ch, nds)), []);
  // 元に戻す／やり直し（Ctrl+Z／Ctrl+Shift+Z。動かす・つなぐ・線を消す・札を足す・札を消す）
  const hist = useRef({undo: [], redo: []}), dragFrom = useRef([]);
  const record = (e) => { const h = hist.current; h.undo.push(e); if (h.undo.length > 60) h.undo.shift(); h.redo = []; };
  const edgeId = (from, to) => (canvasOf(proj()).edges.find(x => x.from === from && x.to === to) || {}).id;
  const apply = async (e, dir) => {                 // dir: 'undo'｜'redo'
    const u = dir === 'undo';
    if (e.t === 'move') await op({op: 'move', moves: u ? e.before : e.after}, true);
    if (e.t === 'edge_add') { if (u) { const id = edgeId(e.from, e.to); if (id) await op({op: 'edge_del', id}, true); } else await op({op: 'edge_add', from: e.from, to: e.to}, true); }
    if (e.t === 'edge_del') for (const x of e.edges) { if (u) await op({op: 'edge_add', from: x.from, to: x.to}, true); else { const id = edgeId(x.from, x.to); if (id) await op({op: 'edge_del', id}, true); } }
    if (e.t === 'node_add' || e.t === 'node_del') { const del = (e.t === 'node_add') === u;
      if (del) { const cur = canvasOf(proj()); e.node = cur.nodes.find(n => n.id === e.node.id) || e.node; e.edges = cur.edges.filter(x => x.from === e.node.id || x.to === e.node.id); await op({op: 'delete', id: e.node.id}, true); }
      else await op({op: 'restore', node: e.node, edges: e.edges}, true); }
  };
  const undo = async () => { const e = hist.current.undo.pop(); if (!e) return g().toast('戻せる操作がありません'); await apply(e, 'undo'); hist.current.redo.push(e); };
  const redo = async () => { const e = hist.current.redo.pop(); if (!e) return; await apply(e, 'redo'); hist.current.undo.push(e); };
  useEffect(() => {
    const h = (e) => { if ((e.target instanceof Element) && e.target.closest('input,textarea,select,[contenteditable]') || !(e.ctrlKey || e.metaKey)) return;
      if (e.code === 'KeyZ' && !e.shiftKey) { e.preventDefault(); undo(); }
      else if ((e.code === 'KeyZ' && e.shiftKey) || e.code === 'KeyY') { e.preventDefault(); redo(); }
      else if (e.code === 'KeyD') { e.preventDefault(); rf.getNodes().filter(n => n.selected && FREE_TYPES.includes(n.type)).forEach(n => op({op: 'duplicate', id: n.id}).then(r => { const nn = r.project.canvas.nodes.find(m => m.id === r.node_id); if (nn) record({t: 'node_add', node: nn}); })); } };
    window.addEventListener('keydown', h); return () => window.removeEventListener('keydown', h); }, []);
  const onDragStart = (_e, _n, ns) => { dragging.current = true; dragFrom.current = (ns || []).map(n => ({id: n.id, x: Math.round(n.position.x), y: Math.round(n.position.y)})); };
  const onDragStop = (ev, node, moved) => { dragging.current = false;
    const lane = ev && ev.clientX !== undefined ? document.elementFromPoint(ev.clientX, ev.clientY)?.closest('.fs-lane') : null;
    if (lane && node) {                              // 札を Timeline のトラックへ落とした：札は元の場所に戻し、Timeline に置く
      const back = dragFrom.current; setNodes(ns => ns.map(m => { const b = back.find(x => x.id === m.id); return b ? {...m, position: {x: b.x, y: b.y}} : m; }));
      const x = Math.max(0, (ev.clientX - lane.getBoundingClientRect().left) / (+lane.dataset.pps || 20));
      op({op: 'timeline_add', node: node.id, track: lane.dataset.track, start: x}).then(() => g().toast('Timeline に置きました')).catch(e => g().toast(e.message, 'ng'));
      return; }
    const after = (moved || []).map(n => ({id: n.id, x: Math.round(n.position.x), y: Math.round(n.position.y)}));
    if (dragFrom.current.length) record({t: 'move', before: dragFrom.current, after}); op({op: 'move', moves: after}, true); };
  const onConnect = (c) => { if (c.source && c.target && !String(c.source).startsWith('auto')) op({op: 'edge_add', from: c.source, to: c.target}).then(() => record({t: 'edge_add', from: c.source, to: c.target})).catch(e => g().toast(e.message, 'ng')); };
  const onEdgesDelete = (es) => { const m = es.filter(e => !e.id.startsWith('auto:')); if (!m.length) return; record({t: 'edge_del', edges: m.map(e => ({from: e.source, to: e.target}))}); m.forEach(e => op({op: 'edge_del', id: e.id}, true)); };
  const onNodesDelete = (ns) => { const cur = canvasOf(proj()); ns.forEach(n => { const node = cur.nodes.find(x => x.id === n.id); if (node && FREE_TYPES.includes(node.type)) record({t: 'node_del', node, edges: cur.edges.filter(x => x.from === n.id || x.to === n.id)}); op({op: 'delete', id: n.id}, true); }); };
  const center = () => { const b = document.querySelector('.fs-flow').getBoundingClientRect(); return rf.screenToFlowPosition({x: b.left + b.width / 2 - 150, y: b.top + b.height / 2 - 120}); };
  const addNode = (type, data = {}, title = '') => { const c = center(); return op({op: 'add', type, x: Math.round(c.x), y: Math.round(c.y), data, title})
    .then((r) => { const nn = r.project.canvas.nodes.find(n => n.id === r.node_id); if (nn) record({t: 'node_add', node: nn}); })
    .then(() => setTimeout(() => rf.setCenter(c.x + 150, c.y + 120, {zoom: Math.max(rf.getZoom(), 0.7), duration: 300}), 80)); };   // 足した札を画面の真ん中に
  const upload = (accept) => { const inp = document.createElement('input'); inp.type = 'file'; inp.accept = accept; inp.onchange = async () => {
    const f = inp.files && inp.files[0]; if (!f) return; const c = center(); const fd = new FormData(); fd.append('file', f); fd.append('x', Math.round(c.x)); fd.append('y', Math.round(c.y));
    try { const r = await g().api(`/api/project/${S().slug}/canvas/upload`, {method: 'POST', body: fd}); if (r.project) S().data = r; g().render(); g().toast(`${f.name} を上げました`); } catch (e) { g().toast(e.message, 'ng'); } }; inp.click(); };
  const tools = [
    ['select', 'ic-arrow-up', '選ぶ', null],
    ['upload', 'ic-upload', '上げる（画像・動画・音）', () => upload('image/*,video/*,audio/*')],
    ['image', 'ic-image', 'AI 画像', () => addNode('image', {}, '画像')],
    ['text', 'ic-file-text', 'テキスト', () => addNode('text', {text: ''}, 'メモ')],
    ['whiteboard', 'ic-pencil', '手描き', () => addNode('whiteboard', {}, '手描き')],
    ['shot3d', 'ic-layers-2', '3D Builder', () => addNode('shot3d', {}, '3D の配置')],
    ['video', 'ic-play', 'AI 動画（シーン札を足す）', () => g().askInput('新しいシーン札（ビート）を足してください：', 'シーン札を足す')],
    ['audio', 'ic-music', '音（上げる）', () => upload('audio/*')],
    ['assets', 'ic-users', '素材（人物・舞台・小道具）', () => { S().view = 'characters'; g().render(); }],
  ];
  const onDropFiles = async (e) => {                 // ファイルをキャンバスに落とすと札になる（画像・動画・音）
    const fs = [...(e.dataTransfer.files || [])]; if (!fs.length) return; e.preventDefault();
    let pt = rf.screenToFlowPosition({x: e.clientX, y: e.clientY});
    for (const f of fs) { const fd = new FormData(); fd.append('file', f); fd.append('x', Math.round(pt.x)); fd.append('y', Math.round(pt.y)); pt = {x: pt.x + 340, y: pt.y};
      try { const r = await g().api(`/api/project/${S().slug}/canvas/upload`, {method: 'POST', body: fd}); if (r.project) S().data = r; g().render(); } catch (err) { g().toast(err.message, 'ng'); } }
  };
  return html`<div class="fs-flow" onPointerDown=${() => { tlFocus = false; }} onDragOver=${(e) => { if ([...e.dataTransfer.types].includes('Files')) e.preventDefault(); }} onDrop=${onDropFiles}>
    <div class="fs-tools">${tools.map(([k, ic, ja, fn]) => html`<button title=${ja} onClick=${fn || (() => {})} class=${k === 'select' ? 'on' : ''}><i class=${'ic ' + ic + ' solo'}></i></button>`)}</div>
    <${ReactFlow} nodes=${nodes} edges=${edges} nodeTypes=${NODE_TYPES} onNodesChange=${onNodesChange} onEdgesChange=${onEdgesChange} onNodeDragStart=${onDragStart} onNodeDragStop=${onDragStop}
      onConnect=${onConnect} onEdgesDelete=${onEdgesDelete} onNodesDelete=${onNodesDelete} deleteKeyCode=${['Delete', 'Backspace']} minZoom=${0.05} maxZoom=${2}
      fitView=${true} fitViewOptions=${{padding: 0.1}} snapToGrid=${snap} snapGrid=${[20, 20]} proOptions=${{hideAttribution: false}} colorMode=${document.documentElement.dataset.theme === 'light' ? 'light' : 'dark'}>
      <${Background} gap=${24} size=${1.2} />
      ${mini ? html`<${MiniMap} pannable=${true} zoomable=${true} nodeStrokeWidth=${3} />` : null}
    <//>
    ${mats ? html`<${Materials} onClose=${() => setMats(false)} onFocus=${(id) => { const n = rf.getNode(id); if (n) { rf.setNodes(ns => ns.map(m => ({...m, selected: m.id === id}))); rf.fitView({nodes: [n], padding: 0.4, duration: 300, maxZoom: 1}); } }} />` : null}
    ${keys ? html`<div class="fs-keys"><strong>ショートカット</strong><div>Shift＋1：全体を表示</div><div>Shift＋2：選んだ札へ寄る</div><div>Delete：選んだ札・線を消す</div><div>Ctrl＋Z：元に戻す／Ctrl＋Shift＋Z：やり直し</div><div>Ctrl＋D：選んだ札の写し</div><div>Shift＋ドラッグ：まとめて選ぶ</div><div>ホイール：拡大・縮小／ドラッグ：移動</div><div>札の下の点から別の札へドラッグ：つなぐ（参照になる）</div><button class="fs-mini" onClick=${() => setKeys(false)}>閉じる</button></div>` : null}
    <div class="fs-bottom"><button title="札を種類ごとに並べ直す" onClick=${() => op({op: 'organize', sizes: Object.fromEntries(rf.getNodes().filter(n => n.measured).map(n => [n.id, [Math.round(n.measured.width), Math.round(n.measured.height)]]))}).then(() => setTimeout(() => rf.fitView({padding: 0.1, duration: 300}), 60))}><i class="ic ic-layout-grid"></i>整列</button>
      <button title="全体を表示（Shift+1）" onClick=${() => rf.fitView({padding: 0.1, duration: 300})}>全体</button>
      <button title="縮める" onClick=${() => rf.zoomOut({duration: 150})}>－</button><button title="広げる" onClick=${() => rf.zoomIn({duration: 150})}>＋</button>
      <button class=${mini ? 'on' : ''} onClick=${() => setMini(!mini)}>ミニマップ</button>
      <button class=${lineage ? 'on' : ''} title="選んだ札が何から作られ、何に使われたかの線を目立たせる" onClick=${() => setLineage(!lineage)}>由来</button>
      <button class=${snap ? 'on' : ''} title="札を動かすとき格子に吸い付ける" onClick=${() => setSnap(!snap)}>吸い付き</button>
      <button class=${mats ? 'on' : ''} title="この作品の画像・動画・音の一覧" onClick=${() => setMats(!mats)}>素材の一覧</button>
      <button title="ショートカット" onClick=${() => setKeys(!keys)}>キー</button>
      ${[0.15, 0.5, 1].map(z => html`<button onClick=${() => rf.zoomTo(z, {duration: 200})}>${Math.round(z * 100)}%</button>`)}</div>
  </div>`;
}

// ---------------------------------------------------------------------- 素材の一覧
function Materials({onClose, onFocus}) {
  const {p} = useContext(Ctx);
  const [q, setQ] = useState(''), [kind, setKind] = useState('all');
  const items = [];
  for (const n of canvasOf(p).nodes) {
    const d = n.data || {};
    if (n.type === 'image' || n.type === 'shot3d' || n.type === 'storyboard') (d.versions || []).forEach((v, i) => items.push({k: 'image', node: n.id, path: v.path, title: (n.title || KIND_JA[n.type]) + ` v${i + 1}`, at: v.at || ''}));
    if (n.type === 'whiteboard' && d.path) items.push({k: 'image', node: n.id, path: d.path, title: n.title || '手描き', at: n.created_at || ''});
    if (n.type === 'audio' && d.path) items.push({k: 'audio', node: n.id, path: d.path, title: n.title || '音', at: n.created_at || ''});
    if (n.type === 'refvideo' && d.path) items.push({k: 'video', node: n.id, path: d.path, title: n.title || '参考動画', at: n.created_at || ''});
    if (n.type === 'video') { const c = cutById(p, n.ref); if (c) (c.video.versions || []).forEach((v, i) => items.push({k: 'video', node: n.id, path: v.path, title: `Scene ${String(p.cuts.indexOf(c) + 1).padStart(2, '0')} v${i + 1}`, at: v.created_at || ''})); }
    if (ASSET_KIND[n.type]) { const a = assetById(p, ASSET_KIND[n.type], n.ref); (a && a.images || []).forEach((im, i) => items.push({k: 'image', node: n.id, path: im.path, title: (a.name_ja || a.id) + ` ${i + 1}`, at: im.created_at || ''})); }
  }
  const shown = items.filter(x => (kind === 'all' || x.k === kind) && (!q || x.title.includes(q))).sort((a, b) => String(b.at).localeCompare(String(a.at)));
  return html`<div class="fs-mats nowheel">
    <div class="fs-row" style=${{justifyContent: 'space-between'}}><strong>素材の一覧 <span class="fs-muted">${items.length} 件</span></strong><button class="fs-mini" onClick=${onClose}><i class="ic ic-x solo"></i></button></div>
    <div class="fs-row"><input placeholder="名前で探す" value=${q} onInput=${(e) => setQ(e.target.value)} />
      <div class="fs-seg">${[['all', 'すべて'], ['image', '画像'], ['video', '動画'], ['audio', '音']].map(([k, ja]) => html`<button class=${kind === k ? 'on' : ''} onClick=${() => setKind(k)}>${ja}</button>`)}</div></div>
    <div class="fs-mgrid">${shown.map(x => html`<div class="fs-mitem" title="押すとキャンバスのその札へ" onClick=${() => onFocus(x.node)}>
      ${x.k === 'image' ? html`<img src=${fileUrl(x.path, 240)} loading="lazy" />` : x.k === 'video' ? html`<img src=${fileUrl(x.path, 240)} loading="lazy" />` : html`<span class="fs-psw"><i class="ic ic-music solo"></i></span>`}
      <span>${x.title}</span><a href=${fileUrl(x.path)} download onClick=${(e) => e.stopPropagation()} title="保存"><i class="ic ic-download solo"></i></a></div>`)}</div>
  </div>`;
}

// ---------------------------------------------------------------------- Timeline
// ---------------------------------------------------------------------- Timeline（プレビュー・道具の帯・目盛りと再生位置・映像 2 段と音 1 段・キャンバスからドラッグ）
const TRACK_JA = {v1: '映像 1', v2: '映像 2', a1: '音'};
const tlOf = (p) => { const t = canvasOf(p).timeline || {}; return {clips: t.clips || [], tracks: t.tracks || {}, magnet: t.magnet !== false, aspect: t.aspect || p.settings.aspect_ratio || '16:9', exports: t.exports || []}; };
function clipInfo(p, c) {                          // {src（ファイル）, kind, full（元の長さ）, len（Timeline の長さ）, thumb, label}
  let src = null, kind = null, full = 0, thumb = null, label = '';
  if (c.cut) { const cut = cutById(p, c.cut); if (cut) { const vs = cut.video.versions || []; const v = c.ver !== null && c.ver !== undefined ? vs[c.ver] : selV(vs, cut.video.selected);
      if (v) { src = v.path; kind = 'video'; full = v.duration || cut.seconds || 5; thumb = v.path; } label = 'Scene ' + sceneNo(cut); } }
  else { const n = canvasOf(p).nodes.find(z => z.id === c.node); if (n) { const d = n.data || {}; label = n.title || KIND_JA[n.type];
      if (n.type === 'audio') { src = d.path; kind = 'audio'; full = d.seconds || 5; }
      else if (n.type === 'refvideo') { src = d.path; kind = 'video'; full = d.seconds || 3600; thumb = d.path; }
      else { const im = n.type === 'whiteboard' ? d.path : (selV(d.versions, d.selected) || {}).path; if (im) { src = im; kind = 'image'; full = 3600; thumb = im; } } } }
  const a = c.in || 0, b = c.out !== null && c.out !== undefined ? Math.min(c.out, full) : (kind === 'image' ? a + 3 : full);
  return {src, kind, full, len: Math.max(0.1, b - a), a, b, thumb, label};
}
const fmt = (t) => { t = Math.max(0, t || 0); const m = Math.floor(t / 60), s = t - m * 60; return `${String(m).padStart(2, '0')}:${s.toFixed(2).padStart(5, '0')}`; };
let tlFocus = false;                              // 最後に触ったのが Timeline か（Ctrl+Z・Delete の向け先）

function Timeline() {
  const {p} = useContext(Ctx);
  const T = tlOf(p);
  const [clips, setClips] = useState(T.clips);    // ドラッグ中は手元で動かし、離したら保存
  const [tracks, setTracks] = useState(T.tracks);
  const [magnet, setMagnet] = useState(T.magnet), [snap, setSnap] = useState(true);
  const [sel, setSel] = useState(null), [t, setT] = useState(0), [playing, setPlaying] = useState(false), [pps, setPps] = useState(null);
  const busy = useRef(false), hist = useRef([]), redoS = useRef([]);
  useEffect(() => { if (!busy.current) { setClips(T.clips); setTracks(T.tracks); setMagnet(T.magnet); } }, [JSON.stringify(canvasOf(p).timeline || {})]);
  const info = (c) => clipInfo(p, c);
  const end = (c) => (c.start || 0) + info(c).len;
  const total = Math.max(0, ...clips.filter(c => c.track !== 'a1').map(end), ...clips.filter(c => c.track === 'a1').map(end));
  const save = (next, extra = {}) => { hist.current.push(JSON.stringify(clips)); if (hist.current.length > 60) hist.current.shift(); redoS.current = [];
    setClips(next); return op({op: 'timeline', clips: next, ...extra}, true); };
  const pack = (arr) => {                         // 磁石：主のトラックを隙間なく並べる（切っているときは重なりだけ押し出す）
    let x = 0; const main = arr.filter(c => c.track === 'v1').sort((a, b) => (a.start || 0) - (b.start || 0)).map(c => { const st = magnet ? x : Math.max(x, c.start || 0); x = st + info(c).len; return {...c, start: st}; });
    return [...main, ...arr.filter(c => c.track !== 'v1')]; };
  // ---- 再生（主・重ね・音を同じ時計で動かす）
  const vMain = useRef(null), vOv = useRef(null), aPool = useRef({}), clock = useRef({t0: 0, base: 0}), raf = useRef(0), tRef = useRef(0);
  const solo = Object.keys(tracks).filter(k => (tracks[k] || {}).solo);
  const audible = (trk, c) => !(tracks[trk] || {}).muted && !(c && c.muted) && (!solo.length || solo.includes(trk));
  const at = (trk, x) => clips.find(c => c.track === trk && x >= (c.start || 0) && x < end(c) && !(tracks[trk] || {}).hidden);
  const sync = (x, play) => {
    const place = (el, c, trk) => { if (!el) return null; const i = c ? info(c) : null;
      if (!c || i.kind !== 'video') { el.style.visibility = 'hidden'; if (!el.paused) el.pause(); return i; }
      el.style.visibility = 'visible'; const url = fileUrl(i.src); if (el.dataset.src !== url) { el.dataset.src = url; el.src = url; }
      const local = i.a + (x - (c.start || 0)); if (Math.abs(el.currentTime - local) > 0.25 || !play) { try { el.currentTime = local; } catch (e) {} }
      el.muted = !audible(trk, c); if (play && el.paused) el.play().catch(() => {}); if (!play && !el.paused) el.pause(); return i; };
    const im = place(vMain.current, at('v1', x), 'v1'), io = place(vOv.current, at('v2', x), 'v2');
    const img = document.getElementById('fs-tl-img'), shown = (io && io.kind === 'image') ? io : (!io || io.kind !== 'video') && im && im.kind === 'image' ? im : null;
    if (img) { if (shown) { const u = fileUrl(shown.src, 1600); if (img.dataset.src !== u) { img.dataset.src = u; img.src = u; } img.style.visibility = 'visible'; } else img.style.visibility = 'hidden'; }
    for (const c of clips.filter(z => z.track === 'a1')) {            // 音のトラック
      let el = aPool.current[c.id]; const i = info(c); if (!el) { el = aPool.current[c.id] = new Audio(); el.preload = 'auto'; }
      const url = fileUrl(i.src); if (el.dataset.src !== url) { el.dataset.src = url; el.src = url; }
      const on = x >= c.start && x < end(c); el.muted = !audible('a1', c); el.volume = Math.min(1, c.gain === undefined ? 1 : c.gain);
      if (on) { const local = i.a + (x - c.start); if (Math.abs(el.currentTime - local) > 0.3 || !play) { try { el.currentTime = local; } catch (e) {} } if (play && el.paused) el.play().catch(() => {}); if (!play && !el.paused) el.pause(); }
      else if (!el.paused) el.pause(); }
  };
  const seek = (x) => { x = Math.max(0, Math.min(total, x)); tRef.current = x; setT(x); clock.current = {t0: performance.now(), base: x}; sync(x, playing); };
  useEffect(() => { if (!playing) { cancelAnimationFrame(raf.current); sync(tRef.current, false); return; }
    clock.current = {t0: performance.now(), base: tRef.current >= total ? 0 : tRef.current};
    const step = () => { const x = clock.current.base + (performance.now() - clock.current.t0) / 1000; if (x >= total) { tRef.current = total; setT(total); setPlaying(false); sync(total, false); return; }
      tRef.current = x; setT(x); sync(x, true); raf.current = requestAnimationFrame(step); };
    raf.current = requestAnimationFrame(step); return () => cancelAnimationFrame(raf.current); }, [playing, clips, tracks]);
  useEffect(() => () => { Object.values(aPool.current).forEach(a => a.pause()); }, []);
  // ---- 目盛りの縮尺
  const wrap = useRef(null);
  const fit = () => { const w = wrap.current ? wrap.current.clientWidth - 110 : 600; setPps(Math.max(4, Math.min(200, w / Math.max(5, total + 1)))); };
  useEffect(() => { if (pps === null) fit(); }, [total]);
  const P2 = pps || 20;
  // ---- 札の操作（動かす・端を引いて切り取る・トラックを移る）
  const snapTo = (x, self) => { if (!snap) return x; const pts = [0, tRef.current]; clips.forEach(c => { if (c.id !== self) pts.push(c.start || 0, end(c)); });
    for (const q of pts) if (Math.abs(q - x) * P2 < 8) return q; return x; };
  const drag = (e, c, mode) => {
    e.preventDefault(); e.stopPropagation(); tlFocus = true; setSel(c.id); busy.current = true;
    const x0 = e.clientX, y0 = e.clientY, orig = {...c}, i0 = info(c), before = clips;
    const move = (ev) => { const dt = (ev.clientX - x0) / P2;
      setClips(cs => cs.map(z => { if (z.id !== c.id) return z;
        if (mode === 'move') { let st = Math.max(0, snapTo(orig.start + dt, c.id)); const e2 = snapTo(st + i0.len, c.id); if (e2 !== st + i0.len) st = e2 - i0.len;
          let trk = orig.track; if (orig.track !== 'a1') { const lane = document.elementFromPoint(ev.clientX, ev.clientY)?.closest('.fs-lane'); if (lane && lane.dataset.track !== 'a1') trk = lane.dataset.track; }
          return {...z, start: Math.max(0, st), track: trk}; }
        if (mode === 'l') { const na = Math.max(0, Math.min(i0.b - 0.1, i0.a + dt)); const st = Math.max(0, snapTo(orig.start + (na - i0.a), c.id)); const na2 = i0.a + (st - orig.start);
          return {...z, in: Math.max(0, Math.min(i0.b - 0.1, na2)), start: st, out: i0.kind === 'image' ? i0.b : z.out}; }
        const nb = Math.max(i0.a + 0.1, Math.min(i0.kind === 'image' ? 3600 : i0.full, snapTo(orig.start + i0.len + dt, c.id) - orig.start + i0.a)); return {...z, out: nb}; })); };
    const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up); busy.current = false;
      setClips(cs => { const next = pack(cs); hist.current.push(JSON.stringify(before)); redoS.current = []; op({op: 'timeline', clips: next}, true); return next; }); };
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', up);
  };
  const cur = clips.find(c => c.id === sel);
  const split = () => { const c = cur || clips.find(z => z.track === 'v1' && tRef.current > z.start && tRef.current < end(z)); if (!c) return g().toast('分ける札を選ぶか、再生位置を札の上に置いてください');
    const x = tRef.current; if (x <= c.start + 0.05 || x >= end(c) - 0.05) return g().toast('再生位置が札の中にありません'); const i = info(c), cutAt = i.a + (x - c.start);
    const left = {...c, out: cutAt}, right = {...c, id: 'c' + Math.random().toString(16).slice(2, 8), in: cutAt, out: c.out === undefined || c.out === null ? (i.kind === 'image' ? i.b : null) : c.out, start: x};
    save(pack(clips.flatMap(z => z.id === c.id ? [left, right] : [z]))); setSel(right.id); };
  const del = () => { if (!cur) return; save(pack(clips.filter(z => z.id !== cur.id))); setSel(null); };
  const mute = () => { if (!cur) return; save(clips.map(z => z.id === cur.id ? {...z, muted: !z.muted} : z)); };
  const setTrack = (k, key) => { const nt = {...tracks, [k]: {...(tracks[k] || {}), [key]: !(tracks[k] || {})[key]}}; setTracks(nt); op({op: 'timeline', tracks: nt}, true); };
  const undo = () => { const s = hist.current.pop(); if (!s) return; redoS.current.push(JSON.stringify(clips)); const v = JSON.parse(s); setClips(v); op({op: 'timeline', clips: v}, true); };
  const redo = () => { const s = redoS.current.pop(); if (!s) return; hist.current.push(JSON.stringify(clips)); const v = JSON.parse(s); setClips(v); op({op: 'timeline', clips: v}, true); };
  useEffect(() => { const h = (e) => { if ((e.target instanceof Element) && e.target.closest('input,textarea,select,[contenteditable]')) return; if (!tlFocus) return;
      if (e.code === 'Space') { e.preventDefault(); setPlaying(v => !v); }
      else if ((e.key === 'Delete' || e.key === 'Backspace') && cur) { e.preventDefault(); e.stopPropagation(); del(); }
      else if ((e.ctrlKey || e.metaKey) && e.code === 'KeyB') { e.preventDefault(); split(); }
      else if ((e.ctrlKey || e.metaKey) && e.code === 'KeyZ') { e.preventDefault(); e.stopImmediatePropagation(); e.shiftKey ? redo() : undo(); }
      else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') { e.preventDefault(); seek(tRef.current + (e.key === 'ArrowLeft' ? -1 : 1) / (e.shiftKey ? 1 : 24)); } };
    window.addEventListener('keydown', h, true); return () => window.removeEventListener('keydown', h, true); });
  // ---- キャンバスからのドロップ（「Timeline へドラッグ」の取っ手）
  const dropIn = (e, track) => { const cut = e.dataTransfer.getData('text/x-motto-cut'), node = e.dataTransfer.getData('text/x-motto-node') || e.dataTransfer.getData('text/x-motto-audio');
    if (!cut && !node) return; e.preventDefault(); const lane = e.currentTarget.getBoundingClientRect(); const x = Math.max(0, (e.clientX - lane.left) / P2);
    op({op: 'timeline_add', cut: cut || undefined, node: node || undefined, track, start: snapTo(x, null)}).catch(err => g().toast(err.message, 'ng')); };
  const W = Math.max(400, (total + 10) * P2);
  const ticks = []; const stepS = P2 > 60 ? 1 : P2 > 25 ? 2 : P2 > 10 ? 5 : P2 > 4 ? 10 : 30; for (let s = 0; s <= total + 10; s += stepS) ticks.push(s);
  const [exOpen, setExOpen] = useState(false);
  const asp = T.aspect, ar = asp === '9:16' ? '9/16' : asp === '1:1' ? '1/1' : '16/9';
  return html`<div class="fs-tl" onPointerDown=${() => { tlFocus = true; }}>
    <div class="fs-tl-prev">
      <div class="fs-stage" style=${{aspectRatio: ar}}>
        <video ref=${vMain} playsinline preload="auto"></video><video ref=${vOv} class="ov" playsinline preload="auto"></video><img id="fs-tl-img" alt="" />
        ${clips.some(c => c.track !== 'a1') ? null : html`<div class="fs-stage-empty">キャンバスの動画・画像の札を、下のトラックへドラッグしてください</div>`}
      </div>
      <div class="fs-pbar"><span class="fs-time">${fmt(t)} / ${fmt(total)}</span><span class="fs-sp"></span>
        <button class="fs-play" title="再生／一時停止（Space）" onClick=${() => { tlFocus = true; setPlaying(!playing); }}><i class=${'ic solo ic-' + (playing ? 'pause' : 'play')}></i></button><span class="fs-sp"></span>
        <select title="書き出しの画面の比率" value=${asp} onChange=${(e) => op({op: 'timeline', aspect: e.target.value}, true)}>${['16:9', '9:16', '1:1'].map(x => html`<option value=${x}>${x}</option>`)}</select></div>
    </div>
    <div class="fs-tl-tools">
      <button title="分ける（Ctrl+B）：選んだ札か、再生位置の下の札を再生位置で 2 つに" onClick=${split}><i class="ic ic-scissors solo"></i></button>
      <button title="札の音を消す／戻す" disabled=${!cur} class=${cur && cur.muted ? 'on' : ''} onClick=${mute}><i class="ic ic-bell-off solo"></i></button>
      <a class=${'btn' + (cur ? '' : ' off')} title="札のファイルを保存" href=${cur ? fileUrl(info(cur).src || '') : '#'} download><i class="ic ic-download solo"></i></a>
      <button title="札を外す（Delete）" disabled=${!cur} onClick=${del}><i class="ic ic-trash-2 solo"></i></button>
      <span class="fs-sp"></span>
      <button title=${magnet ? '主のトラックの磁石：入（隙間なく並ぶ）' : '主のトラックの磁石：切'} class=${magnet ? 'on' : ''} onClick=${() => { const m = !magnet; setMagnet(m); op({op: 'timeline', magnet: m}, true); }}><i class="ic ic-layers-2 solo"></i></button>
      <button title=${snap ? '吸い付き：入' : '吸い付き：切'} class=${snap ? 'on' : ''} onClick=${() => setSnap(!snap)}><i class="ic ic-arrow-left-right solo"></i></button>
      <button title="全体が入る大きさにする" onClick=${fit}>全体</button>
      <button title="縮める" onClick=${() => setPps(Math.max(4, P2 / 1.4))}>－</button>
      <input type="range" min="4" max="200" value=${P2} title="拡大・縮小" onInput=${(e) => setPps(+e.target.value)} />
      <button title="広げる" onClick=${() => setPps(Math.min(200, P2 * 1.4))}>＋</button>
    </div>
    <div class="fs-tl-body" ref=${wrap}>
      <div class="fs-tl-heads"><div class="fs-rh"></div>${['v2', 'v1', 'a1'].map(k => html`<div class=${'fs-th ' + k}><span>${TRACK_JA[k]}</span>
        ${k !== 'a1' ? html`<button title="トラックを隠す" class=${(tracks[k] || {}).hidden ? 'on' : ''} onClick=${() => setTrack(k, 'hidden')}><i class="ic ic-eye solo"></i></button>` : null}
        <button title="トラックの音を消す" class=${(tracks[k] || {}).muted ? 'on' : ''} onClick=${() => setTrack(k, 'muted')}><i class="ic ic-bell-off solo"></i></button>
        <button title="このトラックの音だけ聞く" class=${(tracks[k] || {}).solo ? 'on' : ''} onClick=${() => setTrack(k, 'solo')}>S</button></div>`)}</div>
      <div class="fs-tl-scroll">
        <div class="fs-tl-inner" style=${{width: W + 'px'}}>
          <div class="fs-ruler" onPointerDown=${(e) => { const r = e.currentTarget.getBoundingClientRect(); const go = (ev) => seek((ev.clientX - r.left) / P2); go(e); const mv = (ev) => go(ev); const up = () => { window.removeEventListener('pointermove', mv); window.removeEventListener('pointerup', up); }; window.addEventListener('pointermove', mv); window.addEventListener('pointerup', up); }}>
            ${ticks.map(s => html`<span style=${{left: s * P2 + 'px'}}>${fmt(s).slice(0, 5)}</span>`)}</div>
          ${['v2', 'v1', 'a1'].map(k => html`<div class=${'fs-lane ' + k + ((tracks[k] || {}).hidden ? ' hid' : '')} data-track=${k} data-pps=${P2}
              onDragOver=${(e) => e.preventDefault()} onDrop=${(e) => dropIn(e, k)} onPointerDown=${(e) => { if (e.target === e.currentTarget) { setSel(null); seek((e.clientX - e.currentTarget.getBoundingClientRect().left) / P2); } }}>
            ${clips.filter(c => c.track === k).length ? null : html`<span class="fs-lane-hint">${k === 'a1' ? '音の札をここへドラッグ' : '動画・画像の札をここへドラッグ'}</span>`}
            ${clips.filter(c => c.track === k).map(c => { const i = info(c); return html`<div class=${'fs-clip2 ' + (i.kind || 'none') + (c.id === sel ? ' sel' : '') + (c.muted ? ' muted' : '')}
                style=${{left: (c.start || 0) * P2 + 'px', width: Math.max(6, i.len * P2) + 'px', backgroundImage: i.thumb ? `url(${fileUrl(i.thumb, 240)})` : null}}
                onPointerDown=${(e) => drag(e, c, 'move')} title=${`${i.label}（${i.len.toFixed(2)} 秒）`}>
              <span class="h l" onPointerDown=${(e) => drag(e, c, 'l')}></span><span class="nm">${i.label}${c.muted ? '（消音）' : ''}</span><span class="h r" onPointerDown=${(e) => drag(e, c, 'r')}></span></div>`; })}
          </div>`)}
          <div class="fs-head-line" style=${{left: t * P2 + 'px'}}></div>
        </div>
      </div>
    </div>
  </div>`;
}

// ---------------------------------------------------------------------- 全体
function App({d}) {
  const p = d.project;
  const [mode, setMode] = useState(() => { try { return localStorage.getItem('motto.fs.mode') || 'canvas'; } catch (e) { return 'canvas'; } });
  const setM = (m) => { setMode(m); try { localStorage.setItem('motto.fs.mode', m); } catch (e) {} };
  const [lay, setLay] = useState(() => { try { return localStorage.getItem('motto.fs.layout') || 'default'; } catch (e) { return 'default'; } });
  const setL = (v) => { setLay(v); try { localStorage.setItem('motto.fs.layout', v); } catch (e) {} };
  const [exOpen, setExOpen] = useState(false);
  const T = tlOf(p), job = d.job || {}, exporting = job.step === 'canvas_export' && job.status === 'running';
  return html`<${Ctx.Provider} value=${{p, d}}>
    <div class=${'fs-app mode-' + mode + ' lay-' + lay}>
      <div class="fs-top"><strong class="fs-name">${p.title_ja}</strong><span class="fs-badge">Film Studio</span>
        <div class="fs-seg"><button class=${mode === 'canvas' ? 'on' : ''} onClick=${() => setM('canvas')}><i class="ic ic-layout-grid"></i>キャンバス</button><button class=${mode === 'timeline' ? 'on' : ''} onClick=${() => setM('timeline')}><i class="ic ic-scissors"></i>Timeline</button></div>
        ${mode === 'timeline' ? html`<select class="fs-lay" title="画面の並べ方" value=${lay} onChange=${(e) => setL(e.target.value)}>
          <option value="default">並べ方：標準（キャンバス｜Timeline）</option><option value="reverse">並べ方：入れ替え（Timeline｜キャンバス）</option>
          <option value="pleft">並べ方：縦長の制作・左</option><option value="pright">並べ方：縦長の制作・右</option></select>` : null}
        <span class="fs-sp"></span>
        ${mode === 'timeline' ? html`<span class="fs-more"><button title="書き出した動画の一覧" onClick=${() => setExOpen(!exOpen)}><i class="ic ic-history"></i>書き出し済み ${T.exports.length || ''}</button>
          ${exOpen ? html`<div class="fs-menu right">${T.exports.length ? T.exports.map(x => html`<a class="btn" href=${fileUrl(x.path)} download>${x.path.split('/').pop()}<span class="fs-muted">${x.at}${x.seconds ? '・' + x.seconds + ' 秒' : ''}</span></a>`) : html`<span class="fs-muted" style=${{padding: '6px'}}>まだありません</span>`}</div>` : null}</span>
          <button class="primary" disabled=${exporting || !T.clips.some(c => c.track !== 'a1')} title="Timeline を 1 本の mp4 に書き出す" onClick=${() => op({op: 'export'}).then(() => g().toast('書き出しを始めました。終わると「書き出し済み」に出ます')).catch(e => g().toast(e.message, 'ng'))}>${exporting ? html`<span class="spin sm"></span>書き出し中…` : html`<i class="ic ic-download"></i>書き出し`}</button>` : null}
        <a class="btn fs-guide" href="/guide/film" target="_blank" rel="noopener" title="Film Studio の手引き（画像つき）"><i class="ic ic-help-circle"></i>使い方</a>
        <button onClick=${() => g().askInput('この作品を Film Studio の流れで進めてください（次の段の案を文で見せて、私の OK で札にする）', '次の段に進めてもらう')}><i class="ic ic-sparkles"></i>次の段をアシストに</button>
      </div>
      <div class="fs-main"><${ReactFlowProvider}><${Canvas} /><//>
      ${mode === 'timeline' ? html`<${Timeline} />` : null}</div>
    </div>
  <//>`;
}

// ---------------------------------------------------------------------- 手描き（Whiteboard）
function openWhiteboard(n) {
  g().openModal(`<h3><i class="ic ic-pencil"></i>手描き：${g().esc(n.title || '')}</h3>
    <div class="row" style="gap:6px;margin-bottom:6px"><label class="small">色 <input type="color" id="wb-col" value="#e6e6e6" style="width:40px"></label><label class="small">太さ <input type="range" id="wb-w" min="1" max="24" value="4"></label><button id="wb-undo">戻す</button><button id="wb-clear">全部消す</button></div>
    <canvas id="wb-c" width="1280" height="720" style="width:100%;background:#1c1c1e;border-radius:8px;touch-action:none;cursor:crosshair"></canvas>
    <div class="row" style="justify-content:flex-end;margin-top:8px"><button id="wb-cancel">やめる</button><button class="primary" id="wb-save">保存</button></div>`, () => {
    const cv = document.getElementById('wb-c'), ctx = cv.getContext('2d');
    let strokes = JSON.parse(JSON.stringify((n.data || {}).strokes || [])), curS = null;
    const draw = () => { ctx.fillStyle = '#1c1c1e'; ctx.fillRect(0, 0, cv.width, cv.height); ctx.lineCap = 'round'; ctx.lineJoin = 'round';
      for (const s of strokes) { ctx.strokeStyle = s.c; ctx.lineWidth = s.w; ctx.beginPath(); s.p.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)); ctx.stroke(); } };
    const pt = (e) => { const r = cv.getBoundingClientRect(); return [Math.round((e.clientX - r.left) * cv.width / r.width), Math.round((e.clientY - r.top) * cv.height / r.height)]; };
    cv.onpointerdown = (e) => { cv.setPointerCapture(e.pointerId); curS = {c: document.getElementById('wb-col').value, w: +document.getElementById('wb-w').value, p: [pt(e)]}; strokes.push(curS); };
    cv.onpointermove = (e) => { if (curS) { curS.p.push(pt(e)); draw(); } };
    cv.onpointerup = () => { curS = null; };
    document.getElementById('wb-undo').onclick = () => { strokes.pop(); draw(); };
    document.getElementById('wb-clear').onclick = () => { strokes = []; draw(); };
    document.getElementById('wb-cancel').onclick = () => g().closeModal();
    document.getElementById('wb-save').onclick = () => cv.toBlob(async (blob) => {
      const fd = new FormData(); fd.append('id', n.id); fd.append('file', blob, 'whiteboard.png'); fd.append('strokes', JSON.stringify(strokes));
      try { const r = await g().api(`/api/project/${S().slug}/canvas/drawing`, {method: 'POST', body: fd}); if (r.project) S().data = r; g().closeModal(); g().render(); g().toast('保存しました'); } catch (e) { g().toast(e.message, 'ng'); }
    }, 'image/png');
    draw();
  });
}

// ---------------------------------------------------------------------- 3D Builder（three.js、MIT。人形と小道具を置き、カメラを決めて画を撮る）
async function openBuilder(n) {
  let THREE, OrbitControls, TransformControls;
  try {
    THREE = await import('three');
    ({OrbitControls} = await import('three/addons/controls/OrbitControls.js'));
    ({TransformControls} = await import('three/addons/controls/TransformControls.js'));
  } catch (e) { g().toast('3D の部品を読み込めませんでした：' + e.message, 'ng'); return; }
  const p = proj(), chars = p.assets.characters || [];
  const POSES = {stand: '立つ', sit: '座る', walk: '歩く', point: '指さす', arms: '腕を組む', kneel: 'ひざをつく', lie: '横たわる'};
  g().openModal(`<h3><i class="ic ic-layers-2"></i>3D Builder：${g().esc(n.title || '')}</h3>
    <div class="row" style="gap:6px;flex-wrap:wrap;margin-bottom:6px">
      <select id="tb-who" style="width:auto"><option value="">人形を足す…</option>${chars.map(a => `<option value="${a.id}">${g().esc(a.name_ja || a.id)}</option>`).join('')}<option value="_">名前なしの人形</option></select>
      <button id="tb-box">箱（机・家具）</button><button id="tb-chair">椅子</button>
      <select id="tb-pose" title="選んだ人形のポーズ" style="width:auto">${Object.entries(POSES).map(([k, v]) => `<option value="${k}">${v}</option>`).join('')}</select>
      <span class="seg"><button id="tb-mv" class="on">動かす</button><button id="tb-rt">回す</button></span>
      <button id="tb-del">選んだ物を消す</button>
      <label class="small">画角 <input type="range" id="tb-fov" min="15" max="90" value="40"></label>
    </div>
    <div id="tb-view" style="width:100%;aspect-ratio:${p.settings.aspect_ratio === '9:16' ? '9/16' : '16/9'};max-height:calc(100vh - 300px);margin:0 auto;border-radius:8px;overflow:hidden;background:#222"></div>
    <div class="small muted" style="margin-top:4px">ドラッグで視点を回す・右ドラッグで平行移動・ホイールで寄る。物を押すと選べます。今の視点がそのまま「カメラ」になります。</div>
    <div class="row" style="justify-content:flex-end;margin-top:8px"><button id="tb-cancel">やめる</button><button class="primary" id="tb-shot">この視点で撮って保存</button></div>`, () => {
    const box = document.getElementById('tb-view');
    const W0 = box.clientWidth, H0 = box.clientHeight || Math.round(W0 * 9 / 16);
    const renderer = new THREE.WebGLRenderer({antialias: true, preserveDrawingBuffer: true}); renderer.setSize(W0, H0); renderer.setPixelRatio(Math.min(2, devicePixelRatio)); box.appendChild(renderer.domElement);
    const scene = new THREE.Scene(); scene.background = new THREE.Color(0x9a9a9a);
    const cam = new THREE.PerspectiveCamera(40, W0 / H0, 0.05, 200); cam.position.set(0, 1.6, 5);
    scene.add(new THREE.HemisphereLight(0xffffff, 0x666666, 1.6)); const dl = new THREE.DirectionalLight(0xffffff, 1.4); dl.position.set(3, 6, 4); scene.add(dl);
    const floor = new THREE.Mesh(new THREE.PlaneGeometry(40, 40), new THREE.MeshStandardMaterial({color: 0xb5b5b5})); floor.rotation.x = -Math.PI / 2; scene.add(floor);
    scene.add(new THREE.GridHelper(40, 40, 0x888888, 0xa0a0a0));
    const orbit = new OrbitControls(cam, renderer.domElement); orbit.target.set(0, 1, 0); orbit.update();
    const tc = new TransformControls(cam, renderer.domElement); tc.showY = false; scene.add(tc.getHelper ? tc.getHelper() : tc);
    tc.addEventListener('dragging-changed', (e) => { orbit.enabled = !e.value; });
    const objs = [], COLORS = [0x6fbf73, 0xd98c5f, 0x6f9fd9, 0xd9c45f, 0xb07fd9, 0xd96f9f];
    const label = (text) => { const c = document.createElement('canvas'); c.width = 256; c.height = 64; const x = c.getContext('2d'); x.fillStyle = 'rgba(0,0,0,.65)'; x.fillRect(0, 0, 256, 64); x.fillStyle = '#fff'; x.font = 'bold 30px sans-serif'; x.textAlign = 'center'; x.textBaseline = 'middle'; x.fillText(text, 128, 32);
      const s = new THREE.Sprite(new THREE.SpriteMaterial({map: new THREE.CanvasTexture(c), depthTest: false})); s.scale.set(0.8, 0.2, 1); s.position.y = 2.05; s.renderOrder = 9; return s; };
    const limb = (len, r, mat) => { const m = new THREE.Mesh(new THREE.CapsuleGeometry(r, len, 4, 8), mat); m.position.y = -len / 2 - r; const g2 = new THREE.Group(); g2.add(m); return g2; };
    const mannequin = (id, name, color) => {   // 頭・胴・腕・脚（関節で曲げられる人形）
      const mat = new THREE.MeshStandardMaterial({color}), root = new THREE.Group(); root.userData = {kind: 'person', id, name, pose: 'stand'};
      const hips = new THREE.Group(); hips.position.y = 0.95; root.add(hips);
      const torso = new THREE.Mesh(new THREE.CapsuleGeometry(0.17, 0.45, 4, 8), mat); torso.position.y = 0.33; hips.add(torso);
      const head = new THREE.Mesh(new THREE.SphereGeometry(0.13, 16, 12), mat); head.position.y = 0.78; hips.add(head);
      const nose = new THREE.Mesh(new THREE.ConeGeometry(0.03, 0.08, 8), mat); nose.rotation.x = Math.PI / 2; nose.position.set(0, 0.78, 0.14); hips.add(nose);
      const parts = {};
      [['armL', 0.24, 0.6], ['armR', -0.24, 0.6]].forEach(([k, x, y]) => { const a = limb(0.5, 0.05, mat); a.position.set(x, y, 0); hips.add(a); parts[k] = a; });
      [['legL', 0.1, 0], ['legR', -0.1, 0]].forEach(([k, x, y]) => { const l = limb(0.75, 0.07, mat); l.position.set(x, y, 0); hips.add(l); parts[k] = l; });
      root.userData.parts = parts; root.userData.hips = hips; root.add(label(name)); return root; };
    const setPose = (o, pose) => { const pr = o.userData.parts, h = o.userData.hips; if (!pr) return; o.userData.pose = pose;
      Object.values(pr).forEach(x => x.rotation.set(0, 0, 0)); h.position.y = 0.95; h.rotation.set(0, 0, 0);
      if (pose === 'sit') { h.position.y = 0.5; pr.legL.rotation.x = -Math.PI / 2; pr.legR.rotation.x = -Math.PI / 2; }
      if (pose === 'walk') { pr.legL.rotation.x = 0.4; pr.legR.rotation.x = -0.4; pr.armL.rotation.x = -0.4; pr.armR.rotation.x = 0.4; }
      if (pose === 'point') { pr.armR.rotation.x = -Math.PI / 2; }
      if (pose === 'arms') { pr.armL.rotation.set(-1.2, 0, -0.9); pr.armR.rotation.set(-1.2, 0, 0.9); }
      if (pose === 'kneel') { h.position.y = 0.6; pr.legL.rotation.x = -Math.PI / 2; pr.legR.rotation.x = 0.3; }
      if (pose === 'lie') { h.position.y = 0.2; h.rotation.x = -Math.PI / 2; } };
    const add = (o, pos) => { o.position.set(...(pos || [(objs.length % 4) - 1.5, 0, 0])); scene.add(o); objs.push(o); tc.attach(o); };
    const prop = (kind, d0) => { const mat = new THREE.MeshStandardMaterial({color: 0x8b6b4a}); let o;
      if (kind === 'chair') { o = new THREE.Group(); const seat = new THREE.Mesh(new THREE.BoxGeometry(0.45, 0.06, 0.45), mat); seat.position.y = 0.45; o.add(seat); const back = new THREE.Mesh(new THREE.BoxGeometry(0.45, 0.5, 0.05), mat); back.position.set(0, 0.72, -0.2); o.add(back); }
      else { o = new THREE.Mesh(new THREE.BoxGeometry(...(d0 || [1.4, 0.75, 0.8])), mat); o.geometry.translate(0, (d0 || [1.4, 0.75, 0.8])[1] / 2, 0); }
      o.userData = {kind}; return o; };
    const sc = (n.data || {}).scene;                                // 前回の配置を戻す
    if (sc && sc.objects) { sc.objects.forEach((s, i) => { const o = s.kind === 'person' ? mannequin(s.id, s.name, COLORS[i % COLORS.length]) : prop(s.kind); add(o, s.pos); o.rotation.y = s.ry || 0; if (s.kind === 'person') setPose(o, s.pose || 'stand'); });
      if (sc.camera) { cam.position.set(...sc.camera.pos); orbit.target.set(...sc.camera.target); cam.fov = sc.camera.fov || 40; cam.updateProjectionMatrix(); orbit.update(); document.getElementById('tb-fov').value = cam.fov; } tc.detach(); }
    document.getElementById('tb-who').onchange = (e) => { const id = e.target.value; if (!id) return; const a = chars.find(x => x.id === id); add(mannequin(id === '_' ? '' : id, a ? (a.name_ja || a.id) : '人', COLORS[objs.filter(o => o.userData.kind === 'person').length % COLORS.length])); e.target.value = ''; };
    document.getElementById('tb-box').onclick = () => add(prop('box'));
    document.getElementById('tb-chair').onclick = () => add(prop('chair'));
    document.getElementById('tb-pose').onchange = (e) => { if (tc.object && tc.object.userData.kind === 'person') setPose(tc.object, e.target.value); };
    document.getElementById('tb-mv').onclick = (e) => { tc.setMode('translate'); tc.showY = false; tc.showX = tc.showZ = true; e.target.classList.add('on'); document.getElementById('tb-rt').classList.remove('on'); };
    document.getElementById('tb-rt').onclick = (e) => { tc.setMode('rotate'); tc.showX = tc.showZ = false; tc.showY = true; e.target.classList.add('on'); document.getElementById('tb-mv').classList.remove('on'); };
    document.getElementById('tb-del').onclick = () => { const o = tc.object; if (!o) return; tc.detach(); scene.remove(o); objs.splice(objs.indexOf(o), 1); };
    document.getElementById('tb-fov').oninput = (e) => { cam.fov = +e.target.value; cam.updateProjectionMatrix(); };
    const ray = new THREE.Raycaster();
    renderer.domElement.addEventListener('pointerdown', (e) => { if (tc.dragging) return; const r = renderer.domElement.getBoundingClientRect();
      ray.setFromCamera(new THREE.Vector2((e.clientX - r.left) / r.width * 2 - 1, -(e.clientY - r.top) / r.height * 2 + 1), cam);
      const hit = ray.intersectObjects(objs, true)[0]; if (hit) { let o = hit.object; while (o.parent && !objs.includes(o)) o = o.parent; tc.attach(o); if (o.userData.kind === 'person') document.getElementById('tb-pose').value = o.userData.pose || 'stand'; } });
    let alive = true; const loop = () => { if (!alive) return; if (!box.isConnected) { alive = false; renderer.dispose(); return; } renderer.render(scene, cam); requestAnimationFrame(loop); }; loop();   // 閉じ方によらず、画面から外れたら止める
    const close = () => { alive = false; renderer.dispose(); g().closeModal(); };
    document.getElementById('tb-cancel').onclick = close;
    document.getElementById('tb-shot').onclick = () => { tc.detach(); const helper = tc.getHelper ? tc.getHelper() : tc; helper.visible = false; renderer.render(scene, cam);
      renderer.domElement.toBlob(async (blob) => {
        const state = {objects: objs.map(o => ({kind: o.userData.kind, id: o.userData.id, name: o.userData.name, pose: o.userData.pose, pos: [o.position.x, o.position.y, o.position.z], ry: o.rotation.y})),
          camera: {pos: [cam.position.x, cam.position.y, cam.position.z], target: [orbit.target.x, orbit.target.y, orbit.target.z], fov: cam.fov}};
        const fd = new FormData(); fd.append('id', n.id); fd.append('file', blob, 'shot3d.png'); fd.append('strokes', JSON.stringify(state));
        try { const r = await g().api(`/api/project/${S().slug}/canvas/drawing`, {method: 'POST', body: fd}); if (r.project) S().data = r; close(); g().render(); g().toast('撮りました。シーン札か画像の札につなぐと参照になります'); } catch (e) { g().toast(e.message, 'ng'); }
      }, 'image/png'); };
  });
}

// ---------------------------------------------------------------------- index.html から呼ぶ入口
let root = null, host = null;
window.FilmStudio = {
  render(m, d) {
    if (!host) { host = document.createElement('div'); host.className = 'fs-host'; }
    if (m.firstElementChild !== host || m.childElementCount !== 1) m.replaceChildren(host);
    if (!root) root = createRoot(host);
    root.render(html`<${App} d=${d} />`);
  },
  unmount() { if (root) { root.unmount(); root = null; } host = null; },
};
window.dispatchEvent(new Event('filmstudio-ready'));
