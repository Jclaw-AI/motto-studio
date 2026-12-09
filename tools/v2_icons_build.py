"""static/v2/icons.css を作る：index.html の Lucide アイコン（.ic-*）から、管理画面・アカウント画面で使う分だけ写す
使い方：python tools/v2_icons_build.py   （index.html のアイコンを変えたら流し直す）
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
USE = ["archive", "users", "user", "key-round", "sparkles", "clapperboard", "clock", "history", "layers-2", "tag", "plus", "check", "triangle-alert",
       "pencil", "trash-2", "refresh-cw", "star", "arrow-left", "clipboard-list", "circle-user", "x", "bot", "list-checks", "image", "lock", "play", "download", "copy",
       "layout-grid", "circle-help", "message-square", "languages", "chevron-down", "upload", "bell", "chevron-right", "chevron-up", "ellipsis"]
SVG = "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E{}%3C/svg%3E\")"
EXTRA = {   # index.html に無いもの（管理画面だけで使う）
    "calculator": "%3Crect width='16' height='20' x='4' y='2' rx='2'/%3E%3Cline x1='8' x2='16' y1='6' y2='6'/%3E%3Cline x1='16' x2='16' y1='14' y2='18'/%3E%3Cpath d='M16 10h.01'/%3E%3Cpath d='M12 10h.01'/%3E%3Cpath d='M8 10h.01'/%3E%3Cpath d='M12 14h.01'/%3E%3Cpath d='M8 14h.01'/%3E%3Cpath d='M12 18h.01'/%3E%3Cpath d='M8 18h.01'/%3E",
    "file-text": "%3Cpath d='M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z'/%3E%3Cpath d='M14 2v4a2 2 0 0 0 2 2h4'/%3E%3Cpath d='M10 9H8'/%3E%3Cpath d='M16 13H8'/%3E%3Cpath d='M16 17H8'/%3E",
    "book-open": "%3Cpath d='M12 7v14' /%3E%3Cpath d='M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z' /%3E",
    "circle-stop": "%3Ccircle cx='12' cy='12' r='10' /%3E%3Crect x='9' y='9' width='6' height='6' rx='1' /%3E",
    "calendar": "%3Cpath d='M8 2v4' /%3E%3Cpath d='M16 2v4' /%3E%3Crect width='18' height='18' x='3' y='4' rx='2' /%3E%3Cpath d='M3 10h18' /%3E",
    "maximize-2": "%3Cpolyline points='15 3 21 3 21 9'/%3E%3Cpolyline points='9 21 3 21 3 15'/%3E%3Cline x1='21' x2='14' y1='3' y2='10'/%3E%3Cline x1='3' x2='10' y1='21' y2='14'/%3E",
    "minimize-2": "%3Cpolyline points='4 14 10 14 10 20'/%3E%3Cpolyline points='20 10 14 10 14 4'/%3E%3Cline x1='14' x2='21' y1='10' y2='3'/%3E%3Cline x1='3' x2='10' y1='21' y2='14'/%3E",
    "server": "%3Crect x='3' y='4' width='18' height='7' rx='2' /%3E%3Crect x='3' y='13' width='18' height='7' rx='2' /%3E%3Cpath d='M7 7.5h.01M7 16.5h.01' /%3E",
    "sliders": "%3Cpath d='M4 6h8M16 6h4M4 12h2M10 12h10M4 18h10M18 18h2' /%3E%3Ccircle cx='14' cy='6' r='2' /%3E%3Ccircle cx='8' cy='12' r='2' /%3E%3Ccircle cx='16' cy='18' r='2' /%3E",
    "coin": "%3Ccircle cx='12' cy='12' r='9' /%3E%3Cpath d='M15 9.5c-.6-1-1.7-1.5-3-1.5-1.7 0-3 .9-3 2s1.3 2 3 2 3 .9 3 2-1.3 2-3 2c-1.3 0-2.4-.5-3-1.5M12 6v2M12 16v2' /%3E",
    "chart": "%3Cpath d='M3 21h18M6 21V11M11 21V4M16 21v-7M21 21v-4' /%3E",
    "log-out": "%3Cpath d='M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9' /%3E",
    "home": "%3Cpath d='M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z' /%3E",
    "zap": "%3Cpath d='M13 2 4 14h7l-1 8 9-12h-7z' /%3E",
    "search": "%3Ccircle cx='11' cy='11' r='8' /%3E%3Cpath d='m21 21-4.3-4.3' /%3E",
    "panel-left-close": "%3Crect x='3' y='3' width='18' height='18' rx='2' /%3E%3Cpath d='M9 3v18M16 15l-3-3 3-3' /%3E",
    "panel-left-open": "%3Crect x='3' y='3' width='18' height='18' rx='2' /%3E%3Cpath d='M9 3v18M14 9l3 3-3 3' /%3E",
    "contrast": "%3Ccircle cx='12' cy='12' r='9' /%3E%3Cpath d='M12 3a9 9 0 0 0 0 18z' fill='black' /%3E",
    "cpu": "%3Crect x='5' y='5' width='14' height='14' rx='2' /%3E%3Crect x='9' y='9' width='6' height='6' rx='1' /%3E%3Cpath d='M9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3' /%3E",
    "layout-dashboard": "%3Crect x='3' y='3' width='7' height='9' rx='1.5' /%3E%3Crect x='14' y='3' width='7' height='5' rx='1.5' /%3E%3Crect x='14' y='12' width='7' height='9' rx='1.5' /%3E%3Crect x='3' y='16' width='7' height='5' rx='1.5' /%3E",
    "activity": "%3Cpath d='M3 12h4l3-8 4 16 3-8h4' /%3E",
    "gauge": "%3Cpath d='m12 14 4-4' /%3E%3Cpath d='M3.34 19a10 10 0 1 1 17.32 0' /%3E",
    "book-open": "%3Cpath d='M12 7v14' /%3E%3Cpath d='M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z' /%3E",
    "circle-stop": "%3Ccircle cx='12' cy='12' r='10' /%3E%3Crect x='9' y='9' width='6' height='6' rx='1' /%3E",
    "calendar": "%3Cpath d='M8 2v4' /%3E%3Cpath d='M16 2v4' /%3E%3Crect width='18' height='18' x='3' y='4' rx='2' /%3E%3Cpath d='M3 10h18' /%3E",
    "maximize-2": "%3Cpolyline points='15 3 21 3 21 9'/%3E%3Cpolyline points='9 21 3 21 3 15'/%3E%3Cline x1='21' x2='14' y1='3' y2='10'/%3E%3Cline x1='3' x2='10' y1='21' y2='14'/%3E",
    "minimize-2": "%3Cpolyline points='4 14 10 14 10 20'/%3E%3Cpolyline points='20 10 14 10 14 4'/%3E%3Cline x1='14' x2='21' y1='10' y2='3'/%3E%3Cline x1='3' x2='10' y1='21' y2='14'/%3E",
    "calculator": "%3Crect width='16' height='20' x='4' y='2' rx='2'/%3E%3Cline x1='8' x2='16' y1='6' y2='6'/%3E%3Cline x1='16' x2='16' y1='14' y2='18'/%3E%3Cpath d='M16 10h.01'/%3E%3Cpath d='M12 10h.01'/%3E%3Cpath d='M8 10h.01'/%3E%3Cpath d='M12 14h.01'/%3E%3Cpath d='M8 14h.01'/%3E%3Cpath d='M12 18h.01'/%3E%3Cpath d='M8 18h.01'/%3E",
    "file-text": "%3Cpath d='M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z'/%3E%3Cpath d='M14 2v4a2 2 0 0 0 2 2h4'/%3E%3Cpath d='M10 9H8'/%3E%3Cpath d='M16 13H8'/%3E%3Cpath d='M16 17H8'/%3E",   # 2026-11 に icons.css へ手で足されていたもの（作り直しで消えないように）
    "volume-2": "%3Cpath d='M11 5 6 9H2v6h4l5 4z' /%3E%3Cpath d='M16 9a5 5 0 0 1 0 6M19.4 18.4a9 9 0 0 0 0-12.8' /%3E",
    "volume-x": "%3Cpath d='M11 5 6 9H2v6h4l5 4z' /%3E%3Cpath d='m22 9-6 6M16 9l6 6' /%3E",
    "zoom-in": "%3Ccircle cx='11' cy='11' r='8' /%3E%3Cpath d='m21 21-4.3-4.3M11 8v6M8 11h6' /%3E",
    "zoom-out": "%3Ccircle cx='11' cy='11' r='8' /%3E%3Cpath d='m21 21-4.3-4.3M8 11h6' /%3E",
    "chevron-left": "%3Cpath d='m15 18-6-6 6-6' /%3E",
}


def main():
    src = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    out = ["/* tools/v2_icons_build.py が作る。手で直さない（index.html の Lucide アイコンから写したもの） */",
           ".ic { display:inline-block; width:1.15em; height:1.15em; vertical-align:-.2em; flex:none; background-color:currentColor; -webkit-mask:var(--ic) center / contain no-repeat; mask:var(--ic) center / contain no-repeat; margin-right:.35em; }"]
    for name in USE:
        m = re.search(r"^  (\.ic-%s \{ --ic:url\(.*?\); \})" % re.escape(name), src, re.M)
        if not m:
            raise SystemExit(f"index.html に .ic-{name} がありません")
        out.append(m.group(1))
    for name, body in EXTRA.items():
        out.append(f".ic-{name} {{ --ic:{SVG.format(body)}; }}")
    p = ROOT / "static" / "v2" / "icons.css"
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"{p.relative_to(ROOT)}：{len(USE) + len(EXTRA)} 個")


if __name__ == "__main__":
    main()
