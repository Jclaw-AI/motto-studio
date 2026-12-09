"""組み直した形（drafts/scenes_<話>.md）→ 場面とセリフの一覧（脚本の代わりに小説から組む。ナレーションも使える）。
Shot の脚本段階：選んだ大筋を本当の小説（drafts/novel_<話>.md。背景・気持ち・理由も地の文で書く）にし、
小説で観客に伝えたいことを全部セリフと画に置き換えた形（drafts/scenes_<話>.md）に組み直し、別の AI が抜けを点検（novel-check）してから、
このプログラムが一字も変えずに episodes[].scenes にする。

組み直した形の書式（脚本共通カードと同じ）：
  ## 場所の名前｜時間帯｜この場面の狙い      ← 場所は舞台の name_ja、時間帯は INT DAY など（時間が飛ぶときは「INT NIGHT - 三日後」）
  意味：芳江が健司の嘘に初めて気づく            ← この場面で観客が受け取ること（1 文）
  重さ：見せ場｜40 秒                         ← 見せ場／運び／つなぎ と秒の目安（組む前に全場面ぶん書き並べる）
  登場：芳江・健司                            ← この場面に映る人物の name_ja（・か、で区切る）
  小道具：梅の瓶・譲渡の書類                  ← 使う小道具の name_ja（無ければ行ごと省く）
  入り：寄る                                  ← この場面に入る遷移（寄る＝決めの場面・光る＝衝撃の場面。無ければ行ごと省く）
  紹介：黒瀬隼人｜黒瀬不動産グループ 副社長   ← 主な人物が初めて映る所。次の地の文がその人だけが映る紹介のカットになり、書き出しで名前とひと言を重ねる
  地の文（1 段落が 1 つのト書きになる。映ること・聞こえることだけ）
  名前「セリフ」                              ← 1 行に 1 つ。名前は人物の name_ja
  名前（電話）「セリフ」                      ← 電話・録音・放送などの声。その人の声で鳴り、その場で話していないので誰も口を動かさない
  名前（心の声）「思う言葉」                  ← 口に出さない考え。本人は映ったまま口を閉じ、本人の声で鳴る
  ナレーション「語り」                        ← 画面の外の語り。誰も口を動かさない（どこで使うかはカードで決める）
"""
import hashlib
import re

from . import project as P
from . import transitions as TR

HEAD_RE = re.compile(r"^#{2,3}\s*(.+?)\s*$")
CAST_RE = re.compile(r"^(?:登場|登場人物)\s*[:：]\s*(.*)$")
PROP_RE = re.compile(r"^小道具\s*[:：]\s*(.*)$")
ENTER_RE = re.compile(r"^入り\s*[:：]\s*(.*)$")
MEANING_RE = re.compile(r"^意味\s*[:：]\s*(.+)$")                         # 場面の意味
WEIGHT_RE = re.compile(r"^重さ\s*[:：]\s*(\S+?)\s*(?:[｜|]\s*(?:約\s*)?(\d+)\s*秒)?\s*$")   # 重さ：見せ場｜40 秒
WEIGHTS = ("見せ場", "運び", "つなぎ")
INTRO_RE = re.compile(r"^紹介\s*[:：]\s*([^｜|]+?)\s*[｜|]\s*(.+)$")   # 紹介：名前｜ひと言
LINE_RE = re.compile(r"^([^「」\s（(]{1,20})(?:[（(]([^）)]{1,8})[）)])?「(.+)」$")
SEP_RE = re.compile(r"[・、,，/／]\s*")


def novel_sig(text):
    """小説の指紋（抜き出した場面が、どの版の小説から作られたかを見分ける）"""
    return hashlib.sha1((text or "").strip().encode("utf-8")).hexdigest()[:16]


def _names(s):
    return [x.strip() for x in SEP_RE.split(s or "") if x.strip()]


def split(project, text, ep_n=None):
    """小説の本文 → (scenes, errors)。errors が空のときだけ scenes を使う。ep_n＝話の番号"""
    by_name = {kind: {(a.get("name_ja") or "").strip(): a["id"] for a in (project.get("assets") or {}).get(kind) or [] if a.get("name_ja")}
               for kind in ("characters", "locations", "props")}
    scenes, errors, cur = [], [], None
    intro = None                                                          # 紹介の行の中身 [行番号, {char, text}]。次の地の文に付ける
    def no_action(no):
        if intro:
            errors.append(f"{intro[0]} 行目：紹介の行の次は、その人だけが映る地の文にしてください（{no} 行目が地の文ではありません）")
    for no, raw in enumerate((text or "").splitlines(), 1):
        ln = raw.strip()
        if not ln or ln.startswith("# ") or ln == "---":                    # 空行・題名の見出し・区切り線
            continue
        m = HEAD_RE.match(ln)
        if m:
            no_action(no); intro = None
            parts = [x.strip() for x in re.split(r"[｜|]", m.group(1))]
            loc = parts[0] if parts else ""
            cur = {"id": f"s{len(scenes) + 1}", "location": loc, "location_id": by_name["locations"].get(loc, ""),
                   "setting": parts[1] if len(parts) > 1 else "", "title": parts[2] if len(parts) > 2 else "",
                   "cast": [], "cast_ids": [], "prop_ids": [], "story": "", "lines": []}
            if not cur["location_id"]:
                errors.append(f"{no} 行目：場所「{loc}」が舞台（assets.locations の name_ja）にありません")
            if not cur["setting"]:
                errors.append(f"{no} 行目：場面の見出しに時間帯がありません（## 場所｜INT DAY｜狙い）")
            scenes.append(cur)
            continue
        if cur is None:
            errors.append(f"{no} 行目：最初の場面の見出し（## 場所｜時間帯｜狙い）より前に本文があります")
            continue
        m = CAST_RE.match(ln)
        if m:
            for n in _names(m.group(1)):
                cid = by_name["characters"].get(n)
                if not cid:
                    errors.append(f"{no} 行目：登場の「{n}」が人物（assets.characters の name_ja）にありません")
                elif cid not in cur["cast_ids"]:
                    cur["cast"].append(n); cur["cast_ids"].append(cid)
            continue
        m = PROP_RE.match(ln)
        if m:
            for n in _names(m.group(1)):
                pid = by_name["props"].get(n)
                if not pid:
                    errors.append(f"{no} 行目：小道具の「{n}」が小道具（assets.props の name_ja）にありません")
                elif pid not in cur["prop_ids"]:
                    cur["prop_ids"].append(pid)
            continue
        m = MEANING_RE.match(ln)
        if m:
            cur["meaning"] = m.group(1).strip()                           # 場面の意味（書き出しには使わない。組む段の設計）
            continue
        m = WEIGHT_RE.match(ln)
        if m:
            if m.group(1) in WEIGHTS:
                cur["weight"] = m.group(1)
                if m.group(2):
                    cur["target_sec"] = int(m.group(2))                   # 秒の目安
            else:
                errors.append(f"{no} 行目：重さは「" + "」か「".join(WEIGHTS) + f"」だけです（「{m.group(1)}」）")
            continue
        m = ENTER_RE.match(ln)
        if m:
            v = m.group(1).strip()
            if v in TR.ENTER:
                cur["enter"] = v                                          # 場面の境目の遷移（transitions.plan）
            else:
                errors.append(f"{no} 行目：入りは「" + "」か「".join(TR.ENTER) + f"」だけです（「{v}」）")
            continue
        m = INTRO_RE.match(ln)
        if m:
            no_action(no)
            who, say = m.group(1).strip(), m.group(2).strip()
            cid = by_name["characters"].get(who)
            if not cid:
                errors.append(f"{no} 行目：紹介の「{who}」が人物（assets.characters の name_ja）にありません")
                intro = None
            elif cid not in cur["cast_ids"]:
                errors.append(f"{no} 行目：紹介の「{who}」が、この場面の「登場：」にいません")
                intro = None
            else:
                intro = [no, {"char": cid.split(":")[0], "text": say}]
            continue
        if LINE_RE.match(ln):
            no_action(no); intro = None
        m = LINE_RE.match(ln)
        if m and m.group(1) in (P.NARRATOR, "語り", "ナレーター"):
            cur["lines"].append({"kind": "line", "char": P.NARRATOR, "text": m.group(3).strip()})   # 画面の外の語り（映っている人は口を動かさない）。場面の制限は無い
            continue
        if m and m.group(1) not in by_name["characters"]:
            errors.append(f"{no} 行目：話す人「{m.group(1)}」が人物（assets.characters の name_ja）にありません")
            continue
        if m:
            who, via = m.group(1), (m.group(2) or "").strip()
            line = {"kind": "line", "char": who, "text": m.group(3).strip()}
            if via:
                line["via"] = via                                         # 電話・録音など：本人は映らないので「登場：」にいなくてよい（心の声は本人が映るので下で確かめる）
            if (not via or via == P.VIA_INNER) and by_name["characters"][who] not in cur["cast_ids"]:
                errors.append(f"{no} 行目：「{who}」が話していますが、この場面の「登場：」にいません（電話・録音の声なら「{who}（電話）「…」」）")
            cur["lines"].append(line)
            continue
        head = re.match(r"^([^「」\s]{1,20})「", ln)
        if head and head.group(1) in by_name["characters"]:
            errors.append(f"{no} 行目：セリフの行は「名前「セリフ」」だけにしてください（」のあとに文が続いています）")
            continue
        cur["lines"].append({"kind": "action", "text": ln, **({"intro": intro[1]} if intro else {})})   # 紹介の印：この地の文が紹介のカット（書き出しで名前とひと言を重ねる）
        intro = None
    if intro:
        errors.append(f"{intro[0]} 行目：紹介の行のあとに、その人だけが映る地の文がありません")
    for sc in scenes:
        if not sc["lines"]:
            errors.append(f"場面 {sc['id']}（{sc['location']}）に本文がありません")
        sc["story"] = next((l["text"] for l in sc["lines"] if l["kind"] == "action"), "")[:80]
    if not scenes:
        errors.append("場面の見出し（## 場所｜時間帯｜狙い）が 1 つもありません")
    return scenes, errors


# ── 長い話を割る（原作から作る作品）
MAP_KEYS = ("入るときの形勢", "見せ場", "変わること", "引き", "次へ渡す事実")   # 話の地図の項目（原作のカードと同じ）


def divide_text(pj, ep, est, target):
    """組んだ場面が長い話を割る手順の文（novel-split と sync-cuts が出す）"""
    slug, eid = pj["slug"], ep["id"]
    k = max(2, int(round(est / target)))
    return (f"{P.ep_name(pj, ep['n'])}は、組んだ場面の長さの目安が約 {est:.0f} 秒で、1 話の長さ {target:.0f} 秒を大きく超えています。場面とセリフは削らず、この話を {k} 話前後に割ってください（制作の原作カードの【長い話を割る】のとおり）：\n"
            f"1. projects/{slug}/drafts/scenes_{eid}.md を読み、割る所を決める。割ったどの話にも見せ場が 1 つあり、どの話も引き（結果がまだ出ていない所）で終わること。1 話は {target * P.DIVIDE_MIN:.0f}〜{target * P.DIVIDE_OVER:.0f} 秒（{target * P.DIVIDE_MIN:.0f} 秒より短い話は作れない）\n"
            f"2. Write で projects/{slug}/drafts/divide_{eid}.json に書く：\n"
            '{"parts": [{"title_ja": "題", "summary_ja": "この話で何が変わったかを 1 文", "map": {"入るときの形勢": "…", "見せ場": "…", "変わること": "…", "引き": "…", "次へ渡す事実": "…"}},\n'
            ' {"scene_start": "この話が始まる、組んだ場面の行（見出しでもセリフでもト書きでもよい。一字も変えずに写す）", "original_start": "この話が始まる原作の文（一字も変えずに写す）", "title_ja": "…", "summary_ja": "…", "map": {…}}]}\n'
            "   （最初の話には scene_start・original_start を書かない。場面の途中で割ってよい：続きの話の頭には、プログラムがその場面の見出しと登場を付ける）\n"
            f"3. python -m motto_studio original-divide {slug} --ep {eid} --file drafts/divide_{eid}.json（各話の目安の秒が出る。長すぎる話があれば断られるので、割る所か数を変えてもう一度）\n"
            "4. 割れたら、ほかの手順には進まず、返事を「済み」の 1 行にして終える（割った話の制作の準備は、サーバーが話ごとに頼む）\n"
            f"引きにできる所が無くて割れないときだけ：python -m motto_studio original-divide {slug} --ep {eid} --keep \"理由\" を実行して、そのまま続ける")


def _write(f, text):
    import os
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")                  # 一時ファイルはプロセスごとの別名
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, f)


def _ends(body):
    """原作の範囲の最初の文と最後の文（地図に書く）"""
    ss = [x.strip() for x in re.findall(r"[^。！？\n]+[。！？」』]*", body) if x.strip()]
    return (ss[0], ss[-1]) if ss else ("", "")


def divide(slug, ep_id, spec):
    """話 ep_id の組んだ場面（drafts/scenes_<話>.md）を、spec["parts"] の所で一字も変えずに割り、話を増やす。
    小説（原作の範囲）・場面の一覧・地図（## 第N話 の節。後ろの話の番号をずらす）・全自動の話の並びも合わせる。割る前の形は drafts/*_whole.md に残す。
    返り値 [{"id", "n", "seconds"}]。誤りは ValueError（何も書き込まない）"""
    from . import judge as JG
    pj = P.load(slug)
    ep = next((e for e in pj.get("episodes") or [] if e.get("id") == ep_id), None)
    if not ep:
        raise ValueError(f"話 {ep_id} がありません")
    if not P.is_original(pj):
        raise ValueError("原作から作る作品ではありません")
    if any(c.get("episode") == ep_id for c in pj.get("cuts") or []):
        raise ValueError("この話はもうビートがあります（制作段階）。割ることはできません")
    if ep.get("divide"):
        raise ValueError("この話はもう割ってあります（または割らないと決めてあります）")
    if JG.compose_need(pj, ep_id):
        raise ValueError("先に、組んだ場面を抜けの点検（novel-check）に合格させ、novel-split を済ませてください")
    parts = (spec or {}).get("parts") if isinstance(spec, dict) else None
    if not isinstance(parts, list) or len(parts) < 2:
        raise ValueError("parts に 2 話以上を書いてください")
    rng = ep.get("original_range") or {}
    if not rng.get("end"):
        raise ValueError("この話の原作の範囲（original_range）がありません")
    for i, pt in enumerate(parts, 1):                                  # 各話に題・変わること・見せ場・引きがあるか
        mp = pt.get("map") if isinstance(pt, dict) else None
        if not isinstance(mp, dict) or any(not str(mp.get(k) or "").strip() for k in MAP_KEYS):
            raise ValueError(f"{i} つ目の話：map に {'・'.join(MAP_KEYS)} を全部書いてください（どの話にも見せ場 1 つと引きが要ります）")
        if not str(pt.get("title_ja") or "").strip() or not str(pt.get("summary_ja") or "").strip():
            raise ValueError(f"{i} つ目の話：title_ja と summary_ja を書いてください")
    text = JG.scenes_file(slug, ep_id).read_text(encoding="utf-8")
    rows = text.splitlines()
    cuts, at = [0], 0
    for i, pt in enumerate(parts[1:], 2):                              # 組んだ場面の割る行
        key = str(pt.get("scene_start") or "").strip()
        j = next((x for x in range(at + 1, len(rows)) if rows[x].strip() == key), -1) if key else -1
        if j < 0:
            raise ValueError(f"{i} つ目の話：scene_start の行が、前の話より後ろの組んだ場面に見つかりません：{key[:40]}（行を一字も変えずに写してください）")
        cuts.append(j); at = j
    texts = []
    for i, a in enumerate(cuts):
        b = cuts[i + 1] if i + 1 < len(cuts) else len(rows)
        body, head = rows[a:b], []
        if a and not HEAD_RE.match(rows[a].strip()):                   # 場面の途中で割った：その場面の見出しと登場・小道具を頭に付ける
            h = next((x for x in range(a - 1, -1, -1) if HEAD_RE.match(rows[x].strip()) and not rows[x].startswith("# ")), -1)
            if h < 0:
                raise ValueError(f"{i + 1} つ目の話：scene_start より前に場面の見出しがありません")
            head = [rows[h]]
            for x in range(h + 1, a):
                if any(r.match(rows[x].strip()) for r in (CAST_RE, PROP_RE, MEANING_RE, WEIGHT_RE)):
                    head.append(rows[x])
                elif rows[x].strip():
                    break
        texts.append("\n".join(head + body).strip() + "\n")
    target = float((pj.get("settings") or {}).get("target_seconds") or 120)
    made, errs = [], []
    for i, t in enumerate(texts, 1):
        scenes, e = split(pj, t, ep.get("n"))
        errs += [f"{i} つ目の話：{x}" for x in e]
        made.append((scenes, P.scenes_seconds(scenes)))
    if errs:
        raise ValueError("割った形を場面に分けられませんでした：\n" + "\n".join("- " + x for x in errs))
    listing = "・".join(f"{i} つ目 約 {s:.0f} 秒" for i, (_, s) in enumerate(made, 1))
    if any(s < target * P.DIVIDE_MIN for _, s in made):              # 短すぎる話を作らない
        raise ValueError(f"短すぎる話があります（{listing}。1 話は {target * P.DIVIDE_MIN:.0f} 秒から）。割る数を減らすか割る所を変えてください。"
                         f"どう割っても短くなるなら、割らずに original-divide --keep \"どの話も {target * P.DIVIDE_MIN:.0f} 秒に届かない\" で 1 話のまま続ける")
    if any(s > target * P.DIVIDE_OVER for _, s in made):
        raise ValueError(f"まだ長い話があります（{listing}。1 話は {target * P.DIVIDE_OVER:.0f} 秒まで）。割る所を変えるか、話の数を増やしてください（場面とセリフは削らない）")
    src = (P.PROJECTS_DIR / slug / P.ORIGINAL_FILE).read_text(encoding="utf-8")
    bounds, at = [rng["start"]], rng["start"]
    for i, pt in enumerate(parts[1:], 2):                              # 原作の割る所
        key = str(pt.get("original_start") or "").strip()
        j = src.find(key, at + 1, rng["end"]) if key else -1
        if j < 0:
            raise ValueError(f"{i} つ目の話：original_start の文が、この話の原作の範囲（前の話より後ろ）に見つかりません：{key[:40]}（原作の文を一字も変えずに写してください）")
        bounds.append(j); at = j
    bounds.append(rng["end"])
    used = {e["id"] for e in pj["episodes"]}
    ids = [ep_id]
    for i in range(2, len(parts) + 1):
        nid, k = f"{ep_id}_{i}", i
        while nid in used:
            k += 1; nid = f"{ep_id}_{k}"
        used.add(nid); ids.append(nid)
    for nm in ("novel", "scenes"):                                     # 割る前の形を残す（旧版は消さない）
        f = P.PROJECTS_DIR / slug / "drafts" / f"{nm}_{ep_id}.md"
        if f.exists():
            _write(f.with_name(f"{nm}_{ep_id}_whole.md"), f.read_text(encoding="utf-8"))
    sections, n0 = [], int(ep.get("n") or 1)
    for i, (eid, pt, t) in enumerate(zip(ids, parts, texts)):
        body = src[bounds[i]:bounds[i + 1]].strip()
        _write(JG.novel_file(slug, eid), body + "\n")
        _write(JG.scenes_file(slug, eid), t)
        JG.log_run(slug, "novel_check", ep=eid, sig=JG.pair_sig(slug, eid), **{"pass": True}, gaps=[], inherited=ep_id)   # 割る前の話が合格している（言葉は一字も変えていない）
        a, z = _ends(body)
        sections.append(f"## 第{n0 + i}話\n" + "".join(f"- {k}：{str(pt['map'][k]).strip()}\n" for k in MAP_KEYS) + f"- 原作の範囲：最初の文「{a}」／最後の文「{z}」\n")
    def put(p):
        eps = p.get("episodes") or []
        at_ = next((x for x, e in enumerate(eps) if e.get("id") == ep_id), None)
        if at_ is None or any(c.get("episode") == ep_id for c in p.get("cuts") or []):
            raise ValueError("割っている間に、この話が変わりました。もう一度やり直してください")
        new = []
        for i, (eid, pt, t) in enumerate(zip(ids, parts, texts)):
            e = eps[at_] if i == 0 else P.new_episode(p, 0)
            e.update(id=eid, title_ja=str(pt["title_ja"]).strip(), summary_ja=str(pt["summary_ja"]).strip(), scenes=made[i][0], novel_sig=novel_sig(t),
                     original_range={"start": bounds[i], "end": bounds[i + 1], "chars": bounds[i + 1] - bounds[i]},
                     divide={"of": ep_id, "k": i + 1, "parts": len(parts), "at": P.now_iso()})
            new.append(e)
        eps[at_:at_ + 1] = new
        for i, e in enumerate(eps, 1):
            e["n"] = i
        ap = p.get("autopilot") or {}
        if ep_id in (ap.get("eps") or []):                              # 全自動の話の並びにも入れる
            j = ap["eps"].index(ep_id)
            ap["eps"][j + 1:j + 1] = ids[1:]
        (ap.get("prep_sends") or {}).pop(ep_id, None)                  # 割るのに使った依頼の回数は数えない（割った最初の話の制作の準備が上限に当たらないように）
    P.update_fresh(slug, put)
    f = P.original_plan_file(slug)                                      # 地図：この話の節を割った話の節に替え、後ろの話の番号をずらす
    if f.exists():
        s = f.read_text(encoding="utf-8")
        heads = list(P._PLAN_HEAD_RE.finditer(s))
        if heads:
            add = len(parts) - 1
            def shift(t):                                               # 後ろの話を指す番号（見出しも、文の中の「第 N 話」「全 N 話」も）をずらす
                t = re.sub(r"第(\s*)(\d+)(\s*)話", lambda x: f"第{x.group(1)}{int(x.group(2)) + (add if int(x.group(2)) > n0 else 0)}{x.group(3)}話", t)
                return re.sub(r"全(\s*)(\d+)(\s*)話", lambda x: f"全{x.group(1)}{int(x.group(2)) + add}{x.group(3)}話", t)
            out = [shift(s[:heads[0].start()])]
            for i, m in enumerate(heads):
                end = heads[i + 1].start() if i + 1 < len(heads) else len(s)
                out.append("\n".join(sections) + "\n" if int(m.group(1)) == n0 else shift(s[m.start():end]))
            _write(f.with_name(f.stem + f"_before_divide_{ep_id}.md"), s)
            _write(f, "".join(out))
    return [{"id": eid, "n": n0 + i, "seconds": made[i][1]} for i, eid in enumerate(ids)]


# ── 短い話を次の話と合わせる（割るの逆）──
def merge_text(pj, ep, est, target, nxt):
    """組んだ場面が短い話を、次の話と合わせるかを決める手順の文（novel-split と sync-cuts が出す）"""
    slug, eid = pj["slug"], ep["id"]
    return (f"{P.ep_name(pj, ep['n'])}は、組んだ場面の長さの目安が約 {est:.0f} 秒で、1 話の長さ {target:.0f} 秒に大きく届いていません。次の{P.ep_name(pj, nxt['n'])}と合わせて 1 話にするかを決めてください（制作の原作カードの【短い話を次の話と合わせる】）：\n"
            f"1. drafts/original_plan.md のこの話と次の話の節（見せ場・引き）を読み、次の話の原作の範囲（地図の「原作の範囲」の最初の文から最後の文まで）を original/原作.md で読む。\n"
            "2. 合わせるのは、次の話の出来事がこの話の続きで、合わせても 1 本の話としてまとまるとき（見せ場はいちばん大きい 1 つが芯になり、引きの所で終わる）。"
            "この話だけで見せ場と引きが立っていて、次の話が別の出来事として始まるときは、合わせない。長さより、話のまとまりを優先する。\n"
            f"3. 合わせるとき：Write で projects/{slug}/drafts/merge_{eid}.json に書く：\n"
            '{"title_ja": "合わせた話の題", "summary_ja": "合わせた話で何が変わったかを 1 文", "map": {"入るときの形勢": "…", "見せ場": "…", "変わること": "…", "引き": "…", "次へ渡す事実": "…"}, "next_end": "次の話の原作の範囲の最後の文（原作の文を一字も変えずに写す）"}\n'
            f"   → python -m motto_studio original-merge {slug} --ep {eid} --file drafts/merge_{eid}.json 。合わせたら、ほかの手順には進まず、返事を「済み」の 1 行にして終える（合わせた話は、原作の範囲が広がったので、場面を組む所からもう一度頼まれる。長くなりすぎたら、そこで見せ場と引きの所で割る）\n"
            f"4. 合わせないとき：python -m motto_studio original-merge {slug} --ep {eid} --keep \"理由\" を実行して、そのまま続ける")


def merge(slug, ep_id, spec):
    """話 ep_id に、次の話の原作の範囲を合わせて 1 話にする（次の話は無くなる）。合わせた話は場面を組む所からやり直す（組んだ場面は drafts/scenes_<話>_before_merge.md に残す）。
    小説（原作の範囲）・地図（この話の節を書き換え、次の話の節を消し、後ろの話の番号を詰める）・全自動の話の並びも合わせる。返り値 {"id", "n", "merged"}。誤りは ValueError"""
    from . import judge as JG
    pj = P.load(slug)
    ep = next((e for e in pj.get("episodes") or [] if e.get("id") == ep_id), None)
    if not ep:
        raise ValueError(f"話 {ep_id} がありません")
    need = P.merge_need(pj, ep)
    if not need:
        raise ValueError("この話は、次の話と合わせられません（短くない・もうビートがある・次の話が無い・次の話がもう作り始めてある・合わせるかどうかをもう決めてある、のどれか）")
    nxt = need[2]
    mp = (spec or {}).get("map") if isinstance(spec, dict) else None
    if not isinstance(mp, dict) or any(not str(mp.get(k) or "").strip() for k in MAP_KEYS):
        raise ValueError(f"map に {'・'.join(MAP_KEYS)} を全部書いてください（合わせた話にも見せ場と引きが要ります）")
    if not str(spec.get("title_ja") or "").strip() or not str(spec.get("summary_ja") or "").strip():
        raise ValueError("title_ja と summary_ja を書いてください")
    a, b = ep.get("original_range") or {}, dict(nxt.get("original_range") or {})
    src = (P.PROJECTS_DIR / slug / P.ORIGINAL_FILE).read_text(encoding="utf-8")
    if not a.get("end"):
        raise ValueError("この話の原作の範囲（original_range）がありません")
    if not b.get("end"):                                               # 次の話は、まだ範囲を取り出していない（制作の準備の前）：最後の文で決める
        key = str(spec.get("next_end") or "").strip()
        j = src.find(key, a["end"]) if key else -1
        if j < 0:
            raise ValueError(f"next_end の文が、この話の範囲より後ろの原作に見つかりません：{key[:40]}（次の話の原作の範囲の最後の文を、一字も変えずに写してください）")
        later = [e["original_range"]["start"] for e in pj["episodes"] if (e.get("original_range") or {}).get("start", 0) > a["end"]]
        if later and j + len(key) > min(later):
            raise ValueError("next_end の文が、その先の話の範囲に入っています。次の話の範囲の最後の文を写してください")
        b = {"start": a["end"], "end": j + len(key)}
    if b["start"] < a["end"] or src[a["end"]:b["start"]].strip():
        raise ValueError("この話と次の話の原作の範囲がつながっていません")
    body = src[a["start"]:b["end"]].strip()
    n0, nid = int(ep.get("n") or 1), nxt["id"]
    sf = JG.scenes_file(slug, ep_id)
    if sf.exists():                                                    # 合わせる前の形を残す（旧版は消さない）
        _write(sf.with_name(f"scenes_{ep_id}_before_merge.md"), sf.read_text(encoding="utf-8"))
        sf.unlink()
    nf = JG.novel_file(slug, nid)
    if nf.exists():
        _write(nf.with_name(f"novel_{nid}_merged.md"), nf.read_text(encoding="utf-8"))
        nf.unlink()
    _write(JG.novel_file(slug, ep_id), body + "\n")
    def put(p):
        eps = p.get("episodes") or []
        i = next((x for x, e in enumerate(eps) if e.get("id") == ep_id), None)
        if i is None or i + 1 >= len(eps) or eps[i + 1].get("id") != nid or any(c.get("episode") in (ep_id, nid) for c in p.get("cuts") or []):
            raise ValueError("合わせている間に、話が変わりました。もう一度やり直してください")
        e = eps[i]
        e.update(title_ja=str(spec["title_ja"]).strip(), summary_ja=str(spec["summary_ja"]).strip(), scenes=[],
                 original_range={"start": a["start"], "end": b["end"], "chars": b["end"] - a["start"]},
                 merge={"with": nid, "at": P.now_iso()})
        e.pop("divide", None); e.pop("novel_sig", None)                 # 合わせた話は、組み直して長ければもう一度割れる
        del eps[i + 1]
        for k, x in enumerate(eps, 1):
            x["n"] = k
        ap = p.get("autopilot") or {}
        if nid in (ap.get("eps") or []):                                # 全自動の話の並びから、無くなった話を外す
            j = ap["eps"].index(nid)
            del ap["eps"][j]
            if j < int(ap.get("i") or 0):
                ap["i"] = int(ap["i"]) - 1
        (ap.get("prep_sends") or {}).pop(ep_id, None)                  # 合わせるのに使った依頼の回数は数えない
    P.update_fresh(slug, put)
    f = P.original_plan_file(slug)                                      # 地図：この話の節を合わせた話の節に替え、次の話の節を消し、後ろの話の番号を詰める
    if f.exists():
        s = f.read_text(encoding="utf-8")
        heads = list(P._PLAN_HEAD_RE.finditer(s))
        if heads:
            x, z = _ends(body)
            sec = f"## 第{n0}話\n" + "".join(f"- {k}：{str(mp[k]).strip()}\n" for k in MAP_KEYS) + f"- 原作の範囲：最初の文「{x}」／最後の文「{z}」\n\n"
            def shift(t):
                t = re.sub(r"第(\s*)(\d+)(\s*)話", lambda m: f"第{m.group(1)}{int(m.group(2)) - (1 if int(m.group(2)) > n0 + 1 else 0)}{m.group(3)}話", t)
                return re.sub(r"全(\s*)(\d+)(\s*)話", lambda m: f"全{m.group(1)}{max(1, int(m.group(2)) - 1)}{m.group(3)}話", t)
            out = [shift(s[:heads[0].start()])]
            for i, m in enumerate(heads):
                end = heads[i + 1].start() if i + 1 < len(heads) else len(s)
                k = int(m.group(1))
                out.append(sec if k == n0 else "" if k == n0 + 1 else shift(s[m.start():end]))
            _write(f.with_name(f.stem + f"_before_merge_{ep_id}.md"), s)
            _write(f, "".join(out))
    return {"id": ep_id, "n": n0, "merged": nid}


def keep_short(slug, ep_id, reason):
    """話 ep_id を次の話と合わせないと決める（この話だけで見せ場と引きが立っている）"""
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("合わせない理由を書いてください")
    def put(p):
        e = next((x for x in p.get("episodes") or [] if x.get("id") == ep_id), None)
        if not e:
            raise ValueError(f"話 {ep_id} がありません")
        e["merge"] = {"keep": reason[:200], "at": P.now_iso()}
    P.update_fresh(slug, put)


def keep_whole(slug, ep_id, reason):
    """話 ep_id を割らないと決める（引きにできる所が無い話）"""
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("割らない理由を書いてください")
    def put(p):
        e = next((x for x in p.get("episodes") or [] if x.get("id") == ep_id), None)
        if not e:
            raise ValueError(f"話 {ep_id} がありません")
        e["divide"] = {"keep": reason[:200], "at": P.now_iso()}
    P.update_fresh(slug, put)
