"""プロンプトの組み立て：@id の展開、モデル別のセリフ記法、微修正文の付加、人物の入れ替え"""
import functools
import contextvars
import re

from . import project as P

MENTION_RE = P.MENTION_RE


def _rnd(project, key):
    """FW の render の欄（framework.render_opt。書いていない FW・FW でない作品は今の送る文）。
    送る文の部品は 2 つに分けてある：①形の殻（モデルの公式の書き方で、外すと動かない・本体の道具が前提にする物）＝参照画像の結び付け（@ImageN・@image_N）、
    Seedance の {セリフ}・「says in 言語」・<音>、Kling の会話の書き方と 1 カットの印、
    字幕・文字・BGM を出さない文（字幕と BGM は本体があとで重ねる）。どの設定でも外さない。
    ②本体の好み・失敗から足した決まり＝style_text（画風の文）・house_rules（動き・顔・日本の日常・聞き手の口・視線・話し方の約束・Seedance の末尾の約束など）・
    people_count（映る人の数の文）・round_shots（カットの秒の丸め）・dialogue（読みと演技の英文の差し込み）。FW が false にした物だけ外す"""
    from . import framework as FW
    return FW.render_opt(project, key)


def _asset_label(kind, asset):
    """人物・場所・小道具の英語の説明（初出で使う）"""
    return asset.get("description_en", asset["id"])


def _short_label(kind, asset):
    """2 回目以降に使う短い呼び名（short_en が無ければ説明文の先頭数語）"""
    if asset.get("short_en"):
        return asset["short_en"]
    words = asset.get("description_en", asset["id"]).split()
    head = " ".join(words[:4]).rstrip(",")
    return ("the " + head) if not head.lower().startswith(("a ", "an ", "the ")) else re.sub(r"^(a|an)\b", "the", head)


def asset_ref_images(asset):
    """参照に渡す画像：代表画像＋「参照に含める」（extra_refs）で指定した画像（場所の別アングルなど）"""
    prim = P.primary_image(asset)
    if not prim:
        return []
    out = [prim]
    for i in asset.get("extra_refs", []) or []:
        if isinstance(i, int) and 0 <= i < len(asset["images"]) and i != asset["primary"]:
            out.append(asset["images"][i])
    return out


def collect_refs(project, cut, max_refs, include_board=False):
    """参照に使う素材を優先順に並べる。返り値: [(kind, asset, image)]（画像が無い素材は除く。同じ素材が複数枚あることがある）
    優先：話す人物 → 他の人物 → 小道具 → 場所"""
    assets = P.all_assets(project)
    order, seen = [], set()
    chars = [r.lstrip("@") for r in cut.get("characters", [])]
    look_of = {c.split(":")[0]: c for c in chars if ":" in c}     # このカットで外見（id:look）が指定された人物は、話者もその外見で参照する
    speakers = [look_of.get(d["char"].lstrip("@"), d["char"].lstrip("@")) for d in cut.get("dialogue", []) if d.get("char") and (not d.get("via") or (d.get("via") == P.VIA_INNER and _in_cut(cut, d["char"])))]   # 電話・録音の声の人と、映っていない人の心の声は、話していても参照にしない（参照すると画に出てくる。映っていれば characters から入る）
    for ref in speakers + chars \
            + [r.lstrip("@") for r in cut.get("props", [])] \
            + ([cut["location"].lstrip("@")] if cut.get("location") else []):
        if ref in assets and ref not in seen:
            seen.add(ref)
            kind, asset = assets[ref]
            for img in asset_ref_images(asset):
                order.append((kind, asset, img))
    limit = max_refs - (1 if include_board else 0)
    return order[: max(0, limit)]




def pause_text(pz, label):
    """間の文（cuts[].plan.pauses[]：kind＝かぶせ／通常／溜め／衝撃、sec、fill_en＝何で埋めるか）。通常は書かない（0.2〜0.5 秒は自然な間）"""
    if not pz:
        return ""
    kind = str(pz.get("kind") or "").strip(); sec = P._num(pz.get("sec")); fill = str(pz.get("fill_en") or "").strip().rstrip(".")
    first = label or "The speaker"   # 名前は切らない（「Principal Tanuki」が「Principal」になると、同じ人が別の名前で送られる）
    if kind == "かぶせ":
        return f"{first} answers instantly, almost over the other person's last word."
    if kind == "溜め":
        return f"{first} holds for about {sec:.1f} seconds before speaking: {fill or 'the eyes stay on the other person, a slow breath in'}."
    if kind == "衝撃":
        return f"For about {sec:.1f} seconds {first} says nothing: {fill or 'the face changes first, the eyes drop, then a breath'}. Only then"
    return ""


def cont_desc(asset):
    """継続フレーム（画像で作った最初の 1 コマ）の説明"""
    return "the composed opening frame of this shot"


def _fr(project, cap=False):
    """画面の向きの語（ショートは vertical 9:16、長編は horizontal 16:9）"""
    w = "horizontal 16:9" if P.aspect_of(project) == "16:9" else "vertical 9:16"
    return w[0].upper() + w[1:] if cap else w


def keyframe_prompt(project, cut):
    """最初の 1 コマ（開始フレーム）を画像モデルで作るためのプロンプトと参照画像のパス（
    研究：合成した最初のコマ→動画は参照だけより人物の一貫性が高い（EntityBench・STAGE）。製品（TopView・LTX・genas）の絵コンテ段階と同じ）。
    1 カット目の構図・配置・表情・視線・時間帯・背景の人を 1 枚の写真として書く。返り値 (prompt, [Path])"""
    lang = "en"
    body = prompt_body(project, cut)
    shots = parse_shots(names_in_text(project, body, lang), cut.get("seconds"))
    sh = shots[0] if shots else {"label": "", "prose": [], "dialogue": [], "on_screen": []}
    style = _video_style(project)
    refs = collect_refs(project, cut, 99, include_board=False)
    on = _people_of(project, sh.get("on_screen_raw") or sh.get("on_screen") or cut.get("characters", []))
    on_ids = {r.lstrip("@").split(":")[0] for r in on}
    people = [(k, a) for k, a, _ in refs if k == "characters" and a["id"].split(":")[0] in on_ids] or [(k, a) for k, a, _ in refs if k == "characters"]
    loc = next(((k, a) for k, a, _ in refs if k == "locations"), None)
    props = [(k, a) for k, a, _ in refs if k == "props"]
    parts = [("ONE single film frame, " + _fr(project) + ", full-bleed: the opening frame of a Japanese drama shot" if P.is_flow2(project) else "ONE single photographic film frame, " + _fr(project) + ", full-bleed: the opening frame of a Japanese live-action drama shot")
             + ", captured at the instant before anyone speaks. " + style.rstrip(".") + "."]   # 新しい流れ：画風の言葉はスタイルの文だけ
    if loc:
        parts.append(f"The place: {loc[1].get('description_en', '')}".rstrip(".") + ".")
    tod = time_of_day_line(project, cut)
    if tod:
        parts.append(tod)
    head = _shot_heading(sh.get("label"))
    if head:
        parts.append("Framing: " + head)
    prose = " ".join(sh.get("prose") or [])
    first_sent = re.split(r"(?<=[.!?])\s+", prose)[:2]
    if first_sent:
        parts.append("The moment: " + " ".join(first_sent))
    parts.extend(placement_lines(project, cut))
    seen_face = set()
    for d in cut.get("dialogue") or []:
        who = (d.get("char") or "").lstrip("@").split(":")[0]
        if who in on_ids and who not in seen_face:
            seen_face.add(who)
            act = {"to": d.get("to", ""), "gaze": d.get("gaze", ""), "face_en": d.get("face_en", ""), "to_offscreen": bool(d.get("to_offscreen")), "to_object": bool(d.get("to_object"))}
            ph = acting_phrase(project, "@" + who, act, lang, cut=cut)
            if ph:
                parts.append(f"{speaker_label(project, '@' + who, lang)} {ph.replace('while speaking', 'about to speak')}.")
            break                                                       # 最初の話者だけ（開始の瞬間）
    names = [speaker_label(project, "@" + a["id"].split(":")[0], lang) for _, a in people]
    if names:
        parts.append(f"Exactly {len(names)} named {'person' if len(names) == 1 else 'people'} in the frame: {', '.join(names)}; each appears once, faces and outfits exactly as in the reference photos.")
    ex = location_extras(project, cut)
    parts.append(extras_sentence(ex) if ex else "Apart from the named people the place is empty of other people.")
    parts.append(FACE_RULE)
    parts.append(("The frame" if P.is_flow2(project) else "Photorealistic, natural skin, the frame") + " clean of any lettering, captions or logos. Use the reference photos only for identity (faces, hair, clothing, the look of the place); compose the shot freshly for this framing.")
    ref_paths = []
    for k, a in ([loc] if loc else []) + people + props[:2]:
        im = P.primary_image(a)
        if im and (P.PROJECTS_DIR / project["slug"] / im["path"]).exists():
            ref_paths.append(P.PROJECTS_DIR / project["slug"] / im["path"])
    return "\n".join(parts), ref_paths


def plan_refs(project, cut, max_refs, uses_board=False, extract=True):
    """動画モデルに実際に送る参照を決める。返り値: (refs, dropped, continuity)
    refs＝送る [(kind, asset, image)]、dropped＝上限で省いた同形式の一覧、continuity＝最初の 1 コマ（画像で作った開始フレーム）を送るか。
    優先：最初の 1 コマ（あれば必ず）→ 人物・小道具 → 場所（余りがあれば先頭に）。最初の 1 コマは場所も写しているので、埋まるときは場所を落とす。
    前のビートの最後の画は自動で引き継がない（合格率が上がらず、分身・時間帯の持ち越しが増え、舞台の画像の枠を奪うため）。
    extract は呼び出し側の互換のため残す（今は ffmpeg を走らせない）"""
    allr = collect_refs(project, cut, 99, include_board=False)
    loc = [r for r in allr if r[0] == "locations"]
    others = [r for r in allr if r[0] != "locations"]
    cont = None
    kf = cut.get("keyframe") or {}
    if kf.get("path") and cut.get("keyframe_on", True) and (P.PROJECTS_DIR / project["slug"] / kf["path"]).exists():   # 最初の 1 コマ（画像で作った開始フレーム）
        cont = ("continuity", {"id": "_key", "name_ja": "最初の 1 コマ（画像）", "name_en": "Opening frame (composed)"},
                {"path": kf["path"], "upload_url": None, "upload_url_at": None})
    budget = max(0, max_refs - (1 if uses_board else 0) - (1 if cont else 0))
    if cont and len(loc) + len(others) > budget:                  # 最初の 1 コマがあって埋まる：場所を落とし、人物・小道具を優先
        chosen, dropped = others[:budget], loc + others[budget:]
    else:
        ordered = loc + others                                    # 場所を Image 1 に
        chosen, dropped = ordered[:budget], ordered[budget:]
    if cont:
        chosen = chosen + [cont]
    return chosen, dropped, cont is not None


def expand_mentions(project, text, image_index=None, seen=None):
    """@id を説明文に置き換える。初出は description_en（＋[ImageN]）、2 回目以降は短い呼び名。
    seen に id を渡すと、その id は最初から短い呼び名で展開される"""
    assets = P.all_assets(project)
    seen = set(seen or ())

    def repl(m):
        aid = m.group(1)
        if aid not in assets:
            return m.group(0)
        kind, asset = assets[aid]
        if aid in seen:
            return _short_label(kind, asset)
        seen.add(aid)
        desc = _asset_label(kind, asset)
        if image_index and aid in image_index:
            return f"{desc} [Image{image_index[aid]}]"
        return desc
    return MENTION_RE.sub(repl, text or "")


LAB_LIGHT_NEG_RE = re.compile(r"no lens flare,?\s*|no light spots or glare on faces,?\s*", re.I)   # 作品の negative_en の光の禁止（映画の技法の辞典を使う作品では外す）
EXTRAS_NEG_RE = re.compile(r"[Nn]o extra (people beyond those described|background staff or passers-by)[,.]?\s*")   # 作品の negative_en にある「背景に人なし」の句（背景の人がいる舞台では外す）


def render_asset_angle(project, kind, asset, angle_en):
    """場所などの素材を「同じ場所の別アングル」で作るプロンプト。[Image1] は代表画像"""
    desc = asset.get("description_en", asset["id"])
    return (f"[Image1] shows {desc}. Generate the exact same location seen from a different viewpoint: {angle_en}. "
            f"Keep every fixture identical to [Image1]: the same furniture, fittings, walls, floor, doors, windows, signs, props and lighting, "
            f"the same time of day and weather. {('Background people as before: ' + asset['extras_en'].strip().rstrip('.') + ', small and out of focus, none looking at the camera.') if asset.get('extras_en') else 'No people.'} Photorealistic, vertical 9:16. "
            + (EXTRAS_NEG_RE.sub("", project["style"].get("negative_en", "")) if asset.get("extras_en") else project["style"].get("negative_en", ""))).strip()


def render_asset_edit(project, kind, asset, instruction, max_refs):
    """素材の微修正プロンプト。指示文の @id を「[ImageN] に映っている人物／物／場所」に展開し、その素材の代表画像を参照に加える。
    [Image1] は元画像。参照素材の description_en は入れない（人物の説明文を入れると、その人物そのものが生成されてしまう）。
    返り値 (prompt, refs)。refs=[(kind, asset, image)]（元画像は含まない、上限 max_refs-1 枚）"""
    assets = P.all_assets(project)
    noun = {"characters": "person", "locations": "place", "props": "object"}
    refs, index = [], {}
    for aid in P.mentions(instruction):
        if aid == asset["id"] or aid not in assets:             # 自分自身・未登録の @id は画像を付けない
            continue
        k, a = assets[aid]
        img = P.primary_image(a)
        if img and len(refs) < max_refs - 1:                    # 画像が無い素材は説明文だけで展開される
            refs.append((k, a, img))
            index[aid] = len(refs) + 1                          # [Image2] から順に割り当て

    def repl(m):
        aid = m.group(1)
        if aid == asset["id"]:
            return f"the {noun[kind]} in [Image1]"
        if aid in index:
            return f"the {noun[assets[aid][0]]} shown in [Image{index[aid]}]"
        if aid in assets:
            return _asset_label(*assets[aid])
        return m.group(0)
    body = MENTION_RE.sub(repl, instruction or "")

    subject = f"the {noun[kind]}"
    prompt = (f"[Image1] shows {asset.get('description_en', asset['id'])}. "
              f"Generate a new version of exactly this {noun[kind]} from [Image1], keeping the same "
              + ("face, age, hairstyle, body, pose, framing and style" if kind == "characters" else "identity, framing and style")
              + f", with only this change (the instruction may be written in Japanese): {body}. ")
    if refs:
        prompt += (f"The other images ([Image2] onward) are references for the requested change only. "
                   f"Do not reproduce their {noun[kind] if kind != 'characters' else 'face, hair, age or body'}; "
                   f"the output must depict {subject} from [Image1], not anyone or anything from the other images. ")
    prompt += project["style"].get("negative_en", "")
    return prompt.strip(), refs


def negative_text(project, cut=None):
    """避けたいもの：作品全体（style.negative_en）＋このカット（cut.negative_en）"""
    parts = [project["style"].get("negative_en", "").strip()]
    from . import presets
    if not presets.is_live(project["style"].get("art_style")):          # 絵のスタイルは「アニメや絵にしない」「写真 1 枚」の禁止を外す（残すと 3D アニメの素材が実写になる）
        parts[0] = re.sub(r",?\s*no anime or illustration style", "", parts[0]).replace("one photograph", "one image")
    if P.camera_lab(project):                                           # 映画の技法の辞典を使う作品（既定）は光の禁止（フレア・光の斑点）を外す
        parts[0] = LAB_LIGHT_NEG_RE.sub("", parts[0])
    if cut and cut.get("negative_en"):
        parts.append("Also avoid: " + cut["negative_en"].strip())
    return " ".join(p for p in parts if p)


def acting_lines(project, cut):
    """人物ごとの演技指示（cut.acting = {"@id": "表情・姿勢・視線…"}）。見た目は素材に、演技はカットに分けて持つ"""
    assets = P.all_assets(project)
    out = []
    for ref, text in (cut.get("acting") or {}).items():
        if not (text or "").strip():
            continue
        found = assets.get(ref.lstrip("@"))
        who = _short_label("characters", found[1]) if found else ref
        out.append(f"{who}: {text.strip()}")
    return ["Acting (visible emotion, expression, posture, gaze): " + "; ".join(out)] if out else []


def location_anchors(project, cut):
    """カットの場所に登録された立ち位置アンカー（[{id, ja, en}]）"""
    if not cut.get("location"):
        return []
    found = P.find_asset(project, cut["location"])
    return (found[1].get("anchors") or []) if found else []


def visible_people(cut):
    """このビートに映る人物の id（外見を除いた本体 id の集合）＝参照 characters（映る: の宣言か推測）。
    立ち位置（placements）はシーンの全員を持つので、送る文にはこの集合の人だけを書く（退場した人物・映らない人物が描かれるのを防ぐ）。
    話しかける相手（to）は足さない。映る: に無い相手は画面外の人で、名前を書くと描かれてしまう
    （2 人以上の場面で、映らない人の名前が入るとやり直しが大きく増えた）。characters が空のときだけ to で補う"""
    ids = {r.lstrip("@").split(":")[0] for r in cut.get("characters", []) if r}
    if not ids:
        for d in cut.get("dialogue", []) or []:
            if d.get("to") and d["to"].startswith("@") and not d.get("to_offscreen") and not d.get("to_object"):   # 全員／独り言／画面外／物の相手は人として数えない
                ids.add(d["to"].lstrip("@").split(":")[0])
    return ids


def _is_visible(cut, ref):
    return ref.lstrip("@").split(":")[0] in visible_people(cut)


def location_extras(project, cut_or_loc):
    """舞台の「背景の人」（locations[].extras_en。例 a few customers browsing the shelves and a clerk at the far register）。無ければ空。
    背景に人がいるべき舞台では、素材の時点で背景の人も描く"""
    ref = cut_or_loc.get("location") if isinstance(cut_or_loc, dict) and "extras_en" not in cut_or_loc and "id" in cut_or_loc and "video" in cut_or_loc else None   # カットなら location（@id）、舞台そのものなら None
    if ref is None and isinstance(cut_or_loc, dict) and "video" not in cut_or_loc:
        loc = cut_or_loc                                                 # 舞台の dict
    else:
        found = P.find_asset(project, str(ref or "").lstrip("@")) if ref else None
        loc = found[1] if found and found[0] == "locations" else None
    return ((loc or {}).get("extras_en") or "").strip().rstrip(".")


def extras_sentence(extras):
    """背景の人の約束（肯定形）。名前のある人物と関わらない・ピントの外・自分の用事をしている"""
    return (f"The only other people are the background figures of the location: {extras}; they stay in the background, small and out of focus, "
            "busy with their own activities, and never approach, look at or speak to the named people.")


def people_count_line(project, cut, lang="en"):
    """「この画に映るのは N 人：名前」の肯定文（否定語が効かないモデルがあるので、人数を先に言い切る）"""
    people = [r for r in cut.get("characters", []) if r]
    if lang != "en":
        return f"この画に映る人物は {len(people)} 人だけ：" + "、".join(speaker_label(project, r, lang) for r in people) + "。" if people else "この画に人物は映らない。"
    if not people:
        return "No people appear in this shot."
    names = ", ".join(speaker_label(project, r, lang) for r in people)
    ex = location_extras(project, cut)
    tail = extras_sentence(ex) if ex else "No one else is in the frame."
    return f"Exactly {len(people)} named {'person appears' if len(people) == 1 else 'people appear'} in this shot: {names}. {tail}"


def placement_lines(project, cut):
    """人物ごとの立ち位置（cut.placements = {"@id": anchor_id or 自由記述}）。映る人だけ"""
    assets = P.all_assets(project)
    anchors = {a["id"]: a for a in location_anchors(project, cut)}
    out = []
    for ref, val in (cut.get("placements") or {}).items():
        if not val or not _is_visible(cut, ref):
            continue
        found = assets.get(ref.lstrip("@"))
        who = _short_label("characters", found[1]) if found else ref
        where = anchors[val]["en"] if val in anchors else str(val)
        out.append(f"{who} is at {where}")
    return ["Placement (keep these positions consistent with neighboring shots; only the camera changes): " + "; ".join(out)] if out else []


def _video_style(project):
    """動画に送る画風の文。新しい流れはスタイルの英文＋ジャンルの色調、それ以外は今までどおり（写実はジャンルでテレビ風／映画風）"""
    from . import presets
    key, genres = (project.get("style") or {}).get("art_style"), (project.get("settings") or {}).get("genres")
    out = presets.video_style2(key, genres) if P.is_flow2(project) else presets.video_style(key, genres)
    if P.is_original(project):                                       # 原作の作品：時代と場所は原作の舞台の英文に任せ、「今の日本の日常の場所」を外す（残すと、時代も国も違う原作の世界が今の日本に寄ってしまう）
        out = re.sub(r",?\s*in an? (?:everyday )?(?:contemporary )?Japanese setting", "", out)
    return out


def render_board(project, cut):
    """絵コンテ画像用のプロンプトと参照画像。返り値: (prompt, [(kind, asset, image)])
    注意：「storyboard」という語は使わない（複数コマの絵コンテ画像になってしまう）"""
    refs = collect_refs(project, cut, max_refs=14)
    index = {a["id"]: i + 1 for i, (_, a, _) in enumerate(refs)}
    body = expand_mentions(project, cut.get("prompt_en", ""), index)
    parts = ["ONE single photographic film frame, " + _fr(project) + ", full-bleed, capturing one moment. " + project["style"].get("visual_en", "").strip()]
    if refs:
        legend = "; ".join(f"image {index[a['id']]} = {a.get('name_ja', a['id'])} ({_asset_label(k, a)})" for k, a, _ in refs)
        parts.append(f"Reference images: {legend}. Each reference image has a black label bar at the top with its number and name; "
                     "the label is only for identification and must NEVER be drawn into the output. "
                     "Use the references for identity only (faces, hairstyles, clothing, props, the look of the place). "
                     "Do NOT copy their layout, pose, framing or aspect ratio; repaint the background to fit this shot's camera angle.")
    parts.append(f"Output aspect ratio: {P.aspect_of(project)} (must be exact); do not let the reference images' aspect ratio influence the output.")
    parts.append("If the reference images and the shot description disagree, follow the shot description (story logic first, then the references).")
    parts.append("The moment shown: " + body)
    parts.extend(placement_lines(project, cut))
    parts.extend(acting_lines(project, cut))
    if cut.get("extra_ja"):
        parts.append("Additional direction: " + cut["extra_ja"].strip())
    parts.append(negative_text(project, cut))
    return "\n".join(p for p in parts if p), refs


VIDEO_FOOTER = {
    "ja": ("BGMや環境効果音を一切追加しない。テロップや字幕などの文字は一切使わないでください。\n"
           "ビジュアルスタイル： {style}\n"
           "字幕、セリフの文字、タイトル、タイムスタンプ、その他の文字を動画内に生成しない。\n"
           "手ぶれ、歪んだ四肢、崩れた顔、キャラクター同一性のずれ、時間的なちらつき、混乱した構図を避ける。"),
    "en": ("Do not add any background music or ambient sound effects. Do not use any on-screen text such as captions or subtitles.\n"
           "The people keep moving naturally through the whole shot, the way people act in a Japanese TV drama: the face, eyes, voice and hands carry the emotion clearly while the shoulders, head, hands and upper body move clearly with each feeling and every reaction shows in the body; everyone keeps moving. Lines are spoken with clear emotion, never flat.\n"
           "Visual style: {style}\n"
           "Do not generate subtitles, dialogue text, titles, timestamps or any other text inside the video.\n"
           "Avoid camera shake, distorted limbs, broken faces, character identity drift, temporal flicker and confusing composition."),
}
SPOKEN_JA = {"Japanese": "日本語", "English": "英語", "Chinese": "中国語", "Korean": "韓国語", "Spanish": "スペイン語", "French": "フランス語", "German": "ドイツ語", "Portuguese": "ポルトガル語"}
LANG_NAME = {"ja": "Japanese", "en": "English", "zh": "Chinese", "ko": "Korean", "es": "Spanish", "fr": "French", "de": "German", "pt": "Portuguese"}


SPEECH_STRIP = re.compile(r"[「」『』【】\[\]\(\)（）♪★☆♡]")
DIALOGUE_LINE = re.compile(r"^\s*(?:Dialogue|セリフ)\s*[:：]\s*(.+?)\s*(?:\((?:in\s+)?[A-Za-z ]+\))?\s*[:：]?\s*[「『\{\"](.*?)[」』\}\"]\s*$")


def speech_text(text):
    """話す用の表記に整える：括弧を外し、記号を音声で読みやすい句読点にそろえる（漢字の読みは speech 側で指定する）"""
    t = SPEECH_STRIP.sub("", text or "").strip()
    t = re.sub(r"[…‥]+|\.{3,}", "、", t)                       # 三点リーダー → 短い間
    t = re.sub(r"[—―ー]{2,}", "、", t)                          # ダッシュ → 短い間
    t = re.sub(r"[!！]{2,}", "！", t)
    t = re.sub(r"[?？]{2,}|[?？][!！]|[!！][?？]", "？", t)
    t = t.replace("!", "！").replace("?", "？").replace(",", "、").replace(".", "。")
    t = re.sub(r"[、。]{2,}", "、", t)
    t = re.sub(r"、\s*([！？。])", r"\1", t).strip("、 ")            # 「、！」→「！」
    return t


NARRATOR_LABEL = {"en": "Narrator (voice-over, off-screen)", "ja": "ナレーター（画面外の語り）"}


def speaker_label(project, who, lang="en"):
    """セリフの話者名。@id は素材の名前、「ナレーション」は画面外の語りの表記に"""
    if _is_narrator(who):
        return NARRATOR_LABEL[lang]
    key = (who or "").strip().lstrip("@")
    assets = P.all_assets(project)
    a = assets.get(key)
    if not a:                                                  # 「佐倉 珠子」「Tamako Sakura」のように名前で書かれていても素材を引く
        a = next((v for v in assets.values() if key in ((v[1].get("name_ja") or "").strip(), (v[1].get("name_en") or "").strip(), v[1].get("short_en") or "")), None)
    return asset_name(project, a[1], lang) if a else who


TEMPO_EN = {"brisk": "at a lively conversational pace, with the rises and falls of the feeling in the voice",   # 「少し速め」。数字と「はっきり発音」は書かない（作り比べで声の抑揚が大きく出た。「約 2 倍」のような数字は早口すぎた）
            "normal": "at a natural conversational pace, with the rises and falls of the feeling in the voice",
            "slow": "at a natural, unhurried pace",
            "fast": "fast at a quick drama pace, the words running straight on and pausing only briefly at each comma, with the rises and falls of the feeling in the voice"}   # 速め（「少し速め」では 1 秒約 3.3 字にとどまった。数字は書かない＝「約 2 倍」は早口すぎた。読点の区切りは残す＝詰めすぎると語が崩れる）


TEMPO_LINE_EN = {"平静": "at a natural conversational pace, with the rises and falls of the feeling in the voice",     # 行ごとの速さ（lines[].tempo。日常会話は 6.6〜8 モーラ/秒）
                 "速い": "fast and pressing, the phrases running into each other",
                 "遅い": "a little slower and heavier, with weight on the key word"}





def tempo_phrase(project, tempo=None):
    """話す速さの句。行に tempo（速い／遅い）があればそれ、平静か無ければ作品の設定（平静＝その作品のふだんの速さ。平静の行も作品の速さに従う）"""
    line_en, base_en = TEMPO_LINE_EN, TEMPO_EN
    if tempo and str(tempo).strip() != "平静" and line_en.get(str(tempo).strip()):
        return line_en[str(tempo).strip()]
    return base_en.get(project.get("settings", {}).get("speech_tempo", "normal"), base_en["normal"])


def dialogue_notation(model_key, who, text, spoken, tempo=None, acting=""):
    """モデル別のセリフ記法。Seedance・Wan は `says in Japanese {…}`（公式例にならい話す速さを前置）、Kling は引用符。
    acting は「相手を見て・表情・声」の句（acting_phrase）。話者名の直後に置く"""
    if who in (P.NARRATOR, "ナレーター"):
        who = NARRATOR_LABEL["en"]
    act = (", " + acting) if acting else ""
    if model_key == KLING:                                     # Kling：話し方を前に置き、セリフは引用符
        return f'{who}{act}{", " + tempo + "," if tempo else ""} says in {spoken}: "{text}"'
    return f"{who}{act}{', ' + tempo + ',' if tempo else ''} says in {spoken} {{{text}}}"


def prompt_lang(project):
    return "en"                                                      # 送る文は英語だけ


def asset_name(project, asset, lang="en"):
    """プロンプト内で素材を呼ぶ名前。en は name_en → short_en → name_ja、ja は name_ja。外見は「親の名前 (外見名)」"""
    parents = {a["id"]: a for k in P.ASSET_KINDS for a in project["assets"].get(k, [])}
    def one(a):
        if lang == "en":
            return a.get("name_en") or a.get("short_en") or a.get("name_ja") or a["id"]
        return a.get("name_ja") or a["id"]
    if asset.get("parent"):                                       # 外見：short_en は親の写しなので使わず、外見の name_en → name_ja
        base = parents.get(asset["parent"], {"id": asset["parent"]})
        look = (asset.get("name_en") or asset.get("name_ja") or asset.get("look") or asset["id"]) if lang == "en" else (asset.get("name_ja") or asset["id"])
        if one(base) in look:                                         # 外見の名前にもう元の名前が入っている（「白石美月（コートとマフラー）」）：重ねない（「Mizuki Shiraishi (Mizuki Shiraishi (coat and scarf))」にしない）
            return look
        return f"{one(base)} ({look})" if lang == "en" else f"{one(base)}（{look}）"
    return one(asset)


def names_in_text(project, text, lang="en"):
    """@id / @id:look を名前に置き換える（動画の本文用。画像の対応は先頭の一覧で示す）"""
    assets = P.all_assets(project)

    def repl(m):
        aid = m.group(1)
        if aid not in assets:
            return m.group(0)
        return asset_name(project, assets[aid][1], lang)
    return MENTION_RE.sub(repl, text or "")


NAME_STOP = {"The", "Mrs", "Mr", "Ms", "Miss", "Dr", "Young", "Old", "Little", "Big", "Aunt", "Uncle", "Mother", "Father", "Grandma", "Grandpa", "Sister", "Brother"}   # 名前の語のうち、本文でふつうに使う語


class _NamePat:
    """名前の正規表現。先に「その語を文字列として含むか」を見てから正規表現で確かめる（結果は正規表現だけと同じ）。
    \\b で始まる正規表現は文字の早見が効かず 1 回 60 µs かかり、ビートと人物の多い作品では点検が数秒かかって、
    生成中に保存されるたびの読み込みが遅くなる"""
    __slots__ = ("key", "fold", "re")

    def __init__(self, key, fold, rx):
        self.key, self.fold, self.re = key, fold, rx              # key＝必ず含まれる文字列・fold＝大文字小文字を区別しないか

    def search(self, text):
        if self.key not in (text.lower() if self.fold else text):
            return None
        return self.re.search(text)


@functools.lru_cache(maxsize=4096)
def _name_words(name_en, short_en, name_ja):
    """人物の名前の語（固有名詞だけ）。同じ名前は使い回す"""
    out = set()
    for x in (name_en, short_en):
        for w in re.split(r"[\s\-]+", x or ""):
            if len(w) >= 3 and w[0].isupper() and w not in NAME_STOP:   # 固有名詞だけ（「Store clerk」の clerk、「The landlady」の The は当てない）
                out.add(w)
    if name_ja:
        out.add(name_ja)
    return frozenset(out)


@functools.lru_cache(maxsize=4096)
def _word_pat(w):
    return _NamePat(w, False, re.compile((r"\b" + re.escape(w) + r"\b") if w.isascii() else re.escape(w)))   # 英語は大文字小文字も合わせる（名前は大文字始まり）


@functools.lru_cache(maxsize=4096)
def _full_pat(full):
    return _NamePat(full.split()[0].lower(), True, re.compile(r"\b" + r"\s+".join(map(re.escape, full.split())) + r"\b", re.I))


def hidden_name_patterns(project, cut):
    """このビートに映らない人物の名前の正規表現（フルネーム・名字・名前の 1 語ずつ。フルネームだけだと
    「Kenichi stands by the tables」のように名前だけで書かれた文が残り、映らない人が描かれる）。映る人と同じ語は除く。戻り値の各要素は (id, .search を持つもの)"""
    chars = project.get("assets", {}).get("characters", [])
    vis = visible_people(cut)                                         # ビートごとに 1 回だけ求める
    def words(a):
        return _name_words(a.get("name_en"), a.get("short_en"), a.get("name_ja"))
    seen = [a for a in chars if a["id"].lstrip("@").split(":")[0] in vis]
    shown = set().union(*(words(a) for a in seen))
    shown_full = {(a.get("name_en") or "").strip().lower() for a in seen}
    pats = []
    for a in chars:
        if a["id"].lstrip("@").split(":")[0] in vis:
            continue
        for w in words(a):
            if w in shown:
                continue
            pats.append((a["id"], _word_pat(w)))
        full = (a.get("name_en") or "").strip()
        if " " in full and full.lower() not in shown_full:            # 役名の人（「Elderly customer」）は本文で「the elderly customer」と小文字で書かれる（当てないと立ち位置が残り、奥に人が描かれる）
            pats.append((a["id"], _full_pat(full)))
    return pats


def _blocking_names(project, note):
    """blocking_en の人物の @id（@otani・@id:外見）を呼び名に置き換える。制作段階は配置の文を @id で書くので、
    置き換えないと名前で探す _strip_invisible が映らない人の句を落とせず、画面外の人が描かれる"""
    chars = {a["id"] for a in project.get("assets", {}).get("characters", [])}
    def repl(m):
        aid = m.group(1).split(":")[0]
        return speaker_label(project, "@" + aid) if aid in chars else m.group(0)
    return MENTION_RE.sub(repl, note or "")


def _strip_invisible(project, cut, note):
    """blocking_en（自由文）から、映らない人物の名前を含む句（; . で区切る）を落とす。
    placements にいる人だけを調べると、前のビートで退場した人（placements から外れる）の句が残り、
    送る文に「Reiko sits … on screen right」が入って余計な人が描かれる。作品の人物全員から映らない人を探す"""
    if not note:
        return note
    note = _blocking_names(project, note)                         # @id で書かれていても名前で探せるように
    hidden = hidden_name_patterns(project, cut)
    if not hidden:
        return note
    def has_hidden(t):
        return any(h.search(t) for _, h in hidden)
    kept = []
    for sent in re.split(r"(?<=[;.])\s+", note):
        clauses = re.split(r",\s+", sent.rstrip(";. "))
        if has_hidden(clauses[0]):                                # 主語の句に映らない人がいる文は丸ごと落とす
            continue
        rest = [c for c in clauses[1:] if not has_hidden(c)]      # 文を丸ごと落とすと、映る人の左右（「Saeki stands on the right, …, facing left toward Genda.」）まで消える → 句だけ落とす
        kept.append(", ".join([clauses[0]] + rest) + ".")
    return " ".join(kept).strip()


def staging_block(project, cut, lang="en"):
    """参照モデル向けの「配置」ブロック（全ショット共通で固定する指示）。
    舞台の staging_en ＋ 人物ごとの立ち位置（cut.placements：シーンの blocking から同期）＋ 画面の左右など（cut.blocking_en）＋ 固定の約束。無ければ空文字"""
    found = P.find_asset(project, cut.get("location") or "")
    st = (found[1].get("staging_en") or "").strip() if found and found[0] == "locations" else ""
    if st:
        st = expand_mentions(project, st, None, seen=set(P.all_assets(project)))
    anchors = {a["id"]: a for a in location_anchors(project, cut)}
    people = []
    for ref, val in (cut.get("placements") or {}).items():
        if not val or not _is_visible(cut, ref):                   # 映らない人物の位置は書かない（書くと描かれる）
            continue
        who = speaker_label(project, ref, lang)
        where = (anchors[val]["en"] if lang == "en" else anchors[val].get("ja") or anchors[val]["en"]) if val in anchors else str(val)
        people.append(f"{who}: {where}" if lang == "en" else f"{who}：{where}")
    note = _strip_invisible(project, cut, (cut.get("blocking_en") or "").strip())
    eyes = eyeline_lines(project, cut, lang)
    if not (st or people or note or eyes):
        return ""
    if lang == "en":
        lines = ["Staging (identical in every shot of this scene; only the camera changes):"]
        if st:
            lines.append("Room layout: " + st)
        tod = time_of_day_line(project, cut)
        if tod:
            lines.append(tod)
        if people:
            lines.append("Positions (only these people are in the shot): " + "; ".join(people) + ".")
        if note:
            lines.append("Screen direction (only for the people named above): " + note)
        lines.append("Nobody changes seat, side or distance between shots; keep the same left/right arrangement and do not cross the line of action. "
                     "Shot size and angle may vary, but the people and furniture stay exactly where they are.")
        if eyes:
            lines.append(eyes)
    else:
        lines = ["配置（このシーンの全ショットで同じ。変わるのはカメラだけ）："]
        if st:
            lines.append("部屋の配置：" + st)
        if people:
            lines.append("立ち位置：" + "。".join(people) + "。")
        if note:
            lines.append("画面の向き：" + note)
        lines.append("ショットが変わっても誰も席・側・距離を変えない。左右の並びを保ち、イマジナリーラインを越えない。変えてよいのはショットサイズとアングルだけ。")
        if eyes:
            lines.append(eyes)
    return "\n".join(lines)


SHOT_HEAD_RE = re.compile(r"^\s*\[\s*(?:Shot\s*(\d+)\s*[·|:]\s*)?(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*s?\s*(?:[·|]\s*(.*?))?\s*\]\s*$", re.I)   # [Shot 1 · 0-4s · medium close-up · static] / [0-2s · wide shot / eye level · intent]
MENTION_LOCAL_RE = re.compile(r"@([a-z][a-z0-9_]*(?::[a-z][a-z0-9_]*)?)")   # 本文中の @id（外見 id:look も）
SOUND_LINE = re.compile(r"^\s*(?:Sound|SFX|音)\s*[:：]\s*(.+?)\s*$", re.I)
SEEDANCE, KLING, WAN = "seedance", "kling", "wan"        # 送る文の書き方の型（models.Model.style と同じ名前）


def image_tag(model_key, n):
    """参照画像の呼び方：Seedance・Wan は @ImageN、Kling は @image_N（参照画像の配列の順）"""
    if model_key == KLING:
        return f"@image_{n}"
    return f"@Image{n}"


def parse_shots(prompt_en, seconds):
    """cuts[].prompt_en をショットに分ける。戻り値 [{start, end, label, prose:[…], dialogue:[(who, text)], sound:[…]}]。見出しが無ければ 1 ショット"""
    shots, cur = [], None
    for raw in (prompt_en or "").split("\n"):
        ln = raw.rstrip()
        if not ln.strip():
            continue
        m = SHOT_HEAD_RE.match(ln)
        if m:
            cur = {"start": float(m.group(2)), "end": float(m.group(3)), "label": (m.group(4) or "").strip(), "prose": [], "dialogue": [], "sound": [], "on_screen": []}
            shots.append(cur)
            continue
        om = ON_SCREEN_RE.match(ln)
        if om:                                                    # 「映る:」の宣言は本文に入れず、カットの属性にする
            if cur is None:
                cur = {"start": 0.0, "end": float(seconds or 0), "label": "", "prose": [], "dialogue": [], "sound": [], "on_screen": []}
                shots.append(cur)
            cur["on_screen"] = [x for x in P.mentions(om.group(1))]
            continue
        if cur is None:
            cur = {"start": 0.0, "end": float(seconds or 0), "label": "", "prose": [], "dialogue": [], "sound": [], "on_screen": []}
            shots.append(cur)
        dm = DIALOGUE_LINE.match(ln)
        sm = SOUND_LINE.match(ln)
        if dm:
            cur["dialogue"].append((dm.group(1).strip(), dm.group(2).strip()))
        elif sm:
            cur["sound"].append(sm.group(1))
        else:
            cur["prose"].append(ln.strip())
    if not shots:                                                # 本文が空でも 1 ショット（セリフだけ付けられるように）
        shots.append({"start": 0.0, "end": float(seconds or 0), "label": "", "prose": [], "dialogue": [], "sound": [], "on_screen": []})
    return shots


SIZE_WORDS = [                                                   # 見出し・本文からショットサイズを読む（大きい順に判定。英語・日本語）
    ("ecu", r"extreme close|ecu\b|極端なクローズ|超クローズ|超アップ|大アップ|ドアップ"),
    ("wide", r"wide|establishing|full shot|long shot|\bws\b|\bels\b|ワイド|ロング|フルショット|引きの|引き絵|全景|俯瞰の広"),
    ("mcu", r"medium close|\bmcu\b|bust shot|bust-up|chest[- ]up|head and shoulders|ミディアムクローズ|バストショット|バストアップ|胸から上"),
    ("mls", r"medium long|medium wide|\bmls\b|\bmws\b|knee|cowboy|ミディアムロング|ニーショット|膝上"),
    ("cu", r"close[- ]?up|\bcu\b|insert|クローズアップ|アップ|寄り|顔だけ|インサート"),
    ("ms", r"medium shot|\bms\b|waist|ミディアム|ウエスト|腰から上"),
]
SIZE_JA = {"ecu": "極端なクローズアップ", "cu": "クローズアップ", "mcu": "ミディアムクローズアップ", "ms": "ミディアムショット", "mls": "ミディアムロング", "wide": "ワイド"}
MOVE_RE = re.compile(r"push|pull|dolly|pan\b|pans\b|tilt|arc\b|arcs\b|orbit|track|crane|pedestal|zoom|rack focus|handheld|drift|寄っ|寄る|寄り(?:なが|つつ)|引い|引く|引きなが|パン|ティルト|回り込|追い|追う|追って|ズーム|ピント送り|手持ち|上昇|下降|近づ|離れ", re.I)
STATIC_RE = re.compile(r"static|locked|remains still|holds still|固定|動かさ|据え", re.I)


def shot_size(text):
    """見出しや本文の 1 文からショットサイズの記号を返す（ecu/cu/mcu/ms/mls/wide、無ければ ""）"""
    t = (text or "").lower()
    for key, pat in SIZE_WORDS:
        if re.search(pat, t):
            return key
    return ""


def camera_profile(prompt_text, seconds):
    """1 ビートのプロンプトをカットごとに {size, moves, static, label} に要約する（validate の単調さ検査用）"""
    out = []
    for sh in parse_shots(prompt_text, seconds):
        head = sh.get("label", "")
        first = " ".join(sh["prose"][:1])                            # 本文 1 文目がカメラの文（規則）
        size = shot_size(head) or shot_size(first)
        body = " ".join(sh["prose"])
        out.append({"size": size, "moves": bool(MOVE_RE.search(head + " " + body)), "static": bool(STATIC_RE.search(head + " " + first)), "label": head})
    return out


STYLE_KEYS = {SEEDANCE: SEEDANCE, KLING: KLING, WAN: WAN}   # models.Model.style → このファイルの書き方の型


def style_key(model_key):
    """動画モデルのキー → 送る文の書き方の型（このファイルの各分岐が見るキー）。
    知らない style のモデルは Seedance の書き方（framework.engine_for と同じ扱い）。動画モデルでないキーはそのまま"""
    from . import models as _M
    m = _M.VIDEO_MODELS.get(model_key)
    return STYLE_KEYS.get(getattr(m, "style", None), SEEDANCE) if m else model_key


def _styled(model):
    """書き方の型のキーを持つ写し（秒数・参照の上限などはそのまま）"""
    import dataclasses
    k = style_key(model.key)
    return model if k == model.key else dataclasses.replace(model, key=k)


_SRC_MODEL = contextvars.ContextVar("motto_src_model", default=None)   # render_video が書き方の型のキーに読み替える前の本当のモデル


def _src_model(model_key):
    """キー → 本当の動画モデル。書き方の型のキー（render_video の中で読み替えたもの）なら、読み替える前のモデルを返す"""
    from . import models as _M
    m = _M.VIDEO_MODELS.get(model_key)
    if m:
        return m
    src = _SRC_MODEL.get()
    return src if src is not None and style_key(src.key) == model_key else None


def voice_ref_limit(model_key):
    """その動画生成モデルに送れる声の見本の (本数, 合計の秒)。送れないモデルは None。
    送り先のバックエンドが AUDIO_REFS = True を持つときだけ（組み込みの OpenAI Videos API の形は声の見本を受け取らない）"""
    from . import backends as _BK
    m = _src_model(model_key)
    bk = _BK.for_endpoint(m.endpoint) if m else None
    if not getattr(bk, "AUDIO_REFS", False):
        return None
    if style_key(model_key) == SEEDANCE:                         # Seedance 2.0：3 本・合計 15 秒まで
        return 3, 15.0
    return None


def voice_refs(project, cut, model_key):
    """このビートで使う声の見本：話す人物の順に、声の見本がある人物だけ。語りは語り手の人物の見本。返り値 [(人物, voice)]"""
    lim = voice_ref_limit(model_key)
    if not lim:
        return []
    limit, total = lim
    order = []
    na = P.narrator_asset(project)
    for d in cut.get("dialogue") or []:
        pid = str(d.get("char") or "").lstrip("@").split(":")[0]
        if na and _is_narrator(pid):                                    # 語りは語り手の人物の声の見本
            pid = na["id"]
        if pid and pid not in order:
            order.append(pid)
    out, tot = [], 0.0
    for pid in order:
        f = P.find_asset(project, pid)
        v = f[1].get("voice") if f and f[0] == "characters" else None
        if not v or not v.get("path"):
            continue
        if total is not None and tot + float(v.get("seconds") or 0) > total:
            continue
        out.append((f[1], v))
        tot += float(v.get("seconds") or 0)
        if len(out) >= limit:
            break
    return out


def _narrates(project, cut, who):
    """素材 who が語り手で、このビートに語りがあるか"""
    na = P.narrator_asset(project)
    return bool(na and na["id"] == who.get("id") and any(_is_narrator(d.get("char")) for d in cut.get("dialogue") or []))


def _narrates_unseen(project, cut, who):
    """素材 who がこのビートの語り手で、本人は映っていないか"""
    return _narrates(project, cut, who) and not _in_cut(cut, who["id"])


def _speaker_ids(shots, cut):
    """話者 → (S1) などの固定 ID（登場順）"""
    order = []
    for sh in shots:
        for who, _ in sh["dialogue"]:
            if who not in order:
                order.append(who)
    for d in cut.get("dialogue", []):
        if d.get("char") and d["char"] not in order:
            order.append(d["char"])
    return {who: f"S{i + 1}" for i, who in enumerate(order)}


def _norm_line(t):
    """セリフ文言の照合用：空白・括弧・句読点・記号を落とす（プロンプト側の表記が少し違っても読みを引けるように）"""
    return re.sub(r"[\s「」『』（）()、。，．,.!！?？…‥—―ー・\"'{}\[\]]", "", t or "")


def _line_speaker(cut, who, text):
    """本文のセリフ行の話す人を、ビートのセリフのデータ（dialogue。正）から決める。文言が合う行があればその人（電話・ナレーションの見分けもデータの char と via で付く）。
    AI が電話の相手の行を「the caller (voice from the phone receiver, not shown)」のように書くと、文面だけでは電話の声と分からず、映っている人が話す文になる"""
    key = _norm_line(text)
    for d in cut.get("dialogue") or []:
        if d.get("char") and _norm_line(d.get("ja")) == key:
            return d["char"]
    return who


def _speech_map(cut, script=False):
    """表示用の文言 → 話す用の表記（読み仮名版があればそれ）。素の文言と正規化した文言の両方をキーにする。script＝脚本の文（漢字かな交じり）のまま送る（FW の render.dialogue が script）"""
    out = {}
    for d in cut.get("dialogue", []):
        ja = (d.get("ja") or "").strip()
        sp = speech_text((ja if script else d.get("speech")) or d.get("ja") or "")
        out[ja] = sp
        out.setdefault(_norm_line(ja), sp)
    return out


def _acting_map(cut):
    """表示用の文言 → その行の演技（voice_en／face_en／direction_en／to）。素の文言と正規化した文言の両方をキーにする"""
    out = {}
    for d in cut.get("dialogue", []):
        ja = (d.get("ja") or "").strip()
        act = {k: (d.get(k) or "").strip() for k in ("voice_en", "face_en", "direction_en", "to", "gaze", "tempo")}
        act["to_offscreen"] = bool(d.get("to_offscreen")); act["to_object"] = bool(d.get("to_object"))
        out[ja] = act
        out.setdefault(_norm_line(ja), act)
    return out


def acting_for(acting_map, text):
    return acting_map.get(text) or acting_map.get(_norm_line(text)) or {}


GAZE_EN = {                                                        # 視線の細部（lines[].gaze）→ 相手への向き方を「動作」で書く（例「turns toward the woman and says」）
    "見る": "turns toward {x} and holds {x}'s eyes while speaking",
    "手元": "speaks to {x} with the eyes on the thing the line is about (in the hands or close by), glancing up at {x} only on the last word",   # 話している物を見ながら話す行（「相手の目を見る」とぶつからないように）
    "そらす": "speaks to {x} while looking away to the side, the eyes off {x}, and turns back to meet {x}'s eyes only after the last word",
    "遠く": "speaks to {x} while gazing past {x} into the distance, the eyes unfocused, and lets the eyes settle on {x} at the end",
    "後で見る": "says the line with the eyes lowered, and only as the last word lands lifts the eyes to {x}",
}


def gaze_clause(label, gaze):
    """相手 label への向き方（gaze が無ければ「turns toward X and holds X's eyes」）"""
    x = label or "the other person"
    return GAZE_EN.get((gaze or "").strip(), GAZE_EN["見る"]).replace("{x}", x)


def acting_phrase(project, who, act, lang="en", cut=None):
    """セリフの前に置く演技の句：相手（視線）・表情・声（書かないと機械的な話し方になり、違う人に向かって話してしまう）。
    無ければ direction_en（従来の演技指示）だけ。戻り値は文の断片（空文字あり）。
    cut を渡すと、そのビートに映らない相手は名前を出さず「画面の外の相手へ」と書く（名前を書くとその人が描かれる）"""
    if not act:
        return ""
    bits = []
    to = act.get("to")
    if cut is not None and to and to.startswith("@") and not act.get("to_object") and not _is_visible(cut, to):
        act = {**act, "to_offscreen": True}
    if to and not _is_narrator(who):
        if to == P.TO_ALL:
            bits.append("addressing everyone present, the eyes resting on one listener just past the edge of the frame")   # 「一人ずつ顔を見ていく」はキョロキョロして見える
        elif to == P.TO_SELF:
            bits.append("speaking to no one in particular, the eyes on the object in hand or on a point in the middle distance")
        elif act.get("to_object"):
            bits.append(f"speaking to {speaker_label(project, to, lang)}, the eyes on it")
        elif to == P.TO_OFF or act.get("to_offscreen"):
            bits.append("speaking with the body and face turned toward the edge of the frame, close to a profile view, the eyes aimed past it")   # 画面外の相手は名前も「誰か」も書かない（書くと縁に描かれる）。体と顔の向きも書く（目だけ書くと体と顔がカメラ正面のままになる）
        else:
            lb = speaker_label(project, to, lang)
            bits.append(gaze_clause(lb, act.get("gaze")))
    if act.get("face_en"):
        bits.append("with " + act["face_en"].rstrip("."))
    if act.get("voice_en"):
        v = act["voice_en"].rstrip(".")
        bits.append("in a " + (v if "voice" in v.lower() else "voice " + v) + ", the emotion clearly audible")   # 「in a voice low and controlled, barely above a whisper, the emotion clearly audible」の形
    elif act.get("direction_en"):
        bits.append(act["direction_en"].rstrip("."))
    if bits and not to:
        bits[0] = "is " + bits[0] if bits[0].startswith("with ") or bits[0].startswith("in a ") else bits[0]
    return ", ".join(bits)


def eyeline_lines(project, cut, lang="en"):
    """視線の固定：誰が誰を見て話すか（dialogue[].to から）。カメラ目線の禁止も付ける"""
    pairs, offs, seen = [], [], set()
    for d in cut.get("dialogue", []):
        who, to = d.get("char", ""), d.get("to", "")
        if not to or not to.startswith("@") or d.get("to_object") or _is_narrator(who) or d.get("via") or (who, to) in seen:   # 全員／独り言／物・電話や録音の声は視線の対に入れない
            continue
        if (d.get("gaze") or "見る").strip() != "見る":
            continue                                                   # 相手を見ない行は「X looks at Y」を足さない（演技の欄の向き方が書く。物を見て話す行とぶつかる）
        seen.add((who, to))
        if d.get("to_offscreen") or not _is_visible(cut, to):           # 画面外の相手は名前を出さない（書くと描かれる）
            if speaker_label(project, who, lang) not in offs:
                offs.append(speaker_label(project, who, lang))
            continue
        pairs.append((speaker_label(project, who, lang), speaker_label(project, to, lang)))
    if not pairs and not offs:
        return ""
    if lang == "en":
        parts = [f"{a} looks at {b} while speaking and listening" for a, b in pairs] + [f"{a} speaks with the body and face turned toward the edge of the frame, close to a profile view, the eyes aimed past it" for a in offs]
        return "Eyelines: " + "; ".join(parts) + ". Every gaze is aimed at another person, at an object in the scene or past the edge of the frame, and passes beside the lens; each person addresses only the person named here."
    parts = [f"{a}は{b}を見て話し、聞く" for a, b in pairs] + [f"{a}は画面の外の相手に向かって話す" for a in offs]
    return "視線：" + "。".join(parts) + "。誰もカメラ目線にならない。話しかける相手はここに書いた人物だけ。"


def speech_for(speech_map, text):
    """本文に書かれたセリフ文言から話す用の表記を引く。無ければ文言をそのまま整える"""
    return speech_map.get(text) or speech_map.get(_norm_line(text)) or speech_text(text)


NARRATOR_NAMES = (P.NARRATOR, "Narrator", "narrator", "Narration", "narration", "ナレーター")   # 語りの話者名（生成プロンプトの Dialogue: の行には Narration と書かれる）
NARRATOR_VOICE_EN = "a calm, low-pitched adult male voice, the same narrator's voice in every clip, a different person from everyone on screen"   # 語りの声の既定（settings.narrator_voice_en で作品ごとに変えられる）


def _voice_of(project, who):
    if _is_narrator(who):                                             # 語りは素材でないので声の設定が無い（書かないと映っている人の声で読まれる）
        na = P.narrator_asset(project)                                # 語り手が人物なら、その人の声（書かないと別の性別の声になることがある）
        if na and (na.get("voice_en") or "").strip():
            return na["voice_en"].strip().rstrip(".")
        return (((project or {}).get("settings") or {}).get("narrator_voice_en") or NARRATOR_VOICE_EN).strip().rstrip(".")
    a = P.find_asset(project, (who or "").lstrip("@"))
    return ((a[1].get("voice_en") or "").strip().rstrip(".") if a else "") or ""


def _is_narrator(who):
    return (who or "").strip().lstrip("@") in NARRATOR_NAMES


VIA_EN = {"電話": "over the phone", "留守番電話": "from an answering-machine recording", "録音": "from a recording", "放送": "over a loudspeaker",
          "無線": "over a radio", "テレビ": "from a television", "ビデオ通話": "from a video call on a screen"}   # その場で口から出ていない声の経路（lines[].via）
VIA_SOUND = {"電話": "the thin, slightly muffled, band-limited sound of a phone earpiece", "留守番電話": "the tinny, slightly hissy sound of an old answering-machine speaker",
             "録音": "the slightly flat sound of a small playback speaker", "放送": "the echoing, slightly distorted sound of a public-address loudspeaker",
             "無線": "the crackly, compressed sound of a two-way radio", "テレビ": "the small, boxy sound of a television speaker",
             "ビデオ通話": "the thin, slightly compressed sound of a phone speaker on a video call"}   # 経路ごとの音質


def _via_of(cut, who):
    """このビートで who のセリフが全部、電話・録音など画面にいない人の声（lines[].via）なら、その経路。違えば None（電話の向こうの人の声も、その人の声で鳴らす）"""
    w = (who or "").strip().lstrip("@").split(":")[0]
    ds = [d for d in (cut or {}).get("dialogue") or [] if (d.get("char") or "").lstrip("@").split(":")[0] == w]
    return ds[0]["via"] if ds and all(d.get("via") for d in ds) else None


def _voice_only(cut, who):
    """画面の誰の口からも出ない声（ナレーションか、画面にいない人の電話・録音の声）"""
    return _is_narrator(who) or bool(_via_of(cut, who))


def _in_cut(cut, who):
    """who（@id か id、外見つきも可）がこのビートの characters に入っているか（映っているか）"""
    w = (who or "").strip().lstrip("@").split(":")[0]
    return w in [(r or "").lstrip("@").split(":")[0] for r in (cut or {}).get("characters") or []]


def _offscreen_line(project, who, via, text, sid, spoken, lang, subj="", present=True):
    """電話・録音などの声の 1 行（その人の声の設定で、経路の音質で鳴る。その場で話しているのではないので、本人が映っていても誰も口を動かさない）。心の声は本人が映ったまま口を閉じる"""
    name = speaker_label(project, who, lang)
    voice = _voice_of(project, who)
    if via == P.VIA_INNER and not present:                      # 映っていない人の心の声（その人が見ている物の画に、考えだけが聞こえる）：本人は画に出さず、映っている人は口を閉じたまま（否定の文は書かない）
        return (f"{name}'s inner voice ({sid}{', ' + voice if voice else ''}) is heard as an off-screen voiceover, {name}'s own silent thought with a close, dry, intimate sound: <d>[{spoken}] {text}</d> "
                f"{name} stays outside the frame, and the people on screen keep their lips closed while the voiceover plays.")
    if via == P.VIA_INNER:                                      # 声の行の直後に「その人の唇は閉じたまま」を肯定の 1 文で。否定の文（does not say・nobody moves）は字面どおりに読まれて口が動くので書かない
        me = subj or name                                       # subj（画に映っている本人の印）があればそれで指す
        return (f"{name}{', ' + subj if subj else ''} ({sid}{', ' + voice if voice else ''}) says in an off-screen voiceover, as {name}'s own silent thought with a close, dry, intimate sound: <d>[{spoken}] {text}</d> "
                f"{me}'s lips remain completely closed while the voiceover plays, and the thought shows in {me}'s eyes, brows and breathing.")
    return (f"{name}'s voice comes {VIA_EN.get(via, 'from off-screen')}, with {VIA_SOUND.get(via, 'a slightly distant sound')} ({sid}{', ' + voice if voice else ''}): <d>[{spoken}] {text}</d> "
            f"This voice is not spoken live in the room: nobody in the frame moves their lips while it plays, including {name} if {name} is in the frame.")


def _ref_lines(project, refs, offset, model_key, lang, uses_board):
    """参照の対応表。戻り値 (行の一覧, id→画像番号一覧)"""
    lines, nums, seen = [], {}, {}
    if uses_board:
        lines.append(f"Storyboard first frame {image_tag(model_key, 1)}: start from exactly this frame and continue forward.")
    for i, (kind, asset, _img) in enumerate(refs):
        n = i + 1 + offset
        nums.setdefault(asset["id"], []).append(n)
        if asset["id"] in seen:
            continue
        seen[asset["id"]] = True
        name = asset_name(project, asset, lang)
        tag = image_tag(model_key, n)
        if kind == "guide":
            lines.append(f"{tag} " + asset["plain_en"])
            continue
        if kind == "continuity":
            lines.append(f"{tag} is {cont_desc(asset)}: use it as the exact first frame and continue forward from that moment.")
        elif kind == "locations":
            lines.append(f"Scene {name} {tag}")
        elif kind == "characters":
            lines.append(f"{name} {tag}")
        else:
            lines.append(f"Prop {name} {tag}")
    for aid, ns in nums.items():                                    # 同じ素材の 2 枚目以降（外見シートが複数枚のとき）
        if len(ns) > 1:
            extra = ", ".join(image_tag(model_key, n) for n in ns[1:])
            lines.append(f"{extra}: more views of the same subject as {image_tag(model_key, ns[0])}.")
    return lines, nums


def _dialogue_seedance(project, who, text, ids, nums, spoken, lang, model_key=SEEDANCE, acting="", via=None, present=True):
    label = speaker_label(project, who, lang)
    if via:
        return _offscreen_line(project, who, via, text, ids.get(who, "S1"), spoken, lang, present=present)
    quoted = model_key in (WAN, KLING)                         # Wan・Kling は「引用符で正確に書く」が各社ガイドの形（Kling：その言語のまま引用符の中に）。Seedance は公式の {…}
    line = f'"{text}"' if quoted else f"{{{text}}}"
    house = _rnd(project, "house_rules")                       # 本体の決まり文句（口を閉じる・速さの句）。FW の render.house_rules が false なら付けない
    if _is_narrator(who):
        return f"An off-screen narrator{' (voice-over, nobody on screen moves their lips)' if house else ''} says in {spoken}{':' if quoted else ''} {line}"
    a = P.find_asset(project, who.lstrip("@"))
    tagtxt = ""
    if a and nums.get(a[1]["id"]):
        tagtxt = f" ({image_tag(model_key, nums[a[1]['id']][0])})"
    act = (acting + ", ") if acting else ""
    return f"{label}{tagtxt}, {act}{tempo_phrase(project) + ', ' if house else ''}says in {spoken}{':' if quoted else ''} {line}"


def _dialogue_flash(project, who, text, ids, nums, spoken, lang, act, via=None, present=True, present_narrator=False):
    """Seedance の 1 行：「話す人 says in 言語, 言い方: {セリフ}」。公式の形「セリフの言語 + 言い方 + 話す人 + {セリフ}」。
    言い方は演技の欄の voice_en だけ（顔と視線はカットの本文に書いてある）。セリフの後ろには何も足さない（字幕が出やすい）。丸括弧は使わない（公式では () は音楽の記号）。
    ナレーションは画面の外の声で、映っている人は口を閉じる。電話などの声・心の声は今までの行（_offscreen_line）"""
    if via:
        return _offscreen_line(project, who, via, text, ids.get(who, "S1"), spoken, lang, present=present)
    if _is_narrator(who):
        lips = ", while every person on screen keeps the lips closed" if _rnd(project, "house_rules") else ""
        na = P.narrator_asset(project)
        nv = (na.get("voice_en") or "").strip().rstrip(".").strip() if na else ""
        if not nv:                                                    # だれでもない語り（語り手を決めていない作品）
            return f"An off-screen narrator says in {spoken} as a voice-over{lips}: {{{text}}}"
        # 語り手が人物：声の特徴を文で書く（Seedance 2.0 公式の語りの例「低く落ち着いた男性の声が言う」。書かないとモデルが声を選び、女性の語りが男性の声になる）。
        # その人が映っていないカットでは名前を書かない（書くとその人が画面に出る）。映っているカットは Seedance 公式の「名前（V.O.）＋口を閉じる」
        m = re.match(r"\s*(her|his)\b", nv, re.I)
        whose = {"her": "woman's voice", "his": "man's voice"}.get(m.group(1).lower(), "narrator") if m else "narrator"
        own = f" It is {speaker_label(project, '@' + na['id'], lang)}'s own voice, heard as a voice-over." if present_narrator else ""
        return f"An off-screen {whose} says in {spoken} as a voice-over, {nv[0].lower() + nv[1:]}{lips}.{own} The voice-over says: {{{text}}}"
    voice = ((act or {}).get("voice_en") or "").strip().rstrip(".").strip()
    if voice and (len(voice) < 2 or not voice[:2].isupper()):
        voice = voice[0].lower() + voice[1:]
    return f"{speaker_label(project, who, lang)} says in {spoken}{', ' + voice if voice else ''}: {{{text}}}"


SPOKEN_RULE = ("Only the lines written above are spoken, in {spoken} only; no other dialogue, no voice-over, no humming. "
               "Deliver each line at the pace written for it, otherwise at a natural conversational pace, clearly articulated, with natural intonation. "
               "The voices are real human acting with the emotion written for each line, played clearly and naturally like a Japanese TV drama, with the emotion unmistakable in the voice and face: "
               "a sad line sounds sad, an exasperated line sounds exasperated, anger has an edge, joy lifts the voice; natural stress, breath and micro-pauses where a person would put them, "
               "never flat, even or robotic like text-to-speech. The face carries the same emotion as the voice, visibly. "
               "The speaker keeps the head still while speaking and looks at the person they are talking to; when that person is out of frame, the body and face stay turned toward the edge of the frame where that person stands, close to a profile view, and the eyes stay aimed there, passing beside the lens. "
               "Speech starts within the first second of the shot and, apart from the pauses written in this prompt, a brief natural beat of up to about one second between lines is fine, with no long silences; whoever is not speaking reacts visibly (a nod, a glance away and back, a small breath or a change in the eyes), and the speaker's hands stay busy with the line.")
NARRATION_RULE = ("The narrator's lines are a disembodied off-screen voice: nobody in the frame mouths them, and every person on screen keeps the lips pressed together while the narrator speaks. "
                  "Nobody else speaks except the lines written above, in {spoken} only; no humming.")


VOICE_ONLY_RULE = ("The phone or recorded voice comes from nobody in the frame: nobody in the frame mouths it, and every person on screen keeps the lips pressed together while that voice speaks. "
                   "Nobody else speaks except the lines written above, in {spoken} only; no humming.")


LATE_SPEECH = "Speech begins with the shot where the first line is written; the shots before it stay wordless with lips closed, carried by the described actions and the sounds of the place, and"


def _late_speech(shots):
    """最初のカットにセリフが無い（様子の画から始まる）か。シーンの入りの様子・受けの画を許すので、「最初の 1 秒で話し始める」を送らない"""
    return bool(shots) and not shots[0].get("dialogue") and any(sh.get("dialogue") for sh in shots)


def spoken_rule(spoken, shots, cut=None):
    """セリフのある文の約束。ナレーション・画面にいない人の声があれば「no voice-over」と矛盾しない文にする（ナレーションに合わせて映っている人が口を動かさないように）"""
    rule = SPOKEN_RULE.format(spoken=spoken)
    if _late_speech(shots):
        rule = rule.replace("Speech starts within the first second of the shot and", LATE_SPEECH)
    if any(_voice_only(cut, w) for sh in shots for w, _ in sh["dialogue"]):
        nr = NARRATION_RULE if any(_is_narrator(w) for sh in shots for w, _ in sh["dialogue"]) else VOICE_ONLY_RULE
        rule = rule.replace(f"Only the lines written above are spoken, in {spoken} only; no other dialogue, no voice-over, no humming. ", nr.format(spoken=spoken) + " ")
        rule = rule.replace(", and the speaker's hands stay busy with the line", "")
    return rule


TIME_EN = {"DAY": "daytime", "EVENING": "evening, just after sunset", "NIGHT": "night"}   # シーンの setting（INT NIGHT など）→ 時間帯の語


def time_of_day_line(project, cut):
    """「It is night, indoors.」の 1 文（書かないと夜の場面が昼になる。光源は書かない決まりだが、時間帯は別）"""
    ep = next((e for e in project.get("episodes", []) if e.get("id") == cut.get("episode")), None)
    if not ep or "#" not in (cut.get("shot_ref") or ""):
        return ""
    try:
        sc, _, _ = P._scene_by_ref(ep, cut.get("shot_ref"))
    except KeyError:
        return ""
    setting = (sc.get("setting") or "").upper().replace(".", "")
    when = next((v for k, v in TIME_EN.items() if k in setting), "")
    place = "outdoors" if "EXT" in setting else ("indoors" if "INT" in setting else "")
    if not (when or place):                                             # 回想の見え方は送る文で頼まず、つなぐときの編集で付ける（transitions.MEMORY）
        return ""
    return "It is " + ", ".join(x for x in (when, place) if x) + "."



FRAMING_HINT = [                                                     # 見出しのサイズ語 → 画面に映る範囲の 1 句（引きに戻りやすいモデルへの念押し。「引きのまま・寄れていない」が作り直しの多い理由だった）
    (r"extreme close-?up|\becu\b", "the face fills the frame"),
    (r"\bclose-?up\b|\bcu\b", "framed from the shoulders up, the face large in the frame"),
    (r"medium close-?up|\bmcu\b|\bbust\b", "framed from the chest up"),
    (r"medium shot|\bms\b|waist", "framed from the waist up"),
    (r"medium long|\bmls\b|knee", "framed from the knees up"),
    (r"\bwide\b|\bfull shot\b|\bfull-?body\b|establishing|\bws\b", "the whole body and the surroundings visible"),
]
FACE_RULE = "Each face shows only the emotion written for that moment; a smile appears only where a line or action calls for one."   # 怒る・泣く場面で笑顔にならないように


SIZE_ABBR = {"ECU": "extreme close-up", "MCU": "medium close-up", "CU": "close-up", "MLS": "medium long shot", "MS": "medium shot", "WS": "wide shot", "FS": "full shot", "LS": "long shot", "OTS": "over-the-shoulder"}
SIZE_ABBR_RE = re.compile(r"\b(?:" + "|".join(sorted(SIZE_ABBR, key=len, reverse=True)) + r")\b")


def _framing_hint(label):
    t = (label or "").lower()
    for pat, hint in FRAMING_HINT:
        if re.search(pat, t):
            return hint
    return ""


def _shot_heading(label):
    """見出し「medium close-up of Yamada / slightly high angle · he meekly objects」→「Medium close-up of Yamada, slightly high angle.」
    「·」の後ろの狙いの一言は送らない（動画生成モデルが声に出して読む。例：「bags taken」→「バグスてけん」）"""
    label = (label or "").strip()
    if not label or _cjk_heavy(label):
        return ""
    parts = [x.strip() for x in label.split("·") if x.strip()]
    framing = ", ".join(x.strip() for x in parts[0].split("/") if x.strip())
    hint = _framing_hint(parts[0])
    if hint:
        framing += f" ({hint})"
    framing = SIZE_ABBR_RE.sub(lambda m: SIZE_ABBR[m.group(0)], framing)   # 略語は書かない（カメラは自然な英語で書く）
    out = framing[:1].upper() + framing[1:]
    return out.rstrip(".") + "."


def _people_of(project, refs):
    return [r for r in refs or [] if (lambda a: a and a[0] == "characters")(P.find_asset(project, r.lstrip("@")))]




MOTION_RULE = ("The people keep moving naturally through the whole shot, the way people act in a Japanese TV drama: "
               "the face, eyes, voice and hands carry the emotion clearly while the shoulders, head, hands and upper body move clearly with each feeling "
               "(a small bow or nod, looking away and back, setting something down, picking up a phone, cup or bag, shifting weight, turning to face someone); "
               "every reaction shows in the body and everyone keeps moving, and big body actions such as grabbing, shoving, kneeling or shouting happen only when this prompt describes them. "
               "Everyone is Japanese, in an ordinary, lived-in Japanese setting with everyday clothes and objects; the setting and clothes stay realistic and everyday, not luxurious.")   # 動きは多め・無言を作らない。日本のドラマらしく、大げさの向きは体の身振りより顔・声・手元・所作へ。顔の見た目は縛らない（舞台と服だけ）
SILENT_RULE = "No dialogue in this shot: nobody speaks, no voice-over, no narration; mouths stay closed. Ambient sound only, no music. The people still keep moving the whole time with clear everyday actions and readable faces."
SILENT_RULE_POSITIVE = ("Every person on screen keeps the lips closed and stays silent for the entire shot; the only audio is room tone and the sounds of the described actions. "
                       "They keep moving the whole time with clear everyday actions and readable faces.")   # 否定語を避けた肯定文（「no dialogue」の中の dialogue に引きずられてしゃべるモデルがある）
NO_EXTRAS_LEARNED = "Only the people named in this prompt appear; no extra staff, customers or passers-by in the background; no duplicate or twin version of anyone. "   # LEARNED_NEGATIVES の人の数の文（render.people_count）
LEARNED_NEGATIVES = ("Steady, even lighting: no lens flare, no light flicker, no bright spots or glare on faces. "   # 光の斑点・余計な人物・分身が作り直しの主な理由だった
                     + NO_EXTRAS_LEARNED)
SEEDANCE_SHELL = ("Keep it subtitle-free. Avoid generating any text or subtitles. Do not generate a logo or watermark. "   # 殻：字幕・ロゴ・BGM の否定（字幕と BGM は本体があとで重ねる）と参照画像に合わせる文。FW の render.house_rules が false でも付ける
                  "No BGM; generate only environmental sounds and action sounds. "
                  "Character appearances must strictly reference their images, remain consistent throughout the video, and avoid face changes. ")
SEEDANCE_NO_TWIN = "Throughout the video, characters with completely identical appearance are prohibited; do not generate duplicate avatars or a twin effect. "   # 映る人の数の文（render.people_count）
SEEDANCE_CONSTRAINTS = (SEEDANCE_SHELL + SEEDANCE_NO_TWIN + "Stable motion, no flicker, no distorted limbs. " + LEARNED_NEGATIVES + MOTION_RULE)
KLING_ONLY_NAMED = "Only the people named in this prompt appear in the frame, each exactly once. "   # Kling の「余計な人なし」（肯定文。舞台に背景の人がいるときは constraints_for が差し替える）
KLING_SHELL = ("No subtitles, no background music; the audio is the dialogue, ambient sound and the sounds of the described actions. "   # Kling の公式の手引き：本当に要る否定は字幕と BGM の 2 つだけ。殻（render.house_rules が false でも付ける）
               "Reference the facial features, hairstyle and clothes of each person in their reference image, keeping them strictly consistent throughout the video. ")
KLING_CONSTRAINTS = (KLING_SHELL + KLING_ONLY_NAMED + "Hands, fingers and held objects stay anatomically coherent; motion is stable and natural. " + MOTION_RULE)
SD_FLASH_LINES = "All dialogue is in {spoken}. Voices are clean and clearly articulated. "   # 公式：セリフの言語をそろえる／声はきれいで雑音なく、発音ははっきり（続けて SD_LINES_RULE＝セリフどおりに音声を作り、足したり削ったりしない）
SD_FLASH_SILENT = "No dialogue: nobody speaks and there is no voice-over; every person keeps the lips closed."   # 公式：セリフも否定の指定で止められる・唇を閉じる
SD_FLASH_CONSTRAINTS = ("Every person has normal human eyes that do not glow. "   # 公式の手引きの FAQ「感情への過剰反応（目が光る）」：人物はふつうの目で、光らない
                        "Keep the identity and number of people, their clothes, who holds which object, the spatial directions and who speaks stable throughout.")   # 公式のひな形の締め「一貫性を保つ」：人物の身元と人数、服装、持ち物、空間の向き、声の関係を安定させる（肯定で書く。頼まれていない分身・ロゴ・透かしの否定は足さない）
SD_FLASH_NO_SWAP = "Their looks, clothes, actions, positions and lines are not swapped between them."   # 人物が 2 人以上：見た目・服装・動作・立ち位置・セリフを入れ替えない（公式のひな形）
KLING_ONE_SHOT = "One continuous shot with no cuts. "                  # Kling は自動のカット割りが既定でオン（切る項目は無い）。時間の区切りが無いと勝手に切る（実測）
KLING_TALK_RULE = "When one person is speaking, the others remain silent, with no interruptions or overlapping dialogue. Each person has a distinct voice."   # Kling 公式の会話の書き方
LAB_LIGHT_CLAUSE = "Steady, even lighting: no lens flare, no light flicker, no bright spots or glare on faces. "   # LEARNED_NEGATIVES の光の文（映画の技法の辞典を使う作品では外す）
NO_EXTRAS_CLAUSE = "Only the people named in this prompt appear; no extra staff, customers or passers-by in the background; "


def constraints_for(project, cut, base):
    """定型文の「背景に余計な人なし」を、舞台に背景の人がいるときは「背景の人は舞台のとおり」に差し替える"""
    if P.camera_lab(project):                                           # 映画の技法の辞典を使う作品（既定）は光を指定してよいので「均一な光」の決まり文句を外す
        base = base.replace(LAB_LIGHT_CLAUSE, "")
    ex = location_extras(project, cut)
    if not ex:
        return base
    return (base.replace(NO_EXTRAS_CLAUSE, f"Besides the people named in this prompt, only the location's background figures appear ({ex}), small, out of focus and never interacting with them; ")
            .replace(KLING_ONLY_NAMED, f"Besides the people named in this prompt, each appearing exactly once, only the location's background figures appear ({ex}), small and out of focus. "))




SKILL_BLOCK_RE = re.compile(r"^(SCENE CONTEXT|ACTIVE REFERENCES|LOCATION MAP|FIRST FRAME / BLOCKING|FORMAT MODE|OPTICS|CAMERA|ACTION|PERFORMANCE|PHYSICS|LIGHTING|COLOR GRADE|WARDROBE|AUDIO|STYLE|OUTPUT SETTINGS|POSITIVE LOCKS)\s*$", re.M)


def is_skill_prompt(text):
    """Higgsfield の Seedance 作法書のブロック形式（SCENE CONTEXT … POSITIVE LOCKS）で書かれた本文か"""
    return len(SKILL_BLOCK_RE.findall(text or "")) >= 2


def render_skill_prompt(project, cut, refs, offset=0, model_key=SEEDANCE):
    """作法書（Higgsfield Seedance prompt skill）の本文を **そのまま** 送る。
    Motto Studio がするのは @id → そのモデルの参照タグ（@ImageN / @image_N）への置換と、末尾の字幕・BGM 抑止の 1 行だけ。
    対応表・配置・話者 ID・定型文は付けない（作法書の ACTIVE REFERENCES / POSITIVE LOCKS がその役目）"""
    nums = {}
    for i, (kind, asset, _img) in enumerate(refs):
        nums.setdefault(asset["id"], []).append(i + 1 + offset)
    lang = prompt_lang(project)

    def _tag(m):
        aid = m.group(1)
        if nums.get(aid):
            return image_tag(model_key, nums[aid][0])
        a = P.find_asset(project, aid)
        return asset_name(project, a[1], lang) if a else m.group(0)
    text = MENTION_LOCAL_RE.sub(_tag, prompt_body(project, cut)).strip()
    cont = next((i + 1 + offset for i, (k, a, _) in enumerate(refs) if k == "continuity"), None)
    if cont:
        ca = next(a for k, a, _ in refs if k == "continuity")
        text += f"\n{image_tag(model_key, cont)} is {cont_desc(ca)}: start from exactly this frame and continue forward."
    tail = "No subtitles, no on-screen text. No BGM."               # 公式に効く 2 つの抑止だけ（作法書の範囲外だが縦型は字幕が出やすい）
    return text + "\n" + tail


JA_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")                          # 日本語の字（かな・漢字）


def _cjk_heavy(text):
    t = "".join(ch for ch in (text or "") if not ch.isspace())
    return bool(t) and sum(1 for ch in t if "\u3040" <= ch <= "\u30ff" or "\u4e00" <= ch <= "\u9fff") / len(t) > 0.3


ON_SCREEN_RE = re.compile(r"^\s*(?:映る|On[- ]?screen|In frame)\s*[:：]\s*(.*?)\s*$", re.I)   # カットごとの「映る人物・小道具」の宣言（参照はこの行だけで決める）


def on_screen_refs(text):
    """プロンプト本文の「映る: @a, @b」行から、映る素材の id を書かれた順に返す（重複なし）。無ければ []"""
    out = []
    for ln in (text or "").split("\n"):
        m = ON_SCREEN_RE.match(ln)
        if not m:
            continue
        for mid in P.mentions(m.group(1)):
            if mid not in out:
                out.append(mid)
    return out


def has_on_screen(text):
    return any(ON_SCREEN_RE.match(ln) for ln in (text or "").split("\n"))


def strip_on_screen(text):
    """「映る:」の行を本文から外す（モデルには送らない）"""
    return "\n".join(ln for ln in (text or "").split("\n") if not ON_SCREEN_RE.match(ln))


def prompt_body(project, cut):
    """モデルに送る本文＝英語版（prompt_en）だけ。日本語版（prompt_ja）は画面で見て直す用で送らない（無ければ validate がエラーにする）。「映る:」の宣言行は外す"""
    return strip_on_screen(drop_spoken_quotes((cut.get("prompt_en") or "").strip(), cut)).strip()


SPOKEN_QUOTE = re.compile(r"\s*[:：,，]?\s*[「『]([^」』]+)[」』]")


def drop_spoken_quotes(text, cut):
    """本文の地の文に書かれた脚本のセリフ（「…」）を外す。セリフは Dialogue の行から読み（ひらがな）で入るので、地の文に漢字のまま残すと
    モデルが漢字を読み違える（「She says in Japanese: 「朝、三万円…」」のように漢字のまま送られる）。
    画面や物に書かれた文字（脚本のセリフでない「…」）は残す"""
    lines = [_norm_line(d.get("ja")) for d in cut.get("dialogue") or [] if _norm_line(d.get("ja"))]
    if not lines:
        return text
    def rep(m):
        q = _norm_line(m.group(1))
        return "\0" if q and any(q in x and len(q) >= 0.8 * len(x) for x in lines) else m.group(0)   # 行のほぼ全部だけ（「「四十九日」は shi-ju… と読む」「「カーテンも」の後に間」のような一部の指示は残す）
    def clean(ln):
        t = SPOKEN_QUOTE.sub(rep, ln)
        t = re.sub(r"(?<![.!?])\0(?=\s+[A-Z]|\s*$)", ".", t)          # 文の終わりだったら句点で閉じる（「She says in Japanese.」）
        return t.replace("\0", "")
    return "\n".join(ln if DIALOGUE_LINE.match(ln) else clean(ln) for ln in text.split("\n"))


def _int_bounds(shots, total):
    """カットの区切りを整数秒に丸める（Seedance は整数秒の区切りに従う：公式）。返り値 [(start, end)]。最後の終わり＝頼む秒数 total。
    どのカットも 1 秒以上にできないとき（カットの数が秒数より多い）は None（元の区切りのまま書く）"""
    n, total = len(shots), int(total)
    if n < 1 or total < n:
        return None
    ends = []
    for i, sh in enumerate(shots[:-1]):
        ends.append(max(int(round(float(sh["end"]))), (ends[-1] if ends else 0) + 1))
    ends.append(total)
    for i in range(n - 2, -1, -1):                                       # 後ろが詰まったら前へ寄せる
        ends[i] = min(ends[i], ends[i + 1] - 1)
    if ends[0] < 1:
        return None
    return list(zip([0] + ends[:-1], ends))


def render_video_ref(project, cut, refs, offset=0, model_key=SEEDANCE):
    """参照画像を渡すモデル向けの全文。モデル別の公式作法に合わせる。
    - Seedance：素材の結び付け（@ImageN）→ 一文の概要 → Shot N (start-ends): 本文 → セリフ `Name says in Japanese: {…}` → 全体の約束
    - Kling・Wan：対応表 → 一文の概要 → 配置 → Shot N (start-ends): 本文 → セリフ → 約束
    時間区切り形式・日本語の多い本文は汎用形式（render_video_ref_generic）"""
    if is_skill_prompt(prompt_body(project, cut)):
        return render_skill_prompt(project, cut, refs, offset, model_key)
    lang = prompt_lang(project)
    time_form = bool(re.search(r"^\s*\[\d+(?:\.\d+)?-\d+(?:\.\d+)?s\s*·", prompt_body(project, cut), re.M))
    if lang != "en" or _cjk_heavy(prompt_body(project, cut)) or time_form:
        return render_video_ref_generic(project, cut, refs, offset, model_key)   # 時間区切り形式は対応表＋本文＋定型文の組み立て
    spoken = LANG_NAME.get(project.get("settings", {}).get("language") or "ja", "Japanese")
    uses_board = offset == 1
    body_src = prompt_body(project, cut)
    shots = parse_shots(names_in_text(project, body_src, lang), cut.get("seconds"))
    raw_shots = parse_shots(body_src, cut.get("seconds"))                     # @id のままの話者名・本文を取るため
    decl = parse_shots((cut.get("prompt_en") or "").strip(), cut.get("seconds"))   # 「映る:」の宣言（送る本文からは外してある）をカットごとに取る
    if len(decl) != len(shots):
        decl = [{"on_screen": []}] * len(shots)
    for sh, rs, dc in zip(shots, raw_shots, decl):
        sh["dialogue"] = [(_line_speaker(cut, w, t), t) for w, t in rs["dialogue"]]   # 話す人はデータから
        sh["prose_raw"] = rs["prose"]
        sh["on_screen_raw"] = dc["on_screen"]
    has_lines = any(sh["dialogue"] for sh in shots)
    if not has_lines and cut.get("dialogue"):                                   # 本文にセリフ行が無ければ、脚本のセリフを最後のショットに付ける
        shots[-1]["dialogue"] = [(d.get("char", ""), (d.get("ja") or "").strip()) for d in cut["dialogue"]]
        has_lines = True
    elif has_lines and cut.get("dialogue"):                                     # 保険：本文に無い脚本のセリフを最後のショットに補う（抜けると別の人が話してしまう）
        present = {_norm_line(ja) for sh in shots for _, ja in sh["dialogue"]}
        missing = [(d.get("char", ""), (d.get("ja") or "").strip()) for d in cut["dialogue"] if _norm_line((d.get("ja") or "").strip()) not in present]
        if missing and len(missing) < len(cut["dialogue"]):
            shots[-1]["dialogue"] = list(shots[-1]["dialogue"]) + missing
    ids = _speaker_ids(shots, cut)
    speech = _speech_map(cut, _rnd(project, "dialogue") == "script")
    ref_lines, nums = _ref_lines(project, refs, offset, model_key, lang, uses_board)
    staging = staging_block(project, cut, lang)
    style = _video_style(project)
    loc = P.find_asset(project, cut.get("location") or "")
    loc_name = asset_name(project, loc[1], lang) if loc else "the scene"
    secs = cut.get("seconds") or 0

    acting = _acting_map(cut)
    if _rnd(project, "dialogue") == "text":                                     # FW の render.dialogue が text：脚本のセリフの文のまま・演技の英文を差し込まない
        speech, acting = {}, {}
    house, pc = _rnd(project, "house_rules"), _rnd(project, "people_count")    # 本体の決まり文句・映る人の数の文（FW の render。書かなければ付ける）
    sty = f", {style}" if _rnd(project, "style_text") else ""                   # 画風の文（FW の render.style_text が false なら付けない）

    def say(who, text, introduced):
        t = speech_for(speech, text)
        act = acting_phrase(project, who, acting_for(acting, text), lang, cut=cut)
        if model_key == SEEDANCE:
            return _dialogue_flash(project, who, t, ids, nums, spoken, lang, acting_for(acting, text), via=_via_of(cut, who), present=_in_cut(cut, who),
                                   present_narrator=bool(_is_narrator(who) and (na := P.narrator_asset(project)) and _in_cut(cut, na["id"])))
        return _dialogue_seedance(project, who, t, ids, nums, spoken, lang, model_key, acting=act, via=_via_of(cut, who), present=_in_cut(cut, who))

    if model_key == SEEDANCE:
        # Seedance：公式の手引きの順（素材の対応 → 一文の概要 → カットごと → 全体の約束）で組む。音の約束は頭と末尾。
        # 配置・視線・話し方の共通の決まり文句（Kling・Wan の形で使う文）は付けない（Seedance の公式の手引きで確かめた書き方だけで書く）
        from . import models as _M
        secs = _M.cut_seconds(project, _src_model(model_key), cut)   # 頼む秒数（整数）
        bounds = _int_bounds(shots, secs) if _rnd(project, "round_shots") else None   # 整数秒の区切り（公式：整数秒の区切りに従う）。FW の render.round_shots が false なら FW の秒のまま送る
        binds, seen_b = [], set()
        if uses_board:
            binds.append(f"{image_tag(model_key, 1)} is the first frame of the video; start from exactly this frame.")
        for i, (kind, asset, _img) in enumerate(refs):               # 素材を 1 つずつ番号と役割で結ぶ（公式：素材ごとに文で結び付ける）
            if asset["id"] in seen_b:
                continue
            seen_b.add(asset["id"])
            tag, name = image_tag(model_key, i + 1 + offset), asset_name(project, asset, lang)
            if kind == "guide":
                binds.append(f"{tag} " + asset["plain_en"])
            elif kind == "continuity":
                binds.append(f"{tag} is {cont_desc(asset)}: use it as the exact first frame and continue forward from that moment.")
            elif kind == "characters":
                binds.append(f"{tag} is used for the face, hairstyle and clothes of {name}; the background of that image is not used.")
            elif kind == "locations":                                 # 舞台に背景の人がいる作品（extras_en）では「画像の中の人を使わない」と書かない
                binds.append(f"{tag} is used for the space, furnishings and light of the location {name}" + ("." if location_extras(project, cut) else "; any people in that image are not used."))
            else:
                binds.append(f"{tag} is used for the shape, material and colour of the prop {name}.")
        if house and sum(1 for k, _a, _i in refs if k == "characters" and _a["id"] in seen_b) and len({a_["id"] for k, a_, _i in refs if k == "characters"}) >= 2:
            binds.append(SD_FLASH_NO_SWAP)
        parts = [SD_NO_TEXT_MUSIC] + ([" ".join(binds)] if binds else [])
        parts.append(f"A scene of a {'film' if P.is_longform(project) else 'short drama'} in {loc_name}{sty}." + (" " + people_count_line(project, cut) if pc else ""))   # 画面の向き・長さは書かない（公式：生成の設定値は文に書かない。API の項目で渡す）
        for i, sh in enumerate(shots):
            st_, en_ = bounds[i] if bounds else (sh["start"], sh["end"])
            body = f"Shot {i + 1} ({st_:g}-{en_:g}s): " + " ".join(sh["prose"]).strip()
            if sh["sound"]:
                body += " " + " ".join(f"<{x.rstrip('.')}>" for x in sh["sound"])   # 効果音は <…>（公式の記号）
            for w, t in sh["dialogue"]:
                body += " " + say(w, t, set())                         # 気持ちと言語を前に置き、セリフは {…}。後ろには何も足さない（公式：字幕が出やすい）
            parts.append(body.strip())
        if house:                                                      # 末尾の約束（言語・声・台詞どおり・目・人物の保持）は本体の決まり文句（FW の render.house_rules が false なら付けない）
            parts.append((SD_FLASH_LINES.format(spoken=spoken) + SD_LINES_RULE if has_lines else SD_FLASH_SILENT) + " " + SD_FLASH_CONSTRAINTS)
    else:
        parts = ["Asset bindings: " + "; ".join(x.rstrip(".") for x in ref_lines) + "."] if ref_lines else []
        parts.append(f"{_fr(project, True)} {'' if P.is_flow2(project) else 'live-action '}{'film' if P.is_longform(project) else 'short drama'}, one scene in {loc_name}, {secs:g} seconds{sty}." + (" " + people_count_line(project, cut) if pc else ""))
        if staging:
            parts.append(staging)
        multi = len(shots) > 1
        for i, sh in enumerate(shots):
            prose = " ".join(sh["prose"]).strip()
            head = f"Shot {i + 1} ({sh['start']:g}-{sh['end']:g}s): " if multi else (KLING_ONE_SHOT if model_key == KLING else "")   # Kling は時間の区切りが無いと勝手に切る：1 カットのビートは「切らない」
            body = head + prose
            if sh["sound"]:
                body += " " + " ".join(f"<{x.rstrip('.')}>" for x in sh["sound"])
            for w, t in sh["dialogue"]:
                body += " " + say(w, t, set())
            parts.append(body.strip())
        if model_key == KLING:                                       # Kling：会話は一人ずつ・無言は肯定文・決まり文句の否定は字幕と BGM だけ（公式「否定の文は失敗を増やしうる」）
            if house:
                parts.append(spoken_rule(spoken, shots, cut) + " " + KLING_TALK_RULE if has_lines else SILENT_RULE_POSITIVE)
                parts.append(constraints_for(project, cut, KLING_CONSTRAINTS if pc else KLING_CONSTRAINTS.replace(KLING_ONLY_NAMED, "")))
            else:                                                    # 殻だけ：公式の会話の書き方・字幕と BGM の否定・参照画像に合わせる文（＋映る人の数の文）
                parts.append(KLING_TALK_RULE if has_lines else None)
                parts.append(constraints_for(project, cut, KLING_SHELL + (KLING_ONLY_NAMED.rstrip() if pc else "")).rstrip())
        else:
            if house:
                parts.append(spoken_rule(spoken, shots, cut) if has_lines else SILENT_RULE)
                parts.append(constraints_for(project, cut, SEEDANCE_CONSTRAINTS if pc else SEEDANCE_CONSTRAINTS.replace(SEEDANCE_NO_TWIN, "").replace(NO_EXTRAS_LEARNED, "")))
            else:                                                    # 殻だけ：字幕・ロゴ・BGM の否定と参照画像に合わせる文（＋分身なしの文）
                parts.append((SEEDANCE_SHELL + (SEEDANCE_NO_TWIN if pc else "")).rstrip())
    if cut.get("extra_ja"):
        parts.append("Additional direction: " + cut["extra_ja"].strip())
    if cut.get("negative_en"):
        parts.append("Avoid: " + cut["negative_en"].strip())
    if model_key == SEEDANCE:
        parts.append(SD_NO_TEXT_MUSIC)                               # 公式：音の決まりは頭と末尾に 1 回ずつ
    return "\n".join(p for p in parts if p is not None)




def render_video_ref_generic(project, cut, refs, offset=0, model_key=SEEDANCE):
    """参照画像を渡すモデル向けの全文：先頭に対応表（@Scene / @Name: <<<Image N>>>）、本文（名前で呼ぶ）、末尾に定型文。
    言語は settings.prompt_language（既定 en）。セリフは話す言語（settings.language）のまま"""
    lang = prompt_lang(project)
    spoken = LANG_NAME.get(project.get("settings", {}).get("language") or "ja", "Japanese")
    header, seen = [], {}
    for i, (kind, asset, _img) in enumerate(refs):
        n = i + 1 + offset
        tag = image_tag(model_key, n)                            # モデル公式の参照タグ（Seedance・Wan は @ImageN／Kling は @image_N）
        if asset["id"] in seen:                                  # 同じ素材の 2 枚目以降は同じ行に足す
            header[seen[asset["id"]]] += " " + tag
            continue
        name = asset_name(project, asset, lang)
        if model_key in (SEEDANCE, KLING) and lang == "en":   # Kling も同じ形（@ は素材にしか使えないので「@名前:」の形にしない）。Seedance 公式：番号と役割を文で結ぶ（「画像 1 の人物を…とする」）
            role = {"locations": "the location", "props": "the prop"}.get(kind)
            label = f"{tag} is {role} {name}." if role else f"{tag} is {name}."
        elif lang == "en":
            label = f"@Scene: {name} {tag}" if kind == "locations" else f"@{name}: {tag}"
        else:
            label = f"@シーン：{name} {tag}" if kind == "locations" else f"@{name}：{tag}"
        seen[asset["id"]] = len(header)
        header.append(label)
    if model_key == SEEDANCE and lang == "en":                     # 声の見本（Seedance：@Audio N と人物を文で結ぶ）
        for vi, (who, _v) in enumerate(voice_refs(project, cut, model_key)):
            if _narrates_unseen(project, cut, who):                    # 映っていない語り手：名前を書かない（書くとその人が画面に出る）
                header.append(f"@Audio{vi + 1} is the voice of the off-screen narrator; the voice-over is spoken with this voice timbre.")
                continue
            header.append(f"@Audio{vi + 1} is the voice of {asset_name(project, who, lang)}; {asset_name(project, who, lang)} speaks with this voice timbre."
                          + (" The off-screen voice-over is spoken in this same voice." if _narrates(project, cut, who) else ""))
    staging = staging_block(project, cut, lang)               # 配置の固定指示（全ショット共通）
    house, pc, as_text = _rnd(project, "house_rules"), _rnd(project, "people_count"), _rnd(project, "dialogue") == "text"   # FW の render（書かなければ今までどおり）
    if pc:
        staging = (people_count_line(project, cut, lang) + ("\n" + staging if staging else ""))   # 先に人数を言い切る。映る人の数の文（render.people_count）
    body = names_in_text(project, prompt_body(project, cut), lang).strip()
    speech_of = {} if as_text else _speech_map(cut, _rnd(project, "dialogue") == "script")            # 表示用の文言 → 話す用の表記（読み仮名版があればそれ。正規化した文言でも引ける）。render.dialogue が text なら脚本の文のまま
    acting_of = {} if as_text else _acting_map(cut)
    tempo = tempo_phrase(project) if house else None           # 話す速さの文は本体の決まり文句（render.house_rules）

    def _line(m):                                              # 本文中の「Dialogue: 名前: 「…」」をモデル別の記法に置き換える
        who, text = m.group(1).strip(), m.group(2).strip()
        return dialogue_notation(model_key, speaker_label(project, who, lang), speech_for(speech_of, text), spoken, tempo,
                                 acting_phrase(project, who, acting_for(acting_of, text), lang, cut=cut))
    body = "\n".join(DIALOGUE_LINE.sub(_line, ln) for ln in body.split("\n"))
    if not any(DIALOGUE_LINE.match(ln) for ln in prompt_body(project, cut).split("\n")):   # 本文にセリフが無ければ末尾にまとめて付ける
        for d in cut.get("dialogue", []):
            who = speaker_label(project, d.get("char", ""), lang)
            body += "\n" + dialogue_notation(model_key, who, speech_text((d.get("ja") if as_text else d.get("speech")) or d.get("ja") or ""), spoken, tempo,
                                             "" if as_text else acting_phrase(project, d.get("char", ""), {**{k: d.get(k, "") for k in ("voice_en", "face_en", "direction_en", "to", "gaze")}, "to_offscreen": bool(d.get("to_offscreen")), "to_object": bool(d.get("to_object"))}, lang, cut=cut))
    if not house:
        pass                                                   # 話す約束・無言の文は本体の決まり文句（render.house_rules が false なら付けない）
    elif cut.get("dialogue"):
        body += ("\n" + SPOKEN_RULE.format(spoken=spoken)                                   # 英語版は共通の約束（感情は顔と声ではっきり、体は日常サイズ。相手を見てカメラを見ない）
                 if lang == "en" else f"\n話すのは上のセリフだけ（{SPOKEN_JA.get(spoken, spoken)}のみ）。他の発話・語りは無し。自然な会話の速さで話し、尺を埋めるために引き延ばしたり間を空けたりしない。")
    else:
        body += ("\nNo dialogue in this shot: nobody speaks, no voice-over, no narration; ambient sound only. The people still keep moving the whole time with clear everyday actions and readable faces."
                 if lang == "en" else "\nこのショットにセリフは無い：誰も話さない、ナレーションも無し。環境音のみ。人物は日常の動作と分かる表情で動き続ける。")
    cont = next((i + 1 + offset for i, (k, _, _) in enumerate(refs) if k == "continuity"), None)
    if cont:                                                    # 最初の 1 コマから始める指示
        tag = image_tag(model_key, cont)
        body += ("\n" + (f"Opening frame: {tag} is the composed opening frame of this shot. Begin from exactly that layout: the same positions of the people and props, "
                          f"the same furniture, lighting, time of day and color grading. Only the camera and the described action change."
                          if lang == "en" else
                          f"最初の画: {tag} はこのショットの最初の 1 コマ。人物と小道具の位置、家具、光、時間帯、色調をそのまま引き継いで始める。変わるのはカメラと描写された動きだけ。"))
    if model_key == SEEDANCE:                                     # Seedance：時間区切りを公式の整数秒の形に（[0-3s · 見出し] → [0s-3s] 見出し:）
        body = SD_TIME_HEAD.sub(lambda m: f"[{round(float(m.group(1)))}s-{round(float(m.group(2)))}s] {m.group(3).strip()}:", body)
    parts = header + ([staging] if staging else []) + [body]   # 対応表 → 配置（固定）→ 本文 → 定型文
    if cut.get("extra_ja"):
        parts.append(("Additional direction: " if lang == "en" else "補足の演出: ") + cut["extra_ja"].strip())
    if cut.get("negative_en"):
        parts.append(("Avoid: " if lang == "en" else "避けること: ") + cut["negative_en"].strip())
    foot = VIDEO_FOOTER[lang].format(style=_video_style(project)).split("\n")
    style_i, house_i = (2, (1, 4)) if lang == "en" else (1, (3,))   # 定型文の行：画風の行・本体の決まり文句の行（字幕・文字・BGM の否定の行は殻なので残す）
    foot = [x for k, x in enumerate(foot) if not (k == style_i and not _rnd(project, "style_text")) and not (k in house_i and not house)]
    parts.append("\n".join(foot))
    if model_key == SEEDANCE and lang == "en":                    # 否定が公式に効くのは字幕と音だけ：BGM は同義語を並べ、頭と末尾に 1 回ずつ（Seedance の公式の手引き）
        parts = [SD_NO_TEXT_MUSIC] + parts + ([SD_LINES_RULE] if cut.get("dialogue") or has_dialogue_lines(prompt_body(project, cut)) else []) + [SD_NO_TEXT_MUSIC]
    return "\n".join(p for p in parts if p)


SD_TIME_HEAD = re.compile(r"^\[(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)s\s*·\s*([^\]]*)\]", re.M)
SD_NO_TEXT_MUSIC = "No subtitles, captions or on-screen text. No background music, no score, no soundtrack, no melody; only the voices and natural sounds of the scene."
SD_LINES_RULE = ("Speak the lines exactly as written, adding or omitting no words; each person's lips move only during their own line, "
                 "and the voice always comes from the person who says it; one person speaks at a time.")


def has_dialogue_lines(body):
    return any(DIALOGUE_LINE.match(ln) for ln in (body or "").split("\n"))


def _first_mention_order(project, cut, refs):
    """Seedance：参照画像を上げる順＝人物が初めて出る順（ずれると人物が入れ替わる：公式 FAQ「人物の対応の誤り」）。
    人物の画像だけを本文で初めて出る順に並べ替え、場所・小道具・継続フレームなどはその位置のまま"""
    body = prompt_body(project, cut) or ""
    def pos(item):
        aid = item[1].get("id", "")
        i = body.find("@" + aid)
        return i if i >= 0 else 10 ** 6
    slots = [i for i, r in enumerate(refs) if r[0] == "characters"]
    people = sorted((refs[i] for i in slots), key=pos)
    out = list(refs)
    for i, r in zip(slots, people):
        out[i] = r
    return out


FILM_GUIDE = {"id": "_film_layout", "name_ja": "配置の参照（3D・手描き・キー画像）", "name_en": "the director's layout reference (3D blocking or sketch); follow its composition, the positions and poses of the people and the camera angle, not its colors or faces",
              "plain_en": "is the director's layout reference (3D blocking, sketch or key frame): follow its composition, positions, poses and camera angle; take faces and clothing from the other references."}


KLING_STRAY_AT = re.compile(r"@(?!image_\d+(?![A-Za-z0-9_]))")   # Kling の書き方で、参照画像（@image_N）でない @（当たらない @ があると断る送り先がある）
LAB_TAG_RE = re.compile(r"\blab:\s*", re.I)   # 映画の技法の印「lab:insert」の「lab:」（動画モデルの知らない語なので、送る文では技法名だけにする）


def render_video(project, cut, model):
    """動画生成用のプロンプトと参照画像。Film Studio の演出（カメラ・動き・照明・色・画風のプリセット）と、シーン札につないだ画像を足す"""
    token = _SRC_MODEL.set(model)
    try:
        return _render_video_styled(project, cut, _styled(model))
    finally:
        _SRC_MODEL.reset(token)


def _render_video_styled(project, cut, model):
    film =[("guide", dict(FILM_GUIDE, id=f"_film_layout{i}"), {"path": r["path"], "upload_url": None, "upload_url_at": None})   # 1 枚ずつ別の id（同じ id だと 2 枚目の説明が抜ける）
            for i, r in enumerate([r for r in (cut.get("film_refs") or []) if r.get("path")][:2])]
    if film:
        import copy
        cut = copy.deepcopy(cut)
        cut["_guide_refs"] = list(cut.get("_guide_refs") or []) + film
    prompt, refs, uses_board = _render_video(project, cut, model)
    if model.key == KLING:                                           # Kling の書き方：@image_N 以外の @ を外す
        prompt = KLING_STRAY_AT.sub("", prompt)
    from . import film as FS
    d = FS.direction_text(cut)
    if d:
        prompt = prompt.rstrip() + "\nCinematography: " + d
    return LAB_TAG_RE.sub("", prompt), refs, uses_board


def _render_video(project, cut, model):
    """動画生成用のプロンプトと参照画像。返り値: (prompt, [(kind, asset, image)], uses_board)。model.key は書き方の型（style_key）"""
    uses_board = cut.get("mode", "storyboard") == "storyboard" and P.selected_version(cut, "board") is not None
    guides = list(cut.get("_guide_refs") or [])                         # 部分差し替えのアンカー・添付画像（one_shot_cut が付ける。保存はしない）
    refs, _dropped, _cont = plan_refs(project, cut, max(1, model.max_refs - len(guides)), uses_board=uses_board, extract=not P.is_read_only())
    refs = refs + guides   # 継続フレーム → 人物・小道具 → 場所 の順で上限に収める（見るだけのときは切り出さない）
    if model.key == SEEDANCE:
        refs = _first_mention_order(project, cut, refs)
    prompt = render_video_ref(project, cut, refs, 1 if uses_board else 0, model.key)
    return prompt, refs, uses_board


def swap_asset(project, n, old_id, new_id):
    """カット内の @old を @new に置き換える（characters/props/location・prompt_en・セリフの話者）"""
    old_id, new_id = old_id.lstrip("@"), new_id.lstrip("@")
    if not P.find_asset(project, new_id):
        raise KeyError(f"素材 '{new_id}' が登録されていません")
    cut = P.get_cut(project, n)
    for key in ("characters", "props"):
        seen = []
        for r in cut.get(key, []):
            r2 = f"@{new_id}" if r.lstrip("@") == old_id else r
            if r2 not in seen:                              # 入れ替え先がすでに居る場合は重複させない
                seen.append(r2)
        cut[key] = seen
    if cut.get("location", "").lstrip("@") == old_id:
        cut["location"] = f"@{new_id}"
    cut["prompt_en"] = re.sub(rf"@{re.escape(old_id)}\b", f"@{new_id}", cut.get("prompt_en", ""))
    for d in cut.get("dialogue", []):
        if d.get("char", "").lstrip("@") == old_id:
            d["char"] = f"@{new_id}"
    P.mark_dirty(project, n)
    return cut


# ---------------------------------------------------------------- ビートの一部だけを直す（部分差し替え）

FIX_PRESETS = {                                                       # 作り直しの定型の直し：画面の名前と足す英文（英文は固定。{people}＝そのカットに映る人）
    "no_extra": ("余計な人を消す", "No other person anywhere in the frame; {people} {only}."),
    "no_wide": ("引きの画にしない", "The whole clip is this one shot only: no wide shot, no other room."),
    "in_place": ("最初から所定の位置に", "{people} {be} already in place in the very first frame."),
    "no_lens": ("カメラ目線をやめる", "The eyes never look into the lens."),
    "closer": ("もっと寄る", "A tighter close-up: the face fills the frame from the chin to the top of the head."),
    "no_dup": ("同じ人が 2 人映るのをなくす", "{people} {be} shown exactly once; the same person never appears twice in the frame."),   # よくある直し
    "no_smile": ("笑顔をやめる", "No smile at any moment: the mouth stays closed or neutral, the eyes stay serious."),
    "no_move": ("余計な動きをなくす", "No standing up, sitting down, walking or hand gestures: the body stays as it is; only the face and the words move."),
}
ANCHOR_GUIDE = {"id": "_anchor", "name_ja": "残すカットの 1 コマ", "name_en": "Camera setup of this shot",
                "plain_en": "shows the camera setup of this shot: keep its background, light and color; it only shows the look of the shot."}
ATTACH_GUIDE = {"id": "_attach", "name_ja": "直しの参考画像", "name_en": "Reference picture for this fix",
                "plain_en": "is a reference picture for this fix; follow it only for what the fix asks."}


def _shot_blocks(text):
    """時間区切りの見出しで本文を分ける。返り値 [(見出しのラベル, 本文の行)]（見出しが無ければ全体を 1 つ）"""
    lines = (text or "").split("\n")
    heads = [i for i, ln in enumerate(lines) if SHOT_HEAD_RE.match(ln)]
    if not heads:
        return [("", [ln for ln in lines if ln.strip()])]
    out = []
    for k, i in enumerate(heads):
        j = heads[k + 1] if k + 1 < len(heads) else len(lines)
        out.append(((SHOT_HEAD_RE.match(lines[i]).group(4) or "").strip(), lines[i + 1:j]))
    return out


def fix_extra_en(project, on_ids, presets=(), text_ja=""):
    """作り直しで本文の最後に足す文（定型の英文 ＋ 自由記入はそのまま）"""
    names = [speaker_label(project, "@" + r, "en") for r in on_ids] or ["the person"]
    people = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    only = "is the only person in the frame" if len(names) == 1 else "are the only people in the frame"
    be = "is" if len(names) == 1 else "are"
    out = [FIX_PRESETS[k][1].format(people=people, only=only, be=be) for k in presets if k in FIX_PRESETS]
    if (text_ja or "").strip():
        out.append(text_ja.strip())                                   # 日本語のまま足す（守られるかはモデルによる）
    return " ".join(out)


def one_shot_cut(project, cut, shot_idx, gen_secs, extra_en="", guides=(), durs=None):
    """ビートのうち計画のカット shot_idx（0 始まり。続いた複数なら一覧）だけを、gen_secs 秒のビートにした写しを返す（保存しない）。
    複数のときは、各カットの時間区切りを durs（実際の動画で測った長さ）に合わせて付け直す（最後のカットは gen_secs まで）。
    そのカットのセリフだけ残し、映らない人の配置と blocking_en（画面外の人の位置を含む）を外す。前のビートとのつながり・絵コンテは使わない。
    guides＝足す参照 [(“guide”, 説明, 画像)]（アンカー・添付画像）"""
    import copy
    c = copy.deepcopy(cut)
    c.pop("film_refs", None)                                          # 部分差し替えには Film Studio の配置の参照・演出を付けない（アンカーと食い違う）
    c.pop("direction", None)
    idxs = list(shot_idx) if isinstance(shot_idx, (list, tuple)) else [shot_idx]
    blocks = _shot_blocks(c.get("prompt_en") or "")
    bad = [i for i in idxs if not 0 <= i < len(blocks)]
    if bad:
        raise ValueError(f"カット {bad[0] + 1} は計画にありません（計画のカットは {len(blocks)} 個）")
    durs = list(durs or [])
    def times():                                                      # 各カットの [始, 終]（秒）
        t, out = 0.0, []
        for k in range(len(idxs)):
            e = gen_secs if k == len(idxs) - 1 else round(t + (durs[k] if k < len(durs) else gen_secs / len(idxs)), 2)
            out.append((t, e)); t = e
        return out
    def head(t, label):
        return f"[{t[0]:g}-{t[1]:g}s" + (f" · {label}]" if label else "]")
    span = times()
    out, body_all = [], []
    for k, i in enumerate(idxs):
        label, body = blocks[i]
        out += [head(span[k], label)] + body
        body_all += body
    c["prompt_en"] = "\n".join(out + ([extra_en] if extra_en else []))
    jb = _shot_blocks(c.get("prompt_ja") or "")
    if len(jb) == len(blocks):                                       # 画面で見る日本語版も同じカットだけに（送るのは英語版）
        c["prompt_ja"] = "\n".join(x for k, i in enumerate(idxs) for x in [head(span[k], jb[i][0])] + jb[i][1])
    text = _norm_line("\n".join(body_all))
    c["dialogue"] = [d for d in c.get("dialogue") or [] if d.get("ja") and _norm_line(d["ja"]) and _norm_line(d["ja"]) in text]
    on = []
    for ln in body_all:
        if ON_SCREEN_RE.match(ln):
            on += [m.lstrip("@") for m in P.mentions(ON_SCREEN_RE.match(ln).group(1)) if m.lstrip("@") not in on]
    if on:
        keep = lambda r: str(r).lstrip("@") in on or str(r).lstrip("@").split(":")[0] in {x.split(":")[0] for x in on}
        c["characters"] = [r for r in c.get("characters") or [] if keep(r)]
        c["props"] = [r for r in c.get("props") or [] if keep(r)]
        c["placements"] = {k: v for k, v in (c.get("placements") or {}).items() if keep(k)}
    c["blocking_en"] = ""
    c.update(seconds=gen_secs, keyframe_on=False, mode="reference", link_to_next=False, _guide_refs=list(guides))
    return c
