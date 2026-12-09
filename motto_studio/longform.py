"""長編（30 分以上を割らずに 1 本で作る）。
章＝episodes[]（画面では「第 N 章」）、幕＝ep.act（1〜3）。全体図の集計・承認の印・バイブル・章の要約と終わりの状態。
UI（server.py）とコマンド（cli.py）は同じ関数を呼ぶ"""
from . import models as M
from . import project as P

GATES = (("structure", "構成"), ("script", "脚本"), ("prompts", "生成プロンプト"), ("videos", "動画"), ("review", "通しの確認"))   # 章ごとの承認の段階（順番どおり）
GATE_KEYS = tuple(k for k, _ in GATES)
ACTS = {1: "第 1 幕（始まり）", 2: "第 2 幕（中盤）", 3: "第 3 幕（終わり）"}


def chapter(project, n):
    ep = next((e for e in project.get("episodes") or [] if int(e.get("n") or 0) == int(n)), None)
    if ep is None:
        raise ValueError(f"第 {n} 章はありません")
    return ep


def _beats(project, ep):
    return [c for c in project.get("cuts") or [] if c.get("episode") == ep["id"]]


def _has_video(c):
    """採用中の動画があるか（画面の「通しで見る」・ビートボードと同じ数え方）"""
    return P.selected_version(c, "video") is not None


def _sd_usd(project, c):
    """そのビートを作る見積（ビートで指定したモデル、無ければ作品のモデル。単価が入っていなければ 0）"""
    m = M.cut_model(project, c)
    return M.estimate_video_usd(m, M.resolution_for(project, m, c), M.cut_seconds(project, m, c))


def chapter_row(project, ep):
    """全体図の章カード 1 枚ぶん"""
    beats = _beats(project, ep)
    secs = sum(float(c.get("seconds") or 0) for c in beats)
    if not beats:                                                     # ビートがまだ無い章は脚本から秒数を見積もる
        secs = sum(P.estimate_beat_seconds([l for l in sc.get("lines") or []]) for sc in ep.get("scenes") or []) if ep.get("scenes") else 0
    left = [c for c in beats if not _has_video(c)]
    scenes = ep.get("scenes") or []
    return {
        "id": ep["id"], "n": ep.get("n"), "title_ja": ep.get("title_ja") or "", "summary_ja": ep.get("summary_ja") or "",
        "act": ep.get("act"), "seconds": round(secs), "scenes": len(scenes), "beats": len(beats), "beats_done": len(beats) - len(left),
        "usd_left": round(sum(_sd_usd(project, c) for c in left), 2),
        "night": [("NIGHT" in (sc.get("setting") or "").upper()) for sc in scenes],   # 昼夜の帯（シーンごと）
        "cast": sorted({i for sc in scenes for i in (sc.get("cast_ids") or [])}),
        "locations": sorted({sc.get("location_id") for sc in scenes if sc.get("location_id")}),
        "gates": {k: (ep.get("gates") or {}).get(k) for k in GATE_KEYS},
        "end_state": bool((ep.get("end_state_md") or "").strip()),
    }


def overview(project):
    """全体図：章カード・合計・香盤表（誰がどの章に出るか）"""
    rows = [chapter_row(project, ep) for ep in project.get("episodes") or []]
    names = {a["id"]: a.get("name_ja") or a["id"] for k in ("characters", "locations") for a in (project.get("assets") or {}).get(k) or []}
    chars = [a["id"] for a in (project.get("assets") or {}).get("characters") or []]
    target = int(((project.get("settings") or {}).get("film_minutes") or 0) * 60)
    return {
        "chapters": rows,
        "total_seconds": sum(r["seconds"] for r in rows), "target_seconds": target,
        "beats": sum(r["beats"] for r in rows), "beats_done": sum(r["beats_done"] for r in rows),
        "usd_left": round(sum(r["usd_left"] for r in rows), 2),
        "strip": [{"id": c, "name": names.get(c, c), "in": [c in r["cast"] for r in rows]} for c in chars],   # 香盤表
        "location_names": {k: v for k, v in names.items()},
        "gates": [{"key": k, "ja": ja} for k, ja in GATES],
        "acts": {str(k): v for k, v in ACTS.items()},
    }


def set_gate(slug, n, gate, on=True, user=None):
    """章の承認の印を付ける／外す。前の段階が済んでいないと付けられない（順番どおり）"""
    if gate not in GATE_KEYS:
        raise ValueError(f"承認の段階は {'・'.join(GATE_KEYS)} のどれかです")

    def fn(pj):
        ep = chapter(pj, n)
        g = ep.setdefault("gates", {})
        i = GATE_KEYS.index(gate)
        if on:
            miss = [ja for k, ja in GATES[:i] if not g.get(k)]
            if miss:
                raise ValueError(f"先に「{'・'.join(miss)}」の承認が要ります")
            g[gate] = {"at": P.now_iso(), "by": user}
        else:
            for k in GATE_KEYS[i:]:                                   # 外すと、後ろの段階も外れる（前提が変わるため）
                g.pop(k, None)
    return P.update_fresh(slug, fn)


def set_act(slug, n, act):
    if act not in (None, 1, 2, 3):
        raise ValueError("幕は 1・2・3 のどれかです")

    def fn(pj):
        chapter(pj, n)["act"] = act
    return P.update_fresh(slug, fn)


def set_bible(slug, text):
    def fn(pj):
        pj["bible_md"] = str(text or "")
    return P.update_fresh(slug, fn)


def chapter_close(slug, n, end_state, summary=None):
    """章を閉じる：終わりの状態（服・持ち物・けが・感情・誰が何を知っているか）と、要約（あれば）を残す。次の章はこれを読んで始める"""
    if not (end_state or "").strip():
        raise ValueError("終わりの状態（--end-state）を書いてください")

    def fn(pj):
        ep = chapter(pj, n)
        ep["end_state_md"] = end_state.strip()
        if summary:
            ep["summary_ja"] = summary.strip()
    return P.update_fresh(slug, fn)


def chapter_context(project, n):
    """アシストが 1 章ぶんを書くときに読む範囲（全編を読まない）：バイブル・前の章の要約と終わりの状態・この章・次の章の要約"""
    ep = chapter(project, n)
    eps = sorted(project.get("episodes") or [], key=lambda e: int(e.get("n") or 0))
    i = eps.index(ep)
    out = [f"# {project.get('title_ja') or project['slug']}　{P.ep_word(project)}ごとの作業の範囲（第 {ep['n']} 章）", ""]
    out += ["## バイブル（全編の決まり）", (project.get("bible_md") or "（まだありません。全体の設計のあと書く）").strip(), ""]
    out += ["## 全体の流れ（章の 1 行）"] + [f"- 第 {e['n']} 章{('［' + ACTS.get(e.get('act'), '') + '］') if e.get('act') else ''} {e.get('title_ja') or ''}：{(e.get('summary_ja') or '').strip()[:80]}" for e in eps] + [""]
    if i > 0:
        prev = eps[i - 1]
        out += [f"## 前の章（第 {prev['n']} 章）の要約", (prev.get("summary_ja") or "（なし）").strip(), "",
                "## 前の章の終わりの状態（ここから始める）", (prev.get("end_state_md") or "（まだ閉じていません。前の章の脚本の最後のシーンを確かめる）").strip(), ""]
    out += [f"## この章（第 {ep['n']} 章{('・' + ACTS.get(ep.get('act'), '')) if ep.get('act') else ''}）", f"題：{ep.get('title_ja') or ''}", f"あらすじ：{(ep.get('summary_ja') or '').strip()}",
            f"シーン {len(ep.get('scenes') or [])}・ビート {len(_beats(project, ep))}", ""]
    if i + 1 < len(eps):
        nx = eps[i + 1]
        out += [f"## 次の章（第 {nx['n']} 章）の要約（つながりのため。書かない）", (nx.get("summary_ja") or "（なし）").strip(), ""]
    return "\n".join(out)


def _ts(t):
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def srt(project, clips):
    """字幕（SRT）を脚本のセリフから作る（生成時点では字幕は出さず、あとから編集で足す。長編は音声認識でなく脚本のセリフを使う）。
    clips＝書き出すクリップの順の [(ビート, 実際の秒数)]。ビートの中のセリフは、行の秒数の目安の割合でクリップの長さに割り振る（目安なので、編集で直す前提）"""
    out, t0, k = [], 0.0, 0
    for c, dur in clips:
        lines = P.cut_lines(project, c) or []
        if lines:
            secs = [P.line_seconds(l) for l in lines]
            scale = dur / (sum(secs) or 1)
            t = t0
            for l, s in zip(lines, secs):
                s *= scale
                if l.get("kind") == "line" and l.get("char") != "テロップ" and (l.get("text") or "").strip():
                    k += 1
                    out += [str(k), f"{_ts(t + 0.05)} --> {_ts(t + s - 0.05)}", l["text"].strip(), ""]
                t += s
        else:                                                             # 脚本の行と結び付いていないビートは、セリフの欄を等分
            dl = [d for d in c.get("dialogue") or [] if (d.get("ja") or "").strip()]
            for j, d in enumerate(dl):
                k += 1
                a, b = t0 + dur * j / len(dl), t0 + dur * (j + 1) / len(dl)
                out += [str(k), f"{_ts(a + 0.05)} --> {_ts(b - 0.05)}", d["ja"].strip(), ""]
        t0 += dur
    return "\n".join(out)
