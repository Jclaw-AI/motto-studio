"""作品設定の選択肢（アートスタイル・ジャンル・定番展開・言語・年齢・尺）。画面・アシスト・スキルで同じ表を使う"""
import re
from pathlib import Path

# アートスタイル：key → 日本語名・全プロンプトの先頭に付く英語の画風文
ART_STYLES = []                                       # スタイルの選択肢（rules/制作/スタイル/*.md のカードから読む。下の _load_styles）

GENRES = ["スカッと", "感動", "ホラー", "恋愛", "コメディ", "サスペンス", "ミステリー", "復讐", "ファンタジー", "SF", "日常", "青春", "家族", "ヒューマン", "職場", "ビジネス", "学園", "時代劇"]

TROPES = ["どんでん返し", "因果応報", "身分を隠した実力者", "見下されていた主人公の逆転", "再会", "秘密の正体", "契約結婚", "記憶喪失", "タイムループ", "入れ替わり", "余命宣告", "証拠映像で決着", "最後の一言で救われる", "すれ違い", "三角関係", "師弟", "裏切り", "成り上がり"]

LANGUAGES = [
    {"key": "ja", "ja": "日本語"}, {"key": "en", "ja": "英語"}, {"key": "zh", "ja": "中国語"}, {"key": "ko", "ja": "韓国語"},
    {"key": "es", "ja": "スペイン語"}, {"key": "fr", "ja": "フランス語"}, {"key": "de", "ja": "ドイツ語"}, {"key": "pt", "ja": "ポルトガル語"},
]

AGE_RATINGS = [
    {"key": "all", "ja": "全年齢", "note": "誰が見ても大丈夫な内容"},
    {"key": "12", "ja": "12 歳以上", "note": "軽い口論・恋愛・ホラー演出まで"},
    {"key": "15", "ja": "15 歳以上", "note": "強い対立・怖い描写。暴力・流血の直接描写は生成側で止まりやすい"},
    {"key": "18", "ja": "18 歳以上", "note": "成人向けの示唆。性的・過激な直接描写は生成モデルのモデレーションで作れない"},
]

GENRE_TEMPO = {                                       # ジャンル → 話す速さ・ビートの詰め方
    "スカッと": "fast", "復讐": "fast", "コメディ": "fast", "サスペンス": "fast", "職場": "fast", "ビジネス": "fast",
    "感動": "normal", "恋愛": "normal", "家族": "normal", "ヒューマン": "normal", "日常": "normal", "青春": "normal",
    "ホラー": "normal", "ミステリー": "normal", "ファンタジー": "normal", "SF": "normal", "学園": "normal", "時代劇": "normal",
    "正体を隠した実力者": "fast", "逆転・成り上がり": "fast", "やり直し": "fast", "大人の恋": "normal", "社長との恋": "normal", "溺愛": "normal",   # 新しい 13 ジャンル
    "家族の確執": "normal", "天才キッズ": "normal", "謎解き": "normal", "不思議": "normal", "終末": "fast",
}
TEMPO_JA = {"fast": "展開が速い（スカッと系：セリフ 8〜12 文字、1 ビート 4〜6 秒に 2 本、余り 0.5 秒以内）",   # 話す速さは行ごとの tempo（基本は平静）で決める。ここは展開の詰め方だけ
            "normal": "普通（セリフ 15 文字目安、山場に 1 拍）"}


def genre_tempo(genres):
    """作品のジャンルからテンポを決める（1 つでも fast なら fast）"""
    return "fast" if any(GENRE_TEMPO.get(g) == "fast" for g in (genres or [])) else "normal"


EPISODE_LENGTHS = [30, 60, 90, 120, 180]              # 1 エピソードの尺（秒）の候補

EPISODE_MODES = [{"key": "single", "ja": "1 話完結"}, {"key": "multi", "ja": "連続もの（複数エピソード）"}]

ASPECT_RATIOS = [{"key": "9:16", "ja": "9:16 縦型（スマホ）", "enabled": True},
                 {"key": "16:9", "ja": "16:9 横型（長編）", "enabled": True},
                 {"key": "1:1", "ja": "1:1 正方形（今後対応）", "enabled": False}]


# 素材シート用の画風（縦型・浅い被写界深度などカット向けの語を含めない）。key はアートスタイルと同じ
SHEET_STYLES = {}                                 # rules/制作/スタイル/*.md から読む


# 舞台シート用（場所の写真。人物の語を入れない）
SHEET_STYLES_LOCATION = {}                                 # rules/制作/スタイル/*.md から読む
# 小道具シート用（白背景の物撮り）
SHEET_STYLES_PROP = {}                                 # rules/制作/スタイル/*.md から読む


# 日本のドラマの見え方（日本の視聴者向けに、日本のドラマや映画のカメラワークと雰囲気に寄せる）
# テレビ風＝明るく影が少ない・背景まで見える・素直な放送の色（民放・朝ドラ・縦型の青春／恋愛）
# 映画風＝窓の拡散光か天井の光・低彩度でやや青か灰色寄り（是枝・濱口・深夜／配信ドラマ）
JP_LOOKS = {}                                         # 写実の動画の見え方（tv／film）。rules/制作/スタイル/写実.md から読む
LOOK_JA = {"tv": "テレビ風（明るく影が少ない・背景まで見える・素直な色）", "film": "映画風（窓の光か天井の光・低彩度でやや青か灰色寄り）"}
GENRE_LOOK = {                                        # ジャンル → 見え方（設定は増やさずジャンルから自動で決める）
    "スカッと": "tv", "コメディ": "tv", "恋愛": "tv", "青春": "tv", "学園": "tv", "日常": "tv", "職場": "tv", "ビジネス": "tv", "復讐": "tv",
    "感動": "film", "家族": "film", "ヒューマン": "film", "サスペンス": "film", "ミステリー": "film", "ホラー": "film", "時代劇": "film",
    "ファンタジー": "film", "SF": "film",
    "正体を隠した実力者": "tv", "逆転・成り上がり": "tv", "大人の恋": "tv", "社長との恋": "tv", "溺愛": "tv", "天才キッズ": "tv",   # 新しい 13 ジャンル
    "やり直し": "film", "家族の確執": "film", "謎解き": "film", "不思議": "film", "終末": "film",
}


def genre_look(genres):
    """作品のジャンルから見え方を決める（最初に書いたジャンル＝主のジャンルで決める。無ければテレビ風）"""
    for g in genres or []:
        if g in GENRE_LOOK:
            return GENRE_LOOK[g]
    return "tv"


# 動画プロンプトの画風の文（アートスタイル別）。写実の 4 つは日本の実写ドラマを指定する（以前は「Theatrical film reference … DaVinci grading」で日本の指定が無かった）
VIDEO_STYLES = {}                                 # rules/制作/スタイル/*.md から読む


STYLE_DIR = Path(__file__).resolve().parent.parent / "rules" / "制作" / "スタイル"   # スタイルのカード
_STYLE_SEC = {"画像": None, "人物の素材シート": SHEET_STYLES, "舞台の素材シート": SHEET_STYLES_LOCATION, "小道具の素材シート": SHEET_STYLES_PROP, "動画": VIDEO_STYLES}


STYLE_LIVE = {}                                                      # スタイル → 実写か（カードの「- 実写:」）


def is_live(key):
    """実写のスタイルか（不明・未設定は写実＝実写）"""
    return STYLE_LIVE.get(key or "cinematic", True)


def _load_styles():
    """スタイルのカード（rules/制作/スタイル/*.md）の「プログラムが差し込む文」を読み、ART_STYLES・SHEET_STYLES*・VIDEO_STYLES・JP_LOOKS を作る。
    文はカードだけに置く（同じ文をプログラムに持たない）。カードの「- キー:」「- 画面の名前:」「- 並び:」と「### 見出し」の次の 1 行が文"""
    rows = []
    for f in sorted(STYLE_DIR.glob("*.md")):
        text = f.read_text(encoding="utf-8")
        meta = dict(re.findall(r"^- (キー|画面の名前|並び|選べる|実写): (.+)$", text, re.M))
        key = meta["キー"].strip()
        secs = {h.strip(): body.strip() for h, body in re.findall(r"^### ([^\n]+)\n([^\n]+)", text, re.M)}
        rows.append((int(meta.get("並び", 99)), {"key": key, "ja": meta["画面の名前"].strip(), "en": secs["画像"],
                                                 **({"selectable": False} if meta.get("選べる", "").strip() == "いいえ" else {})}))   # 選べる: いいえ＝今ある作品のためだけに残すスタイル（新しく作るときの一覧に出さない）
        STYLE_LIVE[key] = meta.get("実写", "はい").strip() != "いいえ"    # 実写か絵か（絵のスタイルでは素材の画像の文の「写真」を言い換える）
        for h, table in _STYLE_SEC.items():
            if table is not None:
                table[key] = secs.get(h)
        if "動画（テレビ風）" in secs:
            JP_LOOKS["tv"], JP_LOOKS["film"] = secs["動画（テレビ風）"], secs["動画（映画風）"]
    ART_STYLES[:] = [r for _, r in sorted(rows, key=lambda x: x[0])]


_load_styles()


GENRE_DIR = STYLE_DIR.parent / "ジャンル"                              # 制作段階のジャンルのカード（色調の英文）
GENRE_TONES = {}                                                     # ジャンル → 色調の英文（新しい流れの作品だけ使う）
VIDEO2_REALISTIC = ""                                                # 新しい流れの写実の動画の英文（色調はジャンルから足す）
MONO_STYLES = ("manga", "noir")                                      # 白黒のスタイル：ジャンルの色調を入れない


def _load_tones():
    """制作段階のジャンルのカードの「### 色調」の次の 1 行と、写実のカードの「### 動画（新しい流れ）」を読む"""
    global VIDEO2_REALISTIC
    for f in sorted(GENRE_DIR.glob("*.md")):
        m = re.search(r"^### 色調\n([^\n]+)", f.read_text(encoding="utf-8"), re.M)
        if m:
            GENRE_TONES[f.stem] = m.group(1).strip()
    for f in STYLE_DIR.glob("*.md"):
        m = re.search(r"^### 動画（新しい流れ）\n([^\n]+)", f.read_text(encoding="utf-8"), re.M)
        if m:
            VIDEO2_REALISTIC = m.group(1).strip()


_load_tones()


def video_style2(key, genres=None):
    """新しい流れの動画に送る画風の文：スタイルの英文（画風の言葉はここだけ）＋主のジャンルの色調（白黒のスタイルは色調を足さない）"""
    key = key if key in VIDEO_STYLES else "cinematic"
    base = (VIDEO2_REALISTIC or JP_LOOKS["tv"]) if key == "cinematic" or not VIDEO_STYLES[key] else VIDEO_STYLES[key]
    tone = next((GENRE_TONES[g] for g in genres or [] if g in GENRE_TONES), "")
    return base + (", " + tone if tone and key not in MONO_STYLES else "")


def video_style(key, genres=None):
    """動画に送る画風の文。写実（cinematic・未設定）はジャンルからテレビ風／映画風を選ぶ"""
    key = key if key in VIDEO_STYLES else "cinematic"
    return VIDEO_STYLES[key] or JP_LOOKS[genre_look(genres)]


def sheet_style(key, kind="characters"):
    """素材シート用の画風文（種類別。未設定・不明なら写実）"""
    table = {"characters": SHEET_STYLES, "locations": SHEET_STYLES_LOCATION, "props": SHEET_STYLES_PROP}.get(kind, SHEET_STYLES)
    return table.get(key or "cinematic", table["cinematic"])


QUICK_START = {                                       # 作品一覧の「スタート」欄で選べるもの（絞った選択肢）
    "video_models": ["seedance20fast"],                 # 既定の動画モデル。他のモデルは作品の「設定」で選べる
    "clip_seconds": 15,                                   # 1 クリップ（カット）の上限。実際の秒数はビートごとに内容で配分する
}


def art_style(key):
    """key のアートスタイル（無ければ先頭＝シネマティック）"""
    for s in ART_STYLES:
        if s["key"] == key:
            return s
    return ART_STYLES[0]


def _concept_ok():
    """「構想から作る」を画面に出すか（原作の段のあるフレームワークが 1 つでもあるか）"""
    from . import framework as FW
    return any(f.get("concept") for f in FW.list_frameworks())


def catalog():
    """画面に渡す選択肢一式"""
    from . import framework as FW
    return {"art_styles": ART_STYLES, "genres": GENRES, "tropes": TROPES, "languages": LANGUAGES,
            "age_ratings": AGE_RATINGS, "episode_lengths": EPISODE_LENGTHS, "episode_modes": EPISODE_MODES, "aspect_ratios": ASPECT_RATIOS,
            "quick_start": QUICK_START, "frameworks": FW.list_frameworks(), "standard_hidden": FW.standard_hidden(), "concept_ok": _concept_ok()}   # フレームワーク（原作から作る作品の作り手）


def catalog_text():
    """アシストの指示書に貼る選択肢の一覧（日本語）"""
    lines = ["アートスタイル（style.art_style のキー）: " + "、".join(f"{s['key']}={s['ja']}" for s in ART_STYLES),
             "ジャンル別の展開の速さ（話す速さではない。話す速さは行ごとの tempo、基本は平静。settings.genres から自動判定。fast: " + "、".join(g for g, t in GENRE_TEMPO.items() if t == "fast") + "）: " + " ／ ".join(f"{k}={v}" for k, v in TEMPO_JA.items()),
             "ジャンル別の見え方（写実のとき settings.genres の最初のジャンルから自動。映画風: " + "、".join(g for g, t in GENRE_LOOK.items() if t == "film") + "、それ以外はテレビ風）: " + " ／ ".join(f"{k}={v}" for k, v in LOOK_JA.items()),
             "ジャンル（settings.genres、日本語の語をそのまま）: " + "、".join(GENRES) + "（この他も可）",
             "定番展開（settings.tropes）: " + "、".join(TROPES) + "（この他も可）",
             "言語（settings.language）: " + "、".join(f"{l['key']}={l['ja']}" for l in LANGUAGES),
             "年齢対象（settings.age_rating）: " + "、".join(f"{a['key']}={a['ja']}" for a in AGE_RATINGS),
             "話数（settings.episode_mode）: single=1 話完結、multi=連続もの"]
    return "\n".join(lines)
