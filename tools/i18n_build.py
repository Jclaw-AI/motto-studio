"""画面の文（locales/ui.ja.json）から、画面が読む static/v2/locales.js を作る。文を足したら・直したら必ず流す。
    python tools/i18n_build.py           作る
    python tools/i18n_build.py --check   作らずに、作ったものが locales/ と合っているかだけ確かめる（合わなければ終了コード 1）
"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
LOC = ROOT / "locales"
OUT = ROOT / "static" / "v2" / "locales.js"


def build():
    ui = {"ja": json.loads((LOC / "ui.ja.json").read_text(encoding="utf-8"))}
    return ("// locales/ui.ja.json から作る（画面は日本語だけ）。直接直さない\nwindow.V2_LOCALES = "
            + json.dumps(ui, ensure_ascii=False, separators=(",", ":")) + ";\n")


def main():
    body = build()
    if "--check" in sys.argv:
        if not OUT.is_file() or OUT.read_text(encoding="utf-8") != body:
            print("locales/ と合っていません（python tools/i18n_build.py を流してください）：" + str(OUT.relative_to(ROOT)))
            sys.exit(1)
        return
    OUT.write_text(body, encoding="utf-8")
    print(OUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
