"""人物の声の見本を AI で作る。
人物の声の説明（assets.characters[].voice_en）から、OpenAI 互換の音声合成（POST /audio/speech。instructions で声の説明を渡す）で短い音声を作り、
その人物の声の見本（assets.characters[].voice）にする。声の見本は、動画を作るときに参照の音声として送られる（prompts.voice_refs）。
送り先は管理画面「AI」の OpenAI 互換のアカウント（既定は APIRouter）。モデルは管理画面の MOTTO_TTS_MODEL（空なら作らない）、声の種類は MOTTO_TTS_VOICE。
画面の「AI で作る」・コマンド `python -m motto_studio voice`・全自動は、どれもここの generate を呼ぶ。
動画モデルの手引きでは参照の音声は 5〜10 秒がよいとされる。見本を付けても声がずれることがあるので、送る文の声の説明は残す。"""
import json
import re
import time

from . import generation as F
from . import ffmpeg_utils as FF
from . import project as P

SAMPLE_JA = "はじめまして。今日は、少しだけ私の話を聞いてください。大事なことなので、落ち着いて、ゆっくり話します。"   # 見本で読む文（約 8 秒。公式は 5〜10 秒がよい。どの人物も同じ文＝声の違いだけが出る）
LANGUAGE = "Japanese"
TIMEOUT = 120                                                       # 作り終わるまで待つ上限（秒）


def model():
    from . import infra as INF
    return (INF.get("MOTTO_TTS_MODEL") or "").strip()


def _who(asset):
    """声の持ち主（年齢・性別）を人物の説明文から読む → 「a 31-year-old Japanese woman」。読めなければ声の説明の Her／His から。どちらも無ければ空"""
    if re.match(r"\s*their\b", asset.get("voice_en") or "", re.I):   # 何人かのまとまり（廊下の学生たち等）：1 人に決めない
        return ""
    m = re.search(r"\b(\d{1,2})-year-old\b[^.]*?\b(woman|man|girl|boy)\b", asset.get("description_en") or "")
    if m:
        return f"a {m.group(1)}-year-old Japanese {m.group(2)}"
    m = re.match(r"\s*(her|his)\b", asset.get("voice_en") or "", re.I)
    return {"her": "a Japanese woman", "his": "a Japanese man"}[m.group(1).lower()] if m else ""


def instruct_of(asset):
    """音声合成に渡す声の説明（英語）。先頭に声の持ち主の年齢と性別（無いと「低い・胸に響く」の語だけで男性の声になりやすい）＋人物の声の説明＋自然な話し方"""
    v = (asset.get("voice_en") or "").strip()
    if not v:
        return ""
    who = _who(asset)
    sex = {"woman": "female", "girl": "female", "man": "male", "boy": "male"}.get(who.split(" ")[-1], "") if who else ""
    head = f"The voice of {who}, clearly a {sex} voice. " if who else ""
    return head + v.rstrip(".") + ". A native Japanese speaker, speaking naturally and clearly at a calm conversational pace."


def available():
    """いま声の見本を作れるか → (できるか, できない理由)"""
    if F.MODE == "mock":
        return True, ""
    if not model():
        return False, "声の見本のモデル（管理画面の MOTTO_TTS_MODEL）が設定されていません"
    from . import openai_video as OV
    _base, key = OV.target()
    if not key:
        return False, "OpenAI 互換のアカウントがありません（管理画面の「AI」）"
    return True, ""


def _mock(dest, seconds=6.0):
    """試しのサーバー：音だけの短い wav（お金を使わない）"""
    FF.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}", "-ac", "1", "-ar", "24000", str(dest)])


def _real(text, instruct, dest, report=None, cancel=None):
    import os
    import urllib.error
    import urllib.request
    from . import openai_video as OV
    base, key = OV.target()
    body = json.dumps({"model": model(), "input": text, "instructions": instruct, "voice": os.environ.get("MOTTO_TTS_VOICE", "alloy"),
                       "response_format": "wav"}).encode("utf-8")
    req = urllib.request.Request(base + "/audio/speech", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + key, "User-Agent": "motto-studio/1.0"})
    if report:
        report("声を作っています")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            dest.write_bytes(r.read())
    except urllib.error.HTTPError as e:
        raise F.GenFailed(f"音声合成：HTTP {e.code} {e.read()[:200].decode('utf-8', 'replace')}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise F.GenFailed(f"音声合成の送り先に届きません：{e}") from None


def generate(project, aid, report=None, cancel=None):
    """人物 aid の声の見本を作って付ける → その人物。声の説明が無い人物・作れないときは F.GenFailed"""
    slug = project["slug"]
    pid = str(aid).lstrip("@").split(":")[0]
    found = P.find_asset(project, pid)
    if not found or found[0] != "characters":
        raise KeyError(f"人物 '{pid}' がありません")
    instruct = instruct_of(found[1])
    if not instruct:
        raise F.GenFailed(f"{found[1].get('name_ja') or pid}：声の説明（voice_en）がありません。人物の声の説明を書いてから作ってください")
    ok, why = available()
    if not ok:
        raise F.GenFailed("声の見本を作れません：" + why)
    rel = f"assets/characters/{pid}/voice_ai_{time.strftime('%Y%m%d_%H%M%S')}.wav"
    dest = P.PROJECTS_DIR / slug / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if report:
        report(f"{found[1].get('name_ja') or pid}：声の見本を作ります")
    try:
        _mock(dest) if F.MODE == "mock" else _real(SAMPLE_JA, instruct, dest, report, cancel)
        secs = FF.duration(dest)
        lo, hi = P.VOICE_SECONDS
        if not (lo <= secs <= hi):
            raise F.GenFailed(f"できた声の見本の長さが範囲の外です（{secs:.1f} 秒。{lo:g}〜{hi:g} 秒）")
    except Exception:
        dest.unlink(missing_ok=True)
        raise

    def _w(pj):
        a = P.set_voice(pj, pid, rel, "AI で作った声", secs)
        a["voice"].update(source="ai", model="mock" if F.MODE == "mock" else model(), instruct=instruct)
        return a
    out = P.find_asset(P.update_fresh(slug, _w), pid)[1]
    P.log_activity(slug, "声の見本を AI で作った", f"{found[1].get('name_ja') or pid}（{secs:.1f} 秒）", user=None, source="生成")
    return out


def missing(project, ids=None):
    """声の見本が無く、声の説明のある人物の id（ids を渡せばその中だけ）"""
    return [a["id"] for a in (project.get("assets") or {}).get("characters") or []
            if (ids is None or a["id"] in ids) and not (a.get("voice") or {}).get("path") and (a.get("voice_en") or "").strip()]


def generate_missing(project, ids=None, report=None, cancel=None):
    """声の見本の無い人物の分をまとめて作る → {"made": [id], "failed": {id: 理由}}。1 人が失敗しても続ける（声の見本は無くても動画は作れる）"""
    made, failed = [], {}
    for pid in missing(project, ids):
        if cancel and cancel():
            break
        try:
            generate(P.load(project["slug"]), pid, report, cancel)
            made.append(pid)
        except Exception as e:
            failed[pid] = str(e)[:200]
            if report:
                report(f"{pid}：声の見本を作れませんでした（{str(e)[:120]}）")
    return {"made": made, "failed": failed}
