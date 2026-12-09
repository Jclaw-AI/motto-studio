"""原作を縦型ショートドラマに改編する大綱（核抽出＝原作の核を抜き出して改編する）

原作から作る作品で settings.adapt_mode == "core" のとき、抜き書きのあと・話の区切りの前に、アシストが
drafts/original_outline.json に改編の大綱を書く：核・残すもの（原作の文の引用つき）・削る線・合わせる人物・人物の格・
見せ場の表・話ごとのあらすじと引き。この大綱をプログラムが決まった物差しで点検し（check）、通らなければ直してもらう。
物差しは shuohao-skills の novel-outline（Apache-2.0。eternityspring）の質の門を、Motto Studio の 1 話 1〜3 分の縦型ショートドラマに合わせたもの。
物語の点（scoring）も、原作の頭の 1.4 万字ではなく、この大綱で付ける。
足し（add）：原作だけでは関係が動かない・圧が無いとき、原作にいる人物・決まり・期限を使った出来事を 3 つまで足してよい。
足したものは大綱に 1 つずつ挙げ（何を補うか・どの話・使う人物）、画面に出して人が見られるようにする。人物は足さない
（drama-skills（zenstory-ai。MIT）の改編の決まり STY-30（足した内容は別に挙げて確かめる）・STY-07 を、Motto Studio の全自動に合わせたもの）。
"""
import json
import re

from . import project as P

OUTLINE_FILE = "drafts/original_outline.json"
TIERS = ("lead", "support", "functional")
TIER_NAMES = {"lead": "主役の組", "support": "名のある脇役", "functional": "役目だけの人"}
LIMITS = {"lead": (1, 5), "support": (0, 10), "functional": (0, 10)}
BEAT_GAP = 3                     # 見せ場と見せ場の間は 3 話まで（頭と終わりも空けない）
MAJOR_GAP = 5                    # 大きな見せ場は 5 話に 1 つ（genre-playbook §8「3〜5 話に 1 つ大きな回報」）
CROWD = 3                        # 1 話に 3 人以上いたら、同じ画に収めない段取り（crowd_plan）を書く
QUOTES = re.compile(r"[「」『』“”]")
WARN_WORDS = {                   # あらすじにこの言葉があれば、warnings に入れる（動画生成モデルが崩しやすい）
    "雨": ("雨", "嵐", "豪雨", "雪"),
    "体の接触": ("抱き", "抱擁", "抱え", "殴", "掴", "つかみ", "組み伏", "口づけ", "キス", "取っ組み", "背負"),
    "群衆": ("群衆", "人混み", "大勢", "群れ", "祭り", "行列", "観衆", "兵たち", "村人たち"),
    "手元の寄り": ("手元", "指先", "縫", "書き付け", "筆を", "針"),
}
WARN_KINDS = tuple(WARN_WORDS)
ADD_MAX = 3                      # 原作に無い出来事を足すのは 3 つまで（話を作り替えない）
ADD_FOR = ("心", "予想", "納得", "先")   # 足しが補う物語の点の観点（judge.SCORE_CRITERIA）
NEW_CHAR_RE = re.compile(r"新し|新規|新たな|オリジナル|原作に(い|居)ない|創作")   # from がこれなら、原作に無い人物を足している


def path(slug):
    return P.PROJECTS_DIR / slug / OUTLINE_FILE


def load(slug):
    """大綱（無い・読めないときは None）"""
    try:
        d = json.loads(path(slug).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def _flat(s):
    return re.sub(r"\s+", "", str(s or ""))


def _txt(x):
    return str(x or "").strip()


def check(o, source=""):
    """大綱を点検する。返り値は通らなかった所の一覧（日本語の文。空なら合格）。source＝原作の本文（引用が原作にあるかを見る）"""
    if not isinstance(o, dict):
        return ["大綱が JSON のオブジェクトではありません"]
    out = []
    src = _flat(source)
    if not _txt(o.get("core")):
        out.append("core（この改編の核を 1 文）がありません")
    keep = [k for k in o.get("keep") or [] if isinstance(k, dict)]
    if not keep:
        out.append("keep（残すもの）が 1 つもありません")
    for i, k in enumerate(keep, 1):
        ev = _flat(k.get("evidence"))
        if not _txt(k.get("what")) or not ev:
            out.append(f"keep の {i} つ目に what か evidence（原作の文をそのまま）がありません")
        elif src and ev not in src:
            out.append(f"keep の {i} つ目の evidence「{_txt(k.get('evidence'))[:30]}」が原作に見つかりません（原作の文を一字も変えずに写す）")
    cut = [c for c in o.get("cut") or [] if isinstance(c, dict)]
    if not cut:
        out.append("cut（削る線）がありません。核抽出の改編では主な線 1 本（と脇の線 1 本まで）を残し、ほかの線を削って理由を書く")
    for i, c in enumerate(cut, 1):
        if not _txt(c.get("what")) or not _txt(c.get("why")):
            out.append(f"cut の {i} つ目に what か why がありません")
    for i, m in enumerate([m for m in o.get("merge") or [] if isinstance(m, dict)], 1):
        if not _txt(m.get("what")) or not _txt(m.get("why")):
            out.append(f"merge の {i} つ目に what か why がありません")

    chars = [c for c in o.get("characters") or [] if isinstance(c, dict)]
    ids = [_txt(c.get("id")) for c in chars]
    if len(set(ids)) != len(ids) or not all(ids):
        out.append("characters の id が空か重なっています")
    for tier, (lo, hi) in LIMITS.items():
        n = sum(1 for c in chars if c.get("tier") == tier)
        if not lo <= n <= hi:
            out.append(f"{TIER_NAMES[tier]}（tier {tier}）が {n} 人（{lo}〜{hi} 人にする）")
    for c in chars:
        name = _txt(c.get("name")) or c.get("id")
        if c.get("tier") not in TIERS:
            out.append(f"人物「{name}」の tier が lead・support・functional のどれでもありません")
        if c.get("tier") in ("lead", "support") and not _txt(c.get("arc")):
            out.append(f"人物「{name}」に arc（話を通してどう変わるか）がありません")
        if not [x for x in c.get("from") or [] if _txt(x)]:
            out.append(f"人物「{name}」に from（原作の誰か・誰と合わせたか）がありません")
        elif any(NEW_CHAR_RE.search(_txt(x)) for x in c.get("from") or []):
            out.append(f"人物「{name}」は原作に無い人物です（人物は足さない。足しは原作にいる人物で作る）")

    eps = [e for e in o.get("episodes") or [] if isinstance(e, dict)]
    n_eps = len(eps)
    if not eps:
        out.append("episodes（話ごとのあらすじ）がありません")
    if [e.get("ep") for e in eps] != list(range(1, n_eps + 1)):
        out.append("episodes の ep が 1 から順に並んでいません")

    beats = [b for b in o.get("beats") or [] if isinstance(b, dict)]
    bad = [b for b in beats if not isinstance(b.get("episode"), int) or not 1 <= b["episode"] <= max(1, n_eps)]
    for b in bad:
        out.append(f"見せ場 {b.get('id') or '?'} の episode が 1〜{n_eps} の話の番号ではありません")
    for b in beats:
        if not _txt(b.get("setup")) or not _txt(b.get("payoff")):
            out.append(f"見せ場 {b.get('id') or '?'} に setup か payoff がありません")
    good = sorted({b["episode"] for b in beats if b not in bad})
    major = sorted({b["episode"] for b in beats if b not in bad and b.get("weight") == "major"})
    if not major:
        out.append("大きな見せ場（weight major）が 1 つもありません")
    elif n_eps > 1 and major[0] == n_eps:
        out.append("最初の大きな見せ場が最終話にあります（それより前の話にも 1 つ置く）")
    if good and n_eps:
        marks = [0] + good + [n_eps + 1]
        for a, b in zip(marks, marks[1:]):
            if b - a > BEAT_GAP:
                lo, hi = a + 1, b - 1
                out.append(f"第 {lo}〜{hi} 話に見せ場がありません（見せ場の間は {BEAT_GAP} 話まで）")
    if major and n_eps:
        marks = [0] + major + [n_eps + 1]
        for a, b in zip(marks, marks[1:]):
            if b - a > MAJOR_GAP:
                out.append(f"第 {a + 1}〜{b - 1} 話に大きな見せ場がありません（{MAJOR_GAP} 話に 1 つ）")

    cid = set(ids)
    seen = set()
    for e in eps:
        k = e.get("ep")
        for f in ("synopsis", "hook"):
            if not _txt(e.get(f)):
                out.append(f"第 {k} 話に {f} がありません")
        if any(QUOTES.search(_txt(e.get(f))) for f in ("synopsis", "hook")):
            out.append(f"第 {k} 話のあらすじ・引きにかぎかっこのセリフがあります（大綱は地の文で書く。セリフは脚本で）")
        cs = [_txt(x) for x in e.get("characters") or []]
        unknown = [x for x in cs if x not in cid]
        if unknown:
            out.append(f"第 {k} 話の characters に人物表に無い id があります：{', '.join(unknown[:5])}")
        seen.update(cs)
        if len(set(cs)) >= CROWD and not _txt(e.get("crowd_plan")):
            out.append(f"第 {k} 話に {len(set(cs))} 人が出るので、crowd_plan（同じ画に 3 人以上を収めない段取り）を書く")
        warns = set(e.get("warnings") or [])
        if warns - set(WARN_KINDS):
            out.append(f"第 {k} 話の warnings は {'・'.join(WARN_KINDS)} から選ぶ")
        syn = _txt(e.get("synopsis"))
        miss = [kind for kind, words in WARN_WORDS.items() if kind not in warns and any(w in syn for w in words)]
        if miss:
            out.append(f"第 {k} 話のあらすじに動画で崩れやすいもの（{'・'.join(miss)}）があるので warnings に入れる")
    adds = [a for a in o.get("add") or [] if isinstance(a, dict)]
    if len(adds) > ADD_MAX:
        out.append(f"add（原作に無い出来事）が {len(adds)} つあります（{ADD_MAX} つまで。話を作り替えない）")
    for i, a in enumerate(adds, 1):
        if not _txt(a.get("what")) or not _txt(a.get("why")):
            out.append(f"add の {i} つ目に what か why（原作のままだと何が弱いか）がありません")
        if a.get("for") not in ADD_FOR:
            out.append(f"add の {i} つ目の for が {'・'.join(ADD_FOR)} のどれでもありません（足しで補う物語の点の観点）")
        if not isinstance(a.get("episode"), int) or not 1 <= a["episode"] <= max(1, n_eps):
            out.append(f"add の {i} つ目の episode が 1〜{n_eps} の話の番号ではありません")
        us = [_txt(x) for x in a.get("uses") or [] if _txt(x)]
        if not us:
            out.append(f"add の {i} つ目に uses（使う人物の id）がありません（足しは原作にいる人物で作る）")
        elif [x for x in us if x not in cid]:
            out.append(f"add の {i} つ目の uses に人物表に無い id があります：{', '.join(x for x in us if x not in cid)}")

    idle = [c for c in chars if _txt(c.get("id")) not in seen and c.get("tier") in TIERS]
    if eps and idle:
        out.append("どの話にも出ない人物がいます：" + "・".join(_txt(c.get("name")) or c.get("id") for c in idle[:5]))
    return out


def decisions(o):
    """画面に出す改編の 3 つの決め：削った線・合わせた人物・大きな見せ場の話（無ければ None）"""
    if not isinstance(o, dict):
        return None
    eps = [e for e in o.get("episodes") or [] if isinstance(e, dict)]
    return {"core": _txt(o.get("core")),
            "cut": [_txt(c.get("what")) for c in o.get("cut") or [] if isinstance(c, dict)][:8],
            "merge": [_txt(m.get("what")) for m in o.get("merge") or [] if isinstance(m, dict)][:8],
            "add": [_txt(a.get("what")) for a in o.get("add") or [] if isinstance(a, dict)][:ADD_MAX + 2],
            "major": sorted({b["episode"] for b in o.get("beats") or [] if isinstance(b, dict) and b.get("weight") == "major" and isinstance(b.get("episode"), int)}),
            "eps": len(eps)}


def brief(o):
    """脚本・制作の準備・抜けの点検に添える、改編の要点（短く）"""
    if not isinstance(o, dict):
        return ""
    lines = ["【改編の大綱（核抽出。drafts/original_outline.json）】", f"核：{_txt(o.get('core'))}"]
    for key, head in (("cut", "削った線（脚本・場面に入れない）"), ("merge", "合わせた人物（台詞と出番は合わせた先の人物に）")):
        xs = [x for x in o.get(key) or [] if isinstance(x, dict)]
        if xs:
            lines.append(head + "：" + "／".join(f"{_txt(x.get('what'))}" for x in xs))
    adds = [a for a in o.get("add") or [] if isinstance(a, dict)]
    if adds:
        lines.append("足したこと（原作に無い出来事。大綱で決めたものだけ。人物の立場と結末は変えない）：" + "／".join(f"第 {a.get('episode')} 話 {_txt(a.get('what'))}" for a in adds))
    chars = [c for c in o.get("characters") or [] if isinstance(c, dict)]
    if chars:
        lines.append("人物：" + "／".join(f"{_txt(c.get('name'))}（{TIER_NAMES.get(c.get('tier'), '')}）" for c in chars))
    return "\n".join(lines)


def episode_brief(o, n):
    """第 n 話の見せ場とあらすじ・引き（地図の節に添える）"""
    if not isinstance(o, dict):
        return ""
    e = next((x for x in o.get("episodes") or [] if isinstance(x, dict) and x.get("ep") == n), None)
    bs = [b for b in o.get("beats") or [] if isinstance(b, dict) and b.get("episode") == n]
    adds = [a for a in o.get("add") or [] if isinstance(a, dict) and a.get("episode") == n]
    if not e and not bs and not adds:
        return ""
    out = [f"【大綱の第 {n} 話】"]
    if e:
        out.append(f"あらすじ：{_txt(e.get('synopsis'))}")
        out.append(f"引き：{_txt(e.get('hook'))}")
        if e.get("warnings"):
            out.append("崩れやすいもの：" + "・".join(e["warnings"]))
    for b in bs:
        out.append(f"見せ場（{'大' if b.get('weight') == 'major' else '小'}・{_txt(b.get('type'))}）：{_txt(b.get('setup'))} → {_txt(b.get('payoff'))}")
    for a in adds:
        out.append(f"足したこと（原作に無い。この話に入れる）：{_txt(a.get('what'))}")
    return "\n".join(out)


def score_text(o, title=""):
    """物語の点を付けるときに読ませる文（核・人物・見せ場・全話のあらすじ）"""
    if not isinstance(o, dict):
        return ""
    lines = [f"題名：{title}", f"核：{_txt(o.get('core'))}", "", "【人物】"]
    lines += [f"- {_txt(c.get('name'))}（{TIER_NAMES.get(c.get('tier'), '')}）：{_txt(c.get('role'))}。{_txt(c.get('arc'))}"
              for c in o.get("characters") or [] if isinstance(c, dict)]
    lines += ["", "【全体の構成】"]
    for e in o.get("episodes") or []:
        if not isinstance(e, dict):
            continue
        bs = [b for b in o.get("beats") or [] if isinstance(b, dict) and b.get("episode") == e.get("ep")]
        lines.append(f"第 {e.get('ep')} 話：{_txt(e.get('synopsis'))}" + "".join(f"（見せ場：{_txt(b.get('payoff'))}）" for b in bs) + f" 引き：{_txt(e.get('hook'))}")
    return "\n".join(lines)[:14000]
