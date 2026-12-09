"""Film Studio（キャンバス型の制作画面。今までの流れは Drama Studio として残す）。
1 枚のキャンバスに札（ノード）を並べ、線でつないで作る。札の中身は今までのデータ（素材・ビート・版）を指す＝project.json が単一の真実。
札だけのもの（テキスト・自由な画像・音・手描き・3D の配置・参考動画）は canvas.nodes[].data に持ち、ファイルは assets/canvas/。
UI（server.py）とコマンド（cli.py）は同じ関数を呼ぶ"""
import json
import shutil
import time
import uuid
from pathlib import Path

from . import project as P

BACKED = ("style", "character", "location", "prop", "scene", "storyboard", "video")      # 中身を今のデータに持つ札
FREE = ("text", "image", "audio", "whiteboard", "shot3d", "refvideo")                    # 札だけのもの
KIND_OF = {"characters": "character", "locations": "location", "props": "prop"}
ASSET_KIND = {v: k for k, v in KIND_OF.items()}
SIZE = {"style": (340, 380), "character": (340, 380), "location": (340, 380), "prop": (340, 380), "scene": (340, 400),
        "storyboard": (340, 240), "video": (340, 300), "text": (300, 200), "image": (300, 260), "audio": (300, 120),
        "whiteboard": (300, 260), "shot3d": (300, 260), "refvideo": (300, 230)}
GAP_X, GAP_Y = 40, 60

# 演出の操作（カメラ・カメラワーク・スタイル・照明・色のプリセット。送る文に英語で足す）
CAMERA_BODIES = {"": "", "arri_alexa": "ARRI Alexa 35", "arri_lf": "ARRI Alexa LF", "red_v": "RED V-Raptor", "sony_venice": "Sony Venice 2",
                 "imax": "IMAX 70mm film camera", "film16": "16mm film camera", "vhs": "1990s VHS camcorder", "phone": "smartphone camera"}
LENSES = {"": "", "spherical": "clean spherical prime lens", "anamorphic": "anamorphic lens with oval bokeh", "vintage": "vintage soft prime lens",
          "macro": "macro lens", "fisheye": "fisheye lens", "tiltshift": "tilt-shift lens with a miniature-like plane of focus"}
FOCALS = ("", "14", "24", "35", "50", "85", "135", "200")
APERTURES = ("", "1.4", "2.0", "2.8", "4", "5.6", "8", "11")
MOVES = {"": "", "static": "The camera holds a static shot.", "push_in": "The camera slowly pushes in.", "pull_out": "The camera slowly pulls out.",
         "pan_left": "The camera pans left.", "pan_right": "The camera pans right.", "tilt_up": "The camera tilts up.", "tilt_down": "The camera tilts down.",
         "truck_left": "The camera trucks left alongside the subject.", "truck_right": "The camera trucks right alongside the subject.",
         "dolly_in": "Dolly in toward the subject.", "orbit_180": "The camera orbits 180 degrees around the subject.",
         "orbit_360": "The camera orbits 360 degrees around the subject.", "crane_up": "The camera cranes up and away.",
         "handheld": "Handheld camera with slight natural shake.", "tracking": "The camera tracks behind the subject as they move.",
         "hitchcock": "Hitchcock dolly zoom: the background stretches while the subject stays the same size.",
         "crash_zoom": "A quick crash zoom onto the subject.", "fpv": "FPV drone shot flying through the space."}
RHYTHMS = {"": "", "slow": "Slow, lingering pacing with long holds.", "steady": "Steady, even pacing.", "quick": "Quick cutting rhythm with short shots.",
           "build": "Pacing that starts slow and builds to faster cuts."}
LIGHTS = {"": "", "golden": "Warm golden-hour sunlight.", "blue_hour": "Cool blue-hour twilight.", "low_key": "Low-key lighting with deep shadows and chiaroscuro.",
          "high_key": "Soft high-key lighting with gentle shadows.", "neon": "Neon practical lights in magenta and cyan.", "window": "Soft window light from one side.",
          "rim": "Strong backlight creating a rim of light around the subject.", "candle": "Flickering candlelight.", "overcast": "Flat overcast daylight.",
          "moon": "Cold moonlight through the darkness.", "soft_cross": "Soft cross-lighting from two sides.",
          "contre_jour": "Contre-jour: the light source is behind the subject, facing the camera.", "overhead": "Light falls from directly overhead.",
          "practicals": "Lit only by practical lamps visible in the scene.", "silhouette": "The subjects are silhouettes against a bright background.",
          "rembrandt": "Rembrandt key light with a small triangle of light on the shadow-side cheek.", "hard_split": "Hard split lighting: half of the face lit, half in shadow.",
          "blinds": "Light through venetian blinds casts striped shadows."}
COLORS = {"": "", "teal_orange": "Teal-and-orange color grade.", "bleach": "Bleach-bypass, desaturated high-contrast grade.", "kodak": "Warm Kodak film-stock colors.",
          "fuji": "Cool Fujifilm film-stock colors with green shadows.", "mono": "Black-and-white monochrome.", "pastel": "Soft pastel palette.",
          "noir": "Deep blacks and crushed shadows, noir grade.", "vivid": "Vivid saturated colors."}
VSTYLES = {"": "", "thriller": "Psychological thriller look: muted, cold, controlled framing.", "romance": "Romantic drama look: soft, warm, gentle bloom.",
           "documentary": "Documentary realism: natural light, observational framing.", "wes": "Symmetrical pastel compositions, centered framing.",
           "noir": "Film noir look: hard shadows, venetian-blind light.", "anime": "Japanese anime cel-shaded style.", "pixar": "3D animated feature-film style."}
DIRECTION_KEYS = ("body", "lens", "focal", "aperture", "move", "rhythm", "light", "color", "vstyle")


def is_film(project):
    return ((project or {}).get("settings") or {}).get("studio") == "film"


def presets():
    """画面の選択肢（日本語の名前は画面側）"""
    return {"bodies": CAMERA_BODIES, "lenses": LENSES, "focals": FOCALS, "apertures": APERTURES, "moves": MOVES,
            "rhythms": RHYTHMS, "lights": LIGHTS, "colors": COLORS, "vstyles": VSTYLES}


def direction_text(cut):
    """ビートの演出（cuts[].direction）を送る文の英語に。空なら ""（画像でなく指示文に変える）"""
    d = (cut or {}).get("direction") or {}
    out = []
    cam = [x for x in (CAMERA_BODIES.get(d.get("body") or ""), LENSES.get(d.get("lens") or "")) if x]
    if d.get("focal"):
        cam.append(f"{d['focal']}mm focal length")
    if d.get("aperture"):
        cam.append(f"f/{d['aperture']}")
    if cam:
        out.append("Shot on " + ", ".join(cam) + ".")
    for table, key in ((MOVES, "move"), (RHYTHMS, "rhythm"), (LIGHTS, "light"), (COLORS, "color"), (VSTYLES, "vstyle")):
        if table.get(d.get(key) or ""):
            out.append(table[d[key]])
    return " ".join(out)


def set_direction(project, cut_id, patch):
    c = cut_by_id(project, cut_id)
    d = c.setdefault("direction", {})
    for k, v in (patch or {}).items():
        if k in DIRECTION_KEYS:
            if v:
                d[k] = str(v)
            else:
                d.pop(k, None)
    P.mark_dirty(project, c["n"], board=False, video=True)
    return c


# ----------------------------------------------------------------------
# 札の置き場所
# ----------------------------------------------------------------------

def canvas(project):
    cv = project.setdefault("canvas", {})
    cv.setdefault("nodes", [])
    cv.setdefault("edges", [])
    cv.setdefault("timeline", {"clips": []})
    return cv


def cut_by_id(project, cut_id):
    c = next((c for c in project.get("cuts") or [] if c.get("id") == cut_id), None)
    if c is None:
        raise KeyError(f"ビート '{cut_id}' がありません")
    return c


def _new_id():
    return "n" + uuid.uuid4().hex[:8]


def _want_backed(project):
    """今のデータから、あるべき札（種類, ref）の一覧"""
    want = [("style", "style")]
    for k, t in KIND_OF.items():
        for a in project["assets"].get(k) or []:
            want.append((t, a["id"]))
    for c in project.get("cuts") or []:
        want.append(("scene", c["id"]))
        if (c.get("video") or {}).get("versions") or (c.get("video") or {}).get("pending"):
            want.append(("video", c["id"]))
    for n in canvas(project)["nodes"]:                                  # 絵コンテは作ったときだけ札になる（版は札に持つ）
        if n["type"] == "storyboard":
            want.append(("storyboard", n.get("ref")))
    return want


STALE_RUNNING = 20 * 60                                                 # これより前に始めて「作っています」のままの札は、止まったものとみなす（再起動など）


def is_running(data):
    d = data or {}
    return d.get("status") == "running" and time.time() - float(d.get("started_at") or 0) < STALE_RUNNING


def needs_sync(project):
    """札が今のデータとずれているか（書かずに確かめる。画面の取得のたびに呼ぶので軽く）"""
    cv = (project.get("canvas") or {})
    have = {(n["type"], n.get("ref")) for n in cv.get("nodes") or [] if n["type"] in BACKED}
    return (have != set(_want_backed(project)) or any(n.get("x") is None for n in cv.get("nodes") or [])
            or "clips" not in (cv.get("timeline") or {"clips": []}))         # 古い形の Timeline は新しい形に移す


def refresh_film_refs(project):
    """シーン札につないだ画像（3D の配置・手描き・自由な画像）を、そのビートの動画の参照（cuts[].film_refs）にする"""
    cv = canvas(project)
    scene_of = {n["id"]: n.get("ref") for n in cv["nodes"] if n["type"] == "scene"}
    want = {}
    for e in cv["edges"]:
        cid = scene_of.get(e["to"])
        if not cid:
            continue
        try:
            src = find_node(project, e["from"])
        except KeyError:
            continue
        f = node_image_path(project, src) if src["type"] in ("image", "shot3d", "whiteboard", "storyboard") else None
        if f and Path(f).exists():
            want.setdefault(cid, []).append({"path": _rel(project, f), "node": src["id"]})
    for c in project.get("cuts") or []:
        if want.get(c["id"]):
            if c.get("film_refs") != want[c["id"]]:
                c["film_refs"] = want[c["id"]]
                P.mark_dirty(project, c["n"], board=False, video=True)
        elif c.pop("film_refs", None):
            P.mark_dirty(project, c["n"], board=False, video=True)


def sync(project):
    """札を今のデータに合わせる：無い札を足し（場所は整列の位置）、中身の消えた札を外す。変わったら True"""
    cv = canvas(project)
    timeline(project)
    have = {(n["type"], n.get("ref")) for n in cv["nodes"] if n["type"] in BACKED}
    want = _want_backed(project)
    wset = set(want)
    cuts = {c["id"] for c in project.get("cuts") or []}
    before = len(cv["nodes"])
    cv["nodes"] = [n for n in cv["nodes"] if n["type"] not in BACKED or (n["type"], n.get("ref")) in wset
                   and (n["type"] not in ("storyboard",) or n.get("ref") in cuts)]
    ids = {n["id"] for n in cv["nodes"]}
    cv["edges"] = [e for e in cv["edges"] if e.get("from") in ids and e.get("to") in ids]
    added = False
    for t, ref in want:
        if (t, ref) not in have:
            cv["nodes"].append({"id": _new_id(), "type": t, "ref": ref, "x": None, "y": None})
            added = True
    if added:
        organize(project, only_new=True)
    return added or len(cv["nodes"]) != before


def _size_of(project, sizes=None):
    """札の大きさ：画面で測った実寸（整列のとき・札が描かれたときに画面が送る canvas.sizes）→ 無ければ目安の SIZE"""
    known = {**(canvas(project).get("sizes") or {}), **(sizes or {})}

    def wh(n):
        v = known.get(n["id"])
        return (float(v[0]), float(v[1])) if isinstance(v, (list, tuple)) and len(v) == 2 else SIZE.get(n["type"], (300, 260))
    return wh


def organize(project, only_new=False, sizes=None):
    """整列（段組み）：上から 人物 → 舞台・小道具・スタイル → シーン札（話の順）→ 絵コンテ → 動画。
    札だけのものは左の列に縦に。only_new なら場所の無い札だけ、今ある札と重ならない所に置く（_place_new）。sizes＝画面で測った札の大きさ {id: [幅, 高さ]}"""
    cv = canvas(project)
    wh = _size_of(project, sizes)
    if only_new:
        for n in cv["nodes"]:
            if n.get("x") is None:
                _place_new(project, n, wh)
        return cv
    by = {}
    for n in cv["nodes"]:
        by.setdefault(n["type"], []).append(n)
    order_assets = {a["id"]: i for i, a in enumerate([a for k in ("characters", "locations", "props") for a in project["assets"].get(k) or []])}
    cut_pos = {c["id"]: i for i, c in enumerate(project.get("cuts") or [])}
    col = lambda i: i * (SIZE["scene"][0] + GAP_X)
    y = 0
    rows = [sorted(by.get("character", []), key=lambda n: order_assets.get(n["ref"], 0)),
            sorted(by.get("location", []) + by.get("prop", []), key=lambda n: order_assets.get(n["ref"], 0)) + by.get("style", [])]
    for row in rows:
        for i, n in enumerate(row):
            n["x"], n["y"] = col(i), y
        if row:
            y += max(wh(n)[1] for n in row) + GAP_Y
    for kind in ("scene", "storyboard", "video"):                       # 段の高さは、その段でいちばん高い札に合わせる
        row = by.get(kind, [])
        if not row:
            continue
        for n in row:
            n["x"], n["y"] = col(cut_pos.get(n.get("ref"), 0)), y
        y += max(wh(n)[1] for n in row) + GAP_Y
    fy = 0
    for n in [n for t in FREE for n in by.get(t, [])]:
        n["x"], n["y"] = -(SIZE[n["type"]][0] + GAP_X * 2), fy
        fy += wh(n)[1] + GAP_Y
    return cv


ROW_OF = {"character": ("character",), "location": ("location", "prop", "style"), "prop": ("location", "prop", "style"), "style": ("location", "prop", "style"),
          "scene": ("scene",), "storyboard": ("storyboard",), "video": ("video",)}


def _place_new(project, n, wh):
    """新しい札の場所（アシストに足させると前の札とかぶって隠れるのを避ける）：
    同じ段の右端の次（絵コンテ・動画はそのシーン札の下）に置き、ほかの札と重なるなら空くまで右へずらす"""
    placed = [m for m in canvas(project)["nodes"] if m is not n and m.get("x") is not None]
    if n["type"] in FREE:                                              # 札だけのもの：左の列の下へ
        col = [m for m in placed if m["type"] in FREE and (m["x"] or 0) < 0]
        x, y = -(SIZE[n["type"]][0] + GAP_X * 2), max([(m["y"] or 0) + wh(m)[1] + GAP_Y for m in col] or [0])
    else:
        same = [m for m in placed if m["type"] in ROW_OF.get(n["type"], (n["type"],))]
        scene = next((m for m in placed if m["type"] == "scene" and m.get("ref") == n.get("ref")), None) if n["type"] in ("storyboard", "video") else None
        if scene is not None:
            x = scene["x"]
            y = min(m["y"] for m in same) if same else scene["y"] + wh(scene)[1] + GAP_Y
        elif same:
            x = max(m["x"] + wh(m)[0] for m in same) + GAP_X
            y = min(m["y"] for m in same)
        else:                                                          # その段が初めて：今ある札のいちばん下の次の段
            x = 0
            y = max([(m["y"] or 0) + wh(m)[1] for m in placed if m["type"] not in FREE] or [-GAP_Y]) + GAP_Y
    n["x"], n["y"] = _clear_spot(placed, x, y, wh(n), wh)


def _clear_spot(placed, x, y, size, wh):
    """(x, y) に size の札を置くと重なるなら、重ならない所まで右へずらす（実寸で判定）"""
    w, h = size
    for _ in range(200):
        hit = next((m for m in placed if x < m["x"] + wh(m)[0] + GAP_X / 2 and m["x"] < x + w + GAP_X / 2
                    and y < m["y"] + wh(m)[1] + GAP_Y / 2 and m["y"] < y + h + GAP_Y / 2), None)
        if hit is None:
            return x, y
        x = hit["x"] + wh(hit)[0] + GAP_X
    return x, y


def _free_spot(project, x, y, w=300, h=200):
    """(x, y) に置くと他の札と重なるなら、空くまで右へずらす（続けて足した札が重ならないように）"""
    placed = [n for n in canvas(project)["nodes"] if n.get("x") is not None]
    return _clear_spot(placed, x, y, (w, h), _size_of(project))


def image_to_asset(project, nid, aid):
    """画像の札の今の版を、素材・外見の画像にする（代表になる）。例：凛と仮面の札をつないで作った画像 → 外見「凛（仮面）」"""
    from . import images as IM
    n = find_node(project, nid)
    if n["type"] != "image":
        raise ValueError("画像の札だけです")
    src = node_image_path(project, n)
    if not src:
        raise ValueError("この札にはまだ画像がありません")
    found = P.find_asset(project, aid)
    if not found:
        raise KeyError(f"素材 '{aid}' がありません")
    kind, _ = found
    dest = IM._next_path(IM._asset_dir(project, kind, aid), "", ext=Path(src).suffix.lower() or ".png")
    shutil.copyfile(src, dest)
    vs = (n.get("data") or {}).get("versions") or []
    sel = (n.get("data") or {}).get("selected")
    v = vs[sel] if isinstance(sel, int) and 0 <= sel < len(vs) else (vs[-1] if vs else {})
    P.add_image(project, kind, aid, dest, "canvas", prompt_en=v.get("prompt_sent") or "", note_ja=f"キャンバスの画像の札 {nid} から")
    refresh_film_refs(project)
    return aid


def image_engines():
    """画像を作る機械の選択肢（画面の生成の欄）"""
    from . import openai_image as OI
    return [{"key": OI.PREFIX + OI.model(), "ja": OI.model()}] if OI.image_ok() else []


def set_image_engine(project, engine):
    if engine not in {e["key"] for e in image_engines()}:
        raise ValueError("その画像の機械は使えません")
    project.setdefault("settings", {})["image_engine"] = engine


def set_sizes(project, sizes):
    """画面で測った札の実寸を覚える（新しい札を重ならずに置くため）。今ある札の分だけ・数値だけ"""
    cv = canvas(project)
    ids = {n["id"] for n in cv["nodes"]}
    cur = {k: v for k, v in (cv.get("sizes") or {}).items() if k in ids}
    for k, v in (sizes or {}).items():
        if k in ids and isinstance(v, (list, tuple)) and len(v) == 2:
            cur[k] = [max(40, min(4000, round(float(v[0])))), max(40, min(6000, round(float(v[1]))))]
    cv["sizes"] = cur


def find_node(project, nid):
    n = next((n for n in canvas(project)["nodes"] if n["id"] == nid), None)
    if n is None:
        raise KeyError(f"札 '{nid}' がありません")
    return n


CLIENT_DATA_KEYS = ("text", "prompt", "aspect", "direction", "count")   # 画面・コマンドから受け取ってよい中身（ファイルの場所は受け取らない）


def add_node(project, ntype, x=None, y=None, data=None, title=None, trusted=False):
    """札を足す。trusted＝Motto Studio 自身が作ったファイルの場所を持つ data（上げた・切り出した画像など）。画面からの data はキーを絞る"""
    if not trusted:
        data = {k: v for k, v in (data or {}).items() if k in CLIENT_DATA_KEYS}
    if ntype not in FREE:
        raise ValueError(f"この種類の札は足せません: {ntype}")
    if x is not None and y is not None:
        x, y = _free_spot(project, float(x), float(y), *SIZE.get(ntype, (300, 200)))
    n = {"id": _new_id(), "type": ntype, "x": x, "y": y, "title": (title or "")[:80], "data": data or {}, "created_at": P.now_iso()}
    if ntype == "image":
        n["data"].setdefault("versions", [])
        n["data"].setdefault("selected", None)
    canvas(project)["nodes"].append(n)
    if x is None:
        organize(project, only_new=True)
    return n


def move_nodes(project, moves):
    """[{id, x, y}] で場所を変える"""
    idx = {n["id"]: n for n in canvas(project)["nodes"]}
    for m in moves or []:
        n = idx.get(m.get("id"))
        if n is not None:
            n["x"], n["y"] = float(m["x"]), float(m["y"])


def update_node(project, nid, patch):
    n = find_node(project, nid)
    if "title" in patch:
        n["title"] = str(patch["title"] or "")[:80]
    if n["type"] in FREE and isinstance(patch.get("data"), dict):
        for k, v in patch["data"].items():
            if k in ("text", "prompt", "selected", "scene", "note", "aspect", "direction", "count"):
                n["data"][k] = v
    return n


def delete_node(project, nid):
    cv = canvas(project)
    n = find_node(project, nid)
    if n["type"] in BACKED and n["type"] != "storyboard":
        raise ValueError("素材・ビート・動画の札は消せません（Drama Studio の画面か、アシストで消します）")
    cv["nodes"] = [x for x in cv["nodes"] if x["id"] != nid]
    cv["edges"] = [e for e in cv["edges"] if nid not in (e.get("from"), e.get("to"))]
    tl = timeline(project)
    tl["clips"] = [c for c in tl["clips"] if c.get("node") != nid]


def restore_node(project, node, edges=()):
    """消した札を戻す（元に戻す。札だけのものに限る。同じ id・中身・線）"""
    if not isinstance(node, dict) or node.get("type") not in FREE or not node.get("id"):
        raise ValueError("戻せるのは、テキスト・画像・音・手描き・3D・参考動画の札だけです")
    cv = canvas(project)
    if any(n["id"] == node["id"] for n in cv["nodes"]):
        return
    d = node.get("data") or {}
    paths = [d.get("path")] + [v.get("path") for v in d.get("versions") or [] if isinstance(v, dict)]
    if any(p and not _inside(project, p) for p in paths):
        raise ValueError("作品の外のファイルを指す札は戻せません")
    cv["nodes"].append({k: node[k] for k in ("id", "type", "x", "y", "title", "data", "created_at") if k in node})
    ids = {n["id"] for n in cv["nodes"]}
    for e in edges or []:
        if e.get("from") in ids and e.get("to") in ids and not any(x["from"] == e["from"] and x["to"] == e["to"] for x in cv["edges"]):
            cv["edges"].append({"id": e.get("id") or "e" + uuid.uuid4().hex[:8], "from": e["from"], "to": e["to"]})


def duplicate_node(project, nid, dx=40, dy=40):
    """札の写し（札だけのもの。ファイルは同じものを指す）"""
    n = find_node(project, nid)
    if n["type"] not in FREE:
        raise ValueError("写せるのは、テキスト・画像・音・手描き・3D・参考動画の札だけです")
    c = json.loads(json.dumps(n))
    c.update(id=_new_id(), x=(n.get("x") or 0) + dx, y=(n.get("y") or 0) + dy, title=((n.get("title") or "") + " の写し")[:80], created_at=P.now_iso())
    canvas(project)["nodes"].append(c)
    return c


def add_edge(project, src, dst):
    cv = canvas(project)
    find_node(project, src), find_node(project, dst)
    if src == dst:
        raise ValueError("同じ札どうしはつなげません")
    if not any(e["from"] == src and e["to"] == dst for e in cv["edges"]):
        cv["edges"].append({"id": "e" + uuid.uuid4().hex[:8], "from": src, "to": dst})


def delete_edge(project, eid):
    cv = canvas(project)
    cv["edges"] = [e for e in cv["edges"] if e["id"] != eid]


# ----------------------------------------------------------------------
# ファイル
# ----------------------------------------------------------------------

def canvas_dir(project):
    d = P.paths(project)["assets"] / "canvas"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _rel(project, path):
    return str(Path(path).resolve().relative_to((P.PROJECTS_DIR / project["slug"]).resolve()))


def _inside(project, rel):
    """作品のフォルダの中のファイルだけ（外を指す場所は None）"""
    if not rel:
        return None
    root = (P.PROJECTS_DIR / project["slug"]).resolve()
    f = (root / str(rel)).resolve()
    return f if root in f.parents else None


def node_image_path(project, n):
    """参照に渡せる画像のファイル（無ければ None。作品のフォルダの外は返さない）"""
    f = _node_image_path(project, n)
    if f is None:
        return None
    root = (P.PROJECTS_DIR / project["slug"]).resolve()
    f = Path(f).resolve()
    return f if root in f.parents else None


def _node_image_path(project, n):
    root = P.PROJECTS_DIR / project["slug"]
    t, d = n["type"], n.get("data") or {}
    if t in ("character", "location", "prop"):
        found = P.find_asset(project, n["ref"])
        im = P.primary_image(found[1]) if found else None
        return root / im["path"] if im else None
    if t in ("image", "shot3d", "storyboard"):
        vs = d.get("versions") or []
        if not vs:
            return None
        sel = d.get("selected")
        v = vs[sel if isinstance(sel, int) and 0 <= sel < len(vs) else -1]
        return root / v["path"]
    if t == "whiteboard" and d.get("path"):
        return root / d["path"]
    if t == "style":
        s = (project.get("style") or {}).get("samples") or []
        return root / s[0] if s else None
    return None


def incoming(project, nid):
    cv = canvas(project)
    idx = {n["id"]: n for n in cv["nodes"]}
    return [idx[e["from"]] for e in cv["edges"] if e["to"] == nid and e["from"] in idx]


def save_upload(project, data, filename, ntype=None, x=None, y=None, made=None):
    """画像・動画・音をキャンバスに上げて札にする。made＝upload_file の結果"""
    made = made or upload_file(project, data, filename, ntype)
    t, dest, name = made["type"], made["dest"], made["name"]
    if t == "image":
        return add_node(project, "image", x, y, {"versions": [{"path": _rel(project, dest), "source": "upload", "at": P.now_iso()}], "selected": 0}, title=name, trusted=True)
    if t == "audio":
        return add_node(project, "audio", x, y, {"path": _rel(project, dest), "seconds": made.get("seconds", 0)}, title=name, trusted=True)
    return add_node(project, t, x, y, {"path": _rel(project, dest)}, title=name, trusted=True)


def upload_file(project, data, filename, ntype=None):
    """上げたファイルを書く（保存の鍵の外で呼ぶ）"""
    ext = Path(filename or "").suffix.lower()
    kinds = {".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image", ".mp4": "refvideo", ".mov": "refvideo", ".webm": "refvideo",
             ".wav": "audio", ".mp3": "audio", ".m4a": "audio", ".ogg": "audio", ".flac": "audio"}
    t = ntype or kinds.get(ext)
    if t is None:
        raise ValueError("画像（png・jpg・webp）・動画（mp4・mov・webm）・音（wav・mp3・m4a・ogg・flac）を選んでください")
    dest = canvas_dir(project) / f"up_{uuid.uuid4().hex[:8]}{ext}"
    dest.write_bytes(data)
    out = {"type": t, "dest": dest, "name": Path(filename).stem[:60]}
    if t == "audio":
        from . import ffmpeg_utils as FF
        try:
            out["seconds"] = round(FF.duration(dest), 2)
        except Exception:
            out["seconds"] = 0.0
    return out


STROKES_MAX = 400_000                                                    # 手描き・3D の配置のデータの上限（文字数。超えたら画だけ残す＝project.json を太らせない）


def save_drawing(project, nid, png_bytes, strokes=None):
    """手描き（Whiteboard）・3D の配置（3D Builder）の画を保存する"""
    n = find_node(project, nid)
    if strokes is not None and len(json.dumps(strokes)) > STROKES_MAX:
        strokes = None
    dest = canvas_dir(project) / f"{n['type']}_{nid}_{int(time.time())}.png"
    dest.write_bytes(png_bytes)
    if n["type"] == "whiteboard":
        n["data"]["path"] = _rel(project, dest)
        if strokes is not None:
            n["data"]["strokes"] = strokes
    elif n["type"] == "shot3d":
        n["data"].setdefault("versions", []).append({"path": _rel(project, dest), "at": P.now_iso()})
        n["data"]["selected"] = len(n["data"]["versions"]) - 1
        if strokes is not None:
            n["data"]["scene"] = strokes
    else:
        raise ValueError("手描きか 3D の札だけです")
    return n


# ----------------------------------------------------------------------
# 生成（自由な画像・絵コンテ）
# ----------------------------------------------------------------------

def gen_image_files(project, prompt, refs, aspect, count=1, report=lambda m: None):
    """画像を作って一時ファイルの一覧を返す（疑似は札の絵、ほかは画像の送り先）"""
    from . import generation as F
    from . import images as IM
    tmp = P.paths(project)["assets"] / "_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    size = (1920, 1080) if aspect == "16:9" else (1080, 1920) if aspect == "9:16" else (1440, 1440)
    if F.MODE == "mock":
        time.sleep(1.5)
        outs = []
        for i in range(count):
            d = tmp / f"{uuid.uuid4().hex}.png"
            IM._mock_card(d, "IMAGE", prompt[:80], color=(70, 60 + 30 * i, 120), size=size)
            outs.append(d)
        return outs, "mock"
    urls = [F.upload(r) for r in refs if r]
    endpoint, outs, rids = IM._generate_images(project, prompt, urls, count, report, aspect=aspect)
    from . import models as M
    F.log_cost(project, endpoint, M.image_price(project, edit=bool(urls), refs=len(urls)) * len(outs), "canvas_image",   # 費用を記録（予算・費用の表示に入る）
               images=len(outs), request_id=",".join(i for i in rids if i) or None)
    return outs, endpoint


def image_prompt(project, n, prompt, short=False):
    """自由な画像の送る文：画風＋本文（@id は説明に展開）＋参照の対応表＋決まり文句"""
    from . import prompts as PR
    refs = incoming(project, n["id"])
    legend = []
    for i, r in enumerate([r for r in refs if node_image_path(project, r)], 1):
        label = r.get("title") or ""
        if r["type"] in ("character", "location", "prop"):
            found = P.find_asset(project, r["ref"])
            label = (found[1].get("name_ja") or r["ref"]) if found else r["ref"]
        legend.append(f"reference image {i} = {label or r['type']}")
    style = (project.get("style") or {}).get("visual_en", "")
    body = PR.expand_mentions(project, prompt or "", seen=P.all_assets(project) if short else None)
    parts = [style.strip(), body.strip(), direction_text({"direction": (n.get("data") or {}).get("direction") or {}})]
    if legend:
        parts.append("Reference images: " + "; ".join(legend) + ". Keep faces, clothing and the look of places from the references; "
                     "a 3D layout or sketch reference sets only the positions, poses and camera angle.")
    parts.append("Single image, no text, no subtitles, no logos, no watermarks.")
    return "\n".join(p for p in parts if p)


def generate_image(slug, nid, prompt=None, count=1, op=None, report=lambda m: None):
    """自由な画像の札に版を足す（つないだ札が参照）。op＝relight・portrait は今の版を元に直す"""
    try:                                                            # 準備で失敗しても「作っています」のまま残さない（受け口が先に running にしている）
        return _generate_image(slug, nid, prompt, count, op, report)
    except Exception as e:
        msg = str(e)[:300]

        def failed(p):
            m = find_node(p, nid)
            if (m.get("data") or {}).get("status") == "running":
                m["data"].update(status="failed", error=msg)
        P.update_fresh(slug, failed)
        raise


def _generate_image(slug, nid, prompt, count, op, report):
    from . import images as IM
    pj = P.load(slug)
    n = find_node(pj, nid)
    if n["type"] != "image":
        raise ValueError("画像の札だけです")
    text = prompt if prompt is not None else (n["data"].get("prompt") or "")
    refs = [node_image_path(pj, r) for r in incoming(pj, nid)]
    base = node_image_path(pj, n) if op else None
    if op == "relight":
        full = f"Relight this image: {text or 'cinematic motivated lighting'}. Keep the people, composition and everything else exactly the same."
    elif op == "edit":
        if not (text or "").strip():
            raise ValueError("どう直すかを書いてください")
        full = f"Edit this image: {text}. Keep everything else exactly the same: the people, faces, clothing, composition and lighting."
    elif op == "portrait":
        full = ("Refine this portrait so it looks like a real photograph: natural skin texture with pores, natural eyes, natural hair strands, "
                "remove the plastic AI look. Keep the same person, expression, clothing, composition and lighting.")
    else:
        if not (text or "").strip():
            raise ValueError("画像の説明（プロンプト）を書いてください")
        full = image_prompt(pj, n, text)
        lim = IM.prompt_limit(pj)
        if lim and len(full) > lim:                                    # 送り先によって文字数の上限がある：人物・物を短い呼び名にし、それでも長ければ途中を切る
            full = IM.clip_prompt(image_prompt(pj, n, text, short=True), lim)
    aspect = n["data"].get("aspect") or P.aspect_of(pj)

    def mark(pj2, status, error=None):
        m = find_node(pj2, nid)
        m["data"]["status"] = status
        m["data"]["error"] = error
        if status == "running":
            m["data"]["started_at"] = time.time()
            m["data"]["expected"] = IM.expected_image_secs(pj2, count)     # 残り時間の目安
    t0 = time.time()
    P.update_fresh(slug, lambda p: mark(p, "running"))
    try:
        files, endpoint = gen_image_files(pj, full, ([base] if base else []) + refs, aspect, count=max(1, min(int(count or 1), 4)), report=report)
        rels = []
        for f in files:
            dest = canvas_dir(pj) / f"img_{nid}_{uuid.uuid4().hex[:6]}.png"
            shutil.move(str(f), dest)
            rels.append(_rel(pj, dest))

        def done(p):
            m = find_node(p, nid)
            if prompt is not None and not op:
                m["data"]["prompt"] = prompt
            for r in rels:
                m["data"].setdefault("versions", []).append({"path": r, "prompt_sent": full, "model": endpoint, "op": op, "at": P.now_iso(),
                                                             "gen_seconds": int((time.time() - t0) / max(1, len(rels)))})   # 実測（次回の予想に使う）
            m["data"]["selected"] = len(m["data"]["versions"]) - 1
            m["data"]["status"] = "done"
            m["data"]["error"] = None
            refresh_film_refs(p)
        P.update_fresh(slug, done)
        return rels
    except Exception as e:
        msg = str(e)[:300]
        P.update_fresh(slug, lambda p: mark(p, "failed", msg))
        raise


def storyboard_prompt(project, cut, short=False):
    """複数コマの絵コンテ 1 枚（カットの数だけコマ）。short＝人物・物を短い呼び名で（見た目は参照画像が伝える。文字数の上限のある画像の機械用）"""
    from . import prompts as PR
    import re
    body = PR.expand_mentions(project, cut.get("prompt_en") or cut.get("action_en") or cut.get("action_ja") or "", seen=P.all_assets(project) if short else None)
    shots = re.findall(r"\[(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)s[^\]]*\]", cut.get("prompt_en") or "")
    k = max(1, min(len(shots) or 1, 9))
    return (f"A film storyboard sheet with {k} panels arranged in a clean grid, each panel one shot of the same scene in order, "
            f"{P.aspect_of(project)} panels, consistent characters and set across panels, photographic previz look. "
            + (project.get("style") or {}).get("visual_en", "") + "\nThe scene, shot by shot: " + body
            + "\nNo text, no captions, no numbers, no speech bubbles in the panels.")


def make_storyboard(slug, cut_id, report=lambda m: None):
    from . import images as IM
    t0 = time.time()
    pj = P.load(slug)
    c = cut_by_id(pj, cut_id)
    refs = []
    for name in [c.get("location")] + list(c.get("characters") or []):
        found = P.find_asset(pj, str(name or "")) if name else None
        im = P.primary_image(found[1]) if found else None
        if im:
            refs.append(P.PROJECTS_DIR / slug / im["path"])

    def ensure(p):
        cv = canvas(p)
        n = next((n for n in cv["nodes"] if n["type"] == "storyboard" and n.get("ref") == cut_id), None)
        if n is None:
            n = {"id": _new_id(), "type": "storyboard", "ref": cut_id, "x": None, "y": None, "data": {"versions": [], "selected": None}}
            cv["nodes"].append(n)
            organize(p, only_new=True)
        n["data"]["status"] = "running"
        n["data"]["started_at"] = time.time()
        n["data"]["expected"] = IM.expected_image_secs(p)                 # 残り時間の目安
        return n
    pj2 = P.update_fresh(slug, ensure)
    nid = next(n["id"] for n in canvas(pj2)["nodes"] if n["type"] == "storyboard" and n.get("ref") == cut_id)
    prompt, lim = storyboard_prompt(pj, c), IM.prompt_limit(pj)
    if lim and len(prompt) > lim:                                      # 送り先によって文字数の上限がある：人物・物を短い呼び名にし、それでも長ければ途中を切る
        prompt = IM.clip_prompt(storyboard_prompt(pj, c, short=True), lim)
    try:
        files, endpoint = gen_image_files(pj, prompt, refs[:6], "16:9", report=report)
        rels = []
        for f in files:
            dest = canvas_dir(pj) / f"sb_{cut_id}_{uuid.uuid4().hex[:6]}.png"
            shutil.move(str(f), dest)
            rels.append(_rel(pj, dest))

        def done(p):
            m = find_node(p, nid)
            for r in rels:
                m["data"]["versions"].append({"path": r, "prompt_sent": prompt, "model": endpoint, "at": P.now_iso(), "gen_seconds": int(time.time() - t0)})
            m["data"]["selected"] = len(m["data"]["versions"]) - 1
            m["data"]["status"] = "done"
            m["data"]["error"] = None
        P.update_fresh(slug, done)
        return rels
    except Exception as e:
        msg = str(e)[:300]

        def fail(p):
            m = find_node(p, nid)
            m["data"]["status"] = "failed"
            m["data"]["error"] = msg
        P.update_fresh(slug, fail)
        raise


# ----------------------------------------------------------------------
# 動画の札の道具（Capture・Split Audio & Video）・色の抽出
# ----------------------------------------------------------------------

def _version_file(project, cut_id, ver=None):
    c = cut_by_id(project, cut_id)
    vs = c["video"]["versions"]
    if not vs:
        raise ValueError("このビートにはまだ動画がありません")
    k = c["video"]["selected"] if ver is None else int(ver)
    k = min(max(0, k if k is not None else len(vs) - 1), len(vs) - 1)
    return c, k, P.PROJECTS_DIR / project["slug"] / vs[k]["path"]


def capture_file(project, cut_id, t, ver=None):
    """コマの画像を作る（時間がかかるので、保存の鍵の外で呼ぶ）"""
    from . import ffmpeg_utils as FF
    c, k, src = _version_file(project, cut_id, ver)
    dest = canvas_dir(project) / f"frame_{cut_id}_v{k + 1}_{int(float(t) * 1000):06d}.png"
    FF.frame_at(src, float(t), dest)
    return {"k": k, "dest": dest}


def capture(project, cut_id, t, ver=None, made=None):
    """動画の t 秒のコマを画像の札にする（Capture）。made＝capture_file の結果"""
    made = made or capture_file(project, cut_id, t, ver)
    c, k, dest = cut_by_id(project, cut_id), made["k"], made["dest"]
    vnode = next((n for n in canvas(project)["nodes"] if n["type"] == "video" and n.get("ref") == cut_id), None)
    x = (vnode or {}).get("x")
    y = ((vnode or {}).get("y") or 0) + SIZE["video"][1] + GAP_Y if vnode else None
    n = add_node(project, "image", x, y, {"versions": [{"path": _rel(project, dest), "source": "capture", "at": P.now_iso()}], "selected": 0},
                 title=f"ビート {c['n']} v{k + 1} {float(t):.1f}s", trusted=True)
    if vnode:
        add_edge(project, vnode["id"], n["id"])
    return n


def split_audio_file(project, cut_id, ver=None):
    """動画の音を取り出す（保存の鍵の外で呼ぶ）"""
    from . import ffmpeg_utils as FF
    c, k, src = _version_file(project, cut_id, ver)
    if not FF.has_audio(src):
        raise ValueError("この動画には音がありません")
    dest = canvas_dir(project) / f"audio_{cut_id}_v{k + 1}.m4a"
    FF.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vn", "-c:a", "aac", "-b:a", "192k", str(dest)])
    return {"k": k, "dest": dest, "seconds": round(FF.duration(dest), 2)}


def split_audio(project, cut_id, ver=None, made=None):
    """動画の音を音の札にする（Split Audio & Video。声の見本にできる）"""
    made = made or split_audio_file(project, cut_id, ver)
    c, k, dest = cut_by_id(project, cut_id), made["k"], made["dest"]
    vnode = next((n for n in canvas(project)["nodes"] if n["type"] == "video" and n.get("ref") == cut_id), None)
    n = add_node(project, "audio", ((vnode or {}).get("x") or 0) + SIZE["video"][0] + GAP_X if vnode else None,
                 (vnode or {}).get("y"), {"path": _rel(project, dest), "seconds": made["seconds"]},
                 title=f"ビート {c['n']} v{k + 1} の音", trusted=True)
    if vnode:
        add_edge(project, vnode["id"], n["id"])
    return n


def audio_to_voice(project, nid, aid, start=0.0, seconds=None, made=None):
    """音の札を人物の声の見本にする（2〜30 秒に切る）。made＝voice_file の結果（無ければここで作る）"""
    made = made or voice_file(project, nid, aid, start, seconds)
    return P.set_voice(project, made["pid"], made["rel"], made["name"], made["length"])


def voice_file(project, nid, aid, start=0.0, seconds=None):
    """声の見本のファイルを作る（保存の鍵の外で呼ぶ）"""
    from . import ffmpeg_utils as FF
    n = find_node(project, nid)
    if n["type"] != "audio":
        raise ValueError("音の札だけです")
    pid = str(aid).lstrip("@").split(":")[0]
    found = P.find_asset(project, pid)
    if not found or found[0] != "characters":
        raise KeyError(f"人物 '{pid}' がありません")
    src = _inside(project, (n.get("data") or {}).get("path"))
    if src is None or not src.exists():
        raise ValueError("音のファイルがありません")
    total = FF.duration(src)
    a = max(0.0, float(start or 0))
    length = min(30.0, float(seconds) if seconds else total - a)
    if length < 2:
        raise ValueError("声の見本は 2 秒以上にしてください")
    dest = P.paths(project)["assets"] / "characters" / found[1]["id"] / f"voice_{time.strftime('%Y%m%d_%H%M%S')}.m4a"
    dest.parent.mkdir(parents=True, exist_ok=True)
    FF.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{a:.2f}", "-t", f"{length:.2f}", "-i", str(src), "-vn", "-c:a", "aac", "-b:a", "192k", str(dest)])
    return {"pid": found[1]["id"], "rel": _rel(project, dest), "name": n.get("title") or dest.name, "length": length}


def palette(project, nid, k=5):
    """画像から色を k 個取る（Color Palette Extraction）。#RRGGBB の一覧"""
    from PIL import Image
    n = find_node(project, nid)
    f = node_image_path(project, n)
    if not f or not Path(f).exists():
        raise ValueError("画像がありません")
    with Image.open(f) as im:
        q = im.convert("RGB").resize((160, 160)).quantize(colors=k, method=Image.Quantize.MEDIANCUT)
        pal = q.getpalette()[:k * 3]
        counts = sorted(q.getcolors(), reverse=True)
    cols = []
    for cnt, idx in counts:
        r, g, b = pal[idx * 3: idx * 3 + 3]
        cols.append(f"#{r:02x}{g:02x}{b:02x}")
    n.setdefault("data", {})["palette"] = cols
    return cols


def apply_palette(project, cols):
    """色をスタイルに使う（送る文の画風に足す）"""
    st = project.setdefault("style", {})
    st["palette"] = list(cols)[:8]
    base = st.get("visual_en", "")
    import re
    base = re.sub(r"\s*Color palette: [^.]*\.", "", base).strip()
    st["visual_en"] = (base + " Color palette: " + ", ".join(st["palette"]) + ".").strip()


def set_style_samples(project, nids):
    """スタイル札の見本（4 枚まで）"""
    out, ok = [], []
    ids = {n["id"] for n in canvas(project)["nodes"]}
    for nid in [x for x in (nids or []) if x in ids][-4:]:              # 消した札は飛ばす
        f = node_image_path(project, find_node(project, nid))
        if f:
            out.append(_rel(project, f))
            ok.append(nid)
    project.setdefault("style", {})["samples"] = out
    project["style"]["samples_nodes"] = ok


# ----------------------------------------------------------------------
# Timeline（Film Studio だけ）
# ----------------------------------------------------------------------

TRACKS = ("v1", "v2", "a1")                    # 映像 1（主のトラック。磁石で隙間なく並ぶ）・映像 2（上に重ねる）・音
IMAGE_SECONDS = 3.0                              # 画像を Timeline に置いたときの長さの初め
ASPECTS = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080)}


def timeline(project):
    """Timeline。古い形（video・audio の並び）は clips に移す"""
    cv = canvas(project)
    tl = cv.setdefault("timeline", {})
    if "clips" not in tl:
        clips, t = [], 0.0
        for v in tl.pop("video", None) or []:
            c = {"id": v.get("id") or "t" + uuid.uuid4().hex[:6], "track": "v1", "cut": v.get("cut"), "ver": v.get("ver"),
                 "in": float(v.get("in") or 0), "out": v.get("out"), "start": t}
            clips.append(c)
            t += max(0.1, (float(v["out"]) if v.get("out") is not None else _src_len(project, c)) - c["in"])
        for a in tl.pop("audio", None) or []:
            clips.append({"id": a.get("id") or "a" + uuid.uuid4().hex[:6], "track": "a1", "node": a.get("node"), "in": 0.0, "out": None,
                          "start": float(a.get("start") or 0), "gain": float(a.get("gain") or 1.0)})
        tl["clips"] = clips
    tl.setdefault("tracks", {k: {} for k in TRACKS})
    tl.setdefault("magnet", True)
    tl.setdefault("aspect", P.aspect_of(project))
    return tl


def clip_source(project, clip):
    """(ファイル, 種類 video|image|audio, 元の長さ) 。無ければ (None, None, 0)"""
    if clip.get("cut"):
        try:
            c = cut_by_id(project, clip["cut"])
        except KeyError:
            return None, None, 0.0
        vs = c["video"]["versions"]
        if not vs:
            return None, None, 0.0
        k = clip.get("ver")
        k = c["video"]["selected"] if k is None else k
        v = vs[min(max(0, k if k is not None else len(vs) - 1), len(vs) - 1)]
        f = _inside(project, v.get("path"))
        return f, "video", float(v.get("duration") or c.get("seconds") or 5)
    try:
        n = find_node(project, clip.get("node"))
    except KeyError:
        return None, None, 0.0
    d = n.get("data") or {}
    if n["type"] == "audio":
        return _inside(project, d.get("path")), "audio", float(d.get("seconds") or 0) or 5.0
    if n["type"] == "refvideo":
        f = _inside(project, d.get("path"))
        dur = 0.0
        if f is not None:
            try:
                from . import ffmpeg_utils as FF
                dur = FF.duration(f)
            except Exception:
                dur = 5.0
        return f, "video", dur or 5.0
    f = node_image_path(project, n)
    return f, ("image" if f is not None else None), 3600.0


def _src_len(project, clip):
    return clip_source(project, clip)[2]


def clip_len(project, clip):
    """Timeline の上の長さ（切り取ったあと）"""
    f, kind, full = clip_source(project, clip)
    a = float(clip.get("in") or 0)
    b = clip.get("out")
    if kind == "image":
        return max(0.2, float(b if b is not None else a + IMAGE_SECONDS) - a)
    b = full if b is None else min(float(b), full)
    return max(0.1, b - a)


def _pack(project, tl):
    """磁石：主のトラックの札を、始まりの順に隙間なく並べ直す"""
    main = sorted([c for c in tl["clips"] if c["track"] == "v1"], key=lambda c: float(c.get("start") or 0))
    t = 0.0
    for c in main:
        c["start"] = round(t, 3)
        t += clip_len(project, c)


def track_end(project, tl, track):
    return max([float(c.get("start") or 0) + clip_len(project, c) for c in tl["clips"] if c["track"] == track] or [0.0])


def _clean_clip(project, c, old=None):
    o = dict(old or {})
    o.update({k: c[k] for k in ("track", "cut", "ver", "node", "in", "out", "start", "muted", "gain") if k in c})
    if o.get("track") not in TRACKS:
        raise ValueError("トラックは v1・v2・a1 のどれかです")
    o["id"] = o.get("id") or c.get("id") or "c" + uuid.uuid4().hex[:6]
    o["in"] = round(max(0.0, float(o.get("in") or 0)), 3)
    o["out"] = None if o.get("out") in (None, "") else round(max(o["in"] + 0.1, float(o["out"])), 3)
    o["start"] = round(max(0.0, float(o.get("start") or 0)), 3)
    o["muted"] = bool(o.get("muted"))
    o["gain"] = min(4.0, max(0.0, float(o.get("gain") if o.get("gain") is not None else 1.0)))
    f, kind, _ = clip_source(project, o)
    if f is None:
        raise ValueError("この札には Timeline に置けるファイルがありません")
    if (o["track"] == "a1") != (kind == "audio"):
        raise ValueError("音は音のトラックへ、動画・画像は映像のトラックへ置いてください")
    return o


def timeline_set(project, clips=None, tracks=None, magnet=None, aspect=None):
    """画面の Timeline の編集をまとめて保存する（並べ替え・切り取り・移動・分割・消す）"""
    tl = timeline(project)
    if clips is not None:
        old = {c["id"]: c for c in tl["clips"]}
        out = []
        for c in clips[:500]:
            try:
                out.append(_clean_clip(project, c, old.get(c.get("id"))))
            except ValueError:
                continue
        tl["clips"] = out
    if isinstance(tracks, dict):
        for k in TRACKS:
            t = tracks.get(k) or {}
            tl["tracks"][k] = {x: bool(t.get(x)) for x in ("hidden", "muted", "solo") if t.get(x)}
    if magnet is not None:
        tl["magnet"] = bool(magnet)
    if aspect in ASPECTS:
        tl["aspect"] = aspect
    if tl.get("magnet"):
        _pack(project, tl)
    else:
        _no_overlap(project, tl)
    return tl


def _no_overlap(project, tl):
    """磁石を切っているとき：主のトラックは重ならないよう、後ろの札を前の札の終わりまで押す（隙間は残す）"""
    t = 0.0
    for c in sorted([c for c in tl["clips"] if c["track"] == "v1"], key=lambda c: float(c.get("start") or 0)):
        if float(c["start"]) < t:
            c["start"] = round(t, 3)
        t = float(c["start"]) + clip_len(project, c)


def timeline_add(project, cut_id=None, node=None, track=None, start=None):
    """札を Timeline に置く（キャンバスからドラッグ・「Timeline に足す」）。start が無ければトラックの最後に"""
    tl = timeline(project)
    if cut_id:
        cut_by_id(project, cut_id)
        src = {"cut": cut_id, "ver": None}
    elif node:
        n = find_node(project, node)
        if n["type"] == "video" and n.get("ref"):
            src = {"cut": n["ref"], "ver": None}
        else:
            src = {"node": node}
    else:
        raise ValueError("置く札がありません")
    f, kind, _ = clip_source(project, src)
    if f is None:
        raise ValueError("この札には Timeline に置けるファイル（動画・画像・音）がまだありません")
    trk = "a1" if kind == "audio" else (track if track in ("v1", "v2") else "v1")
    c = _clean_clip(project, {"track": trk, **src, "in": 0, "out": (IMAGE_SECONDS if kind == "image" else None),
                              "start": float(start) if start is not None else track_end(project, tl, trk)})
    if trk == "v1" and tl.get("magnet") and start is not None:     # 磁石：落とした所の前後の札の間に入れる
        c["start"] = float(start) - 0.001
    tl["clips"].append(c)
    if tl.get("magnet"):
        _pack(project, tl)
    else:
        _no_overlap(project, tl)
    return c


def timeline_items(project):
    """書き出しの材料（並び順）"""
    tl = timeline(project)
    return [c for c in sorted(tl["clips"], key=lambda c: float(c.get("start") or 0)) if clip_source(project, c)[0] is not None]


def export_expected(project):
    """Timeline の書き出しの予想秒数：書き出した長さあたりの実測（直近 5 回の中央値）× 今の長さ。無ければ長さの 0.6 倍＋10 秒"""
    tl = timeline(project)
    total = max([c["start"] + clip_len(project, c) for c in timeline_items(project)] or [0])
    rs = sorted(e["took"] / e["seconds"] for e in (tl.get("exports") or [])[:5] if e.get("took") and e.get("seconds"))
    ratio = rs[len(rs) // 2] if rs else 0.6
    return int(10 + ratio * total)


def timeline_export(slug, report=lambda m: None):
    """Timeline を 1 本の mp4 に。主のトラック（映像 1）は 1 本ずつ大きさ・コマ数・音をそろえてつなぎ（隙間は黒）、
    映像 2 は上に重ね（その時間だけ差し替え）、音のトラックと映像 2 の音を重ねる。隠したトラック・消音は書き出しにも効く"""
    import tempfile
    from . import ffmpeg_utils as FF
    t_start = time.time()
    pj = P.load(slug)
    tl = timeline(pj)
    clips = timeline_items(pj)
    tr = tl.get("tracks") or {}
    hid = lambda k: bool((tr.get(k) or {}).get("hidden"))
    mut = lambda k: bool((tr.get(k) or {}).get("muted"))
    main = [c for c in clips if c["track"] == "v1"]
    over = [c for c in clips if c["track"] == "v2" and not hid("v2")]
    auds = [c for c in clips if c["track"] == "a1" and not mut("a1") and not c.get("muted")]
    if not main and not over:
        raise ValueError("Timeline に動画がありません")
    W, H = ASPECTS.get(tl.get("aspect"), ASPECTS["16:9"])
    total = max([float(c["start"]) + clip_len(pj, c) for c in main + over] or [0])
    out = P.PROJECTS_DIR / slug / "exports" / f"film_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    vf = f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,fps=24,format=yuv420p,setsar=1"
    enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "192k"]

    def segment(dst, c=None, dur=None, black=False, silent=False):
        """1 本ぶんを同じ形にそろえる（c が無ければ黒）"""
        if c is None or black:
            d = dur if dur is not None else clip_len(pj, c)
            FF.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=black:s={W}x{H}:r=24:d={d:.3f}",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{d:.3f}", "-vf", "format=yuv420p,setsar=1", *enc, str(dst)])
            return
        f, kind, _ = clip_source(pj, c)
        d = clip_len(pj, c)
        a = float(c.get("in") or 0)
        if kind == "image":
            src = ["-loop", "1", "-t", f"{d:.3f}", "-i", str(f)]
        else:
            src = ["-ss", f"{a:.3f}", "-t", f"{d:.3f}", "-i", str(f)]
        quiet = silent or c.get("muted") or kind == "image" or not FF.has_audio(f)
        if quiet:
            FF.run(["ffmpeg", "-y", "-loglevel", "error", *src, "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-map", "0:v", "-map", "1:a",
                    "-t", f"{d:.3f}", "-vf", vf, *enc, str(dst)])
        else:
            FF.run(["ffmpeg", "-y", "-loglevel", "error", *src, "-t", f"{d:.3f}", "-vf", vf, *enc, str(dst)])

    with tempfile.TemporaryDirectory(dir=out.parent) as td:
        td = Path(td)
        parts, t = [], 0.0
        seq = sorted(main, key=lambda c: float(c["start"]))
        for i, c in enumerate(seq):                                       # 主のトラック（隙間は黒、隠したら黒、消音なら無音）
            report(f"そろえています（{i + 1}/{len(seq)}）")
            gap = float(c["start"]) - t
            if gap > 0.04:
                g = td / f"g{i:03d}.mp4"
                segment(g, None, dur=gap)
                parts.append(g)
            dst = td / f"p{i:03d}.mp4"
            segment(dst, c, black=hid("v1"), dur=clip_len(pj, c), silent=mut("v1"))
            parts.append(dst)
            t = float(c["start"]) + clip_len(pj, c)
        if total - t > 0.04:                                              # 映像 2 が最後より長いとき
            g = td / "gtail.mp4"
            segment(g, None, dur=total - t)
            parts.append(g)
        lst = td / "list.txt"
        lst.write_text("".join("file '" + str(p).replace("'", "'\\''") + "'\n" for p in parts), encoding="utf-8")
        base = td / "base.mp4"
        report("つないでいます")
        FF.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(base)])
        final = base
        if over or auds:
            report("重ねています")
            inputs, filt, vlast, alist = ["-i", str(base)], [], "[0:v]", ["[0:a]"]
            k = 1
            for c in sorted(over, key=lambda c: float(c["start"])):
                seg = td / f"o{k:03d}.mp4"
                segment(seg, c, silent=mut("v2"))
                inputs += ["-i", str(seg)]
                st, en = float(c["start"]), float(c["start"]) + clip_len(pj, c)
                filt.append(f"[{k}:v]setpts=PTS-STARTPTS+{st:.3f}/TB[ov{k}]")
                filt.append(f"{vlast}[ov{k}]overlay=enable='between(t,{st:.3f},{en:.3f})':eof_action=pass[vv{k}]")
                vlast = f"[vv{k}]"
                ms = int(st * 1000)
                filt.append(f"[{k}:a]adelay={ms}|{ms}[oa{k}]")
                alist.append(f"[oa{k}]")
                k += 1
            for c in auds:
                f, _, _ = clip_source(pj, c)
                d, a = clip_len(pj, c), float(c.get("in") or 0)
                inputs += ["-ss", f"{a:.3f}", "-t", f"{d:.3f}", "-i", str(f)]
                ms = int(float(c["start"]) * 1000)
                filt.append(f"[{k}:a]aresample=48000,aformat=channel_layouts=stereo,volume={float(c.get('gain') or 1):.2f},adelay={ms}|{ms}[aa{k}]")
                alist.append(f"[aa{k}]")
                k += 1
            filt.append(f"{''.join(alist)}amix=inputs={len(alist)}:duration=first:normalize=0[aout]")
            mixed = td / "mixed.mp4"
            FF.run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", ";".join(filt), "-map", vlast if over else "0:v", "-map", "[aout]",
                    *(["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"] if over else ["-c:v", "copy"]), "-c:a", "aac", "-b:a", "192k", str(mixed)])
            final = mixed
        FF.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(final), "-c", "copy", "-movflags", "+faststart", str(out)])

    def rec(p):
        t2 = timeline(p)
        t2["exports"] = ([{"path": _rel(p, out), "at": P.now_iso(), "seconds": round(total, 2), "aspect": tl.get("aspect"), "took": int(time.time() - t_start)}] + list(t2.get("exports") or []))[:10]
    P.update_fresh(slug, rec)
    return out


def summary_json(project):
    """アシスト・コマンド用の短い一覧"""
    cv = canvas(project)
    return json.dumps({"nodes": [{k: n.get(k) for k in ("id", "type", "ref", "title")} for n in cv["nodes"]],
                       "edges": cv["edges"], "timeline": cv["timeline"]}, ensure_ascii=False)
