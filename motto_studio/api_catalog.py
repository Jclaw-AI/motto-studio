"""画面が使う API の一覧（画面の権限の中の全部の機能を、外の AI ツールから MCP で使えるようにするため）。

MCP の api_catalog が返す。手で書かず、server.py と motto_studio/routes/ から読み取って作る（機能を足せば一覧にも自動で入る）。
各項目：{method, path, note, area, admin}
  path の {slug}＝作品の id、{n}＝ビートの番号、{id}＝ジョブなどの id、{aid}＝素材の id
  note＝そのコードの横にある説明（日本語）
権限は呼んだ人（トークンの持ち主）のもの。画面でできないことは API でもできない（サーバーが確かめる）。
"""
import functools
import inspect
import pathlib
import re

SRC = pathlib.Path(__file__).resolve().parent / "server.py"
SUBS = [(r"([a-z][a-z0-9_]*)", "{slug}"), (r"(\d+)", "{n}"), (r"([0-9a-f]+)", "{id}"),
        (r"([a-z][a-z0-9_]*(?::[a-z0-9_]+)?)", "{aid}")]
SKIP = ("/api/login", "/api/logout", "/api/signup")         # ログイン・ログアウト・新規登録は出さない


def _note(line):
    i = line.find("#")
    if i < 0:
        return ""
    t = line[i + 1:].strip()
    return t[:220]


def _tmpl(rx):
    """r"^/api/project/([a-z][a-z0-9_]*)/sent$" → "/api/project/{slug}/sent"（形にできなければ None）"""
    p = rx.lstrip("^").rstrip("$")
    for a, b in SUBS:
        p = p.replace(a, b, 1) if b == "{slug}" else p.replace(a, b)
        if b == "{slug}":
            p = p.replace(a, "{slug2}")
    p = p.replace("{slug2}", "{slug}")
    return None if any(c in p for c in "()[]*+?|\\") else p


def _area(path):
    if path.startswith("/api/project/"):
        return "project"
    if path.startswith(("/api/admin", "/api/users")):
        return "admin"
    if path.startswith("/api/v1/"):
        return "v1"
    if path.startswith("/api/account"):
        return "account"
    return "general"


PAGES = [SRC.parent.parent / "static" / "index.html", SRC.parent.parent / "static" / "v2" / "admin.html", SRC.parent.parent / "static" / "v2" / "account.html"]


def _balanced(text, i):
    """text[i] が { のとき、対応する } までを返す（文字列の中の括弧は数えない）"""
    depth, q = 0, None
    for j in range(i, min(len(text), i + 900)):
        c = text[j]
        if q:
            if c == q and text[j - 1] != "\\":
                q = None
            continue
        if c in "'\"`":
            q = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[i:j + 1]
    return None


@functools.lru_cache(maxsize=1)
def _pages():
    return [p.read_text(encoding="utf-8") for p in PAGES if p.exists()]


def ui_example(path):
    """画面のコードで、この口を呼んでいる所の 2 つ目の引数（{method, body} か本文）を返す。呼び方が何通りもあれば（BGM の 曲を選ぶ・区間の役目・自動 など）重ならないものを「 | 」でつなぐ。無ければ ""。"""
    if path.startswith("/api/project/{slug}"):
        rx = re.compile(r"/api/project/\$\{[^}]+\}" + re.escape(path[len("/api/project/{slug}"):]) + r"[`?]")
    else:
        rx = re.compile(re.escape(re.sub(r"\{[a-z]+\}", "\x00", path)).replace("\\x00", "[^`'\"]+?") + r"[`'\"?]")
    found = []                                                           # 画面に出てくる順の、重ならない呼び方
    for src in _pages():
        for m in rx.finditer(src):
            k = src.find(",", m.end(), m.end() + 400)
            if k < 0:
                continue
            k2 = k + 1
            while k2 < len(src) and src[k2] in " \n\t":
                k2 += 1
            if k2 < len(src) and src[k2] == "{":
                obj = _balanced(src, k2)
                if obj and obj.strip() not in ("{quiet}", "{quiet: true}"):
                    one = re.sub(r"\s+", " ", obj)[:400]
                    if one not in found:
                        found.append(one)
    return " | ".join(found)[:1200]


@functools.lru_cache(maxsize=1)
def catalog():
    out, seen = [], set()

    def add(method, path, note=""):
        if not path or path in SKIP or (method, path) in seen:
            return
        seen.add((method, path))
        out.append({"method": method, "path": path, "note": note, "area": _area(path), "admin": _area(path) == "admin"})

    fn = ""
    for line in SRC.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^    def ([a-zA-Z_]+)\(", line)
        if m:
            fn = m.group(1)
        get_side = fn in ("_do_GET", "do_GET", "_canvas_file")
        for p in re.findall(r'u\.path == "(/api/[^"]+)"', line):
            add("GET" if get_side else "POST", p, _note(line))
        for grp in re.findall(r'u\.path in \(([^)]*)\)', line):
            for p in re.findall(r'"(/api/[^"]+)"', grp):
                add("GET" if get_side else "POST", p, _note(line))
        for rx in re.findall(r're\.match\(r"(\^/api/[^"]+)"', line):
            t = _tmpl(rx)
            if t and t != "/api/project/{slug}":
                add("GET" if get_side else "POST", t, _note(line))
            elif t == "/api/project/{slug}" and get_side and rx.endswith("$"):
                add("GET", t, _note(line) or "作品の全部（画面が使う形）")
        if fn in ("_project_post", "_assist") or (not get_side and "action ==" in line):
            for a in re.findall(r'action == "(/[a-z0-9_/]+)"', line):
                add("POST", "/api/project/{slug}" + a, _note(line))
            for grp in re.findall(r'action in \(([^)]*)\)', line):
                for a in re.findall(r'"(/[a-z0-9_/]+)"', grp):
                    add("POST", "/api/project/{slug}" + a, _note(line))
    from . import routes as R
    R._load()
    for method, rx, func, adm in R._ROUTES:
        pat = rx.pattern
        path = re.sub(r"\(\?P<slug>[^)]*\)", "{slug}", pat)
        path = re.sub(r"\(\?P<([a-z_]+)>[^)]*\)", r"{\1}", path).lstrip("^").rstrip("$").replace("\\.", ".")
        if not path.startswith("/api") or any(c in path for c in "()[]*+?|\\"):
            continue
        doc = (inspect.getdoc(func) or "").splitlines()
        add(method, path, doc[0][:220] if doc else "")
        if adm and out and out[-1]["path"] == path:
            out[-1]["admin"] = True
    for e in out:
        e["ui_example"] = ui_example(e["path"])
    out.sort(key=lambda e: (e["area"] != "project", e["area"], e["path"], e["method"]))
    return out


def find(query="", area=None, limit=400):
    """一覧を絞る：query は path・説明に含まれる文字（空白で区切るとすべてを含むもの）"""
    words = [w.lower() for w in (query or "").split()]
    res = [e for e in catalog() if (not area or e["area"] == area) and all(w in (e["path"] + " " + e["note"]).lower() for w in words)]
    return res[:limit]
