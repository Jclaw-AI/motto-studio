"""本人への通知（自分が走らせた生成キューが完了したとき、アシストに質問して回答が返ってきたとき）。
通知は人ごとに P.PROJECTS_DIR/.notify/<ユーザー id>.jsonl に 1 行 1 件で積む（ユーザー登録なしのときは "_"）。
生成はサーバーのスレッドのほか別プロセス（コマンド）でも動くので、メモリではなくファイルにする。画面が数秒ごとに GET /api/notify?after=<id> で取りに来る。
"""
import fcntl
import json
import re
import time

from . import project as P

KEEP = 200                               # 1 人あたり残す件数


def _dir():
    d = P.PROJECTS_DIR / ".notify"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(user_id):
    uid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(user_id or "_"))[:64] or "_"
    return _dir() / f"{uid}.jsonl"


def _read(path):
    out = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    except FileNotFoundError:
        pass
    return out


def push(user_id, kind, title, body="", slug=None, **extra):
    """通知を 1 件積む。kind は video_done / video_failed / assist_done / assist_failed。失敗しても呼び出し元は止めない"""
    try:
        path = _path(user_id)
        with open(_dir() / ".lock", "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            items = _read(path)
            last = items[-1]["id"] if items else 0
            item = {"id": max(int(time.time() * 1000), last + 1), "at": P.now_iso(), "kind": kind, "title": title, "body": body, "slug": slug, **extra}
            items = (items + [item])[-KEEP:]
            tmp = path.with_suffix(".tmp")
            tmp.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8")
            tmp.replace(path)
        return item
    except Exception as e:
        print(f"[通知] 積めませんでした（{e}）", flush=True)
        return None


def since(user_id, after=None):
    """after より新しい通知と、最新の id。after が無ければ通知は返さず最新の id だけ（画面を開く前の分は出さない）"""
    items = _read(_path(user_id))
    last = items[-1]["id"] if items else 0
    if after is None:
        return {"items": [], "last": last}
    return {"items": [i for i in items if i["id"] > after][-20:], "last": last}
