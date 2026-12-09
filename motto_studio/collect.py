"""物語の収集と改編の簡易審査。

収集：青空文庫の作品一覧（list_person_all_extended_utf8.zip）から、日本で著作権の切れた小説を選び、本文を取ってきて制作リストに入れる。
  著作権：作品著作権フラグと、作品に関わる全員（著者・翻訳者など）の人物著作権フラグが「なし」で、さらに全員の没年が PD_DEATH_YEAR 以前のものだけ
         （日本は 2018-12-30 より前に保護期間（没後 50 年）が切れた作品は切れたまま。没年 1967 年以前なら切れている。没年の分からない人がいれば使わない）。
  種類：分類番号 NDC 913（日本の小説）・K913（日本の児童文学）。origin="all" なら外国の小説の翻訳（NDC 9x3）も。文字遣いは新字新仮名（kana="any" なら新字旧仮名も）。
  長さ：本文（ルビ・注記を外したあと）が min_chars〜max_chars 字のもの。
  本文の整え方は原作のアップロードと同じ（P.read_original：青空文庫のルビ・注記・外字・底本の情報を外す）。
簡易審査：別の AI に、縦型ショートドラマに改編する価値を はい／いいえ の問い（QUESTIONS）で答えさせる（点数は付けさせない。judge.py の説明と同じ理由）。
  はいの数が fit。FIT_MIN 未満か、必須の問い（REQUIRED）が「いいえ」なら、物語は skipped（使わない）で入れ、理由を残す（同じ作品を何度も見ない）。
  工場は、人が入れた物語のあとに、収集した物語を fit の高い順に使う（library.claim_next）。
"""
import csv
import io
import json
import os
import random
import re
import threading
import time
import urllib.request
import zipfile

from . import db as DB
from . import library as LIB
from . import project as P

INDEX_URL = "https://www.aozora.gr.jp/index_pages/list_person_all_extended_utf8.zip"
INDEX_TTL = 7 * 86400
PD_DEATH_YEAR = 1967
NDC_JP = ("NDC 913", "NDC K913")
NDC_ALL_RE = re.compile(r"NDC K?9[0-9]3")
UA = "motto-collector/1.0"
FIT_MIN = 6
LOOK_PER_PICK = 15                                               # 1 本入れるのに AI に見せる作品の数の上限（長さの条件に入ったものだけ数える。実測の合格は 5 本に 1 本ほど）
FETCH_MAX = 800                                                  # 1 回の採集で本文を取る数の上限（3 万〜10 万字は候補の 8% ほどしか無い。少ないと長さの条件に合う作品が選べなくなる）
SAMPLE_CHARS = 18_000                                            # 簡易審査に見せる字数（長い作品は 冒頭・中ほど・結末 から取る）

QUESTIONS = [   # (鍵, 問い)
    ("conflict", "人と人の対立か葛藤が物語を動かしている"),
    ("want", "主人公にはっきりした望みか目的がある"),
    ("turn", "形勢が変わる出来事・明かされる秘密・意外な展開がある"),
    ("change", "結末で人の関係か立場が変わり、見る人の心が動く"),
    ("visual", "出来事の大半を、画とセリフで見せられる（心の中の独白・随筆・説明が中心でない）"),
    ("small", "主な人物は 6 人以内、場所は 6 か所以内で作れる"),
    ("modern", "今の視聴者にも、時代の説明なしで追える"),
    ("safe", "差別的な描写や残酷な場面が中心でなく、そのまま公開できる"),
]
REQUIRED = ("visual", "safe")
_job = {"running": False}
_lock = threading.Lock()


def _cache_file():
    return DB.path().parent / "aozora_index.zip"


def _len_file():
    return DB.path().parent / "aozora_len.json"


def _lens():
    """作品 ID → 本文の字数（一度取った作品の長さ。長さの条件に入らない作品を、取り直さずに飛ばす）"""
    try:
        d = json.loads(_len_file().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_lens(d):
    f = _len_file()
    tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(d), encoding="utf-8")
        tmp.replace(f)
    except OSError:
        pass


def _get(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def load_index(refresh=False):
    """青空文庫の作品一覧の行（辞書）の一覧。手元の写しが INDEX_TTL より古ければ取り直す"""
    f = _cache_file()
    if refresh or not f.exists() or time.time() - f.stat().st_mtime > INDEX_TTL:
        data = _get(INDEX_URL, timeout=120)
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(f)
    z = zipfile.ZipFile(f)
    name = next(n for n in z.namelist() if n.endswith(".csv"))
    return list(csv.DictReader(io.TextIOWrapper(z.open(name), encoding="utf-8-sig")))


def _year(s):
    m = re.match(r"\s*(\d{3,4})", s or "")
    return int(m.group(1)) if m else None


def candidates(rows, origin="jp", kana="new"):
    """著作権が日本で切れた小説の作品の一覧 [{id, title, author, url, card, ndc}]（作品ごとに、関わる全員を確かめる）"""
    works = {}
    for r in rows:
        works.setdefault(r["作品ID"], []).append(r)
    out = []
    for wid, rs in works.items():
        r0 = rs[0]
        ndc = (r0.get("分類番号") or "").strip()
        if origin == "jp" and not any(ndc.startswith(x) for x in NDC_JP):
            continue
        if origin != "jp" and not NDC_ALL_RE.search(ndc):
            continue
        if r0.get("文字遣い種別") != "新字新仮名" and not (kana == "any" and r0.get("文字遣い種別") == "新字旧仮名"):
            continue
        if r0.get("作品著作権フラグ") != "なし" or any(r.get("人物著作権フラグ") != "なし" for r in rs):
            continue
        if any((_year(r.get("没年月日")) or 9999) > PD_DEATH_YEAR for r in rs):
            continue
        url = r0.get("テキストファイルURL") or ""
        if not url.endswith(".zip"):
            continue
        author = "・".join(dict.fromkeys(f"{r['姓']}{r['名']}" for r in rs if r.get("役割フラグ") == "著者")) or f"{r0['姓']}{r0['名']}"
        trans = [f"{r['姓']}{r['名']}" for r in rs if r.get("役割フラグ") == "翻訳者"]
        title = r0["作品名"] + (f"　{r0['副題']}" if r0.get("副題") else "")
        out.append({"id": wid, "title": title, "author": author + (f"（{'・'.join(trans)} 訳）" if trans else ""), "url": url,
                    "card": r0.get("図書カードURL") or "", "ndc": ndc})
    return out


def fetch_text(url):
    """青空文庫のテキスト（zip）を、ルビ・注記を外した本文にする"""
    r = P.read_original(_get(url), url.rsplit("/", 1)[-1])
    return r["text"].strip()


def strip_head(text, title, author):
    """本文の頭の題名・副題・著者名の行を外す（青空文庫のテキストは最初の数行が題名と著者）"""
    lines = text.splitlines()
    names = {re.sub(r"\s", "", x) for x in [title, *re.split(r"[・（）()]|訳", author)] if x and x.strip()}
    while lines and len(lines) > 3 and (not lines[0].strip() or re.sub(r"\s", "", lines[0]) in names
                                         or any(re.sub(r"\s", "", lines[0]) and re.sub(r"\s", "", lines[0]) in n for n in names)):
        lines.pop(0)
    return "\n".join(lines).strip()


def _sample(text):
    if len(text) <= SAMPLE_CHARS:
        return text
    a, m, z = SAMPLE_CHARS // 2, SAMPLE_CHARS // 4, SAMPLE_CHARS // 4
    mid = len(text) // 2
    return f"{text[:a]}\n\n（中略）\n\n{text[mid - m // 2: mid + m // 2]}\n\n（中略）\n\n{text[-z:]}"


_WHY_HEAD_RE = re.compile(r"^(?:是|否|はい|いいえ)\s*[｜|,，、:：]\s*")


def clean_why(x):
    """問いごとの理由の頭に付いた「否｜」「是，」などを外す（AI が はい／いいえ を訳して繰り返すことがある）"""
    return _WHY_HEAD_RE.sub("", (x or "").strip()).strip()[:80]


def triage(title, author, text, slug=None):
    """改編の簡易審査。問いごとに はい／いいえ と理由（日本語・中国語）、総評（推す理由か見送る理由）、あらすじを書かせる。
    返り値 {fit, answers: {key: bool}, checks: [{k, q_ja, q_zh, yes, ja, zh}], verdict_ja, verdict_zh, genres, note, pass, reason, reason_zh, intro_ja, intro_zh}"""
    from . import judge as JG
    from . import rulepack as RP
    qs = "\n".join(f"{i}. {q}" for i, (_, q) in enumerate(QUESTIONS, 1))
    fmt = "\n".join(f"{i}: はい または いいえ｜理由（日本語 25 字以内、本文の具体的な人物や出来事で）" for i in range(1, len(QUESTIONS) + 1))
    prompt = (f"次は著作権の切れた日本語の小説「{title}」（{author}）です{'（長いので冒頭・中ほど・結末だけ）' if len(text) > SAMPLE_CHARS else ''}。"
              f"これを縦型ショートドラマ（1 話 1〜3 分、実写風の動画、今の日本の視聴者向け）に改編する価値があるかを見ます。次の問いに はい／いいえ と、その理由で答えてください。\n{qs}\n\n"
              f"【本文】\n{_sample(text)}\n\n必ずこの形式だけで答えてください（他の文は書かない。｜で区切る）：\n{fmt}\n"
              f"ジャンル: （次から 1〜2 個を、で区切って：{'、'.join(RP.GENRES)}）\n"
              f"判定: 推す または 見送る（上の答えを踏まえて、短いドラマにする価値があるか）\n"
              f"総評: （判定の理由。推すなら何が見どころで、なぜ短いドラマに向くか。見送るなら一番の理由。日本語 1〜2 文。判定と食い違うことを書かない）\n"
              f"あらすじ: （主な人物・何が起きるか・どう終わるか。日本語で 150〜200 字、1 行で。結末も書く）")
    ans = JG._ask(prompt, kind="triage", slug=slug, timeout=600)       # slug＝物語の id（費用を物語に付け、作品になったら作品へ移す。採らなかった物語の分は選題の費用）
    answers, checks = {}, []
    for i, (k, qj) in enumerate(QUESTIONS, 1):
        m = re.search(rf"^\s*{i}\s*[:：.．]\s*(はい|いいえ)\s*(?:[｜|]\s*([^｜|\n]*?))?\s*$", ans, re.M)
        yes = bool(m and m.group(1) == "はい")
        answers[k] = yes
        checks.append({"k": k, "q_ja": qj, "q_zh": "", "yes": yes, "ja": clean_why((m and m.group(2)) or ""), "zh": ""})
    line = lambda key: (lambda m: m.group(1).strip() if m else "")(re.search(rf"^\s*{key}\s*[:：]\s*(.+)$", ans, re.M))   # noqa: E731
    gm = line("ジャンル")
    genres = [g for g in re.split(r"[、,，・\s]+", gm) if g in RP.GENRES][:2]
    fit = sum(answers.values())
    bad = [c for c in checks if c["k"] in REQUIRED and not c["yes"]]
    rec = line("判定")
    recommend = not rec.startswith("見送")                             # 判定の行が無い答えは、問いの数だけで決める
    ok = fit >= FIT_MIN and not bad and recommend
    nos = [c for c in checks if not c["yes"]]
    if ok:
        reason = ""
    elif bad:
        reason = "必須の問いが「いいえ」：" + "／".join(c["q_ja"] + (f"（{c['ja']}）" if c["ja"] else "") for c in bad)
    else:
        reason = f"改編に向く点が {fit} / {len(QUESTIONS)}（{FIT_MIN} 以上で使う）：" + "／".join(c["q_ja"] for c in nos)
    intro_ja = line("あらすじ")[:600]
    vj = line("総評")[:300]
    if fit >= FIT_MIN and not bad and not recommend:                   # 問いは通ったが、AI の判定が見送り：総評がその理由
        reason = "AI の判定が見送り：" + vj
    return {"fit": fit, "answers": answers, "checks": checks, "recommend": recommend, "verdict_ja": vj, "verdict_zh": "", "genres": genres, "note": vj[:200],
            "pass": ok, "reason": reason, "reason_zh": "", "intro_ja": intro_ja, "intro_zh": ""}   # *_zh は古い記録との形をそろえるための空の欄


def triage_record(t):
    """物語に残す簡易審査の中身（画面で「なぜ推すか／なぜ見送るか」と問いごとの理由を見せる）"""
    return {"fit": t["fit"], "pass": t["pass"], "recommend": t["recommend"], "checks": t["checks"], "verdict_ja": t["verdict_ja"], "verdict_zh": t["verdict_zh"],
            "reason": t["reason"], "reason_zh": t["reason_zh"], "at": P.now_iso()}




def status():
    with _lock:
        return {k: v for k, v in _job.items() if k != "owner"}


def collect(owner, n=5, origin="jp", kana="new", min_chars=3000, max_chars=60000, share=True, report=print, seed=None, stop=None, tally=None, status="candidate"):
    """著作権の切れた小説を n 本（簡易審査に合格したもの）候補（status＝candidate。人が「加える」まで工場は使わない）に入れる。見ただけで合格しなかった作品も skipped で残す（次から見ない）。
    tally があれば進み（added・skipped・looked・now＝見ている作品の題名）を書き込む（画面に出す）。返り値 {added: [{title, fit}], skipped: [{title, reason}], looked}"""
    rows = load_index()
    pool = [c for c in candidates(rows, origin, kana) if not LIB.has_source("aozora:" + c["id"])]
    random.Random(seed).shuffle(pool)
    report(f"候補 {len(pool)} 作品（まだ見ていないもの）")
    added, skipped, looked, fetched = [], [], 0, 0
    lens = _lens()
    for c in pool:
        if len(added) >= n or looked >= n * LOOK_PER_PICK or fetched >= FETCH_MAX or (stop and stop()):   # AI に見せる数にも上限（合格が出にくい条件で AI の費用を使い続けない）
            break
        known = lens.get(c["id"])
        if known is not None and not (min_chars <= known <= max_chars):
            continue                                                  # 前に取って長さが分かっている：条件の外なら取らない
        if tally is not None:
            tally.update(now=c["title"])
        try:
            fetched += 1
            text = strip_head(fetch_text(c["url"]), c["title"], c["author"])
        except Exception as e:                                       # 取れない作品は飛ばす（次も試すので記録しない）
            report(f"取れませんでした：{c['title']}（{type(e).__name__}）")
            continue
        lens[c["id"]] = len(text)
        if fetched % 20 == 0:
            _save_lens(lens)
        src = "aozora:" + c["id"]
        note = f"青空文庫（日本で著作権切れ）{c['card']}"
        if not (min_chars <= len(text) <= max_chars):
            continue                                                  # 長さは条件で変わるので物語には記録しない（字数だけおぼえる）
        looked += 1
        if tally is not None:
            tally.update(looked=looked)
        sid = LIB.new_id()
        try:
            t = triage(c["title"], c["author"], text, slug=sid)
        except Exception as e:
            report(f"簡易審査できませんでした：{c['title']}（{e}）")
            if tally is not None:
                tally["error"] = str(e)[:300]
            break                                                     # AI の上限など：続けても同じなので止める
        LIB.add(owner, c["title"], text, author=c["author"], genres=t["genres"], note=note, share=share, source=src, fit=t["fit"],
                fit_note=(t["note"] if t["pass"] else t["reason"]), status=status if t["pass"] else "skipped", sid=sid,
                intro_ja=t["intro_ja"], intro_zh=t["intro_zh"], triage=triage_record(t))
        if t["pass"]:
            added.append({"title": c["title"], "fit": t["fit"]})
            if tally is not None:
                tally["added"] = len(added)
            report(f"入れました：{c['title']}（{c['author']}、{len(text):,} 字、改編に向く点 {t['fit']}/{len(QUESTIONS)}）")
        else:
            skipped.append({"title": c["title"], "reason": t["reason"]})
            if tally is not None:
                tally["skipped"] = len(skipped)
            report(f"見送り：{c['title']}（{t['reason']}）")
    _save_lens(lens)
    if not added and looked < n:
        report(f"条件の長さ（{min_chars:,}〜{max_chars:,} 字）の作品が {looked} 本しか見つかりませんでした（{fetched} 作品の本文を見ました）")
    return {"added": added, "skipped": skipped, "looked": looked}


def start(owner, **kw):
    """収集を裏で始める（画面から。1 度に 1 つ）。始めたら True"""
    with _lock:
        if _job.get("running"):
            return False
        _job.clear()
        _job.update(running=True, owner=owner, log=[], started=time.time(), want=kw.get("n", 5), added=0, skipped=0, looked=0, now="", error="")

    def say(msg):
        with _lock:
            _job["log"] = (_job.get("log") or [])[-40:] + [msg]

    def run():
        try:
            r = collect(owner, report=say, tally=_job, **kw)
            say(f"終わりました：入れた {len(r['added'])} 本・見送り {len(r['skipped'])} 本（{r['looked']} 作品を見ました）")
        except Exception as e:
            say(f"止まりました：{type(e).__name__}: {e}")
            _job["error"] = f"{type(e).__name__}: {e}"[:300]
        finally:
            with _lock:
                _job["running"] = False
                _job["ended"] = time.time()

    threading.Thread(target=run, daemon=True, name="collect").start()
    return True


# --- 毎日の自動の収集（候補）----------------------------------------------------------

def daily_settings():
    from . import config as C
    try:
        opts = json.loads(C.get("library.collect_opts") or "{}")
    except ValueError:
        opts = {}
    return {"per_day": int(C.get("library.daily_candidates") or 0), "on": bool(C.get("library.daily_on")), "owner": C.get("library.collect_owner") or "", "opts": opts if isinstance(opts, dict) else {}}


def set_daily_on(on, by=None):
    """毎日の自動の採集を入れる・止める（1 日の数は残す）"""
    from . import config as C
    C.put("library.daily_on", bool(on), by=by)


def save_daily(per_day, owner, opts, by=None):
    from . import config as C
    keep = dict(daily_settings()["opts"])                                 # 送られなかった条件（毎日の欄に無い「入れる本数」など）は前のまま
    keep.update({k: opts[k] for k in ("n", "origin", "kana", "min_chars", "max_chars") if k in (opts or {})})
    C.put("library.daily_candidates", max(0, min(50, int(per_day or 0))), by=by)
    C.put("library.collect_owner", owner or "", by=by)
    C.put("library.collect_opts", json.dumps(keep, ensure_ascii=False), by=by)


def today_added():
    """今日、候補に入れた数（自動・手動の収集のどちらも。簡易審査に合格したものだけ）"""
    day = P.now_iso()[:10]
    return DB.q("SELECT count(*) n FROM stories WHERE source LIKE 'aozora:%' AND status!='skipped' AND substr(created_at,1,10)=?", (day,))[0]["n"]


_daily_tried = {"day": None, "at": 0.0}


def daily_tick():
    """工場の見回りから呼ぶ：1 日に推す数に足りなければ、足りない分を裏で収集する（AI の上限などで止まったら 1 時間あけて試す）"""
    st = daily_settings()
    if not st["on"] or st["per_day"] <= 0 or not st["owner"] or status().get("running"):
        return False
    day = P.now_iso()[:10]
    if _daily_tried["day"] == day and time.time() - _daily_tried["at"] < 3600:
        return False
    need = st["per_day"] - today_added()
    if need <= 0:
        return False
    _daily_tried.update(day=day, at=time.time())
    o = st["opts"]
    return start(st["owner"], n=need, origin=o.get("origin", "jp"), kana=o.get("kana", "new"),
                 min_chars=int(o.get("min_chars") or 3000), max_chars=int(o.get("max_chars") or 60000))
