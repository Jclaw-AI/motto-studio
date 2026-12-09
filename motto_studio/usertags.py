"""作品のタグ（ユーザーごと・本人にしか見えない）。共有の機能とは別に、自分で分かりやすいようにタグを付け、タグ別に並べ替えられる。
他のユーザーからは分からない。
置き場所は AUTH_DIR/usertags/<ユーザー id>.json＝{"tags": {slug: [タグ…]}, "names": [作ったタグの名前…]}（ログインなしは "_"）。作品の project.json には書かない"""
import fcntl
import json
import re

from . import auth as AUTH

MAX_TAGS = 10          # 1 作品に付けられるタグの数
MAX_LEN = 20           # タグ 1 つの長さ


def _dir():
    d = AUTH.AUTH_DIR / "usertags"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(uid):
    uid = re.sub(r"[^A-Za-z0-9_.-]", "_", uid or "_")
    return _dir() / f"{uid}.json"


def load(uid):
    p = _path(uid)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    return {"tags": dict(d.get("tags") or {}), "names": list(d.get("names") or [])}


def clean(tags):
    out = []
    for t in tags or []:
        t = re.sub(r"\s+", " ", str(t)).strip()[:MAX_LEN]
        if t and t not in out:
            out.append(t)
    return out[:MAX_TAGS]


def set_tags(uid, slug, tags):
    """その作品に付けるタグを丸ごと置き換える。新しい名前は names に足す（外しても名前は残り、次に選べる）"""
    tags = clean(tags)
    p = _path(uid)
    with open(_dir() / ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        d = load(uid)
        if tags:
            d["tags"][slug] = tags
        else:
            d["tags"].pop(slug, None)
        for t in tags:
            if t not in d["names"]:
                d["names"].append(t)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    return tags


def _write(uid, d):
    p = _path(uid)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def add_name(uid, name):
    """タグの名前だけを作る（まだどの作品にも付けない）"""
    name = (clean([name]) or [None])[0]
    if not name:
        raise ValueError("タグの名前を書いてください")
    with open(_dir() / ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        d = load(uid)
        if name not in d["names"]:
            d["names"].append(name)
        _write(uid, d)


def rename(uid, old, new):
    """タグの名前を変える。付けてある作品のタグも全部変わる。同じ名前がすでにあれば 1 つにまとめる"""
    new = (clean([new]) or [None])[0]
    if not new:
        raise ValueError("新しい名前を書いてください")
    with open(_dir() / ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        d = load(uid)
        if old not in d["names"]:
            raise KeyError("そのタグはありません")
        names = []
        for n in d["names"]:
            n = new if n == old else n
            if n not in names:
                names.append(n)
        d["names"] = names
        for s in list(d["tags"]):
            tags = []
            for t in d["tags"][s]:
                t = new if t == old else t
                if t not in tags:
                    tags.append(t)
            d["tags"][s] = tags
        _write(uid, d)


def forget_name(uid, name):
    """タグの名前を消す（全作品から外す）"""
    p = _path(uid)
    with open(_dir() / ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        d = load(uid)
        d["names"] = [n for n in d["names"] if n != name]
        for s in list(d["tags"]):
            d["tags"][s] = [t for t in d["tags"][s] if t != name]
            if not d["tags"][s]:
                d["tags"].pop(s)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
