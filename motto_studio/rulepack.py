"""ルールパック：Shot の決まりを、作品の設定と段階から選んで 1 つの文にする。
rules/ のカード（① 全体 → ② 作り方＋動画生成モデル → ③ ジャンル（2 つまで）→ ④ 話数 → ⑤ ターゲット）から、段階（script／finish／review）に合う節だけを取り出す。
アシストはスキルを読まず、この文が指示書に入る（決まりを分けて持ち、生成を始めるときに合うものを選ぶ）"""
import json
import os
import random
import re

from pathlib import Path

from . import project as P

RULES_DIR = P.ROOT / "rules"
STAGES = {"script": "脚本", "finish": "仕上げ", "review": "確認"}      # 段階 → カードの節の名前

GENRES = ("スカッと", "大人の恋", "社長との恋", "溺愛", "やり直し", "正体を隠した実力者", "時代劇", "逆転・成り上がり", "家族の確執", "天才キッズ", "謎解き", "不思議", "終末", "コメディ")   # 新しく作る作品の 14 ジャンル（コメディは前のカードをそのまま使う）
GENRES_OLD = ("スカッと", "復讐", "恋愛", "コメディ", "感動", "サスペンス", "ミステリー", "ホラー", "青春")   # 前の 9 ジャンル（前の作品だけ。定義は rulepack_research_genre_taxonomy.md）
ALL_GENRES = GENRES + tuple(g for g in GENRES_OLD if g not in GENRES)   # カードがあるジャンルの全部
GENRE_ALIAS = {                                                          # 画面や古い作品のジャンル名 → カード（職場・家族・学園は舞台や題材なので、近いジャンルへ）
    "逆転": "スカッと", "スカッと・復讐": "スカッと", "職場": "スカッと", "ビジネス": "スカッと", "下剋上": "スカッと",
    "ラブコメ": ("恋愛", "コメディ"), "胸キュン": "恋愛", "BL": "恋愛", "純愛": "恋愛",
    "ギャグ": "コメディ", "家族": "感動", "ヒューマン": "感動", "泣ける": "感動", "感動・家族": "感動", "日常": "青春", "学園": "青春",
    "スリラー": "サスペンス", "推理": "ミステリー", "怪談": "ホラー", "サスペンス・ミステリー・ホラー": "サスペンス",
}
OLD_ONLY_ALIAS = {"復讐": "スカッと"}                                    # 今までの流れ（rules/20_genre）には復讐のカードが無いので、スカッとで読む（新しい流れは復讐のカード）
TARGETS = ("全年代", "若い世代", "大人", "シニア")                          # ⑤ の 4 区分（総務省・NHK・LINE の段差。rulepack_research_targets_sources.md）
TARGET_ALIAS = {"10 代": "若い世代", "10代": "若い世代", "20〜30 代": "若い世代", "20〜30代": "若い世代", "40〜50 代": "大人", "40〜50代": "大人",
                "60 代以上": "シニア", "60代以上": "シニア", "若い世代（10〜20 代）": "若い世代", "大人（30〜40 代）": "大人", "シニア（50 代以上）": "シニア"}


def genres_of(project):
    """作品のジャンル（カードの名前で、主・副の順に 2 つまで）"""
    out = []
    flow2 = P.is_flow2(project)
    for g in (project.get("settings") or {}).get("genres") or []:
        m = GENRE_ALIAS.get(str(g).strip(), str(g).strip())
        if m in OLD_ONLY_ALIAS and not flow2:                            # 今までの流れの作品は、復讐をスカッとのカードで読む（復讐を独立させる前の扱いのまま）
            m = OLD_ONLY_ALIAS[m]
        for x in (m if isinstance(m, tuple) else (m,)):
            if x in ALL_GENRES and x not in out:
                out.append(x)
    return out[:2]


def target_of(project):
    """作品のターゲット（カードの名前。無ければ全年代）"""
    t = str((project.get("settings") or {}).get("target_ja") or "全年代").strip()
    t = TARGET_ALIAS.get(t, t)
    return t if t in TARGETS else "全年代"


def series_of(project):
    """話数のカード：1話完結／15話／30話（15・30 は続きもの共通も付く。以前の 10・20 は 15・30 として扱う）"""
    n = str((project.get("settings") or {}).get("short_series") or "1")
    return "1話完結" if n == "1" else ("30話" if n in ("30", "20") else "15話")


def files_for(project):
    """読むカードのファイル（通る道の順）"""
    fs = [RULES_DIR / "00_common" / "脚本.md", RULES_DIR / "00_common" / "仕上げ.md", RULES_DIR / "00_common" / "確認.md",
          RULES_DIR / "10_shot" / "共通.md", RULES_DIR / "10_shot" / "カメラ技法.md",
          RULES_DIR / "10_shot" / "モデル_共通.md"]
    fs += [RULES_DIR / "20_genre" / f"{g}.md" for g in genres_of(project)]
    s = series_of(project)
    fs.append(RULES_DIR / "30_episodes" / f"{s}.md")
    if s == "30話":
        fs.insert(-1, RULES_DIR / "30_episodes" / "15話.md")
    if s != "1話完結":
        fs.append(RULES_DIR / "30_episodes" / "続きもの共通.md")
    fs.append(RULES_DIR / "40_target" / f"{target_of(project)}.md")
    return fs


VARIETY_FILE = RULES_DIR / "variety.json"
VARIETY_RECENT = 8                                                      # 同じジャンルの最近の作品をいくつ見て、使った選択肢を避けるか


def _variety_menu():
    try:
        return json.loads(VARIETY_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _recent_picks(genre, slug):
    """同じ主ジャンルの最近の作品で使った選択肢（軸 → 回数）"""
    rows = []
    for f in P.PROJECTS_DIR.glob("*/project.json"):
        if f.parent.name == slug:
            continue
        try:
            pj = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        v = (pj.get("settings") or {}).get("variety") or {}
        if v.get("genre") == genre:
            rows.append((v.get("at") or "", v.get("picks") or {}))
    used = {}
    for _, picks in sorted(rows, key=lambda r: r[0], reverse=True)[:VARIETY_RECENT]:   # 日時だけで並べる（同じ秒の作品があると選択肢の辞書どうしを比べて落ちた）
        for axis, name in picks.items():
            used.setdefault(axis, {})[name] = used.setdefault(axis, {}).get(name, 0) + 1
    return used


def pick_variety(project, avoid=(), seed=""):
    """主ジャンルの各軸から、最近の作品で使っていない（少ない）選択肢を選ぶ。スカッとは相手役に噛み合う主人公・舞台（fit）から。avoid＝同じ作品のほかの案で引いた型（話の型だけ見る）"""
    gs = genres_of(project)
    menu = _variety_menu()
    if not gs or gs[0] not in menu:
        return None
    g, m = gs[0], menu[gs[0]]
    if P.is_flow2(project) and not m.get("型"):                        # 新しい流れは話の型（新しいジャンル）だけを引く。前のジャンルの骨・組み合わせは使わない（決定 26）
        return None
    rnd = random.Random((project.get("slug") or "") + seed)
    used = _recent_picks(g, project.get("slug"))
    def choose(axis, names):
        cnt = used.get(axis, {})
        low = min(cnt.get(n, 0) for n in names)
        return rnd.choice([n for n in names if cnt.get(n, 0) == low])
    tgt = target_of(project)
    if m.get("型") and (P.is_flow2(project) or not m.get("レシピ")):   # 話の型（新しいジャンル。ショートドラマの定番の型 40 から）。スカッとの前の流れの作品はレシピのまま
        names = [x[0] for x in m["型"]]
        return {"genre": g, "picks": {"型": choose("型", [n for n in names if n not in avoid] or names)}, "at": P.now_iso()}
    if m.get("レシピ"):                                                 # 話の骨を引く：レシピ → その場のまとまり → 舞台・相手役・主人公。まとまりの中はどれを組んでも成り立つ
        avoid = ((m.get("target_avoid") or {}).get(tgt) or {}).get("主人公の立場") or []
        def heroes(s):
            return [h for h in s["主人公の立場"] if h not in avoid]
        recipes = [r for r in m["レシピ"] if any(heroes(s) for s in r["場"])]
        if not recipes:
            return None
        name = choose("レシピ", [x["名前"] for x in recipes])
        r = next(x for x in recipes if x["名前"] == name)
        sets = [s for s in r["場"] if heroes(s)]
        s = rnd.choice(sets)
        picks = {"レシピ": r["名前"], "舞台": choose("舞台", s["舞台"]), "相手役": choose("相手役", s["相手役"]), "主人公の立場": choose("主人公の立場", heroes(s))}
        return {"genre": g, "picks": picks, "at": P.now_iso()}
    picks = {}
    fit = m.get("fit") or {}
    order = [a for a in m if a not in ("fit", "target_avoid")]
    if fit:                                                            # 相手役を先に選び、主人公と舞台はそれに合うものから
        order.sort(key=lambda a: 0 if a == "相手役" else 1)
    for axis in order:
        names = [o[0] for o in m[axis]]
        if fit and picks.get("相手役") in fit and axis in fit[picks["相手役"]]:
            names = [n for n in names if n in fit[picks["相手役"]][axis]] or names
        avoid = ((m.get("target_avoid") or {}).get(tgt) or {}).get(axis) or []   # ターゲットに合わない選択肢（シニア向けに「52 歳のシングルマザーと小学生」ができた）
        names = [n for n in names if n not in avoid] or names
        picks[axis] = choose(axis, names)
    return {"genre": g, "picks": picks, "at": P.now_iso()}


def ensure_variety(slug):
    """新しい作品（まだ脚本の無い作品）に、組み合わせを選んで記録する（毎回同じパターンにならないように）。すでにある作品・脚本のある作品は変えない"""
    def f(pj):
        st = pj.setdefault("settings", {})
        if st.get("variety") or any(ep.get("scenes") for ep in pj.get("episodes") or []):
            return
        v = pick_variety(pj)
        if v:
            st["variety"] = v
    P.update_fresh(slug, f)


def variety_text(project):
    """指示書に入れる「この作品の組み合わせ」"""
    v = (project.get("settings") or {}).get("variety") or {}
    if not v.get("picks"):
        return ""
    m = _variety_menu().get(v.get("genre"), {})
    if v["picks"].get("型"):                                           # 話の型
        d = next((x[1] for x in m.get("型") or [] if x[0] == v["picks"]["型"]), "")
        return (f"### この作品の話の型（{v.get('genre')}。作品ごとに変える）\n"
                "構想に話の筋や設定の指定があれば構想のほうを使い、無ければこの型で書く。型は話の骨組みだけで、人物・名前・舞台・出来事・決め手・結末は下のカードに沿って自由に作る。"
                "型の時代や場が下の「この作品の世界」と食い違うときは、型のほうを使う。\n"
                f"- 型：{v['picks']['型']}（{d}）")
    r = next((x for x in m.get("レシピ") or [] if x["名前"] == v["picks"].get("レシピ")), None)
    if r:                                                               # 話の骨
        pk = v["picks"]
        return (f"### この作品の話の骨（{v.get('genre')}。作品ごとに変える）\n"
                "この骨で書く。芯・罰を決める人・罰はこのとおりにし、人物・名前・セリフ・細かい流れは自由に作る。"
                "名前（人物・店）は、ありがちな名前を避けて、この作品らしく付ける。\n"
                f"- 話の芯：{r['芯']}\n- 罰を決める人：{r['罰を決める人']}\n- 相手が受ける罰：{r['罰']}\n"
                f"- 舞台：{pk.get('舞台')}\n- 相手役：{pk.get('相手役')}\n- 主人公の立場：{pk.get('主人公の立場')}")
    desc = {(axis, o[0]): o[1] for axis, opts in m.items() if isinstance(opts, list) for o in opts if isinstance(o, list)}   # 軸の表だけ（話の骨に替えたジャンルの古い作品は、説明なしで名前だけ）
    lines = [f"- {axis}：{name}" + (f"（{desc[(axis, name)]}）" if desc.get((axis, name)) else "") for axis, name in v["picks"].items()]
    return (f"### この作品の組み合わせ（{v.get('genre')}。作品ごとに変える）\n"
            "この組み合わせで書く。ジャンルのカードや前の決まりにある例（パート・口癖を返す・本人の言葉が返る・人前で選ぶ・尽くしてきた人 など）は選択肢の一つで、ここで選んだものが優先。"
            "名前（人物・店）も、ありがちな名前（氷室・真壁・春江 など）を避けて、この作品らしく付ける。"
            "項目は 1 本の話にまとめる材料：決め手は 1 つ、罰はその結果。全部を別々の出来事にしない。構成の型と決め手が合わないときは、決め手を優先して構成を寄せる（詰め込んで話が分からなくなった）。"
            "組み合わせより、初見の人に分かりやすいことを優先する。噛み合わない項目は無理に入れず、噛み合う形に変えてよい（関係を重ねたり、場に合わない商売を持ち込んだりしない）。\n" + "\n".join(lines))


def _section(text, name):
    """カードの `## 名前` の節だけを返す（無ければ空）。見出しと本文はそのまま"""
    m = re.search(rf"^## {re.escape(name)}\s*$(.*?)(?=^## |\Z)", text, re.S | re.M)
    return m.group(1).strip() if m else ""


def route_text(project):
    """通る道の 1 行（画面と依頼文に出す）"""
    gs = genres_of(project)
    return "全体 → " + "Shot" + " → " + ("・".join(gs) if gs else "ジャンル指定なし") + " → " + series_of(project) + " → " + target_of(project)


SKILLS_DIR = P.ROOT / "templates" / "skills"
TEMPLATES_DIR = P.ROOT / "templates"


def skill_files_for(project, stage):
    """前の仕組みで段階ごとに読んでいた決まりの全文（前の仕組みの中身を今の仕組みに当てはめて使う）。
    元のファイルをそのまま読む（写しは作らない。Drama Studio と同じファイルなので、直すのは 1 か所）"""
    sk = lambda n: SKILLS_DIR / n / "SKILL.md"
    fs = {"script": [sk("story-craft"), sk("genre-playbook"), sk("script-rules")],
          "finish": [sk("directing"), sk("video-prompt-rules"), sk("camera-grammar"), TEMPLATES_DIR / "assist_prompt_camera_lab.md"],
          "review": [TEMPLATES_DIR / "assist_prompt_camera_lab.md"]}.get(stage, [])   # review スキルの全文は確認の指示書（assist.system_prompt_review）が先頭に入れている
    fs = list(fs)
    fs.append(TEMPLATES_DIR / "assist_prompt_shot.md")                  # 旧 Shot の共通の流れ（どの段階でも付いていた）
    return fs


def _strip_front(text):
    return re.sub(r"\A---\n.*?\n---\n", "", text, count=1, flags=re.S).strip()


def build(project, stage):
    """段階（script／finish／review）に合う節を、通る道の順に 1 つの文にする。続けて、前の仕組みでその段階に読んでいた決まりの全文。新しい流れの作品は build2"""
    if P.is_flow2(project):
        return build2(project, stage)
    sec = STAGES.get(stage)
    if not sec:
        return ""
    parts = [f"通る道：{route_text(project)}（段階：{sec}）。ジャンルが 2 つのときは先のカード（主）が優先し、後のカード（副）は口調と見せ方を足す。"]
    vt = variety_text(project)
    if vt:
        parts.append(vt)
    for f in files_for(project):
        if not f.exists():
            continue
        text = f.read_text(encoding="utf-8")
        body = _section(text, sec)
        if not body:
            continue
        title = text.splitlines()[0].lstrip("# ").strip()
        parts.append(f"### {title}\n{body}")
    skills = [f for f in skill_files_for(project, stage) if f.exists()]
    if skills:
        parts.append("## 前の決まり（この段階で読んでいたスキルの全文）\n"
                     "上のカードと同じく守る。カードと食い違うときはカードが優先。"
                     "スキルの中の「Read する」「スキルを読む」は、ここに全文があるので読まなくてよい。Film Studio・長編だけの節は、この作品では使わない。")
        for f in skills:
            body = _strip_front(f.read_text(encoding="utf-8"))
            if f.parent.name == "genre-playbook":
                body = _playbook_for(body, project)
            parts.append(f"### {f.parent.name if f.name == 'SKILL.md' else f.name}\n" + body)
    ext = RULES_DIR / "external" / "screenwriting.md"
    trial = _trial_skill(project) if stage == "script" else None
    if trial:
        parts.append(trial)
    elif stage == "script" and ext.exists():                             # 外部の脚本術（3 つの公開スキルを試して一番良かったもの）
        parts.append(ext.read_text(encoding="utf-8"))
    return "\n\n".join(parts)


PLAYBOOK_GENRE = {"1": {"スカッと", "やり直し", "正体を隠した実力者", "逆転・成り上がり", "時代劇"}, "2": {"恋愛", "青春", "大人の恋", "社長との恋", "溺愛"}, "3": {"サスペンス", "ミステリー", "ホラー", "謎解き", "不思議", "終末"}, "4": {"感動", "青春", "家族の確執", "天才キッズ"}, "5": {"コメディ"}, "6": set()}   # genre-playbook のジャンル別の節 → 使うジャンル（節の見出しの「青春・ホラー→近い節」の対応のとおり）


def _playbook_for(body, project):
    """genre-playbook から、選んでいないジャンルの節（§1〜§6）を外す（
    恋愛の作品にスカッとの型まで入れない。共通の §0・§0.5・§7・§8 は残す）"""
    gs = set(genres_of(project))
    out = []
    for chunk in re.split(r"(?m)^(?=## )", body):
        m = re.match(r"## (\d+)\. ", chunk)
        if m and m.group(1) in PLAYBOOK_GENRE and not (PLAYBOOK_GENRE[m.group(1)] & gs):
            continue
        out.append(chunk)
    return "".join(out).strip()


def _trial_skill(project):
    """試験の作品だけ：外部の公開スキルの文章を脚本の段階に足す。
    開発の環境変数 MOTTO_TRIAL_SKILLS_DIR があり、作品の settings.trial_skill がそのフォルダの <名前>.md を指すときだけ。ふだんは環境変数が無いので何もしない"""
    d = os.environ.get("MOTTO_TRIAL_SKILLS_DIR") or (str(P.ROOT / ".trial_skills") if os.environ.get("MOTTO_DEV") == "1" else "")   # 開発の本物（dev_real.sh が MOTTO_DEV=1）では作業フォルダの .trial_skills/
    name = ((project.get("settings") or {}).get("trial_skill") or "").strip()
    if not d or not name or not re.fullmatch(r"[a-z0-9_-]+", name):
        return None
    f = Path(d) / f"{name}.md"
    return f.read_text(encoding="utf-8") if f.exists() else None


# ---------------------------------------------------------------- 新しい流れ
# 脚本段階は rules/脚本/、制作段階（制作の準備・仕上げ・確認）は rules/制作/ のカードだけを読む。前の決まり（スキル）・外部の脚本術・話の骨のくじは入れない

SCRIPT_DIR = RULES_DIR / "脚本"
PROD_DIR = RULES_DIR / "制作"
STAGES2 = {"script": "脚本段階", "prep": "制作段階（制作の準備）", "finish": "制作段階（仕上げ）", "review": "制作段階（確認）"}
INSERTED_RE = re.compile(r"\n?<inserted>.*?</inserted>\n?", re.S)
META_RE = re.compile(r"^- (キー|画面の名前|並び|選べる|実写): .*\n", re.M)


WORLDS_FILE = RULES_DIR / "世界観.json"                                    # 世界観のくじの一覧
WORLD_FIT_SHARE = 0.7                                                   # 主のジャンルが「特に合う」世界から引く割合（残りは合わない世界を除いた全部から＝意外な組み合わせ）
WORLD_RECENT = 60                                                       # 同じ主ジャンルの最近の作品をいくつ見て、使った世界を避けるか
WORLD_GENRE = {"大人の恋": "恋愛", "社長との恋": "恋愛", "溺愛": "恋愛", "やり直し": "復讐", "正体を隠した実力者": "スカッと", "時代劇": None,
               "逆転・成り上がり": "スカッと", "家族の確執": "感動", "天才キッズ": "感動", "謎解き": "ミステリー", "不思議": "ホラー", "終末": "サスペンス"}   # 新しいジャンル → 世界観の一覧の合う・合わないを見る前のジャンル（一覧は前の名前で付いている）。時代劇は今の世界観に合わないので引かない


def worlds():
    try:
        return json.loads(WORLDS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def pick_world(project, avoid=(), seed=""):
    """世界観のくじ：主のジャンルに合わない世界を除き、7 割は特に合う世界から、3 割は全部から。その中で、同じ主ジャンルの最近の作品で使った回数がいちばん少ない世界を選ぶ。avoid＝同じ作品のほかの案で引いた世界"""
    ws = worlds()
    g = (genres_of(project) or [None])[0]
    if g in WORLD_GENRE and not WORLD_GENRE[g]:
        return None
    wg = WORLD_GENRE.get(g, g)                                          # 合う・合わないは前のジャンルの名前で見る（使った回数は新しいジャンルで数える）
    ok = [w for w in ws if wg not in (w.get("ng") or []) and w.get("name") not in avoid]
    if not ok:
        return None
    rnd = random.Random((project.get("slug") or "") + ":world" + seed)
    fit = [w for w in ok if wg in (w.get("fit") or [])]
    pool = fit if fit and rnd.random() < WORLD_FIT_SHARE else ok
    used = {}
    rows = []
    for f in P.PROJECTS_DIR.glob("*/project.json"):
        if f.parent.name == project.get("slug"):
            continue
        try:
            q = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        w = (q.get("settings") or {}).get("world") or {}
        if w.get("name") and (genres_of(q) or [None])[0] == g:
            rows.append((w.get("at") or "", w["name"]))
    for _, name in sorted(rows, reverse=True)[:WORLD_RECENT]:
        used[name] = used.get(name, 0) + 1
    low = min(used.get(w["name"], 0) for w in pool)
    return rnd.choice([w for w in pool if used.get(w["name"], 0) == low])


OPTION_KEYS = tuple("abcdef")                                           # 最初の依頼の 6 案（drafts/outline_ep1_a.md 〜 _f.md。judge.FIRST_PICK_KEYS と同じ）


def ensure_options(slug):
    """新しい流れの作品の最初の依頼で、案 a〜f ごとに世界観と話の型のくじを引き、互いに重ならないように settings.options に記録する（話の型が 6 つ未満のジャンルは型が重なる）。
    選ばれた案のくじは pick-outline が settings.world・variety に入れる（adopt_option）。すでに引いた作品・世界を決めた作品・脚本のある作品は変えない
    （くじ 1 組を案どうしで共有すると、どの案も同じ人物・同じ舞台の話になる）"""
    def f(pj):
        st = pj.setdefault("settings", {})
        if st.get("options") or st.get("world") or any(ep.get("scenes") for ep in pj.get("episodes") or []):
            return
        opts, ws, ks = {}, [], []
        for k in OPTION_KEYS:
            w = pick_world(pj, avoid=ws, seed=":" + k)
            v = pick_variety(pj, avoid=ks, seed=":" + k)
            if w:
                ws.append(w["name"])
            if v and v["picks"].get("型"):
                ks.append(v["picks"]["型"])
            opts[k] = {"world": {"name": w["name"], "at": P.now_iso()} if w else None, "variety": v}
        if any(o["world"] or o["variety"] for o in opts.values()):
            st["options"] = opts
    P.update_fresh(slug, f)


def adopt_option(slug, key):
    """選ばれた案のくじを、作品の世界観と話の型にする（このあとの話と制作段階はこれを読む）"""
    def f(pj):
        st = pj.setdefault("settings", {})
        o = (st.get("options") or {}).get(key)
        if not o or st.get("world"):
            return
        if o.get("world"):
            st["world"] = o["world"]
        if o.get("variety"):
            st["variety"] = o["variety"]
        st["options_picked"] = key
    P.update_fresh(slug, f)


def options_text(project):
    """指示書に入れる「6 案それぞれの世界と話の型」（作品の世界がまだ決まっていない最初の依頼だけ）"""
    st = project.get("settings") or {}
    opts = st.get("options") or {}
    if st.get("world") or not opts:
        return ""
    out = ["### 6 案それぞれの世界と話の型（くじで選んだもの。案ごとに違う）",
           "大筋の案 a〜f は、それぞれ下の自分の世界と話の型で書く。構想に舞台や仕事の場の指定があれば、構想のほうを使い、くじの世界は使わない。構想に話の筋や設定の指定があれば構想のほうを使い、無ければ話の型で書く。"
           "話の大きさ（懸かるもの・相手役の立場）は下のカードで決め、世界の中だけに収めない。型は話の骨組みだけで、人物・名前・舞台・出来事・決め手・結末は下のカードに沿って自由に作る。型の時代や場が世界と食い違うときは、型のほうを使う。"]
    menu = _variety_menu()
    for k in OPTION_KEYS:
        o = opts.get(k) or {}
        w = next((x for x in worlds() if x.get("name") == ((o.get("world") or {}).get("name"))), None)
        v = o.get("variety") or {}
        t = (v.get("picks") or {}).get("型")
        d = next((x[1] for x in (menu.get(v.get("genre"), {}).get("型") or []) if x[0] == t), "") if t else ""
        out.append(f"- 案 {k}：" + (f"世界＝{w['name']}（{w.get('look') or ''}）" if w else "世界＝指定なし") + (f"／話の型＝{t}（{d}）" if t else ""))
    return "\n".join(out)


def world_text(project):
    """指示書に入れる「この作品の世界」（くじで選んだ世界の様子と決まり）。くじはジャンルしか見ないので、構想の舞台の指定を優先させる（構想とくじの舞台が食い違うと、両方を混ぜた話になる）"""
    name = ((project.get("settings") or {}).get("world") or {}).get("name")
    w = next((x for x in worlds() if x.get("name") == name), None)
    if not w:
        return ""
    return ("### この作品の世界（くじで選んだもの。作品ごとに変わる）\n"
            "構想に舞台や仕事の場の指定があれば、構想のほうを使い、くじの世界は使わない。指定が無ければ、くじの世界を主人公の暮らしや仕事の場として使う。話の大きさ（懸かるもの・相手役の立場）は下のカードで決め、この世界の中だけに収めない。人物・対立・決め手・結末は、下のカードに沿って作る。\n"
            f"- 世界：{w['name']}\n- 様子：{w.get('look') or ''}\n")   # 世界の決まり（法律・制度の事実）は渡さない（決まりが決め手になり「契約書の第九条で解除」のような分からない話になる。データには残す）


def length_free(project):
    """1 話の長さを決めず、脚本は長さの指定なしで書き、制作の準備で長さを決める（新しい流れの Shot の既定。中身は P.length_free）"""
    return P.length_free(project)


def minutes_of(project):
    """1 話の分数のカード（1〜5 分。作品の 1 話の長さ target_seconds から）"""
    sec = float((project.get("settings") or {}).get("target_seconds") or 120)
    return max(1, min(5, int(round(sec / 60))))


def minutes_card(project):
    """1 話の分数のカードの名前（ファイル名）。1 話 2 分 30 秒（150 秒）の作品は専用のカード、ほかは 1〜5 分のカード
    （150 秒の作品に 2 分のカードが当たらないように）"""
    sec = float((project.get("settings") or {}).get("target_seconds") or 120)
    return "2分30秒" if 140 <= sec <= 160 else f"{minutes_of(project)}分"


def style_card(project):
    """作品のスタイルのカード（style.art_style のキーで探す。無ければ写実）"""
    key = ((project.get("style") or {}).get("art_style") or "cinematic").strip()
    fallback = None
    for f in sorted((PROD_DIR / "スタイル").glob("*.md")):
        m = re.search(r"^- キー: (.+)$", f.read_text(encoding="utf-8"), re.M)
        k = m.group(1).strip() if m else ""
        if k == key:
            return f
        if k == "cinematic":
            fallback = f
    return fallback


def screen_of(project):
    """画面のカードの名前：縦（9:16）か横（16:9。原作から作る作品で選べる）"""
    return "横" if P.aspect_of(project) == "16:9" else "縦"


def files_for2(project, stage):
    """新しい流れで読むカード（優先の高い順に近い並び：共通 → 動画生成モデル → スタイル → 画面 → ジャンル（主・副）→ 話数 → 1 話の分数 → ターゲット）"""
    base = SCRIPT_DIR if stage == "script" else PROD_DIR
    fs = [base / "共通.md"]
    if stage != "script":
        fs += [PROD_DIR / "動画生成モデル" / "共通.md", style_card(project), PROD_DIR / "画面" / f"{screen_of(project)}.md"]
    if P.is_original(project):                                           # 原作から作る（原作どおり。ジャンルを決めるとぶれる）：ジャンル・話数・ターゲットのカードは使わない
        fs.append(base / "原作.md")                                      # 脚本段階は全話の設計と各話の脚本、制作段階（写す・準備・仕上げ・確認）は脚本を映す決まり
        fs.append(base / "話数" / "続きもの共通.md")                    # 話の区切り（見せ場と引き）と話のつなぎ目は内容で決める（外すと量の目安だけで区切り、主人公の出ない第 1 話ができる）
        if not length_free(project) and stage == "script":             # 原作の作品の分数は脚本の量の目安（脚本段階）。制作の長さは全自動の長さの関門が数える
            fs.append(base / "1話の分数" / f"{minutes_card(project)}.md")
        return fs
    fs += [base / "ジャンル" / f"{g}.md" for g in genres_of(project)]
    s = series_of(project)
    fs.append(base / "話数" / f"{s}.md")
    if s == "30話":
        fs.append(base / "話数" / "15話.md")
    if s != "1話完結":
        fs.append(base / "話数" / "続きもの共通.md")
    if not length_free(project):                                         # 長さを決めない試し（settings.length_free）は 1 話の分数のカードを入れない
        fs.append(base / "1話の分数" / f"{minutes_card(project)}.md")
    fs.append(base / "ターゲット" / f"{target_of(project)}.md")
    return [f for f in fs if f]


ORIG_SKIP = "〔原作外〕"                                               # この印のある行は、原作から作る作品には渡さない（原作を映像にするときの障害になる決まり）
ORIG_ONLY = "〔原作だけ〕"                                             # この印のある行は、原作から作る作品にだけ渡す


FAITHFUL_ONLY = "〔忠実だけ〕"                                         # 原作の作品で、原作どおり（adapt_mode faithful）のときだけ渡す行
ADAPT_ONLY = "〔核抽出だけ〕"                                            # 原作の作品で、核抽出の改編（adapt_mode core）のときだけ渡す行


def card_text(path, original=False, adapted=False):
    """AI に渡すカードの本文：プログラムが差し込む英文（<inserted>）とスタイルの見出しの行（キー・画面の名前・並び・選べる）は外す。
    original＝原作から作る作品：〔原作外〕の行を外す。それ以外は〔原作だけ〕の行を外す（残す行の印は消す）。
    原作の作品は、adapted（核抽出）なら〔忠実だけ〕の行を、そうでなければ〔核抽出だけ〕の行を外す"""
    drop, keep = ([ORIG_SKIP, ADAPT_ONLY if not adapted else FAITHFUL_ONLY], [ORIG_ONLY, FAITHFUL_ONLY if not adapted else ADAPT_ONLY]) if original else ([ORIG_ONLY], [ORIG_SKIP])
    text = META_RE.sub("", INSERTED_RE.sub("\n", path.read_text(encoding="utf-8")))
    lines = [ln for ln in text.split("\n") if not any(d in ln for d in drop)]
    if not original:
        lines = [ln for ln in lines if FAITHFUL_ONLY not in ln and ADAPT_ONLY not in ln]
    for k in keep:
        lines = [ln.replace(k, "") for ln in lines]
    return "\n".join(lines).strip()


def route_text2(project, stage):
    gs = genres_of(project)
    head = ("脚本共通" if stage == "script" else "制作共通 → " + "動画生成モデル" + " → スタイル → " + screen_of(project))
    if P.is_original(project):
        return head + (" → 原作（芯を残す改編）" if P.is_adapted(project) else " → 原作") + " → 続きもの共通" + ("" if length_free(project) else f" → {minutes_card(project)}")
    return head + " → " + ("・".join(gs) if gs else "ジャンル指定なし") + " → " + series_of(project) + ("" if length_free(project) else f" → {minutes_card(project)}") + " → " + target_of(project)   # 長さを決めない作品は 1 話の分数のカードを読まない


def build2(project, stage):
    """新しい流れの指示書に入れる決まり（カードだけ。段階 script＝脚本段階、prep／finish／review＝制作段階）"""
    if stage not in STAGES2:
        return ""
    orig = P.is_original(project)
    parts = [f"通る道：{route_text2(project, stage)}（{STAGES2[stage]}）。カードは下の順に並ぶ。"
             + (("食い違うときは、共通カードの禁止（taboo）と描けないこと（limits） ＞ 原作のカード ＞ 共通カードのほかの決まり ＞ 続きもの共通 ＞ 1 話の分数 の順に従う。" if orig and stage == "script" else
                 "食い違うときは、制作共通カードの limits・taboo と動画生成モデルのカード ＞ 原作のカード ＞ 制作共通カードのほかの決まり ＞ 続きもの共通 ＞ 1 話の分数 の順に従う。スタイルは画風だけ、画面は構図の土台だけを持つ。" if orig else
                 "食い違うときは、共通カードの禁止（taboo） ＞ ジャンル（主 ＞ 副） ＞ 話数 ＞ 1 話の分数 ＞ ターゲット の順に従う。シーン・人物・大きな反転の数などの分量は 1 話の分数のカードに従う。")
                if stage == "script" or orig else
                "食い違うときは、制作共通カードの limits・taboo と動画生成モデルのカード ＞ ジャンル（主 ＞ 副） ＞ 話数 ＞ 1 話の分数 ＞ ターゲット の順に従う。スタイルは画風だけ、画面は構図の土台だけを持つ。")]
    wt = "" if orig else world_text(project)                            # 原作の作品は世界観・話の型のくじを使わない（原作どおり）
    if wt:
        parts.append(wt)
    vt = variety_text(project) if stage == "script" and not orig else ""   # 話の型（新しいジャンルだけ。脚本段階で）
    if vt:
        parts.append(vt)
    ot = options_text(project) if stage == "script" and not orig else ""   # 最初の依頼：6 案それぞれのくじ（世界がまだ決まっていないときだけ）
    if ot:
        parts.append(ot)
    for f in files_for2(project, stage):
        if f.exists():
            parts.append(card_text(f, orig, P.is_adapted(project)))
    if stage not in ("script", "review") and P.camera_lab(project):   # 確認は撮り方を選び直さないので辞典を入れない（確認のたびに読み直す指示書を軽くする）
        lab = SKILLS_DIR / "camera-lab" / "SKILL.md"
        if lab.exists():
            parts.append("## 映画の技法の辞典（撮り方を選ぶときの一覧。どれも選んでよい）\n" + _strip_front(lab.read_text(encoding="utf-8")))
    return "\n\n".join(parts)


def check2(project, stage):
    """新しい流れの点検：入るはずのカードがあり、XML として読めるか（無ければ理由の一覧）"""
    import xml.etree.ElementTree as ET
    out = []
    for f in files_for2(project, stage):
        if not f.exists():
            out.append(f"カードが無い：{f.relative_to(P.ROOT)}")
            continue
        try:
            ET.fromstring(f.read_text(encoding="utf-8").replace("&", "&amp;"))
        except ET.ParseError as e:
            out.append(f"カードが XML として読めない：{f.relative_to(P.ROOT)}（{e}）")
    if not genres_of(project) and not P.is_original(project):         # 原作の作品はジャンルを決めない
        out.append("ジャンルが決まっていない（settings.genres）")
    return out


def check(project, stage):
    """点検：段階ごとに入っているべきカードが入っているか（無ければ理由の一覧）。preflight と画面用"""
    if P.is_flow2(project):
        return check2(project, stage)
    missing = []
    for f in files_for(project):
        if not f.exists():
            missing.append(f"カードが無い：{f.relative_to(P.ROOT)}")
    sec = STAGES.get(stage)
    if sec:
        for must in (RULES_DIR / "00_common" / f"{sec}.md",):
            if must.exists() and not _section(must.read_text(encoding="utf-8"), sec):
                missing.append(f"節が無い：{must.name} の ## {sec}")
    if stage in ("script", "finish") and not genres_of(project):
        missing.append("ジャンルが決まっていない（settings.genres）")
    return missing
