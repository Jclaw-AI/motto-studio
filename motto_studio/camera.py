"""カメラ指示のプリセット。画面のチップ（クリック選択）とスキルの両方で使う。
選んだ組み合わせから英語の camera_en を組み立てる（{who} は焦点の人物に置き換える）"""

GROUPS = [
    {"key": "size", "ja": "サイズ・映す部分", "items": [
        {"key": "ecu", "ja": "ドアップ（目・口元）", "en": "extreme close-up on {who}'s eyes and mouth"},
        {"key": "eyes", "ja": "目だけ", "en": "extreme close-up on {who}'s eyes only"},
        {"key": "cu", "ja": "アップ（顔）", "en": "close-up on {who}'s face"},
        {"key": "bust", "ja": "バストアップ", "en": "medium close-up (chest up) of {who}"},
        {"key": "medium", "ja": "ミディアム（腰から上）", "en": "medium shot of {who} from the waist up"},
        {"key": "two", "ja": "2 人を同時に", "en": "two-shot with both figures in frame"},
        {"key": "group", "ja": "全員", "en": "group shot with everyone in frame"},
        {"key": "full", "ja": "全身", "en": "full shot showing {who}'s whole body"},
        {"key": "wide", "ja": "引き（場所が分かる）", "en": "wide shot showing the whole space"},
        {"key": "hands", "ja": "手だけ", "en": "close-up on {who}'s hands only, face out of frame"},
        {"key": "feet", "ja": "足元だけ", "en": "close-up on {who}'s feet and the floor, face out of frame"},
        {"key": "back_head", "ja": "後頭部・背中", "en": "shot of the back of {who}'s head and shoulders"},
        {"key": "insert", "ja": "物のアップ（小道具）", "en": "insert close-up on the object, no faces"},
        {"key": "detail", "ja": "細部（名札・画面など）", "en": "macro detail shot of a small element"},
        {"key": "silhouette", "ja": "シルエット", "en": "silhouette of {who} against the light"},
    ]},
    {"key": "angle", "ja": "アングル・視点", "items": [
        {"key": "eye", "ja": "目線の高さ", "en": "at eye level"},
        {"key": "low", "ja": "ローアングル（見上げる）", "en": "low angle looking up"},
        {"key": "worm", "ja": "床すれすれ", "en": "worm's-eye view from floor level"},
        {"key": "high", "ja": "俯瞰（見下ろす）", "en": "high angle looking down"},
        {"key": "top", "ja": "真上から", "en": "top-down view from directly above"},
        {"key": "pov", "ja": "主観（本人の目線）", "en": "point-of-view shot from {who}'s eyes"},
        {"key": "profile", "ja": "横顔", "en": "in profile from the side"},
        {"key": "back", "ja": "背中側から", "en": "from behind"},
        {"key": "cctv", "ja": "防犯カメラ視点", "en": "from a ceiling security camera's viewpoint, slightly fisheye"},
        {"key": "phone", "ja": "スマホ画面越し", "en": "seen through a smartphone screen being held up"},
        {"key": "glass", "ja": "ガラス・窓越し", "en": "seen through glass with faint reflections"},
        {"key": "doorway", "ja": "ドア枠・隙間越し", "en": "framed through a doorway or gap, partly obstructed foreground"},
        {"key": "mirror", "ja": "鏡・反射", "en": "seen as a reflection in a mirror or glossy surface"},
        {"key": "dutch", "ja": "斜め（不安定）", "en": "dutch angle, tilted frame"},
    ]},
    {"key": "move", "ja": "動き", "items": [
        {"key": "static", "ja": "固定", "en": "static camera"},
        {"key": "pushin", "ja": "ゆっくり寄る", "en": "slow push-in"},
        {"key": "pullout", "ja": "ゆっくり引く", "en": "slow pull-out"},
        {"key": "crash", "ja": "急に寄る", "en": "fast crash zoom in"},
        {"key": "handheld", "ja": "手持ち（揺れ）", "en": "handheld with slight shake"},
        {"key": "dolly", "ja": "横に移動", "en": "slow lateral dolly"},
        {"key": "orbit", "ja": "回り込む", "en": "slow orbit around the subject"},
        {"key": "follow", "ja": "後ろから追う", "en": "tracking shot following from behind"},
        {"key": "crane_up", "ja": "上昇（クレーン）", "en": "slow crane up"},
        {"key": "crane_down", "ja": "下降", "en": "slow crane down"},
        {"key": "tilt", "ja": "下から上へ", "en": "slow tilt up"},
        {"key": "pan", "ja": "首振り（パン）", "en": "slow pan across"},
        {"key": "whip", "ja": "素早い首振り", "en": "whip pan"},
        {"key": "rack", "ja": "ピント送り", "en": "rack focus between foreground and background"},
        {"key": "dolly_zoom", "ja": "めまい（ドリーズーム）", "en": "dolly zoom (vertigo effect)"},
    ]},
    {"key": "speed", "ja": "速度・時間", "items": [
        {"key": "normal", "ja": "通常", "en": "normal speed"},
        {"key": "slow", "ja": "スローモーション", "en": "slow motion"},
        {"key": "ultra_slow", "ja": "超スロー", "en": "extreme slow motion, every detail visible"},
        {"key": "ramp", "ja": "途中でスローに", "en": "speed ramp from normal speed into slow motion"},
        {"key": "freeze", "ja": "最後に止まる", "en": "ending on a freeze frame"},
        {"key": "timelapse", "ja": "早回し", "en": "time-lapse"},
    ]},
    {"key": "lens", "ja": "レンズ・ピント", "items": [
        {"key": "shallow", "ja": "背景ぼかし", "en": "shallow depth of field, background softly blurred"},
        {"key": "deep", "ja": "全部にピント", "en": "deep focus, everything sharp"},
        {"key": "fg_blur", "ja": "手前をぼかす", "en": "blurred foreground element framing the subject"},
        {"key": "tele", "ja": "望遠（圧縮）", "en": "long telephoto lens, compressed perspective"},
        {"key": "wide_lens", "ja": "広角（歪み）", "en": "wide-angle lens with slight distortion"},
        {"key": "anamorphic", "ja": "映画風フレア", "en": "anamorphic lens with horizontal flares"},
        {"key": "macro", "ja": "マクロ", "en": "macro lens"},
        {"key": "grain", "ja": "フィルムの粒子", "en": "visible film grain"},
    ]},
    {"key": "light", "ja": "光", "items": [
        {"key": "fluorescent", "ja": "蛍光灯（冷たい）", "en": "cold fluorescent light"},
        {"key": "warm", "ja": "暖かい光", "en": "warm soft light"},
        {"key": "backlight", "ja": "逆光", "en": "strong backlight"},
        {"key": "top", "ja": "真上からの硬い光", "en": "hard top light with deep eye shadows"},
        {"key": "side", "ja": "横からの光（陰影）", "en": "hard side light, half the face in shadow"},
        {"key": "neon", "ja": "ネオン", "en": "neon color spill"},
        {"key": "screen", "ja": "画面の光で照らす", "en": "face lit only by a screen's glow"},
        {"key": "flicker", "ja": "ちらつく", "en": "flickering light"},
        {"key": "dark", "ja": "暗い", "en": "very dark, only small pools of light"},
    ]},
    {"key": "mood", "ja": "空気感", "items": [
        {"key": "tense", "ja": "緊張", "en": "tense atmosphere, tight framing"},
        {"key": "oppress", "ja": "圧迫・威圧", "en": "oppressive, the aggressor looming large in frame"},
        {"key": "quiet", "ja": "静かな不穏", "en": "quiet unease, stillness"},
        {"key": "lonely", "ja": "孤独", "en": "isolated figure with empty space around, muted colors"},
        {"key": "panic", "ja": "動揺・混乱", "en": "unsteady, disoriented, restless framing"},
        {"key": "turn", "ja": "反撃・転換", "en": "decisive moment, steady and composed, clear focus on the speaker"},
        {"key": "triumph", "ja": "痛快", "en": "satisfying, confident, slightly heroic framing"},
        {"key": "relief", "ja": "解放・安堵", "en": "release of tension, gentler framing"},
        {"key": "warm", "ja": "温かい余韻", "en": "calm and tender, lingering"},
        {"key": "sad", "ja": "切ない", "en": "melancholic, soft and slow"},
        {"key": "comic", "ja": "コミカル", "en": "light comedic tone"},
        {"key": "objective", "ja": "客観・記録", "en": "detached observational tone"},
        {"key": "dream", "ja": "夢・回想", "en": "dreamlike, hazy, slightly overexposed"},
    ]},
]

PRESETS = [  # 空気感から一式を決める「おすすめ」
    {"key": "hook", "ja": "掴み（対立が見える）", "sel": {"size": "two", "angle": "eye", "move": "handheld", "mood": "tense", "light": "fluorescent"}},
    {"key": "victim", "ja": "追い詰められる側の顔", "sel": {"size": "cu", "angle": "eye", "move": "pushin", "mood": "quiet", "lens": "shallow"}},
    {"key": "bully", "ja": "威圧する側", "sel": {"size": "bust", "angle": "low", "move": "static", "mood": "oppress"}},
    {"key": "hands", "ja": "震える手", "sel": {"size": "hands", "angle": "high", "move": "static", "speed": "slow", "lens": "shallow", "mood": "quiet"}},
    {"key": "pov", "ja": "本人の目線（主観）", "sel": {"size": "medium", "angle": "pov", "move": "handheld", "mood": "panic"}},
    {"key": "witness", "ja": "誰も動かない（客観）", "sel": {"size": "wide", "angle": "high", "move": "static", "mood": "objective"}},
    {"key": "cctv", "ja": "防犯カメラの映像", "sel": {"size": "wide", "angle": "cctv", "move": "static", "mood": "objective", "lens": "grain"}},
    {"key": "entrance", "ja": "助け手の登場", "sel": {"size": "full", "angle": "eye", "move": "dolly", "mood": "turn"}},
    {"key": "evidence", "ja": "証拠を突きつける", "sel": {"size": "bust", "angle": "eye", "move": "pushin", "mood": "turn"}},
    {"key": "collapse", "ja": "形勢逆転（相手の顔）", "sel": {"size": "cu", "angle": "eye", "move": "rack", "mood": "relief"}},
    {"key": "slowmo", "ja": "決定的瞬間をスローで", "sel": {"size": "cu", "angle": "eye", "move": "static", "speed": "ramp", "mood": "triumph"}},
    {"key": "exit", "ja": "去っていく", "sel": {"size": "wide", "angle": "back", "move": "static", "mood": "relief"}},
    {"key": "ending", "ja": "余韻の 2 人", "sel": {"size": "two", "angle": "high", "move": "static", "mood": "warm", "light": "warm"}},
    {"key": "flashback", "ja": "回想", "sel": {"size": "medium", "angle": "eye", "move": "pushin", "speed": "slow", "mood": "dream"}},
]

# 旧形式（size/angle/move/mood のみ）との互換
SIZES = next(g for g in GROUPS if g["key"] == "size")["items"]
ANGLES = next(g for g in GROUPS if g["key"] == "angle")["items"]
MOVES = next(g for g in GROUPS if g["key"] == "move")["items"]
MOODS = next(g for g in GROUPS if g["key"] == "mood")["items"]


def catalog():
    return {"groups": GROUPS, "presets": PRESETS}


def _find(group_key, key):
    g = next((g for g in GROUPS if g["key"] == group_key), None)
    return next((x for x in g["items"] if x["key"] == key), None) if (g and key) else None


def compose(sel, who=None, extra=""):
    """選択（各グループのキー）から英語の camera_en を作る。who は焦点の人物（@id）"""
    sel = sel or {}
    parts = []
    for g in GROUPS:
        item = _find(g["key"], sel.get(g["key"]))
        if item:
            parts.append(item["en"].replace("{who}", who or "the main subject"))
    if extra and extra.strip():
        parts.append(extra.strip())
    return ", ".join(parts)


def describe_ja(sel, who=None):
    """カット表に出す日本語の要約"""
    sel = sel or {}
    words = []
    for g in GROUPS:
        item = _find(g["key"], sel.get(g["key"]))
        if item:
            words.append(item["ja"])
    return "・".join(words) + (f"（{who}）" if who else "")
