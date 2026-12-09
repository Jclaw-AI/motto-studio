"""使っている人からの報告（不具合・改善したいこと）を集める。
保存先は AUTH_DIR/feedback/feedback.jsonl（1 行 1 件）と、添付画像 AUTH_DIR/feedback/<id>.<ext>。mock は projects_mock/ 側に分かれる。
1 件 = {id, at, user, name, kind, text, context{slug, view, beat, url, ua, screen, error}, image, status: open|doing|done, reply, replied_at, replied_by}"""
import json
import os
import re
import threading
import uuid

from . import auth as AUTH
from . import project as P

DIR = AUTH.AUTH_DIR / "feedback"
FILE = DIR / "feedback.jsonl"
KINDS = {"bug": "不具合", "improve": "改善したい", "hard": "使いにくい", "other": "その他"}
STATUS = {"open": "未対応", "doing": "対応中", "done": "対応済み"}
_lock = threading.RLock()


def _rows():
    if not FILE.exists():
        return []
    out = []
    for line in FILE.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def _write(rows):
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_name(f".feedback.{os.getpid()}.tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    os.replace(tmp, FILE)


def add(kind, text, context=None, user=None, image_bytes=None, image_ext=None):
    text = (text or "").strip()
    if not text:
        raise ValueError("内容を書いてください")
    kind = kind if kind in KINDS else "other"
    fid = uuid.uuid4().hex[:10]
    row = {"id": fid, "at": P.now_iso(), "user": (user or {}).get("id") if user else None, "name": (user or {}).get("name") if user else None,
           "kind": kind, "text": text[:4000], "context": {k: str(v)[:300] for k, v in (context or {}).items() if v not in (None, "")},
           "image": None, "status": "open", "reply": "", "replied_at": None, "replied_by": None}
    with _lock:
        DIR.mkdir(parents=True, exist_ok=True)
        if image_bytes and image_ext:
            (DIR / f"{fid}{image_ext}").write_bytes(image_bytes)
            row["image"] = f"{fid}{image_ext}"
        rows = _rows()
        rows.append(row)
        _write(rows)
    print(f"[報告] {row['name'] or row['user'] or '?'}（{KINDS[kind]}）: {text[:80]}", flush=True)
    return row


def list_rows(user=None, all_users=False):
    """管理者（all_users）は全部、それ以外は自分の分。新しい順"""
    rows = _rows()
    if not all_users:
        uid = (user or {}).get("id") if user else None
        rows = [r for r in rows if r.get("user") == uid]
    return list(reversed(rows))


def get(fid):
    return next((r for r in _rows() if r["id"] == fid), None)


def latest_version():
    """いま出ている版（CHANGELOG.json の releases の先頭）。対応の通知から更新履歴のその版へ飛ぶため"""
    try:
        rel = json.loads((P.ROOT / "CHANGELOG.json").read_text(encoding="utf-8")).get("releases") or []
        return rel[0]["version"] if rel else None
    except Exception:
        return None


def update(fid, status=None, reply=None, by=None):
    """状態・返事を変える。画面（管理者の報告一覧）とコマンド（python -m motto_studio feedback done …）の両方がここを通る。
    「対応済み」になったら報告した本人に「対応しました」と知らせ、通知のボタンで更新履歴のその版を開けるようにする。
    対応済みでないまま返事だけ変わったときは「返事が付きました」。自分の報告に自分で対応したときは知らせない"""
    with _lock:
        rows = _rows()
        r = next((x for x in rows if x["id"] == fid), None)
        if r is None:
            raise KeyError("その報告はありません")
        before = dict(r)
        if status in STATUS:
            r["status"] = status
        if reply is not None:
            r["reply"] = str(reply)[:2000]
            r["replied_at"] = P.now_iso()
            r["replied_by"] = (by or {}).get("name") if by else None
        _write(rows)
    _notify_reporter(before, r, by)
    return r


def _notify_reporter(before, r, by):
    if not r.get("user") or r["user"] == (by or {}).get("id"):
        return
    from . import notify as NT
    slug = (r.get("context") or {}).get("slug")
    lines = [x.strip() for x in (r.get("text") or "").splitlines() if x.strip()]
    lines = [x for x in lines if not re.match(r"^(エラーが出ました|AI アシストがエラーで止まりました|していた操作|直前に頼んだこと)：?$", x)] or lines   # 画面が自動で付ける前置きの行は飛ばす
    head = lines[0][:40] if lines else ""
    if r.get("status") == "done" and before.get("status") != "done":
        ver = latest_version()
        NT.push(r["user"], "feedback_done", "報告に対応しました", f"「{head}」" + (f"\n{r['reply'][:120]}" if r.get("reply") else ""), slug=slug, fid=r["id"], version=ver)
    elif r.get("reply") and r.get("reply") != before.get("reply"):
        NT.push(r["user"], "feedback_reply", "報告に返事が付きました", f"「{head}」\n{r['reply'][:120]}", slug=slug, fid=r["id"])


def counts():
    rows = _rows()
    return {"open": sum(1 for r in rows if r.get("status") == "open"), "doing": sum(1 for r in rows if r.get("status") == "doing"), "total": len(rows)}


def image_path(fid):
    r = get(fid)
    if not r or not r.get("image"):
        return None
    p = (DIR / r["image"]).resolve()
    return p if DIR.resolve() in p.parents and p.is_file() else None
