// Motto Studio の Service Worker（v2。ホーム画面に置けるようにする・つながらないときの案内）
// 作品のデータ・API・動画は保存しない（ログインした人ごとの中身なので、いつもサーバーから取る）。
// 保存するのは「つながりません」の画面とアイコン、変わらない同梱ライブラリ（/static/vendor/）だけ。
const CACHE = 'motto-studio-shell-v1';
const SHELL = ['/offline.html', '/pwa/icon-192.png'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  if (req.mode === 'navigate') {                               // 画面：いつもサーバーから。届かないときだけ案内の画面
    e.respondWith(fetch(req).catch(() => caches.match('/offline.html')));
    return;
  }
  if (url.pathname.startsWith('/static/vendor/') || url.pathname.startsWith('/pwa/')) {   // 変わらないもの：手元にあればそれを使う
    e.respondWith(caches.match(req).then((hit) => hit || fetch(req).then((res) => {
      if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
      return res;
    })));
  }
});
