"""BGM の書庫。BGM を生成するのではなく、手元にある曲から場面や状況に合わせて選んで使う。
利用条件を確かめたフリー BGM の曲を台帳つきで置き、作品の BGM のそろい（役目ごとに 1 曲）を書庫から選ぶ。
・曲を入れる：管理者の API（POST /api/admin/bgm_library）で曲ファイルと情報（サイト・id・役目・ジャンル）を送る。
  曲は自分で配布元の利用規約を確かめて用意する（自動収集を禁じているサイトもある）。
・SITES は曲の出どころ（サイト名・規約の URL）。画面に出典として出し、知らないサイトの曲は入れない。
・タグは甘茶の音楽工房の分類に合わせる（イメージ 16 → 役目、ジャンル 17）"""
import hashlib
import json
import os
import re
import shutil
import threading
from pathlib import Path

from . import project as P

DIR = Path(os.environ.get("MOTTO_BGM_LIBRARY") or Path(os.environ.get("MOTTO_AUTH_DIR") or P.ROOT).expanduser() / "bgm_library").expanduser()   # 書庫の置き場（Docker では MOTTO_AUTH_DIR＝/data＝消えない所。git に入れない）
MIN_SEC = 60                                                            # これより短い曲（ジングル）は入れない
MAX_BYTES = 40 * 1024 * 1024                                            # 1 曲の上限（送る口の大きさの上限にも使う）

SITES = {                                                               # 曲の出どころ（表示名・サイト・利用規約の URL）。ここにないサイトの曲は入れない
    "amacha": {"ja": "甘茶の音楽工房", "url": "https://amachamusic.chagasi.com/", "terms": "https://amachamusic.chagasi.com/terms.html"},
    "opentracks": {"ja": "OpenTracks", "url": "https://opentracks.com/", "terms": "https://opentracks.com/help/articles/license/"},
}

AMACHA_ROLE = {                                                         # 甘茶のイメージ 16 → 役目（希望とメインテーマは対応する分類が無い）
    "明るい": "bright", "コミカル": "comical", "おしゃれ": "romance", "ほのぼの": "daily", "癒し": "daily", "幻想的": "fantasy",
    "しみじみ": "nostalgic", "悲しい": "sad", "暗い": "dark", "シリアス": "tense", "不気味": "scary", "怪しい": "mystery",
    "大人な雰囲気": "romance", "雄大": "triumph", "激しい": "conflict", "疾走感": "chase",
}
NEAR = {"hope": ["triumph", "bright"]}                                  # 書庫に直接の曲が無い役目は近い役目の曲から（希望＝雄大・明るい）。theme（メインテーマ）は書庫全体から選ぶ
GENRES = ["オーケストラ", "アンサンブル", "ピアノ", "オルゴール", "現代音楽・ミニマル", "シネマティック", "ファンタジー", "イージーリスニング",
          "ニューエイジ", "和風・アジア", "ヒーリング", "アンビエント", "ジャズ", "ポップ", "テクノ・エレクトロ", "ダークテクノ", "サウンドトラック"]   # 甘茶のジャンル 17 をそのまま

_lock = threading.Lock()


def audio_dir():
    return DIR / "audio"


def _ledger_file():
    return DIR / "library.json"


def load():
    """台帳 {"tracks": {id: 曲}}（無ければ空）"""
    try:
        return json.loads(_ledger_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"tracks": {}}


def _save(led):
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = _ledger_file().with_name(f".library.{os.getpid()}.{threading.get_ident()}.json")   # 一時ファイルはプロセスごとの別名
    tmp.write_text(json.dumps(led, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_ledger_file())


def update(fn):
    """台帳を読み → fn(led) → 書く（1 つずつ）。fn の返り値を返す"""
    with _lock:
        led = load()
        out = fn(led)
        _save(led)
        return out


def tracks():
    return load().get("tracks") or {}


def file_of(tid):
    """曲 id → 書庫の中の音のファイル（無い・おかしな id は None）"""
    if not re.fullmatch(r"[a-z]+-[A-Za-z0-9_.-]+", tid or ""):
        return None
    f = audio_dir() / f"{tid}.mp3"
    return f if f.is_file() else None


def sha1_of(path: Path):
    h = hashlib.sha1()
    with open(path, "rb") as fp:
        for b in iter(lambda: fp.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _clean_meta(meta):
    """曲の情報を確かめて整える（おかしければ ValueError）"""
    site = str(meta.get("site") or "")
    if site not in SITES:
        raise ValueError(f"サイトが読めません（{site}）")
    tid = str(meta.get("id") or "")
    if not tid.startswith(site + "-") or not re.fullmatch(r"[a-z]+-[A-Za-z0-9_.-]+", tid):
        raise ValueError(f"曲の id がおかしい（{tid}）")
    roles = [r for r in meta.get("roles") or [] if isinstance(r, str) and re.fullmatch(r"[a-z_]+", r)]
    if not roles:
        raise ValueError("役目がありません")
    return {"id": tid, "site": site, "title": str(meta.get("title") or tid)[:200], "author": str(meta.get("author") or "")[:100],
            "page": str(meta.get("page") or "")[:500], "roles": roles, "site_tags": [str(x)[:40] for x in meta.get("site_tags") or []][:40],
            "genres": [g for g in meta.get("genres") or [] if g in GENRES], "got_at": str(meta.get("got_at") or P.now_iso()),
            "license": str(meta.get("license") or "")[:200]}


def measure(path: Path):
    """機械で測る：長さ・平均の大きさ・点検（music.check：低音ばかり・途中の無音）"""
    from . import ffmpeg_utils as FF
    from . import music as MU
    try:
        dur = round(float(FF.probe(path).get("format", {}).get("duration") or 0), 1)
    except Exception:
        dur = 0.0
    return {"seconds": dur, "mean_db": MU._mean_db(path), "check": MU.check(path) if dur >= MIN_SEC else None}


def add(meta, src: Path, move=False):
    """曲を書庫に入れる（同じ id か同じ中身があれば入れない）。返り値 ("added"|"same"|"short", id)。move＝元のファイルを動かす"""
    m = _clean_meta(meta)
    src = Path(src)
    if src.stat().st_size > MAX_BYTES:
        raise ValueError("曲のファイルが大きすぎます")
    sha = sha1_of(src)
    have = tracks()
    if m["id"] in have or any(t.get("sha1") == sha for t in have.values()):
        return "same", m["id"]
    ms = measure(src)
    if ms["seconds"] < MIN_SEC:
        return "short", m["id"]
    audio_dir().mkdir(parents=True, exist_ok=True)
    dest = audio_dir() / f"{m['id']}.mp3"
    if src.suffix.lower() == ".mp3":
        (shutil.move if move else shutil.copyfile)(str(src), str(dest))
    else:                                                               # mp3 でない物は mp3 にする（書庫は mp3 だけ）
        import subprocess
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-c:a", "libmp3lame", "-b:a", "320k", str(dest)], check=True, timeout=300, capture_output=True)
        if move:
            src.unlink()
    rec = {**m, **ms, "sha1": sha, "uses": 0, "added_at": P.now_iso()}

    def f(led):
        led.setdefault("tracks", {})[m["id"]] = rec
    update(f)
    return "added", m["id"]


def remove(tid):
    """曲を書庫から外す（台帳と音のファイル）"""
    def f(led):
        return led.get("tracks", {}).pop(tid, None)
    got = update(f)
    fl = file_of(tid)
    if fl:
        fl.unlink()
    return bool(got)


def public(t):
    """画面と API に出す形"""
    return {k: t.get(k) for k in ("id", "site", "title", "author", "page", "roles", "genres", "seconds", "check", "uses")} | {"site_ja": SITES.get(t.get("site"), {}).get("ja", "")}


# ---------- 選ぶ ----------

def usable(t):
    return not t.get("check") and (t.get("seconds") or 0) >= MIN_SEC and file_of(t["id"])


def candidates(role, exclude=()):
    """役目の候補（使った数の少ない順）。書庫にその役目の曲があればその中から、無ければ NEAR の役目、それも無い役目（メインテーマ・FW が決めた役目）は書庫全体。
    どの範囲から選ぶかは exclude（使用中の曲）を除く前に決める（その役目の曲を使い切っても、ほかの気分の曲に広げない。広げると、雄大の選び直しで悲しい曲が選ばれてしまう）"""
    all_t = [t for t in tracks().values() if usable(t)]
    pool = all_t
    for rs in ([role], NEAR.get(role) or []):
        got = [t for t in all_t if set(t.get("roles") or []) & set(rs)]
        if got:
            pool = got
            break
    return sorted((t for t in pool if t["id"] not in exclude), key=lambda t: (t.get("uses") or 0, t["id"]))


PICK_MAX = 40                                                           # 1 つの役目でアシストに見せる候補の数（使った数の少ない順）〔案〕


def _cand_line(t):
    return f"- {t['id']}｜{t['title']}｜{'・'.join(t.get('genres') or []) or '（ジャンルなし）'}｜{int(t.get('seconds') or 0)} 秒" + (f"｜サイトのタグ：{'・'.join(t['site_tags'][:8])}" if t.get("site_tags") else "")


def pick(pj, roles, specs=None, exclude=(), slug=None):
    """役目ごとに書庫から 1 曲を選ぶ。返り値 {役目: 曲 id}（候補が無い役目は入れない）。
    アシスト（judge の送り先）に作品の概要・役目ごとの候補（と FW の段が書いた曲の指定があればそれ）を送り、作品として 1 つの音に聞こえるようにそろえて選ばせる。
    同じ曲を 2 つの役目に使わない。答えに無い・候補に無い曲は、使った数の少ない候補で埋める"""
    from . import judge as JG
    from . import music as MU
    used, cands = set(exclude), {}
    for r, _ja in roles:
        cands[r] = candidates(r, exclude)[:PICK_MAX]
    if not any(cands.values()):
        return {}
    ans = {}
    if not MU._is_mock():
        rj = dict(roles)
        parts = []
        for r, ja in roles:
            sp = (specs or {}).get(r) or {}
            parts.append(f"## {r}（{ja}）" + (f"\n曲の指定：{sp['tags']}" if sp.get("tags") else "") + "\n" + ("\n".join(_cand_line(t) for t in cands[r]) or "（候補なし）"))
        text = (MU._skill_part("書庫から選ぶ").split("</roles>", 1)[-1].strip() + "\n\n【作品】\n" + MU._work_info(pj) + "\n\n【役目ごとの候補（id｜曲名｜ジャンル｜長さ）】\n"
                + "\n\n".join(parts) + "\n\n上の決まりに従い、役目ごとに候補から 1 曲を選び、次の JSON だけで答えてください（説明の文は書かない。同じ曲を 2 つの役目に選ばない）：\n"
                + "{" + ", ".join(f'"{r}": "<曲の id>"' for r in rj) + "}")
        try:
            ans = MU._json_in(JG._ask(text, kind="bgm_pick", slug=slug or pj.get("slug"), timeout=600))
        except Exception as e:
            print(f"[BGM 書庫] 選ぶ答えが読めませんでした（{e}）。使った数の少ない曲で埋めます", flush=True)
            ans = {}
    out = {}
    for r, _ja in roles:
        ids = {t["id"] for t in cands[r]}
        tid = ans.get(r) if isinstance(ans, dict) else None
        if tid not in ids or tid in used:
            tid = next((t["id"] for t in cands[r] if t["id"] not in used), None)
        if tid:
            out[r] = tid
            used.add(tid)
    return out


def install(slug, role, tid):
    """書庫の曲を作品のそろい（bgm/set/<役目>.mp3）に置く：頭と終わりの無音・頭の小さい所を切る（music._trim）。台帳の使った数を 1 足す。返り値 出典 {site, id, title, author, page}"""
    from . import music as MU
    src = file_of(tid)
    t = tracks().get(tid)
    if not src or not t:
        raise ValueError("書庫にその曲がありません")
    d = MU.set_dir(slug)
    d.mkdir(parents=True, exist_ok=True)
    MU._trim(src, d / f"{role}.mp3")

    def f(led):
        x = led.get("tracks", {}).get(tid)
        if x:
            x["uses"] = int(x.get("uses") or 0) + 1
    update(f)
    return {"site": t["site"], "site_ja": SITES[t["site"]]["ja"], "id": tid, "title": t["title"], "author": t.get("author") or "", "page": t.get("page") or ""}
