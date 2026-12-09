"""AI アシスタント：作品の設定・登場人物・脚本を、AI との会話で書いてもらう。

- 送り先は llm（OpenAI 互換／Anthropic 互換の API。既定は APIRouter）。道具を使う会話は llm/agent.py が回す
- 会話は projects/<slug>/assist/chat.jsonl に保存する（サーバーを再起動しても続きから話せる）
- MODE = "real"（API を呼ぶ）| "mock"（キー不要の疑似応答。画面の動作確認用）
"""
import json
import sys
import re
import os
import subprocess
import threading
import time
from pathlib import Path

from . import project as P
from . import presets
from . import config as C

MODE = "real"
PROMPT_FILE = P.ROOT / "templates" / "assist_prompt.md"
MAX_TURNS = 120                      # 1 回の送信で AI がツールを使える回数の上限（暴走防止）。60 では脚本＋全ビートのプロンプトの途中で切れた（error_max_turns）ので倍に
MAX_CONTINUES = 3                    # 上限で切れたとき、自動で「続けて」を送る回数
# モデル・考える量は v2 から設定表（motto_studio/config.py）で決める（管理者が画面から変えられる。環境変数 MOTTO_*_MODEL も今までどおり効く）。
# 既定の考え方：会話＝中くらいのモデル、脚本段階・制作の準備と仕上げの生成プロンプト＝上位のモデル、確認・直し＝中くらいのモデル（トークン節約）。
_CFG_NAMES = {"FIXED_MODEL": "ai.assist.model", "FIXED_EFFORT": "ai.assist.effort", "SCRIPT_MODEL": "ai.script.model",
              "SCRIPT_EFFORT": "ai.script.effort", "PREP_EFFORT": "ai.prep.effort", "PROMPT_MODEL": "ai.prompt.model",
              "REVIEW_MODEL": "ai.review.model"}


def cfg(name):
    """FIXED_MODEL などの今の値（設定表から読む）"""
    return C.get(_CFG_NAMES[name])


def model_choices():
    return [{"key": cfg("FIXED_MODEL"), "ja": f"{cfg('FIXED_MODEL')}（固定）"}]      # 画面の表示用（選択肢は 1 つだけ）


def effort_choices():
    return [{"key": cfg("FIXED_EFFORT"), "ja": f"{cfg('FIXED_EFFORT')}（固定）"}]


def __getattr__(name):
    """A.FIXED_MODEL・A.PROMPT_MODEL・A.MODEL_CHOICES など昔からの名前で外から読まれたときも、設定表の今の値を返す"""
    if name in _CFG_NAMES:
        return cfg(name)
    if name == "MODEL_CHOICES":
        return model_choices()
    if name == "EFFORT_CHOICES":
        return effort_choices()
    raise AttributeError(name)


_runs = {}                           # slug → Run（動作中・直近の実行）
_lock = threading.Lock()


def set_mode(mode):
    global MODE
    if mode not in ("real", "mock"):
        raise ValueError(mode)
    MODE = mode


# ----------------------------------------------------------------------
# 保存場所
# ----------------------------------------------------------------------

def _dir(slug, create=False):
    d = P.PROJECTS_DIR / slug / "assist"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def _chat_path(slug):
    return _dir(slug) / "chat.jsonl"


def _session_path(slug):
    return _dir(slug) / "session.json"


def load_session(slug):
    p = _session_path(slug)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
    return None


def save_session(slug, session_id):
    _dir(slug, create=True)
    _session_path(slug).write_text(json.dumps({"session_id": session_id, "created_at": P.now_iso()}, ensure_ascii=False, indent=2), encoding="utf-8")


def messages(slug):
    """保存済みの会話（古い順）"""
    p = _chat_path(slug)
    out = []
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return out


def _append(slug, role, text, label=None):
    msg = {"seq": _next_seq(slug), "role": role, "text": text, "at": P.now_iso()}
    if label:                                                      # 画面に出す短い名前（ボタンが送る長い依頼文は折りたたむ）
        msg["label"] = label
    _dir(slug, create=True)
    with open(_chat_path(slug), "a", encoding="utf-8") as f:
        f.write(json.dumps(msg, ensure_ascii=False) + "\n")
    return msg


def note(slug, text):
    """サーバーからの知らせを会話に書き足す（アシストの返事と同じ見た目。AI には送らない）。
    一括生成が止まった理由がお知らせにしか出ず、直前のアシストの「動画づくりがそのまま進みます」のまま止まって見えたため）"""
    return _append(slug, "assistant", text)


_seq = {}


def _next_seq(slug):
    if slug not in _seq:
        ms = messages(slug)
        _seq[slug] = max([m.get("seq", 0) for m in ms] + [0])
    _seq[slug] += 1
    return _seq[slug]


# ----------------------------------------------------------------------
# AI の送り先の状態
# ----------------------------------------------------------------------

def auth_status(force=False):
    """アシストが使える AI のアカウントがあるか。mock では常に OK"""
    if MODE == "mock":
        return {"installed": True, "logged_in": True, "mode": "mock"}
    try:
        from . import llm as _L
        prov = _L.route("assist.chat")["provider"]
        ok = bool(_L.account_for(prov))
    except Exception as e:
        return {"installed": True, "logged_in": False, "mode": "real", "via": "api", "error": f"{type(e).__name__}: {e}"}
    return {"installed": True, "logged_in": ok, "mode": "real", "via": "api"}


def _env():
    """子プロセスの環境変数。AI のコマンドラインツールの中から起動された場合の「入れ子」判定用の変数は外す"""
    env = {k: v for k, v in os.environ.items() if not (k == "CLAUDECODE" or k.startswith("CLAUDE_CODE_") or k == "CLAUDE_PID")}
    for k in [k for k in env if SECRET_ENV_RE.search(k)]:           # API キーなどは渡さない（アシストのコマンドは使わない）
        env.pop(k)
    return env


def library_text(slug, limit=40):
    """過去の作品の人物一覧（外観の使い回し用）。新しい作品順、この作品と uitest_* は除く"""
    rows = []
    try:
        projects = [pr for pr in P.list_projects() if not pr.get("error") and pr["slug"] != slug and not pr["slug"].startswith("uitest_") and not pr.get("deleted")]
    except Exception:
        return "（過去の作品はありません）"
    projects.sort(key=lambda pr: pr.get("updated_at") or "", reverse=True)
    for pr in projects:
        try:
            pj = P.load(pr["slug"])
        except Exception:
            continue
        for a in pj["assets"].get("characters", []):
            if not a.get("images"):
                continue                                                  # 画像の無い人物は使い回せない
            app = " / ".join(x.strip() for x in (a.get("appearance_ja") or "").splitlines() if x.strip())[:120]
            desc = (a.get("description_en") or "")[:100]
            looks = "、".join(lk.get("name_ja") or lk.get("look", "") for lk in (a.get("looks") or []))
            rows.append(f"- `{pr['slug']}` / `{a['id']}` {a.get('name_ja', a['id'])}（作品「{pr.get('title_ja', '')}」）：{app or desc}" + (f"｜別の外見：{looks}" if looks else ""))
            if len(rows) >= limit:
                break
        if len(rows) >= limit:
            break
    return "\n".join(rows) if rows else "（画像のある過去の人物はまだありません）"


FILM_FILE = P.ROOT / "templates" / "assist_prompt_film.md"                         # Film Studio の作品だけ
LONGFORM_FILE = P.ROOT / "templates" / "assist_prompt_longform.md"                 # 長編の作品だけ
SEEDANCE_WRITE_FILE = P.ROOT / "templates" / "assist_prompt_seedance_write.md"       # 動画モデルを指定したビートがある作品だけ（ビートごとに書き方を合わせる）
SHOT_FILE = P.ROOT / "templates" / "assist_prompt_shot.md"                         # Shot の作品（共通の流れ。1 話単位の報告・続きもの）
SHOT2_SCRIPT_FILE = P.ROOT / "templates" / "assist_prompt_shot2_script.md"        # 新しい流れ（settings.flow=2）の脚本段階の核の指示書
SHOT2_PROD_FILE = P.ROOT / "templates" / "assist_prompt_shot2_production.md"      # 新しい流れの制作段階（制作の準備・仕上げ）の核の指示書
SHOT_CORE_FILE = P.ROOT / "templates" / "assist_prompt_shot_core.md"             # Shot の核の指示書（ルールパック：決まりはサーバーが選んで {rulepack} に入れる。スキルは読まない）
CAMERA_LAB_FILE = P.ROOT / "templates" / "assist_prompt_camera_lab.md"             # 映画の技法の辞典（全作品の既定。settings.camera_lab=False の作品だけ足さない）
SEEDANCE_PROPOSE_FILE = P.ROOT / "templates" / "assist_prompt_seedance_propose.md"   # 管理者が頼んだときだけ（動画モデルの使い分けの提案は管理者だけ）
REVIEW_PROMPT_FILE = P.ROOT / "templates" / "assist_prompt_review.md"               # 版の確認用の短い会話だけの指示書
REVIEW_SKILL_FILE = P.ROOT / "templates" / "skills" / "review" / "SKILL.md"


def _image_note(slug):
    """いま画像を自動で作れるか（設定の画像モデル名で「〜で作ります」と言わないように）"""
    try:
        from . import images as _IM
        ig = _IM.gen_state(P.load(slug))
        return "\n\n## いまの画像の自動生成（この作品の設定より、ここが正しい）\n" + (
            f"使える（{ig['engine_ja']} で作る。`settings.image_model` のモデル名は使われていないので言わない）。画像はユーザーが画面のボタンで作る。" if ig["ok"] else
            f"**止まっている**：{ig['why']}。画像を作るよう勧めない・「〜で生成します」と言わない（`settings.image_model` は使われていない）。"
            "画像が要るときは、手持ちの画像を札や素材に「ローカルアップロード」で入れるよう案内する。動画の生成はこれと別で使える。")
    except Exception:
        return ""


def system_prompt_shot(slug, stage):
    """Shot の指示書（ルールパック）：核の指示書＋サーバーが選んだ決まり（段階 script／finish）。スキルの表は入れない"""
    from . import rulepack as RP
    pj = P.load(slug)
    if P.is_flow2(pj):                                                  # 新しい流れ：段階ごとの核の指示書＋カードだけ。話の骨のくじは使わない
        stage = stage or "script"
        if stage == "script" and not P.is_original(pj):                 # 原作の作品はくじを引かない（原作どおり）
            try:
                RP.ensure_options(slug)                                 # 一番最初に、大筋の案 a・b・c ごとに世界観と話の型をくじで選ぶ（選ばれた案のくじが作品の世界と型になる）
            except Exception as e:
                print("[ルールパック] 世界観と話の型を選べませんでした:", e, flush=True)
            pj = P.load(slug)
        core = SHOT2_SCRIPT_FILE if stage == "script" else SHOT2_PROD_FILE
        text = core.read_text(encoding="utf-8").replace("{rulepack}", RP.build(pj, stage))
    else:
        if (stage or "script") == "script":
            try:
                RP.ensure_variety(slug)                                 # 新しい作品に組み合わせを選んで記録（毎回同じパターンにならないように）
            except Exception as e:
                print("[ルールパック] 組み合わせを選べませんでした:", e, flush=True)
            pj = P.load(slug)
        text = SHOT_CORE_FILE.read_text(encoding="utf-8").replace("{rulepack}", RP.build(pj, stage or "script"))
    text = text.rstrip() + _image_note(slug)
    if P.PROJECTS_DIR.name != "projects":
        text = text.replace("projects/{slug}", P.PROJECTS_DIR.name + "/{slug}")
    return text.replace("{slug}", slug)


def _fw_chat(slug):
    """フレームワークの作品なら会話の設定 {model, text, title}（FW に会話の設定が無ければ {}）。フレームワークの作品でなければ None"""
    from . import framework as FW
    try:
        return FW.chat_of(P.load(slug))
    except Exception:
        return None


OPS_SECTIONS = ("用語", "project.json の書き方", "仕上げの書式", "書き込みの手順", "禁止", "言葉", "この作品の決まり")   # 操作の仕方の節（見出しの頭）。外す節：冒頭の段落（無人で書き切る方針）・進め方（Motto Studio の制作の手順）


def ops_part(text):
    """制作段階の核の指示書から、作品の操作の仕方（どのファイルをどう書くか・使えるコマンド・禁止）だけを残す（FW の chat.base が ops のとき）。
    仕上げの書式は「まとめて読み書きする」の項だけ（連続性表・演出表・生成プロンプトの書式は Motto Studio の作り方なので外す）"""
    head, *secs = text.split("\n## ")
    out = [head.split("\n", 1)[0]]                                       # 1 行目の題だけ（後ろの段落は Motto Studio の制作の方針）
    for sec in secs:
        if not sec.startswith(OPS_SECTIONS):
            continue
        if sec.startswith("仕上げの書式"):
            items = re.split(r"\n(?=- \*\*)", sec)                         # 「- **項目**」ごとに分ける
            sec = "仕上げの書式（まとめて読み書きする）\n" + next((x for x in items[1:] if x.startswith("- **まとめて読み書きする**")), "")
        out.append("## " + sec.rstrip())
    return "\n\n".join(out) + "\n"


def system_prompt_fw(slug):
    """フレームワークの作品の会話の指示書（画面でのアシストとの会話も FW で制御する）：
    作品の動かし方（制作段階の核の指示書）＋ FW の会話の指示書（chat.md）＋ FW のビート表・演技の欄・生成プロンプトの段の決まり。Motto Studio のルールパックは使わない"""
    from . import framework as FW
    pj = P.load(slug)
    ch = FW.chat_of(pj) or {}
    rules = f"### フレームワーク {ch.get('title') or ''}の会話の指示\n" + (ch.get("text") or "").strip() + "\n\n" + FW.chat_rules(pj)
    text = SHOT2_PROD_FILE.read_text(encoding="utf-8")
    if FW.chat_base(pj) == "ops":                                         # FW の chat.base が ops：核の指示書のうち作品の操作の仕方だけ（作り方の中身は FW の chat.md が決める）
        text = ops_part(text)
    text = text.replace("{rulepack}", rules)
    text = text.rstrip() + _image_note(slug)
    if P.PROJECTS_DIR.name != "projects":
        text = text.replace("projects/{slug}", P.PROJECTS_DIR.name + "/{slug}")
    return text.replace("{slug}", slug)


def system_prompt(slug, propose=False, stage=None):
    """指示書。基本の指示書に、ビートがあれば動画モデル向けの書き方、管理者の依頼なら提案の手順を末尾に足す。Shot はルールパック"""
    if _fw_chat(slug):                                                      # フレームワークの作品：FW の会話の指示書
        return system_prompt_fw(slug)
    try:
        if P.is_short(P.load(slug)):
            return system_prompt_shot(slug, stage)
    except Exception:
        pass
    text = PROMPT_FILE.read_text(encoding="utf-8")
    extras = []
    try:
        _pj = P.load(slug)
        if P.is_longform(_pj):
            extras.append(LONGFORM_FILE)                                    # 長編
        if ((_pj.get("settings") or {}).get("studio")) == "film":
            extras.append(FILM_FILE)                                        # Film Studio
        if _pj.get("cuts"):
            extras.append(SEEDANCE_WRITE_FILE)
        if P.is_short(_pj):
            extras.append(SHOT_FILE)                                        # Shot の共通の流れ
        if P.camera_lab(_pj):
            extras.append(CAMERA_LAB_FILE)                                  # 映画の技法の辞典
    except Exception:
        pass
    if propose:
        extras.append(SEEDANCE_PROPOSE_FILE)
    for f in extras:
        if f.exists():
            text = text.rstrip() + "\n\n" + f.read_text(encoding="utf-8")
    try:                                                                    # いま画像を自動で作れるか（設定の画像モデル名で「〜で作ります」と言わないように）
        from . import images as _IM
        ig = _IM.gen_state(P.load(slug))
        text = text.rstrip() + "\n\n## いまの画像の自動生成（この作品の設定より、ここが正しい）\n" + (
            f"使える（{ig['engine_ja']} で作る。`settings.image_model` のモデル名は使われていないので言わない）。画像はユーザーが画面のボタンで作る。" if ig["ok"] else
            f"**止まっている**：{ig['why']}。画像を作るよう勧めない・「〜で生成します」と言わない（`settings.image_model` は使われていない）。"
            "画像が要るときは、手持ちの画像を札や素材に「ローカルアップロード」で入れるよう案内する。動画の生成はこれと別で使える。")
    except Exception:
        pass
    if P.PROJECTS_DIR.name != "projects":                                  # 試験（projects_mock）では作品の置き場所を実際の場所に（「projects/{slug}」のままだと試験で本文を読めない）
        text = text.replace("projects/{slug}", P.PROJECTS_DIR.name + "/{slug}")
    return text.replace("{slug}", slug).replace("{catalog}", "### 選択肢\n" + presets.catalog_text())   # 過去の作品の一覧は差し込まない（過去作品に触れない。library_text は CLI/画面用に残す）


def system_prompt_review(slug, stage="review"):
    """版の確認用の短い会話の指示書（同じ品質でトークンを少なくするため）：確認の役割・書き換えの手順・禁止＋review スキルの本文。
    企画〜脚本の長い指示書（約 3.6 万字）は付けない。作品名は差し込まず依頼文の [作品: ID] で渡すので、同じ種類の作品どうしで同じ文になり、確認どうしでキャッシュが効く"""
    if _fw_chat(slug):                                                      # フレームワークの作品：FW の会話の指示書
        return system_prompt_fw(slug)
    skill = re.sub(r"\A---\n.*?\n---\n", "", REVIEW_SKILL_FILE.read_text(encoding="utf-8"), count=1, flags=re.S)   # 先頭の name/description は要らない
    text = REVIEW_PROMPT_FILE.read_text(encoding="utf-8").rstrip() + "\n\n" + skill.strip()
    extras = []
    try:
        _pj = P.load(slug)
        if P.is_longform(_pj):
            extras.append(LONGFORM_FILE)
        if ((_pj.get("settings") or {}).get("studio")) == "film":
            extras.append(FILM_FILE)
        if _pj.get("cuts"):
            extras.append(SEEDANCE_WRITE_FILE)                              # Seedance のビートのプロンプトを直すときの書き方
        if P.is_short(_pj):                                                 # Shot：ルールパックの確認の節（道具・ジャンル・話数・ターゲット）
            from . import rulepack as RP
            text = text.rstrip() + "\n\n## この作品の決まり（ルールパック）\n\n" + (
                "見る観点・作り直すか使えるかの線・直し方は、下のカード（制作共通カードの【できた動画を見る観点】【作り直す（×）】【使える（△）】【作り直しの理由にしないもの】と動画生成モデルのカード）が上の確認の手順より優先する。"
                "コマンドの使い方と判定の出し方は上の確認の手順のとおり。\n\n" if P.is_flow2(_pj) else "") + RP.build(_pj, "review")
        elif P.camera_lab(_pj):
            extras.append(CAMERA_LAB_FILE)                                  # 映画の技法の辞典（外した禁止）。確認・直しの会話が古い禁止に沿って直さないように
    except Exception:
        pass
    for f in extras:
        if f.exists():
            text = text.rstrip() + "\n\n" + f.read_text(encoding="utf-8")
    if P.PROJECTS_DIR.name != "projects":                                  # 試験（projects_mock）では作品の置き場所を実際の場所に
        text = text.replace("projects/{slug}", P.PROJECTS_DIR.name + "/{slug}")
    return text


ALLOWED_CMDS = ("pick-outline", "original-range", "original-divide", "original-merge", "novel-check", "novel-split","outline-check", "adapt-check", "same-story", "validate", "cost", "import-asset", "sync-cuts", "beat", "beat-get", "beat-set", "prompt-fix", "line-set", "seconds", "check-video", "check-episode", "check-script", "compare", "ack", "verdict", "autopilot", "propose-route", "overview", "chapter-context", "chapter-close", "canvas", "canvas-text", "canvas-image", "split-scenes", "critique", "predict", "roles", "ideas", "novelty", "understand", "script", "breaks")   # アシストが実行してよい Motto Studio のコマンド（課金なし）
SECRET_ENV_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD)", re.I)   # 子プロセスに渡さない環境変数（API キーなど）


def _home_rel():
    """作品の置き場所（作業フォルダからの相対。本番は projects、mock は projects_mock）"""
    return str(P.PROJECTS_DIR.relative_to(P.ROOT)) if P.ROOT in P.PROJECTS_DIR.parents else str(P.PROJECTS_DIR)


def _unattended(slug):
    """無人で進める作品か（Shot。人は会話を見ない）"""
    try:
        return P.is_short(P.load(slug))
    except Exception:
        return False


SKILL_STEPS = {"story-craft": "物語の組み立て方を確かめています", "genre-playbook": "物語の組み立て方を確かめています", "script-rules": "脚本の決まりを確かめています",
               "video-prompt-rules": "演出と撮り方の決まりを確かめています", "camera-grammar": "演出と撮り方の決まりを確かめています", "camera-lab": "演出と撮り方の決まりを確かめています",
               "directing": "演出と撮り方の決まりを確かめています", "actor-expression": "演技の決まりを確かめています"}


def step_of(tool_text, run=None):
    """ツールの 1 行（llm.agent の line）→ 画面に出す「いまやっていること」（無ければ None）。AI に何も足させず、読み書きとコマンドから推し量る"""
    t = str(tool_text or "")
    first = getattr(run, "first_text", "") if run else ""
    finish = "仕上げてください" in first
    m = re.match(r"▶ 実行: (?:python3? -m motto_studio )?([\w-]+)", t)
    if m:
        c = m.group(1)
        if c in ("compare", "pick-outline"):
            return "別の AI が 3 案を比べて、穴が無いか確かめています"
        if c == "novel-check":
            return "小説と照らし合わせて抜けを探しています"
        if c == "novel-split":
            return "場面とセリフの一覧にしています"
        if c == "critique":
            return "別の AI が小説のつじつまを確かめています" if "novel" in t else "選んだ大筋を見直しています" if "outline" in t else "脚本を批評しています"
        if c == "predict":
            return "結末が読まれないか試しています"
        if c == "roles":
            return "人物の役割を点検しています"
        if c in ("breaks", "seconds", "script", "beat"):
            return "ビートと秒数を整えています"
        if c in ("validate", "check-script", "ack"):
            return "書いたものを点検しています"
        if c == "sync-cuts":
            return "ビートに分けています"
        if c in ("beat-set", "beat-get", "prompt-fix"):
            return "生成プロンプトを書いています" if finish or c != "beat-get" else "ビートの中身を読んでいます"
        if c == "chapter-context":
            return "前の話までを読んでいます"
        if c == "autopilot":
            return "書き終えて、次の工程に渡しています"
        return None
    m = re.match(r"(読み込み|書き込み): (.*)", t)
    if not m:
        return None
    kind, path = m.groups()
    if kind == "読み込み":
        sk = re.search(r"(?:@skills|templates/skills)/([\w-]+)", path)
        if sk:
            return SKILL_STEPS.get(sk.group(1))
        if path.endswith("project.json"):
            return "前の話と設定を読んでいます" if "の脚本を書いてください" in first else ("この話のビートを読んでいます" if finish else "構想と設定を読んでいます")
        return None
    name = path.rsplit("/", 1)[-1]
    if name.startswith("outline"):
        return "大筋を 3 案書いています"
    if name.startswith("novel"):
        return "小説を書いています"
    if name.startswith("scenes"):
        return "小説をセリフと画に組み直しています"
    if name.startswith("reasons"):
        return "人物の行動の理由を整理しています"
    if name.startswith("beats"):
        return "生成プロンプトの下書きを書いています"
    if name == "project.json":
        if finish:
            return "生成プロンプトを書いています"
        if "の脚本を書いてください" in first:
            return "脚本を書いています"
        if "pick-outline" in first:                                    # 新しい流れ（大筋 → 小説）：ここで書くのは題名と設定だけ（古い文が出たままだと止まって見える）
            return "題名・概要・人物・舞台・小道具を決めています"
        return "概要・人物・舞台・小道具・全話の構成と第 1 話の脚本を書き込んでいます"
    return None


class Run:
    def __init__(self, slug):
        self.slug = slug
        self.status = "running"          # running | done | failed | stopped
        self.error = None
        self.started_at = time.time()
        self.ended_at = None
        self.proc = None
        self.thread = None
        self._stop = threading.Event()
        self.on_message = None           # CLI 用：メッセージが確定するたびに呼ぶ
        self.last_text = None            # 直近の assistant 本文（エラーの重複表示を避ける）
        self.requester = None            # 依頼した人 {id, name}（履歴用）
        self.notify = False              # 終わったら依頼した人に通知するか
        self.last_at = self.started_at   # 最後に動いた時刻（読み書き・コマンド・返事。画面の「最後の動き」）
        self.step_at = self.started_at   # 今の段階の文に変わった時刻

    def emit(self, role, text, label=None):
        msg = _append(self.slug, role, text, label)
        if role == "assistant":
            self.last_text = text
        if role == "user" and not hasattr(self, "first_text"):
            self.first_text = text or ""
        if role in ("tool", "assistant"):
            self.last_at = time.time()
        if role == "tool":                                              # いま何をしているか（画面の細かい進み具合）
            st = step_of(text, self)
            steps = self.__dict__.setdefault("steps", [])
            if st and (not steps or steps[-1] != st):
                if st in steps:
                    steps.remove(st)
                steps.append(st)
                self.step_at = time.time()
        if self.on_message:
            self.on_message(msg)
        return msg

    def to_dict(self):
        return {"status": self.status, "error": self.error, "limit": bool(getattr(self, "limit", False)), "elapsed": int((self.ended_at or time.time()) - self.started_at)}


# ---------------------------------------------------------------- AI の送り先の利用上限（上限のときは日本語で知らせ、自動の処理は回復したら続きから）
LIMIT_RE = re.compile(r"usage limit|hit your (?:usage )?limit|limit (?:reached|exceeded)|rate[ _-]?limit|out of (?:extra )?usage|resets? (?:at |in )?\d", re.I)
LIMIT_UNKNOWN_WAIT = 30 * 60                   # 回復時刻が読み取れないときに待つ秒数（過ぎたら自動の処理がもう一度試す）


class LimitError(RuntimeError):
    pass


def limit_until():
    """止まっている回復時刻。API の送り先には定額の利用枠が無いので、いつも None（呼ぶ側の形を保つため残す）"""
    return None


def limit_info():
    return None


def usage_info():
    return None


def probe_limit(now=None):
    return None


def record_cost(kind, cost, slug, prompt):
    """費用は llm の使用量の表に記録済み（ここでは何もしない）"""


def _hit_limit(raw):
    return LimitError(f"AI の送り先の利用上限に達しました：{(raw or '')[:200]}")


_limit_failed = {}                             # slug → 上限で失敗した時刻（自動の処理が「送ったのに上限で届かなかった」を知るため）


def limit_failed_since(slug, t):
    """slug のアシストが t 以後に上限で失敗したか"""
    return _limit_failed.get(slug, 0) >= (t or 0)


def current_ep(slug, prompt=None):
    """この AI の仕事がどの話のものか（費用の集計の話ごとの明細）：依頼の文の「第 N 話」→ 全自動が今作っている話。分からなければ None（作品全体として、話に比で割り振る）"""
    if not slug:
        return None
    try:
        pj = P.load(slug)
    except Exception:
        return None
    eps = pj.get("episodes") or []
    m = re.search(r"第\s*(\d+)\s*話", prompt or "")
    if m:
        e = next((x for x in eps if str(x.get("n")) == m.group(1)), None)
        if e:
            return e.get("id")
    ap = pj.get("autopilot") or {}
    ids = ap.get("eps") or []
    i = ap.get("i") or 0
    if ap.get("active") and 0 <= i < len(ids):
        return ids[i]
    return eps[0].get("id") if len(eps) == 1 else None


def running(slug):
    with _lock:
        r = _runs.get(slug)
    return r if r and r.status == "running" else None


def state_sig(slug):
    """画面の 1 秒ごとの取得で「変わったか」を見る印：会話ファイルの印 ＋ 実行の状態 ＋ 上限 ＋ ログイン（画面の取得を速くするため）"""
    import hashlib
    parts = []
    for pth in (_chat_path(slug), _session_path(slug)):
        try:
            st = pth.stat()
            parts.append(f"{st.st_mtime_ns}:{st.st_size}")
        except Exception:
            parts.append("-")
    with _lock:
        r = _runs.get(slug)
    parts.append(f"{r.status}:{r.error}:{getattr(r, 'limit', False)}:{int(time.time() - r.started_at) // 5 if r.status == 'running' else 0}" if r else "-")   # 応答中は 5 秒ごとに経過を更新
    try:
        parts.append(json.dumps(limit_info(), sort_keys=True, default=str))
    except Exception:
        parts.append("?")
    try:
        parts.append(json.dumps(auth_status(), sort_keys=True, default=str))
    except Exception:
        parts.append("?")
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def ui_auth():
    return auth_status()


def state(slug, tail=300):
    """画面用：状態＋会話"""
    with _lock:
        r = _runs.get(slug)
    sess = load_session(slug)
    return {"auth": ui_auth(), "mode": MODE, "run": r.to_dict() if r else None,
            "busy": bool(r and r.status == "running"), "session_id": sess and sess.get("session_id"),
            "model": cfg("FIXED_MODEL"), "effort": cfg("FIXED_EFFORT"), "locked": True,
            "model_choices": model_choices(), "effort_choices": effort_choices(), "limit": limit_info(),
            "messages": messages(slug)[-tail:]}


FRESH_NOTE = ("[作品: {slug}（ファイルは {home}/{slug}/ の中。project.json・review/ のコマ並べもここ）]\n"
              "[確認用の短い会話：指示書の「確認の手順」どおり check-video（通し確認なら check-episode）のレポートとコマの画像だけで確かめて、"
              "必ず verdict を出してください。依頼文に「確認の範囲は lite」とあれば、③映る人・⑩崩れ・⑪セリフだけを見て --good か --retry の 2 段で判定し、それ以外は見ません。"
              "スキルは指示書に入っているので read_file で読み直さず、最初の 1 回で check-video（python -m motto_studio check-video {slug} --cut <番号> --ver <版>。lite のときだけ --scope lite を付ける）を実行してください。]\n")   # 作品名は指示書でなくここで渡す（指示書を全作品で同じ文にしてキャッシュを効かせる）

FRESH_SUMMARY_NOTE = "[作品: {slug}]\n[まとめ用の短い会話：ファイルもコマンドも使わず、この依頼文の結果表だけを見て書いてください]\n"
FRESH_FIX_NOTE = ("[作品: {slug}（ファイルは {home}/{slug}/ の中。project.json もここ）]\n"
                  "[直し用の短い会話：check-video は実行しない。python -m motto_studio beat-get {slug} --cut <番号> --fields lines,prompt_ja,prompt_en でそのビートだけを読み、"
                  "生成プロンプトは指示書の「書き換えるとき」どおり prompt-fix の 1 回で直して、必ず verdict を出してください。スキルは Read し直さない。]\n")   # ブロック・検証エラー・ユーザーの直しの依頼も短い会話で（作品の長い会話に送ると、間が空いてキャッシュが切れた約 11 万トークンを毎回書き直していた）


LANG_NOTES = {   # v2：依頼した人の表示言語で返事をさせる（作品の中身＝脚本・セリフ・生成プロンプトの言語は作品の設定のまま）
    "zh": "[返事の言語: 简体中文。ユーザーへの返事・質問・選択肢・報告は簡体字の中国語で書いてください。作品の中身（脚本・セリフ・生成プロンプトなど）の言語は作品の設定と指示書のとおりにしてください]\n",
    "en": "[返事の言語: English。ユーザーへの返事・質問・選択肢・報告は英語で書いてください。作品の中身（脚本・セリフ・生成プロンプトなど）の言語は作品の設定と指示書のとおりにしてください]\n",
}


def lang_note(lang):
    return LANG_NOTES.get(lang or "", "")


def send(slug, text, on_message=None, context="", user=None, label=None, notify=False, fresh=False, new_session=False, model=None, stage=None, lang=None):
    """ユーザーの発言を送り、AI の応答を別スレッドで受け取る。戻り値は Run。
    fresh=True は作品の会話を引き継がない短い会話で動かす（一括生成・自動確認の版の確認。トークンの消費を減らすため：
    確認のたびに脚本づくりの会話（約 25 万トークン）を 4〜5 回読み直していて、消費の 56% を占めていた）。会話の記録（chat.jsonl）には今までどおり残す"""
    text = (text or "").strip()
    if not text:
        raise ValueError("メッセージが空です")
    P.load(slug)                                                        # 作品が無ければここで FileNotFoundError
    if running(slug):
        raise RuntimeError("アシストが応答中です。終わるまで待つか「停止」を押してください")
    if new_session and not fresh:                                       # 作品の会話を新しく始める（会話の記録 chat.jsonl はそのまま。Shot のシリーズで話ごとに。トークンを減らすため）
        try:
            _session_path(slug).unlink()
        except FileNotFoundError:
            pass
        (_dir(slug, create=True) / "api_session.json").unlink(missing_ok=True)   # API の送り先の会話も新しく始める（消さないと工場の段が全部 1 つの会話に積もり、1 歩ごとに約 30 万トークンを送り直すことになる）
    run = Run(slug)
    run.on_message = on_message
    run.requester = user                                                # 依頼した人（履歴用）
    run.notify = notify                                                 # 答えが返ったら依頼した人に通知する（画面から送ったときだけ）
    run.fresh = bool(fresh)
    run.stage = stage                                                   # Shot のルールパックの段階（script／finish。確認は fresh）
    run.model = model                                                   # この会話だけのモデル（Shot の仕上げ＝PROMPT_MODEL）
    run.lang = lang or (user or {}).get("lang")                         # v2：返事の言語（依頼した人の表示言語）
    run.fresh_sid = None
    if MODE == "real" and not auth_status()["logged_in"]:
        raise RuntimeError("AI のアカウントがありません。管理者が管理画面の「AI」で OpenAI 互換（既定は APIRouter）か Anthropic 互換の API キーを登録してください")
    run.emit("user", text, (label or "").strip()[:80] or None)
    auto = False
    try:
        _pj = P.load(slug)
        auto = bool(_pj["settings"].get("assist_auto"))
        if auto and any((e.get("scenes") or []) for e in _pj.get("episodes") or []) and not text.startswith("[まとめて反映]"):
            auto = False              # 脚本ができたあとの相談は「壁打ち → まとめて反映」。全自動の印を付けるとアシストが即書き換えて返事が遅くなる
    except Exception:
        pass
    auto_note = ("[全自動モード: ユーザーは質問に答えません。指示書の『全自動モード』に従い、確認・質問・選択肢カードを一切出さず、"
                 "すべて ★ おすすめを自分で選んで、概要・人物・舞台・小道具・脚本・ビートまで一気に書き切り（大筋では行動の理由表を必ず作る）、最後に python -m motto_studio autopilot {slug} を実行して（プロンプトと動画はサーバーが続けて頼む）、要点だけ報告してください]\n").replace("{slug}", slug) if auto else ""
    head = text.split("\n")[0]
    note = (FRESH_SUMMARY_NOTE if head.startswith("全ビート一括動画生成が終わりました") else           # 一括生成のまとめ（短い会話で。道具は使わず、渡した結果表だけで書く）
            FRESH_NOTE if "を確認して" in head or "通しで確認" in head else FRESH_FIX_NOTE)             # 版の確認・通し確認／直しの依頼
    prompt = (note.replace("{home}", _home_rel()).replace("{slug}", slug) if fresh else auto_note) + lang_note(run.lang) + (f"[画面の状況: {context}]\n" if context else "") + text
    with _lock:
        _runs[slug] = run
    run.thread = threading.Thread(target=_worker, args=(run, prompt), daemon=True, name=f"assist-{slug}")
    run.thread.start()
    return run


def stop(slug):
    r = running(slug)
    if not r:
        return False
    r._stop.set()
    if r.proc and r.proc.poll() is None:
        r.proc.terminate()
    return True


def reset(slug):
    """会話を新しく始める（古い会話は chat_<時刻>.jsonl に退避）"""
    if running(slug):
        raise RuntimeError("応答中は新しい会話を始められません。先に停止してください")
    d = _dir(slug, create=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    if (d / "chat.jsonl").exists():
        (d / "chat.jsonl").rename(d / f"chat_{stamp}.jsonl")
    if (d / "session.json").exists():
        (d / "session.json").unlink()
    (d / "api_session.json").unlink(missing_ok=True)                    # v2：API の送り先の会話も新しく始める
    (d / "codex_session.json").unlink(missing_ok=True)                  # 古い版が残した会話の記録も消す
    _seq.pop(slug, None)
    with _lock:
        _runs.pop(slug, None)


def wait(run, timeout=None):
    run.thread.join(timeout)
    return run.status


def task_of(run, prompt=""):
    """この依頼が AI 接入層のどのタスクか（v2）：確認＝assist.review、仕上げ＝assist.prompt、脚本段階・制作の準備＝assist.script・assist.prep、ほか＝assist.chat"""
    if getattr(run, "fresh", False):
        return "assist.review"
    stage = getattr(run, "stage", None)
    if stage == "finish" or (getattr(run, "model", None) and run.model == cfg("PROMPT_MODEL")) or "仕上げてください" in (prompt or ""):
        return "assist.prompt"
    if stage == "prep":
        return "assist.prep"
    if stage == "script":
        return "assist.script"
    try:
        pj = P.load(run.slug)
        if stage is None and P.is_flow2(pj) and not pj.get("cuts"):
            return "assist.script"
    except Exception:
        pass
    return "assist.chat"


def _worker(run, prompt):
    try:
        if MODE == "mock":
            _mock_turn(run, prompt)
        else:
            task = task_of(run, prompt)
            from . import llm as _L
            rt = _L.route(task)
            fwc = _fw_chat(run.slug)
            if fwc is not None:                                          # フレームワークの作品：会話も FW の設定で（無い FW は止めて知らせる）
                m = (fwc or {}).get("model") or {}
                if not m.get("provider"):
                    raise RuntimeError("このフレームワークは会話に対応していません（framework.json に chat がありません）。管理者に知らせてください")
                prov = m["provider"] if m["provider"] in _L.PROVIDERS else rt["provider"]   # 古い FW の本機ログインの送り先は、既定の API の送り先で同じモデル名を使う
                rt = dict(rt, provider=prov, account=rt.get("account") if prov == rt["provider"] else _L.account_for(prov), model=m.get("model") or "", effort=m.get("effort") or rt.get("effort"), source="framework", effort_set=bool(m.get("effort")))
            from . import usage as _U
            _U.check(_U.payer_of(run.slug, (run.requester or {}).get("id")), gens=0)
            from .llm import agent as _AG
            propose = bool((run.requester or {}).get("admin"))
            system = system_prompt_review(run.slug) if getattr(run, "fresh", False) else system_prompt(run.slug, propose=propose, stage=getattr(run, "stage", None))
            _AG.run_turn(run, prompt, task, rt, system)
        if run.status == "running":
            run.status = "stopped" if run._stop.is_set() else "done"
    except LimitError as e:
        run.status = "failed"
        run.limit = True
        run.error = str(e)
        _limit_failed[run.slug] = time.time()
        run.emit("system", str(e))
    except Exception as e:
        run.status = "failed"
        run.error = str(e) if isinstance(e, RuntimeError) else f"{type(e).__name__}: {e}"
        if run.error != run.last_text:                         # 認証エラー等は AI の本文にも同じ文が出るので二重に出さない
            run.emit("error", run.error)
    finally:
        run.ended_at = time.time()
        _notify_done(run)


def _notify_done(run):
    """画面から質問した本人に「答えが返ってきた」ことを通知する。自動確認・一括生成の依頼と、本人が止めたときは送らない"""
    if not run.notify or run.status == "stopped":
        return
    try:
        from . import notify as _N
        try:
            title = P.load(run.slug).get("title_ja") or run.slug
        except Exception:
            title = run.slug
        if run.status == "done" and P.is_short(P.load(run.slug)):      # Motto Studio Shot：通知は動画ができたときの 1 回だけ
            return
        if run.status == "done":
            text = re.sub(r"\[\[選択肢:[^\]]*\]\]", "（質問があります）", run.last_text or "")
            text = re.sub(r"[#*`>|]+", "", text)
            text = re.sub(r"\s+", " ", text).strip()
            _N.push((run.requester or {}).get("id"), "assist_done", "アシストが答えました", f"{title}：{text[:90]}" + ("…" if len(text) > 90 else ""), slug=run.slug)
        else:
            _N.push((run.requester or {}).get("id"), "assist_failed", "アシストが途中で止まりました", f"{title}：{(run.error or '')[:100]}", slug=run.slug)
    except Exception:
        pass


JA_RE = re.compile(r"[ぁ-んァ-ン一-龥]")


def english_only(text):
    """日本語が 1 文字も無い英語の文か（実際の返答でも「I'll read the project file first.」のような英語だけの文がかなり混ざる。
    指示書に「日本語で」とあっても長い指示書で流される）"""
    t = (text or "").strip()
    return len(t) >= 15 and not JA_RE.search(t) and len(re.findall(r"[A-Za-z]", t)) > 10


OAUTH_WAITS = (30, 60, 90, 120)          # 認証の更新が重なったときに待って送り直す秒数（合計 5 分。20 秒後の 1 回だけでは、期限切れのあと更新の鍵が 2 分ほど残っていて作品が止まることがある）
REMAKE_REQ = "[複刻] 節拍表"                                       # 復刻の節拍表の依頼の印（その話のコマ並べを先に付ける）
REVIEW_REQ_RE = re.compile(r"（番号 (\d+)） の版 v(\d+) を確認して")   # 一括生成の版の確認の依頼（server の依頼の文）
LITE_MARK = "（確認の範囲は lite："          # 一括生成の依頼文で lite を頼む印（server が付ける）。説明書き FRESH_NOTE の「確認の範囲は lite」とあれば…と区別する（説明書きの文で毎回 lite と判定されないように）


def _review_inputs(slug, prompt):
    """版の確認の依頼なら check-video を先に実行して (依頼の文＋結果, [画像のパス]) を返す。確認の依頼でない・作れなかったときは None（API の送り先でも使う）"""
    if REMAKE_REQ in (prompt or ""):                                     # 復刻の節拍表：その話のコマ並べを先に付ける
        m = re.search(r"ep=(\d+)", prompt)
        d = P.PROJECTS_DIR / slug / "remake" / f"ep{int(m.group(1)) if m else 1:02d}"
        return prompt + "\n\n（コマ並べはこの依頼に付けてある）", [str(x) for x in sorted(d.glob("sheet_*.jpg"))]
    m = REVIEW_REQ_RE.search(prompt or "")
    if not m:
        return None
    try:
        from . import review as RV
        r = RV.check_video(P.load(slug), int(m.group(1)), ver_idx=int(m.group(2)) - 1, scope="lite" if LITE_MARK in prompt else None)
        return prompt + "\n\n## check-video の結果（実行済み。コマ並べ・顔の拡大の画像はこの依頼に付けてある）\n\n" + r["body"], [str(x) for x in r["images"]]
    except Exception as e:                                              # 動画が無い・解析の失敗など：AI に任せる
        print(f"[assist] 確認の材料を先に作れなかった（{slug} {m.group(0)}）: {e}", file=sys.stderr)
        return None


def _review_material(slug, prompt):
    """版の確認の依頼なら、check-video を先に実行して、結果の文と画像（コマ並べ・顔の拡大）を付けた最初の依頼（stream-json の 1 行）を返す。
    確認の依頼でない・作れなかったときは None（今までどおり AI が自分で check-video を実行する）"""
    got = _review_inputs(slug, prompt)
    if not got:
        return None
    import base64
    content = [{"type": "text", "text": got[0]}]
    for img in got[1]:
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(Path(img).read_bytes()).decode()}})
    return {"type": "user", "message": {"role": "user", "content": content}}


FIN_GET_RE = re.compile(r"python -m motto_studio beat-get (\S+) --ep (\S+) で読み")
PREP_EP_RE = re.compile(r"drafts/novel_([\w-]+)\.md")
_ASSET_DROP = ("images", "primary", "status", "error", "extra_refs")


def _slim(obj):
    """素材 1 つ（と外見 looks）から、画像の並びと状態の欄を外す"""
    d = {k: v for k, v in obj.items() if k not in _ASSET_DROP}
    if isinstance(d.get("looks"), list):
        d["looks"] = [{k: v for k, v in lk.items() if k not in _ASSET_DROP} for lk in d["looks"] if isinstance(lk, dict)]
    return d


def _prep_brief(pj, ep_id):
    """制作の準備に付ける、この話の場面の見出しと、使う素材の今の中身（project.json から抜き出し）。
    実測：制作の準備は 1 会話で project.json を平均 8.6 回・約 10 万字 読んで・grep して探し、その文が後の往復すべてで読み直されていた"""
    ep = next((e for e in pj.get("episodes") or [] if e.get("id") == ep_id), None)
    if not ep:
        return ""
    want = {"characters": set(), "locations": set(), "props": set()}
    heads = []
    for s in ep.get("scenes") or []:
        want["characters"].update(str(c).split(":")[0] for c in s.get("cast_ids") or [])
        if s.get("location_id"):
            want["locations"].add(str(s["location_id"]).split(":")[0])
        want["props"].update(str(c).split(":")[0] for c in s.get("prop_ids") or [])
        heads.append({k: s[k] for k in ("id", "title", "setting", "location_id", "cast_ids", "prop_ids", "blocking", "blocking_en", "weight", "meaning", "shot_breaks") if k in s})
    assets = pj.get("assets") or {}
    used = {kind: [_slim(a) for a in assets.get(kind) or [] if a.get("id") in want[kind]] for kind in want}
    others = {kind: [f"{a.get('id')}（{a.get('name_ja')}）" for a in assets.get(kind) or [] if a.get("id") not in want[kind]] for kind in want}
    out = {"scenes": heads, "assets": used, "other_asset_ids": {k: v for k, v in others.items() if v}}
    return ("\n\n## この話の場面の見出しと、使う素材の今の中身（サーバーが project.json から抜き出した。実行済み）\n"
            "project.json を read_file・grep で探し回らない。書き換える所だけ、grep で行を出して read_file（offset・limit）してから edit_file する。"
            "場面の行（lines）は python -m motto_studio script で読む。\n```json\n" + json.dumps(out, ensure_ascii=False) + "\n```")


def _run_motto(slug, command, args):
    r = subprocess.run([sys.executable, "-m", "motto_studio", command, slug, *args], cwd=str(P.ROOT), capture_output=True, text=True,
                       timeout=300, env=_env(), stdin=subprocess.DEVNULL)
    return r.returncode, (r.stdout or "").strip()


def _attachments(slug, prompt):
    """制作の準備・仕上げの新しい会話なら、AI が最初に必ず読むものを先に付ける文（無ければ ""）。
    実測：仕上げは 1 会話で beat-get を平均 10.8 回・約 12 万字、制作の準備は project.json を約 10 万字読んでいた"""
    try:
        m = FIN_GET_RE.search(prompt or "")
        if m and m.group(1) == slug:
            rc, beats = _run_motto(slug, "beat-get", ["--ep", m.group(2)])
            if rc != 0 or not beats:
                return ""
            _rc, val = _run_motto(slug, "validate", [])
            return (f"\n\n## python -m motto_studio beat-get {slug} --ep {m.group(2)} の結果（実行済み。この話を丸ごと読み直さない。"
                    f"直したビートだけ --cut で読み直す）\n{beats}"
                    + (f"\n\n## python -m motto_studio validate {slug} の結果（実行済み。直したあとにもう一度実行する）\n{val}" if val else ""))
        if "の制作の準備をしてください" in (prompt or ""):
            m = PREP_EP_RE.search(prompt)
            return _prep_brief(P.load(slug), m.group(1)) if m else ""
    except Exception as e:
        print(f"[アシスト] 先に付ける資料を作れませんでした: {e}", flush=True)
    return ""



# ----------------------------------------------------------------------
# 疑似応答（ログイン不要。画面の動作確認用）
# ----------------------------------------------------------------------

def _looks_real(pj):
    """本物の作業が入っている作品か（疑似応答が書き換えてはいけない）：脚本のシーン・素材画像・動画の版のどれかがある"""
    if any((e.get("scenes") or []) for e in pj.get("episodes") or []):
        return True
    if any(a.get("images") for kind in P.ASSET_KINDS for a in pj.get("assets", {}).get(kind, [])):
        return True
    return any((c.get("video") or {}).get("versions") for c in pj.get("cuts") or [])


def _mock_short(run, pj, prompt=""):
    """疑似：Shot＝脚本の無い話（最初は settings.short_episodes 話ぶん。次の話を足したときはその話）を書き、ビート・生成プロンプトまで作って全自動を始める（複数話）。
    シリーズ（settings.short_series 15・30。以前は 10・20）は本物と同じく、最初は全話の題名・あらすじと第 1 話の脚本だけ。サーバーの「第 N 話の脚本を書いて」でその話だけ書く（全自動は始め直さない）"""
    slug = run.slug
    first = not pj.get("cuts")
    series = str((pj.get("settings") or {}).get("short_series") or "1") != "1"   # 15・30 話完結（以前の 10・20 も）
    script_only = "の脚本を書いてください" in prompt                   # サーバーからの 1 話ずつの依頼
    if re.search(r"続きの \d+ 話", prompt) and not first:   # シリーズを 15 話伸ばす：構成（題名・あらすじ）だけ書いて、その話を全自動へ
        new = [e for e in pj.get("episodes") or [] if not e.get("scenes")]
        for e in new:
            e["title_ja"] = e.get("title_ja") or f"（疑似）第 {e['n']} 話の題名"
            e["summary_ja"] = e.get("summary_ja") or f"（疑似）第 {e['n']} 話のあらすじ。新しい章が進む。"
            e["twist"] = e.get("twist") or P.TWIST_TYPES[(e["n"] - 1) % len(P.TWIST_TYPES)]   # 反転の型を回す
        P.save(pj)
        from . import server as SV
        P.update_fresh(slug, lambda pj2: SV.autopilot_start(pj2, [e["id"] for e in new], user=pj2.get("owner")))
        run.emit("assistant", "済み")
        return
    if first:
        pj["title_ja"] = "（疑似）残業の夜"                               # 本物のアシストは題名を付ける（サーバーの仮題＝構想の冒頭は置き換わる）
        pj["logline_ja"] = "残業中の主人公に届いた一通のメッセージが、夜の終わり方を変える。"
        P.add_asset(pj, "characters", "mock_hero", "主人公", "a Japanese woman in her late twenties, office worker, navy cardigan", role_ja="主人公", appearance_ja="20 代後半の会社員。紺のカーディガン")
        P.add_asset(pj, "locations", "mock_office", "夜のオフィス", "a small Japanese office at night, desks with monitors", staging_en="The desk stands by the window; the door is on the far side.", appearance_ja="夜の小さなオフィス")
        pj["episodes"] = pj.get("episodes") or [P.new_episode(pj, 1)]
        want = max(1, min(30, int((pj.get("settings") or {}).get("short_episodes") or 1)))
        while len(pj["episodes"]) < want:
            P.add_episode(pj)
        if series:
            for e in pj["episodes"]:
                e["title_ja"] = e.get("title_ja") or f"（疑似）第 {e['n']} 話の題名"
                e["summary_ja"] = e.get("summary_ja") or f"（疑似）第 {e['n']} 話のあらすじ。主人公の夜が少しずつ変わる。"
                e["twist"] = e.get("twist") or P.TWIST_TYPES[(e["n"] - 1) % len(P.TWIST_TYPES)]
    targets = [e for e in pj["episodes"] if not e.get("scenes")]
    if series or script_only:
        targets = targets[:1]                                            # シリーズは 1 話ずつ
    nb = max(3, min(8, int(round(float((pj.get("settings") or {}).get("target_seconds") or 60) / 8))))   # 長さに応じたビート数（疑似は 8 秒 1 ビート）
    for ep in targets:
        ep["title_ja"] = ep["title_ja"] or f"第 {ep['n']} 話"
        lines = []
        for i in range(nb):
            lines.append({"kind": "action", "text": f"（疑似）第 {ep['n']} 話・ビート {i + 1} の様子。", "sec": 2})
            lines.append({"kind": "line", "char": "主人公", "direction": "", "text": f"（疑似）第 {ep['n']} 話のセリフ {i + 1}。", "speech": "ぎじのせりふ" + ["いち", "に", "さん", "よん", "ご", "ろく", "なな", "はち"][i] + "。", "to": "独り言", "tempo": "平静", "sec": 6})   # 読みに数字を残すと検証エラー
        ep["scenes"] = [{"id": f"s{ep['n']}", "location": "夜のオフィス", "location_id": "mock_office", "cast": ["主人公"], "cast_ids": ["mock_hero"], "setting": "INT NIGHT", "title": f"残業の夜（{ep['n']}）",
                         "story": "主人公がひとり残業している。", "lines": lines, "shot_breaks": [2 * i for i in range(1, nb)]}]   # 行番号 2・4・6… で新しいビート
    run.emit("tool", f"書き込み: projects/{slug}/project.json")
    P.save(pj)
    try:
        for ep in targets:
            P.sync_cuts_from_scenes(pj, ep["id"])
    except Exception as e:
        run.emit("assistant", f"（疑似応答）ビートを作れませんでした：{e}")
        return
    ids = {e["id"] for e in targets}
    for c in pj.get("cuts") or []:
        if c.get("episode") not in ids:
            continue
        c["prompt_ja"] = f"[0-{c.get('seconds', 8)}s · バストショット／目の高さ · 疑似]\n映る: @mock_hero\nカメラは固定。@mock_hero が机に向かい、静かに言う。\nセリフ: @mock_hero 「（疑似）セリフ」"
        c["prompt_en"] = "mock prompt"
        c["prompt_en_stale"] = False
    P.save(pj)
    if script_only:                                                     # サーバーが頼んだ 1 話：全自動はもう動いている
        run.emit("assistant", "済み")
        return
    run.emit("tool", f"▶ 実行: python -m motto_studio autopilot {slug}" + ("" if series else "".join(f" --ep {e['id']}" for e in targets)))
    res = {}
    P.update_fresh(slug, lambda pj2: res.update(r=SV.autopilot_start(pj2, None if series else [e["id"] for e in targets], user=pj2.get("owner"))))
    P.log_activity(slug, "全自動（動画まで）を始めた", "アシストが脚本を書き終えたので", user=None, source="アシスト")
    time.sleep(0.5)
    run.emit("assistant", f"（疑似応答）題名「{pj['title_ja']}」・" + "、".join(f"第 {e['n']} 話" for e in targets) + f"・各 {nb} ビートで書きました。このあと素材の画像と動画を作ります。できたらお知らせします。")


def _mock_pause():
    """疑似の 1 段の待ち（画面の進み具合を目で確かめるときだけ MOTTO_MOCK_STEP_SEC 秒。既定 0）"""
    time.sleep(float(os.environ.get("MOTTO_MOCK_STEP_SEC") or 0))


def _mock_cli(run, args):
    """疑似：アシストが Motto Studio のコマンドを実行したのと同じ経路で動かす（記録 judge.jsonl も本物と同じに残る）"""
    from . import cli as _C
    run.emit("tool", "▶ 実行: python -m motto_studio " + " ".join(args))
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        _C.main(list(args) + (["--mock"] if args[0] in ("pick-outline", "novel-check", "outline-check", "same-story", "understand", "critique") else []))   # 判定役を使うコマンドだけ疑似の答えにする


def JG_novel(slug, ep_id):
    """疑似：話の脚本のファイル"""
    from . import judge as JG
    return JG.novel_file(slug, ep_id)


def _mock_flow2(run, pj, prompt):
    """疑似：新しい流れの依頼に答える。答えたら True（ほかの依頼は今までの疑似へ）"""
    slug = run.slug
    nb_of = lambda: max(3, min(24 if P.is_original(pj) else 8, int(round(float((pj.get("settings") or {}).get("target_seconds") or 60) / 8))))   # 原作の作品は長さの関門があるので、帯に届く本数まで
    def write_script(ep):                                               # 脚本段階：柱・ト書き・セリフだけ（読み・英訳・秒・ビートは書かない）
        ep["title_ja"] = ep.get("title_ja") or f"第 {ep['n']} 話"
        if not P.is_original(pj):                                       # 原作の作品は大筋を書かない（地図から脚本を書く）
            ep["outline_ja"] = f"（疑似）第 {ep['n']} 話の大筋。主人公が残業中に届いた知らせをきっかけに動き、自分の行動で形勢を変える。"
        lines = []
        for i in range(nb_of()):
            lines.append({"kind": "action", "text": f"（疑似）第 {ep['n']} 話・場面 {i + 1} の様子。主人公が机に向かう。"})
            lines.append({"kind": "line", "char": "主人公", "text": f"（疑似）第 {ep['n']} 話のセリフ {i + 1}。"})
        ep["scenes"] = [{"id": f"s{ep['n']}", "location": "夜のオフィス", "location_id": "mock_office", "cast": ["主人公"], "cast_ids": ["mock_hero"], "setting": "INT NIGHT",
                         "title": f"残業の夜（{ep['n']}）", "story": "主人公がひとり残業している。", "lines": lines}]
    def checks(ep_id, first):                                           # 大筋 3 案 → 比べ合いで選ぶ
        from . import judge as JG
        if P.is_original(pj):                                           # 原作から作る：大筋は原作から取る（3 案と pick-outline は無い）
            run.emit("tool", f"読み込み: projects/{slug}/{P.ORIGINAL_FILE}"); _mock_pause()
            JG.novel_file(slug, ep_id).parent.mkdir(parents=True, exist_ok=True)
        else:
            for k, f in enumerate(JG.outline_files(slug, ep_id)):
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(f"（疑似）案 {k + 1}：主人公が残業中に届いた知らせをきっかけに動き、自分の行動で形勢を変える。", encoding="utf-8")
                run.emit("tool", f"書き込み: projects/{slug}/drafts/{f.name}"); _mock_pause()
            _mock_cli(run, ["pick-outline", slug, "--ep", ep_id]); _mock_pause()
        run.emit("tool", f"書き込み: projects/{slug}/project.json"); _mock_pause()
        cur = P.load(slug)                                              # 小説と組み直した形：疑似の脚本と同じ中身を組み直した形の書式で書き、novel-check → novel-split で場面に戻す
        ep = next(e for e in cur["episodes"] if e["id"] == ep_id)
        body = []
        for sc in ep.get("scenes") or []:
            body += [f"## {sc['location']}｜{sc['setting']}｜{sc.get('title') or ''}", "登場：" + "・".join(sc.get("cast") or [])]
            body += [(f"{l['char']}「{l['text']}」" if l["kind"] == "line" else l["text"]) for l in sc.get("lines") or []]
        if P.is_original(pj):                                           # 原作から作る：地図と原作からこの話の脚本を書く（疑似は場面の本文をそのまま脚本にする）
            JG.novel_file(slug, ep_id).write_text("（疑似）原作から書いた脚本。\n" + "\n".join(body) + "\n", encoding="utf-8")
            run.emit("tool", f"書き込み: projects/{slug}/drafts/{JG.novel_file(slug, ep_id).name}"); _mock_pause()
        else:
            JG.novel_file(slug, ep_id).write_text("（疑似）小説。主人公は残業の夜、届いた知らせに胸がざわつき、動き出す。\n", encoding="utf-8")
            run.emit("tool", f"書き込み: projects/{slug}/drafts/{JG.novel_file(slug, ep_id).name}"); _mock_pause()
        JG.scenes_file(slug, ep_id).write_text("\n".join(body) + "\n", encoding="utf-8")   # 場面は制作の準備で組む（compose）。疑似は先に用意しておき、制作の準備で点検と一覧化をする

    def compose(ep_id):                                                 # 制作の準備の最初：小説から組んだ場面 → 抜けの点検 → 場面の一覧
        _mock_cli(run, ["novel-check", slug, "--ep", ep_id])
        _mock_cli(run, ["novel-split", slug, "--ep", ep_id])
    m = re.search(r"原作の第 (\d+) 部（全 (\d+) 部）の抜き書きを書いてください", prompt)
    if m and P.is_original(pj):                                         # 原作から作る：部ごとの抜き書き。疑似はその部の最初と最後の行を出来事として書く
        k = int(m.group(1))
        part = next((x for x in P.original_parts(slug) if x["k"] == k), None)
        rows = (P.PROJECTS_DIR / slug / P.ORIGINAL_FILE).read_text(encoding="utf-8").splitlines()
        seg = [r for r in rows[(part["offset"] - 1):(part["offset"] - 1 + part["limit"])] if r.strip()] if part else [r for r in rows if r.strip()]
        run.emit("tool", f"読み込み: projects/{slug}/{P.ORIGINAL_FILE}（offset={part['offset'] if part else 1}, limit={part['limit'] if part else len(rows)}）"); _mock_pause()
        f = P.original_notes_file(slug, k)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"# 第 {k} 部の抜き書き（疑似）\n\n## 出来事\n- （疑似）この部の最初の出来事 — 始まる文：{seg[0].strip() if seg else ''}\n- （疑似）この部の最後の出来事 — 始まる文：{seg[-1].strip() if seg else ''}\n\n## 人物の出入り\n- 主人公\n\n## そのまま映らない地の文\n- （疑似）なし\n\n## 型の手がかり\n- （疑似）なし\n", encoding="utf-8")
        run.emit("tool", f"書き込み: projects/{slug}/drafts/{f.name}")
        run.emit("assistant", "済み")
        return True
    if "に改編する大綱を" in prompt and P.is_adapted(pj):     # 核抽出の改編：疑似は原作の最初の行を根拠にした 2 話の大綱を書き、点検する
        from . import outline as OL
        rows = [r.strip() for r in P.original_text(slug).splitlines() if r.strip()]
        ev = rows[0] if rows else ""
        o = {"core": "（疑似）主人公が望みを阻まれ、最後に変わる話", "keep": [{"what": "（疑似）冒頭の出来事", "why": "（疑似）主な線", "evidence": ev}],
             "cut": [{"what": "（疑似）脇の線", "why": "（疑似）主な線に効かない"}], "merge": [],
             "characters": [{"id": "C01", "name": "主人公", "tier": "lead", "role": "主人公", "arc": "（疑似）変わる", "from": ["原作の主人公"]}],
             "beats": [{"id": "B01", "type": "反転", "weight": "major", "episode": 1, "setup": "（疑似）", "payoff": "（疑似）"},
                       {"id": "B02", "type": "決着", "weight": "minor", "episode": 2, "setup": "（疑似）", "payoff": "（疑似）"}],
             "episodes": [{"ep": n, "synopsis": f"（疑似）第 {n} 話のあらすじ。", "hook": "（疑似）次が気になる", "characters": ["C01"], "warnings": []} for n in (1, 2)],
             "add": [{"what": "（疑似）主人公が大事な人と言い争う", "why": "（疑似）原作では関係が動かない", "for": "心", "episode": 1, "uses": ["C01"]}]}
        f = OL.path(slug)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(o, ensure_ascii=False, indent=1), encoding="utf-8")
        run.emit("tool", f"書き込み: projects/{slug}/{OL.OUTLINE_FILE}"); _mock_pause()
        _mock_cli(run, ["adapt-check", slug])
        run.emit("assistant", "済み")
        return True
    if "原作の読み解きと全話の設計を書いてください" in prompt and P.is_original(pj):   # 原作から作る：疑似は抜き書きの出来事の文で 2 話に区切る
        parts = P.original_parts(slug)
        starts = []
        for x in parts:
            for ln in P.original_notes_file(slug, x["k"]).read_text(encoding="utf-8").splitlines():
                if "始まる文：" in ln:
                    starts.append(ln.split("始まる文：", 1)[1].strip())
            run.emit("tool", f"読み込み: projects/{slug}/drafts/original_notes_{x['k']}.md"); _mock_pause()
        rows = [r for r in (P.PROJECTS_DIR / slug / P.ORIGINAL_FILE).read_text(encoding="utf-8").splitlines() if r.strip()]
        half = max(1, len(rows) // 2)
        rng = [(rows[0].strip(), rows[half - 1].strip()), (rows[half].strip() if half < len(rows) else rows[-1].strip(), rows[-1].strip())]
        body = ["# 読み解き（疑似）", "", "何の話か：（疑似）主人公が望みを阻まれ、最後に変わる話。", "型：（疑似）会話がほとんど無い", ""]
        for n, (a, b) in enumerate(rng, 1):
            body += [f"## 第{n}話", "- 入るときの形勢：（疑似）", f"- 見せ場：（疑似）第 {n} 話の見せ場", "- 変わること：（疑似）", "- 引き：（疑似）", "- 次へ渡す事実：（疑似）", f"- 範囲：「{a}」〜「{b}」", ""]
        f = P.original_plan_file(slug)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("\n".join(body), encoding="utf-8")
        run.emit("tool", f"書き込み: projects/{slug}/drafts/{f.name}"); _mock_pause()
        pj["title_ja"] = pj.get("title_ja") or "（疑似）原作の題名"
        pj["logline_ja"] = "（疑似）原作のログライン。"
        pj["synopsis_ja"] = "（疑似）原作のあらすじ。"
        if not P.find_asset(pj, "mock_hero"):
            pj["assets"]["characters"].append({"id": "mock_hero", "name_ja": "主人公", "role_ja": "原作の主人公", "personality_ja": "真面目", "images": [], "primary": 0, "status": "pending", "error": None})
        if not P.find_asset(pj, "mock_office"):
            pj["assets"]["locations"].append({"id": "mock_office", "name_ja": "夜のオフィス", "role_ja": "主人公が動く場所", "images": [], "primary": 0, "status": "pending", "error": None})
        pj["episodes"] = pj.get("episodes") or [P.new_episode(pj, 1)]
        while len(pj["episodes"]) < len(rng):
            P.add_episode(pj)
        for e in pj["episodes"]:
            e["title_ja"] = e.get("title_ja") or f"（疑似）第 {e['n']} 話の題名"
            e["summary_ja"] = e.get("summary_ja") or f"（疑似）原作の第 {e['n']} 話の範囲。"
        run.emit("tool", f"書き込み: projects/{slug}/project.json")
        P.save(pj)
        _mock_cli(run, ["validate", slug])
        run.emit("assistant", "済み")
        return True
    if "[Motto Studio Shot]" in prompt and "構想：" in prompt and not any(e.get("scenes") for e in pj.get("episodes") or []):   # 最初の依頼：概要・素材（日本語）・第 1 話の脚本 → 確かめ → 全自動
        series = str((pj.get("settings") or {}).get("short_series") or "1") != "1"
        pj["title_ja"] = "（疑似）残業の夜"
        pj["logline_ja"] = "残業中の主人公に届いた一通のメッセージが、夜の終わり方を変える。"
        pj["synopsis_ja"] = "（疑似）主人公がひとり残業していると、一通のメッセージが届く。"
        if not P.find_asset(pj, "mock_hero"):
            pj["assets"]["characters"].append({"id": "mock_hero", "name_ja": "主人公", "role_ja": "20 代後半の会社員", "personality_ja": "真面目、我慢強い", "images": [], "primary": 0, "status": "pending", "error": None})
        if not P.find_asset(pj, "mock_office"):
            pj["assets"]["locations"].append({"id": "mock_office", "name_ja": "夜のオフィス", "role_ja": "主人公が残業する職場", "images": [], "primary": 0, "status": "pending", "error": None})
        pj["episodes"] = pj.get("episodes") or [P.new_episode(pj, 1)]
        want = max(1, min(30, int((pj.get("settings") or {}).get("short_episodes") or 1)))
        if P.is_original(pj):                                           # 原作から作る：本物は原作を見せ場と引きの所で区切って話数を決める。疑似は 2 話に区切ったことにする
            want, series = 2, True
        while len(pj["episodes"]) < want:
            P.add_episode(pj)
        if series:
            for e in pj["episodes"]:
                e["title_ja"] = e.get("title_ja") or f"（疑似）第 {e['n']} 話の題名"
                e["summary_ja"] = e.get("summary_ja") or (f"（疑似）原作の第 {e['n']} 章の範囲。" if P.is_original(pj) else f"（疑似）第 {e['n']} 話のあらすじ。主人公の夜が少しずつ変わる。")
                if not P.is_original(pj):                               # 原作の作品は反転の型を書かない
                    e["twist"] = e.get("twist") or P.TWIST_TYPES[(e["n"] - 1) % len(P.TWIST_TYPES)]
        write_script(pj["episodes"][0])
        run.emit("tool", f"書き込み: projects/{slug}/project.json")
        P.save(pj)
        checks(pj["episodes"][0]["id"], True)
        _mock_cli(run, ["autopilot", slug])
        run.emit("assistant", "済み")
        return True
    m = re.search(r"第 (\d+) 話の脚本を書いてください", prompt)
    if m:
        ep = next((e for e in pj.get("episodes") or [] if e.get("n") == int(m.group(1))), None)
        if ep is not None:
            write_script(ep)
            P.save(pj)
            run.emit("tool", f"書き込み: projects/{slug}/project.json")
            checks(ep["id"], ep is pj["episodes"][0])
        run.emit("assistant", "済み")
        return True
    if "まだ済んでいない確かめ" in prompt:
        m = re.search(r"第 (\d+) 話の脚本", prompt)
        ep = next((e for e in pj.get("episodes") or [] if m and e.get("n") == int(m.group(1))), (pj.get("episodes") or [{}])[0])
        checks(ep["id"], ep is pj["episodes"][0])
        run.emit("assistant", "済み")
        return True
    m = re.search(r"第 (\d+) 話の脚本を場面の書式に写してください", prompt)
    if m:                                                               # 原作の作品：脚本を場面に写す
        ep = next(e for e in pj.get("episodes") or [] if e.get("n") == int(m.group(1)))
        compose(ep["id"])
        run.emit("assistant", "済み")
        return True
    m = re.search(r"第 (\d+) 話の脚本を書き直してください", prompt)
    if m:                                                               # 原作の作品：関門で不合格・長さの外れ → 脚本を書き直す（疑似は 1 行足すだけ）
        ep = next(e for e in pj.get("episodes") or [] if e.get("n") == int(m.group(1)))
        f = JG_novel(slug, ep["id"])
        f.write_text(f.read_text(encoding="utf-8") + "（疑似）書き直した。\n", encoding="utf-8")
        run.emit("tool", f"書き込み: projects/{slug}/drafts/{f.name}")
        run.emit("assistant", "済み")
        return True
    m = re.search(r"第 (\d+) 話の行の秒の合計が", prompt)
    if m:                                                               # 長さの関門：行の秒を帯の真ん中にそろえる（疑似）
        ep = next(e for e in pj.get("episodes") or [] if e.get("n") == int(m.group(1)))
        lo, hi = P.length_band(pj)
        total = P.ep_line_total(ep) or 1
        for sc in ep.get("scenes") or []:
            for l in sc.get("lines") or []:
                l["sec"] = round(P.line_seconds(l) * (lo + hi) / 2 / total, 2)
        P.save(pj)
        run.emit("tool", f"書き込み: projects/{slug}/project.json")
        _mock_cli(run, ["sync-cuts", slug])
        run.emit("assistant", "済み")
        return True
    m = re.search(r"第 (\d+) 話の(制作の準備をしてください|ビートの長さが)", prompt)
    if m:                                                               # 制作の準備：場面を組む・素材の英文・配置・行の欄・ビート
        ep = next(e for e in pj.get("episodes") or [] if e.get("n") == int(m.group(1)))
        if m.group(2).startswith("制作の準備"):
            compose(ep["id"])
            pj.clear(); pj.update(P.load(slug))
            ep = next(e for e in pj.get("episodes") or [] if e.get("n") == int(m.group(1)))
        for a in pj["assets"]["characters"]:
            a.setdefault("appearance_ja", "20 代後半の会社員。紺のカーディガン")
            a["description_en"] = a.get("description_en") or "A Japanese woman in her late twenties, office worker, navy cardigan"
            a["voice_en"] = a.get("voice_en") or "A Japanese woman in her late twenties, a calm mid-range voice"
            a["name_en"] = a.get("name_en") or "Hero"
        for a in pj["assets"]["locations"]:
            a.setdefault("appearance_ja", "夜の小さなオフィス")
            a["description_en"] = a.get("description_en") or "a small Japanese office at night, desks with monitors"
            a["staging_en"] = a.get("staging_en") or "The desk stands by the window; the door is on the far side."
            a["anchors"] = a.get("anchors") or [{"id": "desk", "ja": "窓ぎわの机", "en": "the desk by the window"}]
            a["name_en"] = a.get("name_en") or "Office"
        nums = ["いち", "に", "さん", "よん", "ご", "ろく", "なな", "はち"]
        for sc in ep.get("scenes") or []:
            sc["blocking"] = {"mock_hero": "desk"}
            sc["blocking_en"] = "Hero sits at the desk by the window."
            k = 0
            for l in sc.get("lines") or []:
                if l.get("kind") == "line":
                    l.update(speech="ぎじのせりふ" + nums[k % 8] + "。", en="(mock line)", to="独り言", gaze="手元", tempo="平静", voice_en="calm, quiet", face_en="eyes lowered to the screen", sec=6)
                    k += 1
                else:
                    l.update(en="(mock action)", sec=2)
            sc["shot_breaks"] = [2 * i for i in range(1, len(sc.get("lines") or []) // 2)]   # 2 行（ト書き＋セリフ＝8 秒）で 1 ビート
        P.save(pj)
        run.emit("tool", f"書き込み: projects/{slug}/project.json")
        _mock_cli(run, ["sync-cuts", slug])
        run.emit("assistant", "済み")
        return True
    m = re.search(r"第 (\d+) 話を仕上げてください", prompt)
    if m:                                                               # 仕上げ：演出表と生成プロンプト
        ep = next(e for e in pj.get("episodes") or [] if e.get("n") == int(m.group(1)))
        for c in pj.get("cuts") or []:
            if c.get("episode") == ep["id"]:
                c["prompt_en"] = f"[0-{c.get('seconds', 8)}s · MCU, eye level · mock]\nOn screen: @mock_hero\nThe camera holds. @mock_hero sits at the desk and speaks quietly."
                c["prompt_en_stale"] = False
        P.save(pj)
        run.emit("tool", f"書き込み: projects/{slug}/project.json")
        run.emit("assistant", "済み")
        return True
    return False


def _mock_turn(run, prompt):
    slug = run.slug
    time.sleep(0.8)
    fake = P.PROJECTS_DIR / ".mock_assist_limit"                   # 試験用：このファイルがあれば AI の利用上限を再現する（中身＝上限の英語の文）
    if fake.exists():
        raise _hit_limit(fake.read_text(encoding="utf-8").strip() or "AI usage limit reached")
    run.emit("tool", f"読み込み: projects/{slug}/project.json")
    pj = P.load(slug)
    time.sleep(0.8)
    if P.is_flow2(pj) and _mock_flow2(run, pj, prompt):                # 新しい流れ：脚本だけ → 確かめ → 制作の準備 → 仕上げ を本物と同じ順で
        return
    if "[Motto Studio Shot]" in prompt and (not pj.get("cuts") or any(not e.get("scenes") for e in pj.get("episodes") or [])):   # 最初の依頼と「次の話を作る」（複数話）            # 疑似：Short＝脚本・素材・ビート・生成プロンプトまで書いて全自動を始める（本物は assist_prompt.md の全自動と同じ）
        _mock_short(run, pj, prompt)
        return
    if "公開用のタイトル・説明・タグを提案" in prompt:                 # 疑似：公開用の文の見本を書き込む（画面の流れの確認用）
        def _pub(pj):
            eps = pj.get("episodes") or []
            patch = {"app": {"title": "（疑似）" + (pj.get("title_ja") or "作品名"), "synopsis": "（疑似）主人公の立場と困りごと。最後に問い？", "genres": ["ドラマ"], "tags": ["見本"]},
                     "episodes": {e["id"]: {"youtube": {"title": f"（疑似）掴みの一文｜第 {e['n']} 話", "description": "（疑似）誰が・どこで・何に困るか。\n問い？\n#ショートドラマ #見本", "tags": ["ショートドラマ", "見本"]},
                                            "tiktok": {"caption": "（疑似）1 行目で状況。\n#ショートドラマ #見本"}, "instagram": {"caption": "（疑似）冒頭で完結。\n#ショートドラマ #見本"}} for e in eps},
                     "note": "（疑似応答）狙いの説明。別案：…／…"}
            P.merge_publish(pj, patch)
        P.update_fresh(slug, _pub)
        run.emit("tool", f"書き込み: projects/{slug}/project.json")
        run.emit("assistant", "（疑似応答）公開用のタイトル・説明・タグを書き込みました。設定タブで確認してください。投稿時に AI の申告を付けてください。")
        return
    if "[画面の状況: 全ビート一括動画生成" in prompt:                   # 全ビート一括動画生成：本物と同じ経路（verdict → サーバーの見張り）で疑似判定を出す
        m = re.search(r"ビート (\d+)(?:（番号 (\d+)）)? ?の版 v(\d+) を確認して", prompt)   # 呼び名は「（第 N 話の）ビート M（番号 K）」
        m2 = re.search(r"ビート (\d+)(?:（番号 (\d+)）)? ?の生成が", prompt)
        if m or m2:
            mm = m or m2; n = int(mm.group(2) or mm.group(1)); result = "ok" if m else "retry"
            att = int(((pj.get("unattended") or {}).get("cuts") or {}).get(str(n), {}).get("attempts") or 1)
            grade = None if result == "retry" else ("good" if LITE_MARK in prompt else ("usable" if att <= 1 else "good"))     # 疑似：lite は 2 段（良い）。full は 1 回目「使える」、2 回目から「良い」（3 段階の経路を通す）
            v = {"result": result, "grade": grade, "ver": int(m.group(3)) if m else None, "reason": ("（疑似）問題なし" if grade == "good" else "（疑似）小さな△あり") if m else "（疑似）プロンプトを直した", "at": P.now_iso()}
            def _fn(pj2):
                c2 = next((c for c in pj2.get("cuts") or [] if c.get("n") == n), None)       # 本物の verdict コマンドと同じく、版にも残す（工場の点はここを読む）
                vs = ((c2 or {}).get("video") or {}).get("versions") or []
                if v["ver"] and 0 < v["ver"] <= len(vs):
                    vs[v["ver"] - 1]["verdict"] = v
                u = pj2.get("unattended") or {}
                if str(n) in (u.get("cuts") or {}):
                    u["cuts"][str(n)]["verdict"] = v
            P.update_fresh(slug, _fn)
            flag = "--good" if grade == "good" else ("--ok" if grade == "usable" else "--retry")
            run.emit("tool", f"▶ 実行: python -m motto_studio verdict {slug} --cut {n} {flag}")
            run.emit("assistant", f"（疑似応答）ビート {n} を見ました。{'良い → この版で確定' if grade == 'good' else ('使える → この版で確定' if grade == 'usable' else 'プロンプトを直したので作り直します')}。")
            return
        if "通しで確認してください" in prompt:                             # 通し確認（疑似）：1 回だけ最初の OK ビートを作り直しに回してから --through-done
            u0 = pj.get("unattended") or {}
            first = next((int(k) for k, st in sorted((u0.get("cuts") or {}).items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 9999)
                          if st.get("status") == "ok" and int(st.get("attempts") or 0) <= 2), None)
            def _th(pj2):
                u = pj2.get("unattended") or {}
                if first is not None and str(first) in (u.get("cuts") or {}):
                    u["cuts"][str(first)]["verdict"] = {"result": "retry", "grade": None, "ver": None, "reason": "（疑似・通し）前後で服が違う", "at": P.now_iso()}
                if u.get("through") is not None:
                    u["through"].update(stage="done", note="（疑似）通し確認済み")
            P.update_fresh(slug, _th)
            if first is not None:
                run.emit("tool", f"▶ 実行: python -m motto_studio verdict {slug} --cut {first} --retry \"前後で服が違う\"")
            run.emit("tool", f"▶ 実行: python -m motto_studio verdict {slug} --through-done")
            run.emit("assistant", f"（疑似応答・通し確認）{'ビート ' + str(first) + ' を作り直しに回しました。' if first is not None else '食い違いはありません。'}")
            return
        run.emit("assistant", "（疑似応答・まとめ）\n" + prompt.split("\n", 1)[-1][:1500])
        return
    if _looks_real(pj):                                               # 疑似応答が本物の脚本を上書きしないように
        run.emit("assistant", "（疑似応答）この作品には本物の脚本・素材画像・動画があるので、疑似応答では書き換えません。疑似で試すなら新しい作品で、本物のアシストを使うなら `--mock` を外して起動してください。")
        return
    auto = "[全自動モード" in prompt
    ask_first = (not auto) and any(w in prompt for w in ("まだ書き込まず", "確認してください", "立ち位置"))            # 段階 1 の合図（全自動なら確認せず反映）
    confirm = auto or (not ask_first and any(w in prompt for w in ("この方向で", "進めて", "反映", "OK", "ok", "お願いします")))
    if ask_first or (not confirm and any(w in prompt for w in ("構想", "提案", "確認"))):          # 段階 1：書き込まずに立ち位置を提案して確認
        run.emit("assistant", "（疑似応答・まだ書き込みません）\n**こう受け取りました**：理不尽な相手に追い詰められる主人公を、味方の一手が救う物語。\n\n**立ち位置の提案**\n・ターゲット層：仕事で我慢している 20〜40 代。寝る前に 1 分でスッとしたい人が多い層です\n[[選択肢: ターゲット層はどの層にしますか | ★仕事で我慢している 20〜40 代 — 寝る前に 1 分でスッとしたい人が多い | 学生・若者 — バイト先の理不尽に置き換える | 子育て世代 — ママ友の話にする]]\n・ジャンルとトーン：スカッと × 職場ドラマ。笑いは入れず、静かな逆転\n・舞台：深夜のコンビニ（客が少なく緊張が際立つ）\n・コア感情：胸がすく\n・主人公と相手役：新人店員の視点。相手はカスハラ客\n・結末の味：痛快を勧めます。1 分で気持ちよく終われるためです\n[[選択肢: 結末の味はどれにしますか | ★痛快 — 店長の一手で客が引き下がる | 余韻 — 新人が黙って店を出る | どんでん返し — 客が本部の人間だった]]\n・ログライン案：\n　1. 怒鳴られっぱなしの新人を、店長が防犯カメラの一手で救う\n　2. 新人が自分で録画を突きつけ、初めて言い返す\n　3. 客の「常連」の正体が、店長の一言で崩れる\n\n[[選択肢: この立ち位置で進めてよいですか | ★この方向で進めて — 概要と設定を書き込みます | 調整したい — 直したい点を教えてください]]")
        return
    done = []
    block_words = ("概要", "提案", "全体", "ログライン", "設定", "人物", "キャラ", "登場", "舞台", "場所", "場面", "小道具", "アイテム", "脚本", "スクリプト", "台本")
    if any(w in prompt for w in ("概要", "提案", "全体", "ログライン", "設定")) or (confirm and not any(w in prompt for w in block_words)):   # 了解だけなら概要を反映
        pj["logline_ja"] = pj["logline_ja"] or "（疑似）理不尽に追い詰められた主人公が、最後の一手で立場を逆転させる。"
        pj["promise_ja"] = pj["promise_ja"] or "（疑似）最後の 10 秒で胸がすく逆転。"
        pj["synopsis_ja"] = pj["synopsis_ja"] or "（疑似）あらすじの例。ここに 3〜5 行のあらすじが入ります。"
        if not pj["settings"].get("genres"):
            pj["settings"]["genres"] = ["スカッと"]
        done.append("概要（ログライン・大きな期待・あらすじ）")
    if any(w in prompt for w in ("人物", "キャラ", "登場")):
        n = len(pj["assets"]["characters"]) + 1
        P.add_asset(pj, "characters", f"mock_char{n}", f"疑似人物{n}", "a calm Japanese woman in her 30s with shoulder-length black hair, in a grey office suit",
                    role_ja="主人公", voice_en="calm female Japanese voice", appearance_ja="身長:162cm\n頭身:7頭身\n人種:東アジア系\n体格:細身で姿勢がよい\n髪型:肩までの黒髪\n顔立ち:切れ長の目、薄い唇\n服装・小物:グレーのパンツスーツ、社員証", personality_ja="冷静で芯が強い、人前で泣かない、後輩に甘い")
        done.append(f"登場人物 @mock_char{n}")
    if any(w in prompt for w in ("舞台", "場所", "場面")):
        n = len(pj["assets"]["locations"]) + 1
        P.add_asset(pj, "locations", f"mock_loc{n}", f"疑似の舞台{n}", "a small Japanese office at night, desks with monitors, window blinds",
                    staging_en="The desk stands by the window; the door is on the far side.", appearance_ja="夜の小さなオフィス。窓ぎわに机")
        done.append(f"舞台 @mock_loc{n}")
    if any(w in prompt for w in ("小道具", "アイテム")):
        n = len(pj["assets"]["props"]) + 1
        P.add_asset(pj, "props", f"mock_prop{n}", f"疑似の小道具{n}", "a worn brown leather notebook", appearance_ja="使い込んだ茶色の革の手帳")
        done.append(f"小道具 @mock_prop{n}")
    if any(w in prompt for w in ("脚本", "スクリプト", "台本")):
        ep = pj.get("episodes") or [P.new_episode(pj, 1)]
        pj["episodes"] = ep
        ep[0]["title_ja"] = ep[0]["title_ja"] or "（疑似）第 1 話"
        ep[0]["scenes"] = [{"id": "s1", "location": "夜のオフィス", "setting": "INT NIGHT", "title": "（疑似）残業の夜", "cast": ["主人公"], "story": "主人公がひとり残業している。窓の外は雨。",
                            "lines": [{"kind": "action", "text": "机のライトだけが灯るオフィス。主人公がキーボードを叩く。", "sec": 3}, {"kind": "line", "char": "主人公", "direction": "ため息をついて", "text": "まだ、終わらない", "sec": 3},
                                      {"kind": "action", "text": "スマホが震える。画面を見て、手が止まる。", "sec": 3}, {"kind": "line", "char": "テロップ", "direction": "", "text": "その夜、すべてが変わった。", "sec": 3}], "shot_breaks": [2]}]
        done.append("第 1 話の脚本")
    if done:
        P.save(pj)
        run.emit("tool", f"書き込み: projects/{slug}/project.json")
        P.log_activity(slug, "アシストが書き換えた", f"projects/{slug}/project.json（疑似）" + (f"（依頼: {run.requester.get('name')}）" if run.requester else ""), user=run.requester, source="アシスト")
        run.emit("tool", f"▶ 実行: python -m motto_studio validate {slug}")
        time.sleep(0.5)
        run.emit("assistant", "（疑似応答）" + "、".join(done) + " を書きました。画面のタブで確認してください。\n\n次は「脚本を書いて」や「人物をもう 1 人考えて」と言ってください。")
    else:
        run.emit("assistant", "（疑似応答）はい、承知しました。「概要を提案して」「人物を考えて」「舞台を決めて」「小道具を考えて」「脚本を書いて」のどれかを送ると、疑似的に project.json を書き換えて画面に反映します。\n\n本物の AI と話すには、.env か管理画面の「供給元とモデル」で API キーを設定し、`--mock` なしで起動してください。")
