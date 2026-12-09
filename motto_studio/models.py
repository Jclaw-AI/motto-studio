"""使用モデルの一覧表：endpoint ID・引数の組み立て・単価・参照枚数の上限（ネットワークは使わない）"""
import math
import os
from dataclasses import dataclass, field

USD_JPY = 150.0  # 円換算の目安（表示用）


@dataclass
class Model:
    key: str
    name_ja: str
    endpoint: str                 # 参照画像モード（reference-to-video 等）
    kind: str                     # "video" | "image"
    max_refs: int                 # 参照画像の上限
    note_ja: str = ""             # 設定画面に出す日本語の根拠・注意
    experimental: bool = False    # 未検証のモデルは「試験的」と表示
    i2v_endpoint: str = ""        # 絵コンテを開始フレームとして渡す専用 endpoint（Veo）
    flf_endpoint: str = ""        # 開始＋終了フレーム指定の endpoint（Veo）。次カットの絵コンテを終わりの絵にする
    fixed_seconds: int = 0        # 尺が固定のモデル（Veo は 8 秒）
    min_seconds: int = 4
    max_seconds: int = 30
    resolutions: tuple = ("720p",)
    price_per_sec: dict = field(default_factory=dict)   # 解像度 → $/秒（Seedance はトークン計算で算出）
    price_per_image: float = 0.0
    japanese_prompt_ok: bool = True                     # 微修正文を日本語のまま送ってよいか
    speech_cps: float = 0.0                             # このモデルが日本語を話す実際の速さ（読みの拍/秒・間を含む）。0 なら P.SPEECH_CPS
    style: str = "seedance"                             # 送る文の書き方（prompts.py）：seedance／kling／wan


VIDEO_MODELS = {
    # 既定は APIRouter（OpenAI Videos API の形。motto_studio/openai_video.py）。モデルは管理画面か環境変数 MOTTO_VIDEO_MODELS で足せる。
    # style は送る文の書き方（prompts.py）：seedance／kling／wan
    "seedance20fast": Model(
        key="seedance20fast", name_ja="Seedance 2.0 Fast", style="seedance",
        endpoint="openai:seedance-2.0-fast", kind="video", max_refs=1,
        note_ja="ByteDance の Seedance 2.0 の高速版。日本語のセリフに対応。1 本 4〜15 秒。",
        min_seconds=4, max_seconds=15, resolutions=("480p", "720p"), speech_cps=8.0,
    ),
    "kling30": Model(
        key="kling30", name_ja="Kling 3.0", style="kling",
        endpoint="openai:kling-3.0", kind="video", max_refs=1,
        note_ja="Kuaishou の Kling 3.0。動きが大きい場面に強い。1 本 5〜10 秒。",
        min_seconds=5, max_seconds=10, resolutions=("720p", "1080p"), speech_cps=8.0,
    ),
    "wan27": Model(
        key="wan27", name_ja="Wan 2.7", style="wan",
        endpoint="openai:wan2.7", kind="video", max_refs=1,
        note_ja="Alibaba の Wan 2.7。1 本 5〜10 秒。",
        min_seconds=5, max_seconds=10, resolutions=("480p", "720p", "1080p"), speech_cps=8.0,
    ),
}


def _extra_video_models():
    """環境変数 MOTTO_VIDEO_MODELS（JSON の配列）でモデルを足す。
    例：[{"key": "my-model", "name_ja": "自前の H 系", "endpoint": "mybackend:h-model", "style": "seedance", "max_refs": 4}]"""
    import json
    raw = os.environ.get("MOTTO_VIDEO_MODELS", "").strip()
    if not raw:
        return
    try:
        rows = json.loads(raw)
    except ValueError as e:
        print(f"[models] MOTTO_VIDEO_MODELS を読めません：{e}", flush=True)
        return
    for r in rows if isinstance(rows, list) else []:
        try:
            r = dict(r)
            r.setdefault("kind", "video")
            r.setdefault("max_refs", 1)
            r.setdefault("name_ja", r["key"])
            if "resolutions" in r:
                r["resolutions"] = tuple(r["resolutions"])
            VIDEO_MODELS[r["key"]] = Model(**r)
        except (KeyError, TypeError) as e:
            print(f"[models] MOTTO_VIDEO_MODELS の {r} を読めません：{e}", flush=True)


_extra_video_models()

# 画像は OpenAI 互換の Images API（motto_studio/openai_image.py。既定は APIRouter）。生成と編集（参照画像あり）の 2 本で 1 系統
IMAGE_FAMILIES = {
    "openai": {
        "name_ja": "OpenAI 互換の Images API",
        "note_ja": "/images/generations と /images/edits。モデルは管理画面の設定 image.openai_model",
        "gen": Model(key="openai_image", name_ja="画像の生成", endpoint="openai:image", kind="image", max_refs=0),
        "edit": Model(key="openai_image_edit", name_ja="画像の編集", endpoint="openai:image", kind="image", max_refs=6),
    },
}
IMAGE_MODELS = {m.key: m for fam in IMAGE_FAMILIES.values() for m in (fam["gen"], fam["edit"])}


def image_family(project=None):
    return IMAGE_FAMILIES["openai"]


def image_price(project=None, edit=False, refs=0):
    """1 枚の見積（価格表の image の額）"""
    from . import openai_image as OI
    from . import pricing as PR
    return PR.image_usd(OI.PREFIX + OI.model())


ENABLED_VIDEO_MODELS = __import__("motto_studio.infra", fromlist=["enabled_video_models"]).enabled_video_models()   # 管理画面で選べる動画モデル（motto_studio/infra.py）


def usable_video_models():
    """いま実際に使える動画モデルのキー（選べる かつ 送り先が接続済み。motto_studio/infra.py）"""
    from . import infra as INF
    return INF.available_video_models()


def default_video_model_key():
    """新しい作品の既定：使えるモデルの先頭。1 つも使えなければ「選べる」の先頭（作るときに断る）"""
    return (usable_video_models() or list(ENABLED_VIDEO_MODELS) or list(VIDEO_MODELS))[0]


def enabled_video_model_key(key):
    """選べないモデルなら既定に置き換える"""
    return key if key in ENABLED_VIDEO_MODELS else default_video_model_key()


def video_ready():
    """画面用：いま動画を作れるか。{short: 既定のモデルで作れる, default: 既定のモデルの名前}"""
    usable = usable_video_models()
    return {"short": bool(usable), "default": VIDEO_MODELS[usable[0]].name_ja if usable else ""}


# ビートごとの動画の振り分け：作品のモデル（main）か、ビートで指定した別のモデル（route にモデルのキー）
ROUTES = {"main": "作品の動画モデル"}


def route_of(cut):
    """ビートで指定した動画モデルのキー（無ければ None＝作品のモデル）"""
    r = (cut or {}).get("route")
    return r if r in VIDEO_MODELS else None


def cut_models(project, cut):
    """そのビートを作るモデル"""
    return [cut_model(project, cut)]


def cut_model(project, cut):
    """そのビートの主なモデル（秒数の上限・見積に使う）"""
    r = route_of(cut)
    return VIDEO_MODELS[r] if r else video_model(project)


def video_model(project):
    key = project["settings"].get("video_model") or default_video_model_key()
    if key not in VIDEO_MODELS:
        key = default_video_model_key()
    return VIDEO_MODELS[key]


def cut_seconds(project, model=None, cut=None):
    """このカットに頼む秒数。カットの seconds → 無ければ settings.cut_seconds。モデルの範囲で、足りる整数に切り上げる"""
    m = model or video_model(project)
    want = None
    if cut is not None and cut.get("seconds"):
        want = float(cut["seconds"])
    if want is None:
        want = float(project["settings"].get("cut_seconds", 8))
    if m.fixed_seconds:
        return m.fixed_seconds
    return max(m.min_seconds, min(m.max_seconds, math.ceil(want - 0.05)))   # 四捨五入だと 6.5 秒のビートを 6 秒で頼み、語尾が切れる


def allowed_seconds(model, storyboard=True):
    """そのモデルで指定できる秒数"""
    if model.fixed_seconds:
        return [model.fixed_seconds]
    return list(range(model.min_seconds, model.max_seconds + 1))


def constraints_ja(project):
    """脚本を書く前に知っておく制約（スキルと画面の両方で使う）"""
    m = video_model(project)
    secs = allowed_seconds(m)
    sec_text = "／".join(str(x) for x in secs) + " 秒のいずれか" if m.fixed_seconds else f"{m.min_seconds}〜{m.max_seconds} 秒"
    if m.max_refs <= 1:
        refs_text = "絵コンテ（最初のフレーム）だけを渡すので、人物の顔や服装は絵コンテの段階で確認する。1 カットに映す人物は 2 人までが安全"
    else:
        refs_text = f"参照画像は絵コンテ込みで {m.max_refs} 枚まで（人物・小道具・場所の画像を渡せる）"
    return {"video_model": m.key, "video_model_name_ja": m.name_ja, "seconds_text": sec_text, "allowed_seconds": secs,
            "max_refs": m.max_refs, "board_only": m.max_refs <= 1, "refs_text": refs_text,
            "image_model_name_ja": image_family(project)["name_ja"], "japanese_prompt_ok": m.japanese_prompt_ok}


def resolution_for(project, model, cut=None):
    """設定の解像度をそのモデルが受け付ける形に合わせる。ビートの res（Film Studio の下書き 480p／本番 720p）があればそれを先に"""
    if cut is not None and cut.get("res") in model.resolutions:
        return cut["res"]
    want = project["settings"].get("resolution", "720p")
    if want in model.resolutions:
        return want
    table = {"480p": ("480p", "540p", "720p"), "540p": ("540p", "480p", "720p"), "720p": ("720p", "768p", "1080p", "480p"), "1080p": ("1080p", "720p")}
    for cand in table.get(want, ()):
        if cand in model.resolutions:
            return cand
    return model.resolutions[0]


def estimate_video_usd(model, resolution, seconds):
    from . import pricing as PR                                        # 価格は管理画面の価格表（1 秒あたり）
    return PR.video_per_sec(model, resolution) * seconds


def estimate_project(project):
    """作品全体の見積（未生成分のみ）。カットごとの秒数を合計する。UI と cost コマンドの両方で使う"""
    m = video_model(project)
    res = resolution_for(project, m)
    cuts = project.get("cuts", [])
    videos_left = [c for c in cuts if c["video"]["status"] != "done" or c["video"].get("dirty")]
    boards_left = [c for c in cuts if c.get("mode", "storyboard") == "storyboard"
                   and (c["board"]["selected"] is None or c["board"].get("dirty"))]
    assets_left = [a for k in ("characters", "locations", "props") for a in project["assets"].get(k, []) if not a["images"]]
    img_price = image_price(project)
    from . import dub as _DUB                                              # 声を重ねるビートは 2 本分（声用と映像用）
    per_cut = {c["n"]: round(estimate_video_usd(m, res, cut_seconds(project, m, c)) * _DUB.gens(project, c), 3) for c in cuts}
    total_secs = sum(cut_seconds(project, m, c) for c in cuts)
    est = {
        "model": m.key, "model_name_ja": m.name_ja, "resolution": res,
        "image_model": "openai", "image_model_name_ja": image_family(project)["name_ja"], "image_usd": round(img_price, 3),
        "seconds": cut_seconds(project, m), "total_seconds": total_secs,
        "per_cut_usd": round(estimate_video_usd(m, res, cut_seconds(project, m)), 3),
        "per_cut": per_cut,
        "videos": len(videos_left), "videos_usd": round(sum(per_cut[c["n"]] for c in videos_left), 2),
        "boards": len(boards_left), "boards_usd": round(img_price * len(boards_left), 2),
        "assets": len(assets_left), "assets_usd": round(img_price * len(assets_left), 2),
    }
    est["total_usd"] = round(est["videos_usd"] + est["boards_usd"] + est["assets_usd"], 2)
    est["total_jpy"] = int(est["total_usd"] * USD_JPY)
    return est


DEFAULT_GEN_SECONDS = 180                                                    # 動画 1 本の目安（実測が溜まると置き換わる）
DEFAULT_IMAGE_SECONDS = 35


def _median(xs):
    xs = sorted(x for x in xs if x)
    return xs[len(xs) // 2] if xs else None


def expected_gen_seconds(project, model_key):
    """このモデルで動画 1 本にかかる予想秒数（この作品の直近 5 本の実測の中央値。無ければ既定）"""
    seen = [ver.get("gen_seconds") for c in project.get("cuts", []) for ver in c["video"].get("versions", []) if ver.get("model") == model_key and ver.get("gen_seconds")]
    return _median(seen[-5:]) or DEFAULT_GEN_SECONDS


def expected_image_seconds(project):
    """素材画像 1 回の予想秒数（この作品の直近の実測の中央値。無ければ既定）"""
    seen = [im.get("gen_seconds") for k in ("characters", "locations", "props") for a in project["assets"].get(k, []) for im in a.get("images", []) if im.get("gen_seconds")]
    return _median(seen[-5:]) or DEFAULT_IMAGE_SECONDS


def image_model_table():
    """設定画面用：画像モデルの系統一覧"""
    return [{"key": k, "name_ja": f["name_ja"], "note_ja": f["note_ja"], "usd_per_image": image_price(),
             "max_refs": f["edit"].max_refs, "experimental": False} for k, f in IMAGE_FAMILIES.items()]


def model_table():
    """設定画面用：モデル一覧と 8 秒あたりの単価"""
    rows = []
    usable = usable_video_models()
    for m in sorted(VIDEO_MODELS.values(), key=lambda m: usable.index(m.key) if m.key in usable else 99):
        if m.key not in usable:                              # 選べない・送り先がつながっていないモデルは一覧に出さない
            continue
        prices = {r: round(estimate_video_usd(m, r, 8), 2) for r in m.resolutions}
        rows.append({"key": m.key, "name_ja": m.name_ja, "note_ja": m.note_ja, "experimental": m.experimental,
                     "max_refs": m.max_refs, "fixed_seconds": m.fixed_seconds,
                     "min_seconds": m.min_seconds, "max_seconds": m.max_seconds,
                     "resolutions": list(m.resolutions), "usd_per_8s": prices,
                     "japanese_prompt_ok": m.japanese_prompt_ok})
    return rows


# ----------------------------------------------------------------------
# API に送る引数の組み立て
# ----------------------------------------------------------------------

def build_video_args(project, model, prompt, ref_urls, board_url=None, cut=None, last_url=None, negative=None, audio_paths=None):
    """バックエンドに渡す引数。返り値は (endpoint, arguments)。参照画像はローカルのパスで、先頭が絵コンテ"""
    from . import project as P
    refs = ([board_url] if board_url else []) + list(ref_urls or [])
    args = {"prompt": prompt, "reference_images": [str(r) for r in refs[: max(1, model.max_refs)]],
            "aspect_ratio": P.aspect_of(project), "duration": cut_seconds(project, model, cut),
            "resolution": resolution_for(project, model, cut), "generate_audio": True}
    if audio_paths:
        args["reference_audios"] = [str(a) for a in audio_paths]
    if negative:
        args["negative_prompt"] = negative
    return model.endpoint, args


def video_url_from_result(result):
    """送り先の応答から動画 URL を取り出す（モデルごとの差を吸収）"""
    v = result.get("video") or {}
    url = v.get("url") if isinstance(v, dict) else None
    if not url and isinstance(result.get("videos"), list) and result["videos"]:
        url = result["videos"][0].get("url")
    if not url:
        raise ValueError(f"応答に動画 URL がありません: {str(result)[:300]}")
    return url


def image_urls_from_result(result):
    """複数候補の URL 一覧"""
    imgs = result.get("images") or []
    urls = [i.get("url") for i in imgs if isinstance(i, dict) and i.get("url")]
    if not urls and isinstance(result.get("image"), dict) and result["image"].get("url"):
        urls = [result["image"]["url"]]
    if not urls:
        raise ValueError(f"応答に画像 URL がありません: {str(result)[:300]}")
    return urls


def image_url_from_result(result):
    imgs = result.get("images") or []
    if imgs and isinstance(imgs, list) and imgs[0].get("url"):
        return imgs[0]["url"]
    if isinstance(result.get("image"), dict) and result["image"].get("url"):
        return result["image"]["url"]
    raise ValueError(f"応答に画像 URL がありません: {str(result)[:300]}")
