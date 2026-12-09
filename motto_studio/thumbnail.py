"""作品のサムネイル（9:16。1152×2048 で頼み、720×1280 にそろえて保存する）。

- 絵は OpenAI 互換の Images API（openai_image.generate_image。既定の送り先は APIRouter）で作る
- 送る文は 2 段：作品の題名・ログライン・あらすじ・ジャンル・画風と素材の候補（画像のある人物 CAND_PEOPLE 人・舞台 CAND_PLACES か所）から材料を組み立て（`thumb_prompt`）、
  AI（タスク image.thumb。管理画面の「AI」で送り先とモデルを決める）が物語の芯を決め、構図と使う素材（人 1〜3・舞台 0〜1）を選んで英語の指示文を書く
  （`write_prompt`。答えは JSON {core, use, prompt}。指示書は templates/thumbnail_prompt.md）。
  選んだ素材の画像だけを use の順に渡す。書けなかったときは材料の文のまま・主役 1 人と主な舞台（`default_use`）。
- 題名の文字は既定で入れる（with_title の既定 True）。題名のロゴは別に作って重ねる
- 9:16 にそろえて 720×1280 に縮めて保存する（`_fit_916`）。置き場は projects/<slug>/thumbnails/N.png
- 記録は project["thumbnails"] = {"images": [{path, created_at, width, height, with_title, extra_ja, use, core_ja, prompt, prompt_base, prompt_by, by, model}], "primary": 番号,
  "status": running|failed|None, "error", "started_at"}
"""
import collections
import json
import os
import re
import shutil
import time
from pathlib import Path

from . import presets
from . import project as P

GEN_SIZE = (1152, 2048)           # 頼む大きさの目安
OUT_W, OUT_H = 720, 1280          # 保存する大きさ（9:16）
TITLE_BAND = (0.64, 0.82)         # 題名のロゴを置く帯（高さの割合。下端をそろえて上へ伸ばす。どの作品でも同じ位置）
TITLE_MAX_W = 0.86                # 題名のロゴの幅の上限（絵の幅の割合）
TITLE_SIZE = (2048, 1024)         # 題名だけを作るときの大きさ（横長 2:1。試験用の仮の題名もこの大きさ）

CAND_PEOPLE = 4                   # AI に渡す人物の候補（画像のある人、セリフの多い順）
CAND_PLACES = 2                   # AI に渡す舞台の候補（画像のある場所、よく出る順）
# サムネイルは内容に沿って 1 つの形で作る：
# 前の 6 つのスタイル（PRESETS・ジャンルで選ぶ GENRE_PRESET）は消した。構図・映す人・舞台は AI が物語の芯から決める（templates/thumbnail_prompt.md）


def _state(project):
    t = project.get("thumbnails")
    if not isinstance(t, dict):
        t = {}
    t.setdefault("images", [])
    t.setdefault("primary", 0)
    return t


def main_cast(project, limit=3):
    """主な人物：脚本のセリフの多い順（同じなら登録順）。代表画像のある人を優先"""
    count = collections.Counter()
    names = {a.get("name_ja"): a["id"] for a in project["assets"].get("characters", [])}
    for ep in project.get("episodes", []):
        for sc in ep.get("scenes", []) or []:
            for ln in sc.get("lines", []) or []:
                if ln.get("kind") == "line" and ln.get("char") in names:
                    count[names[ln["char"]]] += 1
    chars = project["assets"].get("characters", [])
    order = {a["id"]: i for i, a in enumerate(chars)}
    ranked = sorted(chars, key=lambda a: (-count.get(a["id"], 0), 0 if P.primary_image(a) else 1, order[a["id"]]))
    return ranked[:limit]


def ranked_locations(project):
    """舞台：脚本のシーンで多く使われた順（使われていない場所は登録順で後ろ）"""
    count = collections.Counter()
    for ep in project.get("episodes", []):
        for sc in ep.get("scenes", []) or []:
            lid = (sc.get("location_id") or "").lstrip("@").split(":")[0]
            if lid:
                count[lid] += 1
    locs = project["assets"].get("locations", [])
    order = {a["id"]: i for i, a in enumerate(locs)}
    return sorted(locs, key=lambda a: (-count.get(a["id"], 0), order[a["id"]]))


def main_location(project):
    """主な舞台：脚本のシーンでいちばん多く使われた場所（無ければ最初の舞台）"""
    count = collections.Counter()
    for ep in project.get("episodes", []):
        for sc in ep.get("scenes", []) or []:
            lid = (sc.get("location_id") or "").lstrip("@").split(":")[0]
            if lid:
                count[lid] += 1
    locs = project["assets"].get("locations", [])
    if count:
        top = count.most_common(1)[0][0]
        for a in locs:
            if a["id"] == top:
                return a
    return locs[0] if locs else None


def _first_sentence(text):
    text = (text or "").strip()
    for sep in (". ", "。"):
        if sep in text:
            return text.split(sep)[0].strip() + ("." if sep == ". " else "")
    return text


def title_for(project):
    """サムネイルに入れる題名：サムネイルのページで変えた題名（thumbnails.title_ja）→ 作品の題名"""
    return ((project.get("thumbnails") or {}).get("title_ja") or project.get("title_ja") or "").strip()


def _story_lines(project, title):
    """話の中身：題名・作品のログライン・大きな期待・あらすじ。作品の 3 つが空なら各話のあらすじ（最初の 3 話。原作から作る作品はここにしか無い）"""
    out, story = [f"題名：{title}"] if title else [], []
    for label, key in (("ログライン", "logline_ja"), ("大きな期待", "promise_ja"), ("あらすじ", "synopsis_ja")):
        v = (project.get(key) or "").strip()
        if v:
            story.append(f"{label}：{v[:300]}")
    if not story:
        for i, ep in enumerate((project.get("episodes") or [])[:3], 1):
            v = (ep.get("summary_ja") or ep.get("synopsis_ja") or "").strip()
            if v:
                story.append(f"第 {ep.get('n') or i} 話「{ep.get('title_ja') or ''}」のあらすじ：{v[:300]}")
    return out + story


def candidates(project):
    """AI に渡す素材の候補（画像のあるものだけ）：[{id, kind: person|place, name, desc, path}]。人物は CAND_PEOPLE 人まで、舞台は CAND_PLACES か所まで"""
    base = P.PROJECTS_DIR / project["slug"]
    out = []
    for kind, items, limit in (("person", main_cast(project, 99), CAND_PEOPLE), ("place", ranked_locations(project), CAND_PLACES)):
        n = 0
        for a in items:
            im = P.primary_image(a)
            if n >= limit or not im or not (base / im["path"]).exists():
                continue
            name = a.get("name_en") or a.get("short_en") or a.get("name_ja") or a["id"]
            role = a.get("role_ja") or ""
            desc = _first_sentence(a.get("description_en") or a.get("appearance_ja") or a.get("name_ja") or "")
            out.append({"id": a["id"], "kind": kind, "name": name, "name_ja": a.get("name_ja") or "", "role": role, "desc": desc, "path": base / im["path"]})
            n += 1
    return out


def default_use(project):
    """AI が選べなかったときの素材：主役 1 人と主な舞台（候補の id）"""
    cs = candidates(project)
    return [c["id"] for c in cs if c["kind"] == "person"][:1] + [c["id"] for c in cs if c["kind"] == "place"][:1]


def thumb_prompt(project, extra_ja="", with_title=True, title=None):
    """サムネイルの材料の文（英語の指示＋日本語の作品情報＋素材の候補）。構図・映す人・舞台は AI が物語から決める。title は入れる題名（None は title_for）"""
    st = project.get("settings", {})
    genres = st.get("genres") or []
    style = presets.video_style(project.get("style", {}).get("art_style"), genres)
    title = (title if title is not None else title_for(project)).strip()
    lines = [
        "A vertical 9:16 cover image for a Japanese short drama, the kind shown on YouTube Shorts, TikTok and streaming apps.",
        f"Visual style (the drama's people and world; on the cover, lighting, colour and focus follow the Goal below, not this): {style}",   # 動画の画風の「平らな光・背景まで見える」が表紙の光を弱くしていた
        "Goal: look like a top cover on short-drama apps such as ReelShort: big faces and a crisp, glossy photographic look with dramatic cinematic lighting (a strong key light sculpting the faces, deep shadows, a rim or back light separating them from the background, a shallow-focus background with glowing bokeh, rich saturated colour), and in one glance at a small size the viewer feels who this story is about, the feeling they carry and the relationship or conflict they are in, and wants to tap. Composition, mood, colour and title lettering are chosen for this story.",   # ショートドラマのアプリの表紙に（構図・雰囲気は物語ごとに AI が選ぶ）
        "Show only situations that really happen in this story; do not invent events, do not give away the ending.",
        "Everyone is Japanese, realistic clothing and props. Only the chosen people appear; no extra people in the foreground.",
    ]
    cands = candidates(project)
    lines.append("Candidates (each has a reference image; choose only what the design needs):" if cands else   # 画像のある人物・舞台が無い作品（候補が空のままだと AI が「候補をください」と答え、その文がそのまま絵の文字になった）
                 "Candidates: none (this drama has no reference images yet). Leave use empty and describe the people from the story.")
    for c in cands:
        who = f"{c['name']}（{c['name_ja']}{'・' + c['role'] if c['role'] else ''}）" if c["kind"] == "person" else f"{c['name']}（{c['name_ja']}）"
        lines.append(f"- [{c['id']}] {'person' if c['kind'] == 'person' else 'place'} {who}: {c['desc']}".strip())
    lines.append("Story (Japanese):")
    lines += _story_lines(project, title)
    if genres:
        lines.append("ジャンル：" + "・".join(genres))
    if with_title and title:
        lines.append(f"Title: the Japanese title 「{title}」 is made as a separate title logo and laid over this cover afterwards, centred, in the band from {TITLE_BAND[0]:.0%} to {TITLE_BAND[1]:.0%} of the image height from the top, the same place on every cover. "   # 題名は別に作って決まった位置に重ねる（画像モデルは位置の割合を守らず、下端がばらついた）
                     "The cover image itself has no text: keep faces above that band; the band shows the same continuous scene (bodies, clothes or background), never a separate panel, strip or change of background. "   # 「帯を落ち着かせる」と書くと AI が帯の割合を指示文に書き、画像モデルが帯の所だけ別の背景にして絵が上下に分かれた）
                     "Also describe the title logo's lettering for this story (title_style): the kind of letters (Mincho, heavy gothic, brush, thin handwriting or playful pop letters), colour, glow and texture, how a long title is split into two or three lines with the key words much larger, all chosen from this story's mood: gold and glowing letters suit romance, revenge and luxurious worlds, while a quiet, painful or oppressive story needs plain, restrained letters. The letters have no outline or stroke around them.")
        lines.append("No text, letters, logos, subtitles or watermarks anywhere in the cover image itself.")
    else:
        lines.append("No text, letters, logos, subtitles or watermarks anywhere in the image. Leave a calm area in the lower part, above the bottom fifth, where a title could be added later.")
    if (extra_ja or "").strip():
        lines.append("追加の指示：" + extra_ja.strip()[:400])
    return "\n".join(lines)


def _fit_916(src, dest):
    """9:16 にそろえ（中央で切る）、720×1280 にして PNG で保存。戻り値 (幅, 高さ)"""
    from PIL import Image
    with Image.open(src) as im:
        im = im.convert("RGB")
        w, h = im.size
        if abs(w * 16 - h * 9) > max(w, h) * 0.01:                       # 9:16 でなければ中央で切る
            if w * 16 > h * 9:
                nw = h * 9 // 16
                im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
            else:
                nh = w * 16 // 9
                im = im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
            w, h = im.size
        if (w, h) != (OUT_W, OUT_H):
            im = im.resize((OUT_W, OUT_H), Image.LANCZOS)
        im.save(dest, "PNG")
        return im.size


WRITER = None   # 送る文を書くモデル
def _writer_model():
    from . import llm as L
    return L.route("image.thumb").get("model") or ""


WRITE_TEXT = Path(__file__).resolve().parent.parent / "templates" / "thumbnail_prompt.md"


def _refs(project, use):
    """選んだ候補（use の順）の画像のパス。画像モデル にはこの順で渡す（Image 1, 2, …）。選ばなかった人の画像は渡さない（渡すとその人の顔で描いた）"""
    by_id = {c["id"]: c for c in candidates(project)}
    return [by_id[i]["path"] for i in use if i in by_id]


def _parse_design(raw, project):
    """AI の答え（JSON：core・use・prompt・title_style・title_bg）を読む。戻り値 {prompt, use, core, title_style, title_bg}。読めなければ ValueError"""
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip())
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("答えに JSON がありません")
    d = json.loads(s[i:j + 1])
    ids = {c["id"]: c["kind"] for c in candidates(project)}
    use = []
    for x in d.get("use") or []:
        x = str(x).strip().strip("[]@")
        if x in ids and x not in use:
            use.append(x)
    if sum(1 for x in use if ids[x] == "person") > 3 or sum(1 for x in use if ids[x] == "place") > 1:
        raise ValueError("選んだ素材が多すぎます（人は 3 人・舞台は 1 か所まで）")
    prompt = str(d.get("prompt") or "").strip()
    if not (200 <= len(prompt) <= 12000):
        raise ValueError("書いた文の長さがおかしいです")
    if ids and not use:
        raise ValueError("素材を 1 つも選んでいません")
    bg = str(d.get("title_bg") or "black").strip().lower()
    return {"prompt": prompt, "use": use, "core": str(d.get("core") or "").strip()[:200],
            "title_style": str(d.get("title_style") or "").strip()[:1500], "title_bg": "white" if bg.startswith("white") else "black"}


def write_prompt(project, material, report=lambda m: None):
    """材料を AI が読み、表紙の構図と使う素材を決めて 画像モデル 向けの指示文と題名のロゴの字の様子を書く。
    戻り値 {prompt, use, core, title_style, title_bg, by, error}。書けなければ材料のまま・主役 1 人と主な舞台・題名は既定の字"""
    from . import generation as F
    from . import llm as L
    fallback = {"prompt": material, "use": default_use(project), "core": "", "title_style": "", "title_bg": "black", "by": "", "error": ""}
    if F.MODE == "mock":
        return fallback
    text = WRITE_TEXT.read_text(encoding="utf-8").replace("{material}", material)
    report("表紙の構図と送る文を考えています")
    try:
        out = L.complete("image.thumb", text, slug=project["slug"], timeout=600, override=WRITER).text or ""
        d = _parse_design(out, project)
    except Exception as e:
        return dict(fallback, error=f"文を書けませんでした：{str(e)[:200]}")
    return dict(d, by=_writer_model(), error="")


def gen_state(project):
    """画面用：サムネイルを今作れるか {ok, engine_ja, why}（ボタンと説明の文が使う）"""
    from . import generation as F
    from . import openai_image as OI
    if F.MODE == "mock":
        return {"ok": True, "engine_ja": "試験用の仮の画像", "why": ""}
    if not OI.image_ok():
        return {"ok": False, "engine_ja": OI.model(), "why": "画像の API のアカウントがありません（管理画面の「AI」）"}
    return {"ok": True, "engine_ja": OI.model(), "why": ""}


# ── 題名のロゴ──
# 絵の中に題名を描かせると画像モデルは位置の割合を守らず、下端が 59〜90% にばらついた。そこで題名だけを無地の地の上に別に作り、地を抜いて TITLE_BAND に重ねる。
TITLE_DEFAULT_STYLE = "Bold, clean white Japanese lettering with a soft warm glow; a long title is split into two lines with the key words larger."   # AI が書けなかったときの字


def title_prompt(title, style, bg="black"):
    """題名のロゴだけを作る指示文。地は無地の黒（明るい字）か白（暗い字）。地は後で抜く"""
    ground = "perfectly flat pure black (#000000)" if bg != "white" else "perfectly flat pure white (#FFFFFF)"
    return (f"A title logo for a Japanese short drama, alone on a {ground} background with nothing else in the image. "
            f"The logo text is the Japanese title {title}, exactly these {len(title)} characters in this order: {', '.join(title)}. Nothing else is written, no quotation marks or brackets. "   # 「」で囲むと括弧も字として描いた（「描かない」と書いても描いた）
            f"{re.sub('[「」『』]', '', (style or TITLE_DEFAULT_STYLE)).strip()} "
            "The lettering is centred and fills most of the canvas with an even empty margin around it. "
            "The letters have no outline or stroke around them, no frame, no box or banner behind them, no other text, no watermark, "
            "and the background stays one flat colour with no texture, gradient, light or shadow on it.")


def key_title(src):
    """無地の地の上の題名から地を抜いて、字のある所だけを切り出した RGBA を返す。地の色は四辺の画素の中央の値から測る"""
    from PIL import Image, ImageChops
    im = Image.open(src).convert("RGB")
    W, H = im.size
    edge = [im.getpixel((x, y)) for x in range(0, W, 16) for y in (2, H - 3)] + [im.getpixel((x, y)) for y in range(0, H, 16) for x in (2, W - 3)]
    bg = tuple(sorted(c[i] for c in edge)[len(edge) // 2] for i in range(3))
    diff = ImageChops.difference(im, Image.new("RGB", im.size, bg))
    r, g, b = diff.split()
    d = ImageChops.lighter(ImageChops.lighter(r, g), b)                 # 地との差（3 色のいちばん大きい差）
    alpha = d.point(lambda v: 0 if v < 14 else min(255, (v - 14) * 255 // 110))   # 差が小さい所は透明、はっきり違う所は不透明（光のにじみは半分透ける）
    bb = alpha.point(lambda v: 255 if v > 40 else 0).getbbox()
    if not bb:
        raise ValueError("題名の字が見つかりません")
    pad = 12
    bb = (max(0, bb[0] - pad), max(0, bb[1] - pad), min(W, bb[2] + pad), min(H, bb[3] + pad))
    im, alpha = im.crop(bb), alpha.crop(bb)
    a = [v / 255 for v in alpha.getdata()]                              # 地の色を差し引いて字の本当の色に戻す（半分透ける所が黒ずんだり白っぽくならないように）
    out = []
    for c, av in zip(im.getdata(), a):
        if av <= 0:
            out.append((0, 0, 0, 0))
        else:
            out.append(tuple(max(0, min(255, int(bg[i] + (c[i] - bg[i]) / av))) for i in range(3)) + (int(av * 255),))
    res = Image.new("RGBA", im.size)
    res.putdata(out)
    return res


def compose_title(src, part, dest):
    """背景の絵 src に題名のロゴ part（RGBA）を TITLE_BAND に重ねて dest に書く（下端をそろえ、幅は TITLE_MAX_W まで）。
    読みやすさのためにぼかした薄い影を真下に敷く（線で囲む縁取りはしない）。戻り値 (上端, 下端)（高さの割合）"""
    from PIL import Image, ImageFilter
    im = Image.open(src).convert("RGBA")
    W, H = im.size
    top, bottom = TITLE_BAND
    k = min(W * TITLE_MAX_W / part.width, H * (bottom - top) / part.height)
    logo = part.resize((max(1, round(part.width * k)), max(1, round(part.height * k))), Image.LANCZOS)
    x, y = (W - logo.width) // 2, round(H * bottom) - logo.height
    blur = max(3, W // 120)
    sh = Image.new("RGBA", (logo.width + blur * 6, logo.height + blur * 6), (0, 0, 0, 0))
    sa = Image.new("RGBA", logo.size, (0, 0, 0, 0))
    sa.putalpha(logo.getchannel("A").point(lambda v: int(v * 0.55)))
    sh.alpha_composite(sa, (blur * 3, blur * 3))
    sh = sh.filter(ImageFilter.GaussianBlur(blur))
    im.alpha_composite(sh, (x - blur * 3, y - blur * 3 + max(1, W // 300)))
    im.alpha_composite(logo, (x, y))
    im.convert("RGB").save(dest, "PNG")
    return round(y / H, 3), round((y + logo.height) / H, 3)


def _mock_title(title, dest):
    """試験用：題名を白い字で黒い地に描く（画像モデルの代わり）"""
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGB", TITLE_SIZE, (0, 0, 0))
    font = ImageFont.truetype("/usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc", 220)
    dr = ImageDraw.Draw(im)
    tb = dr.textbbox((0, 0), title or "題名", font=font)
    dr.text(((TITLE_SIZE[0] - (tb[2] - tb[0])) // 2 - tb[0], (TITLE_SIZE[1] - (tb[3] - tb[1])) // 2 - tb[1]), title or "題名", font=font, fill=(255, 240, 210))
    im.save(dest)


def generate(project, extra_ja="", with_title=True, report=lambda m: None, title=None):
    """サムネイルを 1 枚作って足す（代表は新しい 1 枚）。title＝入れる題名（渡したら作品のサムネイルの題名として残す。None は title_for）。戻り値は足した画像の記録"""
    from . import auth as _AUTH
    from . import generation as F
    from . import openai_image as OI
    slug = project["slug"]
    title = (title if title is not None else title_for(project)).strip()
    material = thumb_prompt(project, extra_ja, with_title, title)
    started = time.time()
    engine, usd = OI.PREFIX + OI.model(), 0.0                          # 作った機械と実額（記録と料金の記録に使う）

    def mark(status, error=None):
        def f(pj):
            t = _state(pj)
            t["status"], t["error"] = status, error
            t["started_at"] = started if status == "running" else None
            if title and title != (pj.get("title_ja") or "").strip():
                t["title_ja"] = title                                   # 変えた題名は次からも使う（発行先のカバーも）
            else:
                t.pop("title_ja", None)
            pj["thumbnails"] = t
        P.update_fresh(slug, f)

    mark("running")
    base = P.PROJECTS_DIR / slug / "thumbnails"
    base.mkdir(parents=True, exist_ok=True)
    try:
        tmp_dir = base / "_tmp"
        d = write_prompt(project, material, report)
        prompt, use, core, writer, write_err = d["prompt"], d["use"], d["core"], d["by"], d["error"]
        if write_err:
            report(write_err + "。材料の文のまま送ります")
        if F.MODE == "mock":
            from .images import _mock_card
            time.sleep(2.5)
            tmp_dir.mkdir(exist_ok=True)
            src = tmp_dir / f"mock_{int(started)}.png"
            _mock_card(src, "", "サムネイル（疑似）", color=(120, 60, 80), size=(720, 1280))
        else:
            from .images import clip_prompt
            report("サムネイルを作っています")
            files, usd = OI.generate_image(engine, clip_prompt(prompt, OI.MAX_CHARS), _refs(project, use), tmp_dir, aspect="9:16", report=report)
            src = files[0]
        n = 1 + max([int(p.stem) for p in base.glob("*.png") if p.stem.isdigit()] or [0])
        dest = base / f"{n}.png"
        w, h = _fit_916(src, dest)
        try:
            Path(src).unlink()
        except OSError:
            pass
        t_prompt, t_box, t_part, t_err = "", None, "", ""
        if with_title and title:                                         # 題名のロゴを別に作って決まった帯に重ねる
            t_prompt = title_prompt(title, d["title_style"], d["title_bg"])
            try:
                if F.MODE == "mock":
                    tmp_dir.mkdir(exist_ok=True)
                    t_src = tmp_dir / "mock_title.png"
                    _mock_title(title, t_src)
                else:
                    report("題名のロゴを作っています")
                    t_files, t_usd = OI.generate_image(engine, t_prompt, [], tmp_dir, aspect="3:2", report=report)
                    t_src, usd = t_files[0], usd + t_usd
                part = key_title(t_src)
                parts = base / "_parts"
                parts.mkdir(exist_ok=True)
                shutil.copy(dest, parts / f"{n}_bg.png")                # 題名の無い背景と、抜いた題名を残す（作り直し・差し替え用）
                part.save(parts / f"{n}_title.png")
                t_part = f"thumbnails/_parts/{n}_title.png"
                t_box = list(compose_title(dest, part, dest))
            except Exception as e:
                t_err = str(e)[:200]
                report(f"題名のロゴを作れませんでした（{t_err}）。題名の無い絵を残します")
        shutil.rmtree(tmp_dir, ignore_errors=True)
        rec = {"path": f"thumbnails/{dest.name}", "created_at": P.now_iso(), "width": w, "height": h, "with_title": bool(t_box), "title_ja": title if t_box else "",
               "extra_ja": (extra_ja or "").strip(), "use": use, "core_ja": core, "prompt": prompt, "prompt_base": material,
               "prompt_by": writer, "prompt_error": write_err, "title_style": d["title_style"], "title_bg": d["title_bg"], "title_prompt": t_prompt,
               "title_box": t_box, "title_part": t_part, "title_error": t_err, "by": _AUTH.current_id(), "gen_seconds": int(time.time() - started),
               "model": engine if F.MODE != "mock" else "mock"}

        def add(pj):
            t = _state(pj)
            t["images"].append(rec)
            t["primary"] = len(t["images"]) - 1
            t["status"], t["error"], t["started_at"] = None, None, None
            pj["thumbnails"] = t
        P.update_fresh(slug, add)
        F.log_cost(P.load(slug), engine if F.MODE != "mock" else "mock", usd, "thumbnail", images=1)
        try:
            P.log_activity(slug, "サムネイルができた", dest.name, user=_AUTH.current(), source="生成")
        except Exception:
            pass
        report(f"サムネイルができました（{w}×{h}）")
        return rec
    except Exception as e:
        mark("failed", str(e)[:300])
        report(f"サムネイル：失敗 {e}")
        return None


# ── 表紙の印（レーベルのロゴなどを、あとから題名のすぐ上に重ねる）──
# 印の画像は自分で用意する：MOTTO_BADGE_DIR（既定は data/badge）に badge_color.png（明るい所に置く色つき）と
# badge_white.png（暗い所に置く白一色）。横長の透過 PNG。無ければ印の機能は使えない。
BADGE_DIR = Path(os.environ.get("MOTTO_BADGE_DIR") or Path(__file__).resolve().parent.parent / "data" / "badge")
BADGE_W = 0.45                    # 印の幅＝絵の幅の 45%（720px で約 324px。決まりの最小 80px を大きく超える）
BADGE_ICON = 158 / 850            # 印の高さ ÷ 印の幅の目安（上の余白＝印の高さの 1/2 に使う）
TITLE_TOP = 0.62                  # 題名の位置が分からないときの、題名の上端（高さの割合）
LIGHT = 150                       # 印を置く所の明るさ（0〜255）がこれ以上なら基本形（赤）、未満なら白一色の反転
TITLE_ASK = ("この画像は縦長のドラマの表紙です。絵の中に描かれた題名の文字（大きな題名のロゴ。小さな飾りの文字は除く）の範囲を答えてください。\n"
             "次の形の JSON だけを書く：{\"found\": true か false, \"top\": 題名の上端, \"bottom\": 題名の下端}。top と bottom は画像の高さを 1 とした 0〜1 の数。")


def title_box(src, slug=None):
    """絵の中の題名の上端・下端（高さの割合）を AI に画像を見せて聞く。分からなければ None"""
    from . import generation as F
    from . import llm as L
    if F.MODE == "mock":
        return None
    try:
        out = L.complete("image.thumb_title", TITLE_ASK, slug=slug, timeout=300, images=[str(Path(src).resolve())], override=WRITER).text or ""   # 画像は絶対パスで渡す（相対パスだと画像が届かず「題名なし」と答えた）
        m = re.search(r"\{.*\}", out, re.S)
        d = json.loads(m.group(0)) if m else {}
        top, bottom = float(d.get("top")), float(d.get("bottom"))
        if d.get("found") and 0.05 < top < bottom <= 1.0:
            return top, bottom
    except Exception:
        pass
    return None


def compose_badge(src, dest, box):
    """src の絵の題名の上に印を重ねて dest に書く。box＝題名の (上端, 下端) か None。返り値 (印の種類 color|white, 印の上端の y)"""
    from PIL import Image, ImageStat
    im = Image.open(src).convert("RGB")
    W, H = im.size
    bw = int(W * BADGE_W)
    clear = int(bw * BADGE_ICON / 2)                                    # 決まりの余白＝アイコンの高さの 1/2
    top = (box[0] if box else TITLE_TOP) * H
    bh = round(bw * BADGE_ICON)
    y = int(max(H * 0.04, top - clear - bh))
    x = (W - bw) // 2
    light = ImageStat.Stat(im.crop((x, y, x + bw, y + bh)).convert("L")).mean[0]
    kind = "color" if light >= LIGHT else "white"
    f = BADGE_DIR / f"badge_{kind}.png"
    if not f.is_file():
        raise FileNotFoundError(f"印の画像がありません（{f}）。MOTTO_BADGE_DIR に badge_color.png と badge_white.png を置いてください")
    badge = Image.open(f).convert("RGBA")
    badge = badge.resize((bw, round(bw * badge.height / badge.width)), Image.LANCZOS)
    out = im.convert("RGBA")
    if kind == "white":                                                 # 白一色は明るい所でも読めるよう、真下にぼかした薄い影（線で囲む縁取りはしない）
        from PIL import ImageFilter
        sh = Image.new("RGBA", badge.size, (0, 0, 0, 0))
        sh.putalpha(badge.getchannel("A").point(lambda a: int(a * 0.45)))
        pad = Image.new("RGBA", (badge.width + 40, badge.height + 40), (0, 0, 0, 0))
        pad.alpha_composite(sh, (20, 20))
        pad = pad.filter(ImageFilter.GaussianBlur(max(2, bw // 80)))
        out.alpha_composite(pad, (x - 20, y - 20 + max(1, bw // 160)))
    out.alpha_composite(badge, (x, y))
    out.convert("RGB").save(dest)
    return kind, y


def add_badge(project, idx, report=lambda m: None):
    """サムネイル idx に印を付けた 1 枚を足す（元の絵は残す。代表は新しい 1 枚）。戻り値は足した画像の記録"""
    from . import auth as _AUTH
    slug = project["slug"]
    t = project.get("thumbnails") or {}
    base_rec = (t.get("images") or [])[idx]
    src = P.PROJECTS_DIR / slug / base_rec["path"]
    box = base_rec.get("title_box")                                     # 題名を重ねて作った絵は位置が記録にある
    if not box and base_rec.get("with_title"):                          # 前の作り方（絵の中に題名を描かせた）の絵だけ、画像を見て測る
        report("題名の位置を確かめています")
        box = title_box(src, slug)
    base = P.PROJECTS_DIR / slug / "thumbnails"
    n = 1 + max([int(p.stem) for p in base.glob("*.png") if p.stem.isdigit()] or [0])
    dest = base / f"{n}.png"
    kind, y = compose_badge(src, dest, box)
    rec = {k: v for k, v in base_rec.items() if k not in ("path", "created_at", "by", "gen_seconds")}
    rec.update({"path": f"thumbnails/{dest.name}", "created_at": P.now_iso(), "by": _AUTH.current_id(),
                "badge": "badge", "badge_kind": kind, "badge_from": base_rec["path"], "title_box": list(box) if box else None})

    def add(pj):
        tt = _state(pj)
        tt["images"].append(rec)
        tt["primary"] = len(tt["images"]) - 1
        pj["thumbnails"] = tt
    P.update_fresh(slug, add)
    try:
        P.log_activity(slug, "サムネイルに motto オリジナルの印を付けた", dest.name, user=_AUTH.current(), source="編集")
    except Exception:
        pass
    report("motto オリジナルの印を付けました" + ("" if box else "（題名の位置が分からなかったので、高さの 6 割の所に置きました）"))
    return rec
