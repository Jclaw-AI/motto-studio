"""組み直した形（drafts/scenes_<話>.md）の硬い点検（点数を付ける前に、まずプログラムで硬く点検する）。
AI の抜けの点検（novel-check）の前に、プログラムだけで確かめる。お金も時間も使わず、毎回同じ答えになる。
不合格なら novel-check は AI を呼ばずに不合格の記録（gate: True）を残し、アシストはいつもの「抜けを直して、もう一度 novel-check」で直す。
見ること（どれもビートに分ける前に分かる。根拠：脚本づくりでよく使われる点検項目と、Motto Studio の今までの決まり）：
  書式      novel.split が読めない行（場所・人物・小道具の名前、話す人が「登場：」にいない など）
  長さ      1 話の目安の秒が、選んだ長さの前後 GATE_LEN 以内（原作から作る作品は長すぎれば話を割るので、短すぎるときだけ。脚本を書いた原作の話は長さの関門に任せて見ない）
  1 行      1 つのセリフが 1 ビートの最長に収まる（収まらないセリフは 2 つに分けるしかない）
  ト書き    どの場面にも、映る動き・物を書いた地の文が 1 つ以上ある（セリフだけの場面は画が決まらない）
  つかみ    話の最初の GATE_HOOK_SEC 秒のうちに、最初のセリフがある（黙った説明の画で始めると見る人が離れる）
"""
from . import novel as NV
from . import project as P

GATE_LEN = 0.2                       # 選んだ長さの前後 20%（project.length_free の説明の決まりと同じ）
GATE_HOOK_SEC = 15.0                 # 最初のセリフまでの秒の上限
TAG = "［硬い点検］"                  # 不合格の項目の頭に付ける（AI の抜けと見分ける）


def _beat_max(pj):
    try:
        return float(P.beat_max_seconds(pj))
    except Exception:
        return float(P.SHOT_BEAT_MAX)


def check(pj, ep, text):
    """組み直した形の本文 text を点検する。返り値 {"pass", "items": [不合格の理由], "seconds"}"""
    scenes, errors = NV.split(pj, text, ep_n=ep.get("n"))
    items = [f"書式：{e}" for e in errors[:12]]
    if errors and not scenes:
        return {"pass": False, "items": items, "seconds": 0.0}
    est = P.scenes_seconds(scenes)
    target = float((pj.get("settings") or {}).get("target_seconds") or 0)
    from . import judge as JG
    written = P.is_original(pj) and not ep.get("original_range")         # 脚本を書いた原作の話：写す段では出来事を変えないので長さは見ない（制作の準備のあとの長さの関門が、秒でそろえるか脚本を書き直させる）
    if target and not written and not P.length_free(pj) and not JG._is_mock():   # 疑似のアシストの場面は長さを合わせていないので、長さだけは見ない。割った話も短すぎは見る（見ないと 54 秒の話が通ってしまう）
        lo, hi = target * (1 - GATE_LEN), target * (1 + GATE_LEN)
        if est < lo:
            items.append(f"長さ：目安 {est:.0f} 秒で、選んだ長さ {target:.0f} 秒の {lo:.0f} 秒に足りません（出来事を足す。あいさつや繰り返しで延ばさない）")
        elif est > hi and not P.is_original(pj) and not ep.get("divide"):
            items.append(f"長さ：目安 {est:.0f} 秒で、選んだ長さ {target:.0f} 秒の {hi:.0f} 秒を超えています（場面か出来事を減らす）")
    bmax = _beat_max(pj)
    for sc in scenes:
        for l in sc["lines"]:
            if l["kind"] == "line" and l.get("char") != P.NARRATOR:
                sec = P.estimate_line_seconds(l)
                if sec > bmax:
                    items.append(f"1 行：{l['char']}「{l['text'][:24]}…」は約 {sec:.0f} 秒で、1 ビートの最長 {bmax:.0f} 秒に収まりません（2 つのセリフに分ける）")
        if not any(l["kind"] == "action" for l in sc["lines"]):
            items.append(f"ト書き：場面「{sc['location']}」に、映る動き・物を書いた地の文がありません")
    t, first = 0.0, None
    for l in (l for sc in scenes for l in sc["lines"]):
        if l["kind"] == "line":
            first = t
            break
        t += P.estimate_line_seconds(l)
    if first is None:
        items.append("つかみ：この話にセリフが 1 つもありません")
    elif first > GATE_HOOK_SEC:
        items.append(f"つかみ：最初のセリフまで約 {first:.0f} 秒あります（{GATE_HOOK_SEC:.0f} 秒以内に、最初の人の声か問いを置く）")
    return {"pass": not items, "items": [TAG + x for x in items], "seconds": est}
