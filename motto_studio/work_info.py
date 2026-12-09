"""プロジェクト概要（タイトル・あらすじ・ジャンルなど。項目ごとにワンクリックでコピーできる）。
WRITER のモデル（OpenAI 互換 API）が原作と作品の情報を読んで書き、project["work_info"] に残す。画面のタブ「プロジェクト概要」とコマンド work-info が同じ関数を呼ぶ"""
import json
import re
import time
from pathlib import Path

from . import project as P

WRITER = {"provider": "openai", "model": "gpt-6.1-terra", "effort": "medium"}   # 書くモデル（長い原作を読めるもの）
PROMPT = Path(__file__).resolve().parent.parent / "templates" / "work_info_prompt.md"
FIELDS = ("title", "catch", "synopsis", "synopsis_long", "genre", "tags", "characters", "setting")   # 項目（画面の並びと同じ）
ORIGINAL_MAX = 200000                                                     # 原作をそのまま渡す上限（字）。超えたら頭と終わりを渡す
STALE_SEC = 900                                                           # 15 分を超えた「作っています」は止まったとみなす（サムネイルと同じ）


def genres():
    from . import rulepack
    return list(rulepack.GENRES) + ["青春"]                               # ジャンルの選択肢＝新しく作る作品の 14 ジャンル＋青春（成長「一歩踏み出せるか」の話。概要の表示だけで、生成のジャンルには足さない）


def state(project):
    w = project.get("work_info")
    return w if isinstance(w, dict) else {}


def running(project):
    w = state(project)
    return w.get("status") == "running" and time.time() - float(w.get("started_at") or 0) < STALE_SEC


def _to_title(pj, w):
    """概要のタイトルが埋まったら作品の題名（画面の上）もそれにする"""
    if w.get("title"):
        pj["title_ja"] = w["title"]


def blanks(project):
    """まだ空の項目（「AI で記入」はここだけを埋める）"""
    w = state(project)
    return [k for k in FIELDS if not w.get(k)]


def _filled(project):
    """埋まっている項目（人が書いた・前に書いた分）。モデルに渡して、そろえて書かせる"""
    w = state(project)
    rows = []
    for k in FIELDS:
        v = w.get(k)
        if not v:
            continue
        if k == "tags":
            v = "、".join(v)
        elif k == "characters":
            v = " / ".join(f"{c['name']}（{c.get('role') or ''}）{c.get('note') or ''}" for c in v)
        rows.append(f"- {k}：{v}")
    return "\n".join(rows) or "（まだありません）"


def _info(project):
    """作品の情報（題名・構想・ログライン・あらすじ・ジャンル・人物・舞台・各話の要約）を日本語の箇条書きに"""
    st = project.get("settings") or {}
    rows = [f"- 今の題名：{project.get('title_ja') or project['slug']}"]
    for key, ja in (("concept_ja", "構想"), ("logline_ja", "ログライン"), ("synopsis_ja", "あらすじ"), ("world_ja", "世界観")):
        if (project.get(key) or "").strip():
            rows.append(f"- {ja}：{project[key].strip()}")
    if st.get("genres"):
        rows.append(f"- 設定のジャンル：{'・'.join(st['genres'])}")
    for a in project["assets"].get("characters", []):
        desc = " ".join(x for x in (a.get("role_ja"), a.get("personality_ja")) if x)
        rows.append(f"- 人物 {a.get('name_ja') or a['id']}：{desc}".rstrip("："))
    for a in project["assets"].get("locations", []):
        rows.append(f"- 舞台 {a.get('name_ja') or a['id']}")
    eps = project.get("episodes") or []
    rows.append(f"- 話数：{len(eps)}")
    for ep in eps[:30]:
        if (ep.get("summary_ja") or "").strip():
            rows.append(f"- 第 {ep.get('n')} 話 {ep.get('title_ja') or ''}：{ep['summary_ja'].strip()[:300]}")
    return "\n".join(rows)


def _original(slug):
    text = P.original_text(slug).strip()
    if len(text) <= ORIGINAL_MAX:
        return text or "（原作はありません。作品の情報だけで書いてください）"
    head, tail = text[:ORIGINAL_MAX - 30000], text[-30000:]             # 長い原作：頭の大部分と終わり（全体の筋をつかむため）
    return f"{head}\n\n（……原作が長いので途中を省きました……）\n\n{tail}"


def build_prompt(project):
    return (PROMPT.read_text(encoding="utf-8").replace("{genres}", "・".join(genres()))
            .replace("{filled}", _filled(project)).replace("{info}", _info(project)).replace("{original}", _original(project["slug"])))


def _text(v, limit):
    return re.sub(r"\s+\n", "\n", str(v or "")).strip()[:limit]


def clean(raw):
    """モデルの答え（JSON）を項目の形にそろえる。知らない項目は捨て、ジャンルは一覧に無ければ空"""
    s = (raw or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("答えに JSON がありません")
    d = json.loads(s[i:j + 1])
    tags = d.get("tags") or []
    if isinstance(tags, str):
        tags = re.split(r"[、,，\s]+", tags)
    chars = []
    for c in d.get("characters") or []:
        if isinstance(c, dict) and _text(c.get("name"), 40):
            chars.append({"name": _text(c.get("name"), 40), "role": _text(c.get("role"), 60), "note": _text(c.get("note"), 200)})
    g = _text(d.get("genre"), 30)
    out = {"title": _text(d.get("title"), 80), "catch": _text(d.get("catch"), 120), "synopsis": _text(d.get("synopsis"), 400),
           "synopsis_long": _text(d.get("synopsis_long"), 1200), "genre": g if g in genres() else "",
           "tags": [t for t in (_text(x, 30).lstrip("#") for x in tags) if t][:8], "characters": chars[:10], "setting": _text(d.get("setting"), 300)}
    if not (out["title"] and out["synopsis"]):
        raise ValueError("題名かあらすじが空です")
    return out


def _mock(project):
    """mock：作品の情報から仮の概要を作る（モデルは呼ばない）"""
    time.sleep(1.5)
    st = project.get("settings") or {}
    g = next((x for x in st.get("genres") or [] if x in genres()), genres()[0])
    return {"title": project.get("title_ja") or project["slug"], "catch": (project.get("logline_ja") or "（疑似）ひとことで")[:60],
            "synopsis": (project.get("synopsis_ja") or project.get("logline_ja") or "（疑似）あらすじ")[:150],
            "synopsis_long": project.get("synopsis_ja") or "（疑似）長いあらすじ", "genre": g, "tags": ["疑似", "試験"],
            "characters": [{"name": a.get("name_ja") or a["id"], "role": a.get("role_ja") or "", "note": (a.get("personality_ja") or "")[:30]}
                           for a in project["assets"].get("characters", [])[:6]],
            "setting": "（疑似）舞台"}


def generate(slug, report=lambda m: None):
    """AI（WRITER）に概要を書かせ、project["work_info"] の空欄だけに入れる（埋まっている項目は変えない）。戻り値は入れた項目"""
    from . import auth as _AUTH
    from . import generation as F
    from . import llm as L
    started = time.time()

    def mark(status, error=None):
        def f(pj):
            w = state(pj)
            w["status"], w["error"] = status, error
            w["started_at"] = started if status == "running" else None
            pj["work_info"] = w
        P.update_fresh(slug, f)

    mark("running")
    try:
        project = P.load(slug)
        if F.MODE == "mock":
            fields, by = _mock(project), "mock"
        else:
            report(f"原作を {WRITER['model']} で読んで、概要を書いています")
            res = L.complete("text.work_info", build_prompt(project), slug=slug, timeout=900, override=WRITER)
            fields, by = clean(res.text), WRITER["model"]

        put_keys = []

        def put(pj):
            w = state(pj)
            put_keys[:] = [k for k in FIELDS if not w.get(k) and fields.get(k)]   # 書いている間に人が埋めた項目も変えない
            w.update({k: fields[k] for k in put_keys})
            if "title" in put_keys:
                _to_title(pj, w)
            w.update({"status": None, "error": None, "started_at": None, "by": by, "updated_at": P.now_iso(), "seconds": int(time.time() - started)})
            pj["work_info"] = w
        P.update_fresh(slug, put)
        try:
            P.log_activity(slug, "プロジェクト概要ができた", fields.get("title", ""), user=_AUTH.current(), source="生成")
        except Exception:
            pass
        report(f"プロジェクト概要の空欄 {len(put_keys)} 項目を埋めました")
        return {k: fields[k] for k in put_keys}
    except Exception as e:
        mark("failed", str(e)[:300])
        raise


def save(slug, patch):
    """画面で直した項目を保存する（知らない項目は捨てる）"""
    def f(pj):
        w = state(pj)
        for k in FIELDS:
            if k not in patch:
                continue
            v = patch[k]
            if k == "tags":
                v = [t for t in (_text(x, 30).lstrip("#") for x in (v if isinstance(v, list) else re.split(r"[、,，\n]+", str(v or "")))) if t][:8]
            elif k == "characters":
                v = [{"name": _text(c.get("name"), 40), "role": _text(c.get("role"), 60), "note": _text(c.get("note"), 200)}
                     for c in (v or []) if isinstance(c, dict) and _text(c.get("name"), 40)][:10]
            else:
                v = _text(v, 1200)
            w[k] = v
        w["edited_at"] = P.now_iso()
        pj["work_info"] = w
        if "title" in patch:
            _to_title(pj, w)
    P.update_fresh(slug, f)
    return state(P.load(slug))
