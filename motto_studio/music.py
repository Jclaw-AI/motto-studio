"""作品ごとの BGM のそろい（どの場面にも当てられるように、役目ごとに 1 曲を最初にそろえる）
①曲の指定：アシスト（AI を 1 回。スキル templates/skills/bgm）が原作の世界観から 16 の役目それぞれの指定を書く → project["bgm_set"]["tracks"][役目]
②曲を作る：BGM のサービス（管理画面の MOTTO_MUSIC_URL。/v1/music/generations の形）に 1 曲ずつ頼み、頭と終わりの無音を切って 作品/bgm/set/<役目>.mp3。
  サービスが無ければ作らず、手持ちの曲（bgm_library）を当てる
③区間に当てる：各話の動画ができたら、アシストが気持ちの変わるビートで区間を切り、区間ごとに役目か none を選ぶ → project["short_bgm"][話] = {"auto": {"ranges": [{from, role}]}, vol, loop}
   混ぜるのは shot.make_bgm（区間の切れ目で曲を重ねて切り替える。segments）
画面とコマンドは同じ関数を呼ぶ（start・assign_start・set_role・state）"""
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from . import project as P

ROLES = [                               # 役目（固定の 16。順番は画面の並び）。中身の説明の正本はスキル templates/skills/bgm/SKILL.md
    ("theme", "メインテーマ"), ("daily", "日常"), ("bright", "明るい"), ("comical", "コミカル"),
    ("nostalgic", "しみじみ"), ("sad", "悲しい"), ("romance", "恋・大人の雰囲気"), ("tense", "シリアス・緊張"),
    ("dark", "暗い・重い"), ("scary", "不気味・怖い"), ("mystery", "怪しい・謎"), ("conflict", "激しい・対決"),
    ("chase", "疾走感"), ("triumph", "雄大・逆転"), ("hope", "希望・決意"), ("fantasy", "幻想的"),
]
ROLE_JA = dict(ROLES)
NONE = "none"                           # 音楽なし


def roles_of(pj):
    """作品の役目 [(キー, 日本語名)]：FW の bgm.roles があればそれ、無ければ ROLES（16）。曲の指定・そろい・区間の当て・画面の並びはこれを読む"""
    from . import framework as FW
    return FW.bgm_roles(pj)
SET_PREFIX = "set/"                     # そろいの曲の rel（作品の bgm/set/<役目>.mp3。shot.bgm_file が読む）
SECONDS = 180                           # 1 曲の長さ
KEYS = [f"{r} {q}" for q in ("major", "minor") for r in ("C", "C#", "Db", "D", "D#", "Eb", "E", "F", "F#", "Gb", "G", "G#", "Ab", "A", "A#", "Bb", "B")]
SKILL = P.ROOT / "templates" / "skills" / "bgm" / "SKILL.md"
MUSIC_MODEL = os.environ.get("MOTTO_MUSIC_MODEL", "ace-step-1.5-xl-sft")   # BGM のサービスに頼むモデル名
POLL_SEC = 5
GEN_TIMEOUT = 6 * 3600                  # 受付の順番待ち（動画と同じ列）を含めて諦めるまでの秒数〔案〕

_lock = threading.Lock()
_working = set()                        # (slug, "set") / (slug, "assign", ep)
_err = {}                               # (slug, "assign", ep) → 失敗の文
_redoing = {}                           # slug → 1 曲だけ作り直している役目（画面の BGM タブに出す）
_redo_at = {}                           # slug → 作り直しを始めた時刻（画面の進捗バー）
_redo_took = [90]                       # 前回の作り直しにかかった秒数（進捗バーの予想時間。初めは画面の文「1〜2 分」に合わせた 90 秒〔案〕）


def set_dir(slug):
    return P.PROJECTS_DIR / slug / "bgm" / "set"


def track_file(slug, role):
    f = set_dir(slug) / f"{role}.mp3"
    return f if f.is_file() else None


def working(slug, *key):
    with _lock:
        return (slug, *key) in _working


def _is_mock():
    from . import generation as F
    return F.MODE == "mock"


def _skill_part(title):
    """スキルの「## title」の節と役目の一覧（<roles>）を返す（送る文の決まりの正本はスキルだけ）"""
    text = SKILL.read_text(encoding="utf-8")
    roles = re.search(r"<roles>.*?</roles>", text, re.S).group(0)
    m = re.search(r"^## " + re.escape(title) + r".*?(?=^## |\Z)", text, re.S | re.M)
    return roles + "\n\n" + (m.group(0).strip() if m else "")


def skill_part_for(pj, title):
    """_skill_part の、作品の役目（roles_of）にそろえた形：FW が bgm.roles で役目を決めていれば、<roles> をその一覧にし、「16 の役目」をその数にする（書かなければ _skill_part のまま）"""
    part, roles = _skill_part(title), roles_of(pj)
    if roles == list(ROLES):
        return part
    return re.sub(r"<roles>.*?</roles>", lambda _m: "<roles>\n" + "\n".join(f"- {r}：{ja}" for r, ja in roles) + "\n</roles>", part, flags=re.S).replace(f"{len(ROLES)} の役目", f"{len(roles)} の役目")


def _json_in(txt):
    """答えの文の中の最初の { … } を JSON として読む"""
    m = re.search(r"\{.*\}", txt or "", re.S)
    if not m:
        raise RuntimeError("アシストの答えに JSON がありません")
    return json.loads(m.group(0))


# ---------- ① 曲の指定 ----------

def _clean_spec(d):
    """1 曲の指定を確かめて整える（受付が受ける形に）。おかしければ ValueError"""
    tags = re.sub(r"\s+", " ", str(d.get("tags") or "")).strip()
    if not tags or len(tags) > 4000:
        raise ValueError("tags が空か長すぎます")
    bpm = int(d.get("bpm") or 0)
    if not 30 <= bpm <= 300:
        raise ValueError(f"bpm が範囲外です（{bpm}）")
    key = str(d.get("key") or "").strip()
    if key not in KEYS:
        raise ValueError(f"key が読めません（{key}）")
    lyrics = str(d.get("lyrics") or "").strip() or "[intro]\n\n[inst]\n\n[inst]\n\n[inst]\n\n[outro]"
    return {"tags": tags, "bpm": bpm, "key": key, "lyrics": lyrics[:4000]}


def _mock_specs(keys=None):
    """試しの曲の指定（keys＝役目のキーの並び。無ければ ROLES の 16）"""
    return {r: {"tags": f"mock score, {r}, piano, strings, instrumental, no vocals, {80 + 5 * i} bpm", "bpm": 80 + 5 * i, "key": KEYS[i % len(KEYS)],
                "lyrics": "[intro]\n\n[inst]\n\n[outro]"} for i, r in enumerate(keys or [r for r, _ in ROLES])}


def _work_info(pj):
    """アシストに渡す作品の概要（題・ログライン・あらすじ・世界観）"""
    return "\n".join(f"{lab}：{pj.get(k)}" for k, lab in (("title_ja", "題"), ("logline_ja", "ログライン"), ("synopsis_ja", "あらすじ"), ("world_ja", "世界観")) if pj.get(k))


def clean_specs(specs, roles=None):
    """作品の役目すべての曲の指定（{役目: 指定}）を確かめて整える。足りない・おかしい物があれば RuntimeError。roles＝roles_of（無ければ ROLES の 16）"""
    out = {}
    for r, ja in roles or ROLES:
        if r not in (specs or {}):
            raise RuntimeError(f"「{ja}」（{r}）の指定がありません")
        try:
            out[r] = _clean_spec(specs[r])
        except (ValueError, TypeError) as e:
            raise RuntimeError(f"「{ja}」の指定がおかしい：{e}") from None
    return out


def put_specs(p2, out):
    """整えた 16 曲の指定を作品に入れる（P.update_fresh の中。指定が変わった曲はファイルを作り直す印）"""
    bs = p2.setdefault("bgm_set", {})
    tr = bs.setdefault("tracks", {})
    for r, sp in out.items():
        old = tr.get(r) or {}
        changed = any(old.get(k) != sp[k] for k in sp)
        tr[r] = {**old, **sp, **({"file": None, "error": None} if changed else {})}   # 指定が変わった曲は作り直す
    bs["spec_at"] = P.now_iso()


def _fw(pj):
    """フレームワークの作品か（BGM の曲の指定と区間は、フレームワークの段が受け持つ）"""
    from . import framework as FW
    return bool(FW.framework_of(pj))


def write_specs(slug):
    """アシストに 16 曲の指定を書かせて project["bgm_set"]["tracks"] に入れる（曲のファイルは消さない）。返り値 {役目: 指定}。
    フレームワークの作品は、話の並びの段（bgm）が書いた指定だけを使う（一般の言語モデルに書かせない。無ければ止める）"""
    from . import judge as JG
    pj = P.load(slug)
    if _fw(pj):
        raise RuntimeError("フレームワークの設計の段が BGM の曲の指定を書いていません（このフレームワークは BGM の曲の指定に対応していません）")
    if _is_mock():
        specs = _mock_specs([r for r, _ in roles_of(pj)])
    else:
        text = (_skill_part("曲の指定を書く") + "\n\n【作品】\n" + _work_info(pj) + "\n\n"
                "上の決まりに従い、16 の役目すべての曲の指定を、次の JSON だけで答えてください（説明の文は書かない）：\n"
                '{"<役目の英字>": {"tags": "…", "bpm": 数, "key": "… major|minor", "lyrics": "[Intro - …]\\n\\n[Main Theme - …]\\n\\n…"}, …}')
        specs = _json_in(JG._ask(text, kind="bgm_spec", slug=slug, timeout=900))
    out = clean_specs(specs, roles_of(pj))
    P.update_fresh(slug, lambda p2: put_specs(p2, out))
    for r in out:                                                         # 指定が変わった曲の古いファイルは消す
        t = (P.load(slug).get("bgm_set") or {}).get("tracks", {}).get(r) or {}
        if not t.get("file") and track_file(slug, r):
            track_file(slug, r).unlink()
    return out


# ---------- ② 曲を作る ----------

HEAD_WIN, HEAD_DROP, HEAD_MIN, HEAD_MAX = 10.0, 3.0, 2.0, 60.0         # 頭の小さい所を測る窓（秒。その先この秒数が続けて本来の大きさか）・本来の大きさから何 dB 下までを小さいとみるか・これより短ければ切らない・切る上限（秒）


def _powers(path: Path):
    """曲の 0.5 秒ずつの音の強さ（平均の二乗）"""
    import array
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                         stdout=subprocess.PIPE, check=True, timeout=120).stdout
    a = array.array("h", raw)
    h = 4000                                                            # 0.5 秒ずつ
    return [sum(x * x for x in a[i:i + h]) / h for i in range(0, len(a) - h + 1, h)]


def _quiet_head(path: Path):
    """曲の頭の、音が小さい所の秒数。そこから HEAD_WIN 秒とそこから 3 秒の大きさが、どちらも曲の上位 25% の大きさから HEAD_DROP dB 以内に初めて届く所まで（一瞬の大きな音では止めない）。
    生成の曲は頭の 10〜20 秒が小さいことがある）"""
    import math
    pw = _powers(path)
    w = int(HEAD_WIN * 2)
    if len(pw) < w * 4:
        return 0.0
    level = lambda n: [10 * math.log10(sum(pw[i:i + n]) / n + 1.0) for i in range(len(pw) - w + 1)]   # i から n 個（0.5 秒ずつ）の大きさ
    lv, now = level(w), level(6)                                        # その先 HEAD_WIN 秒・その先 3 秒
    ref, ref3 = sorted(lv)[int(len(lv) * 0.75)], sorted(now)[int(len(now) * 0.75)]
    k = next((i for i in range(len(lv)) if lv[i] >= ref - HEAD_DROP and now[i] >= ref3 - HEAD_DROP), 0)   # 続けて大きく、切り口もすでに大きい所
    return min(k * 0.5, HEAD_MAX) if k * 0.5 >= HEAD_MIN else 0.0


LOW_HZ, LOW_MAX = 150, 0.70                                             # この周波数より低い音が、全体の強さのこの割合を超える曲はだめ（スマホでほぼ鳴らない）
GAP_DROP, GAP_SEC = 15.0, 5.0                                           # 曲の上位 25% の大きさからこの dB 下より小さい所が、この秒数以上続く曲はだめ（セリフの裏で消える）
TRIES = 3                                                               # だめなら乱数を変えて作り直す（最初を含めて 3 回まで）


def _mean_db(path: Path, af=""):
    """曲の平均の強さ（dB。volumedetect。af は前に掛けるフィルタ）"""
    o = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-af", (af + "," if af else "") + "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=120).stderr
    m = re.search(r"mean_volume: (-?[\d.]+) dB", o)
    return float(m.group(1)) if m else None


def check(path: Path):
    """作った直後の曲の確かめ。だめなら理由の文、よければ None（低音ばかりで BGM がほぼ聞こえない曲や、
    途中に長い無音がある曲が出ることがある）"""
    import math
    full, high = _mean_db(path), _mean_db(path, f"highpass=f={LOW_HZ}")
    if full is not None and high is not None:
        low = 1 - 10 ** ((high - full) / 10)
        if low > LOW_MAX:
            return f"低い音ばかりです（{LOW_HZ} Hz 未満が {low * 100:.0f}%）"
    pw = _powers(path)
    if len(pw) < 8:
        return None
    lv = [10 * math.log10((pw[i] + pw[i + 1]) / 2 + 1.0) for i in range(len(pw) - 1)]   # 1 秒ずつ（0.5 秒ずらし）
    ref = sorted(lv)[int(len(lv) * 0.75)]
    run = 0
    for i, x in enumerate(lv[:-6]):                                     # 終わりの 3 秒（消えていく所）は見ない
        run = run + 1 if x < ref - GAP_DROP else 0
        if run * 0.5 >= GAP_SEC:
            return f"途中にほぼ無音の所があります（{(i - run + 1) * 0.5:.0f} 秒から {GAP_SEC:.0f} 秒以上）"
    return None


def _trim(src: Path, dest: Path):
    """頭と終わりの無音を切り、頭の音が小さい所も切って mp3 にする（生成の曲は頭に数秒・終わりに数秒の無音が出ることがある）"""
    sil = "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.05"
    tmp = dest.with_name(f".{dest.stem}.{os.getpid()}.{threading.get_ident()}.mp3")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-af", f"{sil},areverse,{sil},areverse",
                    "-c:a", "libmp3lame", "-b:a", "320k", str(tmp)], check=True, timeout=300, capture_output=True)
    head = _quiet_head(tmp)
    if head > 0:                                                        # 小さい所を切り、切り口は 0.3 秒で入れる
        tmp2 = tmp.with_name(tmp.stem + ".h.mp3")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{head:.2f}", "-i", str(tmp), "-af", "afade=t=in:d=0.3",
                        "-c:a", "libmp3lame", "-b:a", "320k", str(tmp2)], check=True, timeout=300, capture_output=True)
        tmp.unlink()
        tmp = tmp2
    tmp.replace(dest)
    return head


def _mock_audio(dest: Path, i: int):
    """疑似の曲（役目ごとに高さの違う音。頭 2 秒・終わり 3 秒は無音＝切る処理も試せる）"""
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency={220 + 30 * i}:duration=40",
                    "-af", "adelay=2000|2000,apad=pad_dur=3,volume=-12dB", "-ac", "2", "-ar", "48000", "-c:a", "libmp3lame", "-b:a", "192k", str(dest)],
                   check=True, timeout=120, capture_output=True)


def _generate_one(slug, role, spec, i, cancelled=None, redo=0):
    """1 曲を作って bgm/set/<役目>.mp3 に置く。作った直後に check し、だめなら乱数を変えて作り直す。返り値：最後までだめなら理由、よければ None"""
    d = set_dir(slug)
    d.mkdir(parents=True, exist_ok=True)
    raw = d / f".{role}.raw.mp3"
    why = None
    for k in range(TRIES):
        _make_raw(raw, spec, i, 20261111 + i + 1000 * k + 100000 * redo, cancelled)   # 作り直すときは乱数を変える（redo＝1 曲だけ作り直した回数。同じ乱数だと同じ曲になる）
        try:
            _trim(raw, d / f"{role}.mp3")
        finally:
            raw.unlink(missing_ok=True)
        why = check(d / f"{role}.mp3")
        if not why:
            return None
        print(f"[BGM] {slug}: {role} {k + 1} 回目：{why}" + ("。作り直します" if k + 1 < TRIES else ""), flush=True)
    return f"{TRIES} 回作っても：{why}"                                   # 最後の曲は置いたまま（使える）、理由を画面に出す


def _music_request(method, path, data=None, headers=None, raw=False, timeout=60):
    """BGM のサービスに 1 回頼む。返り値 (HTTP の状態, JSON か生のバイト列)"""
    import urllib.error
    import urllib.request
    from . import infra as INF
    base = (INF.get("MOTTO_MUSIC_URL") or "").rstrip("/")
    if not base:
        raise RuntimeError("BGM を作るサービスが設定されていません（管理画面の MOTTO_MUSIC_URL）。手持ちの曲を使ってください")
    h = {"User-Agent": "motto-studio/1.0", **(headers or {})}
    key = INF.get("MOTTO_MUSIC_KEY")
    if key:
        h["Authorization"] = "Bearer " + key
    req = urllib.request.Request(base + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return r.status, (body if raw else json.loads(body or b"{}"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"BGM のサービスでエラー（HTTP {e.code}）：{e.read()[:300].decode('utf-8', 'replace')}") from None


def music_available():
    from . import infra as INF
    return _is_mock() or bool(INF.get("MOTTO_MUSIC_URL"))


def _make_raw(raw, spec, i, seed, cancelled=None):
    """BGM のサービスに 1 曲頼んで raw に書く（mock は合成の音）"""
    if _is_mock():
        _mock_audio(raw, i)
        return
    body = {"model": MUSIC_MODEL, "tags": spec["tags"], "lyrics": spec["lyrics"], "bpm": spec["bpm"], "key": spec["key"],
            "time_signature": "4", "duration": SECONDS, "seed": seed}
    _, job = _music_request("POST", "/v1/music/generations", json.dumps(body).encode(), {"Content-Type": "application/json"})
    jid = job["id"]
    limit = time.time() + GEN_TIMEOUT
    while True:
        if cancelled and cancelled():
            try:
                _music_request("DELETE", f"/v1/music/generations/{jid}")
            except Exception:
                pass
            raise RuntimeError("止めました")
        if time.time() > limit:
            raise RuntimeError("時間内に終わりませんでした")
        time.sleep(POLL_SEC)
        _, st = _music_request("GET", f"/v1/music/generations/{jid}")
        if st.get("status") == "succeeded":
            break
        if st.get("status") in ("failed", "canceled"):
            raise RuntimeError(f"BGM のサービスで作れませんでした：{(st.get('error') or st.get('message') or '')[:200]}")
    _, data = _music_request("GET", f"/v1/music/generations/{jid}/content", raw=True, timeout=300)
    raw.write_bytes(data)


def _set_track(slug, role, **kw):
    def f(p2):
        p2.setdefault("bgm_set", {}).setdefault("tracks", {}).setdefault(role, {}).update(kw)
    P.update_fresh(slug, f)


def _set_status(slug, **kw):
    def f(p2):
        p2.setdefault("bgm_set", {}).update(kw)
    P.update_fresh(slug, f)


def build(slug, report=None, cancelled=None, respec=False):
    """そろいを書庫から選ぶ：曲の無い役目だけ、書庫（bgm_library）から 1 曲ずつ選んで bgm/set/<役目>.mp3 に置く（
    AI で作らず、手持ちの曲から選ぶ）。respec＝今の曲を外して全部選び直す。FW の段が書いた曲の指定（tracks[役目].tags）があれば選ぶ手がかりにする。返り値 {made, failed}"""
    from . import bgm_library as BL
    report = report or (lambda *a, **k: None)
    pj = P.load(slug)
    roles = roles_of(pj)
    if respec:
        for r, _ in roles:
            if track_file(slug, r):
                track_file(slug, r).unlink()
    tracks = (pj.get("bgm_set") or {}).get("tracks") or {}
    todo = [(r, ja) for r, ja in roles if not track_file(slug, r)]
    have = {((tracks.get(r) or {}).get("source") or {}).get("id") for r, _ in roles if track_file(slug, r)} - {None}   # 置いてある曲は選ばない（同じ曲を 2 つの役目に使わない）
    _set_status(slug, status="picking", error=None)
    report(f"書庫から {len(todo)} 曲を選んでいます", done=0, total=len(todo))
    picks = BL.pick(pj, todo, specs=tracks, exclude=have, slug=slug) if todo else {}
    made, failed = 0, []
    for k, (r, ja) in enumerate(todo, 1):
        if cancelled and cancelled():
            break
        tid = picks.get(r)
        if not tid:
            _set_track(slug, r, error="書庫に合う曲がありません")
            failed.append(r)
            continue
        try:
            src = BL.install(slug, r, tid)
            _set_track(slug, r, file=SET_PREFIX + f"{r}.mp3", source=src, error=None, at=P.now_iso())
            made += 1
            report(f"「{ja}」＝{src['title']}", done=k, total=len(todo))
        except Exception as e:
            _set_track(slug, r, error=str(e)[:200])
            failed.append(r)
            report(f"「{ja}」を置けませんでした：{e}")
    ready = all(track_file(slug, r) for r, _ in roles)
    _set_status(slug, status="ready" if ready else "failed", error=None if ready else (f"{len(failed)} 曲を選べませんでした" if BL.tracks() else "BGM の書庫に曲がありません（管理者が曲を入れてください）"),
                done_at=P.now_iso())
    report(f"{len(roles)} 曲そろいました" if ready else f"{len(failed)} 曲を選べませんでした", done=len(todo), total=len(todo))
    return {"made": made, "failed": failed}


def start(slug, respec=False):
    """build を裏で始める（同じ作品で 2 本は動かさない）。返り値：始めたら True"""
    key = (slug, "set")
    with _lock:
        if key in _working:
            return False
        _working.add(key)

    def run():
        try:
            r = build(slug, report=lambda m, **k: print(f"[BGM] {slug}: {m}", flush=True), respec=respec)
            print(f"[BGM] {slug}: 作った {r['made']} 曲・失敗 {len(r['failed'])} 曲", flush=True)
        except Exception as e:
            _set_status(slug, status="failed", error=str(e)[:300])
            print(f"[BGM] {slug}: 止まりました（{e}）", flush=True)
        finally:
            with _lock:
                _working.discard(key)
    threading.Thread(target=run, daemon=True, name=f"bgm-set-{slug}").start()
    return True


def redo_one(slug, role):
    """1 曲だけ書庫から選び直す（今の曲とそろいのほかの曲は除く。裏で）。
    前の曲は新しい曲を置くまで残る（置いたら、その曲を使う話の BGM 入りの動画は時刻の印で作り直される）。返り値：始めたら True、ほかを選んでいる最中なら False"""
    from . import bgm_library as BL
    pj = P.load(slug)
    roles = roles_of(pj)
    if role not in dict(roles):
        raise ValueError("役目がありません")
    role_ja = dict(roles)
    tracks = (pj.get("bgm_set") or {}).get("tracks") or {}
    key = (slug, "set")
    with _lock:
        if key in _working:
            return False
        _working.add(key)
        _redoing[slug] = role
        _redo_at[slug] = time.time()

    def run():
        try:
            used = {((tracks.get(r) or {}).get("source") or {}).get("id") for r, _ in roles} - {None}
            tid = BL.pick(P.load(slug), [(role, role_ja[role])], specs=tracks, exclude=used, slug=slug).get(role)
            if not tid:
                raise RuntimeError("書庫にほかの候補がありません")
            src = BL.install(slug, role, tid)
            _set_track(slug, role, file=SET_PREFIX + f"{role}.mp3", source=src, error=None, at=P.now_iso())
            print(f"[BGM] {slug}: {role_ja[role]} を書庫から選び直しました（{src['title']}）", flush=True)
        except Exception as e:
            _set_track(slug, role, error=str(e)[:200])
            print(f"[BGM] {slug}: {role_ja[role]} を選び直せませんでした（{e}）", flush=True)
        finally:
            with _lock:
                _working.discard(key)
                _redoing.pop(slug, None)
                t0 = _redo_at.pop(slug, None)
                if t0 and time.time() - t0 >= 3:
                    _redo_took[0] = time.time() - t0
    threading.Thread(target=run, daemon=True, name=f"bgm-redo-{slug}").start()
    return True


def choose(slug, role, tid):
    """役目の曲を、書庫の決まった曲にする（BGM のタブで候補を試聴して選ぶ）。返り値 出典"""
    from . import bgm_library as BL
    if role not in dict(roles_of(P.load(slug))):
        raise ValueError("役目がありません")
    key = (slug, "set")
    with _lock:
        if key in _working:
            raise RuntimeError("いまほかの曲を選んでいます。終わってからもう一度")
        _working.add(key)
    try:
        src = BL.install(slug, role, tid)
        _set_track(slug, role, file=SET_PREFIX + f"{role}.mp3", source=src, error=None, at=P.now_iso())
        return src
    finally:
        with _lock:
            _working.discard(key)


def ep_summary(pj, ep):
    """その話の BGM のまとめ（BGM タブの一覧）：mode＝auto（区間ごと）｜one（1 曲を通す）｜none、区間の数か曲の名前、音量"""
    c = (pj.get("short_bgm") or {}).get(ep) or {}
    if c.get("auto"):
        rs = ranges(pj, ep, c["auto"])
        rj = dict(roles_of(pj))
        return {"mode": "auto", "ranges": sum(1 for x in rs if x["role"] != NONE), "roles": list(dict.fromkeys(rj[x["role"]] for x in rs if x["role"] in rj)), "vol": c.get("vol") or "lowmid"}
    if c.get("rel"):
        return {"mode": "one", "rel": c["rel"], "vol": c.get("vol") or "mid", "loop": c.get("loop") is not False}
    return {"mode": "none"}


def ready(pj):
    """作品の役目の曲（書かなければ 16 曲）がそろっているか"""
    return all(track_file(pj["slug"], r) for r, _ in roles_of(pj))


def interrupted(pj):
    """そろいを作っている途中のまま止まっているか（作っている印が残っているのに、このサーバーでは動いていない＝作る途中でサーバーが立て直された）。
    途中で止まった作品は作り始めの条件（そろいがまだ無い）に当たらないので、ここで見つけて続きを作る"""
    return (pj.get("bgm_set") or {}).get("status") in ("spec", "generating", "picking") and not working(pj["slug"], "set")


def resume_if_interrupted(pj):
    """途中で止まったそろいを、無い曲だけ続きから作る（全自動と画面の見回りから呼ぶ）。返り値：始めたら True"""
    return interrupted(pj) and start(pj["slug"])


# ---------- ③ ビートの区間に当てる ----------
# 自動の設定 project["short_bgm"][話]["auto"]＝{"ranges": [{"from": ビートの id, "role": 役目}], "at"}。
# 区間は from のビートから次の区間の手前まで（ビートを足しても区間の切れ目は動かない。消えたビートの区間は前の区間に吸われる）。
# シーン単位（{"scenes": [{title, role}]}）をやめ、気持ちが変わるビートで曲を変える。前のシーン単位の設定も読める

def beats_of(pj, ep):
    """その話のビート（並び順）"""
    return [c for c in pj.get("cuts") or [] if c.get("episode") == ep]


def beat_label(c, i):
    """画面と同じビートの番号（label。無ければ話の中の位置）"""
    return str(c.get("label") or i + 1)


def _beats_text(pj, ep):
    """アシストに送るビートの一覧（シーンの題が変わる所に見出し）"""
    out, last = [], None
    for i, c in enumerate(beats_of(pj, ep)):
        t = c.get("scene_title") or ""
        if t != last:
            out.append(f"\n■ {t}")
            last = t
        pl = c.get("plan") or {}
        said = " / ".join(f"{d.get('char') or ''}「{d.get('ja')}」" for d in (c.get("dialogue") or []) if d.get("ja"))
        extra = "".join(f"（{lab}：{pl.get(k)}）" for k, lab in (("affect", "起こす感情"), ("open_question", "開いている問い")) if pl.get(k))
        sec = f"（{float(c['seconds']):.1f} 秒）" if c.get("seconds") else ""   # 区間が何秒になるかを見て切れるように
        out.append(f"ビート {beat_label(c, i)}{sec}：{(c.get('action_ja') or '')}{(' ' + said) if said else ''}{extra}"[:500])
    return "\n".join(out).strip()


def _original_part(pj, ep):
    """原作のこの話の部分（original_range。作品の語り口をアシストに伝える）。範囲の無い話（脚本から書いた話）は、その話の脚本。無ければ空"""
    rng = (next((e for e in pj.get("episodes") or [] if e.get("id") == ep), {}) or {}).get("original_range") or {}
    f = (pj.get("original") or {}).get("file")
    if not f:
        return ""
    if not rng.get("end"):
        from . import judge as JG
        try:
            return JG.novel_file(pj["slug"], ep).read_text(encoding="utf-8").strip()[:6000]
        except OSError:
            return ""
    try:
        text = (P.PROJECTS_DIR / pj["slug"] / f).read_text(encoding="utf-8")
    except OSError:
        return ""
    return text[int(rng.get("start") or 0):int(rng["end"])].strip()[:6000]


def ranges(pj, ep, auto=None):
    """自動の設定を、その話のビートの並びで読んだ区間 [{i: 区間の番号, a: 最初のビートの位置, b: 最後のビートの位置, role}]（すき間なく並ぶ）"""
    if auto is None:
        auto = ((pj.get("short_bgm") or {}).get(ep) or {}).get("auto") or {}
    bs = beats_of(pj, ep)
    if not bs:
        return []
    starts = {}                                                         # ビートの位置 → 役目
    if auto.get("ranges") is not None:
        pos = {c.get("id"): i for i, c in enumerate(bs)}
        for x in auto["ranges"]:
            if x.get("from") in pos:
                starts[pos[x["from"]]] = x.get("role") or NONE
    else:                                                               # 前の形（シーン単位）
        sr = {}
        for x in auto.get("scenes") or []:
            sr.setdefault(x.get("title") or "", x.get("role") or NONE)
        for i, c in enumerate(bs):
            starts[i] = sr.get(c.get("scene_title") or "", NONE)
    if 0 not in starts:                                                 # 頭のビートが消えたら、最初の区間を頭まで広げる
        first = min(starts) if starts else None
        starts[0] = starts.pop(first) if first is not None else NONE
    out = []
    for i in sorted(starts):
        if out and out[-1]["role"] == starts[i]:
            continue                                                    # 続く同じ役目は 1 つの区間
        out.append({"a": i, "role": starts[i]})
    for k, x in enumerate(out):
        x["i"] = k
        x["b"] = out[k + 1]["a"] - 1 if k + 1 < len(out) else len(bs) - 1
    return out


MIN_RANGE_SEC = 10.0                    # これより短い区間は隣とつなげる（聞こえ始めてすぐ消える）


def _tidy(bs, rs):
    """アシストの区間を整える：短い区間（MIN_RANGE_SEC 未満）を隣とつなぎ、1 つのシーンの中の切り替えを 1 回までにする。
    決まり（スキル bgm）に書いても、アシストは守ったり守らなかったりした（夜のシーンで 緊張 → 激しい → 暗い と 6〜9 秒ずつ変わった）。
    つなぐ先は同じシーンの隣（両方なら前）。頭の区間（theme で入る）が短いときは、頭の役目のまま次の区間を吸う"""
    rs = [dict(x) for x in rs]
    sec = lambda x: sum(float(bs[i].get("seconds") or 8) for i in range(x["a"], x["b"] + 1))   # 秒の無いビートは 8 秒と見る
    scene = lambda i: bs[i].get("scene_title") or ""

    def merge(k, prev):                                                 # 区間 k を前（prev）か次につなげる
        j = k - 1 if prev else k + 1
        lo, hi = min(k, j), max(k, j)
        role = rs[0]["role"] if lo == 0 and k == 0 else rs[j]["role"]   # 頭の区間が短いときは頭の役目を残す
        rs[lo:hi + 1] = [{"a": rs[lo]["a"], "b": rs[hi]["b"], "role": role}]

    def side(k):                                                        # つなぐ向き（True＝前）
        if k == 0:
            return False
        if k == len(rs) - 1:
            return True
        same_prev = scene(rs[k - 1]["b"]) == scene(rs[k]["a"])
        same_next = scene(rs[k + 1]["a"]) == scene(rs[k]["b"])
        return same_prev or not same_next

    while len(rs) > 1:                                                  # ①短い区間（いちばん短いものから）
        k = min(range(len(rs)), key=lambda n: sec(rs[n]))
        if sec(rs[k]) >= MIN_RANGE_SEC:
            break
        merge(k, side(k))
    while True:                                                         # ②シーンの中の切り替えを 1 回まで（その切り替えに接する区間のうち短いほうをつなぐ）
        inner = {}
        for k in range(1, len(rs)):
            if scene(rs[k - 1]["b"]) == scene(rs[k]["a"]):
                inner.setdefault(scene(rs[k]["a"]), []).append(k)
        over = [ks for ks in inner.values() if len(ks) > 1]
        if not over:
            break
        ks = over[0]
        k = min({n for kk in ks for n in (kk - 1, kk)}, key=lambda n: sec(rs[n]))
        merge(k, side(k))
    out = []
    for x in rs:                                                        # 続く同じ役目は 1 つに
        if out and out[-1]["role"] == x["role"]:
            out[-1]["b"] = x["b"]
        else:
            out.append(x)
    for k, x in enumerate(out):
        x["i"] = k
    return out


def _save_ranges(pj, ep, rs):
    """区間 [{a, role}] を保存の形 [{from: ビートの id, role}] に"""
    bs = beats_of(pj, ep)
    return [{"from": bs[x["a"]].get("id"), "role": x["role"]} for x in rs]


def role_by_beat(pj, ep, auto=None):
    """{ビートの id: 役目}"""
    bs = beats_of(pj, ep)
    out = {}
    for x in ranges(pj, ep, auto):
        for i in range(x["a"], x["b"] + 1):
            out[bs[i].get("id")] = x["role"]
    return out


def assign(slug, ep):
    """アシストがその話のビートの区間ごとに役目を選び、project["short_bgm"][ep] を自動にする（前の手動の設定は上書き）。返り値 区間"""
    from . import judge as JG
    pj = P.load(slug)
    bs = beats_of(pj, ep)
    if not bs:
        raise RuntimeError("この話にビートがありません")
    labels = [beat_label(c, i) for i, c in enumerate(bs)]
    if _is_mock():
        cycle = [r for r, _ in roles_of(pj)]
        picks = [(i, cycle[k % len(cycle)]) for k, i in enumerate(range(0, len(bs), 4))]   # 4 ビートごとに次の役目
    else:
        epi = next((e for e in pj.get("episodes") or [] if e.get("id") == ep), {})
        text = (skill_part_for(pj, "区間に役目を当てる") + "\n\n【作品】\n" + _work_info(pj) + "\n\n【この話】" + (epi.get("title_ja") or "") + "：" + (epi.get("summary_ja") or "")
                + (("\n\n【原作のこの話の部分】\n" + orig) if (orig := _original_part(pj, ep)) else "")
                + "\n\n【ビート】\n" + _beats_text(pj, ep) + "\n\n"
                f"上の決まりに従い、区間の始まりのビートの番号と役目の英字か none を、話の頭のビート（{labels[0]}）から順に、次の JSON だけで答えてください（説明の文は書かない）：\n"
                '{"ranges": [{"from": "<ビートの番号>", "role": "<役目>"}, …]}')
        if _fw(pj):                                                   # フレームワークの作品：編集表の段のモデルで（一般の言語モデルを使わない）
            from . import framework as FW
            ans = _json_in(FW.edit_llm(pj, text))
        else:
            ans = _json_in(JG._ask(text, kind="bgm_assign", slug=slug, timeout=600))
        at = {l: i for i, l in enumerate(labels)}
        picks = []
        for x in ans.get("ranges") or []:
            r = str((x or {}).get("role") or "").strip()
            i = at.get(str((x or {}).get("from") or "").strip())
            if i is not None:
                rj = dict(roles_of(pj))
                picks.append((i, r if r in rj or r == NONE else ("daily" if "daily" in rj else next(iter(rj)))))   # 読めない役目は日常に（FW の役目に日常が無ければ最初の役目）
        if not picks:
            raise RuntimeError("アシストの答えに区間がありません")
    auto, rs = auto_from_picks(pj, ep, picks)

    def f(p2):
        cur = (p2.setdefault("short_bgm", {}).get(ep) or {})
        p2["short_bgm"][ep] = {"auto": auto, "vol": cur.get("vol") or "lowmid", "loop": True}
    P.update_fresh(slug, f)
    return rs


def auto_from_picks(pj, ep, picks):
    """区間の頭 [(ビートの位置, 役目)] → (自動の設定 {ranges, at}, 整えた区間)。アシストの当て方（assign）とフレームワークの編集表（framework.apply_edit）が同じ整え方を通る"""
    bs = beats_of(pj, ep)
    auto = {"ranges": [{"from": bs[i].get("id"), "role": r} for i, r in sorted(dict(picks).items())], "at": P.now_iso()}
    rs = _tidy(bs, ranges(pj, ep, auto))                               # 短い区間・シーンの中の 2 回目からの切り替えをつなぐ
    auto["ranges"] = _save_ranges(pj, ep, rs)                          # 頭をそろえ、続く同じ役目をまとめた形で残す
    return auto, rs


def assign_start(slug, ep):
    """assign を裏で始める。返り値：始めたら True"""
    key = (slug, "assign", ep)
    with _lock:
        if key in _working:
            return False
        _working.add(key)

    def run():
        try:
            rs = assign(slug, ep)
            _err.pop(key, None)
            print(f"[BGM] {slug}: {ep} の {len(rs)} 区間に曲を当てた", flush=True)
        except Exception as e:
            _err[key] = str(e)[:200]
            print(f"[BGM] {slug}: {ep} に曲を当てられませんでした（{e}）", flush=True)
        finally:
            with _lock:
                _working.discard(key)
    threading.Thread(target=run, daemon=True, name=f"bgm-assign-{slug}-{ep}").start()
    return True


def auto_assign_if_needed(pj, ep):
    """そろいができていて、その話の BGM がまだ何も決まっていなければ、裏で当て始める（画面の見回りから呼ぶ。手で選んだ話は触らない）"""
    if not ep or (pj.get("short_bgm") or {}).get(ep) or not ready(pj) or (pj["slug"], "assign", ep) in _err:
        return False
    return assign_start(pj["slug"], ep)


def set_role(slug, ep, i, role):
    """画面から 1 つの区間の役目を変える（i は 0 から。前後と同じ役目になれば 1 つにまとまる）"""
    if role not in dict(roles_of(P.load(slug))) and role != NONE:
        raise ValueError("その役目はありません")

    def f(p2):
        c = (p2.get("short_bgm") or {}).get(ep) or {}
        if not c.get("auto"):
            raise ValueError("この話は自動の当て方ではありません")
        rs = ranges(p2, ep, c["auto"])
        if not 0 <= i < len(rs):
            raise ValueError("その区間はありません")
        rs[i]["role"] = role
        c["auto"] = {"ranges": _save_ranges(p2, ep, rs), "at": c["auto"].get("at")}
        c["auto"]["ranges"] = _save_ranges(p2, ep, ranges(p2, ep, c["auto"]))   # 前後と同じになったらまとめる
    P.update_fresh(slug, f)


def segments(pj, r, auto):
    """回 r の動画の中で、区間ごとの [開始秒, 終わり秒, 役目]（続く同じ役目はまとめる）"""
    from . import shot as SH
    roles = role_by_beat(pj, r.get("ep") or SH._first_ep(pj), auto)
    out, t = [], 0.0
    for _src, cut, length in SH.round_timeline(pj, r):
        role = roles.get((cut or {}).get("id"), NONE) if cut is not None else NONE
        if out and out[-1][2] == role:
            out[-1][1] = t + length
        else:
            out.append([t, t + length, role])
        t += length
    return out


# ---------- 画面 ----------

def state(pj, ep=None):
    """画面用：そろいの状態と曲の一覧、その話の自動の当て方"""
    slug = pj["slug"]
    bs = pj.get("bgm_set") or {}
    tr = bs.get("tracks") or {}
    tracks = []
    roles = roles_of(pj)
    for r, ja in roles:
        f = track_file(slug, r)
        t = tr.get(r) or {}
        tracks.append({"role": r, "ja": ja, "tags": t.get("tags") or "", "error": t.get("error"), "source": t.get("source"),
                       "url": f"/api/bgm_file?rel={SET_PREFIX}{r}.mp3&slug={slug}&v={int(f.stat().st_mtime)}" if f else None})
    out = {"status": bs.get("status") or ("ready" if ready(pj) else "none"), "error": bs.get("error"), "building": working(slug, "set") and slug not in _redoing, "redoing": _redoing.get(slug), "redo_prog": {"started_at": _redo_at[slug], "expected": int(_redo_took[0]), "stage": "in_progress", "mini": 1} if slug in _redo_at else None,
           "tracks": tracks, "done": sum(1 for x in tracks if x["url"]), "roles": [{"role": r, "ja": ja} for r, ja in roles] + [{"role": NONE, "ja": "音楽なし"}]}
    if ep:
        c = (pj.get("short_bgm") or {}).get(ep) or {}
        if c.get("auto"):                                               # 区間ごと：ビートの番号の範囲・その中のシーンの題・役目
            bs = beats_of(pj, ep)
            out["auto"] = [{"from": beat_label(bs[x["a"]], x["a"]), "to": beat_label(bs[x["b"]], x["b"]), "role": x["role"],
                            "title": " / ".join(dict.fromkeys((bs[k].get("scene_title") or "") for k in range(x["a"], x["b"] + 1)))} for x in ranges(pj, ep, c["auto"])]
        else:
            out["auto"] = None
        out["assigning"] = working(slug, "assign", ep)
        out["assign_error"] = _err.get((slug, "assign", ep))
    return out
