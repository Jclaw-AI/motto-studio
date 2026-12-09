"""フレームワーク（settings.framework）：原作の小説 → ショートドラマを、決まった段の順で言語モデルに書かせて作品に入れる。
フレームワークごとの段と依頼文は templates/frameworks/<フレームワークの id>/（framework.json と 段の id.md）。作業用の版（templates/frameworks_draft/）で直して試し、固める。
版の残し方：直すのは作業用の templates/frameworks_draft/<名前>/ だけ。
pack() で templates/frameworks/<名前>_v<大>.<小>/ に固める（上書きしない。固めた版はどれも選べる）。版の番号は変化の度合いで決める：
段の並び・入力・割り当てが変わる＝大（v4.0）、依頼文の文だけ＝小（v3.1）。alias_of だけの framework.json は古い名前を固めた版へつなぐ。
動画生成モデルで分かれる段（脚本の段階までは共通で、動画の段階だけ作品の動画生成モデルの書き方で分ける）：
framework.json の engines に使える書き方（h3＝共通、kling、seedance）、段の variants にモデル別の依頼文（<段の id>.<書き方>.md）。作品の書き方の依頼文が無い段は <段の id>.md（共通）
プラグイン方式（規格 1。Motto Studio と FW は、ゲーム機とゲームソフトのような関係）：本体（Motto Studio）が持つのは受け口（SOCKETS）と、その答えの読み取り・秒の計算・長さの関門・保存。
フレームワークが持つのは段の並び・依頼文・モデルと、どの段の答えをどの受け口に入れるか（段の output）。段の名前（id）は自由で、本体は段の名前を見ない。受け口の無い段（骨組み・意見・直しなど）はいくつあってもよい。
受け口：episodes 話の並び（作品に 1 回）→ 話ごとに assets 人物・舞台・小道具の表（素材に入れる）→ beats ビート表（場面の行と区切りに入れて sync）→ acting セリフの演技の欄（行に入れて sync）
→ prompts 生成プロンプト（ビートの prompt_en と秒に入れる）→ edit 編集表（任意。遷移・時間の文字・回想の見た目・人物紹介・BGM の区間。無ければ本体の今の自動）。
版ごとに review 審査 → prompt_fix プロンプトの点検（任意。無ければ版の確認はアシスト）。編集の道具（つなぐ・字幕・BGM を混ぜる）は本体が持ち、どう使うかをフレームワークが決める
（編集表の段と、framework.json の edit＝字幕の見た目・BGM の音量・使ってよい遷移）。
規格の無い今までの版（v3.0〜v5.2）は _legacy が段の名前から受け口を決めて読む。固めるときは check が規格どおりか確かめる。
そのあとの素材の画像・動画生成は、今の全自動（server._autopilot_step）がそのまま進める。
言語モデルはどの段も motto_studio/llm の口（L.complete(割り当て)）。原作の全文を読むのは A だけで、S・B・R には設計の「原作の使う所」の章だけを送る"""
import json
import os
import random
import re
import shutil
import threading
import time
import traceback
import unicodedata
from pathlib import Path

from . import project as P

ROOT = Path(__file__).resolve().parent.parent / "templates" / "frameworks"   # 元からある版（リポジトリに入れて足す。プログラムを入れ替えると一緒に入れ替わる）
ADDED = Path(os.environ.get("MOTTO_FRAMEWORKS_DIR") or Path(os.environ.get("MOTTO_AUTH_DIR") or P.ROOT).expanduser() / "frameworks_added")   # 管理画面で足した版（Docker では /data＝消えない所）
REGISTRY = "_registry.json"                                            # ADDED の中の控え：版 → {by, by_name, at, note, hidden}（固めた版の中身は変えないので、隠す印などは別に持つ）
NARRATOR = P.NARRATOR
_busy = {}                                                             # slug → (段, 始めた時刻)。同じ作品で 2 つの段を同時に流さない
_lock = threading.Lock()


# --- フレームワークの一覧 -------------------------------------------------------------------

DRAFTS = ROOT.parent / "frameworks_draft"                              # 作業用（選ぶ欄には出ない。固めるのは pack）
STRUCT_KEYS = ("id", "name", "scope", "output", "route", "inputs", "variants", "pick", "each")   # 段のここが変わる＝大きい変更
ENGINES = ("h3", "kling", "seedance")                                      # フレームワークの依頼文を分ける動画生成モデルの書き方。h3＝モデル専用の依頼文が無いときの共通の依頼文（古い版からのキー名のまま）
KLING_KEY = "kling30"                                                   # engine kling の試しの作品で使う動画生成モデル（models.VIDEO_MODELS のキー）
SEEDANCE_KEY = "seedance20fast"                                         # engine seedance の試しの作品で使う動画生成モデル
STYLE_ENGINE = {"kling": "kling", "seedance": "seedance", "wan": "seedance"}   # 動画モデルの書き方（models.Model.style）→ フレームワークの依頼文の種類


# --- 受け口（本体とフレームワークの境目。規格 1） ---------------------------------------
SPEC = 1                                                               # 本体が読める規格の版（framework.json の spec。これより新しい規格の版は選ぶ欄に出さない）
SOCKETS = {                                                            # 受け口 → 名前・いつ動くか（series 作品に 1 回／episode 話ごと／version 版ごと）・必須か・前に要る受け口・（あるなら）前に置く受け口
    "novel": {"name": "原作", "scope": "series", "required": False, "needs": (), "after": ()},   # 構想から作る作品の原作。この段までが「原作の段」で、構想の作品だけが流す
    "episodes": {"name": "話の並び", "scope": "series", "required": True, "needs": (), "after": ("novel",)},
    "assets": {"name": "人物・舞台・小道具の表", "scope": "episode", "required": True, "needs": ("episodes",), "after": ()},
    "beats": {"name": "ビート表", "scope": "episode", "required": True, "needs": ("assets",), "after": ()},
    "acting": {"name": "セリフの演技の欄", "scope": "episode", "required": True, "needs": ("beats",), "after": ()},   # 必須：セリフの読み（speech）が無いと生成前の点検で止まる
    "prompts": {"name": "生成プロンプト", "scope": "episode", "required": True, "needs": ("beats",), "after": ("acting",)},
    "review": {"name": "審査", "scope": "version", "required": False, "needs": ("prompts",), "after": ()},
    "prompt_fix": {"name": "プロンプトの点検", "scope": "version", "required": False, "needs": ("review",), "after": ()},
    "edit": {"name": "編集表", "scope": "episode", "required": False, "needs": ("beats",), "after": ("prompts",)},   # 動画を作る前に、脚本から編集を決める（FW の段は話に動画が無い間だけ流れる）
}
LEGACY_OUTPUT = {"A": "episodes", "X": "assets", "V1": "beats", "FILL": "acting", "V2": "prompts", "Q": "review", "QF": "prompt_fix"}   # 規格の無い今までの版の、段の名前 → 受け口
INPUT_FROM = {"novel": "原作（全文）", "novel_ep": "原作（この話で使う章）", "assets": "今ある素材", "concept": "構想の文",
              "original_shots": "原作のカット表（復刻の元の動画の切れ目と出来事）"}   # 段の入力に選べる本体の材料（ほかは前にある段の id）
PLACEHOLDERS = ("N", "IDS", "BEAT_MIN", "BEAT_MAX", "EP_SECONDS", "LINE_MIN", "LINE_MAX", "TOTAL", "K", "SD_CHARS", "EP_CHARS_MIN", "EP_CHARS_MAX")   # 依頼文に書ける差し込み：{N} 話の番号・{IDS} 場面ごとの @id（ビート表の受け口より後の段）・{BEAT_MIN}〜{BEAT_MAX} ビートの秒・{EP_SECONDS} 1 話の目安の秒・{LINE_MIN}〜{LINE_MAX} 行の秒の合計の帯（fill_limits）
ID_RE = re.compile(r"[A-Za-z0-9_]+")                                   # 段の id（依頼文のファイル名になる）


def _legacy(j):
    """規格の無い今までの形（spec なし。固めた v3.0〜v5.2 と、FWF が渡す作業用）を規格 1 の形で読む：段の名前から受け口を決める。段の名前で受け口を決めるのはここだけ"""
    if not j or j.get("spec"):
        return j
    return dict(j, steps=[dict(s, output=LEGACY_OUTPUT[s["id"]]) if not s.get("output") and s.get("id") in LEGACY_OUTPUT else s for s in j.get("steps") or []])


def step_for(d, socket):
    """その受け口に入れる段（無ければ None）"""
    return next((s for s in (d or {}).get("steps") or [] if s.get("output") == socket), None)


def _scope(step):
    return step.get("scope") or "episode"


def _out(pj, sid, d=None):
    """段の id → 受け口（作品のフレームワークの段から。フレームワークを選んでいない試しの作品＝FWF の試験は、今までの名前の読み替え）"""
    d = on_route(d, route_of(pj)) if d else of(pj)                     # 渡された中身も、作品のルートが通る段だけにして読む
    return (step_of(d, sid) or {}).get("output") if d else LEGACY_OUTPUT.get(sid)


def engines_of(j):
    """フレームワークが使える動画生成モデル（engines。古い形は engine 1 つ）"""
    return list(j.get("engines") or [j.get("engine") or "h3"])


def tpl_ids(j):
    """依頼文のファイル名（拡張子なし）：段の id と、モデル別の依頼文 <段の id>.<モデル>、直しの依頼文 <段の id>.fix（fix のある段）、会話の指示書 chat（chat のある FW）"""
    ids = [x for s in j["steps"] for x in [s["id"]] + [f"{s['id']}.{e}" for e in s.get("variants") or []] + ([f"{s['id']}.fix"] if s.get("fix") else [])
           + ([f"{s['id']}.cast"] if s.get("cast") else [])]   # 人物の顔の選び方（cast のある段）
    return ids + (["chat"] if j.get("chat") else [])


def engine_for(settings):
    """作品の設定（settings）の動画生成モデルで選ぶ依頼文の種類（kling／seedance。h3 は共通の依頼文）。作品を作るときの判定と、作品の段で使う依頼文の両方がこれを呼ぶ"""
    from . import models as M
    s = settings or {}
    m = M.VIDEO_MODELS.get(s.get("video_model") or "") or M.VIDEO_MODELS.get(M.default_video_model_key())
    return STYLE_ENGINE.get(getattr(m, "style", None), "seedance")


def engine_of(pj):
    """作品の動画生成モデルで選ぶ依頼文の種類（kling／seedance。h3 は共通の依頼文）"""
    return engine_for((pj or {}).get("settings"))


def template_for(d, step, pj):
    """その作品の動画生成モデルで使う段の依頼文（モデル別が無ければ共通）"""
    return d["templates"].get(f"{step['id']}.{engine_of(pj)}") or d["templates"][step["id"]]


def _ver(v):
    """版 → (大, 小)。3 → (3, 0)、"3.1" → (3, 1)"""
    a, _, b = str(v or 1).partition(".")
    return (int(a or 0), int(b or 0))


def _ver_str(v):
    return "%d.%d" % _ver(v)


def _dir(did):
    """版の id → そのフォルダ（元からある版が先。無ければ管理画面で足した版。どちらにも無ければ None）。FW の置き場を読むのはここを通す"""
    if not did or not re.fullmatch(r"[A-Za-z0-9._-]+", did) or did.startswith("."):
        return None
    for root in (ROOT, ADDED):
        if (root / did / "framework.json").exists():
            return root / did
    return None


def _meta(did):
    """framework.json（alias_of は固めた版へつなぐ）→ (本当の id, 中身)。無ければ (None, None)"""
    for _ in range(3):
        d = _dir(did)
        if not d:
            return None, None
        j = json.loads((d / "framework.json").read_text(encoding="utf-8"))
        if j.get("alias_of") and d.parent != ROOT:                     # 別の版へのつなぎは元からある版だけ（足した版にはつなぎを作らせない）
            return None, None
        if not j.get("alias_of"):
            return did, j
        did = j["alias_of"]
    return None, None


def _title(j):
    """画面に出る題＝名前 ＋ 版 ＋ [使う AI ツール]（framework.json の tool。無ければ入れない）（例：Spine v6.0 [GPT]）"""
    return " ".join(x for x in (j.get("name"), f"v{_ver_str(j.get('version'))}", f"[{j['tool']}]" if j.get("tool") else "") if x)


def _all_packages():
    """固めた版を全部（元からある版と管理画面で足した版。つなぎ alias_of と読めない物は除く）→ [(id, フォルダ, 中身, 足した版か)]。同じ id は元からある版だけ"""
    out, seen = [], set()
    for root, added in ((ROOT, False), (ADDED, True)):
        for d in sorted(root.glob("*/framework.json")) if root.exists() else []:
            if d.parent.name in seen or d.parent.name.startswith("."):
                continue
            try:
                j = json.loads(d.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if j.get("alias_of"):
                continue
            seen.add(d.parent.name)
            out.append((d.parent.name, d.parent, j, added))
    return out


def list_frameworks(include_hidden=False):
    """選べるフレームワーク（固めた版。つなぎ・隠した版・本体の知らない新しい規格の版は出さない）→ [{id, name, version, title, engine, engines, date, added, featured, concept}]。
    元からある版を先に新しい順（date→版）、そのあとに管理画面で足した版を新しい順。先頭（元からある最新）が作るときの既定（足した版は既定にしない）。
    隠した版は元からある版も出さない。include_hidden＝管理画面の ② の「表示」など、隠した版も見せる所"""
    hidden = set() if include_hidden else {k for k, v in registry().items() if v.get("hidden")}
    out = [{"id": did, "name": j.get("name") or did, "version": _ver_str(j.get("version")), "title": _title(j), "engine": engines_of(j)[0],
            "engines": engines_of(j), "date": str(j.get("date") or ""), "added": added,
            "featured": bool(j.get("featured")), "styles": list(j.get("styles") or []), "no_default": bool(j.get("no_default")),
            "concept": any(x.get("output") == "novel" for x in j.get("steps") or []), "remake": is_remake(j), "picks": picks_of(j), "routes": route_names(j)}   # remake＝復刻用の版（復刻の作品だけが使う。作り始めの欄の原作から・構想からには出さない）   # 原作の段のある版＝構想から作れる                       # 作り始める欄で背景色を付けて目立たせる版
           for did, _d, j, added in _all_packages() if int(j.get("spec") or 0) <= SPEC and did not in hidden]
    return sorted(out, key=lambda x: (not x["added"], not x["remake"], x["date"], _ver(x["version"])), reverse=True)   # 復刻用の版は後ろ（先頭を既定にしない）


def is_remake(f):
    """すでにあるショートドラマの復刻用のフレームワークか（名前に「複刻」）。復刻の作品はこれを使い、小説から作るときの既定にはしない"""
    return "複刻" in str((f or {}).get("name") or "")


def is_faithful(f):
    """そのまま復刻（改編せず訳すだけ）用のフレームワークか（名前に「そのまま」）。そのまま復刻の作品だけが使う"""
    return "そのまま" in str((f or {}).get("name") or "")


def get(did):
    """フレームワークの中身 {id, name, version, title, steps, templates}（無ければ None）。古い名前（alias_of）は固めた版の中身"""
    real, j = _meta(did)
    if not j or int(j.get("spec") or 0) > SPEC:
        return None
    j = _legacy(j)
    tpls = {t: (_dir(real) / f"{t}.md").read_text(encoding="utf-8") for t in tpl_ids(j)}
    return dict(j, engines=engines_of(j), id=did, version=_ver_str(j.get("version")), title=_title(j), templates=tpls)


def _read_dir(d):
    """フォルダの framework.json（受け口をそろえた形）と依頼文。依頼文のファイルが無い段は入れない（足りない物は check が言う）"""
    j = _legacy(json.loads((d / "framework.json").read_text(encoding="utf-8")))
    return j, {t: (d / f"{t}.md").read_text(encoding="utf-8") for t in tpl_ids(j) if (d / f"{t}.md").exists()}


def latest_package(name_id, root=None):
    """作業用 <name_id> を固めた版のうち一番新しいもの → (id, 版) か (None, None)。root＝探す置き場（無ければ元からある版）"""
    best = None
    for d in (root or ROOT).glob(f"{name_id}_v*/framework.json"):
        m = re.fullmatch(re.escape(name_id) + r"_v(\d+)\.(\d+)", d.parent.name)
        if m and (best is None or (int(m.group(1)), int(m.group(2))) > best[1]):
            best = (d.parent.name, (int(m.group(1)), int(m.group(2))))
    return (best[0], "%d.%d" % best[1]) if best else (None, None)


def pack_diff(name_id, src=None, root=None):
    """作業用 <name_id> と、それを固めた一番新しい版との違い → {previous, previous_version, level, changes, version}。
    level：major（段の並び・名前・入力・割り当て・範囲・受け口・engine・name・規格が変わる）／minor（依頼文の文・段のモデルだけ）／same（変わっていない）／first（まだ固めた版が無い）。
    version＝固めるとなる版。pack と FWF の画面が同じ判定を使う。src＝作業用のフォルダ（無ければ DRAFTS/<name_id>）・root＝固めた版の置き場（無ければ元からある版）"""
    src = src or DRAFTS / name_id
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name_id or "") or not (src / "framework.json").exists():
        raise ValueError(f"作業用のフレームワークがありません：{src}")
    j, tpls = _read_dir(src)
    prev_id, prev_ver = latest_package(name_id, root)
    changes, level = [], None
    if prev_id:
        pj, ptpls = _read_dir((root or ROOT) / prev_id)
        struct = lambda st: [{k: s.get(k) for k in STRUCT_KEYS} for s in st]
        if struct(j["steps"]) != struct(pj["steps"]) or engines_of(j) != engines_of(pj) or j.get("name") != pj.get("name"):
            level = "major"
            old_ids, new_ids = [s["id"] for s in pj["steps"]], [s["id"] for s in j["steps"]]
            changes += [f"段 {x} を足した" for x in new_ids if x not in old_ids] + [f"段 {x} を外した" for x in old_ids if x not in new_ids]
            base = [k for k in STRUCT_KEYS if k != "variants"]               # モデル別の依頼文の足し引きは下の行で言う
            changes += [f"段 {s['id']} の並び・入力・割り当てを変えた" for s in j["steps"] if s["id"] in old_ids
                        and {k: s.get(k) for k in base} != {k: o.get(k) for o in pj["steps"] if o["id"] == s["id"] for k in base}]
            if [x for x in new_ids if x in old_ids] != [x for x in old_ids if x in new_ids]:
                changes.append("段の順番を変えた")
            if engines_of(j) != engines_of(pj):
                changes.append("使える動画生成モデルを " + "・".join(engines_of(j)) + " にした")
        if int(pj.get("spec") or 0) != SPEC:                           # 規格の無い版から規格 1 へ（段の中身が同じでも大きい変更に数える）
            level = "major"
            changes.append(f"規格 {SPEC}（受け口で読む形）に合わせた")
        mname = lambda m: (m or {}).get("model") and f"{m['model']}" + (f"・{m['effort']}" if m.get("effort") else "") or "割り当てのまま"
        changes += [f"段 {s['id']} のモデルを {mname(s.get('model'))} にした" for s in j["steps"] for o in pj["steps"] if o["id"] == s["id"] and (s.get("model") or None) != (o.get("model") or None)]
        if (j.get("edit") or {}) != (pj.get("edit") or {}):
            changes.append("編集の設定（字幕の見た目・BGM の音量・使ってよい遷移）を変えた")
        if (j.get("chat") or {}) != (pj.get("chat") or {}):
            changes.append("会話の設定（chat）を変えた")
        if (j.get("styles") or []) != (pj.get("styles") or []):
            changes.append("選べる画風を " + ("・".join(j.get("styles") or []) or "どれでも") + " にした")
        if ((j.get("image") or {}).get("model")) != ((pj.get("image") or {}).get("model")):
            changes.append("画像を作るモデルを " + (((j.get("image") or {}).get("model")) or "管理画面の設定のまま") + " にした")
        if {k: v for k, v in (j.get("image") or {}).items() if k != "model"} != {k: v for k, v in (pj.get("image") or {}).items() if k != "model"}:
            changes.append("画像の文に本体が付ける画風（image.style_text・style_card）を変えた")
        for k, ja in (("limits", "本体の値（limits：ビートの秒・1 話の長さ・話す速さ・カットの秒・話者の上限・やり直しの回数）"), ("render", "動画生成モデルに送る文に本体が足す物（render）"),
                      ("review", "審査の項目（review）"), ("bgm", "BGM の役目（bgm）"), ("voice", "人物の声の見本を AI で作るか（voice）"),
                      ("routes", "ルート（routes：作り方ごとの通る段の並び）"), ("picks", "作り始めの選択肢（picks）")):
            if (j.get(k) or {}) != (pj.get(k) or {}):
                changes.append(f"{ja}を変えた")
        changes += [f"段 {s['id']} で BGM の曲の指定を{'書く' if s.get('bgm') else '書かない'}ようにした" for s in j["steps"] for o in pj["steps"] if o["id"] == s["id"] and bool(s.get("bgm")) != bool(o.get("bgm"))]
        tname = lambda sid: "会話の指示書" if sid == "chat" else f"段 {sid.split('.')[0]} の直しの依頼文" if sid.endswith(".fix") else f"段 {sid.split('.')[0]} の {sid.split('.')[1]} 用の依頼文" if "." in sid else f"段 {sid} の依頼文"
        changes += [f"{tname(sid)}を変えた" for sid in tpls if sid in ptpls and tpls[sid] != ptpls[sid]]
        changes += [f"{tname(sid)}を足した" for sid in tpls if ("." in sid or sid == "chat") and sid not in ptpls]
        changes += [f"{tname(sid)}を外した" for sid in ptpls if ("." in sid or sid == "chat") and sid not in tpls]
        if not changes:
            return {"previous": prev_id, "previous_version": prev_ver, "level": "same", "changes": [], "version": None}
        level = level or "minor"
        a, b = _ver(prev_ver)
        auto = f"{a + 1}.0" if level == "major" else f"{a}.{b + 1}"
    else:
        auto = "1.0"
    return {"previous": prev_id, "previous_version": prev_ver, "level": level or "first", "changes": changes, "version": auto}


def pack(name_id, note="", version=None, today=None, src=None, root=None):
    """作業用 templates/frameworks_draft/<name_id>/ を固めた版 templates/frameworks/<name_id>_v<版>/ にする → {id, version, level, changes}。
    版は前の版と比べて決める（pack_diff）：段の並び・名前・入力・割り当て・範囲が変わる＝大（整数を上げる）、依頼文の文だけ＝小（小数を上げる）。
    変わっていなければ固めない。version を渡すとその版にする（最初の 1 回など。前の版より新しい番号だけ）。
    src・root は pack_diff と同じ（管理画面で足すときは、上げた zip を開いた一時フォルダ → ADDED）。一時フォルダに全部書いてから名前を付け替えて置く（途中で失敗しても半端な版を残さない）"""
    root = root or ROOT
    df = pack_diff(name_id, src, root)
    j, tpls = _read_dir(src or DRAFTS / name_id)
    bad = check(j, tpls)
    if bad:                                                            # 規格に合わない物は固めない（選ぶ欄に出てから作品が止まるのを防ぐ）
        raise ValueError("規格に合わない所があるので固められません：\n" + "\n".join(f"- {x}" for x in bad))
    prev_id, prev_ver, changes, level = df["previous"], df["previous_version"], df["changes"], df["level"]
    if level == "same":
        raise ValueError(f"前の版 v{prev_ver}（{prev_id}）から変わっていません")
    ver = _ver_str(version) if version else df["version"]
    if prev_id and _ver(ver) <= _ver(prev_ver):
        raise ValueError(f"版 v{ver} は前の版 v{prev_ver} より新しくありません")
    did = f"{name_id}_v{ver}"
    dst = root / did
    if dst.exists():
        raise ValueError(f"{did} はもうあります（固めた版は上書きしません）")
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / f".tmp_{did}_{os.getpid()}_{threading.get_ident()}"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    for sid, text in tpls.items():
        (tmp / f"{sid}.md").write_text(text, encoding="utf-8")
    meta = {"spec": SPEC, "name": j.get("name") or name_id, "version": ver, "date": today or time.strftime("%Y-%m-%d"), "engine": engines_of(j)[0], "engines": engines_of(j),
            "source": j.get("source") or "", "note": note, "previous": prev_id or "", "changes": changes, "steps": j["steps"]}
    if j.get("tool"):
        meta = {"spec": SPEC, "name": meta["name"], "tool": j["tool"], **{k: v for k, v in meta.items() if k not in ("spec", "name")}}   # 使う AI ツール（題に出る）
    for k in ("edit", "chat", "image", "voice", "styles", "no_default", "limits", "render", "review", "bgm", "routes", "picks"):   # 編集の設定・会話の設定・画像のモデル（image）も版に入れる（前は edit が落ち、Spine v7.0 に BGM の音量 lowmid が入っていなかった）。本体の値・送る文・審査の項目・BGM の役目も
        if j.get(k):
            meta[k] = j[k]
    (tmp / "framework.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    try:
        tmp.rename(dst)
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)
        raise ValueError(f"{did} はもうあります（固めた版は上書きしません）")
    return {"id": did, "version": ver, "level": level, "changes": changes, "previous": prev_id}


def list_drafts():
    """作業用のフレームワーク → [{id, name, steps}]"""
    out = []
    for d in sorted(DRAFTS.glob("*/framework.json")):
        try:
            j = json.loads(d.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"id": d.parent.name, "name": j.get("name") or d.parent.name, "steps": len(j.get("steps") or [])})
    return out


def draft_from(pkg_id, name_id):
    """固めた版 templates/frameworks/<pkg_id>/ を写して作業用 templates/frameworks_draft/<name_id>/ を作る（同じ名前があれば作らない）"""
    real, j = _meta(pkg_id)
    if not j:
        raise ValueError(f"固めた版「{pkg_id}」がありません")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name_id or "") or "_v" in name_id or ".." in name_id:   # 「.」も使える（gpt-6.1-sol。固めた版の名前と同じ決まり）
        raise ValueError("作業用の名前は英数字・.・-・_ で（「_v」は版の印なので使えません）")
    dst = DRAFTS / name_id
    if dst.exists():
        raise ValueError(f"作業用「{name_id}」はもうあります")
    j, tpls = _read_dir(_dir(real))                                    # 規格の無い版から作るときも、作業用は規格 1 の形（受け口を段に書く）
    dst.mkdir(parents=True)
    for sid, text in tpls.items():
        (dst / f"{sid}.md").write_text(text, encoding="utf-8")
    keep = {"spec": SPEC, **{k: j[k] for k in ("name", "tool", "engine", "engines", "source", "steps") if k in j}}
    keep["source"] = f"{real} から作った作業用" + (f"（{keep['source']}）" if keep.get("source") else "")
    (dst / "framework.json").write_text(json.dumps(keep, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return name_id


# --- 管理画面で足す・隠す・取り出す ----------------
# 足した版は ADDED（Docker では /data/frameworks_added。プログラムを入れ替えても消えない）に置く。中身は元からある版と同じ形で、読むのは _dir を通す。
# 名前（中の id）が元からある版と同じ物は足せない（あとで GitHub から同じ名前が来たら元からある方を使い、一覧で知らせる）。
# 足した版は既定にしない（list_frameworks で元からある版の後ろ）。消さずに隠す（作った作品は名前で読みに行くので、消すと続きが作れない）。
ZIP_MAX_BYTES = 2 * 1024 * 1024                                        # 上げる zip の大きさ（Spine の 1 版は zip で約 30KB）
ZIP_MAX_FILES = 200                                                    # zip の中の数
ZIP_MAX_TOTAL = 5 * 1024 * 1024                                        # 開いた中身の合計（小さな zip が開くと巨大になる物を断る）
_add_lock = threading.Lock()                                           # 2 人が同時に足しても同じ版の番号にしない


def registry():
    """足した版の控え：{版の id: {by, by_name, at, note, hidden}}"""
    p = ADDED / REGISTRY
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, ValueError):
        return {}


def _save_registry(reg):
    ADDED.mkdir(parents=True, exist_ok=True)
    tmp = ADDED / f".{REGISTRY}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, ADDED / REGISTRY)


def builtin_names():
    """元からある版の名前（中の id。<名前>_v<版> の <名前> と、つなぎの古い名前）"""
    return {re.sub(r"_v\d+\.\d+$", "", d.parent.name) for d in ROOT.glob("*/framework.json")} if ROOT.exists() else set()


STANDARD = "_standard"                   # 「標準（今の全自動）」を隠す印（登録簿のキー。版の id には「_」で始まる物は無い）


def is_hidden(did):
    """管理画面で隠した版か（隠した版は作り始める欄に出さず、新しい作品にも使わせない。作っている作品は続けられる）。元からある版も隠せる"""
    return bool(did) and _dir(did) is not None and bool((registry().get(did) or {}).get("hidden"))


def standard_hidden():
    """作り始める欄の「標準（今の全自動）」を隠しているか（欄に出さないだけで、API で作る作品は止めない）"""
    return bool((registry().get(STANDARD) or {}).get("hidden"))


def default_for(studio):
    """新しい作品の既定のフレームワーク（作り始める欄の既定と同じ決まり：その動画生成モデルで使える、隠していない元からある版の先頭＝一番新しい版）→ list_frameworks の 1 件か None。
    工場もこれで作る（最新の FW を使う）。画面の frameworkOf と同じ"""
    eng = engine_for({})                                                 # 既定の動画生成モデルの依頼文の種類
    cands = [f for f in list_frameworks() if not f["added"] and not f["no_default"]]
    return next((f for f in cands if eng in f["engines"]), cands[0] if cands else None)   # そのモデル用の依頼文を持つ版を先に。無ければ共通の依頼文で動く先頭の版   # no_default の版（DramaSkills など）は選べるが既定にしない


def _junk(name):
    """zip に OS が勝手に入れる物（Mac の __MACOSX・.DS_Store、Windows の Thumbs.db など）"""
    parts = name.split("/")
    return parts[0] == "__MACOSX" or any(x.startswith(".") for x in parts if x) or parts[-1].lower() in ("thumbs.db", "desktop.ini")


def _unzip(data, dst):
    """上げた zip から framework.json と依頼文（.md）を dst に出す。フォルダが 1 段あっても無くてもよい。日本語の理由で ValueError"""
    import io
    import zipfile
    if len(data) > ZIP_MAX_BYTES:
        raise ValueError(f"zip が大きすぎます（{ZIP_MAX_BYTES // 1024 // 1024}MB まで）")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("zip のファイルではありません")
    every = [i for i in zf.infolist() if not i.is_dir()]
    if len(every) > ZIP_MAX_FILES or sum(i.file_size for i in every) > ZIP_MAX_TOTAL:
        raise ValueError(f"zip の中身が多すぎます（{ZIP_MAX_FILES} 個・{ZIP_MAX_TOTAL // 1024 // 1024}MB まで）")
    for i in every:                                                    # 余計な物を除く前に見る（外を指す名前を「.」で始まる物として黙って捨てない）
        if i.filename.startswith("/") or ".." in i.filename.split("/"):
            raise ValueError(f"zip の中の名前が正しくありません：{i.filename}")
        if (i.external_attr >> 16) & 0o170000 == 0o120000:              # リンク（ほかの場所を指す物）は受けない
            raise ValueError(f"zip にリンクが入っています：{i.filename}")
    infos = [i for i in every if not _junk(i.filename)]
    tops = [i for i in infos if i.filename.split("/")[-1] == "framework.json"]
    if len(tops) != 1:
        raise ValueError("zip に framework.json がありません" if not tops else "zip に framework.json が 2 つ以上あります（1 つの版だけを zip にしてください）")
    base = tops[0].filename[:-len("framework.json")]
    for i in infos:
        if not i.filename.startswith(base) or "/" in i.filename[len(base):]:
            raise ValueError(f"framework.json と同じフォルダに無いファイルがあります：{i.filename}")
        name = i.filename[len(base):]
        if name != "framework.json" and not re.fullmatch(r"[A-Za-z0-9_]+(\.[a-z0-9]+)?\.md", name):
            raise ValueError(f"使えないファイルです：{name}（framework.json と、段の id の .md だけ）")
        try:
            text = zf.read(i).decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"文字コードが UTF-8 ではありません：{name}")
        (dst / name).write_text(text, encoding="utf-8")
    try:
        j = json.loads((dst / "framework.json").read_text(encoding="utf-8"))
    except ValueError as e:
        raise ValueError(f"framework.json が読めません（{e}）")
    if not isinstance(j, dict):
        raise ValueError("framework.json が読めません（{ } の形ではありません）")
    if int(j.get("spec") or 0) > SPEC:
        raise ValueError(f"規格 {j.get('spec')} は、この Motto Studio（規格 {SPEC} まで）では読めません")
    return j


def add_from_zip(data, name_id, user=None, note="", today=None, title_name=None):
    """管理画面で上げた zip を点検して、足した版として固める → {id, version, level, changes, previous, unready}。
    規格に合わない・試しの答えが全部の段を通らない物は足さない（日本語の理由で ValueError。理由が複数のときは 1 行ずつ）。
    鍵の要る送り先のアカウントが無いことは足す妨げにしない（あとで管理画面で足せる）。unready に入れて知らせるだけ"""
    import tempfile
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name_id or "") or "_v" in name_id or ".." in name_id or len(name_id) > 40:
        raise ValueError("名前は英数字・.・-・_ で 40 字まで（「_v」は版の印なので使えません）")
    if name_id in builtin_names():
        raise ValueError(f"名前「{name_id}」は元からあるフレームワークと同じです。別の名前にしてください（元からある物を良くした版は GitHub の PR で出します）")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp)
        raw = _unzip(data, src)
        if (title_name or "").strip():                                 # 画面に出る名前（入力欄。zip の name より優先）
            raw["name"] = title_name.strip()[:40]
            (src / "framework.json").write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
        shown = {(jj.get("name") or "") for _i, _d, jj, added in _all_packages() if not added}
        if (raw.get("name") or "").strip() in shown:
            raise ValueError(f"画面に出る名前「{raw.get('name')}」は元からあるフレームワークと同じです。見分けられるよう、別の名前を入れてください")
        j, tpls = _read_dir(src)
        bad = check(j, tpls)
        if bad:
            raise ValueError("規格に合わない所があるので足せません：\n" + "\n".join(f"- {x}" for x in bad))
        for eng in engines_of(j):                                      # 適合試験：試しの答えを全部の段に流す（言語モデルは呼ばない）
            try:
                dry_run(j, tpls, eng)
            except Exception as e:
                raise ValueError(f"試しの答えを流すと止まります（{eng}）：{e}")
        with _add_lock:
            res = pack(name_id, note=note, today=today, src=src, root=ADDED)
            reg = registry()
            reg[res["id"]] = {"by": (user or {}).get("id") or "", "by_name": (user or {}).get("name") or (user or {}).get("id") or "",
                              "at": time.strftime("%Y-%m-%d %H:%M"), "note": note or "", "hidden": False}
            _save_registry(reg)
    res["unready"] = unready(get(res["id"]))
    return res


def set_hidden(did, hidden):
    """版を隠す・戻す（元からある版も）。STANDARD は作り始める欄の「標準（今の全自動）」。印は登録簿（ADDED/_registry.json）に置き、固めた版の中身は変えない"""
    if did != STANDARD:
        real, _j = _meta(did)
        if not _dir(did) or real != did:                                  # つなぎ（alias_of の古い名前）は隠せない（中身は別の版）
            raise ValueError("そのフレームワークはありません")
    with _add_lock:
        reg = registry()
        reg.setdefault(did, {})["hidden"] = bool(hidden)
        _save_registry(reg)


def export_zip(did):
    """固めた版を zip に（中は <版の id>/framework.json と依頼文）→ (ファイル名, バイト列)。上げ直すとき・同僚が元にするとき用"""
    import io
    import zipfile
    d = _dir(_meta(did)[0] or "")
    if not d:
        raise ValueError(f"フレームワーク「{did}」がありません")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(d.iterdir()):
            if p.is_file() and (p.name == "framework.json" or p.suffix == ".md"):
                zf.write(p, f"{d.name}/{p.name}")
    return f"{d.name}.zip", buf.getvalue()


def admin_list():
    """管理画面の一覧：元からある版と足した版の全部（隠した版も）→ [{id, title, name, version, date, added, hidden, by_name, at, note, steps, engines, models, problems, unready, shadowed}]。
    problems＝今の Motto Studio での点検の結果（足したときに通っても、あとで本体が変わると落ちることがある。言語モデルは呼ばないのでお金は使わない）"""
    reg, names = registry(), builtin_names()
    out = []
    for did, d, j, added in _all_packages():
        try:
            jj, tpls = _read_dir(d)
            problems = check(jj, tpls)
        except (OSError, ValueError, KeyError, TypeError) as e:
            jj, problems = j, [f"読めません（{e}）"]
        r = reg.get(did) or {}
        models = []
        for st in jj.get("steps") or []:
            m = st.get("model") or {}
            label = "・".join(x for x in (m.get("provider"), m.get("model"), m.get("effort")) if x)   # 空＝管理画面の ② の割り当てのまま（画面が言葉にする）
            if label not in models:
                models.append(label)
        try:
            ur = unready(get(did)) if not problems else []
        except Exception:
            ur = []
        out.append({"id": did, "title": _title(jj), "name": jj.get("name") or did, "version": _ver_str(jj.get("version")), "date": str(jj.get("date") or ""),
                    "added": added, "hidden": bool(r.get("hidden")), "by_name": r.get("by_name") or "", "at": r.get("at") or "", "note": r.get("note") or jj.get("note") or "",
                    "steps": len(jj.get("steps") or []), "engines": engines_of(jj), "models": models, "problems": problems, "unready": ur,
                    "shadowed": bool(added and re.sub(r"_v\d+\.\d+$", "", did) in names),
                    "too_new": int(jj.get("spec") or 0) > SPEC})
    builtin_ids = {x["id"] for x in out if not x["added"]}
    for d in sorted(ADDED.glob("*/framework.json")) if ADDED.exists() else []:   # 足したあとで、元からある版に同じ id が来た物（元からある方を使う）
        if d.parent.name in builtin_ids and not d.parent.name.startswith("."):
            r = reg.get(d.parent.name) or {}
            out.append({"id": d.parent.name, "title": d.parent.name, "name": d.parent.name, "version": "", "date": "", "added": True, "hidden": True,
                        "by_name": r.get("by_name") or "", "at": r.get("at") or "", "note": "", "steps": 0, "engines": [], "models": [],
                        "problems": [], "unready": [], "shadowed": True, "too_new": False})
    return sorted(out, key=lambda x: (x["added"], x["date"], _ver(x["version"])), reverse=True)   # 管理画面では足した版を先に


def framework_of(pj):
    """作品のフレームワークの id（今の全自動の作品は空）"""
    return ((pj or {}).get("settings") or {}).get("framework") or ""


MAIN_ROUTE = "main"                                                    # ルートを書いた FW の、いつものルート（構想から・原作から）
ROUTE_KEYS = ("name", "steps", "use", "limits", "render")              # ルートに書ける物：名前・通る段の id・代わりの段・このルートの本体の値と送る文の設定


def route_of(pj):
    """作品が通るルートの名前（settings.fw_route。書いていなければ空＝いつものルート）"""
    return str(((pj or {}).get("settings") or {}).get("fw_route") or "")


def route_names(j):
    """FW に書いてあるルートの名前（書いていない FW は空）"""
    rs = (j or {}).get("routes")
    return list(rs) if isinstance(rs, dict) else []


def on_route(j, route=""):
    """FW の中身（framework.json か get() の中身）を、そのルートが通る段だけにした物（復刻は Spine のルートの 1 つ）。
    Spine は道具（段）の箱で、ルート＝通る段の並び。routes: {"main": {"steps": [段の id]}, "remake": {"steps": […], "use": {"R": "RB"}, "limits": {…}, "render": {…}}}。
    use＝このルートでの代わりの段（後ろの段の入力「R」を「RB」の結果に読み替える）。limits・render はこのルートだけの値（書けば FW 全体の値の代わり）。
    ルートを書いていない FW（今までの版）はそのまま。知らない名前のルートは、いつものルート"""
    rs = (j or {}).get("routes")
    if not isinstance(rs, dict) or not rs:
        return j
    r = rs.get(route or MAIN_ROUTE) or rs.get(MAIN_ROUTE) or {}
    keep, use, steps = list(r.get("steps") or []), dict(r.get("use") or {}), []
    for s in j.get("steps") or []:
        if s.get("id") not in keep:
            continue
        if any(i.get("from") in use for i in s.get("inputs") or []):
            s = dict(s, inputs=[dict(i, **{"from": use.get(i.get("from"), i.get("from"))}) for i in s["inputs"]])
        steps.append(s)
    out = {k: v for k, v in j.items() if k != "routes"}
    out["steps"] = steps
    for k in ("limits", "render"):
        if r.get(k) is not None:
            out[k] = r[k]
    return out


def of(pj):
    """作品のフレームワークの中身（get と同じ形）を、その作品のルートが通る段だけにした物（無ければ None）。作品の段を流す所・見せる所はここを通す"""
    d = get(framework_of(pj))
    return on_route(d, route_of(pj)) if d else None




def image_models():
    """FW の framework.json の image.model に書ける画像モデル（OpenAI 互換の Images API のモデル）"""
    from . import openai_image as OI
    return [OI.PREFIX + m for m in dict.fromkeys(list(OI.MODELS) + [OI.model()])]


def image_model_of(pj):
    """作品の FW が決めた画像モデル（"openai:gpt-image-2" など。決めていなければ None＝管理画面の設定のまま）。
    画像をどのモデルで作るかは FW が決める"""
    did = framework_of(pj)
    j = _meta(did)[1] if did else None
    m = ((j or {}).get("image") or {}).get("model") if isinstance((j or {}).get("image"), dict) else None
    return m if m in image_models() else None


def styles_of(pj):
    """作品の FW が選べるようにした画風（art_style のキーの一覧。空＝どれでも）。例：v8.1 はスターだけ"""
    did = framework_of(pj)
    j = _meta(did)[1] if did else None
    return [x for x in ((j or {}).get("styles") or []) if isinstance(x, str)]


def title_of(pj):
    d = of(pj)
    return d["title"] if d else ""


# --- 本体の固定値を FW が決める欄（本体が決めると FW の可能性が潰れる） ---------------
# どの欄も任意。書かない FW（Spine の全版）は今の値のまま＝今と同じ動き・同じ送る文。本体に残すのは、動画生成モデルが作れる秒の範囲（FW の値はこの中に収める）・
# 解像度・受け口の書式・モデルの文の形の殻・読みのひらがなの点検。値を読むのはここの関数だけ（各所はこれを呼ぶ）
LIMIT_KEYS = ("beat_seconds", "episode_seconds", "line_band", "speech", "cut_len", "cut_add", "cut_max", "size_min", "max_speakers", "redo_max", "retry_max", "act_sec")   # framework.json の limits に書ける物（retry_max＝一括生成の自動の作り直しの上限。act_sec＝セリフのあるカットのト書き 1 行の最低の秒）
RENDER_DEFAULT = {"style_text": True, "house_rules": True, "people_count": True, "round_shots": True, "dialogue": "reading"}   # framework.json の render（動画生成モデルに送る文に本体が足す物を切る）の既定
DIALOGUE_MODES = ("reading", "text", "script")                         # render.dialogue：reading＝セリフを読みのひらがなにして演技の英文を差し込む（今）／text＝脚本のセリフの文のまま・演技の英文なし／script＝脚本のセリフの文（漢字かな交じり）のまま・演技の英文は差し込む（Seedance 2.0 は全部ひらがなだと語の切れ目を失って読み違えることがある。作り比べ：5 か所中 ひらがな 5・漢字かな交じり 1）
REVIEW_ACTIONS = ("retry", "trim", "note", "human")                    # review.keys の action：retry 作り直す／trim 頭を切って確定（今の head_asset と同じ道具）／note 記録だけ／human 作り直さず人の審査に回す
CHAT_BASES = ("full", "ops")                                           # chat.base：full＝制作段階の核の指示書を全部（今）／ops＝作品の操作の仕方の部分だけ
_FW_CACHE = {}                                                         # (版の id, framework.json の更新時刻) → 中身（固めた版は上書きしないので、読み直しは時刻が変わったときだけ）


def fw_json(pj):
    """作品の FW の framework.json の中身（FW の作品でなければ {}）。適合試験の試しの作品は、作業用の中身（_fw_draft）を読む"""
    if isinstance(pj, dict) and isinstance(pj.get("_fw_draft"), dict):
        return on_route(pj["_fw_draft"], route_of(pj))
    did = framework_of(pj)
    d = _dir(did) if did else None
    if not d:
        return {}
    try:
        key = (did, (d / "framework.json").stat().st_mtime_ns, route_of(pj))
    except OSError:
        return {}
    if key not in _FW_CACHE:
        real, j = _meta(did)
        _FW_CACHE[key] = on_route(j or {}, route_of(pj))               # 作品のルートの値（limits・render はルートが書いていればそれ）
    return _FW_CACHE[key]


def limit(pj, key, default=None):
    """FW の limits の値（書いていなければ default＝本体の今の値）"""
    v = (fw_json(pj).get("limits") or {}).get(key)
    return default if v is None else v


def beat_range(pj):
    """FW が決めた、作品の動画生成モデル（engine_of）のビートの秒 (最短, 最長)。書いていなければ None（本体の今の範囲）"""
    v = (limit(pj, "beat_seconds") or {}).get(engine_of(pj))
    return (float(v[0]), float(v[1])) if isinstance(v, (list, tuple)) and len(v) == 2 else None


def speech_rate(pj):
    """FW が決めたセリフの秒の式 (1 秒の読みの拍（かな）, ゆとりの秒)。書いていなければ None（本体の今の式：framework.SPEECH_RATE と P.speech_cps・P.SPEECH_PAD）"""
    v = limit(pj, "speech")
    return (float(v.get("rate") or SPEECH_RATE[0] * READ_PER_CHAR), float(v["pad"] if v.get("pad") is not None else SPEECH_RATE[1])) if isinstance(v, dict) and v else None


def render_opt(pj, key):
    """FW の render の欄（書いていなければ RENDER_DEFAULT＝今の送る文）"""
    v = (fw_json(pj).get("render") or {}).get(key)
    return RENDER_DEFAULT[key] if v is None else v


def voice_samples(pj):
    """作品の FW が、人物の声の見本を AI で作ると決めているか（framework.json の voice.samples。書いていなければ作らない）"""
    v = fw_json(pj).get("voice") if framework_of(pj) else None
    return bool(isinstance(v, dict) and v.get("samples"))


def image_opt(pj, key):
    """FW の image の style_text・style_card（書いていなければ true＝本体が画風を付ける）"""
    im = fw_json(pj).get("image")
    v = im.get(key) if isinstance(im, dict) else None
    return True if v is None else bool(v)


def chat_base(pj):
    """FW の chat.base（書いていなければ full）"""
    ch = fw_json(pj).get("chat")
    return (ch.get("base") if isinstance(ch, dict) else None) or "full"


def bgm_roles(pj):
    """作品の BGM の役目 [(キー, 日本語名)]。FW の bgm.roles（{キー: 名前}）があればそれ、無ければ music.ROLES（16）"""
    from . import music as MU
    r = (fw_json(pj).get("bgm") or {}).get("roles") if isinstance(fw_json(pj).get("bgm"), dict) else None
    return [(k, str(v)) for k, v in r.items()] if isinstance(r, dict) and r else list(MU.ROLES)


EP_CHARS_PER_SEC = (4.0, 4.4)                                          # 1 話のセリフの字数の目安 ÷ 1 話の秒（Spine の依頼文に書いてあった「2分30秒・約600〜660字」と同じ割合。FW の limits.ep_chars_per_sec で変えられる）


def placeholder_values(pj, ep=None):
    """依頼文の差し込み {BEAT_MIN}・{BEAT_MAX}（作品の動画生成モデルの実際のビートの秒）・{EP_SECONDS}（1 話の目安の秒）・{LINE_MIN}・{LINE_MAX}（行の秒の合計の帯）・{EP_CHARS_MIN}・{EP_CHARS_MAX}（1 話のセリフの字数の目安）"""
    from . import models as M
    vm = M.video_model(pj)
    lo = P.beat_min_seconds(pj, float(min(M.allowed_seconds(vm)) if vm.fixed_seconds else vm.min_seconds))
    t = float(((pj or {}).get("settings") or {}).get("target_seconds") or limit(pj, "episode_seconds", P.ORIGINAL_EP_SECONDS))
    band = limit(pj, "line_band", P.LINE_BAND)
    hi = float(P.beat_max_seconds(pj, ep))
    chars = limit(pj, "ep_chars_per_sec", EP_CHARS_PER_SEC)
    return {"BEAT_MIN": f"{lo:g}", "BEAT_MAX": f"{hi:g}", "EP_SECONDS": f"{t:g}",
            "LINE_MIN": f"{round(t * float(band[0]), 1):g}", "LINE_MAX": f"{round(t * float(band[1]), 1):g}",
            "SD_CHARS": str(sd_chars(hi, P.speech_pad(pj))),
            "EP_CHARS_MIN": str(int(round(t * float(chars[0]) / 10.0)) * 10), "EP_CHARS_MAX": str(int(round(t * float(chars[1]) / 10.0)) * 10)}   # 1 話のセリフの字数の目安（1 話の秒 × 字/秒。10 字に丸める。150 秒なら 600〜660 字）               # 1 ビートのセリフの字数の上限（そのまま復刻の Seedance のビート表）


SD_LINES = 3                                                           # 1 ビートの字数の上限で見込むセリフの行の数（Seedance は 1 ビート 3 カットまで）
READ_PER_CHAR = 1.23                                                   # 読み（かな）の字数 ÷ セリフの字数（実測：471 作品・30,544 行の全体）


def sd_chars(hi, pad=None):
    """1 ビートのセリフの字数の上限：SD_LINES 行を、生成前の点検と同じ式（P.speech_seconds：読みの字数 ÷ 話す速さ ＋ 行ごとのゆとり）で最長 hi 秒に入れる字数。
    前は最長 × 6（15 秒で 90 字）で、漢字の多い行は読みで最長を超え、ビート表を書き直すたびに別のビートが超えた"""
    return int((hi - SD_LINES * (P.SPEECH_PAD if pad is None else pad)) * P.SPEECH_CPS / READ_PER_CHAR)


def fill_limits(pj, text, ep=None):
    """依頼文の {BEAT_MIN}・{BEAT_MAX}・{EP_SECONDS}・{LINE_MIN}・{LINE_MAX} を値にする（書いていない依頼文はそのまま）"""
    if not re.search(r"\{(BEAT_MIN|BEAT_MAX|EP_SECONDS|LINE_MIN|LINE_MAX|SD_CHARS|EP_CHARS_MIN|EP_CHARS_MAX)\}", text or ""):
        return text
    for k, v in placeholder_values(pj, ep).items():
        text = text.replace("{" + k + "}", v)
    return text


# --- 作品の中の置き場と進み具合 ----------------------------------------------------

def work_dir(slug, ep_id=None):
    d = P.PROJECTS_DIR / slug / "framework"
    return d / ep_id if ep_id else d


def output(slug, sid, ep_id=None):
    p = work_dir(slug, ep_id) / f"{sid}.md"
    return p.read_text(encoding="utf-8") if p.exists() else None


def state(pj):
    return pj.setdefault("framework", {"series_done": False, "eps": {}, "errors": {}})


def series_ready(pj):
    return bool((pj.get("framework") or {}).get("series_done"))


def ep_done(pj, ep_id):
    return list((((pj.get("framework") or {}).get("eps") or {}).get(ep_id) or {}).get("done") or [])


CONCEPT_MIN = 4                                                         # 構想の字数の下限（「復讐モノ」で足りる）
CONCEPT_EPISODES = (1, 100)                                             # 構想から作る作品の全部の話数（settings.concept_episodes）
NO_PICK = "（指定なし）"                                                  # くじの段（pick）で案が読めなかったとき
PICK_GENRES_MAX = 2                                                     # 構想をタップで選ぶ版：一度に選べるジャンルの数の上限（版が genres_max で小さくできる）


def picks_of(d):
    """構想をタップで選ぶ版の選択肢（framework.json の picks）→ {genres: [{name, note}], targets: [{name, note}], max} か None。
    picks のある版は、構想の文を書かせず、ジャンル（max 個まで）とターゲットを選ばせる（構想はタップだけで選べる）。
    選択肢の中身は版が持つ（本体は名前を見せて、選んだ物を構想の文にして渡すだけ）。picks の無い版・形の合わない版は None＝今までどおり構想の文を書く"""
    pk = (d or {}).get("picks")
    if not isinstance(pk, dict):
        return None

    def items(key):
        out = []
        for x in pk.get(key) or []:
            x = {"name": x} if isinstance(x, str) else x if isinstance(x, dict) else {}
            name = str(x.get("name") or "").strip()
            if name and name not in [o["name"] for o in out]:
                out.append({"name": name, "note": str(x.get("note") or "").strip()})
        return out
    genres, targets = items("genres"), items("targets")
    if not genres:
        return None
    try:
        mx = int(pk.get("genres_max") or PICK_GENRES_MAX)
    except (TypeError, ValueError):
        mx = PICK_GENRES_MAX
    return {"genres": genres, "targets": targets, "max": max(1, min(mx, PICK_GENRES_MAX, len(genres)))}


def concept_from_picks(picks, genres, target):
    """選んだジャンルとターゲットを、版の原作の段に渡す構想の文にする → (構想の文, ジャンルの名前の並び, ターゲットの名前)。
    選び方が合わなければ ValueError（文は画面にそのまま出す）。画面とコマンドの両方がここを通る"""
    names = [g["name"] for g in picks["genres"]]
    got = []
    for g in genres if isinstance(genres, (list, tuple)) else []:
        g = str(g).strip()
        if g in names and g not in got:
            got.append(g)
    if not got or len(got) != len([g for g in genres if str(g).strip()]):
        raise ValueError("ジャンルを選んでください")
    if len(got) > picks["max"]:
        raise ValueError(f"ジャンルは {picks['max']} つまでです")
    tg = str(target or "").strip()
    if picks["targets"] and tg not in [t["name"] for t in picks["targets"]]:
        raise ValueError("ターゲットを選んでください")
    label = lambda xs, n: next((f"{x['name']}（{x['note']}）" if x["note"] else x["name"] for x in xs if x["name"] == n), n)   # 名前（版の書いた補足）
    lines = ["ジャンル：" + " ＋ ".join(label(picks["genres"], g) for g in got)]
    if picks["targets"]:
        lines.append("ターゲット：" + label(picks["targets"], tg))
    return "\n".join(lines), got, tg if picks["targets"] else ""


def novel_part(d):
    """「原作の段」の段の id：作品に 1 回の段のうち、原作の受け口（novel）の段とそれより前の段。
    構想から作る作品だけが流し、原作から作る作品は渡された原作を使うので飛ばす。原作の受け口の無い版は空（構想から作れない）"""
    steps = [s for s in (d or {}).get("steps") or [] if _scope(s) == "series"]
    ids = [s["id"] for s in steps]
    at = next((i for i, s in enumerate(steps) if s.get("output") == "novel"), None)
    return ids[:at + 1] if at is not None else []


def series_skip(pj, d):
    """この作品で流さない、作品に 1 回の段（原作から作る作品の原作の段）"""
    return set() if P.is_concept(pj) else set(novel_part(on_route(d, route_of(pj))))


def concept_total(pj):
    """構想から作る作品の全部の話数（{TOTAL}）"""
    try:
        return int(((pj or {}).get("settings") or {}).get("concept_episodes") or 0)
    except (TypeError, ValueError):
        return 0


def next_step(pj, ep_id):
    """この話でまだ済んでいない最初の段（全部済んでいれば None）。版ごとの段（scope version＝審査・プロンプトの点検）は一括生成が版ごとに呼ぶので数えない"""
    d = of(pj)
    done = ep_done(pj, ep_id)
    return next((s["id"] for s in d["steps"] if _scope(s) == "episode" and s["id"] not in done), None) if d else None


def next_series_step(pj):
    """作品に 1 回の段（scope series）のうち、まだ済んでいない最初の段（全部済んでいれば None）。何個でも並べられる（原作の段 → 設計 など）。
    原作から作る作品は原作の段を飛ばす"""
    d = of(pj)
    done = (((pj.get("framework") or {}).get("series") or {}).get("done")) or []
    skip = series_skip(pj, d)
    return next((s["id"] for s in d["steps"] if _scope(s) == "series" and s["id"] not in done and s["id"] not in skip), None) if d and not series_ready(pj) else None


def mark_done(pj, d, sid, ep_id=None):
    """段が済んだ印（話ごとの段は話に、作品に 1 回の段は作品に）。作品に 1 回の段が全部済んだら（流さない原作の段は除く）、話ごとの段へ進める（series_done）"""
    d = on_route(d, route_of(pj))                                      # 箱まるごとの中身を渡されても、作品のルートが通る段だけで数える
    st = state(pj)
    if ep_id:
        done = st["eps"].setdefault(ep_id, {"done": []})["done"]
    else:
        done = st.setdefault("series", {"done": []})["done"]
    if sid not in done:
        done.append(sid)
    if not ep_id:
        skip = series_skip(pj, d)
        st["series_done"] = all(s["id"] in done for s in d["steps"] if _scope(s) == "series" and s["id"] not in skip)


def step_name(pj, sid):
    d = of(pj) or {"steps": []}
    return next((s["name"] for s in d["steps"] if s["id"] == sid), sid)


def busy(slug):
    with _lock:
        return slug in _busy


def start(slug, sid, ep_id=None):
    """段を裏で流す（終わると作品に書き、次の全自動の見回りが次の段へ進む）"""
    with _lock:
        if slug in _busy:
            return False
        _busy[slug] = (sid, time.time())
    if ep_id:
        try:
            sync_ep_target(slug, ep_id)                                 # 復刻の作品：話の段の前に 1 話の長さを原片に合わせる
        except Exception as e:
            print(f"[フレームワーク] {slug}: 話の長さを合わせられませんでした（{e}）", flush=True)
    threading.Thread(target=_run, args=(slug, sid, ep_id), daemon=True).start()
    return True


def sync_ep_target(slug, ep_id):
    """複刻の作品：話の段を流す前に、1 話の長さ（target_seconds）をその話の原片の長さに合わせる（5 話の平均 169 秒で 214 秒の第 1 話を詰め、セリフが続けて速くなった）。
    話の長さは remake.ep_seconds（取ったときに測った原片の秒＋改編案で足した秒）。無ければ何もしない"""
    pj = P.load(slug)
    secs = ((pj.get("remake") or {}).get("ep_seconds") or {})
    ep = next((e for e in pj.get("episodes") or [] if e.get("id") == ep_id), None)
    want = secs.get(str((ep or {}).get("n"))) if ep else None
    if want and int(round(float(want))) != int(float((pj.get("settings") or {}).get("target_seconds") or 0)):
        P.update_fresh(slug, lambda p: p["settings"].update(target_seconds=int(round(float(want)))))


def start_fill_prompts(slug, ep_id, ns):
    """生成プロンプトの抜けたビート ns だけを、生成プロンプトの段に裏で書かせる（全自動の書き足し）"""
    with _lock:
        if slug in _busy:
            return False
        _busy[slug] = ("prompts_fill", time.time())

    def run():
        try:
            pj = P.load(slug)
            ep = next(e for e in pj.get("episodes") or [] if e["id"] == ep_id)
            got = redo_prompts(pj, ep, {n: "生成プロンプトがまだ無い（または脚本が変わって古い）。ビート表のこのビートを書き出す" for n in ns})

            def _w(p):
                for c in p.get("cuts") or []:
                    if c["n"] in got:
                        c["prompt_en"], c["prompt_en_stale"] = got[c["n"]], False
                        P.apply_on_screen(p, c)
            P.update_fresh(slug, _w)
        except Exception:
            traceback.print_exc()
        finally:
            with _lock:
                _busy.pop(slug, None)
    threading.Thread(target=run, daemon=True).start()
    return True


# --- 原作の章 ---------------------------------------------------------------------

_KANJI = {"〇": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _num(s):
    """「12」「十二」「二十」→ 数（読めなければ None）"""
    s = unicodedata.normalize("NFKC", s or "").strip()
    if s.isdigit():
        return int(s)
    if not s or any(ch not in _KANJI and ch not in "十百" for ch in s):
        return None
    total, cur = 0, 0
    for ch in s:
        if ch in _KANJI:
            cur = _KANJI[ch]
        else:                                                          # 十・百
            total += (cur or 1) * (10 if ch == "十" else 100)
            cur = 0
    return total + cur


def novel_chapters(novel):
    """原作を章に分ける：{章の番号: 本文}（行の頭に「第◯章」の見出しがある原作だけ。無ければ空）"""
    out, cur = {}, None
    for line in novel.split("\n"):
        m = re.match(r"^\s*第([0-9０-９〇一二三四五六七八九十百]+)章", line)
        n = _num(m.group(1)) if m else None
        if n is not None:
            cur = n
        if cur is not None:
            out.setdefault(cur, []).append(line)
    return {k: "\n".join(v).strip() for k, v in out.items()}


SRC_COLS = ("原作の使う所", "原作の章")                                 # 設計の全話の表の「原作の使う所」の列の見出し。依頼文は「原作の使う所（章）」だが、答えが「原作の章」と書くことがある（読めないと止まる）


def _table_rows(design, col_word):
    """設計の全話 → [(話の番号, 題, {見出し: 中身})]（col_word（1 語か語の並び）のどれかを含む見出しのある表。表が無ければ「### 第1話「題」」＋「- **原作**：第1章」の箇条書き）"""
    words = (col_word,) if isinstance(col_word, str) else tuple(col_word)
    return _md_table_rows(design, words) or _heading_rows(design, words)


def _heading_rows(design, words):
    """見出しと箇条書きで書いた全話（表でなく「### 第1話「300万円の指輪」」＋「- **原作**：第1章」で返ることがある）"""
    rows, cur = [], None
    for line in (design or "").split("\n"):
        t = unicodedata.normalize("NFKC", line).strip()
        m = re.match(r"^#{1,6}\s*第\s*([0-9〇一二三四五六七八九十百]+)\s*話[\s.:：、・]*(.*)$", t)
        if m and _num(m.group(1)) is not None:
            title = re.sub(r"[（(][^）)]*[）)]\s*$", "", m.group(2)).strip().strip("「」『』\"*　 ")
            cur = (_num(m.group(1)), title, {})
            rows.append(cur)
            continue
        if t.startswith("#"):
            cur = None
            continue
        m = re.match(r"^[-*・]\s*(?:\*\*)?([^*：:]+?)(?:\*\*)?\s*[：:]\s*(.+)$", t)
        if cur and m:
            key = m.group(1).strip()
            cur[2][words[0] if key == "原作" else key] = m.group(2).strip()
    return [r for r in rows if any(w in h for w in words for h in r[2])]


def _md_table_rows(design, words):
    """設計の表の行 → [(話の番号, 題, {見出し: 中身})]（words のどれかを含む見出しのある表だけ）"""
    rows, head = [], None
    for line in (design or "").split("\n"):
        if not line.strip().startswith("|"):
            head = None if not line.strip() else head
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if any(w in c for w in words for c in cells):
            head = cells
            continue
        if head is None or all(set(c) <= set("-: ") for c in cells):
            continue
        first = unicodedata.normalize("NFKC", cells[0]).replace("*", "").strip()
        m = re.match(r"(?:第\s*)?(\d+)(?:\s*話)?[\s　.:：、・]*(.*)", first)
        if not m:
            continue
        rows.append((int(m.group(1)), m.group(2).strip(), {h: (cells[i] if i < len(cells) else "") for i, h in enumerate(head)}))
    return rows


def design_episodes(design):
    """設計の全話の表 → [{n, title, summary}]（番号の重なりは先の物）"""
    out, seen = [], set()
    for n, title, row in _table_rows(design, SRC_COLS):
        if n in seen:
            continue
        seen.add(n)
        summ = "／".join(f"{re.sub(r'[：:].*', '', h)}：{v}" for h, v in row.items() if v and any(w in h for w in ("つかみ", "山場", "反転", "引き")))
        out.append({"n": n, "title": title.replace("*", "").strip(), "summary": summ})
    return sorted(out, key=lambda x: x["n"])


def design_chapters(design, episode):
    """設計の全話の表から、その話の「原作の使う所」の章の番号（読めなければ空）"""
    for n, _t, row in _table_rows(design, SRC_COLS):
        if n != episode:
            continue
        cell = next((v for h, v in row.items() if any(w in h for w in SRC_COLS)), "")
        nums = []
        for g in re.findall(r"第([0-9０-９〇一二三四五六七八九十百・、,\s]+)章", cell):   # 「第1章」「第2・3章」「第10章前半・第11章」
            for x in re.split(r"[・、,\s]+", g):
                k = _num(x)
                if k is not None and k not in nums:
                    nums.append(k)
        if not nums:                                                   # 「第◯章」と書かず番号だけ（「8後半・9」「2・3・4〈母娘の会話を前へ〉」）：括弧の中の補足を除いた番号を章とみなす
            bare = re.sub(r"[〈（(【［\[][^〉）)】］\]]*[〉）)】］\]]", "", cell)
            for x in re.findall(r"[0-9０-９]+|[〇一二三四五六七八九十百]+", bare):
                k = _num(x)
                if k is not None and k not in nums:
                    nums.append(k)
        return sorted(nums)
    return []


START_RE = re.compile(r"(始まり|先出し)\s*[：:]?\s*「(「[^」]*」[^」]*|[^」]+)」")          # 設計の「原作の使う所」に写した、その話の部分の始まりの文（先出しは後の場面の始まり）。その話には、その話の部分だけを渡す


def _find_start(novel, quote, since=0):
    """写した始まりの文が原作のどこにあるか（文字の位置。見つからなければ None）。since より後ろから探す（短いセリフは何度も出るため）。末尾の言い換えに備え、前の 12 字でも探す"""
    q = quote.strip().rstrip("…。．.").strip()
    for key in (q, q[:12]):
        if len(key) >= 5:
            i = novel.find(key, since)
            if i >= 0:
                return novel.rfind("\n", 0, i) + 1                     # その行（段落）の頭から渡す
    return None


def design_starts(design, novel):
    """設計の全話の表から、話ごとの始まりの位置 → {話の番号: {"main": 位置か None, "extra": [位置…]}}（「始まり「…」」を書いた話だけ）"""
    out, since = {}, 0
    for n, _t, row in sorted(_table_rows(design or "", SRC_COLS), key=lambda r: r[0]):
        cell = next((v for h, v in row.items() if any(w in h for w in SRC_COLS)), "")
        marks = START_RE.findall(cell)
        if not marks or n in out:
            continue
        main = next((q for kind, q in marks if kind == "始まり"), None)
        pos = _find_start(novel, main, since) if main else None
        since = pos + 1 if pos is not None else since                  # 次の話はこの話の始まりより後ろから探す
        out[n] = {"main": pos,
                  "extra": [p for kind, q in marks if kind == "先出し" and (p := _find_start(novel, q)) is not None]}
    return out


def _part_from(novel, start, starts):
    """start から、ほかの話の始まりのうち次に来る所の手前まで"""
    after = [p for p in starts if p > start]
    return novel[start:min(after) if after else len(novel)].strip()


def novel_by_starts(novel, design, episode):
    """始まりの文で切った、この話の部分 → (本文, 記録の一言)。この話の始まりが読めなければ None"""
    st = design_starts(design, novel)
    me = st.get(episode) or {}
    if me.get("main") is None:
        return None
    mains = sorted({v["main"] for v in st.values() if v["main"] is not None})
    parts = [_part_from(novel, me["main"], mains)] + [_part_from(novel, p, mains + [me["main"]]) for p in me["extra"]]
    body = "\n\n（先出しに使う後の場面）\n\n".join(x for x in parts if x)
    return (f"（原作のうち、この話で使う部分だけを載せています。話全体の筋・人物・後で明かすことは【設計】を見てください）\n\n{body}",
            f"原作はこの話の部分（{len(body):,} 字／全文 {len(novel):,} 字）")


def novel_for_episode(novel, design, episode):
    """原作のうち、この話で使う所だけ → (本文, 記録の一言)。設計に始まりの文があればそこで切り、無ければ章で、どちらも読めないときは全文"""
    got = novel_by_starts(novel, design, episode)
    if got:
        return got
    chs = novel_chapters(novel)
    nums = [n for n in design_chapters(design or "", episode) if n in chs]
    if not chs or not nums:
        why = ("設計のこの話の始まりの文が原作に見つからない" if START_RE.search(design or "")
               else "「第◯章」の見出しが無い" if not chs else "設計からこの話の章が読めない")
        return novel, f"原作は全文（{why}）"
    body = "\n\n".join(chs[n] for n in nums)
    names = "・".join(f"第{n}章" for n in nums)
    return (f"（原作のうち、この話で使う章だけを載せています：{names}。話全体の筋・人物・後で明かすことは【設計】を見てください）\n\n{body}",
            f"原作は{names}（{len(body):,} 字／全文 {len(novel):,} 字）")


# --- 送る文 -----------------------------------------------------------------------

def original_shots_text(slug, n):
    """複刻の元の動画（作品/remake/epNN/）のカット表：カットごとの時間と、その時間の出来事（TIMELINE.md の節拍表の行）。
    ビート表が原作の切り替えの数と位置に合わせられるように渡す（例：135.7 秒・34 カット＝平均 4 秒）"""
    d = P.PROJECTS_DIR / slug / "remake" / f"ep{int(n):02d}"
    cuts_f, src = d / "cuts.txt", d / "source.mp4"
    if not cuts_f.exists():
        return "（原作の動画のカット表はありません）"
    times = []
    for ln in cuts_f.read_text(encoding="utf-8").split():
        try:
            times.append(float(ln))
        except ValueError:
            pass
    total = 0.0
    if src.exists():
        from . import ffmpeg_utils as FF
        total = float(FF.duration(src) or 0)
    total = total or (times[-1] + 4 if times else 0)
    edges = [0.0] + [t for t in times if 0 < t < total] + [total]
    rows = []                                                         # TIMELINE.md の「| 0–4秒 | 種類 | 起きたこと | 役目 |」
    tl = d / "TIMELINE.md"
    for ln in (tl.read_text(encoding="utf-8").split("\n") if tl.exists() else []):
        m = re.match(r"^\|\s*(\d+(?:\.\d+)?)\s*(?:秒|s)?\s*(?:[–\-~〜—]\s*(\d+(?:\.\d+)?))?\s*(?:秒|s)\s*\|\s*([^|]*)\|\s*([^|]*)\|", ln)   # 「0–4秒」も「0-2s」も、1 秒だけの「5s」も読む（「5s」「12s」の行が抜け、12 秒の反転がカットの出来事から消えていた）
        if m:
            a = float(m.group(1))
            rows.append((a, float(m.group(2)) if m.group(2) else a + 1, m.group(3).strip(), m.group(4).strip()))
    def what(a, b):                                                   # そのカットに重なる行を全部（長いカットの途中の出来事を落とさない。12.3〜19 秒のカットで 12 秒の時空のトンネルが抜けた）
        hit = [x for x in rows if x[0] < b - 0.3 and x[1] > a + 0.3] or [x for x in rows if x[0] <= (a + b) / 2 < x[1] + 0.5][:1]
        return " ／ ".join(f"{x[0]:g}-{x[1]:g}s {x[2]}：{x[3]}" for x in hit)
    shots = {}                                                        # そのまま復刻の「## カット表」の行：カット番号 → (撮り方, 映るもの, 台詞)
    in_tab = False
    for ln in (tl.read_text(encoding="utf-8").split("\n") if tl.exists() else []):
        if ln.startswith("## "):
            in_tab = ln.strip().startswith("## カット表")
            continue
        cells = [c.strip() for c in ln.strip().strip("|").split("|")] if in_tab and ln.startswith("|") else []
        if len(cells) >= 5 and cells[0].isdigit():
            shots[int(cells[0])] = (cells[2], cells[3], cells[4])
    out = [f"原作の動画は {total:.1f} 秒・{len(edges) - 1} カット（平均 {total / max(1, len(edges) - 1):.1f} 秒で切り替わる）。カットごとの時間と、その時間の出来事："]
    for k in range(len(edges) - 1):
        a, b = edges[k], edges[k + 1]
        sh = shots.get(k + 1)
        out.append(f"- カット {k + 1}：{a:.1f}〜{b:.1f} 秒（{b - a:.1f} 秒）"
                   + (f"｜撮り方：{sh[0]}｜映る：{sh[1]}" + (f"｜台詞（原文）：{sh[2]}" if sh[2] else "") if sh else (f"｜{what(a, b)}" if rows else "")))
    return "\n".join(out)


def assets_text(pj):
    """入力「今ある素材」（assets）の中身"""
    a = pj.get("assets") or {}
    rows = []
    for kind, ja in (("characters", "人物"), ("locations", "舞台"), ("props", "小道具")):
        for x in a.get(kind) or []:
            looks = "".join(f"／@{lk['id']}（{lk.get('name_ja')}）" for lk in x.get("looks") or [])
            rows.append(f"- {ja}：@{x['id']}（{x.get('name_ja')}）{looks}")
    return "\n".join(rows) or "（まだ無い）"


def ids_text(pj, ep):
    """依頼文の {IDS}：場面ごとに使う @id と名前（ビート表の受け口で場面が入ってから）"""
    def nm(ref):
        f = P.find_asset(pj, ref)
        return f[1].get("name_ja") if f else ref
    rows = []
    for i, sc in enumerate(ep.get("scenes") or [], 1):
        loc = sc.get("location_id")
        parts = [f"舞台 @{loc}（{nm(loc)}）"] if loc else []
        if sc.get("cast_ids"):
            parts.append("人物 " + "・".join(f"@{c}（{nm(c)}）" for c in sc["cast_ids"]))
        if sc.get("prop_ids"):
            parts.append("小道具 " + "・".join(f"@{c}（{nm(c)}）" for c in sc["prop_ids"]))
        rows.append(f"- 場面 {i}（{sc.get('title') or ''}）：" + "／".join(parts or ["（素材なし）"]))
    return "\n".join(rows)


def fill_rows(ep):
    """演技の欄の受け口（acting）の段に渡す行（番号の付いたセリフの行）と、番号 → (場面, 行)"""
    rows, refs = [], {}
    for si, sc in enumerate(ep.get("scenes") or []):
        for li, ln in enumerate(sc.get("lines") or []):
            if ln.get("kind") == "line":
                tag = f"{si}-{li}"
                refs[tag] = (si, li)
                via = f"（{'心' if ln.get('via') == P.VIA_INNER else '声'}）" if ln.get("via") else ""
                rows.append(f"[{tag}] {ln.get('char')}{via}「{ln.get('text')}」")
            else:
                rows.append(f"（ト書き）{ln.get('text')}")
        rows.append("")
    return "\n".join(rows), refs


def build_prompt(pj, d, step, ep=None, outputs=None, novel_text=None, chapter=None, prev_chapter=None):
    """段の送る文＝依頼文（{N}・{IDS} を入れる）＋ 入力ごとに「【名前】中身」＋ 受け口が決まって渡す材料（演技の欄＝番号付きのセリフの行）。→ (文, 記録の一言)。
    outputs（段の id → 結果）と novel_text を渡すと、作品のフォルダでなくそれを読む（FWF の試験。作品を作らずに流す）"""
    d = on_route(_legacy(d), route_of(pj))
    step = step_of(d, step["id"]) or step
    slug = pj["slug"]
    out_of = (lambda sid, _ep=None: outputs.get(sid)) if outputs is not None else (lambda sid, e=None: output(slug, sid, e))
    orig = (lambda: novel_text) if novel_text is not None else (lambda: P.original_text(slug))
    n = ep["n"] if ep else 1
    text = fill_limits(pj, template_for(d, step, pj).replace("{N}", str(n)), ep)   # {BEAT_MIN} などは作品の動画生成モデルと FW の limits の値
    text = text.replace("{TOTAL}", str(concept_total(pj))).replace("{K}", str(chapter or 1))   # 構想から作る作品の全部の話数・章ごとの段の章の番号
    if "{IDS}" in text:
        text = text.replace("{IDS}", ids_text(pj, ep))
    text = text.rstrip()
    note = ""
    novel = None
    for inp in step.get("inputs") or []:
        src = inp["from"]
        if src == "novel":
            body = novel = novel or orig()
        elif src == "novel_ep":
            design = step_for(d, "episodes")
            if not design:
                raise RuntimeError("入力「この話で使う章」（novel_ep）には、話の並びの受け口（episodes）の段が要ります")
            body, note = novel_for_episode(novel or orig(), out_of(design["id"]), n)
        elif src == "assets":
            body = assets_text(pj)
        elif src == "original_shots":                                   # 復刻の元の動画のカット表（そのまま復刻）
            body = original_shots_text(slug, n)
        elif src == "concept":
            body = (pj.get("concept_ja") or "").strip()
        else:
            sc = step_of(d, src) or {}
            body = out_of(src, None if _scope(sc) == "series" or not ep else ep["id"])
            if body is None:
                raise RuntimeError(f"段 {src} の結果がありません")
        text += f"\n\n【{inp['label']}】\n{body.strip()}"
    if step.get("each") == "chapter":                                  # 章ごとの段：前の章の本文を付ける（続きから書く）
        text += "\n\n【前の章】\n" + ((prev_chapter or "").strip() or "（この章が第 1 章です）")
    if step.get("output") in ("episodes", "assets") and image_opt(pj, "style_card"):   # 人物の見た目を決める段と画像の文を書く段には、作品のスタイルのカード（AI 向けの決まり）を本体が渡す（FW の image.style_card が false なら渡さない）。
        text += "\n\n" + style_material(pj)                           # どの FW でも効かせる（渡さないとスターの「美男美女に描く」などが効かない）
    if step.get("output") == "acting":
        text += "\n\n" + fill_rows(ep)[0]
    if step.get("output") == "edit":
        text += "\n\n" + edit_material(pj, d, ep)
    if step.get("bgm") and step.get("output") == "episodes":           # 作品の BGM の 16 曲の指定もこの段が書く
        text += bgm_material(pj)
    prev = (state(pj).get("errors") or {}).get(f"{ep['id'] if ep else ''}:{step['id']}") or ""
    if prev.startswith(RANGE_ERR):                                     # 前回の答えのビートが範囲の外で取り込めなかった：やり直しでは、その所を伝えて直させる
        text += "\n\n【前回の答えで直す所】\n前回のビート表は、次の所が長さの決まりを外れていて使えませんでした。ここを直して、全体を書き直してください：\n" + "\n".join(f"- {x}" for x in prev[len(RANGE_ERR):].split("／"))
    return text + "\n", note


def style_material(pj):
    """作品のスタイル（style.art_style）のカードの AI 向けの決まり（本体が英語のまま付ける文は外す）"""
    from . import rulepack as RP
    card = RP.style_card(pj)
    body = RP.card_text(card, original=P.is_original(pj)) if card else ""
    return "【画風（作品のスタイル。人物の見た目と画像の文はこれに従う）】\n" + body.strip()


# --- 結果を作品に入れる ------------------------------------------------------------

def _json_of(text, kind="{"):
    """答えの中の JSON（```で囲まれていても、前置きに「[0-1]」のような括弧があっても読む）。
    読むのは外側の括弧だけ。壊れた・途中で切れた JSON の中の一部（1 人分・1 着分など）は読まずに失敗にする
    （中の 1 着分だけを読むと、人物 0 人のまま済んでビート表の段で止まる）。
    閉じ括弧の前の余分な「,」は許す（舞台・小道具の最後の項目 image_prompt_en のあとに「,」が付くことがある）"""
    t = re.sub(r"^```\w*|```$", "", (text or "").strip(), flags=re.M).strip()
    dec, depth = json.JSONDecoder(), 0                                 # depth：その位置の前で閉じていない括弧の数
    for i, ch in enumerate(t):
        if ch == kind and depth == 0:                                  # 外側の括弧からだけ読む
            try:
                return dec.raw_decode(t, i)[0]
            except ValueError:
                try:                                                   # 読めないときだけ、閉じ括弧の前の余分な「,」を外してもう一度
                    return dec.raw_decode(re.sub(r",(\s*[}\]])", r"\1", t[i:]))[0]
                except ValueError:
                    pass
        depth += (ch in "{[") - (ch in "}]")                           # 読めなかった括弧の中は外側にならない
    raise ValueError("答えの JSON が読めません（壊れているか、途中で切れています）")


def apply_series(pj, design):
    """受け口 episodes：設計の全話の表から話を並べる（作品を作ったときの空の第 1 話は置き換える）"""
    eps = design_episodes(design)
    if not eps:
        raise ValueError("設計の全話の表（原作の使う所の列）から話が読めません")
    if any(c.get("episode") for c in pj.get("cuts") or []):
        raise ValueError("ビートのある作品の話は並べ直せません")
    pj["episodes"] = [P.new_episode(pj, e["n"], e["title"], e["summary"]) for e in eps]
    pj["settings"]["short_episodes"] = pj["settings"]["short_episodes_max"] = len(eps)
    who = design_narrator(design)
    if who is not None:                                                # 設計が語り手を書いた版だけ（書かない版は設定に触らない）
        pj["settings"]["narrator"] = who


NARRATOR_ROW = re.compile(r"^[\s\-・*#\d.．]*語り手\**\s*[：:]\s*\**\s*(.+?)\s*\**\s*$", re.M)


def design_narrator(design):
    """設計の「語り手：名前」の行 → 語り手の人物の名前（「なし」は ""、行が無ければ None）。名前は人物表の名前で、素材の人物とは送るときに照らす（P.narrator_asset）"""
    m = NARRATOR_ROW.search(design or "")
    if not m:
        return None
    name = re.sub(r"[（(].*$", "", m.group(1)).strip().strip("。.「」")
    return "" if name in ("なし", "無し", "ナレーションなし", "") else name


def apply_assets(pj, ep, data):
    """受け口 assets：表 → 素材（新しい物だけ足す）と、場面ごとの舞台・人物・小道具（ビート表の取り込みで使う）"""
    many = [str(s.get("n")) for s in data.get("scenes") or [] if not isinstance(s.get("location") or "", str)]
    if many:                                                           # 場面の舞台は 1 つの id。一覧のまま取り込むと、ビート表の取り込みで分かりにくい失敗になる（「応接室と玄関」のような 2 つの一覧）
        raise ValueError(f"場面 {'・'.join(many)} の舞台が 1 つの id ではありません（1 場面の舞台は 1 つ）")
    for kind in ("characters", "locations", "props"):
        for x in data.get(kind) or []:
            aid = (x.get("id") or "").strip().lstrip("@")
            if not aid:
                continue
            if not P.find_asset(pj, aid):
                if kind == "characters":
                    P.add_asset(pj, kind, aid, x.get("name_ja") or aid, x.get("description_en") or "", role_ja=x.get("role_ja") or "",
                                voice_en=x.get("voice_en") or "", appearance_ja=x.get("appearance_ja") or "", personality_ja=x.get("personality_ja") or "")
                    a = P.find_asset(pj, aid)[1]
                    if x.get("name_en"):
                        a["name_en"] = x["name_en"]
                else:
                    a = P.add_asset(pj, kind, aid, x.get("name_ja") or aid, x.get("description_en") or "", role_ja=x.get("role_ja") or "",
                                    **({"extras_ja": (x.get("extras_ja") or "").strip(), "extras_en": (x.get("extras_en") or "").strip()} if kind == "locations" else {}))   # 舞台の背景の人（FW の表が書いたとき。舞台の画像と動画の背景に映る）
                    a["role_ja"] = x.get("role_ja") or ""
                    if (x.get("shows_en") or "").strip():                       # 物・場所に映る字や画面の中身（FW の表が書いたとき。素材の画像と動画に、そのとおりの字が映る。それまでは表に書いてあっても捨てていて、素材の画像が字の無い物になった）
                        a["shows_en"] = x["shows_en"].strip()
                if (x.get("image_prompt_en") or "").strip():                 # FW が書いた画像の文（images.asset_prompt がそのまま送る）
                    a["image_prompt_en"] = x["image_prompt_en"].strip()
            if kind == "characters":
                have = {lk["id"] for lk in P.find_asset(pj, aid)[1].get("looks") or []}
                for lk in x.get("looks") or []:
                    look = (lk.get("look") or "").strip()
                    if look and f"{aid}:{look}" not in have:
                        nl = P.add_look(pj, aid, look, lk.get("name_ja") or look, lk.get("appearance_ja") or "", lk.get("description_en") or "")
                        if (lk.get("image_prompt_en") or "").strip():
                            nl["image_prompt_en"] = lk["image_prompt_en"].strip()
    st = state(pj)["eps"].setdefault(ep["id"], {"done": []})
    st["scenes"] = {str(s.get("n")): {"location": s.get("location") or "", "cast": list(s.get("cast") or []), "props": list(s.get("props") or [])}
                    for s in data.get("scenes") or []}


RANGE_ERR = "ビートの長さが範囲の外です："                              # ビート表の取り込みで、ビートの秒が範囲の外のときの失敗の文の頭
LINE_RE = re.compile(r"^(.+?)(?:[（(](心|声)[)）])?「(.*)」$")


def _line_match(t):
    """ビート表の行を 名前「セリフ」 として読む。句点で分けた前半を「」を閉じずに書いた行（早瀬修一「…させたね。）も、閉じたものとして読む
    （読めないと行がト書きになり、生成の前の点検で止まる）"""
    q = LINE_RE.match(t)
    if not q and "「" in t and "」" not in t.split("「", 1)[1]:
        q = LINE_RE.match(t + "」")
    return q


BEAT_HEAD = re.compile(r"^###\s*ビート\s*", re.M)                      # 「### ビート 1｜」も「### ビート1｜」も（空白なしで返ることがある）


def parse_beats(v1):
    """V1 のビート表 → [{n, head, beats: [{sec, cuts: [{sec, lines: [...]}]}]}]"""
    scenes = []
    for blk in re.split(r"^## ", v1, flags=re.M)[1:]:
        head = blk.split("\n", 1)[0].strip()
        m = re.match(r"(?:場面\s*)?(\d+)[\s.．:：]*(.*)", head)
        if not m:
            continue
        sc = {"n": int(m.group(1)), "head": m.group(2).strip() or head, "beats": []}
        for b in re.split(BEAT_HEAD, blk)[1:]:
            bm = re.match(r"\s*\d+(?:\s*[-－]\s*\d+)?\s*[｜|]\s*([\d.]+)\s*秒", b)   # 「1｜6.7秒」も、画面の番号の形「1-01｜6.7秒」も
            if not bm:
                raise ValueError(f"ビートの秒が読めません：{b.splitlines()[0][:40]}")
            beat = {"sec": float(bm.group(1)), "cuts": []}
            for c in re.split(r"^- カット", b, flags=re.M)[1:]:
                cm = re.match(r"\s*\d+\s*[｜|]\s*([\d.]+)\s*[-〜~]\s*([\d.]+)\s*秒", c)
                if not cm:
                    raise ValueError(f"カットの秒が読めません：{c.splitlines()[0][:40]}")
                lines = [x.strip() for x in c.split("\n")[1:] if x.startswith((" ", "\t", "　")) and x.strip() and not x.strip().startswith("字幕")
                         and not re.fullmatch(r"[（(][^）)]*[）)]", x.strip())]   # 「（蓮の顔）」だけの行は脚本の行でない（表の「伝えること」をト書きにする）
                head = c.split("\n", 1)[0]
                on = re.search(r"映る[：:]\s*([^｜|]*)", head)                # 映る人（「映る：沙羅・りつ」。無い表は None＝声の印を推し量らない）
                beat["cuts"].append({"sec": float(cm.group(2)) - float(cm.group(1)), "lines": lines,
                                     "on": [x.strip() for x in re.split(r"[・、,，/／\s]+", on.group(1)) if x.strip()] if on else None,
                                     "desc": re.split(r"[｜|]", head)[-1].strip() if head.count("｜") + head.count("|") >= 3 else ""})   # セリフの無い反応のカットは、表の「伝えること」をト書きにする
            if beat["cuts"]:
                sc["beats"].append(beat)
        if sc["beats"]:
            scenes.append(sc)
    if not scenes:
        raise ValueError("ビート表から場面とビートが読めません")
    return scenes


def apply_beats(pj, ep, v1):
    """受け口 beats：ビート表 → 話の場面（行・秒・ビートの区切り）。そのあと sync で場面からビートを作る"""
    st = state(pj)["eps"].setdefault(ep["id"], {"done": []})
    mp = st.get("scenes") or {}
    names = _speaker_names(pj)                                         # 話す人として読むのは人物の名前とナレーションだけ（「美月が「…」と言う」のようなト書きを行にしない）
    cps, pad = P.speech_cps(pj), P.speech_pad(pj)
    scenes, unknown = [], set()
    for sc in parse_beats(v1):
        m = mp.get(str(sc["n"])) or {}
        lines, breaks = [], []
        for beat in sc["beats"]:
            if lines:
                breaks.append(len(lines))
            for cut in beat["cuts"]:
                cut_lines = []
                for t in cut["lines"] or [cut["desc"] or "（間）"]:
                    q = _line_match(t)
                    prev = (cut_lines or lines)[-1] if (cut_lines or lines) else None
                    if not q and t.endswith("」") and "「" not in t and prev and prev["kind"] == "line":   # 句点で分けたセリフの続き（「うちから仕事は切らさないよ」」）は前の人のセリフ
                        cut_lines.append({**{k: v for k, v in prev.items() if k in ("char", "via")}, "kind": "line", "text": t[:-1]})
                        continue
                    who = _resolve_speaker(q.group(1), names) if q else None
                    if who:
                        ln = {"kind": "line", "char": who, "text": q.group(3)}
                        if q.group(2):
                            ln["via"] = P.VIA_INNER if q.group(2) == "心" else "声"
                        elif _off_screen(ln["char"], cut.get("on"), names):   # 映る：にいない人のセリフ＝画面の外の声（表に（声）が無くても、映っていない人の声だけを乗せる行として読む）
                            ln["via"] = "声"
                        cut_lines.append(ln)
                    else:
                        if q and re.fullmatch(r"[^\s、。をがはにでとも]{1,12}", q.group(1).strip()):   # 名前「…」の形なのに人物の表に無い名前
                            unknown.add(q.group(1).strip())
                        cut_lines.append({"kind": "action", "text": t})
                _cut_secs(cut_lines, cut["sec"], cps, pad, act_seconds(pj))
                lines.extend(cut_lines)
        scenes.append({"id": f"s{sc['n']}", "title": sc["head"], "location": m.get("location") or "", "location_id": m.get("location") or "",
                       "cast_ids": m.get("cast") or [], "cast": [], "prop_ids": m.get("props") or [], "lines": lines, "shot_breaks": breaks})
    if unknown:
        raise ValueError("ビート表の話す人が人物の表にありません：" + "・".join(sorted(unknown)))
    bad = _beat_range_issues(pj, scenes, ep) + _speech_over_issues(pj, scenes, ep)
    if bad:                                                            # 動画生成モデルで作れない長さのビートは取り込まない。段のやり直しで、この一覧を依頼文に付ける
        raise ValueError(RANGE_ERR + "／".join(bad))
    ep["scenes"] = scenes
    st["beat_secs"] = _beat_secs(scenes)
    P.sync_cuts_from_scenes(pj, ep["id"])


def _off_screen(char, on, names):
    """ビート表のカットの「映る：」（名前の並び）に、話す人 char（人物表の名前）がいないか。映るの欄が無い表・ナレーションは False"""
    if on is None or char == NARRATOR:
        return False
    keys = [k for k, v in names.items() if v == char]                  # 「沙羅の手」「来栖大尉（背中）」のような書き方も、名前を含めば映っている（迷う所は声の印を付けない側に倒す）
    return not any(k in x for x in on for k in keys)


def _speaker_key(name):
    """行の話す人の書き方をそろえる：「ナレーション（河村健人の声）」のように語り手を添えたナレーションはナレーション（一人称の手記の原作で脚本がこう書くことがあり、読まないと行が捨てられる）"""
    s = name.strip()
    return NARRATOR if re.match(rf"^{NARRATOR}\s*[（(]", s) else s


def _resolve_speaker(name, names):
    """行の話す人 → 人物表の名前（読めなければ None）。名前に別名を添えた書き方（河村絵茉〈エマ〉・エマ／河村絵茉・河村絵茉（エマ））は、人物表の名前をちょうど 1 人分含めばその人
    （設計の人物表が「河村絵茉〈エマ〉」と書くと、素材の人物表の「河村絵茉」と合わずに止まる）"""
    k = _speaker_key(name)
    if k in names:
        return names[k]
    hits = {v for v in names.values() if v != NARRATOR and v in k}
    return hits.pop() if len(hits) == 1 else None


def _speaker_names(pj):
    """ビート表の話す人の書き方 → 人物表の名前。人物表の名前とナレーションのほか、名字だけ・下の名前だけ（人物表の名前の頭か終わりで、1 人にだけ当たるもの）も読む。
    脚本が「蓮」「久美子」と短く書き、人物表の「真壁蓮」「堀口久美子」と合わずに止まる（依頼文にフルネームと書いても短く書くモデルがある）"""
    full = [a.get("name_ja") for a in (pj.get("assets") or {}).get("characters") or [] if a.get("name_ja")]
    out = {n: n for n in full + [NARRATOR]}
    for n in full:
        for k in range(1, len(n)):
            for part in (n[:k], n[k:]):
                hits = [m for m in full if m.startswith(part) or m.endswith(part)]
                if part not in out and len(hits) == 1:
                    out[part] = n
    return out


def _cut_secs(cut_lines, cut_sec, cps, pad=None, act_sec=0.5):
    """カットの秒を行に分ける：セリフ・ナレーションは話す長さの目安を先に取り、ト書きは残りを等分（最低 0.5 秒。セリフのあるカットは act_sec＝FW の limits.act_sec）。
    セリフだけのカットで秒が余れば目安の比で配る。行の数で等分すると、ナレーションに半分しか回らず声が途切れる"""
    spoken = [l for l in cut_lines if l["kind"] == "line"]
    acts = [l for l in cut_lines if l["kind"] != "line"]
    for l in spoken:
        l["sec"] = P.estimate_line_seconds(l, cps, pad)
    rest = cut_sec - sum(l["sec"] for l in spoken)
    if acts:
        for l in acts:
            l["sec"] = round(max(act_sec if spoken else 0.5, rest / len(acts)), 2)   # セリフのあるカットのト書きの最低は FW の act_sec
    elif spoken and rest > 0:
        total = sum(l["sec"] for l in spoken)
        for l in spoken:
            l["sec"] = round(l["sec"] * cut_sec / total, 2)


def _beat_secs(scenes):
    """場面の行の秒から数えた、話の頭からのビートの秒の並び（V2 で各ビートの秒にする）"""
    return [secs for sc in scenes for _, secs in P.scene_shots(sc)]


# --- ビート表の秒をコードが数える ---------------------------------------
# モデルは秒を書かず、カットの切れ目・大きさ・映る人・入れる行と、セリフの無いカットの長さ（一瞬／短い／普通／長い）だけを決める。
# 秒の計算と 1 話の合計合わせをモデルにさせると、考える量が 1 回の返事の上限（Sonnet 5.5 で 12.8 万トークン）を超えて答えが途中で切れた
CUT_LEN = {"一瞬": 0.8, "短い": 1.5, "普通": 2.5, "長い": 3.5}       # セリフの無いカットの秒（大きさの最低の秒より短くしない。一瞬だけは BLINK の範囲）
CUT_ADD = {"一瞬": 0.0, "短い": 0.0, "普通": 0.5, "長い": 1.5}       # セリフのカットの、話す長さに足す間（聞く顔・反応）
ACT_SEC = 0.5                                                      # セリフのあるカットのト書き 1 行に当てる最低の秒（FW の limits.act_sec で変える。そのまま復刻は 0：元の動画は話しながら画が動く）
CUT_MAX = 5.0                                                      # セリフの無いカットの最長
BLINK = (0.5, 1.0)                                                 # 長さ「一瞬」のカットの最短・最長（気持ちが表れる顔や体の一部を差し込むカット。大きさの最低の秒は使わない）
SIZE_MIN = (("大寄り", 1.5), ("手元", 1.5), ("寄り", 1.5), ("胸から上", 2.0), ("腰から上", 2.0), ("全身", 3.0), ("引き", 3.0))   # 大きさごとの最低の秒（V1 の決まり 3）
SPEECH_RATE = (6.0, 0.5)                                           # セリフの秒＝字数 ÷ 6 ＋ 0.5（どのモデルも同じ。実測で 1 秒 6 字までは言い切れた。0.5＝P.SPEECH_PAD とそろえる）
UNTIMED_BEAT_RE = re.compile(r"^###\s*ビート\s*\d+(?:\s*[-－]\s*\d+)?\s*[｜|]?\s*$", re.M)   # 秒の無いビートの見出し（「### ビート 1」も画面の番号の形「### ビート 1-01」も）


def act_seconds(pj):
    """セリフのあるカットのト書き 1 行の最低の秒（FW の limits.act_sec。書いていなければ ACT_SEC）"""
    return float(limit(pj, "act_sec", ACT_SEC))


def _speech_secs(text, rate):
    n = len(P._SPEECH_STRIP_RE.sub("", text or ""))
    return n / rate[0] + rate[1] if n else 0.0


def _spread(cuts, delta):
    """cuts の秒を合わせて delta 秒動かす（足すときは最長まで、引くときは最短まで、余裕の比で配る）→ 動かせた秒"""
    room = [(c["max"] - c["sec"]) if delta > 0 else (c["sec"] - c["min"]) for c in cuts]
    total = sum(max(0.0, r) for r in room)
    if total <= 0 or not delta:
        return 0.0
    k = min(1.0, abs(delta) / total)
    for c, r in zip(cuts, room):
        c["sec"] += (1 if delta > 0 else -1) * max(0.0, r) * k
    return (1 if delta > 0 else -1) * total * k


def time_beats(pj, ep, v1):
    """秒の無いビート表（### ビート N・- カットk｜長さ｜大きさ…）に、コードが数えた秒を入れて、今までの形（### ビート N｜X秒・- カットk｜a-b秒｜…）にする。
    セリフのカット＝話す長さ（字数の式）＋長さの間、セリフの無いカット＝長さ（短い・普通・長い）。どれも大きさの最低の秒より短くしない。
    そのあと、ビートを動画生成モデルの最短〜最長に、1 話の合計を長さの帯の内側（帯の幅の 1/4 ずつ内）に、セリフの無い所の秒を動かして合わせる。
    縮めても最長に入らないビートは、カットの切れ目で分ける（_split_beat）。合わせ切れない所（1 カットで最長を超える・合計が帯の外）は残し、
    取り込み（apply_beats）の点検でやり直しになる。秒の書いてある表（前の版の依頼文の答え）はそのまま返す"""
    if not UNTIMED_BEAT_RE.search(v1 or ""):
        return v1
    from . import models as M
    vm = M.video_model(pj)
    fw = speech_rate(pj)
    rate = (fw[0] / READ_PER_CHAR, fw[1]) if fw else SPEECH_RATE        # FW の limits.speech（読みの拍/秒。漢字まじりの字数で数えるここでは字/秒に直す。書かなければ今の式）
    cut_len, cut_add = dict(CUT_LEN, **(limit(pj, "cut_len") or {})), dict(CUT_ADD, **(limit(pj, "cut_add") or {}))   # FW の limits.cut_len・cut_add・cut_max・size_min（書かなければ今の値）
    cut_max = float(limit(pj, "cut_max", CUT_MAX))
    size_min = tuple((limit(pj, "size_min") or {}).items()) or SIZE_MIN
    b_lo = P.beat_min_seconds(pj, float(min(M.allowed_seconds(vm)) if vm.fixed_seconds else vm.min_seconds))
    b_hi = float(P.beat_max_seconds(pj, ep))
    names = _speaker_names(pj)
    cps, pad = P.speech_cps(pj), P.speech_pad(pj)                      # 取り込み（_cut_secs）がセリフに当てる秒の数え方
    ja = ((pj.get("settings") or {}).get("language") or "ja") == "ja"   # 読みで数えるのは日本語の作品だけ（_speech_over_issues と同じ）
    out, beats, cut = [], [], None                                     # out：行（カットとビートの見出しは後で書く）
    for raw in (v1 or "").split("\n"):
        line = raw.rstrip()
        if UNTIMED_BEAT_RE.match(line):
            beats.append({"n": re.search(r"\d+", line).group(0), "cuts": [], "at": len(out)})
            cut = None
            out.append(None)
            continue
        cm = re.match(r"^-\s*カット\s*(\d+)\s*[｜|](.*)$", line)
        if cm and beats:
            fields = [x.strip() for x in re.split(r"[｜|]", cm.group(2))]
            f0 = re.sub(r"^長さ[:：]\s*", "", fields[0]) if fields else ""
            length = f0 if f0 in cut_len else None
            if length or f0 in ("", "-", "－", "ー", "—", "なし", "セリフ"):  # 長さの欄（セリフのカットは空のことがある）
                fields.pop(0)
            size = re.split(r"[・/／]", fields[0])[0] if fields else ""
            cut = {"k": cm.group(1), "rest": "｜".join(fields), "len": length, "speech": 0.0, "est": 0.0, "acts": 0, "need": 0.0,
                   "size_min": next((float(v) for w, v in size_min if w in size), 1.5), "at": len(out)}
            beats[-1]["cuts"].append(cut)
            out.append(None)
            continue
        if cut is not None and raw.startswith((" ", "\t", "　")) and line.strip() and not line.strip().startswith("字幕"):
            q = _line_match(line.strip())
            if q and (_resolve_speaker(q.group(1), names) or re.fullmatch(r"[^\s、。をがはにでとも]{1,12}", q.group(1).strip())):
                cut["speech"] += _speech_secs(q.group(3), rate)
                cut["est"] += P.estimate_line_seconds({"kind": "line", "char": q.group(1).strip(), "text": q.group(3)}, cps, pad)
                cut["need"] += _speech_need(q.group(3), cps, pad) if ja else 0.0   # 読みが付いたあとの秒（分けるかの判断だけに使う）
            else:
                cut["acts"] += 1
        elif not raw.startswith((" ", "\t", "　")):
            cut = None
        out.append(line)
    act_sec = act_seconds(pj)
    for b in beats:                                                    # ト書き 1 行の秒：セリフのあるカットは FW の act_sec（そのまま復刻は 0＝話しながら画が動く）、セリフの無いカットは 0.5
        for c in b["cuts"]:
            c["need"] += (act_sec if c["speech"] else 0.5) * c["acts"]
    n0 = len(beats)
    beats = _split_long_beats(beats, b_hi)                             # 読みで数えて最長を超えるビートを先に分ける（秒の数え方は変えない）
    for b in beats:
        for c in b["cuts"]:
            if c["speech"]:
                c["min"] = max(c["speech"], c["est"] + act_sec * c["acts"], c["size_min"])   # 取り込み _cut_secs が当てる秒（セリフの目安＋ト書き 1 行 act_sec 秒）より短くしない。足りないと取り込みでカットが伸び、ビートが最長を超えて止まる。字数の式のセリフにト書きを足すと多すぎ、縮まずに止まる
                c["sec"] = c["min"] + float(cut_add[c["len"] or ("普通" if c["acts"] else "短い")])
                c["max"] = max(c["sec"], c["min"] + float(cut_add["長い"]), b_lo)    # 短いセリフ 1 カットのビートも最短まで伸ばせる
            elif c["len"] == "一瞬":                                    # 差し込みのカットは伸び縮みを 0.5〜1 秒に収める（ビートの秒合わせで 5 秒まで伸ばさない）
                c["min"], c["max"] = BLINK
                c["sec"] = min(max(float(cut_len["一瞬"]), c["min"]), c["max"])
            else:
                c["min"] = c["size_min"]
                c["sec"] = max(c["min"], float(cut_len[c["len"] or "普通"]))
                c["max"] = max(c["sec"], cut_max)
    split = [x for b in beats for x in _split_beat(b, b_hi)]           # 縮めても最長に入らないビートは、カットの切れ目で分ける
    if len(split) != n0:
        for i, b in enumerate(split, 1):                               # 分けたときは、ビートとカットの番号を頭から振り直す（次の段はビートを並びの順で読む）
            b["n"] = str(i)
            for j, c in enumerate(b["cuts"], 1):
                c["k"] = str(j)
        beats = split
    for b in beats:                                                    # ビートを最短〜最長に
        s = sum(c["sec"] for c in b["cuts"])
        if s < b_lo:
            _spread(b["cuts"], b_lo - s)
        elif s > b_hi:
            _spread(b["cuts"], b_hi - s)
    band = P.length_band(pj)
    if band and beats:                                                 # 1 話の合計を帯の内側に（ビートの最短・最長は崩さない）
        lo, hi = band
        aim = (lo + (hi - lo) / 4, hi - (hi - lo) / 4)
        total = sum(c["sec"] for b in beats for c in b["cuts"])
        need = aim[0] - total if total < aim[0] else (aim[1] - total if total > aim[1] else 0)
        for _ in range(3):
            if abs(need) < 0.05:
                break
            caps = []
            for b in beats:
                s = sum(c["sec"] for c in b["cuts"])
                room = sum((c["max"] - c["sec"]) if need > 0 else (c["sec"] - c["min"]) for c in b["cuts"])
                caps.append(max(0.0, min(room, (b_hi - s) if need > 0 else (s - b_lo))))
            whole = sum(caps)
            if whole <= 0:
                break
            k = min(1.0, abs(need) / whole)
            for b, cap in zip(beats, caps):
                need -= _spread(b["cuts"], (1 if need > 0 else -1) * cap * k)
    for b in beats:
        t = 0.0
        for c in b["cuts"]:
            a, t = t, t + c["sec"]                                     # 区切りは丸める前の合計を丸めて出す。カットごとに丸めて足すと、10.0 秒にそろえたビートが 10.1 秒と書かれる
            out[c["at"]] = f"- カット{c['k']}｜{round(a, 1):g}-{round(t, 1):g}秒｜{c['rest']}"
        head = f"### ビート {b['n']}｜{round(t, 1):g}秒"
        if b["at"] is None:                                            # 分けてできた後ろのビート：見出しを最初のカットの前に置く
            c0 = b["cuts"][0]
            out[c0["at"]] = head + "\n" + out[c0["at"]]
        else:
            out[b["at"]] = head
    return "\n".join(out)


def _split_long_beats(beats, hi):
    """読みで数えて 1 本の最長 hi を超えるビート（_speech_over_issues と同じ数え方：セリフは _speech_need、ト書きは 1 行 0.5 秒。セリフのあるカットのト書きは act_seconds）を、
    カメラの切り替え（カットの境目）で、長い方がいちばん短くなる所で分ける。言葉とカットは変えない。カットが 1 つのビートは分けない（取り込みの点検で書き直させる）。
    コードで分ける（AI に分けさせると、何度頼んでも分けずにビート表の段が止まることがある）"""
    out = []
    todo = list(beats)
    while todo:
        b = todo.pop(0)
        cuts = b["cuts"]
        if sum(c["need"] for c in cuts) <= hi + 0.05 or len(cuts) < 2:
            out.append(b)
            continue
        j = min(range(1, len(cuts)), key=lambda j: max(sum(c["need"] for c in cuts[:j]), sum(c["need"] for c in cuts[j:])))
        todo[:0] = [dict(b, cuts=cuts[:j]), {"n": b["n"], "cuts": cuts[j:], "at": None}]   # 後ろの半分は見出しを最初のカットの前に書く（番号は後で振り直す）
    return out


def _split_beat(b, hi):
    """セリフ・大きさの最短の秒の合計が 1 ビートの最長 hi を超えるビートを、カットの切れ目で前後に分ける（前後の最短の合計がなるべく等しい所。
    まだ超える側はさらに分ける）。カットの中身・セリフは変えない。1 カットで超えるビートは分けられないのでそのまま（取り込みの点検でやり直し）。
    縮めきれないビートをモデルに「分けて」と返すだけだと、モデルは表を全部書き直して別のビートでまた超えてしまう"""
    cuts = b["cuts"]
    if len(cuts) < 2 or sum(c["min"] for c in cuts) <= hi:
        return [b]
    k = min(range(1, len(cuts)), key=lambda i: max(sum(c["min"] for c in cuts[:i]), sum(c["min"] for c in cuts[i:])))
    return _split_beat({**b, "cuts": cuts[:k]}, hi) + _split_beat({**b, "cuts": cuts[k:], "at": None}, hi)


def finish_answer(pj, sid, ep, text, d=None):
    """段の答えを、取り込みと次の段に渡す形にする（ビート表の受け口：秒の無いビート表に秒を入れる）。ほかの段はそのまま"""
    return time_beats(pj, ep, text) if _out(pj, sid, d) == "beats" else text


KANJI_READ = 1.75                                                  # 漢字 1 字の読み（かな）の字数（実測：471 作品・30,544 行の text と speech の中央値 1.75）
_KANJI_RE = re.compile(r"[\u4e00-\u9fff々]")


def _speech_need(text, cps, pad=None):
    """読みが付いたあとの、生成前の点検でのセリフの秒の見込み（P.speech_seconds：読みの字数 ÷ 話す速さ ＋ ゆとり）。読みはまだ無いので漢字 1 字を KANJI_READ 字と見る"""
    s = P._SPEECH_STRIP_RE.sub("", text or "")
    k = len(_KANJI_RE.findall(s))
    return P.speech_seconds(len(s) - k + KANJI_READ * k, cps, None, pad) if s else 0.0


def _speech_over_issues(pj, scenes, ep):
    """読みで数えるとセリフだけで 1 本の最長を超えるビート（日本語の作品）。ビート表の秒は字数の式で数えるので、読み（漢字の多い行で長い）が付くと
    生成前の点検で止まる。ト書きは取り込みで当てた秒（1 行 0.5 秒まで。セリフのあるカットで FW の act_sec が 0 なら 0）"""
    if ((pj.get("settings") or {}).get("language") or "ja") != "ja":
        return []
    cps, pad, hi = P.speech_cps(pj), P.speech_pad(pj), float(P.beat_max_seconds(pj, ep))
    out = []
    for k, sc in enumerate(scenes, 1):
        for i, (chunk, _) in enumerate(P.scene_shots(sc), 1):
            need = sum(_speech_need(l.get("text"), cps, pad) if l.get("kind") == "line" and l.get("char") != "テロップ" else (0.0 if l.get("kind") == "line" else min(0.5, float(l.get("sec") or 0))) for l in chunk)
            if need > hi + 0.05:
                out.append(f"場面 {k} のビート {i} はセリフを話すのに約 {need:.0f} 秒かかり、最長 {hi:g} 秒に入らない（セリフの切れ目で 2 つに分ける）")
    return out


def _beat_range_issues(pj, scenes, ep):
    """ビートの秒が動画生成モデルの最短〜1 ビートの最長を外れている所と、1 話の合計が長さの帯（P.length_band）を外れているとき（日本語の文）。生成前の点検と同じ範囲で数える"""
    from . import models as M
    vm = M.video_model(pj)
    lo = P.beat_min_seconds(pj, float(min(M.allowed_seconds(vm)) if vm.fixed_seconds else vm.min_seconds))
    hi = float(P.beat_max_seconds(pj, ep))
    out = []
    for k, sc in enumerate(scenes, 1):
        for i, (_, secs) in enumerate(P.scene_shots(sc), 1):
            if secs < lo:
                out.append(f"場面 {k} のビート {i} が {secs:g} 秒（最短 {lo:g} 秒より短い。前後のビートとまとめる）")
            elif secs > hi:
                out.append(f"場面 {k} のビート {i} が {secs:g} 秒（最長 {hi:g} 秒を超える。分ける）")
    band = P.length_band(pj)                                           # 1 話の合計も、ほかの原作の作品と同じ帯に入れる（モデルに任せると帯を大きく外れることがある）
    total = round(sum(float(l.get("sec") or 0) for sc in scenes for l in sc.get("lines") or []), 1)
    if band and not band[0] <= total <= band[1]:
        out.append(f"1 話の合計が {total:g} 秒（{band[0]:g}〜{band[1]:g} 秒に入れる。" + ("セリフの無い単独のカットを前後のセリフのカットに入れ直して詰める。セリフと出来事は削らない）" if total > band[1] else "決めの所の顔・間・反応のカットを長くするか足す）"))
    return out


def apply_fill(pj, ep, text):
    """受け口 acting：答え → セリフの行の読み・相手・視線・声・顔・速さ・英訳（セリフの文は変えない）。そのあと sync"""
    arr = _json_of(text, "[")
    got = {str(a.get("id")): a for a in arr if isinstance(a, dict)}
    _, refs = fill_rows(ep)
    miss = [t for t in refs if t not in got]
    if len(miss) > max(2, len(refs) // 10):
        raise ValueError(f"セリフの行の欄が {len(miss)} 行ぶん抜けています")
    for tag, (si, li) in refs.items():
        a = got.get(tag)
        if a:
            ep["scenes"][si]["lines"][li].update({k: a[k] for k in ("speech", "to", "gaze", "voice_en", "face_en", "tempo", "en") if a.get(k)})
    cps, pad, hi = P.speech_cps(pj), P.speech_pad(pj), float(P.beat_max_seconds(pj, ep))
    for sc in ep.get("scenes") or []:                                  # 読み（ひらがな）が入ったので、話す長さの目安より短いセリフの秒を目安まで伸ばす（生成前の点検と同じ式）
        for chunk, _ in P.scene_shots(sc):
            more = 0.0
            for l in chunk:
                if l.get("kind") == "line" and l.get("char") != "テロップ" and (l.get("speech") or "").strip():
                    est = P.estimate_line_seconds(l, cps, pad)
                    if float(l.get("sec") or 0) < est:
                        more += est - float(l.get("sec") or 0)
                        l["sec"] = est
            for kind in ("act", "line"):                               # 伸ばした分は同じビートのト書きの秒から引き（1 行 0.5 秒は残す）、残りはほかのセリフの目安を超えた余りから引く。引き切れない分だけビートが長くなる。
                for l in chunk:                                        # V1 は漢字まじりの字数で秒を割るので、読みにすると伸び、そのまま足すと 1 話の合計が帯を出る。
                    if more <= 0:                                      # 余りから引かないと、ビートが 1 ビートの最長を 0.1 秒超えて生成の前に止まる
                        break
                    if (l.get("kind") == "line") != (kind == "line"):
                        continue
                    floor = 0.5 if kind == "act" else (P.estimate_line_seconds(l, cps, pad) if (l.get("speech") or "").strip() and l.get("char") != "テロップ" else float(l.get("sec") or 0))
                    take = min(more, max(0.0, float(l.get("sec") or 0) - floor))
                    l["sec"] = round(float(l.get("sec") or 0) - take, 2)
                    more -= take
            _fit_beat_tempo(chunk, hi, cps, pad)
    state(pj)["eps"].setdefault(ep["id"], {"done": []})["beat_secs"] = _beat_secs(ep.get("scenes") or [])
    P.sync_cuts_from_scenes(pj, ep["id"])


TEMPO_UP = (("遅い", "平静"), ("平静", "速い"))                        # ビートに入らないときに上げる速さ（遅いを先に、それでも入らなければ平静を）


def _fit_beat_tempo(chunk, hi, cps, pad=None):
    """読みを入れてビートが 1 本の最長 hi を超えたら、そのビートのセリフの速さを 1 段ずつ上げて（長い行から）入れる。
    速さはビート表の後のこの段で決まり、ビート表の段では見込めない（「遅い」の行が遅い速さで数えられ、ビートが最長を超えることがある）"""
    if cps:                                                            # モデルの実測の速さ・FW の速さで数える作品（speech_cps のあるモデル・そのまま復刻）は、行の速さで秒が変わらない（P.speech_cps が 0＝速さの決まりが無い作品だけ上げる）
        return
    for slow, fast in TEMPO_UP:
        for l in sorted((l for l in chunk if l.get("kind") == "line" and (l.get("tempo") or "").strip() == slow and (l.get("speech") or "").strip()),
                        key=lambda l: -float(l.get("sec") or 0)):
            if sum(float(x.get("sec") or 0) for x in chunk) <= hi + 0.05:
                return
            l["tempo"] = fast
            l["sec"] = P.estimate_line_seconds(l, cps, pad)


def apply_prompts(pj, ep, v2):
    """受け口 prompts：生成プロンプト → ビートの prompt_en と秒（ビート表の秒）"""
    bodies = [b.split("\n", 1)[1].strip() if "\n" in b else "" for b in re.split(BEAT_HEAD, v2)[1:]]
    cuts = [c for c in pj.get("cuts") or [] if c.get("episode") == ep["id"]]
    secs = state(pj)["eps"].get(ep["id"], {}).get("beat_secs") or []
    if not (len(cuts) == len(bodies) == len(secs)) or not all(bodies):
        raise ValueError(f"生成プロンプトの数（{len(bodies)}）がビートの数（{len(cuts)}）と合いません")
    for c, body, sec in zip(cuts, bodies, secs):
        c["prompt_en"], c["seconds"], c["prompt_en_stale"] = body, sec, False
        P.apply_on_screen(pj, c)


def apply_step(p, sid, ep_id, text, d=None):
    """段の答えを、その段の受け口から作品に入れる（episodes 話を並べる・assets 素材・beats 場面・acting 演技の欄・prompts 生成プロンプト・edit 編集表。受け口の無い段は入れる物なし）→ その話"""
    e = next((x for x in p.get("episodes") or [] if x["id"] == ep_id), None) if ep_id else None
    out = _out(p, sid, d)
    if out == "novel":                                                 # 構想から作る作品の原作：原作の欄（original/原作.md）を書き換える。この先は原作から作る作品と同じ
        P.save_original(p, "原作（構想から）", text)
    elif out == "episodes":
        apply_series(p, text)
    elif out == "assets":
        apply_assets(p, e, _json_of(text))
    elif out == "beats":
        apply_beats(p, e, text)
    elif out == "acting":
        apply_fill(p, e, text)
    elif out == "prompts":
        apply_prompts(p, e, text)
    elif out == "edit":
        apply_edit(p, e, text, d)
    return e


# --- 段の答えの点検とやり直し・直しの依頼（段は増やさず、FW の今の段の中で扱う） ---
# FW の作品では、言語モデルの仕事はすべて FW の段（依頼文と段のモデル）で行い、Motto Studio の一般のアシストは呼ばない。FW に無い仕事は止めて知らせる。
# ・読みに漢字が残る／話す相手が無い行 → 演技の欄の段（acting）に、その行だけもう一度
# ・生成プロンプトの誤り（セリフの本数の食い違い・登録の無い @id など）・書き足し・作り直し上限後の書き直し → 生成プロンプトの段（prompts）に、そのビートだけもう一度
# ・動画生成モデルに断られた → プロンプトの点検の段（prompt_fix）で言い換え
# ・素材の画像が断られた → 人物・舞台・小道具の表の段（assets）の直しの依頼文（<段の id>.fix.md）
# ・BGM の 16 曲の指定 → 話の並びの段（episodes。段に bgm: true）・画面の会話 → framework.json の chat（指示書 chat.md とモデル）

REDO_MAX = 2                                                           # 段が終わった所の点検で、その行・ビートだけもう一度頼む回数
ACTING_ERR = ("読み", "話す相手（to）")                                  # 生成の前の点検のエラーのうち、演技の欄の段が直す物
PROMPT_ERR = ("プロンプト", "「映る:」", "characters に入っていません")    # 生成プロンプトの段が直す物


def fix_socket(err):
    """生成の前の点検のエラー（「カット N: …」）→ 直す受け口（acting／prompts）か None（FW の段では直せない：秒・話者の数・素材の画像など）"""
    body = err.split(": ", 1)[-1]
    if any(w in body for w in ACTING_ERR):
        return "acting"
    if any(w in body for w in PROMPT_ERR):
        return "prompts"
    return None


def gen_errors(pj, ns=None):
    """生成の前の点検（一括生成が動画を作る前に見るのと同じ）のビートごとのエラー → {n: [文]}。ns を渡すとそのビートだけ"""
    from . import models as M
    cm = M.video_model(pj)
    errs, _ = P.validate(pj, for_generation=True, model_max_refs=cm.max_refs, allowed_seconds=M.allowed_seconds(cm),
                         board_only_model=bool(cm.i2v_endpoint), japanese_prompt_ok=cm.japanese_prompt_ok)
    out = {}
    for e in errs:
        m = re.match(r"カット (\d+): ", e)
        if m and (ns is None or int(m.group(1)) in ns):
            out.setdefault(int(m.group(1)), []).append(e)
    return out


def _ep_of(pj, n):
    c = P.get_cut(pj, n)
    return next((e for e in pj.get("episodes") or [] if e.get("id") == (c or {}).get("episode")), None)


def _beat_heads(v1):
    """ビート表の場面とビートの見出し（上から順。ビートの順番＝話のビートの順番）"""
    out = []
    for blk in re.split(r"^## ", v1 or "", flags=re.M)[1:]:
        sh = blk.split("\n", 1)[0].strip()
        for b in re.split(BEAT_HEAD, blk)[1:]:
            out.append((sh, b.split("\n", 1)[0].strip()))
    return out


def redo_prompts(pj, ep, reasons, d=None):
    """生成プロンプトの段に、話 ep のビートのうち reasons（{n: 直す理由}）のビートだけを書き直させる → {n: 本文}（読めなかったビートは入らない）。作品には書かない（書くのは呼ぶ側）。
    送る文＝その段のいつもの送る文（ビート表と決まり）＋【今回書き直すビート】（ビート表の見出し・直す理由・今の生成プロンプト）。送り先とモデルは段のもの"""
    d = on_route(d, route_of(pj)) if d else of(pj)                     # 渡された中身も、作品のルートが通る段だけにして読む
    step = step_for(d, "prompts")
    if not step:
        raise ValueError("このフレームワークには生成プロンプトの段がありません")
    cuts = [c for c in pj.get("cuts") or [] if c.get("episode") == ep["id"]]
    idx = {c["n"]: k for k, c in enumerate(cuts)}
    want = [n for n in sorted(reasons) if n in idx]
    if not want:
        return {}
    bstep = step_for(d, "beats")
    heads = _beat_heads(output(pj["slug"], bstep["id"], ep["id"]) if bstep else "")
    prompt, _ = build_prompt(pj, d, step, ep)
    secs = state(pj)["eps"].get(ep["id"], {}).get("beat_secs") or []
    rows = []
    for n in want:
        k, c = idx[n], cuts[idx[n]]
        sh, bh = heads[k] if k < len(heads) else ("", "")
        sec = secs[k] if k < len(secs) else c.get("seconds")
        rows.append(f"### ビート｜{sec}秒（ビート表の「## {sh}」の「### ビート {bh}」）\n直す理由：{reasons[n]}\n今の生成プロンプト：\n"
                    + ((c.get("prompt_en") or "").strip() or "（まだ無い）"))
    prompt = (prompt.rstrip() + "\n\n【今回書き直すビート】\n上のビート表のうち、次のビートだけを、直す理由を直して書き直してください（ほかのビートは書かない）。"
              "答えは、ここに並べた順に、上の決まりと同じ形（### ビート｜秒 の見出しから、最後のカットの Sound: まで）で書きます。カットの数と秒の区切りはビート表のまま変えません。\n\n"
              + "\n\n".join(rows) + "\n")
    text = _call(pj, step, prompt)                                    # 段と同じ送り先・モデル（step_route）
    bodies = [b.split("\n", 1)[1].strip() if "\n" in b else "" for b in re.split(BEAT_HEAD, text or "")[1:]]
    out_dir = work_dir(pj["slug"], ep["id"]) / "review"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{step['id']}_redo_" + "_".join(f"b{n}" for n in want[:6])
    (out_dir / f"{stem}_prompt.md").write_text(prompt, encoding="utf-8")
    (out_dir / f"{stem}.md").write_text(text or "", encoding="utf-8")
    if len(bodies) != len(want):
        raise ValueError(f"書き直した生成プロンプトの数（{len(bodies)}）が頼んだビートの数（{len(want)}）と合いません")
    out = {}
    for n, body in zip(want, bodies):
        old = (cuts[idx[n]].get("prompt_en") or "").strip()
        if "[Shot" in body and (not old or _shot_spans(body) == _shot_spans(old)):   # カットの秒の区切りはビート表のまま（違えば使わない）
            out[n] = body
    return out


def _fill_targets(ep, reasons):
    """演技の欄のやり直しの行：{行の番号 tag: 理由}（reasons は {tag: 理由}）と、送る文の行の一覧"""
    rows, refs = fill_rows(ep)
    want = {t: why for t, why in reasons.items() if t in refs}
    return want, rows


def redo_fill(pj, ep, reasons, d=None):
    """演技の欄の段に、reasons（{行の番号 "場面-行": 理由}）の行だけをもう一度書かせる → {番号: 欄}。作品には書かない"""
    d = on_route(d, route_of(pj)) if d else of(pj)                     # 渡された中身も、作品のルートが通る段だけにして読む
    step = step_for(d, "acting")
    if not step:
        raise ValueError("このフレームワークにはセリフの演技の欄の段がありません")
    want, _ = _fill_targets(ep, reasons)
    if not want:
        return {}
    prompt, _ = build_prompt(pj, d, step, ep)
    prompt = (prompt.rstrip() + "\n\n【今回書き直す行】\n上の行のうち、次の番号の行だけを、理由を直して書いてください（ほかの行は書かない）。形は上と同じ JSON の配列です。\n"
              + "\n".join(f"- {t}：{why}" for t, why in want.items()) + "\n")
    text = _call(pj, step, prompt)                                    # 段と同じ送り先・モデル（step_route）
    out_dir = work_dir(pj["slug"], ep["id"]) / "review"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{step['id']}_redo_" + "_".join(t.replace("-", "_") for t in list(want)[:6])
    (out_dir / f"{stem}_prompt.md").write_text(prompt, encoding="utf-8")
    (out_dir / f"{stem}.md").write_text(text or "", encoding="utf-8")
    got = {str(a.get("id")): a for a in _json_of(text, "[") if isinstance(a, dict)}
    return {t: got[t] for t in want if t in got}


def _fill_issues(pj, ep, arr):
    """演技の欄の答え（配列）のうち、読みに漢字・数字・ローマ字が残る行と、話す相手の無い行・読めない行 → {番号: 理由}"""
    got = {str(a.get("id")): a for a in arr if isinstance(a, dict)}
    _, refs = fill_rows(ep)
    out = {}
    for tag, (si, li) in refs.items():
        a = got.get(tag)
        if not a:
            continue
        ln = ep["scenes"][si]["lines"][li]
        prob = P.speech_problem(ln.get("text"), a.get("speech"))
        if prob:
            out[tag] = f"{prob}。人の名前・地名も含めて全部ひらがなで書く"
        elif ln.get("char") != NARRATOR and P.to_kind(pj, a.get("to"))[0] in ("none", "unknown"):   # 2 人の名前の並び・人物表に無い名前は相手が消えて生成の前に止まる
            out[tag] = f"話す相手（to）「{(a.get('to') or '').strip()}」が読めません。人物のフルネーム 1 人か「全員」「独り言」「画面外：フルネーム」で書く"
    return out


def check_answer(pj, d, step, ep, text):
    """段の答えを取り込む前の点検。演技の欄：読みに漢字が残る行・相手の無い行を、その行だけもう一度（REDO_MAX 回まで。残れば止める）。
    生成プロンプト：試しに入れて生成の前の点検をかけ、直せる誤りのあるビートだけもう一度（REDO_MAX 回まで。残った物は一括生成の直しが受け持つ）→ (答え, 記録の一言)"""
    out = step.get("output")
    if out == "acting":
        arr = _json_of(text, "[")
        for _ in range(int(limit(pj, "redo_max", REDO_MAX))):             # FW の limits.redo_max（書かなければ今の回数）
            bad = _fill_issues(pj, ep, arr)
            if not bad:
                break
            got = redo_fill(pj, ep, bad, d)
            arr = [dict(a, **got[str(a.get("id"))]) if str(a.get("id")) in got else a for a in arr if isinstance(a, dict)]
        bad = _fill_issues(pj, ep, arr)
        if bad:
            raise ValueError("演技の欄で直らない行があります：" + "／".join(f"{t} {why}" for t, why in list(bad.items())[:5]))
        return json.dumps(arr, ensure_ascii=False), ""
    if out == "prompts":
        import copy
        note = ""
        redo = int(limit(pj, "redo_max", REDO_MAX))
        for k in range(redo + 1):
            trial = copy.deepcopy(pj)
            e2 = next(x for x in trial["episodes"] if x["id"] == ep["id"])
            apply_prompts(trial, e2, text)
            errs = {n: [x for x in es if fix_socket(x) == "prompts"] for n, es in gen_errors(trial, {c["n"] for c in trial["cuts"] if c.get("episode") == ep["id"]}).items()}
            errs = {n: es for n, es in errs.items() if es}
            if not errs or k == redo:
                if errs:
                    note = f"生成プロンプトの誤りが {len(errs)} ビート残った（一括生成の直しが受け持つ）"
                break
            got = redo_prompts(trial, e2, {n: " / ".join(x.split(": ", 1)[-1] for x in es) for n, es in errs.items()}, d)
            if not got:
                break
            cuts = [c for c in trial["cuts"] if c.get("episode") == ep["id"]]
            parts = re.split(BEAT_HEAD, text)[1:]
            for i, c in enumerate(cuts):
                if c["n"] in got and i < len(parts):
                    first = parts[i].split("\n", 1)[0]
                    parts[i] = first + "\n" + got[c["n"]] + "\n\n"
            text = re.split(BEAT_HEAD, text)[0] + "".join("### ビート " + b for b in parts)
            note = f"生成プロンプトの {len(got)} ビートを書き直させた"
        return text, note
    return text, ""


def apply_fill_fix(pj, ep, got):
    """演技の欄のやり直しの答え（{番号: 欄}）を、場面の行と、そのビートのセリフに直接入れる。一括生成の最中なので、場面からビートを作り直さない（ビートの番号を変えない）"""
    _, refs = fill_rows(ep)
    for tag, a in got.items():
        if tag not in refs:
            continue
        si, li = refs[tag]
        ln = ep["scenes"][si]["lines"][li]
        ln.update({k: a[k] for k in ("speech", "to", "gaze", "voice_en", "face_en", "tempo", "en") if a.get(k)})
        for c in pj.get("cuts") or []:
            if c.get("episode") != ep["id"]:
                continue
            for dl in c.get("dialogue") or []:
                if dl.get("ja") == ln.get("text"):
                    for k in ("speech", "gaze", "voice_en", "face_en", "tempo"):
                        if ln.get(k):
                            dl[k] = ln[k]
                    if ln.get("to") and not dl.get("to"):
                        kind_to, to_id = P.to_kind(pj, ln["to"])
                        if kind_to in ("person", "object") and to_id:
                            dl["to"] = "@" + to_id
                        elif kind_to == "offscreen":
                            dl["to"], dl["to_offscreen"] = ("@" + to_id) if to_id else P.TO_OFF, True
                        elif kind_to in ("all", "self"):
                            dl["to"] = P.TO_ALL if kind_to == "all" else P.TO_SELF


def fill_reasons(pj, ep, errs):
    """生成の前の点検のエラー（演技の欄が直す物）→ {行の番号: 理由}。エラーの「セリフ「…」」の文で行を探す"""
    _, refs = fill_rows(ep)
    out = {}
    for e in errs:
        m = re.search(r"セリフ「([^」]*)」", e)
        if not m:
            continue
        for tag, (si, li) in refs.items():
            t = ep["scenes"][si]["lines"][li].get("text") or ""
            if t == m.group(1) or (m.group(1) and t.startswith(m.group(1))):
                why = e.split(": ", 1)[-1][:200]
                out[tag] = why + ("。人の名前・地名も含めて全部ひらがなで書く" if "読み" in why else "。相手は人物表の名前のとおりに書く")   # ひらがなの指示は読みの誤りだけ（相手の誤りにも付けると、相手の名前がひらがなで書かれる）
    return out


def fix_beat(pj, n, errs, d=None):
    """一括生成で生成の前の点検に止められたビート n を、FW の段で直す → {"lines": {番号: 欄}, "prompt": 本文 or None, "left": [直せない誤り]}。作品には書かない
    （演技の欄の誤りは演技の欄の段、生成プロンプトの誤りは生成プロンプトの段。どちらでもない誤りは left に残す＝止めて知らせる）"""
    d = on_route(d, route_of(pj)) if d else of(pj)                     # 渡された中身も、作品のルートが通る段だけにして読む
    ep = _ep_of(pj, n)
    if not ep:
        raise ValueError(f"ビート {n} の話がありません")
    acting = [e for e in errs if fix_socket(e) == "acting"]
    prompt = [e for e in errs if fix_socket(e) == "prompts"]
    left = [e for e in errs if fix_socket(e) is None]
    res = {"lines": {}, "prompt": None, "left": left}
    if acting:
        rs = fill_reasons(pj, ep, acting)
        if not rs:
            res["left"] += acting
        else:
            res["lines"] = redo_fill(pj, ep, rs, d)
    if prompt:
        got = redo_prompts(pj, ep, {n: " / ".join(e.split(": ", 1)[-1] for e in prompt)}, d)
        res["prompt"] = got.get(n)
        if not res["prompt"]:
            res["left"] += prompt
    return res


# 素材の画像の文の直し（受け口 assets の段の直しの依頼文 <段の id>.fix.md）
def asset_fix_text(pj, d, material):
    """素材の画像が断られたときの直しの送る文＝段の直しの依頼文＋本体の材料（いまの文・断りの文・これまでの回・答えの形）。無ければ None"""
    step = step_for(d, "assets")
    if not step or not step.get("fix"):
        return None
    return d["templates"][f"{step['id']}.fix"].rstrip() + "\n\n" + material.strip() + "\n"


def run_asset_fix(pj, material, d=None):
    """素材の画像の文の直しを FW の段（素材の受け口の段のモデル）で → 答えの文。FW に直しの依頼文が無ければ ValueError"""
    d = on_route(d, route_of(pj)) if d else of(pj)                     # 渡された中身も、作品のルートが通る段だけにして読む
    text = asset_fix_text(pj, d, material)
    if text is None:
        raise ValueError(f"フレームワーク {d.get('title') or ''}には素材の画像の文の直し（{(step_for(d, 'assets') or {}).get('id', 'X')}.fix.md）がありません")
    step = step_for(d, "assets")
    from . import assist as AS
    if AS.MODE == "mock" or os.environ.get("MOTTO_ASSIST_MODE") == "mock":
        return json.dumps({"cause_ja": "試し", "changes_ja": "試し", "head_en": "plain illustration", "subject_en": "a plain figure"})
    from . import llm as L
    route, model = step_route(d, step)                                # 素材の受け口の段と同じ送り先・モデル
    return L.complete(route, text, slug=pj["slug"], timeout=300, override=model).text


# 人物の顔の候補から 1 枚を選ぶ（受け口 assets の段に cast {count, model} があれば。依頼文は <段の id>.cast.md。
# 顔の候補を何枚か作り、AI が見比べて選ぶ。外の作り手と同じく、作ってから選ぶ）
def cast_opts(pj):
    """作品の FW の人物の顔の選び方 → {count, model, step, d}（無ければ None）"""
    did = framework_of(pj) if pj else None
    d = of(pj) if did else None
    step = step_for(d, "assets") if d else None
    c = (step or {}).get("cast")
    if not isinstance(c, dict) or f"{step['id']}.cast" not in d["templates"]:
        return None
    return {"count": max(2, min(int(c.get("count") or 4), 4)), "model": c.get("model"), "step": step, "d": d}


CAST_PICK_RE = re.compile(r'"pick"\s*:\s*(\d+)')


def run_cast(pj, asset, candidates, others):
    """人物 asset の候補の画像（パスの一覧）から 1 枚を選ぶ → (0 からの番号, 理由)。
    others＝[(名前, 顔の型の行, 画像のパス)]：すでに決まったほかの人物（似ていない 1 枚を選ぶため）"""
    o = cast_opts(pj)
    if not o or len(candidates) < 2:
        return 0, ""
    from . import assist as AS
    if AS.MODE == "mock" or os.environ.get("MOTTO_ASSIST_MODE") == "mock":
        return 0, "試し"
    order = list(range(len(candidates)))
    random.shuffle(order)                                              # 並び順を毎回入れ替える（並べた順のまま見せると 5 人とも 4 枚目を選んだ）
    candidates = [candidates[i] for i in order]
    lines = [o["d"]["templates"][f"{o['step']['id']}.cast"].rstrip(), "",
             f"【この人物】{asset.get('name_ja') or asset.get('id')}（{(asset.get('appearance_ja') or '').splitlines()[0] if asset.get('appearance_ja') else ''}）",
             f"見た目：{(asset.get('appearance_ja') or '').replace(chr(10), '／')}",
             "", f"【候補】付けた画像の 1〜{len(candidates)} 枚目が、この人物の候補 1〜{len(candidates)} です。"]
    if others:
        lines += ["", f"【決まっているほかの人物】付けた画像の {len(candidates) + 1} 枚目から順に："]
        lines += [f"- {nm}：{ty}" for nm, ty, _ in others]
    lines += ["", '答えは JSON だけ：{"pick": 候補の番号, "reason_ja": "選んだ理由（1 文）"}']
    from . import llm as L
    route, _ = step_route(o["d"], o["step"])
    import tempfile
    from PIL import Image
    with tempfile.TemporaryDirectory(prefix="motto_cast_") as tmp:   # 顔の寄り（シートの左の 3 分の 1 の上）だけを見せる：シート全体では顔が小さく、老けた顔を選んだ
        def face(path, i):
            with Image.open(path) as im:
                w, h = im.size
                out = Path(tmp) / f"{i}.png"
                (im.crop((0, 0, int(w * 0.34), int(h * 0.62))) if w > h else im.copy()).convert("RGB").save(out)
            return str(out)
        imgs = [face(x, i) for i, x in enumerate(list(candidates) + [x for _, _, x in others])]
        text = L.complete(route, "\n".join(lines), slug=pj["slug"], timeout=600, images=imgs, override=o["model"]).text
    m = CAST_PICK_RE.search(text or "")
    k = int(m.group(1)) - 1 if m else 0
    why = re.search(r'"reason_ja"\s*:\s*"([^"]*)"', text or "")
    return order[k if 0 <= k < len(candidates) else 0], (why.group(1) if why else "")


# BGM（話の並びの段に bgm: true があれば、その段が 16 曲の指定を書く。区間は編集表の段）
def bgm_material(pj=None):
    """話の並びの段に付ける BGM の決まり（役目の一覧と曲の指定の書き方。正本はスキル bgm）と答えの形。
    FW が bgm.roles で役目を決めていれば、スキルの役目の一覧（<roles>）をその一覧に入れ替え、曲の数もその数にする"""
    from . import music as MU
    part = MU.skill_part_for(pj, "曲の指定を書く") if pj is not None else MU._skill_part("曲の指定を書く")
    n = len(bgm_roles(pj)) if pj is not None else len(MU.ROLES)
    return (f"\n\n【BGM の曲の指定（この作品の {n} 曲。答えの最後に書く）】\n" + part
            + f"\n\n設計の表のあとに、{n} の役目すべての曲の指定を、次の JSON で書いてください：\n"
            '```json\n{"bgm": {"<役目の英字>": {"tags": "…", "bpm": 数, "key": "… major|minor", "lyrics": "[Intro - …]\\n\\n[Main Theme - …]\\n\\n…"}, …}}\n```\n')


def bgm_specs_of(text):
    """話の並びの段の答えの BGM の曲の指定 → {役目: 指定}（読めなければ None）"""
    m = re.search(r'\{\s*"bgm"\s*:', text or "")
    if not m:
        return None
    try:
        return (_json_of(text[m.start():]) or {}).get("bgm") or None
    except ValueError:
        return None


def edit_llm(pj, prompt, d=None):
    """編集表の段のモデルで 1 回呼ぶ（画面の「BGM を区間ごとに当てる」の当て直しなど、編集表の段が受け持つ仕事）。編集表の段が無ければ ValueError"""
    d = on_route(d, route_of(pj)) if d else of(pj)                     # 渡された中身も、作品のルートが通る段だけにして読む
    step = step_for(d, "edit")
    if not step:
        raise ValueError(f"フレームワーク {d.get('title') or ''}には編集表の段がありません")
    return _call(pj, step, prompt)                                    # 段と同じ送り先・モデル（step_route）


# 画面の会話（framework.json の chat：指示書 chat.md とモデル。段ではない）
def chat_of(pj):
    """FW の作品の会話の設定 {model, text}（FW の作品でなければ None、FW に会話の設定が無ければ {}）"""
    did = framework_of(pj)
    if not did:
        return None
    d = of(pj)
    if not d or not d.get("chat"):
        return {}
    return {"model": (d["chat"] or {}).get("model") or {}, "text": d["templates"].get("chat") or "", "title": d.get("title") or did}


def chat_rules(pj):
    """会話の指示書に付ける、この FW の脚本とプロンプトの決まり（ビート表・演技の欄・生成プロンプトの段の依頼文。作品の動画生成モデル用）"""
    d = of(pj)
    out = []
    for sock in ("beats", "acting", "prompts"):
        st = step_for(d, sock)
        if st:
            out.append(f"### {st['name']}（段 {st['id']}）の決まり\n" + fill_limits(pj, template_for(d, st, pj)).replace("{N}", "N").replace("{IDS}", "（場面ごとの @id は作品の素材を見る）").strip())
    return "\n\n".join(out)


# --- 編集表（受け口 edit） -------------------------------------------------
# 道具は本体（transitions.py の遷移・回想の見た目・時間の文字、shot.py の字幕・人物紹介、music.py と shot.py の BGM）。
# フレームワークは ①編集表の段（話ごと・脚本から決める）と ②framework.json の edit（版で決まった設定）で、その使い方を決める。
# 決める順：人が画面で直したもの → 編集表・edit の設定 → 本体の今の自動。編集表に書かなかった所は今の自動のまま

EDIT_SETTING_KEYS = ("sub_style", "bgm_vol", "transitions", "card_max", "intro_max")   # framework.json の edit に書ける物（card_max・intro_max＝時間の文字・人物紹介のひと言の最長）
SUB_ORIENT = ("tall", "wide")                                            # 字幕の見た目は向きごと（tall＝縦 9:16、wide＝横 16:9）
CARD_MAX = 12                                                            # 時間の文字の最長（画面の中央に 1 行で出す）
INTRO_MAX = 16                                                           # 人物紹介のひと言の最長


def edit_settings(x):
    """フレームワークの edit の設定（作品か framework.json の中身。無ければ {}）。作品から読むときは framework.json だけを読む（字幕の見た目のたびに依頼文まで読まない）"""
    d = _meta(framework_of(x))[1] if isinstance(x, dict) and "slug" in x else x
    return ((d or {}).get("edit") or {}) if isinstance(d, dict) else {}


def edit_max(d, key):
    """時間の文字（card_max）・人物紹介のひと言（intro_max）の最長の字数（FW の edit に書いていなければ CARD_MAX・INTRO_MAX）"""
    return int(edit_settings(d).get(key) or {"card_max": CARD_MAX, "intro_max": INTRO_MAX}[key])


def edit_kinds(d):
    """編集表で選べる遷移（edit.transitions で絞れる。cut はいつも選べる）"""
    allow = edit_settings(d).get("transitions")
    from . import transitions as TR
    return [k for k in TR.KINDS_JA if k == "cut" or not allow or k in allow]


def _edit_setting_issues(j):
    """framework.json の edit が本体の道具に合うか（日本語の一覧）"""
    from . import shot as SH
    from . import transitions as TR
    e = j.get("edit")
    if e is None:
        return []
    if not isinstance(e, dict):
        return ["編集の設定（edit）は {sub_style, bgm_vol, transitions, card_max, intro_max} の形にしてください"]
    bad = [f"編集の設定（edit）の「{k}」はありません（{'・'.join(EDIT_SETTING_KEYS)} のどれか）" for k in e if k not in EDIT_SETTING_KEYS]
    for o, st in (e.get("sub_style") or {}).items():
        if o not in SUB_ORIENT:
            bad.append(f"字幕の見た目（edit.sub_style）の向き「{o}」はありません（tall＝縦・wide＝横）")
            continue
        for k, v in (st or {}).items():
            if k not in SH.SUB_RANGE:
                bad.append(f"字幕の見た目（edit.sub_style.{o}）の「{k}」はありません（{'・'.join(SH.SUB_RANGE)} のどれか）")
            elif not isinstance(v, (int, float)) or not SH.SUB_RANGE[k][0] <= v <= SH.SUB_RANGE[k][1]:
                bad.append(f"字幕の見た目（edit.sub_style.{o}.{k}）は {SH.SUB_RANGE[k][0]}〜{SH.SUB_RANGE[k][1]} の数にしてください")
    if "bgm_vol" in e and e["bgm_vol"] not in SH.BGM_VOLS:
        bad.append(f"BGM の音量（edit.bgm_vol）は {'・'.join(SH.BGM_VOLS)} のどれかにしてください")
    bad += [f"遷移（edit.transitions）の「{k}」はありません（{'・'.join(TR.KINDS_JA)} のどれか）" for k in e.get("transitions") or [] if k not in TR.KINDS_JA]
    for k in ("card_max", "intro_max"):
        if k in e and (isinstance(e[k], bool) or not isinstance(e[k], int) or not 1 <= e[k] <= 100):
            bad.append(f"編集の設定（edit.{k}）は 1〜100 の整数にしてください")
    return bad


def _who(pj, line):
    """セリフの行の話す人の名前（人物の表の name_ja。ナレーションはそのまま）"""
    a = P.find_asset(pj, line.get("char") or "") if line.get("char") and line["char"] != NARRATOR else None
    return (a[1].get("name_ja") if a else None) or line.get("char") or ""


def _asset_name(pj, ref):
    """@id（外見 id:look も）→ 人物・舞台・小道具の表の名前（無ければ id のまま）"""
    a = P.find_asset(pj, ref.split(":", 1)[0])
    return (a[1].get("name_ja") if a else None) or ref


def edit_material(pj, d, ep):
    """編集表の段に本体が付ける材料：この話の場面とビート（番号・秒・行）、まだ紹介していない主な人物、使える道具、答えの形"""
    from . import music as MU
    from . import transitions as TR
    cuts = MU.beats_of(pj, ep["id"])
    from . import prompts as PR
    rows = ["【この話の場面とビート】（答えでは、場面は番号、ビートは「ビート」の後ろの番号、カットは「カット」の後ろの番号で指す。カットはビートの中のカメラの切り替わりで、秒はビートの頭から）"]
    for si, sc in enumerate(ep.get("scenes") or [], 1):
        rows.append(f"場面 {si}｜{sc.get('title') or ''}")
        sid = sc.get("id") or f"s{si}"
        for i, c in enumerate(cuts):
            if (c.get("shot_ref") or "").rsplit("#", 1)[0] != sid:
                continue
            lines = P.cut_lines(pj, c) or []
            act = any(l.get("kind") == "action" for l in lines)
            rows.append(f"  ビート {MU.beat_label(c, i)}（{float(c.get('seconds') or 0):g} 秒{'・ト書きあり' if act else ''}）")
            for l in lines:
                rows.append("    " + (f"{_who(pj, l)}「{l.get('text') or ''}」" if l.get("kind") == "line" else f"ト書き：{l.get('text') or ''}"))
            if c.get("prompt_en"):
                for k, sh in enumerate(PR.parse_shots(c["prompt_en"], c.get("seconds")), 1):   # 生成プロンプトのカット割り（人物紹介をそのカットの頭に出す）
                    who = "・".join(_asset_name(pj, x) for x in sh["on_screen"]) or "人物なし"
                    rows.append(f"    カット {k}（{sh['start']:g}〜{sh['end']:g} 秒）映る：{who}" + (f"｜{sh['label']}" if sh["label"] else ""))
    pend = P.intro_pending(pj, ep)
    rows.append("\n【まだ紹介していない主な人物】" + ("・".join(pend) if pend else "なし"))
    kinds = edit_kinds(d)
    rows += ["\n【使える道具】",
             "- 遷移（場面の頭。場面 1 には付けない）：" + "／".join(f"{k}＝{TR.KINDS_JA[k]}" for k in kinds),
             f"- 時間の文字：場面の頭の画面の中央に出す短い文字（{edit_max(d, 'card_max')} 字まで。「三日後」「十五年前」など）。空の文字なら出さない",
             "- 回想の見た目：flashback を true にした場面のビートは、色を少し褪せさせ、光を柔らかくにじませる",
             f"- 人物紹介：ビートの中のカットの頭に、人物の名前とひと言（{edit_max(d, 'intro_max')} 字まで）を重ねる",
             "- BGM：区間の始まりのビートと曲の役目（" + "・".join(f"{r}＝{ja}" for r, ja in bgm_roles(pj)) + f"・{MU.NONE}＝音楽なし）。区間は次の区間の手前まで。短すぎる区間と、1 つの場面の中の 2 回目からの切り替えは本体がつなぐ",
             "\n【答えの形】次の JSON だけ（説明の文は書かない）。決めない所は書かない（書かなかった所は本体の今の自動になる）：",
             '{"scenes": [{"n": <場面の番号>, "transition": "<遷移>", "card": "<時間の文字>", "flashback": <true/false>}],',
             ' "intros": [{"beat": "<ビートの番号>", "shot": <カットの番号>, "name": "<人物の名前>", "text": "<ひと言>"}],',
             ' "bgm": [{"from": "<ビートの番号>", "role": "<役目>"}]}']
    return "\n".join(rows)


def _apply_intros(pj, ep, data, notes, d=None):
    """編集表の答えの人物紹介（intros）→ ビートの紹介（カットの番号つき）か、前の版の答えならビートの最初のト書きの行の紹介。
    前に編集表が付けたこの話の紹介は外してから入れる。読めない所は notes に"""
    from . import music as MU
    from . import prompts as PR
    for sc in ep.get("scenes") or []:
        for l in sc.get("lines") or []:
            if isinstance(l.get("intro"), dict) and l["intro"].get("by") == "framework":
                l.pop("intro")
    cuts = MU.beats_of(pj, ep["id"])
    for c in cuts:
        c.pop("intros", None)                                             # ビートの紹介は編集表だけが書く
    at = {MU.beat_label(c, i): i for i, c in enumerate(cuts)}
    names = _speaker_names(pj)
    for x in data.get("intros") or []:
        i = at.get(str(x.get("beat") or "").strip())
        name = names.get(str(x.get("name") or "").strip())
        a = P.find_asset(pj, name) if name else None
        aid = a[1]["id"] if a else next((c["id"] for c in (pj.get("assets") or {}).get("characters") or [] if c.get("name_ja") == name), None)
        text = str(x.get("text") or "").strip()[:edit_max(d, "intro_max")]
        if x.get("shot") not in (None, ""):                              # カットの番号で指した紹介：そのカットの頭に出す
            try:
                k = int(x["shot"])
            except (TypeError, ValueError):
                k = 0
            n_shots = len(PR.parse_shots(cuts[i].get("prompt_en") or "", cuts[i].get("seconds"))) if i is not None and cuts[i].get("prompt_en") else 0
            if not aid or i is None or not 1 <= k <= n_shots:
                notes.append(f"人物紹介（ビート {x.get('beat')}・カット {x.get('shot')}・{x.get('name')}）：" + ("その人物は人物の表にありません" if not aid else "そのビートかカットがありません"))
                continue
            cuts[i].setdefault("intros", []).append({"char": aid, "text": text, "shot": k, "by": "framework"})
            continue
        line = next((l for l in (P.cut_lines(pj, cuts[i]) or []) if l.get("kind") == "action"), None) if i is not None else None   # カットの番号の無い答え（前の版の編集表）：ビートの最初のト書きの頭
        if not aid or line is None:
            notes.append(f"人物紹介（ビート {x.get('beat')}・{x.get('name')}）：" + ("その人物は人物の表にありません" if not aid else "そのビートにト書きの行がありません"))
            continue
        line["intro"] = {"char": aid, "text": text, "by": "framework"}


def intro_framework(pj):
    """人物紹介の付け直しに使うフレームワーク：作品のフレームワークと同じ名前の一番新しい固めた版（編集表の段があるとき）。無ければ作品のフレームワーク。
    前の版で作った作品の紹介も、今の決まり（その人だけが映るカット）で付け直す"""
    did = framework_of(pj)
    m = re.fullmatch(r"(.+)_v\d+\.\d+", did or "")
    new = latest_package(m.group(1))[0] if m else None
    for x in (new, did):
        d = get(x) if x else None
        if d and step_for(d, "edit"):
            return d
    return None


def redo_intros(slug, ep_id):
    """話 ep_id の人物紹介だけを、編集表の段（intro_framework）でもう一度決めて入れる。遷移・時間の文字・回想・BGM は変えない。
    → 読めなかった所の一覧。編集表の段の無い作品は RuntimeError"""
    pj = P.load(slug)
    d = intro_framework(pj)
    if not d:
        raise RuntimeError("この作品のフレームワークには編集の段がありません")
    step = step_for(d, "edit")
    ep = next(e for e in pj.get("episodes") or [] if e["id"] == ep_id)
    prompt, _note = build_prompt(pj, d, step, ep)
    out_dir = work_dir(slug, ep_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{step['id']}_intro_prompt.md").write_text(prompt, encoding="utf-8")
    text = _call(pj, step, prompt)
    (out_dir / f"{step['id']}_intro.md").write_text(text or "", encoding="utf-8")
    data = _json_of(text)
    if not isinstance(data, dict) or not isinstance(data.get("intros"), list):
        raise RuntimeError("編集の段の答えに人物紹介がありませんでした")
    notes = []

    def f(p2):
        e2 = next(e for e in p2.get("episodes") or [] if e["id"] == ep_id)
        _apply_intros(p2, e2, data, notes, d)
        ap = p2.setdefault("autopilot", {})
        ap.setdefault("log", []).append({"t": time.strftime("%m-%d %H:%M:%S"), "text": f"{P.ep_name(p2, e2['n'])}：人物紹介を付け直した（フレームワーク {d['title']}{'・' + '／'.join(notes) if notes else ''}）"})
    P.update_fresh(slug, f)
    return notes


def apply_edit(pj, ep, text, d=None):
    """受け口 edit：編集表の答え → 場面の edit（遷移・時間の文字・回想）、行の紹介の印、その話の BGM の区間。
    もう一度流したときは、前の編集表の分を外してから入れる。人が画面で選んだ BGM（編集表のでない物）は変えない。読めない所は飛ばして記録に残す"""
    from . import music as MU
    data = _json_of(text)
    d = on_route(d, route_of(pj)) if d else of(pj)                     # 渡された中身も、作品のルートが通る段だけにして読む
    notes, kinds = [], edit_kinds(d)
    scenes = ep.get("scenes") or []
    for sc in scenes:
        sc.pop("edit", None)
    for x in data.get("scenes") or []:
        try:
            sc = scenes[int(x.get("n")) - 1]
        except (TypeError, ValueError, IndexError):
            notes.append(f"場面「{x.get('n')}」はありません")
            continue
        e = {}
        if x.get("transition") not in (None, ""):
            if x["transition"] in kinds:
                e["transition"] = x["transition"]
            else:
                notes.append(f"場面 {x['n']} の遷移「{x['transition']}」は使えません（{'・'.join(kinds)}）")
        if "card" in x:
            e["card"] = str(x.get("card") or "").strip()[:edit_max(d, "card_max")]
        if "flashback" in x:
            e["flashback"] = bool(x.get("flashback"))
        if e:
            sc["edit"] = e
    _apply_intros(pj, ep, data, notes, d)
    cuts = MU.beats_of(pj, ep["id"])
    at = {MU.beat_label(c, i): i for i, c in enumerate(cuts)}
    picks = []
    for x in data.get("bgm") or []:
        i, r = at.get(str(x.get("from") or "").strip()), str(x.get("role") or "").strip()
        if i is None or (r not in dict(bgm_roles(pj)) and r != MU.NONE):
            notes.append(f"BGM の区間（{x.get('from')}・{x.get('role')}）が読めません")
            continue
        picks.append((i, r))
    cur = (pj.get("short_bgm") or {}).get(ep["id"])
    if picks and (not cur or cur.get("by") == "framework"):              # 人が選んだ BGM はそのまま
        if picks[0][0] != 0:
            picks.insert(0, (0, picks[0][1]))                             # 区間は話の頭から
        auto, _ = MU.auto_from_picks(pj, ep["id"], picks)
        pj.setdefault("short_bgm", {})[ep["id"]] = {"auto": auto, "vol": edit_settings(d).get("bgm_vol") or "lowmid", "loop": True, "by": "framework"}
    state(pj)["eps"].setdefault(ep["id"], {"done": []})["edit_notes"] = notes


def test_project(slug="fwf_test", title_ja="", engine="h3"):
    """保存しない試しの作品（FWF の試験で、作品を作らずに段の答えを入れて {IDS}・FILL の行を組む）。engine＝kling・seedance ならそのモデル用の依頼文とビートの長さで流す"""
    pj = json.loads(P.TEMPLATE.read_text(encoding="utf-8"))
    pj.update({"slug": slug, "title_ja": title_ja or slug, "episodes": [], "cuts": []})
    pj["settings"]["studio"] = "short"                                  # FW を選べるのは Shot の作品だけ（作品を作るときと同じ）
    pj["settings"].update(from_original=True, target_seconds=P.ORIGINAL_EP_SECONDS, length_free=False)   # FW は原作から作る作品だけ（作品を作るときと同じ設定。1 話の長さの帯もこれで効く）
    pj["episodes"] = [P.new_episode(pj, 1)]
    for k in P.ASSET_KINDS:
        pj["assets"][k] = []
    P.migrate(pj)
    if engine in ("kling", "seedance"):                                         # Kling・Seedance 用の依頼文と、そのモデルのビートの長さで流す（migrate はこのサーバーで選べないモデルを既定に寄せるので、その後に置く）
        pj["settings"]["video_model"] = KLING_KEY if engine == "kling" else SEEDANCE_KEY
    return pj


# --- 段を流す ---------------------------------------------------------------------

def _call(pj, step, prompt):
    from . import assist as AS
    if AS.MODE == "mock" or os.environ.get("MOTTO_ASSIST_MODE") == "mock":
        time.sleep(float(os.environ.get("MOTTO_MOCK_STEP_SEC") or 0))
        return mock_answer(step["id"], prompt, output=step.get("output"))
    from . import llm as L
    route, model = step_route(None, step)
    return L.complete(route, prompt, slug=pj["slug"], timeout=3600, override=model).text


PICK_RE = re.compile(r"^\s*\d+\s*[.．、)）]\s*(.+?)\s*$")


def pick_one(text):
    """くじの段の答え（「1.」〜の番号付きの案）から 1 つを機械で選ぶ → (段の結果, 選んだ案)。案が 2 つ未満なら「指定なし」（AI に任せる）"""
    ideas = [m.group(1) for m in map(PICK_RE.match, (text or "").splitlines()) if m]
    chosen = random.choice(ideas) if len(ideas) >= 2 else NO_PICK
    return chosen + "\n", chosen


CHAPTER_HEAD_RE = re.compile(r"^\s*#*\s*(?:第\s*[0-9０-９〇一二三四五六七八九十百]+\s*章)?[\s　:：]*")


def chapter_text(k, answer):
    """章ごとの段の答え 1 つ → 「第k章　題」の見出し付きの本文（答えの 1 行目が題。答えに見出しの番号があっても本体の番号に直す）"""
    lines = (answer or "").strip().splitlines()
    title = CHAPTER_HEAD_RE.sub("", lines[0]).strip() if lines else ""
    body = "\n".join(lines[1:]).strip()
    return f"第{k}章　{title}\n{body}".strip() + "\n"


def _run_chapters(pj, d, step, out_dir):
    """章ごとの段（each: chapter）：第 1 章から全部の話数の章まで 1 章ずつ書かせ、つないで 1 つの答えにする → (答え, 記録の一言)。
    書けた章は <段>_chapters/ に残し、途中で止まってもやり直しは続きの章から"""
    total = concept_total(pj)
    if not total:
        raise RuntimeError("全部の話数がありません")
    cdir = out_dir / f"{step['id']}_chapters"
    cdir.mkdir(parents=True, exist_ok=True)
    chs, prev = [], ""
    for k in range(1, total + 1):
        f = cdir / f"第{k:03d}章.md"
        if not f.exists():
            prompt, _ = build_prompt(pj, d, step, None, chapter=k, prev_chapter=prev)
            (cdir / f"第{k:03d}章_prompt.md").write_text(prompt, encoding="utf-8")
            ans = _call(pj, step, prompt)
            if not (ans or "").strip():
                raise RuntimeError(f"第 {k} 章の答えが空でした")
            tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
            tmp.write_text(chapter_text(k, ans), encoding="utf-8")
            os.replace(tmp, f)
        prev = f.read_text(encoding="utf-8")
        chs.append(prev.strip())
    text = "\n\n".join(chs) + "\n"
    return text, f"全 {total} 章・{len(text):,} 字"


def _run(slug, sid, ep_id):
    try:
        pj = P.load(slug)
        d = of(pj)
        step = step_of(d, sid)
        ep = next((e for e in pj.get("episodes") or [] if e["id"] == ep_id), None) if ep_id else None
        out_dir = work_dir(slug, ep_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        if step.get("each") == "chapter":
            text, note = _run_chapters(pj, d, step, out_dir)
        else:
            prompt, note = build_prompt(pj, d, step, ep)
            (out_dir / f"{sid}_prompt.md").write_text(prompt, encoding="utf-8")
            text = _call(pj, step, prompt)
        if not (text or "").strip():
            raise RuntimeError("答えが空でした")
        if step.get("pick"):                                           # くじの段：案の中から機械が 1 つ選ぶ（AI に選ばせると毎回同じ所に寄るため。dramascript の設定のくじと同じ）
            (out_dir / f"{sid}_answer.md").write_text(text, encoding="utf-8")
            text, chosen = pick_one(text)
            note = "・".join(x for x in (note, f"くじ：{chosen}") if x)
        done = finish_answer(pj, sid, ep, text, d)                     # ビート表の受け口：秒をコードが数えて入れる（次の段はこの形を読む）
        if done != text:
            (out_dir / f"{sid}_answer.md").write_text(text, encoding="utf-8")   # モデルの答えそのまま
            text = done
        checked, chk = check_answer(pj, d, step, ep, text)             # 演技の欄・生成プロンプト：誤りのある行・ビートだけ、その段にもう一度
        if checked != text:
            (out_dir / f"{sid}_first.md").write_text(text, encoding="utf-8")
            text = checked
        note = "・".join(x for x in (note, chk) if x)
        (out_dir / f"{sid}.md").write_text(text, encoding="utf-8")
        sec = round(time.time() - t0)

        def _apply(p):
            e = apply_step(p, sid, ep_id, text, d)
            if step.get("bgm") and step.get("output") == "episodes":
                from . import music as MU
                specs = bgm_specs_of(text)
                try:
                    MU.put_specs(p, MU.clean_specs(specs, bgm_roles(p))) if specs else None
                except RuntimeError as e:
                    specs = None
                    print(f"[フレームワーク] {slug}: BGM の曲の指定が読めませんでした（{e}）", flush=True)
                if not specs:
                    (p.setdefault("autopilot", {})).setdefault("log", []).append({"t": time.strftime("%m-%d %H:%M:%S"), "text": f"フレームワーク {d['title']}の段「{step_name(pj, sid)}」の答えに BGM の曲の指定がありませんでした（BGM は作らない）"})
            state(p)["errors"].pop(f"{ep_id or ''}:{sid}", None)
            mark_done(p, d, sid, ep_id)
            ap = p.get("autopilot") or {}
            ap.setdefault("log", []).append({"t": time.strftime("%m-%d %H:%M:%S"), "text": f"{P.ep_name(p, e['n']) + '：' if e else ''}フレームワーク {d['title']}の段「{step_name(pj, sid)}」が済んだ（{sec} 秒{'・' + note if note else ''}）"})
        P.update_fresh(slug, _apply)
    except Exception as ex:
        traceback.print_exc()
        msg = str(ex)[:3000]                                          # ビートの長さの外れは一覧ごと次のやり直しの依頼文に付けるので、途中で切らない

        def _err(p):
            state(p)["errors"][f"{ep_id or ''}:{sid}"] = msg
        try:
            P.update_fresh(slug, _err)
        except Exception:
            pass
    finally:
        with _lock:
            _busy.pop(slug, None)


# --- 審査の段階（版ごと） -------------------------------------------------
# 受け口 review「審査」（Spine では段 Q）：できた版を画像で見て、5 つ（背景の乱れ・物理的におかしい・同じ人が 2 人以上・頭に素材がそのまま出る・画面の割れ）を探す。
# 受け口 prompt_fix「プロンプトの点検」（Spine では段 QF）：審査で見つかった所が生成プロンプトの文のせいか確かめ、疑いがあれば書き直す（生成プロンプトの受け口の段と同じ送り先・モデル）。
# どちらも framework.json の scope は "version"（話の段の順番には入らない）。審査はどの動画生成モデルでも共通

REVIEW_KEYS = {"background": "背景の乱れ", "physics": "物理的におかしい", "duplicate": "同じ人が 2 人以上", "head_asset": "頭に素材がそのまま出る", "split": "画面の割れ"}
RETRY_KEYS = ("background", "physics", "duplicate", "split")            # 見つかったら作り直す（head_asset だけなら頭を切る）


def review_keys(d):
    """審査の項目 {キー: (名前, action)}。FW の review.keys（{キー: {name, action}}）があればそれ、無ければ今の 5 項目（REVIEW_KEYS・RETRY_KEYS。head_asset は trim）。
    d は get() の中身か framework.json の中身"""
    ks = ((d or {}).get("review") or {}).get("keys") if isinstance((d or {}).get("review"), dict) else None
    if isinstance(ks, dict) and ks:
        return {k: (str(v.get("name") or k), v.get("action") or "retry") for k, v in ks.items() if isinstance(v, dict)}
    return {k: (ja, "retry" if k in RETRY_KEYS else "trim") for k, ja in REVIEW_KEYS.items()}


def human_review_on(pj):
    """作品の FW が最後に人の審査を入れるか（framework.json の review.human）"""
    rv = fw_json(pj).get("review")
    return isinstance(rv, dict) and rv.get("human") is True


def retry_keys(d):
    """見つかったら作り直す審査の項目（action retry）"""
    return tuple(k for k, (_n, a) in review_keys(d).items() if a == "retry")


def review_items_text(d):
    """審査の段に本体が付ける項目の一覧と答えの形（FW が review.keys を決めたときだけ。書かない FW は今の送る文のまま＝空）"""
    if not (isinstance((d or {}).get("review"), dict) and d["review"].get("keys")):
        return ""
    ks = review_keys(d)
    return ("\n\n【審査の項目】（答えは次のキーをすべて書いた JSON だけ。見つかれば found を true に、time は秒、note は短い説明）\n"
            + "\n".join(f"- {k}：{nm}" for k, (nm, _a) in ks.items()) + "\n"
            + json.dumps({k: {"found": False, "time": None, "note": ""} for k in ks}, ensure_ascii=False) + "\n")


def step_of(d, sid):
    return next((s for s in (d or {}).get("steps") or [] if s["id"] == sid), None)


def step_route(d, step):
    """段が呼ぶ割り当て（route）と、この段だけの送り先とモデル（model。無ければ None）→ (route, model)。流す所（_call・_llm・run_fix）と管理画面の ② が同じ決まりを読む
    段の model があれば割り当てより優先（フレームワークは決めたモデルで動かす）。プロンプトの点検の段は、生成プロンプトの受け口の段と同じ送り先・モデル"""
    if step.get("output") == "prompt_fix":
        v2 = step_for(d, "prompts") or {}
        return step.get("route") or v2.get("route") or "assist.script", step.get("model") or v2.get("model")   # 点検の段に自分のモデルがあればそれ、無ければ生成プロンプトの段と同じ
    return step.get("route") or "assist.script", step.get("model")


def has_review(d):
    """このフレームワークに審査の段（受け口 review）があるか"""
    return step_for(d, "review") is not None


def _llm(pj, step, prompt, images=None):
    """段の 1 回の呼び出し（審査の段は画像付き）。段の model（{provider, model, effort}）があればその送り先とモデルで"""
    from . import assist as AS
    if AS.MODE == "mock" or os.environ.get("MOTTO_ASSIST_MODE") == "mock":
        return mock_answer(step["id"], prompt, output=step.get("output"))
    from . import llm as L
    return L.complete(step.get("route") or "assist.script", prompt, slug=pj["slug"], timeout=1800, images=images, override=step.get("model")).text


def parse_review(text, d=None):
    """審査の答え（JSON）→ {キー: {found, time, note}}。キーが抜けていれば見つからなかった扱いにせず、読めない答えとして止める。項目は FW の review.keys（review_keys）"""
    j = _json_of(text)
    out = {}
    for k, (nm, _a) in review_keys(d).items():
        v = j.get(k)
        if not isinstance(v, dict) or "found" not in v:
            raise ValueError(f"審査の答えに「{nm}」（{k}）がありません")
        out[k] = {"found": bool(v.get("found")), "time": v.get("time"), "note": str(v.get("note") or "").strip()}
    return out


def review_decision(items, leak_end=None, d=None):
    """審査の結果 → 判定 {result: ok|retry|trim, reason, trim_at}。作り直す物が無く頭の素材だけなら頭を切る。
    項目と道具は FW の review.keys（retry 作り直す・trim 頭を切る・note 記録だけ。書かなければ今の 5 項目）"""
    def _sec(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None
    ks = review_keys(d)
    found = lambda act: [k for k, (_n, a) in ks.items() if a == act and (items.get(k) or {}).get("found")]
    trims = found("trim")
    leak = leak_end if trims and leak_end else None
    bad = [k for k in found("retry")
           if not (leak and _sec(items[k].get("time")) is not None and _sec(items[k]["time"]) < leak)]   # 頭の素材の中だけの失敗は、頭を切れば消える（分身が素材の引きの絵の中だけにある、など）
    if bad:
        return {"result": "retry", "reason": "・".join(f"{ks[k][0]}" + (f"（{items[k]['time']} 秒）" if items[k].get("time") not in (None, "") else "") for k in bad)[:80], "keys": bad}
    if trims and leak_end:
        return {"result": "trim", "reason": "・".join(ks[k][0] for k in trims), "trim_at": leak_end, "keys": trims}
    if trims:                                                          # 切る位置が分からない：切らずに作り直す（位置の無いまま切ろうとして審査の段が落ち、一般のアシストに回っていた）
        return {"result": "retry", "reason": "・".join(ks[k][0] for k in trims) + "（切る位置が分からない）", "keys": trims}
    notes = found("note")
    humans = found("human")                                            # 作り直さず人の審査に回す項目（review.keys の action human）
    if humans:
        return {"result": "ok", "reason": "人の審査に回す：" + "・".join(f"{ks[k][0]}" + (f"（{items[k]['time']} 秒）" if items[k].get("time") not in (None, "") else "") + ("：" + str(items[k].get("note")) if items[k].get("note") else "") for k in humans)[:200],
                "keys": [], "human": humans}
    return {"result": "ok", "reason": f"審査の {len(ks)} 項目に問題なし" + ("（記録：" + "・".join(ks[k][0] for k in notes) + "）" if notes else ""), "keys": []}


def review_prompt(pj, d, n, material):
    """審査の段の送る文＝依頼文＋この版の材料（映るはずの人・カットの切り替え・画像の並び・生成プロンプト）"""
    step = step_for(d, "review")
    return fill_limits(pj, template_for(d, step, pj)).rstrip() + review_items_text(d) + "\n\n" + material["text"]


def run_review(pj, n, ver_idx, d=None):
    """ビート n の版（0 始まり）に審査の段をかける → {items, decision, answer}。答えと送った文は作品の framework/<話>/ に残す"""
    from . import review as RV
    d = on_route(d, route_of(pj)) if d else of(pj)                     # 渡された中身も、作品のルートが通る段だけにして読む
    step = step_for(d, "review")
    if not step:
        raise ValueError("このフレームワークには審査の段がありません")
    mat = RV.review_material(pj, n, ver_idx)
    prompt = review_prompt(pj, d, n, mat)
    route, model = step_route(d, step)
    text = _llm(pj, dict(step, route=route, model=model), prompt, images=mat["images"])
    items = parse_review(text, d)
    dec = review_decision(items, mat.get("leak_end"), d)
    cut = P.get_cut(pj, n)
    out = work_dir(pj["slug"], cut.get("episode")) / "review"
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{step['id']}_b{n}_v{int(ver_idx) + 1}"
    (out / f"{stem}_prompt.md").write_text(prompt, encoding="utf-8")
    (out / f"{stem}.md").write_text(text, encoding="utf-8")
    return {"items": items, "decision": dec, "answer": text, "images": mat["images"], "leak_end": mat.get("leak_end")}


SHOT_HEAD_RE = re.compile(r"^\[Shot\s*\d+\s*·\s*([\d.]+)-([\d.]+)s", re.M)


def _shot_spans(body):
    return [(float(a), float(b)) for a, b in SHOT_HEAD_RE.findall(body or "")]


def fix_prompt_text(pj, d, n, items, refused=None):
    """プロンプトの点検の段の送る文＝依頼文＋直す理由＋今の生成プロンプト＋生成プロンプトの受け口の段の依頼文（書き方の決まり）。
    直す理由は、審査で見つかった所（items）か、動画モデルに断られた文（refused＝断りの文と、断られた記録から学んだ物。一般のアシストでなくこの段で言い換える）"""
    step, v2 = step_for(d, "prompt_fix"), step_for(d, "prompts")
    cut = P.get_cut(pj, n)
    ep = next((e for e in pj.get("episodes") or [] if e.get("id") == cut.get("episode")), None) or {"n": 1, "scenes": []}
    ks, rk = review_keys(d), retry_keys(d)
    found = [f"- {ks[k][0]}" + (f"（{v['time']} 秒）" if v.get("time") not in (None, "") else "") + (f"：{v['note']}" if v.get("note") else "")
             for k, v in (items or {}).items() if v["found"] and k in rk]
    rules = fill_limits(pj, template_for(d, v2, pj).replace("{N}", str(ep.get("n") or 1)), ep if ep.get("id") else None)
    if "{IDS}" in rules:
        rules = rules.replace("{IDS}", ids_text(pj, ep))
    why = ("\n\n【動画モデルに断られた文】\n" + refused.strip()) if refused else ("\n\n【審査で見つかった所】\n" + ("\n".join(found) or "（なし）"))
    return (fill_limits(pj, template_for(d, step, pj)).rstrip()
            + why
            + f"\n\n【今の生成プロンプト】（{P.beat_label(pj, n)}・{cut.get('seconds') or ''} 秒）\n" + (cut.get("prompt_en") or "").strip()
            + (_voices_text(cut) if refused else "")                              # 断られたとき：送る文に本体が足す声の説明も見せる（見せないと、声の説明が当たったとき何度直しても同じ文で断られる）
            + "\n\n【生成プロンプトの書き方（生成プロンプトの段の依頼文）】\n" + rules.strip() + "\n")


VOICE_HEAD = "### 声"                                                  # プロンプトの点検の答えの、声の説明の言い換えの見出し


def _voice_rows(cut):
    """ビートのセリフのうち、声の説明（voice_en）のある物 → [(番号, セリフ, 声の説明)]。番号は cut["dialogue"] の順（1 始まり）"""
    return [(i, (dl.get("ja") or "").strip(), dl["voice_en"].strip()) for i, dl in enumerate(cut.get("dialogue") or [], 1) if (dl.get("voice_en") or "").strip()]


def _voices_text(cut):
    rows = _voice_rows(cut)
    return ("\n\n【セリフの声の説明】（送るときに、こちらでセリフごとに付ける文）\n" + "\n".join(f"{i}. 「{ja}」：{v}" for i, ja, v in rows)) if rows else ""


def parse_fix_voices(text, cut):
    """プロンプトの点検の答えの「### 声」の欄 → {セリフの番号: 言い換えた声の説明}（今と同じ文・無い番号は入れない）"""
    t = (text or "")
    if VOICE_HEAD not in t:
        return {}
    now = {i: v for i, _, v in _voice_rows(cut)}
    out = {}
    for m in re.finditer(r"^\s*(\d+)[.．]\s*(.+?)\s*$", t.split(VOICE_HEAD, 1)[1], flags=re.M):
        i, v = int(m.group(1)), m.group(2).strip().rstrip(".").strip()
        if i in now and v and v != now[i].rstrip(".").strip():
            out[i] = v
    return out


def apply_fix_voices(pj, cut, voices):
    """言い換えた声の説明を、ビートのセリフと、同じセリフの脚本の行に入れる（次に場面からビートを作り直しても戻らないように）"""
    for i, v in (voices or {}).items():
        dls = cut.get("dialogue") or []
        if not 1 <= i <= len(dls):
            continue
        dls[i - 1]["voice_en"] = v
        ep = next((e for e in pj.get("episodes") or [] if e.get("id") == cut.get("episode")), None)
        for sc in (ep or {}).get("scenes") or []:
            for ln in sc.get("lines") or []:
                if ln.get("text") and ln.get("text") == dls[i - 1].get("ja"):
                    ln["voice_en"] = v


def parse_fix(text, old_body):
    """プロンプトの点検の答え → 書き直した本文か None（変えない）。カットの数と秒の区切りが今の文と違えば使わない（ビート表は変えない段なので）"""
    t = (text or "").split(VOICE_HEAD, 1)[0].strip()
    m = re.search(r"^### ビート[^\n]*\n(.*)", t, flags=re.S | re.M)
    body = (m.group(1) if m else t).strip()
    if "[Shot" not in body:
        return None
    if _shot_spans(body) != _shot_spans(old_body):
        raise ValueError("書き直した生成プロンプトのカットの秒の区切りが今の文と違います（ビート表は変えない）")
    return body


def run_fix(pj, n, items, d=None, refused=None):
    """ビート n の生成プロンプトにプロンプトの点検の段をかける → {changed, body, voices, answer}。voices＝断られたときに言い換えた声の説明（{セリフの番号: 文}）。送り先とモデルは生成プロンプトの受け口の段と同じ。作品には書かない（書くのは呼ぶ側）。
    refused：動画生成モデルに断られた文（このときは審査の items の代わりにこれを直す理由にする）"""
    d = on_route(d, route_of(pj)) if d else of(pj)                     # 渡された中身も、作品のルートが通る段だけにして読む
    step, v2 = step_for(d, "prompt_fix"), step_for(d, "prompts")
    if not step or not v2:
        raise ValueError("このフレームワークにはプロンプトの点検の段か生成プロンプトの段がありません")
    prompt = fix_prompt_text(pj, d, n, items, refused)
    route, model = step_route(d, step)                                                   # 生成プロンプトの段と同じ送り先・モデル
    call = dict(step, route=route, model=model)
    text = _llm(pj, call, prompt)
    cut = P.get_cut(pj, n)
    body = parse_fix(text, cut.get("prompt_en") or "")
    out = work_dir(pj["slug"], cut.get("episode")) / "review"
    out.mkdir(parents=True, exist_ok=True)
    k = len((cut.get("video") or {}).get("versions") or [])
    (out / f"{step['id']}_b{n}_v{k}_prompt.md").write_text(prompt, encoding="utf-8")
    (out / f"{step['id']}_b{n}_v{k}.md").write_text(text, encoding="utf-8")
    return {"changed": body is not None and body != (cut.get("prompt_en") or "").strip(), "body": body, "answer": text,
            "voices": parse_fix_voices(text, cut) if refused else {}}


# --- 試しのサーバー（mock）の答え ---------------------------------------------------

MOCK_A = """1. 作品の芯：試しの話
2. 人物表：山田太郎（25 歳・会社員）／佐藤花子（24 歳・会社員）

| 話・題 | 原作の使う所 | つかみ：最初の5秒 | 山場 | 反転 | 引き | 主な舞台・人物 |
|---|---|---|---|---|---|---|
| **1　指輪を返す** | 第1章 | 指輪を突き返す | 別れ話 | 指輪は本物 | 驚く顔 | 公園・太郎・花子 |
| **2　電話の主** | 第2章 | 電話が鳴る | 再会 | 嘘がばれる | 呼び止める顔 | 公園・太郎・花子 |
"""


def _mock_beats(prompt):
    """送る文の中のビート表（入力の「【名前】」の区切りのうち、ビートの見出しのある最後の物）のビートの数"""
    n = [len(re.findall(r"^### ビート \d", sec, flags=re.M)) for sec in re.split(r"^【[^】\n]*】", prompt or "", flags=re.M)]
    return next((k for k in reversed(n) if k), 0)


def mock_answer(sid, prompt, output="?"):
    """形だけ本物と同じ答え（お金を使わない試し）。答えの形は段の受け口（output）で決まる。output を渡さない呼び方（FWF の試験）は今までの段の名前から受け口を決める"""
    out = LEGACY_OUTPUT.get(sid) if output == "?" else output
    if out == "novel":                                                 # 章ごとの段の 1 章（1 行目が題）
        return "指輪\n　太郎は花子に指輪を差し出した。花子は受け取らなかった。\n"
    if out == "episodes":
        if "【BGM の曲の指定" in (prompt or ""):
            from . import music as MU
            m = re.search(r"<roles>(.*?)</roles>", prompt.split("【BGM の曲の指定", 1)[1], re.S)   # 送る文の役目の一覧（FW の bgm.roles なら、その役目）
            keys = re.findall(r"^- ([a-z][a-z0-9_]*)：", m.group(1), re.M) if m else None
            return MOCK_A + "\n```json\n" + json.dumps({"bgm": MU._mock_specs(keys or None)}, ensure_ascii=False) + "\n```\n"
        return MOCK_A
    if out == "assets":
        return json.dumps({"characters": [{"id": "taro", "name_ja": "山田太郎", "name_en": "Taro Yamada", "role_ja": "主人公", "appearance_ja": "25歳の日本人の男", "description_en": "A Japanese man in his twenties.", "voice_en": "A calm low voice."},
                                          {"id": "hanako", "name_ja": "佐藤花子", "name_en": "Hanako Sato", "role_ja": "恋人", "appearance_ja": "24歳の日本人の女", "description_en": "A Japanese woman in her twenties.", "voice_en": "A clear voice.",
                                           "looks": [{"look": "coat", "name_ja": "佐藤花子（コート）", "appearance_ja": "紺のコート", "description_en": "She wears a navy coat."}]}],
                           "locations": [{"id": "park", "name_ja": "夜の公園", "role_ja": "別れの場所", "description_en": "A quiet city park at night."},
                                         {"id": "slope", "name_ja": "坂道", "role_ja": "帰り道", "description_en": "A residential slope at night."}],
                           "props": [{"id": "ring", "name_ja": "指輪", "role_ja": "話を動かす物", "description_en": "A silver ring with a diamond."}],
                           "scenes": [{"n": 1, "location": "park", "cast": ["taro", "hanako"], "props": ["ring"]}, {"n": 2, "location": "slope", "cast": ["hanako:coat"], "props": []}]}, ensure_ascii=False)
    if out == "beats":
        return ("## 1 公園｜夜\n### ビート 1｜6秒\n- カット1｜0-3秒｜胸から上・目の高さ・固定｜映る：山田太郎｜差し出す\n  山田太郎が指輪を差し出す。\n  山田太郎「受け取ってくれ。」\n"
                "- カット2｜3-6秒｜胸から上・目の高さ・固定｜映る：佐藤花子｜断る\n  佐藤花子「無理よ。」\n\n"
                "### ビート 2｜5秒\n- カット1｜0-5秒｜寄り・目の高さ・ゆっくり寄る｜映る：佐藤花子｜迷い\n  佐藤花子（心）「本当は嬉しいのに。」\n\n"
                "## 2 坂道｜夜\n字幕：その夜\n### ビート 3｜6秒\n- カット1｜0-3秒｜引き・目の高さ・固定｜映る：佐藤花子｜帰り道\n  ナレーション「花子は一人で坂を上った。」\n"
                "- カット2｜3-6秒｜大寄り・目の高さ・固定｜映る：佐藤花子｜最後の顔\n  佐藤花子が振り返る。\n\nビート3・合計17秒・セリフ30字\n")
    if out == "acting":
        arr = [{"id": m.group(1), "speech": "はい。", "to": "視聴者" if m.group(2) == NARRATOR else "山田太郎", "gaze": "見る", "voice_en": "Calm.", "face_en": "Brows relaxed.", "tempo": "平静", "en": "(test)"}
               for m in re.finditer(r"^\[(\d+-\d+)\] ([^「（]+)(?:（.）)?「(.*)」$", prompt, flags=re.M)]
        return json.dumps(arr, ensure_ascii=False)
    if out == "review":
        m = re.search(r"【審査の項目】[^\n]*\n((?:- .*\n)+)", prompt or "")   # FW が review.keys で決めた項目（本体が付けた一覧）
        keys = re.findall(r"^- ([^：\n]+)：", m.group(1), re.M) if m else list(REVIEW_KEYS)
        return json.dumps({k: {"found": False, "time": None, "note": ""} for k in keys}, ensure_ascii=False)
    if out == "prompt_fix":
        return "変えない：試しの答え"
    if out == "edit":
        beats = re.findall(r"^  ビート (\S+)（[^）]*?(・ト書きあり)?）$", prompt, flags=re.M)
        acted = next((b for b, a in beats if a), None)
        return json.dumps({"scenes": [{"n": 2, "transition": "dip", "card": "その夜"}],
                           "intros": [dict({"beat": acted, "name": "佐藤花子", "text": "太郎の恋人"}, **({"shot": 1} if "    カット 1（" in prompt else {}))] if acted else [],
                           "bgm": [{"from": beats[0][0], "role": "daily"}] + ([{"from": beats[-1][0], "role": "sad"}] if len(beats) > 1 else []) if beats else []}, ensure_ascii=False)
    if out == "prompts":
        if "【今回書き直すビート】" in (prompt or ""):                  # ビートを絞ったやり直し：頼まれたビートだけ、今の文からセリフの行を外して答える（カットの区切りは今のまま）
            rows = re.split(r"^(?=### ビート｜)", prompt.split("【今回書き直すビート】", 1)[1], flags=re.M)[1:]
            return "\n".join("### ビート｜5秒\n" + "\n".join(ln for ln in r.split("今の生成プロンプト：\n", 1)[-1].strip().splitlines() if not ln.startswith("Dialogue:")) + "\n" for r in rows)
        return "\n".join(f"### ビート {i}｜5秒\n[Shot 1 · 0-5s · medium close-up / eye level · test]\nOn screen: @taro, @hanako\nThe camera holds a static shot. From the first frame, @taro and @hanako stand still.\nSound: wind.\n" for i in range(1, _mock_beats(prompt) + 1))
    return f"（試しの答え：段 {sid}）\n"                                # 受け口の無い段（骨組み・意見・直しなど）


# --- 規格どおりかの点検と適合試験（固める前・PR の前） -----------------------------

def check(j, tpls):
    """フレームワーク（framework.json の中身と依頼文 {名前: 文}）が規格どおりか → 直す所の一覧（日本語。空なら規格どおり）。pack と framework-check が同じ点検を使う"""
    j = _legacy(j) or {}
    bad, steps = [], list(j.get("steps") or [])
    if int(j.get("spec") or 0) > SPEC:
        return [f"規格 {j.get('spec')} は、この Motto Studio（規格 {SPEC} まで）では読めません"]
    if not (j.get("name") or "").strip():
        bad.append("名前（name）がありません")
    engines = engines_of(j)
    bad += [f"動画生成モデル「{e}」は選べません（{'・'.join(ENGINES)} のどれか）" for e in engines if e not in ENGINES]
    if not steps:
        return bad + ["段（steps）がありません"]
    ids = [s.get("id") or "" for s in steps]
    if j.get("routes") is not None:                                    # ルートのある FW：ルートごとに、通る段だけで同じ点検をする（受け口の段は 1 つのルートに 1 つ）
        rbad = _route_issues(j, ids)
        if rbad:
            return bad + rbad
        per = {r: check(on_route(j, r), tpls) for r in j["routes"]}
        common = [x for x in per[MAIN_ROUTE] if all(x in v for v in per.values())]
        return common + [f"ルート {r}：{x}" for r, v in per.items() for x in v if x not in common]
    name = lambda s: f"段 {s.get('id')}（{s.get('name') or '名前なし'}）"
    bad += [f"段の id「{x}」は英数字と _ だけにしてください" for x in ids if not ID_RE.fullmatch(x)]
    bad += [f"段の id「{x}」が重なっています" for x in sorted({x for x in ids if ids.count(x) > 1})]
    order = [("series", "episode", "version").index(_scope(s)) if _scope(s) in ("series", "episode", "version") else None for s in steps]
    if None not in order and order != sorted(order):
        bad.append("段の並びは、作品に 1 回の段（series）→ 話ごとの段 → 版ごとの段（version）の順にしてください")
    pos = {}                                                           # 受け口 → 段の位置
    for i, s in enumerate(steps):
        if not (s.get("name") or "").strip():
            bad.append(f"段 {s.get('id')} に名前がありません")
        if _scope(s) not in ("series", "episode", "version"):
            bad.append(f"{name(s)}の scope「{s.get('scope')}」は series・version か、書かない（話ごと）のどれかです")
        out = s.get("output")
        if out and out not in SOCKETS:
            bad.append(f"{name(s)}の受け口「{out}」はありません（{'・'.join(SOCKETS)} のどれか）")
        elif out:
            if out in pos:
                bad.append(f"受け口「{SOCKETS[out]['name']}」（{out}）に入れる段が 2 つあります：{steps[pos[out]].get('id')}・{s.get('id')}")
            pos.setdefault(out, i)
            if _scope(s) != SOCKETS[out]["scope"]:
                want = {"series": "作品に 1 回（scope: series）", "episode": "話ごと（scope を書かない）", "version": "版ごと（scope: version）"}[SOCKETS[out]["scope"]]
                bad.append(f"{name(s)}：受け口「{SOCKETS[out]['name']}」の段は{want}にしてください")
        elif _scope(s) == "version":
            bad.append(f"{name(s)}：版ごとの段は、審査（review）かプロンプトの点検（prompt_fix）の受け口だけです")
        for e in s.get("variants") or []:
            if e not in engines:
                bad.append(f"{name(s)}の {e} 用の依頼文は、使える動画生成モデル（engines）に {e} を入れてから")
        bad += [f"{name(s)}：{x}" for x in _model_issues(s)]
        for inp in s.get("inputs") or []:                              # 入力は本体の材料か、自分より前の段だけ
            src = inp.get("from")
            if _scope(s) == "version":
                bad.append(f"{name(s)}：版ごとの段の材料は本体が付けます（inputs は書かない）")
                break
            if not (inp.get("label") or "").strip():
                bad.append(f"{name(s)}の入力「{src}」に見出し（label）がありません")
            if src == "novel_ep":
                if _scope(s) != "episode" or not any(x.get("output") == "episodes" for x in steps[:i]):
                    bad.append(f"{name(s)}の入力「この話で使う章」（novel_ep）は、話の並びの受け口（episodes）の段より後の、話ごとの段でだけ使えます")
            elif src not in INPUT_FROM and src not in ids[:i]:
                bad.append(f"{name(s)}の入力「{inp.get('label') or src}」は、前にある段の id か {'・'.join(INPUT_FROM)} のどれかにしてください")
    for out, sk in SOCKETS.items():
        if sk["required"] and out not in pos:
            bad.append(f"必須の受け口「{sk['name']}」（{out}）に入れる段がありません")
        if out in pos:
            bad += [f"受け口「{sk['name']}」（{out}）の段には、前に受け口「{SOCKETS[n]['name']}」（{n}）の段が要ります" for n in sk["needs"] if n not in pos or pos[n] > pos[out]]
            bad += [f"受け口「{SOCKETS[a]['name']}」（{a}）の段は、受け口「{sk['name']}」（{out}）の段より前に並べてください" for a in sk["after"] if a in pos and pos[a] > pos[out]]
    bad += _edit_setting_issues(j)
    for s in steps:                                                    # 直しの依頼文（fix）は素材の受け口の段だけ、BGM の曲の指定（bgm）は話の並びの受け口の段だけ
        if s.get("fix") and s.get("output") != "assets":
            bad.append(f"{name(s)}：直しの依頼文（fix）は、人物・舞台・小道具の表の受け口（assets）の段だけが持てます")
        if s.get("bgm") and s.get("output") != "episodes":
            bad.append(f"{name(s)}：BGM の曲の指定（bgm）は、話の並びの受け口（episodes）の段だけが書けます")
    sty = j.get("styles")
    if sty is not None:
        from . import presets
        keys = [x["key"] for x in presets.ART_STYLES]
        if not isinstance(sty, list) or not sty or any(x not in keys for x in sty):
            bad.append("選べる画風（styles）は画風のキーの一覧にしてください（" + "・".join(keys) + " から）")
    vo = j.get("voice")
    if vo is not None and (not isinstance(vo, dict) or set(vo) - {"samples"} or not isinstance(vo.get("samples", False), bool)):
        bad.append("声の設定（voice）は {\"samples\": true か false} の形にしてください")
    im = j.get("image")
    if im is not None and (not isinstance(im, dict) or ("model" in im and im.get("model") not in image_models())):   # model は書かなくてもよい（style_text・style_card だけの image）
        bad.append("画像のモデル（image）は {\"model\": \"…\"} の形で、" + "・".join(image_models()) + " のどれかにしてください")
    elif isinstance(im, dict):
        bad += [f"画像の設定（image）の「{k}」はありません（model・style_text・style_card のどれか）" for k in im if k not in ("model", "style_text", "style_card")]
        bad += [f"画像の設定（image.{k}）は true か false にしてください" for k in ("style_text", "style_card") if k in im and not isinstance(im[k], bool)]
    ch = j.get("chat")
    if ch is not None:
        if not isinstance(ch, dict):
            bad.append("会話の設定（chat）は {\"model\": {…}} の形にしてください")
        else:
            bad += [f"会話の設定（chat）：{x}" for x in _model_issues({"route": "assist.chat", "model": ch.get("model")})]
            bad += [f"会話の設定（chat）の「{k}」はありません（model・base のどれか）" for k in ch if k not in ("model", "base")]
            if "base" in ch and ch["base"] not in CHAT_BASES:
                bad.append(f"会話の指示書の土台（chat.base）は {'・'.join(CHAT_BASES)} のどれかにしてください")
            if not ((tpls or {}).get("chat") or "").strip():
                bad.append("会話の指示書 chat.md がありません（空です）")
    bad += _limit_issues(j) + _render_issues(j) + _review_issues(j) + _bgm_issues(j)
    npart = set(novel_part({"steps": steps}))                         # 原作の段（構想から作る作品だけが流す）
    for s in steps:
        if s.get("pick") and (s.get("output") or _scope(s) != "series" or s.get("id") not in npart):
            bad.append(f"{name(s)}：くじ（pick）は、原作の段の、受け口の無い段だけが使えます")
        if s.get("each") is not None and (s.get("each") != "chapter" or s.get("output") != "novel"):
            bad.append(f"{name(s)}：章ごと（each: \"chapter\"）は、原作の受け口（novel）の段だけが使えます")
        if any(inp.get("from") == "concept" for inp in s.get("inputs") or []) and s.get("id") not in npart:
            bad.append(f"{name(s)}の入力「構想の文」（concept）は、原作の段（原作の受け口 novel の段とそれより前の、作品に 1 回の段）でだけ使えます")
    beats_at = pos.get("beats")
    for i, s in enumerate(steps):
        for t in [s.get("id")] + [f"{s.get('id')}.{e}" for e in s.get("variants") or []] + ([f"{s.get('id')}.fix"] if s.get("fix") else []):
            text = (tpls or {}).get(t)
            if text is None or not text.strip():
                bad.append(f"依頼文 {t}.md がありません（空です）")
                continue
            for w in sorted(set(re.findall(r"\{([A-Z][A-Z0-9_]*)\}", text))):
                if w not in PLACEHOLDERS:
                    bad.append(f"依頼文 {t}.md の {{{w}}} は使えません（使えるのは {'・'.join('{' + x + '}' for x in PLACEHOLDERS)}）")
                elif w == "IDS" and (beats_at is None or i <= beats_at):
                    bad.append(f"依頼文 {t}.md の " + "{IDS} は、ビート表の受け口（beats）の段より後の段でだけ使えます")
                elif w == "TOTAL" and s.get("id") not in npart:
                    bad.append(f"依頼文 {t}.md の " + "{TOTAL}（全部の話数）は、原作の段でだけ使えます")
                elif w == "K" and s.get("each") != "chapter":
                    bad.append(f"依頼文 {t}.md の " + "{K}（章の番号）は、章ごとの段（each: \"chapter\"）でだけ使えます")
    return bad


def _route_issues(j, ids):
    """framework.json の routes（ルート）の形の点検"""
    rs = j.get("routes")
    if not isinstance(rs, dict) or MAIN_ROUTE not in rs:
        return ['ルート（routes）は {"main": {"steps": ["段の id", …]}, "名前": {…}} の形にしてください（main＝いつものルートは必ず書く）']
    bad = []
    for r, v in rs.items():
        if not ID_RE.fullmatch(r):
            bad.append(f"ルートの名前「{r}」は英数字と _ だけにしてください")
        if not isinstance(v, dict) or any(k not in ROUTE_KEYS for k in v) or not isinstance(v.get("steps"), list) or not v["steps"]:
            bad.append(f"ルート {r} は {{\"steps\": [\"段の id\", …]}} の形にしてください（書けるのは {'・'.join(ROUTE_KEYS)}）")
            continue
        bad += [f"ルート {r} の段「{x}」はありません" for x in v["steps"] if x not in ids]
        use = v.get("use")
        if use is not None and (not isinstance(use, dict) or any(a not in ids or b not in v["steps"] for a, b in use.items())):
            bad.append(f"ルート {r} の代わりの段（use）は {{\"もとの段の id\": \"このルートが通る段の id\"}} の形にしてください")
    bad += [f"段 {x} は、どのルートも通りません" for x in ids if not any(isinstance(v, dict) and x in (v.get("steps") or []) for v in rs.values())]
    return bad


def _isnum(v, lo, hi, integer=False):
    """v が lo〜hi の数か（true・false は数にしない）"""
    return not isinstance(v, bool) and isinstance(v, int if integer else (int, float)) and lo <= v <= hi


def _limit_issues(j):
    """framework.json の limits（本体の固定値を FW が決める欄）の形の点検（日本語の一覧）"""
    lm = j.get("limits")
    if lm is None:
        return []
    if not isinstance(lm, dict):
        return ["本体の値（limits）は {\"beat_seconds\": …} の形にしてください"]
    bad = [f"本体の値（limits）の「{k}」はありません（{'・'.join(LIMIT_KEYS)} のどれか）" for k in lm if k not in LIMIT_KEYS]
    bs = lm.get("beat_seconds")
    if bs is not None:
        if not isinstance(bs, dict) or not bs:
            bad.append("ビートの秒（limits.beat_seconds）は {\"h3\": [最短, 最長], …} の形にしてください")
        else:
            for e, v in bs.items():
                if e not in ENGINES:
                    bad.append(f"ビートの秒（limits.beat_seconds）の動画生成モデル「{e}」は選べません（{'・'.join(ENGINES)} のどれか）")
                elif not (isinstance(v, list) and len(v) == 2 and all(_isnum(x, 1, 60) for x in v) and v[0] <= v[1]):
                    bad.append(f"ビートの秒（limits.beat_seconds.{e}）は [最短, 最長] の 1〜60 の数（最短 ≦ 最長）にしてください")
    if "episode_seconds" in lm and not _isnum(lm["episode_seconds"], 10, 3600):
        bad.append("1 話の目安の秒（limits.episode_seconds）は 10〜3600 の数にしてください")
    lb = lm.get("line_band")
    if lb is not None and not (isinstance(lb, list) and len(lb) == 2 and all(_isnum(x, 0.1, 3) for x in lb) and lb[0] <= lb[1]):
        bad.append("行の秒の合計の帯（limits.line_band）は [下, 上] の倍率（0.1〜3・下 ≦ 上）にしてください")
    sp = lm.get("speech")
    if sp is not None:
        if not isinstance(sp, dict) or not sp or any(k not in ("rate", "pad") for k in sp):
            bad.append("話す速さ（limits.speech）は {\"rate\": 1 秒の字数, \"pad\": ゆとりの秒} の形にしてください")
        else:
            if "rate" in sp and not _isnum(sp["rate"], 1, 30):
                bad.append("話す速さ（limits.speech.rate）は 1〜30 の数（1 秒の字数）にしてください")
            if "pad" in sp and not _isnum(sp["pad"], 0, 5):
                bad.append("セリフのゆとり（limits.speech.pad）は 0〜5 の数（秒）にしてください")
    for k, ja in (("cut_len", "セリフの無いカットの秒"), ("cut_add", "セリフのカットに足す間")):
        v = lm.get(k)
        if v is not None and (not isinstance(v, dict) or not v or any(x not in CUT_LEN or not _isnum(y, 0, 30) for x, y in v.items())):
            bad.append(f"{ja}（limits.{k}）は {{{'・'.join(CUT_LEN)} のどれか: 0〜30 の秒}} の形にしてください")
    if "act_sec" in lm and not _isnum(lm["act_sec"], 0, 5):
        bad.append("limits.act_sec は 0〜5 の数")
    if "cut_max" in lm and not _isnum(lm["cut_max"], 0.5, 60):
        bad.append("セリフの無いカットの最長（limits.cut_max）は 0.5〜60 の数（秒）にしてください")
    sm = lm.get("size_min")
    if sm is not None and (not isinstance(sm, dict) or not sm or any(not str(x).strip() or not _isnum(y, 0, 30) for x, y in sm.items())):
        bad.append("大きさごとの最低の秒（limits.size_min）は {\"大きさの語\": 0〜30 の秒, …} の形にしてください")
    if "max_speakers" in lm and not _isnum(lm["max_speakers"], 1, 10, integer=True):
        bad.append("1 ビートの話者の上限（limits.max_speakers）は 1〜10 の整数にしてください")
    if "redo_max" in lm and not _isnum(lm["redo_max"], 0, 5, integer=True):
        bad.append("やり直しの回数（limits.redo_max）は 0〜5 の整数にしてください")
    if "retry_max" in lm and not _isnum(lm["retry_max"], 0, 5, integer=True):
        bad.append("自動の作り直しの上限（limits.retry_max）は 0〜5 の整数にしてください")
    return bad


def _render_issues(j):
    """framework.json の render（送る文に本体が足す物を切る欄）の形の点検"""
    r = j.get("render")
    if r is None:
        return []
    if not isinstance(r, dict):
        return ["送る文の設定（render）は {\"house_rules\": false, …} の形にしてください"]
    bad = [f"送る文の設定（render）の「{k}」はありません（{'・'.join(RENDER_DEFAULT)} のどれか）" for k in r if k not in RENDER_DEFAULT]
    bad += [f"送る文の設定（render.{k}）は true か false にしてください" for k in r if k in RENDER_DEFAULT and k != "dialogue" and not isinstance(r[k], bool)]
    if "dialogue" in r and r["dialogue"] not in DIALOGUE_MODES:
        bad.append(f"セリフの送り方（render.dialogue）は {'・'.join(DIALOGUE_MODES)} のどれかにしてください")
    return bad


def _review_issues(j):
    """framework.json の review（審査の項目）の形の点検"""
    rv = j.get("review")
    if rv is None:
        return []
    if not isinstance(rv, dict) or any(k not in ("keys", "human") for k in rv):
        return ["審査の設定（review）は {\"keys\": {…}, \"human\": true} の形にしてください"]
    if "human" in rv and not isinstance(rv["human"], bool):
        return ["人の審査（review.human）は true か false にしてください"]
    ks = rv.get("keys")
    if ks is None and "human" in rv:
        return []
    if not isinstance(ks, dict) or not ks:
        return ["審査の項目（review.keys）は {\"キー\": {\"name\": \"名前\", \"action\": \"retry\"}, …} の形にしてください"]
    bad = []
    for k, v in ks.items():
        if not ID_RE.fullmatch(k):
            bad.append(f"審査の項目のキー「{k}」は英数字と _ だけにしてください")
        if not isinstance(v, dict) or not str(v.get("name") or "").strip() or any(x not in ("name", "action") for x in v):
            bad.append(f"審査の項目（review.keys.{k}）は {{\"name\": \"名前\", \"action\": \"…\"}} の形にしてください")
        elif v.get("action", "retry") not in REVIEW_ACTIONS:
            bad.append(f"審査の項目（review.keys.{k}）の action は {'・'.join(REVIEW_ACTIONS)} のどれかにしてください")
    return bad


def _bgm_issues(j):
    """framework.json の bgm（曲の役目の一覧）の形の点検"""
    from . import music as MU
    b = j.get("bgm")
    if b is None:
        return []
    if not isinstance(b, dict) or any(k != "roles" for k in b):
        return ["BGM の設定（bgm）は {\"roles\": {…}} の形にしてください"]
    r = b.get("roles")
    if not isinstance(r, dict) or not 1 <= len(r) <= 32:
        return ["BGM の役目（bgm.roles）は {\"役目のキー\": \"日本語の名前\", …}（1〜32 個）の形にしてください"]
    return [f"BGM の役目（bgm.roles）の「{k}」は英小文字・数字・_ で始まりが英字、名前のある物にしてください（{MU.NONE} は使えません）"
            for k, v in r.items() if not re.fullmatch(r"[a-z][a-z0-9_]*", k) or k == MU.NONE or not isinstance(v, str) or not v.strip()]


def _model_issues(step):
    """段の割り当て（route）とモデル（model）のうち、本体に無い物（日本語の一覧）。無い物を書いた版は、選べてから最初の段で止まるので固めない（足そうとした時点で弾く）。
    新しい送り先・モデルを使えるようにするのは本体の仕事（motto_studio/llm の PROVIDERS・PRICES）"""
    from . import llm as L
    out = []
    if (step.get("route") or "assist.script") not in L.TASKS:
        out.append(f"割り当て「{step.get('route')}」は Motto Studio にありません（assist.script・judge・assist.review など、管理画面の ② の行）")
    m = step.get("model")
    if not m:
        return out
    prov, model = m.get("provider") or "", m.get("model") or ""
    if prov not in L.PROVIDERS:
        return out + [f"言語モデルの送り先「{prov}」は Motto Studio にありません（{'・'.join(L.PROVIDERS)} のどれか）"]
    if not model.strip():
        out.append("言語モデルの名前が空です")                            # 名前は送り先（APIRouter など）が決めるので、表に無い名前でも通す
    if m.get("effort") not in (None, *L.EFFORTS):
        out.append(f"考える量「{m.get('effort')}」は選べません（{'・'.join(e for e in L.EFFORTS if e)} のどれか）")
    return out


def unready(d):
    """このサーバーで今は流せない段の理由（日本語の一覧。空なら流せる）：鍵の要る送り先（anthropic・openai）の段で、その送り先のアカウントがこのサーバーに無い・止めてある。
    段には送り先の名前だけを書き、どのアカウントかはサーバーが決める（llm.account_for。流すときと同じ決まり）。サーバーごとに違うので固めるときには分からない。作品を作るときに確かめる（server._create_project）"""
    from . import llm as L
    out = []
    for s in (d or {}).get("steps") or []:
        route, m = step_route(d, s)
        m = m or {}
        prov = m.get("provider") or ""
        if not (L.PROVIDERS.get(prov) or {}).get("needs_key"):
            continue
        aid = L.account_for(prov, route, m.get("account"))
        a = L.get_account(aid) if aid else None
        label = L.PROVIDERS[prov]["label"]["ja"]
        if not a:
            out.append(f"段「{s.get('name') or s.get('id')}」の送り先 {label} のアカウントが、このサーバーにありません")
        elif not a.get("enabled") or not a.get("has_key"):
            out.append(f"段「{s.get('name') or s.get('id')}」の送り先 {label} のアカウント「{a.get('name')}」は止めてあるか、キーがありません")
    return out


DRY_NOVEL = "試しの原作\n\n第一章　指輪\n　太郎は花子に指輪を差し出した。花子は受け取らなかった。\n\n第二章　電話\n　その夜、花子の電話が鳴った。\n"


def dry_run(j, tpls, engine="h3"):
    """適合試験：保存しない試しの作品に、試しの答えを全部の段に流す（お金を使わない）→ {episodes, assets, scenes, beats, prompts, review, prompt_fix, edit}。
    取り込めない所があれば、その理由を投げる。答えの形は受け口どおりの決まった物なので、確かめるのは段の並び・入力・受け口のつなぎ（依頼文の出来は見ない）"""
    res = None
    for r in route_names(j) or [""]:                                   # ルートのある FW は、どのルートも流す（結果はいつものルートの物）
        try:
            one = _dry(j, tpls, engine, r)[0]
        except ValueError as ex:
            raise ValueError(f"ルート {r}：{ex}" if r else str(ex))
        res = one if res is None or r == MAIN_ROUTE else res
    if route_names(j):
        res["routes"] = route_names(j)
    return res


def _dry(j, tpls, engine="h3", route=""):
    """dry_run の中身 → (結果, 試しの作品, その話)。試験が試しの作品の中身を見るのに使う。route＝流すルート（書かなければいつものルート）"""
    j = on_route(j, route)
    d = dict(_legacy(j), templates=tpls, engines=engines_of(j))
    pj, outs, ep = test_project("fw_dry", engine=engine), {}, None
    pj["_fw_draft"] = j                                                # 試しの作品は作業用の framework.json の値（limits・render・review・bgm など）で流す（保存しない）
    pj["settings"]["target_seconds"] = limit(pj, "episode_seconds", P.ORIGINAL_EP_SECONDS)   # 作品を作るときと同じ 1 話の目安の秒
    pj["settings"]["length_free"] = True                               # 試しの答えは短い（1 話の長さの関門は見ない）
    npart = set(novel_part(d))
    if npart:                                                          # 原作の段のある版：構想から作る作品として、原作の段も流す（試しの構想・全 2 話）
        pj["concept_ja"] = "試しの構想：指輪を返す女と、返された男の話"
        pj["settings"].update(from_concept=True, concept_episodes=2)
    for st in d["steps"]:
        if _scope(st) == "version":
            continue
        if st["id"] in npart:                                          # 原作の段：送る文を組んで試しの答えを受けるだけ（原作の欄には書かない。この先の段は試しの原作 DRY_NOVEL を読む）
            try:
                if st.get("each") == "chapter":
                    ans = [chapter_text(k, mock_answer(st["id"], build_prompt(pj, d, st, None, outputs=outs, novel_text=DRY_NOVEL, chapter=k, prev_chapter="")[0], output=st.get("output"))) for k in (1, 2)]
                    text = "\n".join(ans)
                    if len(novel_chapters(text)) != 2:
                        raise ValueError("章の見出しが読めません")
                else:
                    text = mock_answer(st["id"], build_prompt(pj, d, st, None, outputs=outs, novel_text=DRY_NOVEL)[0], output=st.get("output"))
                    text = pick_one(text)[0] if st.get("pick") else text
                outs[st["id"]] = text
            except Exception as ex:
                raise ValueError(f"段 {st['id']}（{st.get('name')}）で止まりました：{ex}")
            continue
        if _scope(st) == "episode":
            ep = next(e for e in pj["episodes"] if e["n"] == 1)
        this = ep if _scope(st) == "episode" else None
        try:
            prompt, _ = build_prompt(pj, d, st, this, outputs=outs, novel_text=DRY_NOVEL)
            text = finish_answer(pj, st["id"], this, mock_answer(st["id"], prompt, output=st.get("output")), d)
            outs[st["id"]] = text
            apply_step(pj, st["id"], this and this["id"], text, d)
            if st.get("bgm") and st.get("output") == "episodes":       # BGM の曲の指定が読めて、16 曲そろうか
                from . import music as MU
                MU.clean_specs(bgm_specs_of(text) or {}, bgm_roles(pj))
        except Exception as ex:
            raise ValueError(f"段 {st['id']}（{st.get('name')}）で止まりました：{ex}")
    cuts = [c for c in pj.get("cuts") or [] if ep and c.get("episode") == ep["id"]]
    if not cuts or not all(c.get("prompt_en") for c in cuts):
        raise ValueError("ビートに生成プロンプトが入りませんでした")
    res = {"episodes": len(pj["episodes"]), "assets": sum(len(pj["assets"].get(k) or []) for k in P.ASSET_KINDS), "scenes": len(ep.get("scenes") or []),
           "beats": len(cuts), "prompts": len(cuts), "review": False, "prompt_fix": False, "edit": False}
    if step_for(d, "edit"):                                            # 編集表が本体の道具に入ったか（遷移・紹介・BGM のどれか）
        if not (any(sc.get("edit") for sc in ep.get("scenes") or []) or (pj.get("short_bgm") or {}).get(ep["id"])):
            raise ValueError("編集表が作品に入りませんでした")
        res["edit"] = True
    if step_for(d, "review"):
        review_decision(parse_review(mock_answer("", review_prompt(pj, d, cuts[0]["n"], {"text": "（試しの材料）"}), output="review"), d), None, d)
        res["review"] = True
    if step_for(d, "prompt_fix"):
        rk = retry_keys(d)
        pick = "duplicate" if "duplicate" in rk else (rk[0] if rk else None)
        items = {k: {"found": k == pick, "time": 1.0, "note": ""} for k in review_keys(d)}
        parse_fix(mock_answer("", fix_prompt_text(pj, d, cuts[0]["n"], items), output="prompt_fix"), cuts[0].get("prompt_en") or "")
        res["prompt_fix"] = True
    res["bgm"] = any(st.get("bgm") for st in d["steps"])
    res["asset_fix"] = asset_fix_text(pj, d, "（試しの材料）") is not None
    res["chat"] = bool(d.get("chat"))
    return res, pj, ep


def conformance(name):
    """フレームワーク（作業用の名前か、固めた版の id）が規格どおりか → {where, title, steps, problems, runs: {モデル: 適合試験の結果か {error}}}。コマンド framework-check の中身"""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name or ""):
        raise ValueError("名前は英数字・.・-・_ で")
    src = DRAFTS / name if (DRAFTS / name / "framework.json").exists() else (_dir(_meta(name)[0] or name) or ROOT / name)
    if not (src / "framework.json").exists():
        raise ValueError(f"フレームワーク「{name}」がありません（作業用 {DRAFTS / name} にも、固めた版 {ROOT / name} にも）")
    j, tpls = _read_dir(src)
    when = {"series": "作品に 1 回", "episode": "話ごと", "version": "版ごと"}
    out = {"where": str(src), "title": _title(j) if j.get("version") else (j.get("name") or name) + "（作業用）", "problems": check(j, tpls), "runs": {},
           "steps": [{"id": s.get("id"), "name": s.get("name") or "", "when": when.get(_scope(s), _scope(s)),
                      "socket": SOCKETS[s["output"]]["name"] if s.get("output") in SOCKETS else (s.get("output") or "")} for s in j.get("steps") or []]}
    if not out["problems"]:
        for eng in engines_of(j):
            try:
                out["runs"][eng] = dry_run(j, tpls, eng)
            except Exception as ex:
                out["runs"][eng] = {"error": str(ex)}
    return out
