// 深色・浅色。<head> の最初で読み、描く前に <html data-theme> を付ける（ちらつかないように）。既定は深色
(function () {
  var t = 'dark';
  try { t = localStorage.getItem('motto.theme') || 'dark'; } catch (e) {}
  if (t !== 'light' && t !== 'dark') t = 'dark';
  document.documentElement.setAttribute('data-theme', t);
  function bar(x) {                                   // スマホ・PWA の上の帯の色も合わせる
    var m = document.querySelector('meta[name="theme-color"]');
    if (!m) { m = document.createElement('meta'); m.name = 'theme-color'; document.head.appendChild(m); }
    m.content = x === 'light' ? '#f6f6f4' : '#0c0c0e';
  }
  document.addEventListener('DOMContentLoaded', function () { bar(document.documentElement.getAttribute('data-theme')); });   // 頁の <meta> が読まれてから
  window.mottoTheme = {
    get: function () { return document.documentElement.getAttribute('data-theme'); },
    toggle: function () {
      var n = this.get() === 'light' ? 'dark' : 'light';
      document.documentElement.setAttribute('data-theme', n);
      try { localStorage.setItem('motto.theme', n); } catch (e) {}
      bar(n);
      return n;
    }
  };
})();
