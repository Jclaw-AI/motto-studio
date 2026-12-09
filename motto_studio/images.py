"""素材画像（人物・場所・小道具）の生成／取り込み／微修正と、絵コンテ画像の生成"""
import json
import re
import shutil
import threading
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import project as P
from . import models as M
from . import prompts as PR
from . import generation as F
from . import presets

FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"   # mock 画像のラベル用


def _noop(msg, done=None, total=None):
    pass


def _next_path(dirpath, prefix, ext=".png"):
    """連番で空いているファイル名"""
    dirpath.mkdir(parents=True, exist_ok=True)
    n = 1
    while (dirpath / f"{prefix}{n}{ext}").exists():
        n += 1
    return dirpath / f"{prefix}{n}{ext}"


def _mock_card(dest, title, subtitle="", color=(60, 90, 140), size=(1080, 1920)):
    """課金せずに動作確認するための疑似画像（既定 9:16、素材シートは 16:9。ラベル入り）"""
    w, h = size
    img = Image.new("RGB", (w, h), color)
    d = ImageDraw.Draw(img)
    try:
        f1 = ImageFont.truetype(FONT, 96)
        f2 = ImageFont.truetype(FONT, 48)
    except OSError:
        f1 = f2 = ImageFont.load_default()
    d.rectangle([40, 40, w - 40, h - 40], outline=(255, 255, 255), width=8)
    d.text((w // 2, h // 2 - 100), title, fill=(255, 255, 255), font=f1, anchor="mm")
    if subtitle:
        d.text((w // 2, h // 2 + 40), subtitle[:40], fill=(230, 230, 230), font=f2, anchor="mm")
    d.text((w // 2, h - 120), "MOCK", fill=(255, 200, 0), font=f2, anchor="mm")
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(dest, "PNG")
    return dest


def _fetch_image(result, dest):
    """生成の結果から画像を保存する（mock なら疑似画像）"""
    url = M.image_url_from_result(result)
    F.download(url, dest)
    with Image.open(dest) as im:
        im.verify()                                       # 壊れた画像を掴まないよう検証
    return dest


def _asset_dir(project, kind, aid):
    """素材の画像フォルダ。外見（id:look）は assets/<kind>/<id>/looks/<look>/"""
    base = P.paths(project)["assets"] / kind
    if ":" in aid:
        pid, _, look = aid.partition(":")
        return base / pid / "looks" / look
    return base / aid


def labeled_copy(project, kind, asset, image, label):
    """参照画像の上部に黒帯＋名前を焼き込んだ複製を作る（複数人物を渡すときの取り違え防止）。
    元画像は触らない。ラベルの高さは元画像の高さから決めて固定する"""
    src = P.PROJECTS_DIR / project["slug"] / image["path"]
    dest = src.with_name(src.stem + "_label.png")
    if dest.exists() and dest.stat().st_mtime >= src.stat().st_mtime and image.get("label_text") == label:
        return dest
    with Image.open(src) as im:
        im = im.convert("RGB")
        w, h = im.size
        font_px = max(24, int(h * 0.04))
        bar = font_px * 2
        canvas = Image.new("RGB", (w, h + bar), (0, 0, 0))
        canvas.paste(im, (0, bar))
        d = ImageDraw.Draw(canvas)
        try:
            f = ImageFont.truetype(FONT, font_px)
        except OSError:
            f = ImageFont.load_default()
        d.text((w // 2, bar // 2), label, fill=(255, 255, 255), font=f, anchor="mm")
        canvas.save(dest, "PNG")
    image["label_text"] = label
    return dest


def ref_url_labeled(project, kind, asset, image, label):
    """ラベル付き複製をアップロードして URL を返す（3 日超で上げ直し）"""
    from datetime import datetime, timedelta
    dest = labeled_copy(project, kind, asset, image, label)
    fresh = False
    if image.get("label_url") and image.get("label_url_at"):
        try:
            fresh = datetime.now() - datetime.fromisoformat(image["label_url_at"]) < timedelta(days=3)
        except ValueError:
            fresh = False
    if fresh and (F.MODE == "real") == (not str(image["label_url"]).startswith("mock://")):
        return image["label_url"]
    image["label_url"] = F.upload(dest)
    image["label_url_at"] = P.now_iso()
    return image["label_url"]


# ----------------------------------------------------------------------
# 素材
# ----------------------------------------------------------------------

ASSET_ASPECT = "16:9"                                 # 素材シートは横長 1 枚（顔＋正面・横・背面などを並べる）
_LAYOUT_NEG = re.compile(r"[^.]*\b(grid|panel|collage|split screen|multiple views|character sheet)\b[^.]*\.\s*", re.I)


_NOT_PAPER = ("This is NOT a photo of a printed page: no paper, no card, no board, no mat, no table, no wall, no desk surface, "
              "no borders, no margins, no frames, no drop shadow of a sheet. The white background is flat and fills the entire image edge to edge.")


def _asset_negative(project):
    """素材用のネガティブ：レイアウト禁止（コマ割り・複数ビュー禁止）の文だけ外し、「紙に印刷した風」を禁止する文を足す"""
    return (_NOT_PAPER + " " + _LAYOUT_NEG.sub("", PR.negative_text(project))).strip()


PANEL_NAMES = ("TOP-RIGHT", "BOTTOM-LEFT", "BOTTOM-RIGHT")
PANEL_FILL = ("the same place from a different angle (three-quarter or opposite side), showing more of the surroundings",
              "high-angle bird's-eye view from above that shows the layout of the space",
              "low-angle close view with an object of the place in the foreground and the main structure behind it, cinematic depth")


def location_panels(asset, project=None):
    """舞台の 4 面の割り当て。左上は全体の引き、残り 3 面は立ち位置（anchors）の場所を、そこに立つ人の背景になる向きで写す（玄関で話す場面なのに画像が奥の座敷だけで、動画モデルが玄関を想像して変な画になった）。立ち位置が 3 つ未満なら残りは従来の別角度・真上・寄り"""
    spots = P.spots_for_image(project, asset)                             # シーンでよく使う立ち位置から 3 つ（先頭 3 つではない）
    if len(spots) > 3:                                                     # シーンで使う立ち位置が 4 つ以上：4 面すべてを立ち位置に（全体の引きを省く）
        names = ("TOP-LEFT",) + PANEL_NAMES
        return " ".join(f"{n}: an eye-level medium view of the spot where people stand in the story ({a['en'].strip().rstrip('.')}), framed as the background a person standing there would have, "
                        f"showing that spot and its immediate surroundings clearly (doors, walls, furniture and fittings right there), with nobody in it." for n, a in zip(names, spots)) + " "
    out = ["TOP-LEFT: eye-level wide establishing shot of the whole place from the main viewpoint."]
    for k, name in enumerate(PANEL_NAMES):
        if k < len(spots):
            where = spots[k]["en"].strip().rstrip(".")
            out.append(f"{name}: an eye-level medium view of the spot where people stand in the story ({where}), framed as the background a person standing there would have, "
                       f"showing that spot and its immediate surroundings clearly (doors, walls, furniture and fittings right there), with nobody in it.")
        else:
            out.append(f"{name}: {PANEL_FILL[k]}.")
    return " ".join(out) + " "


def _place_lettering(asset):
    """舞台の画像の文字：話に要る文字（shows_en。店ごとの提灯の屋号など）だけを描き、ほかは文字なし"""
    shows = (asset.get("shows_en") or "").strip().rstrip(".")
    return f"no text or labels except this, sharp and legible where it appears: {shows}." if shows else "no text, no labels."


def asset_aspect(project, kind):
    """素材の画像の比率：Film Studio の舞台は作品の向き（動画の背景にそのまま使う）、ほかは横長のシート"""
    return P.aspect_of(project) if kind == "locations" and _is_film(project) else ASSET_ASPECT


def asset_prompt(project, kind, asset, head=None, subject=None):
    """素材画像を新規生成するときの標準プロンプト。白背景の「参照シート」を 1 枚（16:9）で出す。
    head・subject＝断られたあとに直した頭の文（画風）と見た目の文（rethink。並べ方と否定文は変えない）"""
    style = head or presets.sheet_style(project["style"].get("art_style"), kind)   # カット用の画風文（縦型・浅い被写界深度）はシートに合わないので種類別の専用文を使う
    neg = _asset_negative(project)
    if kind == "locations" and (asset.get("extras_en") or "").strip():
        neg = PR.EXTRAS_NEG_RE.sub("", neg)                                # 背景の人がいる舞台では「背景に人なし」の否定文を外す
    own = (asset.get("image_prompt_en") or "").strip()
    if own and not head and not subject:                                # FW が書いた画像の文（受け口 assets の image_prompt_en）：あとに作品のスタイルの文を続けて 1 段落の説明文にする（画像モデルが読みやすい形）。
        from . import framework as FW
        if not FW.image_opt(project, "style_text"):                    # FW の image.style_text が false：FW が画風まで自分の文に書くので、作品のスタイルの文を足さない
            return own
        return medium_words(project, f"{own} {style}")                 # スタイルは作品の設定で、どの FW でも本体が効かせる（v8.1 で外してスターが効かなくなった）
    d = (subject or asset.get("description_en") or "").strip().rstrip(".")   # 末尾のピリオドは文の連結時に付け直す（「..」を防ぐ）
    if kind == "characters":
        body = (f"One wide 16:9 studio photograph on a seamless pure white background that fills the whole image, showing the same person four times. "
                f"Subject: {d}. "
                f"LEFT THIRD of the frame: a large head-and-shoulders portrait of the subject, cropped from the chest up, filling the full height, "
                f"looking straight into the camera with a calm neutral expression, sharp detail on the face, hair and collar. "
                f"RIGHT TWO-THIRDS: the same person standing full-length three times, equal size, evenly spaced, feet and shoes fully visible, "
                f"arms relaxed at the sides: (1) front view facing the camera, (2) three-quarter view turned slightly to the side, (3) back view seen from behind. "
                f"Exactly the same face, hairstyle, body, outfit, colors and accessories in all four depictions. Flat even soft lighting, faint soft shadow under the feet only, "
                f"no props other than what the outfit includes, no text, no labels, no frames, no other people.")
    elif kind == "locations" and _is_film(project):                     # Film Studio：舞台は 1 枚の画（動画の参照に 1 枚のまま細かく渡せる。4 コマは 1 コマが小さく細部が手本どおりにならない）
        spots = P.spots_for_image(project, asset)
        neg = PR.negative_text(project)                                    # 白背景・紙の否定文は要らない。コマ割り・コラージュの禁止は残す
        if (asset.get("extras_en") or "").strip():
            neg = PR.EXTRAS_NEG_RE.sub("", neg)
        body = (f"One single {asset_aspect(project, kind)} photograph of ONE place, a single continuous frame (not a grid, not a collage, no split panels, no borders): {d}. "
                + (f"Layout of the place: {asset['staging_en'].strip().rstrip('.')}. " if (asset.get("staging_en") or "").strip() else "")
                + "Eye-level wide establishing shot from the main viewpoint, showing the whole space where the story happens"
                + (": the spots where people stand in the story are all clearly visible (" + "; ".join(a["en"].strip().rstrip(".") for a in spots) + ")" if spots else "")
                + ". Sharp, high-resolution detail on the architecture, materials, surfaces and light, deep focus from foreground to background. "
                + ((f"Background people, as this place normally has them: {asset['extras_en'].strip().rstrip('.')}; they are small, in the middle distance or background, "
                    f"faces indistinct, busy with their own activities, none looking at the camera, and they never block the view of the place. ") if (asset.get("extras_en") or "").strip() else "No people, ")
                + _place_lettering(asset))
    elif kind == "locations":
        body = (f"One wide 16:9 image composed of four equal photographs in a 2x2 grid that fills the entire image edge to edge (no outer border, no paper, "
                f"only thin white lines between the four photographs), all showing the SAME place: {d}. "
                + (f"Layout of the place: {asset['staging_en'].strip().rstrip('.')}. " if (asset.get("staging_en") or "").strip() else "")
                + location_panels(asset, project)
                + "Identical architecture, furniture, materials, props, weather, time of day, light direction and color grading in all four panels; "
                "consistent mood and atmosphere. "
                + ((f"Background people in every panel, as this place normally has them: {asset['extras_en'].strip().rstrip('.')}; they are small, in the middle distance or background, "
                    f"faces indistinct, busy with their own activities, none looking at the camera, and they never block the view of the place. ") if (asset.get("extras_en") or "").strip() else "No people, ")
                + _place_lettering(asset))   # 背景の人
    else:
        body = (f"One wide 16:9 studio photograph on a seamless pure white background that fills the whole image edge to edge, "
                f"showing the SAME object several times as separate isolated cutouts, with no dividing lines, no frames, no paper: {d}. "
                f"ONE large main (hero) view of the object filling most of the frame, plus two to four smaller views of the same object arranged neatly "
                f"in the remaining space: other angles (side profile, back, top) and, if the object has states, its other states "
                f"(e.g. open and closed, sheathed and drawn, coiled and stretched). Every view is isolated as a clean cutout on white, "
                f"identical materials, colors, wear and details in all views, even soft studio light, only a faint contact shadow, "
                f"true-to-life scale between views, sharp focus. No people, no hands"
                + (f". In the main view the object clearly shows this, sharp and legible: {shows}. Everything else on the object looks the way such an object naturally looks in real life."
                   if (shows := (asset.get("shows_en") or "").strip().rstrip(".")) else ", no text, no labels."))   # 見せる物の文字・画面の中身（shows_en）はそのとおりに描く
    if kind in ("props", "locations") and (asset.get("shows_en") or "").strip():   # 見せる物の文字・画面は描くので、文字の禁止は字幕・透かしだけにする
        neg = re.sub(r",?\s*no (?:logos|readable signage)", "", neg)
    return medium_words(project, f"{style}\n{body}\n{neg}".strip())


ILLUSTRATED_WORDS = ((re.compile(r"\bstudio photograph\b"), "model-sheet image"), (re.compile(r"\bphotographs\b"), "images"),
                     (re.compile(r"\bphotograph\b"), "image"), (re.compile(r"\bin real life\b"), "in its world"))


def medium_words(project, text):
    """絵のスタイル（アニメ・3D アニメ・マンガ風・水彩）では、決まり文句の「写真」を「画像」に言い換える（
    3D アニメの作品で、素材の文が「スタジオの写真」と言い、人物の素材が実写になった）。実写のスタイルは今までの文のまま"""
    if presets.is_live((project.get("style") or {}).get("art_style")):
        return text
    for rx, rep in ILLUSTRATED_WORDS:
        text = rx.sub(rep, text)
    return text


def _generate_images(project, prompt, ref_paths, n, report, aspect="9:16", on_stage=None):
    """画像を n 枚作って一時ファイルの一覧を返す。ref_paths はローカルの画像パス。返り値 (endpoint, [ファイル], [request_id])"""
    if F.MODE == "dry":
        return "openai:dry", [], []
    from . import openai_image as OI
    am = image_model_key(project)
    if not am:
        raise F.GenFailed(gen_state(project)["why"])
    tmpdir = P.paths(project)["assets"] / "_tmp"
    tmpdir.mkdir(parents=True, exist_ok=True)
    refs = [r for r in ref_paths if r and not str(r).startswith("mock://")][:OI.MAX_REFS]
    if on_stage:
        on_stage("in_progress", None)
    outs = []
    for _ in range(max(1, n)):
        tmps, _usd = OI.generate_image(am, prompt, refs, tmpdir, aspect=aspect, report=report)
        outs += tmps
    return am, outs, []


def chosen_engine(project=None):
    """画像の供給元。OpenAI 互換の Images API（既定は APIRouter）だけ"""
    return "openai"


def _is_film(project):
    return bool(project) and ((project.get("settings") or {}).get("studio")) == "film"


GEN_REFS_MAX = 5                                                     # 生成のお手本の上限（外見の元の人物と合わせて 6 枚まで）


def gen_ref_paths(project, asset):
    """生成のお手本（参照画像）→ (ファイルの一覧, 呼び名の一覧)。
    asset["gen_refs"]：素材の id（その代表画像）か "file:<作品の中の相対パス>"（取り込んだ画像）"""
    base = P.PROJECTS_DIR / project["slug"]
    paths, names = [], []
    for r in (asset.get("gen_refs") or [])[:GEN_REFS_MAX]:
        if str(r).startswith("file:"):
            p = (base / str(r)[5:]).resolve()
            if base.resolve() in p.parents and p.exists():
                paths.append(p)
                names.append("an uploaded reference picture")
            continue
        found = P.find_asset(project, str(r))
        im = P.primary_image(found[1]) if found else None
        if im and (base / im["path"]).exists():
            paths.append(base / im["path"])
            k, a = found
            names.append(f"{a.get('name_en') or a.get('name_ja') or r} ({ {'characters': 'a person', 'locations': 'a place', 'props': 'an object'}.get(k, 'a reference') })")
    return paths, names


def set_gen_refs(project, aid, refs=None, note=None):
    """生成のお手本と、その使い方（日本語でよい）を保存する"""
    found = P.find_asset(project, aid)
    if not found:
        raise KeyError(f"素材 '{aid}' がありません")
    _, asset = found
    if refs is not None:
        base = (P.PROJECTS_DIR / project["slug"]).resolve()
        out = []
        for r in refs:
            r = str(r).strip().lstrip("@")
            if not r or r == aid or r in out:
                continue
            if r.startswith("file:"):
                p = (base / r[5:]).resolve()
                if base not in p.parents or not p.exists():
                    raise ValueError("その画像は見つかりません")
            elif not P.find_asset(project, r):
                raise ValueError(f"素材 '{r}' がありません")
            out.append(r)
        if len(out) > GEN_REFS_MAX:
            raise ValueError(f"お手本は {GEN_REFS_MAX} 枚までです")
        asset["gen_refs"] = out
    if note is not None:
        asset["gen_ref_note"] = str(note).strip()[:400]


def _with_gen_refs(project, asset, prompt):
    """お手本があれば、送る文に「Image N は何か・どう使うか」を足す。返り値 (文, お手本のファイル)"""
    paths, names = gen_ref_paths(project, asset)
    if not paths:
        return prompt, []
    k0 = len(_parent_refs(project, asset))                              # 外見は元の人物が Image 1
    legend = "; ".join(f"Image {k0 + i + 1} = {n}" for i, n in enumerate(names))
    note = (asset.get("gen_ref_note") or "").strip()
    return (prompt + f"\nReference images: {legend}. Keep faces, hair, clothing, shapes and materials exactly as in the references."
            + (f" How to use them: {note}" if note else "")), paths


def _parent_refs(project, asset):
    """別の外見を作るときの参照：元の人物の代表画像（顔と体を保つ）"""
    if not asset.get("parent"):
        return []
    pf = P.find_asset(project, asset["parent"])
    pim = P.primary_image(pf[1]) if pf else None
    p = P.PROJECTS_DIR / project["slug"] / pim["path"] if pim else None
    return [p] if p and p.exists() else []


def image_model_key(project=None, last=False):
    """画像を作るモデルの印 "openai:<モデル>"（作れないなら None）"""
    from . import openai_image as OI
    return OI.engine_model()



ENGINE_IMAGE_SECONDS = {"mock": 3, "openai": 60}   # 画像 1 枚にかかる秒数の目安。実測が溜まると置き換わる


def image_engine_key(project):
    """いま画像を作る機械（予想時間の分け方）：mock・openai:<モデル>"""
    if F.MODE == "mock":
        return "mock"
    from . import openai_image as OI
    return image_model_key(project) or OI.PREFIX + OI.model()


def expected_image_secs(project, count=1):
    """画像 1 回の予想秒数：同じ機械の直近 5 回の実測（素材の画像・キャンバスの画像と絵コンテ）の中央値。無ければ目安。count 枚なら順に作る分を足す"""
    eng = image_engine_key(project)
    pre = eng
    seen = []
    for k in ("characters", "locations", "props"):
        for a in project["assets"].get(k) or []:
            for x in [a] + list(a.get("looks") or []):
                seen += [im.get("gen_seconds") for im in x.get("images") or [] if im.get("gen_seconds") and str(im.get("model") or "").startswith(pre)]
    for n in (project.get("canvas") or {}).get("nodes") or []:
        seen += [v.get("gen_seconds") for v in (n.get("data") or {}).get("versions") or [] if v.get("gen_seconds") and str(v.get("model") or "").startswith(pre)]
    xs = sorted(x for x in seen[-5:] if x)
    one = xs[len(xs) // 2] if xs else ENGINE_IMAGE_SECONDS.get(eng.split(":")[0], 60)
    return int(one * max(1, int(count or 1)))                        # 1 枚ずつ作る


def prompt_limit(project):
    """画像の指示文の文字数の上限"""
    if F.MODE == "mock":
        return None
    from . import openai_image as OI
    return OI.MAX_CHARS


def clip_prompt(text, limit):
    """上限を超える指示文の最後の手：最後の行（禁止事項など）を残して、本文の途中を切る"""
    if not limit or len(text) <= limit:
        return text
    head, _, tail = text.rpartition("\n")
    if not head or len(tail) > limit // 3:
        return text[:limit]
    return head[:limit - len(tail) - 2].rstrip() + "…\n" + tail


def gen_state(project=None):
    """画像を自動で作れるか（画面のボタン・キャンバス・会話のカード・アシストの指示書が同じ答えを使う）：{ok, engine_ja, why}"""
    if F.MODE == "mock":
        return {"ok": True, "engine_ja": "試験用の仮の画像", "why": ""}
    from . import openai_image as OI
    from . import pricing as PRC
    am = image_model_key(project)
    if am:
        return {"ok": True, "engine_ja": OI.model(), "why": "", "usd": PRC.image_usd(am), "model": am}
    return {"ok": False, "engine_ja": "", "why": "画像の API のアカウントがありません。管理画面の「AI」で OpenAI 互換のアカウント（既定は APIRouter）を登録するか、手持ちの画像を「ローカルアップロード」で取り込んでください"}


def dry_asset_usd(project, count=1):
    """dry-run の見積：本番で作るときの送り先と、その 1 枚の額 × 枚数（記録される額と同じ出し方）"""
    from . import pricing as PRC
    eng = image_engine_key(project)
    return eng, float(PRC.image_usd(eng)) * count


def _dry_show_asset(project, kind, asset, prompt, gen_refs, count):
    """dry-run の表示：送り先・指示文・参照画像・向き・枚数・見積（送らない）"""
    eng, usd = dry_asset_usd(project, count)
    refs = (_parent_refs(project, asset) + gen_refs)[:6]
    print(f"[dry-run] 素材 {asset['id']}（{asset.get('name_ja', '')}）→ {eng}  {count} 枚・向き {asset_aspect(project, kind)}・見積 ${usd:.3f}（送っていません）\n"
          f"  参照画像: {', '.join(str(r) for r in refs) or 'なし'}\n  指示文:\n{prompt}", flush=True)


def generate_asset(project, kind, aid, prompt_en=None, report=_noop, count=1):
    """プロンプトから素材画像を count 枚作って登録する（複数なら候補として並び、最初の 1 枚が代表）。
    作れなかったときは _attempts の順に作り直す（断られた → 原因を考えて文を直す、画像なし → 同じ文でもう一度）"""
    found = P.find_asset(project, aid)
    if not found:
        raise KeyError(f"素材 '{aid}' がありません")
    kind, asset = found
    if not prompt_en and not (asset.get("description_en") or "").strip():   # 見た目の説明が無いと、何の画か分からないまま作る（懐中時計がぬいぐるみになったことがある）
        raise ValueError(f"素材「{asset.get('name_ja') or aid}」は見た目の説明（英文）がまだありません。その素材が出る話の制作の準備で書かれてから作ってください")

    def build(head=None, subject=None):                              # 送る文（直した頭の文・見た目の文があればそれで）と生成のお手本
        if prompt_en:                                               # 自由作成：@id を説明文に展開し、画風とネガティブを付ける（人が書いた文なので直さない）
            p = medium_words(project, f"{presets.sheet_style(project['style'].get('art_style'), kind)}\n{PR.expand_mentions(project, prompt_en)}\n{_asset_negative(project)}".strip())
        else:
            p = asset_prompt(project, kind, asset, head=head, subject=subject)
        return _with_gen_refs(project, asset, p)

    prompt, gen_refs = build()
    count = max(1, min(int(count or 1), 4))
    if F.MODE == "dry":                                             # 送らない：どの作り方でも、送る文と見積だけを出して終える（ファイル・状態・費用の記録は変えない。dry で本物が作られないように）
        _dry_show_asset(project, kind, asset, prompt, gen_refs, count)
        return None
    slug = project["slug"]
    report(f"素材 {aid} を生成中…（{count} 枚）")

    import time
    started = time.time()

    def _mark(status, error=None, stage=None, position=None, extra=None):   # 状態は最新のファイルに書く（画面はこれを見て「生成中」と進捗を出す）
        def f(pj):
            a = P.find_asset(pj, aid)[1]
            a["status"] = status
            a["error"] = error
            a.update(extra or {})
            if status == "running":
                a["progress"] = {"started_at": started, "stage": stage or "submitted", "position": position, "expected": expected_image_secs(pj, count)}
            else:
                a.pop("progress", None)
        P.update_fresh(slug, f)
    _mark("running", extra={"gen_tries": []})
    tries = []
    try:
        files, endpoint, rids, gen_usd, prompt, note = _attempts(project, kind, asset, bool(prompt_en), build, count, report, _mark, tries)
        result = {}

        def _add(pj):                                                # 完了時も最新を読み直して画像を足す（他の生成・編集を消さない）
            a = P.find_asset(pj, aid)[1]
            first_idx = len(a["images"])
            for dest in files:
                result["img"] = P.add_image(pj, kind, aid, dest, "generated", prompt_en=prompt, note_ja=note)
                result["img"]["gen_seconds"] = int((time.time() - started) / max(1, len(files)))   # 実測（1 枚あたり。次回の予想に使う）
                result["img"]["model"] = endpoint                            # どの機械で作ったか（予想を機械ごとに分ける）
            a.pop("progress", None)
            a.pop("gen_exhausted_at", None)
            a["gen_tries"] = tries                                   # 作り直した回の記録（送った所・失敗の文・原因・直した所）
            a["primary"] = first_idx                                 # 候補の最初を代表にし、画面で選び直せる
            F.log_cost(pj, endpoint, gen_usd, "asset", images=len(files), request_id=",".join(i for i in rids if i) or None)
        P.update_fresh(slug, _add)
        project.update(P.load(slug))                                 # 呼び出し元の辞書も最新にそろえる
        report(f"素材 {aid}: 完了 {len(files)} 枚" + (f"（{note}）" if note else ""))
        try:                                                              # 履歴：素材ができた
            from . import auth as _AUTH
            P.log_activity(slug, "素材画像ができた", f"{aid}（{len(files)} 枚）" + (f"：{note}" if note else ""), user=_AUTH.current(), source="生成")
        except Exception:
            pass
        return result.get("img")
    except Exception as e:
        if isinstance(e, (F.GenBlocked, F.GenFailed)):    # 分かっている失敗：理由を日本語で残して終わる
            gave_up = isinstance(e, GaveUp)
            _mark("blocked" if isinstance(e, F.GenBlocked) or getattr(e, "blocked", False) else "failed", str(e),
                  extra={"gen_tries": tries, **({"gen_exhausted_at": time.time()} if gave_up else {})})
            project.update(P.load(slug))
            report(f"素材 {aid}: 失敗 {e}")
            return None
        _mark("failed", f"{type(e).__name__}: {e}", extra={"gen_tries": tries})   # 想定外の失敗でも「生成中」のまま残さない
        project.update(P.load(slug))
        raise


# ----------------------------------------------------------------------
# 作れなかったときの作り直し
# 「画像なし」は文に関係なく続くことがある（実運用で失敗の大半がこれだった）ので、画像なしは文を直さない
# ----------------------------------------------------------------------

class GaveUp(F.GenFailed):
    """作り直しを全部試して作れなかった（全自動は同じ回でもう一度作らずに止める）"""

    def __init__(self, msg, blocked=False):
        super().__init__(msg)
        self.blocked = blocked


FLAKY_WAIT = 30                                                      # 画像なし・届かないのあと、同じ文で送り直すまで待つ秒数〔案〕
_CONFIG_RE = re.compile(r"キーが正しくありません|設定されていません|利用の上限|利用枠|文字までです|止めています|見た目の説明")
_CONTENT_RE = re.compile(r"451|审核|polic|safety|moderation|content_policy|拒否|断ら|can.?t (make|create|generate)|cannot (make|create|generate)|unable to (make|create|generate)|not able to", re.I)


def failure_kind(e):
    """失敗の種類：content＝内容で断られた（文を直す）／config＝設定・キー・上限（直しても同じ）／flaky＝画像なし・届かない・時間切れ（同じ文でもう一度）"""
    msg = str(e)
    if _CONFIG_RE.search(msg):
        return "config"
    if isinstance(e, F.GenBlocked) or _CONTENT_RE.search(msg):
        return "content"
    return "flaky"





def _cfg_int(key, default):
    try:
        from . import config as C
        v = C.get(key)
        return max(0, int(default if v is None else v))
    except Exception:
        return default


def _engine_ja(key):
    return "画像の API" if key.startswith("openai:") else key


def _row(engine, e, kind):
    import time
    return {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "engine": engine, "kind": kind, "error": str(e)[:400]}


def _attempts(project, kind, asset, free, build, count, report, mark, tries):
    """作る → だめなら作り直す。返り値 (files, endpoint, rids, gen_usd, 通った文, 画像の注記)。全部だめなら GaveUp。
    ① いつもの作り手（今は OpenAI）：内容で断られたら原因を考えて頭の文と見た目の文を直す（最大 image.retry_fix 回）。画像なし・届かないは同じ文でもう 1 回だけ（OpenAI は不調として覚える）。
       設定・キー・上限は直しても同じなのですぐあきらめる。OpenAI が不調の間は送らない
    自由作成（free）は人が書いた文なので直さない"""
    import time
    from . import openai_image as OI
    aid, slug = asset["id"], project["slug"]
    known = (F.GenBlocked, F.GenFailed)
    engine = image_engine_key(project)
    fix_max = 0 if free else _cfg_int("image.retry_fix", 3)
    head = subject = None
    fixes = flaky = 0
    note = ""
    prompt, gen_refs = build()
    skip = engine.startswith("openai:") and OI.down()
    if skip:
        tries.append(_row(engine, f"OpenAI は不調のため送りませんでした（{OI.down()['why']}）", "flaky"))
        report(f"素材 {aid}: 画像の API が不調のため、しばらく送りません")
    while not skip:
        try:
            files, endpoint, rids, usd = _make_files(project, kind, asset, prompt, gen_refs, count, report, mark)
            if engine.startswith("openai:"):
                OI.mark_ok()
            return files, endpoint, rids, usd, prompt, note
        except known as e:
            k = failure_kind(e)
            tries.append(_row(engine, e, k))
            mark("running", extra={"gen_tries": tries})
            if k == "config":
                break
            if k == "flaky":
                if engine.startswith("openai:"):
                    OI.mark_flaky(e)
                flaky += 1
                if flaky >= 2 or (engine.startswith("openai:") and OI.down()):
                    break
                report(f"素材 {aid}: {_engine_ja(engine)} から画像が返りませんでした。{FLAKY_WAIT} 秒おいて同じ文でもう一度送ります")
                time.sleep(FLAKY_WAIT)
                continue
            if fixes >= fix_max:
                break
            fx = rethink(project, kind, asset, prompt, str(e), tries, head, subject)
            if not fx:
                break
            fixes += 1
            head, subject = fx["head_en"], fx["subject_en"]
            tries[-1].update(cause_ja=fx["cause_ja"], changes_ja=fx["changes_ja"])
            note = f"{_engine_ja(engine)} で断られたため文を直して作成（{fx['changes_ja']}）"
            _log(slug, "素材画像の文を直した", f"{aid}：{fx['cause_ja']} → {fx['changes_ja']}")
            report(f"素材 {aid}: 直し {fixes}/{fix_max}：原因「{fx['cause_ja']}」→ {fx['changes_ja']}")
            prompt, gen_refs = build(head, subject)
    last = tries[-1] if tries else {"engine": engine, "error": "（記録なし）"}
    sent = {}
    for t in tries:
        sent[_engine_ja(t["engine"])] = sent.get(_engine_ja(t["engine"]), 0) + 1
    why = last.get("cause_ja") or last["error"][:200]
    raise GaveUp(f"作れませんでした（{'・'.join(f'{k} {v} 回' for k, v in sent.items())}）。最後：{why}", blocked=last.get("kind") == "content")


def _log(slug, action, detail):
    try:
        from . import auth as _AUTH
        P.log_activity(slug, action, detail, user=_AUTH.current(), source="生成")
    except Exception:
        pass


def _make_files(project, kind, asset, prompt, gen_refs, count, report, mark, am=None):
    """count 枚作る（mock・OpenAI 互換の Images API）。返り値 (files, endpoint, rids, usd)"""
    aid = asset["id"]
    if F.MODE == "mock":
        import time
        time.sleep(2.5)                                          # 画面の「生成中」表示を確かめられる程度に待つ
        files = []
        for i in range(count):
            dest = _next_path(_asset_dir(project, kind, aid), "")
            _mock_card(dest, asset.get("name_ja", aid), f"候補 {i+1} " + asset.get("description_en", ""), color=(60 + 30 * i, 90, 140), size=(1920, 1080))
            files.append(dest)
        return files, "mock:image", [], 0.0
    from . import openai_image as OI
    am = am or image_model_key(project)
    if not am:
        raise F.GenFailed(gen_state(project)["why"])
    refs = (_parent_refs(project, asset) + gen_refs)[:OI.MAX_REFS]
    mark("running", stage="in_progress")
    files, usd = [], 0.0
    for _ in range(count):
        tmps, c = OI.generate_image(am, prompt, refs, P.paths(project)["assets"] / "_tmp", aspect=asset_aspect(project, kind), report=report)
        usd += c
        for t in tmps:
            dest = _next_path(_asset_dir(project, kind, aid), "")
            shutil.move(str(t), dest)
            files.append(dest)
    return files, am, [], usd


_FIX_SLOTS = threading.Semaphore(2)                                   # 文の直しを同時に頼む数（AI への依頼を素材の数だけ同時に立てない）〔案〕
FIX_TEXT = """あなたは画像生成の依頼文を直す係です。映像作品の素材（{kind_ja}「{name}」）の参照画像を作ろうとして、画像の生成サービスに断られました。
断られた理由を考え、**通るように、かつ作品で同じ{kind_ja}に見えるように**、依頼文の 2 か所だけを直してください。

【直してよい所】
- 頭の文（画風）：飾りの語（美しさ・可愛さ・化粧・アイドル風・つやのある唇など）を外す・弱める。とくに子ども（15 歳未満）には大人の美しさの語を使わない
- 見た目の文：服・物の言い方を、同じ見た目のまま穏当な言い方に替える（例：寝間着 → 長袖の綿の寝巻き）。実在の人・ブランド・商標の名前、読める文字、紙幣の細部など、断られやすい語を外す
【変えてはいけない所】
- 人物：性別・年齢・顔立ち・髪型・体つき・服の色と形の大枠。場所・物：それが何か・時代・材質・色
- 並べ方（4 つの姿・2×2 のコマなど）と否定文は本体が付けるので、2 か所に書かない。新しい物や人を足さない
【断られた理由が書いていないとき】文のどの語が引っかかりやすいかを考え、いちばん疑わしい所だけを直す

【いまの頭の文】
{head}
【いまの見た目の文】
{subject}
【送った依頼文の全体】
{prompt}
【返ってきた断りの文】
{error}
【これまでの回】
{history}

答えは JSON だけ（前後に何も書かない）：
{{"cause_ja": "断られた原因（日本語 1 行）", "changes_ja": "直した所（日本語 1 行）", "head_en": "直した頭の文（英語）", "subject_en": "直した見た目の文（英語）"}}"""
KIND_JA = {"characters": "人物", "locations": "舞台", "props": "小道具"}


def rethink(project, kind, asset, prompt, error, tries, head=None, subject=None):
    """断られた文の原因を考え、頭の文と見た目の文を直す（言語モデルの割り当て image.fix）。
    返り値 {cause_ja, changes_ja, head_en, subject_en}。言語モデルが使えない・答えが読めないときは None（作り直しをやめて次の作り手へ）"""
    from . import llm as L
    head = head or presets.sheet_style(project["style"].get("art_style"), kind)
    subject = subject or (asset.get("description_en") or "").strip()
    hist = "\n".join(f"- {t['engine']}：{t['error'][:200]}" + (f"／原因：{t['cause_ja']}／直した所：{t.get('changes_ja', '')}" if t.get("cause_ja") else "") for t in tries[:-1]) or "（なし）"
    text = FIX_TEXT.format(kind_ja=KIND_JA.get(kind, "素材"), name=asset.get("name_ja") or asset["id"], head=head, subject=subject, prompt=prompt[:6000], error=error[:800], history=hist)
    from . import framework as FW
    fw = bool(FW.framework_of(project))
    try:
        with _FIX_SLOTS:
            if fw:                                                        # フレームワークの作品：素材の表の段の直しの依頼文とモデルで（一般の言語モデルを使わない）。材料（いまの文・断りの文・答えの形）は本体が付ける
                material = f"【直す素材】{KIND_JA.get(kind, '素材')}「{asset.get('name_ja') or asset['id']}」\n" + text[text.index("【いまの頭の文】"):]
                out = FW.run_asset_fix(project, material)
            else:
                out = L.complete("image.fix", text, slug=project["slug"], timeout=300).text
        m = re.search(r"\{.*\}", out or "", re.S)
        d = json.loads(m.group(0)) if m else {}
    except Exception as e:
        tries[-1]["fix_error"] = f"文の直しができませんでした：{str(e)[:200]}"
        return None
    fx = {k: str(d.get(k) or "").strip() for k in ("cause_ja", "changes_ja", "head_en", "subject_en")}
    if not fx["subject_en"] or not fx["head_en"] or len(fx["subject_en"]) > 2000 or len(fx["head_en"]) > 2000:
        tries[-1]["fix_error"] = "文の直しの答えが読めませんでした"
        return None
    fx["cause_ja"] = fx["cause_ja"][:200] or "（原因の答えなし）"
    fx["changes_ja"] = fx["changes_ja"][:200] or "（直した所の答えなし）"
    return fx


def import_asset(project, kind, aid, src_path, note_ja=""):
    """手持ちの画像ファイルを素材として登録する（ファイルはコピーする）"""
    found = P.find_asset(project, aid)
    if not found:
        raise KeyError(f"素材 '{aid}' がありません")
    kind, asset = found
    src = Path(src_path)
    if src.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("画像は 8MB 以下にしてください（動画モデルの上限）")
    with Image.open(src) as im:
        im.verify()
    with Image.open(src) as im:
        ext = ".png" if im.format == "PNG" else ".jpg"
    dest = _next_path(_asset_dir(project, kind, aid), "", ext)
    shutil.copyfile(src, dest)
    img = P.add_image(project, kind, aid, dest, "uploaded", note_ja=note_ja)
    P.save(project)
    return img


def _run_edit(project, kind, asset, base, prompt, extra_imgs, note_ja, source, report, keep_primary=False, add_ref=False, mock_color=(90, 60, 140)):
    """微修正・別アングルの共通処理：参照画像で 1 枚作って素材に登録する"""
    aid = asset["id"]
    dest = _next_path(_asset_dir(project, kind, aid), "")
    prev_primary = asset["primary"]
    rid = None
    try:
        if F.MODE == "mock":
            _mock_card(dest, asset.get("name_ja", aid), f"{source}: {note_ja}", color=mock_color)
        else:
            urls = [F.ref_url(project, base)] + [F.ref_url(project, img) for img in extra_imgs]
            _ep, tmps, _rids = _generate_images(project, prompt, urls, 1, report, aspect=asset_aspect(project, kind))
            if F.MODE == "dry" or not tmps:
                return None
            shutil.move(str(tmps[0]), dest)
        img = P.add_image(project, kind, aid, dest, source, prompt_en=prompt, note_ja=note_ja)
        if keep_primary:                                            # 別アングルは代表画像を変えない
            asset["primary"] = prev_primary
        if add_ref:                                                 # 作った画像を「参照に含める」に入れる
            asset.setdefault("extra_refs", []).append(len(asset["images"]) - 1)
            for c in project["cuts"]:
                if "@" + aid in list(c.get("characters", [])) + list(c.get("props", [])) + [c.get("location")]:
                    P.mark_dirty(project, c["n"], board=True)
        F.log_cost(project, M.image_family(project)["edit"].endpoint, M.image_price(project, edit=True, refs=1 + len(extra_imgs)), "asset_edit", images=1, request_id=rid)
        P.save(project)
        report(f"素材 {aid}: 完了 {dest.name}")
        return img
    except (F.GenBlocked, F.GenFailed) as e:
        asset["error"] = str(e)
        P.save(project)
        report(f"素材 {aid}: 失敗 {e}")
        return None


def edit_asset(project, kind, aid, instruction, base_idx=None, report=_noop):
    """既存の素材画像に指示文で微修正をかけ、派生画像として登録する（指示文の @id は参照画像として渡す）"""
    found = P.find_asset(project, aid)
    if not found:
        raise KeyError(f"素材 '{aid}' がありません")
    kind, asset = found
    if not asset["images"]:
        raise ValueError("元になる画像がありません。先に生成か取り込みをしてください")
    base = asset["images"][asset["primary"] if base_idx is None else base_idx]
    max_refs = M.image_family(project)["edit"].max_refs
    prompt, refs = PR.render_asset_edit(project, kind, asset, instruction, max_refs)   # @id → [ImageN]
    report(f"素材 {aid} を微修正中…" + (f"（参照 @{', @'.join(a['id'] for _, a, _ in refs)}）" if refs else ""))
    return _run_edit(project, kind, asset, base, prompt, [img for _, _, img in refs], instruction, "edited", report)


def angle_asset(project, kind, aid, angle_en, base_idx=None, report=_noop):
    """同じ場所（素材）を別の向きから見た画像を作り、「参照に含める」に自動で入れる。代表画像は変えない"""
    found = P.find_asset(project, aid)
    if not found:
        raise KeyError(f"素材 '{aid}' がありません")
    kind, asset = found
    if not asset["images"]:
        raise ValueError("元になる画像がありません。先に生成か取り込みをしてください")
    base = asset["images"][asset["primary"] if base_idx is None else base_idx]
    prompt = PR.render_asset_angle(project, kind, asset, angle_en)
    report(f"素材 {aid} の別アングルを生成中…（{angle_en}）")
    return _run_edit(project, kind, asset, base, prompt, [], angle_en, "angle", report, keep_primary=True, add_ref=True, mock_color=(60, 120, 90))

IMAGE_PARALLEL = 8                                                    # 1 作品で同時に作る素材の画像の数


def generate_missing(project, ids=None, force=False, report=_noop, count=1, cancel=None):
    """画像の無い素材（または指定した素材）をまとめて生成する。人物の追加の外見（id:外見）も対象。生成中のものは飛ばし、1 つ失敗しても残りを続ける"""
    targets = []
    for aid, (kind, a) in P.all_assets(project).items():
        if ids and aid not in ids:
            continue
        if (a.get("images") and not force and not ids) or a.get("status") == "running":
            continue
        if not ids and not (a.get("description_en") or "").strip():    # 見た目の説明がまだ無い素材（後の話で書く）は飛ばす
            continue
        targets.append((kind, aid))
    if not targets:
        report("生成する素材はありません（すべて画像あり）")
        return 0
    if F.MODE == "dry":                                                 # 送らない：送る文を順に出し、合計の見積で終える（失敗と数えない・通知しない）
        for kind, aid in targets:
            generate_asset(P.load(project["slug"]), kind, aid, count=count)
        eng, usd = dry_asset_usd(project, count * len(targets))
        report(f"[dry-run] {len(targets)} 件 × {count} 枚 → {eng}  見積 ${usd:.3f}（送っていません）")
        return 0
    done, failed = 0, []
    stopped = False
    import threading
    from concurrent.futures import ThreadPoolExecutor
    lk = threading.Lock()
    from . import framework as FW
    cast = FW.cast_opts(project)                                        # FW が人物の顔を候補から選ぶ：人物（外見でない）は候補を count 枚作り、あとで AI が 1 枚選ぶ
    casting = [aid for kind, aid in targets if cast and kind == "characters" and ":" not in aid]
    before = {aid: len((P.find_asset(project, aid) or (None, {}))[1].get("images") or []) for aid in casting}

    def one(kind, aid):
        nonlocal done
        if cancel and cancel():                                         # 中止：作っている分は最後まで作り、まだ始めていない分は作らない
            return False
        try:
            n = max(count, cast["count"]) if aid in casting else count
            ok = generate_asset(P.load(project["slug"]), kind, aid, report=_noop, count=n)   # 最新を読み直す（元の人物の画像が別の外見の参照になる）
        except Exception as e:
            ok = False
            report(f"素材 {aid}: 失敗（{e}）")
        with lk:
            if ok:
                done += 1
            else:
                failed.append(aid)
            report(f"素材の画像 {done + len(failed)}/{len(targets)} 件", done=done + len(failed), total=len(targets))
        return True

    # 一気に作る：1 回目＝人物・舞台・小道具、2 回目＝人物の別の外見（id:外見。元の人物の画像を参考にするので後）
    waves = [[x for x in targets if ":" not in x[1]], [x for x in targets if ":" in x[1]]]
    report(f"素材の画像を一気に作ります（{len(targets)} 件）", done=0, total=len(targets))
    for wave in waves:
        if not wave:
            continue
        if cancel and cancel():
            stopped = True
            break
        with ThreadPoolExecutor(max_workers=min(len(wave), IMAGE_PARALLEL)) as ex:
            list(ex.map(lambda x: one(*x), wave))
        if cancel and cancel():
            stopped = True
            break
        if casting and wave is waves[0]:                                # 外見（2 回目）の前に顔を決める：外見は元の人物の代表画像を参照にする
            cast_faces(project["slug"], casting, before, report)
    if stopped:
        report(f"素材の生成を中止しました（{done}/{len(targets)} 件できています）", done=done, total=len(targets))
        return done
    report(f"素材の生成が終わりました（{done}/{len(targets)}）" + (f"。失敗: {', '.join(failed)}" if failed else ""), done=len(targets), total=len(targets))
    try:                                                                # 始めた人に知らせる（画面の「終わったらお知らせします」）
        from . import auth as _AUTH, notify as _NT
        uid = _AUTH.current_id()
        if (uid or not _AUTH.enabled()) and not P.is_short(project):      # Short は途中の通知を出さない（動画ができたら 1 回）
            _NT.push(uid, "assets_done" if not failed else "assets_failed", "素材の画像ができました" if not failed else "素材の画像が一部できませんでした",
                     f"{project.get('title_ja') or project['slug']}：{done}/{len(targets)} 件" + (f"（失敗: {', '.join(failed)}）" if failed else ""), slug=project["slug"])
    except Exception:
        pass
    return done


def cast_faces(slug, aids, before, report=_noop):
    """人物ごとに、今回作った候補から AI が 1 枚を選んで代表にする（人物の並び順に。先に決まった人物の画像と見比べ、似ていない 1 枚を選ぶ）。
    選ばなかった候補は消さずに残す（画面で選び直せる）"""
    from . import framework as FW
    pj = P.load(slug)
    base = P.PROJECTS_DIR / slug
    chosen = []                                                        # (名前, 顔の型の行, 画像)
    for c in pj["assets"]["characters"]:                               # 今回作らない人物も、代表画像があれば見比べる相手にする
        if c["id"] in aids:
            continue
        im = P.primary_image(c)
        if im and (base / im["path"]).exists():
            chosen.append((c.get("name_ja") or c["id"], _face_line(c), base / im["path"]))
    for c in pj["assets"]["characters"]:
        aid = c["id"]
        if aid not in aids:
            continue
        new = list(range(before.get(aid, 0), len(c.get("images") or [])))
        paths = [base / c["images"][i]["path"] for i in new]
        if len(paths) < 2:
            if new:
                chosen.append((c.get("name_ja") or aid, _face_line(c), paths[0]))
            continue
        try:
            k, why = FW.run_cast(pj, c, paths, chosen)
        except Exception as e:                                          # 選べなくても止めない（最初の 1 枚のまま）
            k, why = 0, f"選べませんでした（{e}）"
        idx = new[k]

        def f(p, aid=aid, idx=idx, why=why):
            P.set_primary(p, aid, idx)
            a = P.find_asset(p, aid)[1]
            a["images"][idx]["note_ja"] = ("AI が候補から選んだ顔：" + why).strip("：")
        P.update_fresh(slug, f)
        report(f"素材 {aid}: 顔の候補 {len(paths)} 枚から {k + 1} 枚目を選びました（{why}）")
        chosen.append((c.get("name_ja") or aid, _face_line(c), paths[k]))


def _face_line(c):
    """見た目の 3 行目（顔立ち。appearance_ja は 年齢／性別／顔立ち／髪… の順）"""
    rows = (c.get("appearance_ja") or "").splitlines()
    return rows[2] if len(rows) > 2 else ""


# ----------------------------------------------------------------------
# 絵コンテ
# ----------------------------------------------------------------------

def make_board(project, cut, report=_noop, count=1):
    """1 カット分の絵コンテ画像を count 枚作り、バージョンとして追加する（最後に追加したものが採用、画面で選び直せる）"""
    n = cut["n"]
    prompt, refs = PR.render_board(project, cut)
    boards = P.paths(project)["boards"]
    count = max(1, min(int(count or 1), 4))
    report(f"絵コンテ カット {n} を生成中…（{count} 枚）")
    cut["board"]["status"] = "running"
    try:
        files, rids = [], []
        if F.MODE == "mock":
            for i in range(count):
                ver = len(cut["board"]["versions"]) + len(files) + 1
                dest = boards / f"{P.cut_file_stem(cut)}_v{ver}.png"
                _mock_card(dest, f"CUT {n}", f"候補 {i+1} " + cut.get("action_ja", ""), color=(40, 110 + 30 * i, 90))
                files.append(dest)
        else:
            urls = [ref_url_labeled(project, k, a, img, f"{i+1}: {a.get('name_ja', a['id'])} / {a['id']}")
                    for i, (k, a, img) in enumerate(refs)]                 # 参照画像に番号と名前を焼き込む
            endpoint, tmps, rids = _generate_images(project, prompt, urls, count, report, aspect=P.aspect_of(project))
            if F.MODE == "dry":
                cut["board"]["status"] = "pending"
                return None
            for t in tmps:
                ver = len(cut["board"]["versions"]) + len(files) + 1
                dest = boards / f"{P.cut_file_stem(cut)}_v{ver}.png"
                shutil.move(str(t), dest)
                files.append(dest)
        entry = None
        for dest in files:
            entry = P.add_version(project, n, "board", {"path": str(dest.relative_to(P.PROJECTS_DIR / project["slug"])),
                                                         "upload_url": None, "upload_url_at": None, "prompt_sent": prompt,
                                                         "usd": M.image_price(project, edit=True, refs=len(refs))})
        F.log_cost(project, M.image_family(project)["edit"].endpoint, M.image_price(project, edit=True, refs=len(refs)) * len(files), "board", cut=n, images=len(files), request_id=",".join(i for i in rids if i) or None)
        P.mark_dirty(project, n, board=False, video=True)   # 絵コンテが変わったので動画は作り直し対象
        P.save(project)
        report(f"絵コンテ カット {n}: 完了 {len(files)} 枚")
        return entry
    except (F.GenBlocked, F.GenFailed) as e:
        cut["board"]["status"] = "blocked" if isinstance(e, F.GenBlocked) else "failed"
        cut["board"]["error"] = str(e)
        P.save(project)
        report(f"絵コンテ カット {n}: 失敗 {e}")
        return None


def make_boards(project, cuts=None, force=False, report=_noop, cancel=None, count=1):
    """未作成（または dirty、または指定）のカットの絵コンテをまとめて作る"""
    errors, _ = P.validate(project)
    if errors:
        raise ValueError("検証エラーがあります: " + errors[0])
    targets = []
    for c in project["cuts"]:
        if cuts and c["n"] not in cuts:
            continue
        if c.get("mode", "storyboard") != "storyboard":
            continue
        if c["board"]["selected"] is not None and not c["board"].get("dirty") and not force and not cuts:
            continue
        targets.append(c)
    for c in targets:                                     # 参照素材に画像があるか先に確かめる
        for ref in list(c.get("characters", [])) + list(c.get("props", [])) + ([c["location"]] if c.get("location") else []):
            found = P.find_asset(project, ref)
            if found and not found[1]["images"]:
                raise ValueError(f"カット {c['n']} の {ref} に画像がありません。先に素材の段階で作ってください")
    if not targets:
        report("作る絵コンテはありません")
        return 0
    done = 0
    for i, c in enumerate(targets, 1):
        if cancel and cancel():
            report("中止しました")
            break
        report(f"絵コンテ {i}/{len(targets)}", done=i - 1, total=len(targets))
        if make_board(project, c, report=report, count=count):
            done += 1
    report(f"絵コンテの生成が終わりました（{done}/{len(targets)}）", done=len(targets), total=len(targets))
    return done


def import_images_from(project, src_slug, src_id, target_id):
    """ボードからインポート：別の作品の素材の代表画像を、この作品の素材（外見でも可）の画像に足して代表にする。
    名前・説明・声などの設定は変えない。前の画像は残す。update_fresh の中で呼ぶ（生成中でも他の書き込みを消さない）"""
    if src_slug == project["slug"]:
        raise ValueError("同じ作品からは取り込めません（その素材の画像の一覧から選んでください）")
    src_dir = (P.PROJECTS_DIR / src_slug).resolve()
    if P.PROJECTS_DIR.resolve() not in src_dir.parents or not (src_dir / "project.json").exists():
        raise KeyError(f"作品 '{src_slug}' がありません")
    src = json.loads((src_dir / "project.json").read_text(encoding="utf-8"))   # 元の作品は読むだけ（P.load は形式を補って保存することがある）
    found = P.find_asset(src, src_id)
    im = P.primary_image(found[1]) if found else None
    if not im:
        raise KeyError(f"作品 '{src_slug}' の '{src_id}' に画像がありません")
    path = (src_dir / im["path"]).resolve()
    if src_dir not in path.parents or not path.exists():
        raise KeyError("元の画像ファイルが見つかりません")
    tf = P.find_asset(project, target_id)
    if not tf:
        raise KeyError(f"素材 '{target_id}' がありません")
    dest = _next_path(_asset_dir(project, tf[0], target_id), "", ext=path.suffix.lower() or ".png")
    shutil.copyfile(path, dest)
    name = (found[1].get("name_ja") or src_id)
    return P.add_image(project, tf[0], target_id, dest, "board", prompt_en=im.get("prompt_en") or "",
                       note_ja=f"「{src.get('title_ja') or src_slug}」の {name}（@{src_id}）から")


def import_from_project(project, src_slug, aid, new_id=None, into=None):
    """別の作品の素材をこの作品にコピーする。
    コピーするのは 見た目（description_en / appearance_ja / short_en / voice_en）・画像ファイル・別の外見（looks）・舞台の staging_en / anchors。
    役どころ（role_ja）と性格（personality_ja）は空にする（今の物語に合わせて書く）。上げた先の URL は引き継がない（上げ直す）。
    出どころは asset["imported_from"] = {slug, id} に残す"""
    src = P.load(src_slug)
    found = P.find_asset(src, aid)
    if not found:
        raise KeyError(f"作品 '{src_slug}' に素材 '{aid}' がありません")
    kind, a = found
    if ":" in aid:
        raise ValueError("別の外見（id:look）は単独では取り込めません。人物本体を取り込むと外見も一緒に入ります")
    if into:                                                          # 既存の人物に「見た目だけ」当てる（アバター ライブラリ）。名前・役どころ・性格は今の脚本のまま
        found_into = P.find_asset(project, into)
        if not found_into or found_into[0] != kind or ":" in into:
            raise KeyError(f"この作品に {kind} の素材 '{into}' がありません")
        nid, asset = into, found_into[1]
        keys = ("description_en", "appearance_ja") + (("staging_en", "anchors") if kind == "locations" else ())   # 当てるのは「見た目の説明文＋画像」だけ（舞台は画像に写る部屋の配置・アンカーも）。名前・短い呼び名・役どころ・性格・声はこの作品の脚本どおりに残す
        for key in keys:
            if a.get(key):
                asset[key] = a[key]
        asset["images"], asset["primary"] = [], 0                     # 画像は入れ替える（上げた先の URL・local_file_id は引き継がない）
        asset.pop("looks", None)
    else:
        nid = new_id or aid
        asset = P.add_asset(project, kind, nid, a.get("name_ja", nid), a.get("description_en", ""), "", a.get("voice_en", ""),
                            appearance_ja=a.get("appearance_ja", ""))
        for key in ("short_en", "anchors", "staging_en", "main_look_name_ja"):
            if a.get(key):
                asset[key] = a[key]
    asset["imported_from"] = {"slug": src_slug, "id": aid, "title_ja": src.get("title_ja", "")}

    def _copy_images(images, dest_dir, target_images):
        for img in images:
            sp = P.PROJECTS_DIR / src_slug / img["path"]
            if not sp.exists():
                continue
            dest = _next_path(dest_dir, "", sp.suffix)
            shutil.copyfile(sp, dest)
            target_images.append({"path": str(dest.relative_to(P.PROJECTS_DIR / project["slug"])), "upload_url": None, "upload_url_at": None,
                                  "source": img.get("source", "uploaded"), "prompt_en": img.get("prompt_en", ""),
                                  "note_ja": f"{src_slug} から取り込み", "created_at": P.now_iso()})

    _copy_images(a.get("images", []), _asset_dir(project, kind, nid), asset["images"])
    asset["primary"] = min(a.get("primary", 0), max(0, len(asset["images"]) - 1))
    asset["status"] = "done" if asset["images"] else "pending"
    if kind == "characters" and a.get("looks"):                       # 別の外見（場面ごとの見た目）も画像ごとコピー
        asset["looks"] = []
        for lk in a["looks"]:
            look = lk.get("look") or lk["id"].split(":")[-1]
            nl = {k: v for k, v in lk.items() if k not in ("images", "primary", "status", "error", "extra_refs")}
            nl.update({"id": f"{nid}:{look}", "look": look, "parent": nid, "images": [], "primary": 0, "status": "pending", "error": None, "extra_refs": []})
            _copy_images(lk.get("images", []), _asset_dir(project, kind, f"{nid}:{look}"), nl["images"])
            nl["primary"] = min(lk.get("primary", 0), max(0, len(nl["images"]) - 1))
            nl["status"] = "done" if nl["images"] else "pending"
            asset["looks"].append(nl)
    P.save(project)
    return asset
