"""v2 の画面（static/v2/）。/admin＝管理画面、/account＝本人のアカウント、/usage＝本人の使用量とコスト"""
from . import route

_TYPES = {"js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8", "html": "text/html; charset=utf-8"}


@route("GET", r"/admin")
def admin(h, q):
    return h._static("v2/admin.html")


@route("GET", r"/overview")
def overview_page(h, q):                                        # 総覧
    return h._static("v2/overview.html")


@route("GET", r"/library")
def library(h, q):
    return h._static("v2/library.html")


@route("GET", r"/factory")
def factory_page(h, q):                                         # 流水線（工場）。原作ライブラリと同じ 1 枚を /factory で開く
    return h._static("v2/library.html")


@route("GET", r"/account")
def account(h, q):
    return h._static("v2/account.html")


@route("GET", r"/usage")
def usage(h, q):                                                # 本人の使用量とコスト（同じ画面の「使用量とコスト」だけの形）
    return h._static("v2/account.html")


@route("GET", r"/manifest\.webmanifest")
def manifest(h, q):
    return h._static("pwa/manifest.webmanifest", "application/manifest+json; charset=utf-8")


@route("GET", r"/sw\.js")
def service_worker(h, q):                                       # 場所は / 直下（Service Worker の効く範囲をサイト全体にするため）
    return h._static("pwa/sw.js", _TYPES["js"])


@route("GET", r"/offline\.html")
def offline(h, q):
    return h._static("pwa/offline.html")


@route("GET", r"/pwa/(?P<name>[a-z0-9-]+)\.png")
def pwa_icon(h, q, name):
    return h._static(f"pwa/{name}.png", "image/png")


@route("GET", r"/static/v2/(?P<name>[a-z0-9_-]+)\.(?P<ext>js|css)")
def asset(h, q, name, ext):
    return h._static(f"v2/{name}.{ext}", _TYPES[ext])
