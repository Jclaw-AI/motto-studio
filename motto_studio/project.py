"""project.json の読み書き・検証・状態管理（単一の真実）"""
import hashlib
import json
import math
import os
import re
import shutil
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # リポジトリのルート
PROJECTS_DIR = Path(os.environ["MOTTO_PROJECTS_DIR"]).expanduser() if os.environ.get("MOTTO_PROJECTS_DIR") else ROOT / "projects"   # 作品の保存場所（環境変数で差し替え可。serve --mock は projects_mock/）
TEMPLATE = ROOT / "templates" / "example_project.json"  # 新規作品の雛形
ASSET_KINDS = ("characters", "locations", "props")      # 素材の種類
ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")               # 素材 id の形式
MENTION_RE = re.compile(r"@([a-z][a-z0-9_]*(?::[a-z][a-z0-9_]*)?)")   # プロンプト内の @id または @id:外見id
ON_SCREEN_JOINED_RE = re.compile(r"^([ \t]*(?:映る|On[- ]?screen|In frame)[ \t]*[:：][ \t]*(?:@[a-z][a-z0-9_]*(?::[a-z][a-z0-9_]*)?(?![a-z0-9_:])(?:[ \t]+alone)?[ \t]*(?:,|、|\band\b|&)?[ \t]*)+[.。]?)[ \t]*((?![@,、.。&(（]|and[ \t]+@|alone\b)\S.*)$", re.I | re.M)   # 「On screen: @a, @b. 本文…」と宣言と本文を 1 行に書いたもの（宣言の行は丸ごと送る文から外すので、本文が消えて「最初が引き」の作り直しが続いた）


ON_SCREEN_ALONE_RE = re.compile(r"^([ \t]*(?:映る|On[- ]?screen|In frame)[ \t]*[:：][^\n]*?)[ \t]*\n[ \t]*alone,?[ \t]*$", re.I | re.M)   # 分ける処理が読み込みのたびに効いて「alone,」だけの行ができた分を宣言の行に戻す


def split_on_screen(text):
    """「映る:」の宣言と同じ行に続く本文を次の行に分ける（宣言の行は @id だけにする）。何度かけても同じ結果"""
    if not text:
        return text
    text = ON_SCREEN_ALONE_RE.sub(lambda m: m.group(1) + " alone,", text)
    return ON_SCREEN_JOINED_RE.sub(lambda m: m.group(1).rstrip() + "\n" + m.group(2), text)
CJK_RE = re.compile(r"[぀-ヿ一-鿿]")   # ひらがな・カタカナ・漢字
QUOTED_RE = re.compile(r'"[^"]*"|「[^」]*」')          # 引用符で囲まれたセリフ部分


EDIT_LOCK = threading.RLock()                             # project.json の読み→書きを直列化する（画面の編集と生成スレッドで共有。同じプロセス内）
_flock_state = threading.local()                          # プロセス間ロックの再入用（同じスレッドが二重に取らない）


class _ProjectLock:
    """プロセス間ロック（fcntl.flock）。サーバーの保存とアシストが実行する CLI（verdict／sync-cuts）が**同じ名前の一時ファイル**に同時に書き、
    中身が混ざって project.json が壊れた（引用符が別の文字に化ける・末尾に余分な } が残る）。保存と読み→書きは、このロックの中で行う"""
    def __init__(self, slug):
        self.path = PROJECTS_DIR / slug / ".lock"
        self.fh = None

    def __enter__(self):
        depth = getattr(_flock_state, "depth", {})
        _flock_state.depth = depth
        if depth.get(self.path, 0) == 0:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.fh = open(self.path, "a+")
            try:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX)
            except (ImportError, OSError):
                pass                                          # ロックが使えない環境では従来どおり
        depth[self.path] = depth.get(self.path, 0) + 1
        return self

    def __exit__(self, *exc):
        depth = _flock_state.depth
        depth[self.path] -= 1
        if depth[self.path] == 0 and self.fh is not None:
            try:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
            except (ImportError, OSError):
                pass
            self.fh.close()
            self.fh = None


def prompt_sig(cut):
    """送る英語版プロンプト（prompt_en）の署名（sha1 の先頭 8 桁）。版・キューに残し、今のプロンプトの版があるかを見る"""
    return hashlib.sha1((cut.get("prompt_en") or "").strip().encode("utf-8")).hexdigest()[:8]


def gen_hint(cut):
    """生成ボタンを促すか：'none'＝プロンプトはあるが版もキューも無い／'changed'＝プロンプトを直した後の版もキューも無い／'ok'／None（プロンプト無し・英語版が古い）。
    プロンプトを更新したら、生成ボタンを光らせて生成を促す"""
    if not (cut.get("prompt_en") or "").strip() or cut.get("prompt_en_stale"):
        return None
    v = cut.get("video") or {}
    made = list(v.get("versions") or []) + [e for e in v.get("pending") or [] if e.get("status") in ("submitted", "waiting")]
    if not made:
        return "none"
    sigs = [x.get("src_sig") for x in made if x.get("src_sig")]
    if not sigs:                                                  # 署名を残す前の版しか無い → 促さない
        return "ok"
    return "ok" if prompt_sig(cut) in sigs else "changed"


_FRESH = threading.local()                                   # update_fresh の中の保存か（Film Studio のキャンバスを守る）


def update_fresh(slug, fn, touch=True):
    """最新の project.json を読み直し、fn(project) で書き換えて保存する（同時に動く生成スレッドや画面の編集・別プロセスの CLI を消さないため）。touch=False は更新日時を変えない"""
    with EDIT_LOCK, _ProjectLock(slug):
        pj = load(slug)
        fn(pj)
        _FRESH.on = True
        try:
            save(pj, touch=touch)
        finally:
            _FRESH.on = False
        return pj


def now_iso():
    return datetime.now().replace(microsecond=0).isoformat()  # 秒までの時刻文字列


# ----------------------------------------------------------------------
# 読み書き
# ----------------------------------------------------------------------

def project_path(slug):
    return PROJECTS_DIR / slug / "project.json"


def ensure_ids(project):
    """各カットに固定の id（8 文字）を付ける。生成ファイル名に使い、番号を振り直しても衝突しない"""
    import uuid
    changed = False
    for c in project.get("cuts", []):
        if not c.get("id"):
            c["id"] = uuid.uuid4().hex[:8]
            changed = True
    return changed


def cut_file_stem(cut):
    """絵コンテ・動画ファイルの名前の頭（例: cut_03_a1b2c3d4）"""
    return f"cut_{cut['n']:02d}_{cut.get('id') or 'x'}"


def load(slug):
    """slug の project.json を読む。無ければ FileNotFoundError"""
    path = project_path(slug)
    if not path.exists():
        raise FileNotFoundError(f"作品 '{slug}' が見つかりません")
    stamp = _file_stamp(path)                                 # 読んだ時点の印（形式の補完で保存する前に、その間に誰かが保存していないか見る）
    with open(path, encoding="utf-8") as f:
        try:
            pj = json.load(f)
        except json.JSONDecodeError as e:                   # 外部のスクリプトが壊した project.json。戻し方を添える
            bak = path.with_suffix(".json.bak")
            raise ValueError(f"作品 '{slug}' の project.json が壊れています（{e.msg}: {e.lineno} 行 {e.colno} 桁）。"
                             + (f" 直前の正常な写し {bak.name} があります（project.json と入れ替えると直前の状態に戻ります）" if bak.exists() else " アシストに『project.json の壊れた行を直して』と頼むか、手で直してください")) from e
    if (ensure_ids(pj) | migrate(pj)) and not is_read_only():   # 旧形式の作品には新しい項目の既定値を補う。管理者の「見るだけ」では保存しない
        with _ProjectLock(slug):
            if _file_stamp(path) == stamp:                # 読んだあとに別の保存があれば補った古い写しで上書きしない（次に読んだときに補う）。作品を作った直後に一覧の読み込みが雛形を保存し直すと、Shot の設定（studio など）が消える
                save(pj, touch=False)                     # 形式を補うだけ（人の編集ではない）なので更新日時は変えない
    return pj


def _file_stamp(path):
    """ファイルの印（更新時刻・大きさ・inode）。無ければ None"""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


SETTING_DEFAULTS = {                                        # 作品設定の新項目（雛形にも同じ値がある）
    "episode_mode": "single", "target_seconds": 60, "language": "ja", "age_rating": "all",
    "genres": [], "tropes": [], "tropes_note_ja": "",
    "assist_model": "", "assist_effort": "",                # 古い項目（アシストのモデルは管理画面の「AI」で決める）
    "assist_auto": False,                                   # 全自動モード：質問せず ★ おすすめで最後まで書き切る
    "auto_review": False,                                   # 動画の版ができたらアシストに「確認して」を自動で送る。廃止（項目だけ残す）
    "review_scope": "full",                                 # 版の確認の範囲：full＝11 観点（既定。lite では向き・話す人・位置・表情・テンポを見ないので、全部一発 OK になりやすい）／lite＝映る人・崩れ・セリフだけ・2 段
    "prompt_language": "en",                                 # モデルに送る言語（動画モデルの多くは英語推奨。画面の編集は日本語版 prompt_ja、送信は英語版 prompt_en）
    "speech_tempo": "normal",                               # セリフの話す速さ：normal（普通。既定）／brisk（少し速め）／slow
}
TOP_DEFAULTS = {"logline_ja": "", "promise_ja": "", "synopsis_ja": "", "world_ja": ""}
ASSET_TEXT_DEFAULTS = {"appearance_ja": "", "personality_ja": ""}   # personality_ja は人物だけが使う


_SPACE_RE = re.compile(r"\s+")
_CJK_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def _cjk_ratio(text):
    t = _SPACE_RE.sub("", text or "")                                      # 正規表現で数える（1 文字ずつの Python のループは読み込みのたびに重かった）
    return len(_CJK_RE.findall(t)) / len(t) if t else 0.0


def is_longform(project):
    """長編（30 分以上を 1 本で。章と幕で組み、16:9 で作る）"""
    return ((project or {}).get("settings") or {}).get("format") == "longform"


def is_short(project):
    """Shot（settings.studio == "short"）：チャットで頼むだけで脚本 → 素材 → 動画まで進め、通知は動画ができてから 1 回"""
    return bool(project) and ((project.get("settings") or {}).get("studio")) == "short"


def camera_lab(project):
    """映画の技法の辞典（camera-lab スキル）を使い、カメラの禁止を外す作品か。
    試験で比べて出来が良かったので全作品の既定にした（禁止も全部外す）。settings.camera_lab=False の作品だけ今までの決まり"""
    return (project.get("settings") or {}).get("camera_lab") is not False


ORIGINAL_FILE = "original/原作.md"                              # 原作の置き場所（作品のフォルダの中。アシストが Read で読める）
ORIGINAL_EP_SECONDS = 150                                       # 原作から作る作品の 1 話の長さの目安（秒）。既定は 2 分 30 秒（画面の ORIG_EP_SEC と同じ値）

EP_SECONDS_CHOICES = ((110, "1分30秒〜2分30秒"), (150, "2分30秒〜3分"))   # 作り始めるときに選べる 1 話の長さ（目安の秒, 画面の名前）。行の秒の合計の帯（LINE_BAND）は 110 → 114〜126 秒、150 → 156〜172 秒


def ep_seconds_choice(v):
    """画面で選んだ 1 話の長さ（EP_SECONDS_CHOICES のどれか）→ その秒。選択肢に無ければ None"""
    try:
        v = int(float(v))
    except (TypeError, ValueError):
        return None
    return v if v in [c[0] for c in EP_SECONDS_CHOICES] else None
ORIGINAL_MAX_CHARS = 2_000_000                                  # 原作の文字数の上限（長編小説 1 冊でも収まる量）


def is_original(project):
    """原作から AI 動画を作る Shot か（settings.from_original。筋・話の区切りは原作どおり、ジャンルは決めない）"""
    return is_short(project) and bool((project.get("settings") or {}).get("from_original"))


def is_concept(project):
    """構想から作る作品か（settings.from_concept。「原作から作る」と切り替える）。
    原作の欄に構想の文を置いた原作の作品として扱い（is_original も True）、フレームワークの原作の段（企画 → 原作）が原作を書いて原作の欄を書き換える"""
    return is_original(project) and bool((project.get("settings") or {}).get("from_concept"))


ADAPT_MODES = ("faithful", "core")                              # 原作の改編の幅：faithful＝原作どおり・core＝核を抜き出す（主な線を残して削る・人物を合わせる・見せ場を並べ直す。先に改編の層を作る）


def adapt_mode(project):
    """原作の作品の改編の幅（設定が無い作品は今までどおり faithful）"""
    v = (project.get("settings") or {}).get("adapt_mode")
    return v if v in ADAPT_MODES else "faithful"


def is_adapted(project):
    """核抽出で改編する原作の作品か（先に改編の大綱 drafts/original_outline.json を書いて点検する）"""
    return is_original(project) and adapt_mode(project) == "core"


ORIGINAL_READINGS_FILE = "original/読み.md"                     # 原作のルビから取った読みの一覧（セリフの読みを書くときに使う）
_AOZORA_HEAD_RE = re.compile(r"^-{20,}\n【テキスト中に現れる記号について】.*?^-{20,}\n", re.S | re.M)   # 青空文庫の冒頭の記号の説明
_AOZORA_FOOT_RE = re.compile(r"^\s*(?:［＃本文終わり］\s*)?\n*底本：.*\Z", re.S | re.M)   # 青空文庫の末尾の底本・入力・校正の情報
_GAIJI_RE = re.compile(r"※［＃「([^」]*)」、([^］]*)］")                     # 外字の注記（※［＃「牛＋建」、第3水準1-87-71］）
_NOTE_RE = re.compile(r"［＃[^］]*］")                                       # そのほかの注記（字下げ・見出し・傍点・改ページなど）
_KANA = r"ぁ-ゖァ-ヺー・ゝゞヽヾ"                                           # ルビに使うかな
_RUBY_BAR_RE = re.compile(r"[｜|]([^｜|《》\n]{1,30})《([^《》\n]{1,40})》")     # ｜漢字《かんじ》（始まりを｜で示すルビ。青空文庫・カクヨム・なろう）
_RUBY_RE = re.compile(r"([一-鿿㐀-䶿豈-﫿々〆〇ヵヶ仝\U00020000-\U0003FFFF]+)《([" + _KANA + r"]{1,40})》")   # 漢字の並び《かな》（｜の無いルビ）
_EMPH_RE = re.compile(r"《《([^《》\n]{1,60})》》")                          # カクヨムの傍点《《強調》》


def _gaiji_char(desc, code):
    """外字の注記を文字に直す（JIS X 0213 の面区点か U+XXXX。直せないときは説明の字を〔〕で残す）"""
    m = re.search(r"U\+([0-9A-Fa-f]{4,6})", code)
    if m:
        return chr(int(m.group(1), 16))
    m = re.search(r"([12])-(\d{1,2})-(\d{1,2})", code)                 # 面-区-点
    if m:
        p, r, c = (int(x) for x in m.groups())
        try:
            return (bytes([0xA0 + r, 0xA0 + c]) if p == 1 else bytes([0x8F, 0xA0 + r, 0xA0 + c])).decode("euc_jis_2004")
        except (UnicodeDecodeError, ValueError):
            pass
    return f"〔{desc}〕"


def _odoriji(m):
    """くの字点（／＼・濁点つきの ／″＼）を、前の 2 字の繰り返しに直す"""
    prev, voiced = m.group(1), bool(m.group(2))
    if not voiced:
        return prev + prev
    import unicodedata
    return prev + unicodedata.normalize("NFC", prev[0] + "゙") + prev[1:]


def clean_original(text):
    """原作の本文から、小説の文でない記号を外す（どんな形式のファイルでも、そのまま受け付けて制作に移れるように）。
    青空文庫（記号の説明・ルビ・注記・外字・くの字点・底本の情報）と、カクヨム・なろう（｜のルビ・《《傍点》》）の書き方を外す。本文の文字は変えない。
    返り値 (本文, 読み {語: よみ}, 直したことの一覧)。2 回通しても同じ（外す記号が残らないので）"""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
    notes = []
    text, k = _AOZORA_HEAD_RE.subn("", text)
    text2 = _AOZORA_FOOT_RE.sub("", text)
    if k or text2 != text:
        notes.append("青空文庫の記号の説明と底本の情報を外しました")
    text = text2
    gaiji = len(_GAIJI_RE.findall(text))
    text = _GAIJI_RE.sub(lambda m: _gaiji_char(m.group(1), m.group(2)), text)
    text = re.sub(r"／(″)?＼", lambda m: "\0" + (m.group(1) or "") + "\0", text)   # くの字点の印（前の 2 字は下で拾う）
    text = re.sub(r"(..)\0(″)?\0", _odoriji, text)
    text = text.replace("\0", "")
    notes_n = len(_NOTE_RE.findall(text))
    text = _NOTE_RE.sub("", text)
    readings = {}
    def keep(m):
        w, y = m.group(1), m.group(2)
        if re.fullmatch(f"[{_KANA}]+", y) and w != y:                   # 読みだけ控える（ルビが読みでない言葉のときは控えない）
            readings.setdefault(w, y)
        return w
    ruby = len(_RUBY_BAR_RE.findall(text))
    text = _RUBY_BAR_RE.sub(keep, text)
    emph = len(_EMPH_RE.findall(text))
    text = _EMPH_RE.sub(r"\1", text)
    ruby += len(_RUBY_RE.findall(text))
    text = _RUBY_RE.sub(keep, text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()                    # 外した跡の空行は 1 行にまとめる
    if ruby:
        notes.append(f"ルビ {ruby:,} か所を外しました（読みは控えてあります）")
    if gaiji:
        notes.append(f"外字 {gaiji:,} か所を文字に直しました")
    if notes_n or emph:
        notes.append(f"注記・傍点 {notes_n + emph:,} か所を外しました")
    return text, readings, notes


def read_original(data, name=""):
    """上げられた原作のファイル（バイト列）を本文にする（画面の「原作をアップロード」が使う）。
    zip なら中の一番大きい .txt、文字コードは UTF-8・Shift_JIS・EUC-JP・UTF-16 を判別する。返り値 {"name", "text", "readings", "notes"}"""
    import zipfile, io
    notes = []
    if data[:4] == b"PK\x03\x04":                                     # 青空文庫の zip
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            raise ValueError("zip のファイルを開けませんでした")
        txts = [i for i in zf.infolist() if i.filename.lower().endswith((".txt", ".md")) and not i.is_dir()]
        if not txts:
            raise ValueError("zip の中にテキストファイル（.txt）がありません")
        big = max(txts, key=lambda i: i.file_size)
        if big.file_size > 32 * 1024 * 1024:
            raise ValueError("zip の中のテキストが大きすぎます")
        data = zf.read(big)
        notes.append("zip の中のテキストを取り出しました")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text, enc = data.decode("utf-16"), "UTF-16"
    else:
        ok = []
        for codec, enc in (("utf-8-sig", ""), ("cp932", "Shift_JIS"), ("euc_jis_2004", "EUC-JP")):
            try:
                ok.append((data.decode(codec), enc))
            except UnicodeDecodeError:
                continue
            if not enc:                                                # UTF-8 で読めればそれで決まり
                break
        if not ok:
            raise ValueError("文字コードを判別できませんでした（UTF-8 か Shift_JIS で保存したテキストにしてください）")
        text, enc = min(ok, key=lambda t: len(re.findall(r"[｡-ﾟ�]", t[0])))   # Shift_JIS と EUC-JP の両方で読めたら、半角カナ（読み違えの跡）の少ない方
    if enc:
        notes.append(f"文字コード（{enc}）を直しました")
    text, readings, more = clean_original(text)
    if not text:
        raise ValueError("原作の本文が空です")
    return {"name": str(name or "原作")[:120], "text": text, "readings": readings, "notes": notes + more}


def save_original(project, name, text, readings=None):
    """原作の本文を作品のフォルダ（original/原作.md）に書き、project["original"] に名前と文字数を残す。保存（P.save）は呼ぶ側。
    本文は clean_original に通す（画面を通さずに来た本文も記号を外す）。ルビの読みは original/読み.md に書く"""
    text, found, _ = clean_original(text)
    readings = {**found, **{str(k): str(v) for k, v in (readings or {}).items() if k and v}}
    if not text:
        raise ValueError("原作の本文が空です")
    if len(text) > ORIGINAL_MAX_CHARS:
        raise ValueError(f"原作が長すぎます（{len(text):,} 字。{ORIGINAL_MAX_CHARS:,} 字まで）")
    f = PROJECTS_DIR / project["slug"] / ORIGINAL_FILE
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")                # 一時ファイルはプロセスごとの別名
    tmp.write_text(text + "\n", encoding="utf-8")
    os.replace(tmp, f)
    project["original"] = {"name": str(name or "原作")[:120], "file": ORIGINAL_FILE, "chars": len(text), "at": now_iso()}
    if readings:                                                       # ルビの読み（犍陀多 → かんだた など。原作に出てくる順）
        r = PROJECTS_DIR / project["slug"] / ORIGINAL_READINGS_FILE
        tmp = r.with_name(f"{r.name}.{os.getpid()}.tmp")
        tmp.write_text("# 原作のルビの読み（語 → よみ）\n\n" + "".join(f"- {w}：{y}\n" for w, y in readings.items()), encoding="utf-8")
        os.replace(tmp, r)
        project["original"]["readings"] = len(readings)
    return project


_TERM = "。！？!?"
_CLOSE = "」』）)】〉》"


def _sentence_end(src, stop, end):
    """範囲の最後の文の後ろを、その文の終わりまで伸ばす。最後の文がセリフの閉じで切れていても、続く地の文（「…」と云って、帰って来た。）を落とさない。
    前は段落の終わりまで伸ばしていたが、原作が 1 段落だと最初の話が全文を取り、次の話の範囲が見つからなくなった。
    文が 。！？で終わっていれば伸ばさない。。」などで閉じたときは、すぐ後ろが「と」「っ」「、」で続くときだけ伸ばす"""
    e = end.rstrip()
    tail = e.rstrip(_CLOSE)
    nxt = src[stop:stop + 1]
    if e and e[-1] in _TERM:
        return stop
    if e and e[-1] in _CLOSE and tail and tail[-1] in _TERM and nxt not in ("と", "っ", "、"):
        return stop
    if not nxt or nxt in "\n「『":
        return stop
    k = stop
    while k < len(src) and src[k] != "\n":
        if src[k] in _TERM:
            k += 1
            while k < len(src) and src[k] in _CLOSE:
                k += 1
            return k
        k += 1
    while k > stop and src[k - 1] in " \t　":
        k -= 1
    return k


def original_range(slug, ep_id, start, end):
    """原作から、話 ep_id の範囲（start の文から end の文まで）を一字も変えずに取り出し、その話の小説（drafts/novel_<話>.md）にする（AI に書き直させず原作をそのまま使う）。
    前の話の範囲の終わりより後ろから探す。返り値 {"chars", "skipped"}（skipped＝前の話の終わりとの間に飛ばした原作の字。空白だけなら空）"""
    start, end = (start or "").strip(), (end or "").strip()
    if not start or not end:
        raise ValueError("範囲の最初の文と最後の文を指定してください")
    src = (PROJECTS_DIR / slug / ORIGINAL_FILE).read_text(encoding="utf-8")
    pj = load(slug)
    eps = pj.get("episodes") or []
    ep = next((e for e in eps if e.get("id") == ep_id), None)
    if not ep:
        raise ValueError(f"話 {ep_id} がありません")
    prev = [e for e in eps if e.get("n", 0) < ep.get("n", 0) and e.get("original_range")]
    base = max((e["original_range"]["end"] for e in prev), default=0)   # 前の話の終わりより後ろだけを探す（同じ文が前にあっても取り違えない）
    i = src.find(start, base)
    if i < 0:
        raise ValueError(f"最初の文が、前の話の範囲より後ろの原作に見つかりません：{start[:40]}（原作の文を一字も変えずに写してください）")
    j = src.find(end, i)
    if j < 0:
        raise ValueError(f"最後の文が、最初の文より後ろの原作に見つかりません：{end[:40]}（原作の文を一字も変えずに写してください）")
    stop = _sentence_end(src, j + len(end), end)
    body = src[i:stop]
    f = PROJECTS_DIR / slug / "drafts" / f"novel_{ep_id}.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")                # 一時ファイルはプロセスごとの別名
    tmp.write_text(body + "\n", encoding="utf-8")
    os.replace(tmp, f)
    def put(p):
        e2 = next(x for x in p["episodes"] if x.get("id") == ep_id)
        e2["original_range"] = {"start": i, "end": stop, "chars": len(body)}
    update_fresh(slug, put)
    return {"chars": len(body), "skipped": src[base:i].strip()}


ORIGINAL_PART_CHARS = 20_000                                    # 原作を分けて読む 1 部の字数の目安（段落の境で切る。長さを問わず同じ流れ）
ORIGINAL_PLAN_FILE = "drafts/original_plan.md"                  # 読み解きと全話の地図（脚本段階の AI が抜き書きから書く。話ごとに「## 第N話」の見出し）
_PLAN_HEAD_RE = re.compile(r"^##\s*第\s*(\d+)\s*話", re.M)      # 地図の話の見出し


CHAPTER_CUT_FROM = 0.6                                           # 部の字数の目安のこの割合を過ぎてから章の見出しが来たら、そこで切る
_CHAPTER_RE = re.compile(r"^\s*(?:第\s*[0-9０-９一二三四五六七八九十百千〇零两]+\s*[章回話節部幕編]|[一二三四五六七八九十百]+|[0-9０-９]{1,3}|[（(]?[一二三四五六七八九十]+[）)]|[上中下][之の]?巻?|序章?|終章|プロローグ|エピローグ|[IVX]{1,5})(?:[\s　.．、:：].{0,30})?\s*$")


def is_chapter_heading(line):
    """原作の章の見出しらしい短い独立の行か（第一章／一／（三）／序／終章 など。30 字を超える行は本文として扱う）"""
    s = (line or "").strip()
    return bool(s) and len(s) <= 34 and not s.endswith(("。", "」", "』")) and bool(_CHAPTER_RE.match(s))


def original_parts(slug):
    """原作を、約 ORIGINAL_PART_CHARS 字ごとに段落（行）の境で分けた部の一覧：[{k, offset（1 から数えた行）, limit（行数）, chars}]。
    アシストは Read の offset・limit でその部だけを読む（短い原作は 1 部）"""
    f = PROJECTS_DIR / slug / ORIGINAL_FILE
    if not f.exists():
        return []
    lines = f.read_text(encoding="utf-8").splitlines()
    parts, start, chars = [], 0, 0
    for i, ln in enumerate(lines):
        if chars >= ORIGINAL_PART_CHARS * CHAPTER_CUT_FROM and i > start and is_chapter_heading(ln):   # 章の見出しが近ければ、その前で切る（章の途中で部を分けない）
            parts.append({"k": len(parts) + 1, "offset": start + 1, "limit": i - start, "chars": chars})
            start, chars = i, 0
        chars += len(ln) + 1
        if chars >= ORIGINAL_PART_CHARS and i + 1 < len(lines):
            parts.append({"k": len(parts) + 1, "offset": start + 1, "limit": i + 1 - start, "chars": chars})
            start, chars = i + 1, 0
    if chars or not parts:
        parts.append({"k": len(parts) + 1, "offset": start + 1, "limit": len(lines) - start, "chars": chars})
    return parts


def original_text(slug):
    """原作の本文（無ければ空）"""
    try:
        return (PROJECTS_DIR / slug / ORIGINAL_FILE).read_text(encoding="utf-8")
    except OSError:
        return ""


def original_notes_file(slug, k):
    """第 k 部の抜き書き（出来事の一覧と始まる文・人物の出入り・そのまま映らない地の文・型の手がかり）"""
    return PROJECTS_DIR / slug / "drafts" / f"original_notes_{int(k)}.md"


def original_plan_file(slug):
    return PROJECTS_DIR / slug / ORIGINAL_PLAN_FILE


def original_plan_section(slug, n, around=1):
    """地図から第 n 話の節（前後 around 話も）と、冒頭の読み解き（最初の見出しまで）を返す。100 話でも渡す量を小さく保つ。地図が無ければ空"""
    f = original_plan_file(slug)
    if not f.exists():
        return ""
    s = f.read_text(encoding="utf-8")
    from . import outline as OL                                       # 核抽出の作品：改編の大綱の要点とこの話の見せ場も添える
    o = OL.load(slug)
    adapt = [OL.brief(o), OL.episode_brief(o, int(n))] if o else []
    heads = list(_PLAN_HEAD_RE.finditer(s))
    if not heads:
        return "\n\n".join(x for x in [s.strip()] + adapt if x)
    out = [s[:heads[0].start()].strip()] + adapt
    for i, m in enumerate(heads):
        if abs(int(m.group(1)) - int(n)) <= around:
            end = heads[i + 1].start() if i + 1 < len(heads) else len(s)
            out.append(s[m.start():end].strip())
    return "\n\n".join(x for x in out if x)


SCENE_SEC_LINE, SCENE_SEC_ACTION = 0.19, 0.04                    # 組んだ場面の字数 → ビートの予定秒（セリフ 1 字・ト書き 1 字）。原作の作品 39 話で実測（±20% に 34 話・最大の外れ 28%。原作の文の字数からは 24 話・最大 90%） → テンポを詰めた（余白 0.5 秒・無言の点検）あとの 4 話で、ビートにした長さは見積もりの 0.70〜0.82 倍（平均 0.77）、完成の動画はその約 1.06 倍だったので、両方に 0.8 を掛けた（4 話だけの値。話が増えたら測り直す）
DIVIDE_MIN = 0.8                                                  # 割った話は 1 話の長さのこの倍より短くしない（割った話の長さを見ないと、54〜90 秒の話ができる）
DIVIDE_OVER = 1.2                                                # 組んだ場面の目安の秒が 1 話の長さのこの倍を超えたら、話を割る


def scenes_seconds(scenes):
    """組んだ場面（episodes[].scenes）の長さの目安（秒）。読み・行の秒を書く前でも数えられる"""
    ls = [l for sc in scenes or [] for l in sc.get("lines") or []]
    return round(sum(len(l.get("text") or "") * (SCENE_SEC_LINE if l.get("kind") == "line" else SCENE_SEC_ACTION) for l in ls), 1)


def divide_need(project, ep):
    """原作から作る作品で、組んだ場面が 1 話の長さを大きく超えていて、まだ割るかどうかを決めていない話か（ビートのある話は割らない）。
    返り値 (目安の秒, 1 話の長さ) か None。制作段階で伸びるので、1 話に詰め込まず適切に割る"""
    if not is_original(project) or length_free(project) or not ep or ep.get("divide") or not ep.get("scenes"):
        return None
    if not ep.get("original_range"):                               # 脚本を書いた話は割らない・合わせない：量は脚本で合わせ、長さの関門で確かめる
        return None
    if any(c.get("episode") == ep.get("id") for c in project.get("cuts") or []):
        return None
    target = float((project.get("settings") or {}).get("target_seconds") or 120)
    est = scenes_seconds(ep["scenes"])
    return (est, target) if est > target * max(DIVIDE_OVER, 2 * DIVIDE_MIN) else None   # 割ってもどの話も DIVIDE_MIN 以上になる長さのときだけ割る（それより短ければ 1 話のまま）


FINISH_BAND = (1.0, 1.2)                                         # 原作の作品の完成の長さ ÷ 1 話の長さ（2 分 30 秒なら 150〜180 秒。全作品に当てる）
LINE_BAND = (1.04, 1.147)                                        # 行の秒の合計 ÷ 1 話の長さ（2 分 30 秒なら 156〜172 秒）。完成 ÷ 行の秒は 0.98〜1.03（4 本の実測）なので、完成が FINISH_BAND に入るように余裕を見た値
LINE_FIX_FAR = 0.1                                               # 行の秒の合計が帯からこの割合を超えて外れたら、秒の調整では直さず脚本を書き直す（〔案〕）


def length_band(project):
    """原作の作品の、行の秒の合計の帯 (下限, 上限)。長さを決めない作品・原作でない作品は None。倍率と 1 話の目安の秒は FW の limits.line_band・episode_seconds（書かなければ LINE_BAND・ORIGINAL_EP_SECONDS）"""
    if not is_original(project) or length_free(project):
        return None
    from . import framework as _FW
    band = _FW.limit(project, "line_band", LINE_BAND)
    t = float((project.get("settings") or {}).get("target_seconds") or _FW.limit(project, "episode_seconds", ORIGINAL_EP_SECONDS))
    return (round(t * float(band[0]), 1), round(t * float(band[1]), 1))


def ep_line_total(ep):
    """話の行の秒の合計（行に秒が書かれていればそれ、無ければ目安）"""
    return round(sum(line_seconds(l) for sc in ep.get("scenes") or [] for l in sc.get("lines") or []), 1)


def length_issue(project, ep):
    """原作の作品の話の行の秒の合計が帯の外か。外なら (合計, 下限, 上限, 遠い＝秒では直せない)、中か対象外なら None"""
    band = length_band(project)
    if not band or not ep:
        return None
    total = ep_line_total(ep)
    lo, hi = band
    if lo <= total <= hi:
        return None
    far = total > hi * (1 + LINE_FIX_FAR) or total < lo * (1 - LINE_FIX_FAR)
    return (total, lo, hi, far)


MERGE_UNDER = 0.7                                                # 組んだ場面の目安の秒が 1 話の長さのこの倍に届かない話は、次の話と合わせるかを決める（まとまりを優先し、時間もできれば 1 話の長さ前後に）


def merge_need(project, ep):
    """原作から作る作品で、組んだ場面が 1 話の長さに大きく届かず、次の話（まだ場面を組んでいない）と合わせるかどうかを決めていない話か。
    返り値 (目安の秒, 1 話の長さ, 次の話) か None。ビートのある話・最後の話・次の話がもう作り始めてある話は合わせない"""
    if not is_original(project) or length_free(project) or not ep or ep.get("merge") or not ep.get("scenes"):
        return None
    if not ep.get("original_range"):                               # 脚本を書いた話は割らない・合わせない：量は脚本で合わせ、長さの関門で確かめる
        return None
    cuts = project.get("cuts") or []
    if any(c.get("episode") == ep.get("id") for c in cuts):
        return None
    eps = project.get("episodes") or []
    i = next((k for k, e in enumerate(eps) if e.get("id") == ep.get("id")), None)
    nxt = eps[i + 1] if i is not None and i + 1 < len(eps) else None
    if not nxt or nxt.get("scenes") or any(c.get("episode") == nxt.get("id") for c in cuts):
        return None
    target = float((project.get("settings") or {}).get("target_seconds") or 120)
    est = scenes_seconds(ep["scenes"])
    return (est, target, nxt) if est < target * MERGE_UNDER else None


def length_free(project):
    """1 話の長さを決めない作品か：settings.length_free の作品だけ（前から作ってある作品も、これから書く話は長さを決める）。
    ほかは選んだ長さ（target_seconds）に、出来事の量を書く前に合わせる（指定の長さの前後 20%。制限なしでは 1 話が約 8 分になった。前は書いたあとに削って雑になった）"""
    return bool((project.get("settings") or {}).get("length_free"))


def is_flow2(project):
    """新しい流れ（脚本段階 → 話が伝わるかのテスト → 制作段階）の作品か。新しく作る Shot に settings.flow = 2 が付く。印の無い作品は今までの流れ"""
    return is_short(project) and (project.get("settings") or {}).get("flow") == 2


SHOT_BEAT_MAX = 10                                                     # Shot の 1 ビートの最長（多くの動画モデルの上限にそろえ、同じ脚本をどのモデルでも作れるように）


def beat_max_seconds(project, ep=None):
    """脚本で使う 1 ビートの最長の秒。新しい流れの Shot で、まだ動画を作っていない話は SHOT_BEAT_MAX まで。
    作り終えた話・ほかの作品は動画生成モデルの最長のまま（作り直しで頼む秒は models.cut_seconds がモデルの最長で決める）"""
    from . import models as _M
    from . import framework as _FW
    hi = _M.video_model(project).max_seconds
    if not is_flow2(project):
        return hi
    if ep is not None and any(c.get("episode") == ep.get("id") and (c.get("video") or {}).get("versions") for c in project.get("cuts", [])):
        return hi                                                      # 作り終えた話（validate の「まだ動画を作っていない話」と同じ判定）
    fw = _FW.beat_range(project)                                       # FW の limits.beat_seconds（モデルの最長より長くはしない）
    own = (project.get("settings") or {}).get("beat_max")              # 作品が決めた 1 ビートの最長（フレームワークによっては 15 秒）
    return min(hi, float(own) if own else fw[1] if fw else SHOT_BEAT_MAX)


def beat_min_seconds(project, model_lo):
    """脚本で使う 1 ビートの最短の秒。model_lo＝呼ぶ所の今の最短（動画生成モデルの最短）。FW の limits.beat_seconds があれば、その最短（モデルの最短より短くはしない）"""
    from . import framework as _FW
    fw = _FW.beat_range(project)
    return max(float(model_lo), fw[0]) if fw else float(model_lo)


def script_only_eps(project):
    """新しい流れで、まだ制作の準備をしていない話（ビートの無い話）の id。脚本段階の話には、読み・英訳・演技の欄・ビートを求めない"""
    if not is_flow2(project):
        return set()
    have = {c.get("episode") for c in project.get("cuts") or [] if not c.get("orphan")}
    return {e["id"] for e in project.get("episodes") or [] if e["id"] not in have}


def used_asset_ids(project):
    """ビートで使っている素材の id（外見 id は親の id も）"""
    out = set()
    for c in project.get("cuts") or []:
        for r in list(c.get("characters") or []) + list(c.get("props") or []) + ([c["location"]] if c.get("location") else []):
            r = str(r).lstrip("@")
            out.add(r)
            out.add(r.split(":")[0])
    return out


SHORT_PHASES = ("script", "assets", "prompts", "video", "done", "finished", "stopped")   # 画面の段階バー（順）。finished＝「完成」で 1 本に書き出した


def short_finished_at(project, ep_id=None):
    """Shot の「完成」（1 本に書き出した印）の時刻。話ごと（project["short_finished"][ep_id]）。
    以前の 1 話だけの作品の short_finished_at は 1 話目の印として読む。ep_id が無ければ、動画のある話がすべて完成したときの最後の時刻"""
    eps = project.get("episodes") or []
    first = eps[0]["id"] if eps else None
    if ep_id is None:
        mine = [e["id"] for e in eps if any(c.get("episode") == e["id"] for c in project.get("cuts") or [])]
        vals = [short_finished_at(project, e) for e in mine]
        return max(vals) if vals and all(vals) else (project.get("short_finished_at") if not mine else None)
    return (project.get("short_finished") or {}).get(ep_id) or (project.get("short_finished_at") if ep_id == first else None)


def short_progress(project, ep_id=None):
    """Motto Studio Shot の進み具合（一覧のカードと作品の画面で同じものを出す）。ep_id を渡すとその話だけ。
    phase: script（脚本を書いている）／assets（素材の画像）／prompts（生成プロンプト）／video（動画）／done（できた）／stopped（止まった・要確認）"""
    eps = project.get("episodes") or []
    first = eps[0]["id"] if eps else None
    allcuts = project.get("cuts") or []
    cuts = [c for c in allcuts if c.get("episode") == ep_id] if ep_id else allcuts
    ap = project.get("autopilot") or {}
    u = project.get("unattended") or {}
    ap_eps, ap_i = list(ap.get("eps") or []), int(ap.get("i") or 0)
    ap_cur = ap_eps[ap_i] if ap_i < len(ap_eps) else None
    mine_ap = bool(ap.get("active")) and (ep_id is None or ap_cur == ep_id)          # 全自動がこの話を進めている
    queued = bool(ap.get("active")) and bool(ep_id) and ep_id in ap_eps[ap_i + 1:]   # このあと進める話（順番待ち）
    processed = bool(ep_id) and (ep_id in ap_eps[:ap_i] or (ap.get("stage") == "done" and ep_id in ap_eps))   # 全自動が済ませた話
    u_mine = bool(u.get("active")) and (ep_id is None or u.get("ep") == ep_id)
    total = len(cuts)
    done = sum(1 for c in cuts if selected_version(c, "video") is not None)
    gave = sum(1 for st in (u.get("cuts") or {}).values() if st.get("status") == "gave_up") if (ep_id is None or u.get("ep") == ep_id) else 0
    sf = project.get("short_fix") or {}
    fin_at = short_finished_at(project, ep_id)
    missing = 0                                                     # 何も動いていないのに動画が無いビートの数（止まりました の説明）
    if sf.get("active") and (ep_id is None or (sf.get("ep") or first) == ep_id):
        phase = "fixing"
    elif mine_ap:
        if not cuts:
            phase = "script"
        elif ap.get("stage") == "generating" or u_mine:
            phase = "video"
        elif any(not (c.get("prompt_en") or "").strip() for c in cuts):
            phase = "prompts"
        else:
            phase = "assets"
    elif queued:                                                    # 前の話を作っている：この話はまだ（脚本があれば生成プロンプト待ち）
        phase = "script" if not cuts else "prompts"
    elif ap.get("stage") == "stopped" and (ep_id is None or ap_cur == ep_id):
        phase = "stopped"
    elif ((ep_id is None and ap.get("stage") == "done") or processed) and cuts:   # 一括生成まで終わった（あきらめたビートがあっても「できた」。要確認の印は gave_up で）
        phase = "finished" if fin_at else "done"
    elif cuts and done >= total:
        phase = "finished" if fin_at else "done"
    elif not cuts:
        phase = "script"
    elif done and any(e.get("status") in ("submitted", "waiting") for c in cuts for e in c["video"].get("pending") or []):   # 1 本ずつ作っている最中（送った・順番待ちの動画がある）
        phase = "video"
    elif done:                                                      # 何も動いていないのに動画のないビートが残っている：「生成中」と出さない（状態を正確に出す）
        phase, missing = "stopped", total - done
    else:
        phase = "prompts"
    note = ""
    if phase == "stopped":
        note = f"動画のないビートが {missing} 本あります" if missing else ap.get("reason")   # 訳は locales/text.*.json
    return {"phase": phase, "beats_total": total, "beats_done": done, "gave_up": gave,
            "note": note, "started_at": ap.get("started_at") or project.get("created_at"),
            "finished_at": fin_at}


def aspect_of(project):
    """動画の比率（ショートは 9:16、長編は 16:9）"""
    a = ((project or {}).get("settings") or {}).get("aspect_ratio") or "9:16"
    return a if a in ("9:16", "16:9") else "9:16"


def ep_word(project):
    """話の呼び方（長編は「章」、Film Studio は「シーン」）"""
    if ((project or {}).get("settings") or {}).get("studio") == "film":
        return "シーン"
    return "章" if is_longform(project) else "話"


def ep_name(project, n):
    """話の名前：「第 3 話」「第 3 章」、Film Studio は「シーン 3」"""
    return f"シーン {n}" if ((project or {}).get("settings") or {}).get("studio") == "film" else f"第 {n} {ep_word(project)}"


def scene_word(project):
    """話の中のシーンの呼び方（Film Studio は話を「シーン」と呼ぶので、中は「場面」）"""
    return "場面" if ((project or {}).get("settings") or {}).get("studio") == "film" else "シーン"


def _Mm_enabled():
    from . import models as _Mm
    return _Mm.ENABLED_VIDEO_MODELS


def _migrate_video_queue(project):
    """旧形式（1 ビート 1 つの送信中 status/request_id/progress）を video.pending[] のキューに移す"""
    import uuid as _uuid
    for c in project.get("cuts", []):
        v = c.get("video") or {}
        v.setdefault("pending", [])
        if v.get("status") == "submitted" and v.get("request_id"):
            v["pending"].append({"id": _uuid.uuid4().hex[:8], "status": "submitted", "endpoint": v.get("endpoint"), "request_id": v["request_id"],
                                 "submitted_at": v.get("submitted_at"), "model": v.get("pending_model") or project.get("settings", {}).get("video_model"),
                                 "seconds": v.get("pending_seconds"), "resolution": v.get("pending_resolution"), "prompt_sent": v.get("pending_prompt", ""),
                                 "attempts": v.get("attempts", 1), "error": None,
                                 "progress": v.get("progress") or {"started_at": __import__("time").time(), "stage": "queued", "position": None, "expected": None}})
            v["request_id"] = None
            v.pop("progress", None)
            for k in ("pending_prompt", "pending_model", "pending_seconds", "pending_resolution"):
                v.pop(k, None)
        if "versions" in v:
            refresh_video_status(c)


def _backfill_src_sig(project):
    """署名（src_sig）を残す前の版しか無いビートは、最新の版を「今のプロンプトで作った」とみなして署名を補う。
    以後プロンプトを直せば生成ボタンが光る（補わないと既存の作品では光らない）"""
    done = False
    for c in project.get("cuts", []):
        vs = (c.get("video") or {}).get("versions") or []
        if vs and (c.get("prompt_en") or "").strip() and not any(v.get("src_sig") for v in vs):
            vs[-1]["src_sig"] = prompt_sig(c)
            done = True
    return done                                               # True を返して保存させる（返していなかったので毎回やり直しになり、常に「変わっていない」判定＝光らなかった）


VIDEO_DEFAULT = {"status": "pending", "versions": [], "selected": None, "dirty": False, "pending": []}   # カットの動画の欄の最低限（migrate が欠けを補う）
BOARD_DEFAULT = {"status": "pending", "versions": [], "selected": None, "dirty": False}                  # カットの絵コンテの欄の最低限


FW_MOVED = {}                                                                     # 作っている作品を新しい版へ移すフレームワーク（古い版 → 新しい版）


def migrate(project):
    """古い project.json に新しい項目を補う。変えたら True"""
    changed = _migrate_video_queue(project) or False
    for c in project.get("cuts") or []:                              # 動画・絵コンテの欄の欠けを既定値で補う（試験の写しで video を {} にした作品で、全自動が KeyError で止まり続けた。欄が欠けた作品でも止まらない）
        for k, base in (("video", VIDEO_DEFAULT), ("board", BOARD_DEFAULT)):
            v = c.get(k)
            if not isinstance(v, dict):
                c[k] = json.loads(json.dumps(base)); changed = True
            elif any(x not in v for x in base):
                for x, d in base.items():
                    v.setdefault(x, json.loads(json.dumps(d)))
                changed = True
    st0 = project.setdefault("settings", {})
    if st0.get("beat_labels") != 2:                                     # 表示の番号。ビートは話ごとの番号で付け直す（開発中に通し番号で付けた分を直す）
        for c in project.get("cuts") or []:
            c.pop("label", None)
        st0["beat_labels"] = 2
    if any(not x.get("label") for k in ("episodes", "cuts") for x in project.get(k) or []):
        assign_labels(project)
        changed = True
    st = project.setdefault("settings", {})
    if st.get("framework") in FW_MOVED:                                # 作っている作品を新しい版へ移す（移す版があるときだけ）
        st["framework"] = FW_MOVED[st["framework"]]; changed = True
    for c in project.get("cuts") or []:                              # 映る: と本文が 1 行のプロンプトを 2 行に（送る文・映る人の判定・点検がみな正しい形を読む）
        for k in ("prompt_en", "prompt_ja"):
            if c.get(k) and (ON_SCREEN_JOINED_RE.search(c[k]) or ON_SCREEN_ALONE_RE.search(c[k])):
                c[k] = split_on_screen(c[k]); changed = True
    for ep in project.get("episodes") or []:                          # 反転の型の旧名を新しい名前に
        if ep.get("twist") in TWIST_ALIAS:
            ep["twist"] = TWIST_ALIAS[ep["twist"]]; changed = True
    changed = _backfill_src_sig(project) or changed
    for c in project.get("cuts", []):                          # 「映る:」の宣言があるビートは参照をそれに合わせる（アシストが直接書いたプロンプトにも効く）
        if c.get("prompt_en") or c.get("prompt_ja"):
            before = (list(c.get("characters") or []), list(c.get("props") or []), c.get("refs_source"), bool(c.get("refs_manual")))
            if apply_on_screen(project, c) and before != (c["characters"], c["props"], c["refs_source"], False):
                changed = True
    if (project.get("settings") or {}).get("prompt_language") not in (None, "en"):   # 送る文は英語だけ
        project["settings"]["prompt_language"] = "en"
        changed = True
    from . import models as _Mm
    _vm = (project.get("settings") or {}).get("video_model")
    if _vm and _vm not in _Mm.ENABLED_VIDEO_MODELS:              # 選べない動画モデルの作品は既定に寄せる（元の値は残す）
        project["settings"]["video_model_prev"] = _vm
        project["settings"]["video_model"] = _Mm.enabled_video_model_key(_vm)
        changed = True
    for c in project.get("cuts", []):                          # 日本語の本文（prompt_ja）と送信用の英語版（prompt_en）を分けた
        if "prompt_ja" not in c:
            c["prompt_ja"] = ""
            changed = True
        if not c.get("prompt_ja") and _cjk_ratio(c.get("prompt_en", "")) > 0.3:   # 日本語で書かれた本文が prompt_en に入っている → 日本語版へ移す
            c["prompt_ja"], c["prompt_en"], c["prompt_en_stale"] = c["prompt_en"], "", False
            changed = True
    for k, v in SETTING_DEFAULTS.items():
        if k not in project.setdefault("settings", {}):
            project["settings"][k] = json.loads(json.dumps(v))
            changed = True
    for k, v in TOP_DEFAULTS.items():
        if k not in project:
            project[k] = v
            changed = True
    if "art_style" not in project.setdefault("style", {}):
        project["style"]["art_style"] = "cinematic"
        changed = True
    if "episodes" not in project:
        script = PROJECTS_DIR / project["slug"] / "script.md"
        project["episodes"] = [new_episode(project, 1, script_md=script.read_text(encoding="utf-8") if script.exists() else "")]
        changed = True
    names = {a.get("name_ja"): a.get("name_ja") for k in ASSET_KINDS for a in project.get("assets", {}).get(k, [])}
    for ep in project.get("episodes", []):
        if "scenes" not in ep:
            ep["scenes"] = []
            changed = True
        if not ep["scenes"] and (ep.get("script_md") or "").strip():          # 旧形式の本文だけある話はシーン構造に変換する（本文は残す）
            ep["scenes"] = scenes_from_markdown(ep["script_md"], float(project.get("settings", {}).get("cut_seconds") or 15), names)
            changed = bool(ep["scenes"])
    for k in ASSET_KINDS:
        for a in project.get("assets", {}).get(k, []):
            if "appearance_ja" not in a:
                a["appearance_ja"] = ""
                changed = True
            if k == "characters" and "personality_ja" not in a:
                a["personality_ja"] = ""
                changed = True
    return changed


def new_episode(project, n, title_ja="", summary_ja="", script_md=""):
    """エピソード 1 件。scenes が脚本本体（シーン→行→秒数、ショット区切り）。script_md は旧形式（Markdown 本文）"""
    return {"id": f"ep{n}", "n": n, "title_ja": title_ja, "summary_ja": summary_ja, "script_md": script_md, "scenes": []}


SCENE_HEAD_RE = re.compile(r"^##\s*シーン\s*(\d+)\s*[　 ]*(.*?)\s*(?:[（(]([^（()）]*?)(?:／|/)?\s*約?\s*(\d+)\s*秒[)）])?\s*$")   # ## シーン 1　場所（ビート／約 6 秒）
LINE_RE = re.compile(r"^\*\*(.+?)\*\*\s*[「『](.*)[」』]\s*$")                    # **名前**「セリフ」
SPEECH_PAD = float(os.environ.get("MOTTO_SPEECH_PAD") or 0.5)   # セリフの秒の見込みに足すゆとり（話し始めの間・話す速さのぶれ。手本の縦型ドラマの余白は約 0.2 秒。切れる版が増えたら 0.7 へ）。環境変数 MOTTO_SPEECH_PAD で変えられる
SPEECH_CPS = 7.5                                             # 速さの指定が無い行の話す速さ（読みの拍/秒。行ごとの「平静」と同じ。日常会話 6.6〜8）
NARRATOR = "ナレーション"                                     # 画面外の語り（音声で読み上げる話者名。素材ではない）
TELOP_RE = re.compile(r"^[（(]テロップ[)）]\s*[「『](.*)[」』]\s*$")                  # （テロップ）「…」


def scenes_from_markdown(md, cut_limit=15, name_map=None):
    """旧形式の脚本本文（Markdown）をシーン構造に変換する（秒数は見出しの「約 N 秒」を行に配分。無ければ文字数から推定）"""
    scenes, cur, prev_loc = [], None, ""
    name_map = name_map or {}
    for raw in (md or "").splitlines():
        t = raw.strip()
        if not t or t.startswith("# ") or t.startswith("合計"):
            continue
        m = SCENE_HEAD_RE.match(t)
        if m:
            loc = m.group(2) or ""
            if loc == "同" or loc.startswith("同・") or loc.startswith("同 "):    # 「同・レジ前」＝直前と同じ場所
                loc = prev_loc or loc.lstrip("同・ ")
            prev_loc = loc or prev_loc
            night = any(w in (loc + md[:200]) for w in ("深夜", "夜", "真夜中"))
            ext = any(w in loc for w in ("屋上", "公園", "路上", "外", "海", "河", "駅前", "道"))
            cur = {"id": f"s{len(scenes)+1}", "location": loc, "setting": ("EXT " if ext else "INT ") + ("NIGHT" if night else "DAY"),
                   "title": (m.group(3) or "").strip(), "cast": [], "story": "", "lines": [], "shot_breaks": [], "_sec": int(m.group(4)) if m.group(4) else None}
            scenes.append(cur)
            continue
        if cur is None:
            cur = {"id": "s1", "location": "", "setting": "INT DAY", "title": "", "cast": [], "story": "", "lines": [], "shot_breaks": [], "_sec": None}
            scenes.append(cur)
        m = TELOP_RE.match(t)
        if m:
            cur["lines"].append({"kind": "line", "char": "テロップ", "direction": "", "text": m.group(1), "sec": 0})
            continue
        m = LINE_RE.match(t)
        if m:
            name = name_map.get(m.group(1), m.group(1))
            cur["lines"].append({"kind": "line", "char": name, "direction": "", "text": m.group(2), "sec": 0})
            if name not in cur["cast"]:
                cur["cast"].append(name)
            continue
        cur["lines"].append({"kind": "action", "text": t, "sec": 0})
        if not cur["story"]:
            cur["story"] = t
    for sc in scenes:
        weights = [max(1.0, len(l["text"]) / SPEECH_CPS + 0.6) if l["kind"] == "line" else max(1.5, min(4.0, len(l["text"]) / 12)) for l in sc["lines"]]
        total = sc.pop("_sec") or round(sum(weights))
        if weights:
            k = total / sum(weights)
            secs = [max(1, round(w * k)) for w in weights]
            diff = total - sum(secs)                                # 丸め誤差は一番長い行で吸収する
            secs[max(range(len(secs)), key=lambda i: secs[i])] += diff
            for l, sec in zip(sc["lines"], secs):
                l["sec"] = max(1, sec)
        acc = 0                                                     # 上限を超えないようにショットを区切る
        for i, l in enumerate(sc["lines"]):
            if acc and acc + l["sec"] > cut_limit:
                sc["shot_breaks"].append(i)
                acc = 0
            acc += l["sec"]
    return scenes


def episode_has_script(ep):
    return bool(ep.get("scenes")) or bool((ep.get("script_md") or "").strip())


ACTION_SECONDS = [                                            # ト書きの秒数の目安（動作の種類で決める）
    (("歩", "近づ", "近寄", "入って", "入る", "出て", "出る", "去", "駆け", "走", "回り込", "向かう", "進む", "戻る", "離れ", "追い", "階段", "ドアを"), 2.5),   # 移動・出入り（3.0→2.5。動きの無い待ちのカットが長くなっていた）
    (("立ち上", "座", "振り向", "振り返", "乗り出", "しゃがみ", "抱", "倒れ", "崩れ", "腰を折", "頭を下げ", "深く", "ひざ", "起き上", "背を向"), 1.5),   # 体全体（2.0→1.5。「立つ」は動作でなく様子なので外した）
    (("置", "取", "渡", "差し出", "開", "閉", "叩", "投げ", "つか", "握", "触", "拾", "しまう", "押し", "引き", "指さ", "突き", "はら", "めくる", "手に"), 1.2),   # 手と物（1.5→1.2）
    (("見", "目", "視線", "息", "唇", "眉", "口", "頬", "うなず", "首", "微笑", "笑", "涙", "顔", "にらむ", "睨"), 0.8),                                   # 顔・視線・呼吸（1.0→0.8）
]
_SPEECH_STRIP_RE = re.compile(r"[\s、。！？!?「」『』（）()…—―\-・,\.《》〈〉]")


def speech_cps(project=None):
    """作品の動画生成モデルが話す速さ（読みの拍/秒）。FW の limits.speech.rate があればそれ（framework の SPEECH_RATE と一緒に効く）、モデルに実測の値があればそれ（models.Model.speech_cps）、
    どちらも無ければ 0（行ごとの速さ TEMPO_KINDS で数える印。SPEECH_CPS と同じ値の決まりを「決まり無し」と取り違えないため：そのまま復刻の FW は 1 秒 7.5 かな）"""
    if not project:
        return SPEECH_CPS
    from . import framework as _FW
    fw = _FW.speech_rate(project)
    if fw:
        return fw[0]
    from . import models as _M
    return float(getattr(_M.video_model(project), "speech_cps", 0) or 0.0)


def speech_pad(project=None):
    """セリフの秒の見込みに足すゆとり。FW の limits.speech.pad があればそれ、無ければ SPEECH_PAD"""
    if not project:
        return SPEECH_PAD
    from . import framework as _FW
    fw = _FW.speech_rate(project)
    return fw[1] if fw else SPEECH_PAD


def speech_seconds(n, cps=None, tempo=None, pad=None):
    """読みの字数 n のセリフを話す秒（estimate_line_seconds のセリフの式。ビート表の段の見込みも同じ式で数える）"""
    if not cps:                                                       # 速さの決まり（モデルの実測値・FW の速さ）が無い：行ごとの速さ（平静／速い／遅い。無ければ既定）で見積もる
        cps = TEMPO_KINDS.get((tempo or "").strip(), SPEECH_CPS)
    # モデルの実測値（models.Model.speech_cps）があるときはそのまま使う：モデルによっては行の速さの指定でほとんど速さが変わらない
    return round(max(1.2, n / cps + (SPEECH_PAD if pad is None else pad)), 1)   # pad＝作品のゆとり（speech_pad。FW の limits.speech.pad）


def estimate_line_seconds(line, cps=None, pad=None):
    """1 行の秒数の目安。セリフ＝文字数 ÷ SPEECH_CPS ＋ SPEECH_PAD 秒のゆとり（最低 1.2 秒）、テロップ＝0（画面の文字は時間を食わない）、
    ト書き＝文ごとの動作の種類（移動 2.5 ／体全体 1.5 ／手と物 1.2 ／顔・視線 0.8）のいちばん長いもの ＋ 動作のある文が複数なら 0.5 秒ずつ（最大 2 つ分、上限 3 秒）。様子の説明だけの文は数えない。（寄り）は 1.5 秒"""
    if line.get("kind") == "line":
        if line.get("char") == "テロップ":
            return 0.0
        text = line.get("speech") or line.get("text") or ""
        n = len(_SPEECH_STRIP_RE.sub("", text))
        return speech_seconds(n, cps, line.get("tempo"), pad)
    text = line.get("text") or ""
    if re.match(r"^\s*[（(]寄り[）)]", text):
        return 1.5                                                    # 見せ所の寄りは 1〜2 秒
    def kind_sec(s):
        for kws, v in ACTION_SECONDS:
            if any(k in s for k in kws):
                return v
        return None
    secs = [v for v in (kind_sec(s) for s in re.split(r"[。！？]", text) if s.strip()) if v is not None]   # 文ごとに動作を見る。様子の説明だけの文（動作の語が無い）は時間に数えない（説明の読点まで数えると、見ているだけのカットが 3〜4 秒になって長い）
    if not secs:
        return 1.2
    return round(min(3.0, max(secs) + 0.5 * min(2, len(secs) - 1)), 1)


def line_seconds(line):
    """行の秒数：書かれていればそれ、無ければ目安"""
    try:
        v = float(line.get("sec") or 0)
    except (TypeError, ValueError):
        v = 0.0
    return v if v > 0 else estimate_line_seconds(line)


def estimate_beat_seconds(lines, cps=None, pad=None):
    return round(sum(estimate_line_seconds(l, cps, pad) for l in lines), 1)


def cut_lines(project, cut):
    """カットが対応する脚本の行（shot_ref "s1#0"＝シーン id か s番号 ＋ ショット番号）。無ければ None"""
    ref = cut.get("shot_ref") or ""
    if "#" not in ref:
        return None
    sid, shi = ref.rsplit("#", 1)
    ep = next((e for e in project.get("episodes", []) if e.get("id") == cut.get("episode")), None)
    if not ep:
        return None
    for si, sc in enumerate(ep.get("scenes", [])):
        if (sc.get("id") or f"s{si + 1}") == sid:
            shots = scene_shots(sc)
            try:
                return shots[int(shi)][0]
            except (IndexError, ValueError):
                return None
    return None


def cut_intros(project, cut):
    """ビートの中の人物の紹介：[(ビートの頭からの秒, 名前, ひと言)]。無ければ []。
    地の文の introは行の秒の目安から、ビートの intros（フレームワークの編集表がカットの番号で指した物）は生成プロンプトのそのカットの頭の秒から"""
    from . import prompts as _pr
    out, t = [], 0.0
    def add(off, it):
        a = find_asset(project, it.get("char") or "")
        name = (a[1].get("name_ja") if a else "") or ""
        if name:
            out.append((round(off, 2), name, (it.get("text") or "").strip()))
    for l in cut_lines(project, cut) or []:
        it = l.get("intro") if l.get("kind") == "action" else None
        if isinstance(it, dict) and it.get("char"):
            add(t, it)
        t += line_seconds(l)
    shots = _pr.parse_shots(cut.get("prompt_en") or "", cut.get("seconds")) if cut.get("intros") else []
    for it in cut.get("intros") or []:
        k = int(it.get("shot") or 1) - 1                                  # カットの番号（1 から）
        if isinstance(it, dict) and it.get("char") and 0 <= k < len(shots):
            add(shots[k]["start"], it)
    return sorted(out, key=lambda x: x[0])


def intro_pending(project, ep):
    """話 ep より前の話でまだ紹介していない主な人物（脇役 minor でない人）の name_ja の一覧（制作の準備の依頼文に添える）"""
    done = set()
    for e in project.get("episodes") or []:
        if e.get("id") == ep.get("id") or (e.get("n") or 0) >= (ep.get("n") or 0):
            continue
        for sc in e.get("scenes") or []:
            for l in sc.get("lines") or []:
                if isinstance(l.get("intro"), dict):
                    done.add(l["intro"].get("char"))
        for c in project.get("cuts") or []:                               # ビートに付けた紹介（カットの番号で指した物）
            if c.get("episode") == e.get("id"):
                done.update(it.get("char") for it in c.get("intros") or [] if isinstance(it, dict))
    return [a["name_ja"] for a in project["assets"].get("characters") or []
            if a.get("name_ja") and not a.get("minor") and a["id"] not in done]


BEAT_SET_CUT_KEYS = ("prompt_ja", "prompt_en", "plan")         # beat-set でまとめて書けるビートの項目（アシストの往復を減らす。脚本の行は Edit のまま）
BEAT_SET_SCENE_KEYS = ("continuity_md",)                       # beat-set でまとめて書けるシーンの項目


def parse_cut_range(text):
    """"1-6,9" → [1, 2, 3, 4, 5, 6, 9]（ビート番号 cuts[].n の指定）"""
    out = []
    for part in str(text or "").replace(" ", "").split(","):
        if not part:
            continue
        a, _, b = part.partition("-")
        if not a.isdigit() or (b and not b.isdigit()):
            raise ValueError(f"ビート番号の書き方が違います: {part}（例 1-6,9）")
        out += list(range(int(a), int(b or a) + 1))
    return list(dict.fromkeys(out))                              # 重複を除き、順番は書いた順


def format_cut_range(ns):
    """[1, 2, 3, 6] → "1-3,6"（parse_cut_range の逆）"""
    out, ns = [], sorted(ns)
    for n in ns:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ",".join(f"{a}-{b}" if a != b else str(a) for a, b in out)


def beat_view(project, ns=None, ep_id=None, fields=None):
    """演出表・生成プロンプトを書くのに要る所を、指定ビートについて 1 回で返す（beat-get。Grep → Read の往復を 1 回に）。
    ns＝ビート番号（cuts[].n）の一覧、ep_id だけならその話の全ビート。fields でビートの項目を絞る（n・label・scene は常に出す）。
    返り値 {beats: [...], scenes: {"ep1/s2": シーンの表}, people: {人物 id: 呼び名・作法カード}, places: {舞台・小道具 id: 配置・立ち位置・背景の人}}"""
    cuts = project.get("cuts", [])
    if ns:
        have = {c["n"] for c in cuts}
        miss = [n for n in ns if n not in have]
        if miss:
            raise KeyError(f"ビート {', '.join(map(str, miss))} がありません")
        sel = [get_cut(project, n) for n in ns]
    else:
        sel = [c for c in cuts if not ep_id or c.get("episode") == ep_id]
    beats, scenes, people, places = [], {}, {}, {}
    for c in sel:
        ep = next((e for e in project.get("episodes", []) if e.get("id") == c.get("episode")), None)
        sc = sk = None
        if ep and "#" in (c.get("shot_ref") or ""):
            try:
                sc, sid, _ = _scene_by_ref(ep, c["shot_ref"])
                sk = f"{ep['id']}/{sid}"
            except KeyError:
                pass
        if sc is not None and sk not in scenes:
            scenes[sk] = {k: sc.get(k) for k in ("title", "location_id", "setting", "cast_ids", "prop_ids", "blocking", "blocking_en", "state", "continuity_md") if sc.get(k) not in (None, "", [], {})}
            for ref, keys in ([(sc.get("location_id"), ("name_ja", "short_en", "staging_en", "anchors", "extras_ja", "extras_en"))] +   # 舞台の配置・立ち位置・背景の人（無いと、これを探して project.json を何度も読み直す）
                              [(r, ("name_ja", "short_en")) for r in sc.get("prop_ids") or []]):
                found = find_asset(project, ref or "")
                if found and found[1]["id"] not in places:
                    places[found[1]["id"]] = {k: found[1].get(k) for k in keys if found[1].get(k) not in (None, "", [], {})}
                    if found[1].get("looks"):                          # 外見（一覧に無く、仕上げの段が「空の苗箱」の外見を知らずに中身入りの苗箱で指した）
                        places[found[1]["id"]]["looks"] = [{"id": l["id"], "name_ja": l.get("name_ja")} for l in found[1]["looks"]]
            for ref in sc.get("cast_ids") or []:
                found = find_asset(project, ref.split(":")[0])
                if found and found[1]["id"] not in people:
                    a = found[1]
                    people[a["id"]] = {k: a.get(k) for k in ("name_ja", "short_en", "calls", "voice_card") if a.get(k) not in (None, "", [], {})}
                    if a.get("looks"):
                        people[a["id"]]["looks"] = [{"id": l["id"], "name_ja": l.get("name_ja")} for l in a["looks"]]
        v = c.get("video") or {}
        b = {"n": c["n"], "label": beat_label(project, c["n"]), "scene": sk,
             "seconds": c.get("seconds"), "route": c.get("route") or None,     # ビートだけ別の動画モデルで作るときのキー（無ければ作品のモデル）
             **({"route_proposal": c["route_proposal"]} if c.get("route_proposal") else {}), "lines": cut_lines(project, c) or [],   # 行の秒（sec）も渡す（外していたので、仕上げの段がセリフの秒より短いカットを 77% の版で書き、セリフが切れ目をまたいで作り直しになっていた）
             "characters": c.get("characters"), "props": c.get("props"), "location": c.get("location"), "blocking_en": c.get("blocking_en"),
             "plan": c.get("plan"), "prompt_ja": c.get("prompt_ja"), "prompt_en": c.get("prompt_en"), "prompt_en_stale": bool(c.get("prompt_en_stale")),
             "versions": len(v.get("versions") or [])}
        if fields:
            b = {k: x for k, x in b.items() if k in ("n", "label", "scene") or k in fields}
        beats.append({k: x for k, x in b.items() if x not in (None, "", [], {})})
    return {"beats": beats, "scenes": scenes, "people": people, "places": places}


def apply_beat_patch(project, patch):
    """beat-set：複数ビートの prompt_ja／prompt_en／plan とシーンの continuity_md をまとめて書く。
    ビートは画面の保存と同じ update_fields を通す（英語版が古い印・「映る:」→参照・作り直しの印 dirty も画面と同じ）。
    patch = {"cuts": [{"n": 3, "prompt_ja": "…", "prompt_en": "…", "plan": {…}}], "scenes": [{"ep": "ep1", "id": "s2", "continuity_md": "…"}]}。
    返り値：書いたビート番号とシーンの一覧。中身が不正なら何も書かずに ValueError"""
    if not isinstance(patch, dict) or not (patch.get("cuts") or patch.get("scenes")):
        raise ValueError('中身が空です（{"cuts": [...], "scenes": [...]} の形で書いてください）')
    extra = set(patch) - {"cuts", "scenes"}
    if extra:
        raise ValueError(f"使えない項目: {', '.join(sorted(extra))}（cuts と scenes だけ）")
    have = {c["n"] for c in project.get("cuts", [])}
    for cp in patch.get("cuts") or []:
        if not isinstance(cp, dict) or not isinstance(cp.get("n"), int):
            raise ValueError("cuts の各要素に n（ビート番号）が要ります")
        if cp["n"] not in have:
            raise ValueError(f"ビート {cp['n']} がありません")
        bad = set(cp) - {"n", *BEAT_SET_CUT_KEYS}
        if bad:
            raise ValueError(f"ビート {cp['n']}：使えない項目 {', '.join(sorted(bad))}（書けるのは {'・'.join(BEAT_SET_CUT_KEYS)}。脚本の行は Edit で）")
        if "plan" in cp and not isinstance(cp["plan"], dict):
            raise ValueError(f"ビート {cp['n']}：plan は {{…}} の形で書いてください")
    targets = []
    for sp in patch.get("scenes") or []:
        ep = next((e for e in project.get("episodes", []) if e.get("id") == (sp or {}).get("ep")), None)
        if ep is None:
            raise ValueError(f"話 {(sp or {}).get('ep')} がありません（ep に話の id、例 ep1）")
        sc = next((s for i, s in enumerate(ep.get("scenes", []) or []) if (s.get("id") or f"s{i + 1}") == sp.get("id")), None)
        if sc is None:
            raise ValueError(f"{ep['id']} にシーン {sp.get('id')} がありません")
        bad = set(sp) - {"ep", "id", *BEAT_SET_SCENE_KEYS}
        if bad:
            raise ValueError(f"シーン {ep['id']}/{sp.get('id')}：使えない項目 {', '.join(sorted(bad))}（書けるのは {'・'.join(BEAT_SET_SCENE_KEYS)}）")
        targets.append((sc, sp, f"{ep['id']}/{sp.get('id')}"))
    for sc, sp, _ in targets:                                    # 検査が全部通ってから書く
        for k in BEAT_SET_SCENE_KEYS:
            if k in sp:
                sc[k] = sp[k]
    if patch.get("cuts"):
        update_fields(project, {"cuts": patch["cuts"]})
        from . import prompts as _pr
        for cp in patch["cuts"]:                                 # カットの見出しの秒を延ばしたら、ビートの長さも延ばす（直しで健一のカットを 2.8→4.2 秒にしたが、ビートは 4.2 秒のままで、後ろの田村のカットが 0.3 秒しか映らなかった）
            ends = [float(m.group(3)) for m in (_pr.SHOT_HEAD_RE.match(l) for l in (cp.get("prompt_en") or "").split("\n")) if m]
            c = get_cut(project, cp["n"])
            if ends and max(ends) > float(c.get("seconds") or 0) + 0.05:
                c["seconds"] = round(max(ends), 1)
    return {"cuts": [cp["n"] for cp in patch.get("cuts") or []], "scenes": [k for _, _, k in targets]}


def fill_line_seconds(project, ep_id=None, force=False):
    """脚本の行に秒数の目安を書き込む。force=False なら無い行だけ。戻り値：(書いた行数, 見た行数)"""
    done = total = 0
    cps, pad = speech_cps(project), speech_pad(project)
    for ep in project.get("episodes", []):
        if ep_id and ep.get("id") != ep_id:
            continue
        for sc in ep.get("scenes", []):
            for l in sc.get("lines", []):
                total += 1
                if force or not (l.get("sec") or 0):
                    l["sec"] = estimate_line_seconds(l, cps, pad)
                    done += 1
    return done, total


def scene_shots(scene):
    """シーンをショット（＝1 クリップ）に分ける。戻り値は [(lines, seconds), ...]。秒数の無い行は目安（estimate_line_seconds）で数える"""
    lines = scene.get("lines", [])
    breaks = sorted({int(b) for b in scene.get("shot_breaks", []) if 0 < int(b) < len(lines)})
    idx = [0] + breaks + [len(lines)]
    out = []
    for a, b in zip(idx, idx[1:]):
        chunk = lines[a:b]
        if chunk:
            out.append((chunk, round(sum(line_seconds(l) for l in chunk), 1)))
    return out


def _wrap(text, width, indent=0):
    import textwrap
    pad = " " * indent
    return "\n".join(pad + ln for ln in textwrap.wrap(text, width=width)) if text else ""


def _slugline(project, sc):
    """INT. FAMILY PARLOR - EVENING の形（scenes[].slug_en があればそれ）"""
    if (sc.get("slug_en") or "").strip():
        return sc["slug_en"].strip().upper()
    loc = find_asset(project, sc.get("location_id") or "")
    name = ((loc[1].get("name_en") or loc[1].get("short_en") or loc[1].get("name_ja")) if loc else (sc.get("location") or "SCENE")).strip()
    setting = (sc.get("setting") or "").strip().upper().replace(".", "")
    parts = setting.split()
    io = parts[0] if parts and parts[0] in ("INT", "EXT", "INT/EXT") else "INT"
    time = " ".join(x for x in parts[1:] if x) or "DAY"
    return f"{io}. {name.upper()} - {time}"


def screenplay_text(project, ep):
    """エピソードの脚本を英語の脚本形式（スラッグライン／BEAT N.／ト書き／話者名・括弧・セリフ／転換）で書き出す。
    セリフは話す言語の原文を残し、英訳（lines[].en）があれば上に置く。en が無い行は原文で出す（後で埋められる）"""
    out = []
    names = {}
    for a in project["assets"].get("characters", []):
        names[a.get("name_ja", "")] = (a.get("name_en") or a.get("short_en") or a.get("name_ja") or a["id"])
    scenes = ep.get("scenes") or []
    for si, sc in enumerate(scenes):
        out.append(_slugline(project, sc))
        out.append("")
        prev_speaker = None
        for bi, (lines, _secs) in enumerate(scene_shots(sc), 1):
            out.append(f"BEAT {bi}.")
            prev_speaker = None                                    # (CONT'D) は同じビートの中だけ
            for l in lines:
                kind, who = l.get("kind"), (l.get("char") or "").strip()
                en = (l.get("en") or "").strip()
                if kind == "action":
                    out.append(_wrap(en or l.get("text", ""), 60))
                    prev_speaker = None
                    continue
                if who == "テロップ":
                    out.append(_wrap(f"SUPER: {en or l.get('text', '')}", 60))
                    prev_speaker = None
                    continue
                label = "NARRATOR (V.O.)" if who == NARRATOR else names.get(who, who).upper()
                if who == prev_speaker:
                    label += " (CONT'D)"
                prev_speaker = who
                out.append(" " * 18 + label)
                dr = (l.get("direction_en") or l.get("direction") or "").strip()
                if dr:
                    out.append(_wrap(f"({dr})", 40, 14))
                if en:
                    out.append(_wrap(en, 44, 10))
                ja = (l.get("text") or "").strip()
                if ja:
                    out.append(" " * 10 + "「" + ja + "」")
            out.append("")
        if (sc.get("transition_en") or "").strip():
            tr = sc["transition_en"].strip().upper()
            out.append(" " * max(0, 62 - len(tr)) + tr)
            out.append("")
    if project.get("settings", {}).get("episode_mode", "single") == "single" or ep is (project.get("episodes") or [None])[-1]:
        out.append("The end.")
    return "\n".join(out).rstrip() + "\n"


def script_rows_ja(project, ep):
    """脚本を日本語の行の並びにする（批評の会議・結末の予想テスト用）。戻り値 [{"text": 表示行, "is_line": 行（セリフ・ト書き）か}]
    行番号は付けない（批評役が本文の行をそのまま引用し、引用が本文にあるかを照合するため）"""
    out = []
    for si, sc in enumerate(ep.get("scenes") or [], 1):
        where = "・".join(x for x in ((sc.get("location") or "").strip(), (sc.get("setting") or "").strip()) if x)
        out.append({"text": f"## {ep_name(project, ep.get('n') or 1)} {scene_word(project)} {si}「{(sc.get('title') or '').strip()}」" + (f"（{where}）" if where else ""), "is_line": False})
        for bi, (lines, _secs) in enumerate(scene_shots(sc), 1):
            out.append({"text": f"ビート {bi}", "is_line": False})
            for l in lines:
                txt = (l.get("text") or "").strip()
                if not txt:
                    continue
                if l.get("kind") == "action":
                    out.append({"text": "　" + txt, "is_line": True})
                    continue
                who = (l.get("char") or "").strip()
                note = "・".join(x for x in ((f"{l['to']}へ" if (l.get("to") or "").strip() else ""), (l.get("direction") or "").strip()) if x)
                out.append({"text": f"{who}" + (f"（{note}）" if note else "") + f"「{txt}」", "is_line": True})
    return out


def script_text_ja(project, ep):
    """脚本の日本語の本文（script_rows_ja をつないだもの）"""
    return "\n".join(r["text"] for r in script_rows_ja(project, ep))


def split_script_ja(project, ep, ratio=0.5):
    """脚本の日本語の本文を前半と後半に分ける（行の数で ratio の所。見出しは次の行と同じ側に付ける）。戻り値 (前半, 後半)"""
    rows = script_rows_ja(project, ep)
    n = sum(1 for r in rows if r["is_line"])
    cut = max(1, min(n - 1, round(n * ratio))) if n > 1 else n
    seen, at = 0, len(rows)
    for i, r in enumerate(rows):
        if r["is_line"]:
            if seen == cut:
                at = i
                while at > 0 and not rows[at - 1]["is_line"]:          # 直前の見出し（シーン・ビート）は後半に入れる
                    at -= 1
                break
            seen += 1
    return "\n".join(r["text"] for r in rows[:at]), "\n".join(r["text"] for r in rows[at:])


def viewer_text_ja(project, ep, ratio=0.25):
    """視聴者が実際に受け取る情報だけの本文（立場の伝達テスト用）：名前・続柄・ト書きの中の関係の説明は見えないので、
    人物は「人物N（50 代の女性）」のような見た目の札に置き換え、セリフと動きの文（名前は札に置換）だけを、行数で ratio の所まで出す。戻り値 (本文, [(札, 正解の立場)])"""
    chars = [a for a in project["assets"].get("characters") or [] if (a.get("name_ja") or "").strip() and not a.get("minor")]
    labels, truth = {}, []
    for i, a in enumerate(chars, 1):
        d = (a.get("description_en") or "").lower()
        sex = "女性" if re.search(r"\b(woman|girl|female|lady)\b", d) else ("男性" if re.search(r"\b(man|boy|male|gentleman)\b", d) else "")
        age = {"teens": "10代", "twenties": "20代", "thirties": "30代", "forties": "40代", "fifties": "50代", "sixties": "60代", "seventies": "70代", "eighties": "80代"}
        m = re.search(r"\b(teens|twenties|thirties|forties|fifties|sixties|seventies|eighties)\b", d)
        look = ((age[m.group(1)] + "の" if m else "") + sex) or (a.get("appearance_ja") or "").strip().split("\n")[0][:12] or "見た目不明"
        lab = f"人物{i}（{look}）"
        labels[a["id"]] = lab
        truth.append((lab, f"{a['name_ja']}：{(a.get('role_ja') or '').strip()}"))
    names = sorted({t for a in chars for t in [a["name_ja"], a["name_ja"].replace(" ", "").replace("　", "")] + [x for x in re.split(r"[ 　・]+", a["name_ja"]) if len(x) >= 2]}, key=len, reverse=True)
    name_to_label = {}
    for a in chars:
        for t in [a["name_ja"], a["name_ja"].replace(" ", "").replace("　", "")] + [x for x in re.split(r"[ 　・]+", a["name_ja"]) if len(x) >= 2]:
            name_to_label.setdefault(t, labels[a["id"]])
    def mask(txt):
        for n in names:
            txt = txt.replace(n, name_to_label[n])
        return txt
    rows = []
    for sc in ep.get("scenes") or []:
        loc = next((l for l in project["assets"].get("locations") or [] if l.get("id") == sc.get("location_id")), None)
        rows.append({"text": "（場所：" + ((loc or {}).get("name_ja") or (sc.get("location") or "").split("・")[-1] or "不明") + "）", "is_line": False})
        for l in sc.get("lines") or []:
            txt = (l.get("text") or "").strip()
            if not txt:
                continue
            if l.get("kind") == "action":
                rows.append({"text": "　" + mask(txt), "is_line": True})                 # 動きは画で見える（名前は見えない）
            else:
                cid = _exact_id(project, "characters", l.get("char"))
                who = labels.get((cid or "").split(":")[0]) or (l.get("char") or "")
                rows.append({"text": f"{who}「{txt}」", "is_line": True})                # セリフは聞こえる。相手（to）やト書きの説明は見えない
    n = sum(1 for r in rows if r["is_line"])
    cut = max(1, round(n * ratio))
    out, seen = [], 0
    for r in rows:
        if r["is_line"]:
            if seen >= cut:
                break
            seen += 1
        out.append(r["text"])
    return "\n".join(out), truth


def beat_sheet_ja(project, ep, with_lines=True):
    """ビートの一覧（脚本の段階で秒数を 1 周で整えるため。書いたあと注意を見て直して測り直す、を何周もしないように）。
    各ビートの秒数・無言の割合・話者の数を出し、validate と同じ基準で「直す所」を印と一覧にする。with_lines で行も [行番号] 付きで出す（shot_breaks はこの番号）"""
    from . import models as _M
    vm = _M.video_model(project)
    min_secs = beat_min_seconds(project, float(min(_M.allowed_seconds(vm)) if vm.fixed_seconds else vm.min_seconds))
    limit = min(float(project["settings"].get("cut_seconds") or 30), float(beat_max_seconds(project, ep)))
    out, fixes, total = [], [], 0.0
    for si, sc in enumerate(ep.get("scenes") or [], 1):
        shots = scene_shots(sc)
        sc_total = round(sum(s for _, s in shots), 1)
        total += sc_total
        breaks = sorted({int(b) for b in sc.get("shot_breaks", []) if 0 < int(b) < len(sc.get("lines", []))})
        out.append(f"## {scene_word(project)} {si}「{(sc.get('title') or '').strip()}」（{sc.get('id') or ''}）{sc_total:g} 秒・{len(shots)} ビート（shot_breaks: {breaks}）")
        idx = 0
        for bi, (ls, secs) in enumerate(shots, 1):
            spoken = [l for l in ls if l.get("kind") == "line" and l.get("char") != "テロップ" and (l.get("text") or "").strip()]
            talk = sum(len(l.get("text") or "") for l in spoken) / SPEECH_CPS + 0.3 * len(spoken)   # validate の無言の計算と同じ（text の文字数）
            speakers = []
            for l in spoken:
                if l.get("char") and l["char"] not in speakers:
                    speakers.append(l["char"])
            flags = []
            if secs and secs < min_secs:
                flags.append(f"短い（最短 {min_secs:g} 秒）→ 隣のビートと合わせる（shot_breaks を 1 つ減らす）")
            if secs > limit:
                flags.append(f"長い（上限 {limit:g} 秒）→ 区切りを足す")
            if spoken and secs >= 5 and talk / secs < 0.6:   # 原作の作品にも出す（原作がどうであれこのスタイルに寄せる。出来事を削るのはよい。外すと無言の割合と無言のビートが見張られない）
                flags.append(f"無言 {math.ceil(100 - talk / secs * 100)}%（4 割まで）→ セリフを足すか、ト書きの秒を削る（意味のある間なら直さず ack）")
            if not spoken and secs > 3:
                flags.append("セリフ無しが 3 秒超 → 隣のセリフのビートと合わせる")
            if len(speakers) >= 2 and (len(spoken) >= 3 or secs > 6):
                flags.append(f"話す人が {len(speakers)} 人 → 話者が変わる所で区切る（短い掛け合い 2 本・6 秒以内なら可）")
            head = f"ビート {bi}（{secs:g} 秒" + (f"・無言 {max(0, math.ceil(100 - talk / secs * 100))}%" if spoken and secs else "・セリフ無し") + f"・話す人 {len(speakers)}）"
            out.append(head + ("　← " + "／".join(f.split("→")[0].strip() for f in flags) if flags else ""))
            if with_lines:
                for l in ls:
                    txt = (l.get("text") or "").strip()
                    if l.get("kind") == "action":
                        row = "　" + txt
                    else:
                        note = "・".join(x for x in ((f"{l['to']}へ" if (l.get("to") or "").strip() else ""), (l.get("direction") or "").strip()) if x)
                        row = f"{(l.get('char') or '').strip()}" + (f"（{note}）" if note else "") + f"「{txt}」"
                    out.append(f"  [{idx}] {row}　{line_seconds(l):g} 秒")
                    idx += 1
            else:
                idx += len(ls)
            fixes += [f"{scene_word(project)} {si} ビート {bi}: {f}" for f in flags]
    target = float(project["settings"].get("target_seconds") or 0)
    head = f"合計 {total:g} 秒"
    if is_original(project):                                            # 原作の作品は原作を全部映す長さ
        head += "（原作の作品：脚本のとおり。完成は 2 分 30 秒〜3 分）"
    elif length_free(project):                                          # 1 話の長さを決めない作品は、目安を見せない（削らせない）
        head += "（1 話の長さは決めない。長さのために出来事やセリフを削らない）"
    elif target and is_short(project):                                    # Shot は長さを目安だけにする（脚本と構成と適切なテンポ感の方を重視）
        head += f"（目安 {target:g} 秒。長さは脚本段階で出来事の量で合わせてある。長さのために出来事・反応・セリフを削らない）"   # 長さは書く前に出来事の量で合わせ、制作では削らない（前は「長い分は削る」で、制作の準備が小説を削って雑になった）
    elif target:
        tol = target * 0.1
        head += f"（目標 {target:g} 秒 ±10%）" + ("　← 目標を外れています（" + ("削る" if total > target else "足す") + "）" if abs(total - target) > tol else "")
    out.insert(0, head)
    if fixes:
        out.append("直す所（全部まとめて直してから `seconds --force` をもう一度。1 周で終える）")
        out += ["- " + f for f in fixes]
    else:
        out.append("直す所: なし")
    return "\n".join(out)


def set_shot_breaks(project, ep_id, scene_id, breaks):
    """シーンのビートの区切り（shot_breaks）を置き換える（JSON を直接編集せずに済ませる）。行番号は beat_sheet_ja の [N]。戻り値：そのシーン"""
    ep = next((e for e in project.get("episodes", []) if e.get("id") == ep_id), None)
    if not ep:
        raise ValueError(f"話が見つかりません: {ep_id}")
    sc = next((s for s in ep.get("scenes") or [] if s.get("id") == scene_id), None)
    if not sc:
        raise ValueError(f"シーンが見つかりません: {scene_id}（" + "・".join(s.get("id") or "" for s in ep.get("scenes") or []) + "）")
    n = len(sc.get("lines") or [])
    bad = [b for b in breaks if not (0 < b < n)]
    if bad:
        raise ValueError(f"行番号は 1〜{n - 1} の範囲で（{bad} は範囲外。0 は書かない）")
    sc["shot_breaks"] = sorted(set(int(b) for b in breaks))
    return sc


def add_episode(project):
    eps = project.setdefault("episodes", [])
    n = len(eps) + 1
    while any(e["id"] == f"ep{n}" for e in eps):            # 削除で欠番が出ても id が衝突しないように
        n += 1
    ep = new_episode(project, n)
    eps.append(ep)
    for i, e in enumerate(eps, 1):
        e["n"] = i
    return ep


def split_scenes_to_episodes(project, ep_id):
    """話の中の場面（scenes）を、1 つずつ別の話に分ける（Film Studio：1 つのシーンに全部の場面が入っていたのを、場面ごとのシーンに）。
    ビート（cuts）は場面に付いたまま新しい話へ移す（動画・版・キャンバスの札はそのまま）。ビートの表示の番号は、分けた話ごとに 1 から付け直す。
    返り値：できた話の数"""
    eps = project.get("episodes") or []
    i = next((k for k, e in enumerate(eps) if e["id"] == ep_id), None)
    if i is None:
        raise KeyError(f"エピソード {ep_id} がありません")
    src = eps[i]
    scenes = src.get("scenes") or []
    if len(scenes) < 2:
        raise ValueError("分ける場面がありません（場面が 2 つ以上あるときに使えます）")
    if any(e.get("status") in ("waiting", "submitted") for c in project.get("cuts") or [] if c.get("episode") == ep_id for e in (c.get("video") or {}).get("pending") or []):
        raise ValueError("動画を生成中・順番待ちのビートがあります。終わってから分けてください")
    for si, sc in enumerate(scenes):                                   # ショットの参照（shot_ref「s3#0」）は場面の id で付いている。id の無い場面は今の番号で固定する
        sc.setdefault("id", f"s{si + 1}")
    used = {e["id"] for e in eps}
    new_eps = []
    for si, sc in enumerate(scenes):
        if si == 0:
            ep = src
            ep["scenes"] = [sc]
        else:
            k = len(eps) + len(new_eps) + 1
            while f"ep{k}" in used:
                k += 1
            used.add(f"ep{k}")
            ep = new_episode(project, k)
            ep["id"] = f"ep{k}"
            ep["scenes"] = [sc]
            new_eps.append(ep)
        ep["title_ja"] = sc.get("title_ja") or sc.get("title") or ep.get("title_ja") or ""
    project["episodes"] = eps[:i + 1] + new_eps + eps[i + 1:]
    for k, e in enumerate(project["episodes"], 1):
        e["n"] = k
    to_ep = {sc["id"]: (src if si == 0 else new_eps[si - 1])["id"] for si, sc in enumerate(scenes)}
    for c in project.get("cuts") or []:
        if c.get("episode") == ep_id and "#" in (c.get("shot_ref") or ""):
            sid = c["shot_ref"].split("#")[0]
            if sid in to_ep:
                c["episode"] = to_ep[sid]
    moved = set(to_ep.values())                                         # 並びを話の順に（同じ話のビートは今の順のまま）
    order = {e["id"]: k for k, e in enumerate(project["episodes"])}
    project["cuts"] = sorted(project.get("cuts") or [], key=lambda c: order.get(c.get("episode"), 0))
    _renumber(project)
    for c in project["cuts"]:
        if c.get("episode") in moved:
            c.pop("label", None)
    assign_labels(project)
    return len(scenes)


def delete_episode(project, eid):
    eps = project.get("episodes", [])
    if len(eps) <= 1:
        raise ValueError("エピソードは最低 1 つ必要です")
    if not any(e["id"] == eid for e in eps):
        raise KeyError(f"エピソード {eid} がありません")
    project["episodes"] = [e for e in eps if e["id"] != eid]
    for i, e in enumerate(project["episodes"], 1):
        e["n"] = i


_ro = threading.local()                                   # 「見るだけ」で読んでいる間は何も書かない（覗き見はどんな操作も履歴に残さず、保存もしない）


def is_read_only():
    return bool(getattr(_ro, "on", False))


class read_only:
    """with P.read_only(True): の中では、読み込み時の補完の保存や一時ファイルを作らない"""
    def __init__(self, on=True):
        self.on = bool(on)
    def __enter__(self):
        self.prev = is_read_only(); _ro.on = self.on or self.prev
    def __exit__(self, *a):
        _ro.on = self.prev


def assign_labels(project):
    """表示の番号 label（あとから章やビートを足しても後ろの番号が変わらないよう、途中に足したら「前の番号-01」に）。
    一度付けた label は変えない（並び順の n は今までどおり振り直す。コマンド・API は n のまま）。ビートの番号は話（章）ごと（画面の「第 2 話のビート 3」と同じ数え方）。
    最後に足したもの＝次の整数、途中に足したもの＝直前の番号の整数部-01, -02 …（消しても他は変わらない）。初めて付けるときは今の並びどおり 1, 2, 3 …"""
    _label_seq(project.get("episodes") or [])
    cuts = project.get("cuts") or []
    for ep_id in dict.fromkeys(c.get("episode") for c in cuts):
        _label_seq([c for c in cuts if c.get("episode") == ep_id])


def _label_seq(items):
    seen = set()
    for x in items:                                                     # 写して作ったもの（ビートの複製・分割）は同じ番号を持ってくるので、後ろの方を付け直す
        if x.get("label"):
            if str(x["label"]) in seen:
                x.pop("label")
            else:
                seen.add(str(x["label"]))
    used = {str(x["label"]) for x in items if x.get("label")}
    for i, x in enumerate(items):
        if x.get("label"):
            continue
        if not any(y.get("label") for y in items[i + 1:]):              # 後ろに番号の付いたものが無い＝最後に足した
            top = max([int(str(y["label"]).split("-")[0]) for y in items if str(y.get("label") or "").split("-")[0].isdigit()] or [0])
            lab = str(top + 1)
        else:                                                           # 途中に足した
            prev = next((str(y["label"]) for y in reversed(items[:i]) if y.get("label")), "0")
            base, k = prev.split("-")[0], 1
            while f"{base}-{k:02d}" in used:
                k += 1
            lab = f"{base}-{k:02d}"
        x["label"] = lab
        used.add(lab)


def label_of_cut(project, n):
    """並び順の番号 n → 表示の番号（無ければ n）"""
    c = next((c for c in project.get("cuts") or [] if c.get("n") == n), None)
    return str((c or {}).get("label") or n)


def save(project, touch=True):
    """アトミックに保存する（途中で落ちても壊れたファイルを残さない）。touch=False は更新日時を変えない（読み込み時の形式の補完）。
    中身がファイルと同じなら書かない（更新日時も変えない）。生成の見張りが問い合わせのたびに保存し、半分以上が中身の同じ保存になるため。
    画面は更新日時が変わるたびに描き直し、サーバーも作品を丸ごと送り直していた"""
    assign_labels(project)
    path = project_path(project["slug"])
    path.parent.mkdir(parents=True, exist_ok=True)
    import uuid
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")   # プロセスごとに別名（同じ名前だと別プロセスの書き込みと混ざる）
    with _ProjectLock(project["slug"]):
        if (project.get("settings") or {}).get("studio") == "film" and not getattr(_FRESH, "on", False) and path.exists():
            try:                                          # 前に読んだ写しを丸ごと保存する処理（素材の直し・絵コンテなど）が、その間のキャンバスの変更を消さないように
                with open(path, encoding="utf-8") as f:
                    disk = json.load(f)
                if "canvas" in disk:
                    project["canvas"] = disk["canvas"]
            except (OSError, ValueError):
                pass
        try:
            old = path.read_text(encoding="utf-8")
        except OSError:
            old = None
        m = re.search(r'\n  "updated_at": ("[^"]*"|null)', old) if old else None   # ファイルの更新日時（いちばん外側の鍵だけが 2 字下げ）
        if touch and m:
            project["updated_at"] = json.loads(m.group(1))         # 比べるときはファイルの日時のまま
        elif touch or not project.get("updated_at"):
            project["updated_at"] = now_iso()
        text = json.dumps(project, ensure_ascii=False, indent=2)
        if text == old:                                   # 中身が同じ：書かない
            return
        if touch and m:                                   # 中身が変わった：更新日時だけ今にする（もう一度まるごと書き出さない。10 MB の作品で 0.15 秒）
            project["updated_at"] = now_iso()
            text = text.replace(f'\n  "updated_at": {m.group(1)}', f'\n  "updated_at": {json.dumps(project["updated_at"])}', 1)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        if path.exists():                                 # 直前の正常なファイルを .bak に残す（壊れたときに戻せる）
            try:
                shutil.copy2(path, path.with_suffix(".json.bak"))
            except OSError:
                pass
        os.replace(tmp, path)                            # 書き終えてから差し替える


def paths(project):
    """作品フォルダ配下の各パス（無ければ作る）"""
    base = PROJECTS_DIR / project["slug"]
    p = {
        "base": base,
        "assets": base / "assets",
        "boards": base / "boards",
        "clips": base / "clips",
        "review": base / "review",
        "costs": base / "costs.jsonl",
        "jobs_log": base / "jobs.log",
        "script": base / "script.md",
    }
    for key in ("assets", "boards", "clips", "review"):
        p[key].mkdir(parents=True, exist_ok=True)
    return p


_summary_cache = {}                                       # slug → (project.json と activity.jsonl の印, 要約)


def _stamp(path):
    """変わったかの印。保存は別名に書いて置き換えるので inode も変わる（同じ時刻・同じ大きさの書き換えも見分ける）"""
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return None


def list_projects():
    """作品一覧（UI の作品カード用の要約）。project.json と履歴が変わっていない作品は前の要約を使う
    （以前は呼ぶたびに全作品（計 51 MB）を読み直して 1 回 1.6 秒。一覧の定期取得と見回りが重なりサーバーが止まった）"""
    out = []
    if not PROJECTS_DIR.exists():
        return out
    for d in sorted(PROJECTS_DIR.iterdir()):
        if not (d / "project.json").exists() or d.name.startswith("_"):
            continue
        key = (_stamp(d / "project.json"), _stamp(d / "activity.jsonl"))
        c = _summary_cache.get(d.name)
        if c and c[0] == key:
            out.append(dict(c[1]))                         # 呼び出し側が項目を足すので写しを返す
            continue
        try:
            pj = load(d.name)
        except Exception as e:                           # 壊れた JSON は一覧に理由付きで出す
            out.append({"slug": d.name, "title_ja": d.name, "error": str(e)})
            continue
        sm = summary(pj)
        _summary_cache[d.name] = ((_stamp(d / "project.json"), _stamp(d / "activity.jsonl")), sm)   # load が形式を補って保存したときの印で覚える
        out.append(dict(sm))
    return out


_poster_busy = set()


def _poster_make(slug, src, dest):
    """動画の 1 コマを表紙の絵に（裏で 1 回だけ。ffmpeg の thumbnail は暗転・ぶれの少ないコマを選ぶ）"""
    import subprocess
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.stem + ".tmp.jpg")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "1", "-i", str(src), "-vf", "thumbnail=48,scale=540:-2", "-frames:v", "1", "-q:v", "3", str(tmp)],
                       check=True, timeout=60)
        tmp.replace(dest)
    except Exception as e:
        print(f"[表紙] {slug}: 動画から絵を取れませんでした（{e}）", flush=True)
    finally:
        _poster_busy.discard(slug)


def cover_candidates(project, ep_id=None):
    """ep_id を渡すと、その話の札の表紙（作ったサムネイルは使わず、その話の動画・舞台から）。
    一覧カードの表紙（作品の相対でなく slug/… の道）：作ったサムネイル → 仕上がった動画の 1 コマ（合格版 → 最新の回）→ 舞台 → 人物。
    動画の 1 コマはまだ無ければ裏で作る（次に一覧を開いたときから出る。画面は無い物を飛ばして次を使う）"""
    slug, base = project["slug"], PROJECTS_DIR / project["slug"]
    out = []
    t = project.get("thumbnails") if isinstance(project.get("thumbnails"), dict) else {}
    ims = [] if ep_id else t.get("images") or []
    if ims:
        im = ims[min(int(t.get("primary") or 0), len(ims) - 1)]
        if im.get("path"):
            out.append(slug + "/" + im["path"])
    first_ep = ep_id or (project.get("episodes") or [{}])[0].get("id")
    src_rel = None
    # 人物が映るビートの動画から：セリフの無いビート（反応・動き。場所と人が入り、口が開いていない）→ セリフのあるビート。物の寄りの画は使わない（実物で比べた）
    mine = [c for c in project.get("cuts") or [] if c.get("episode") in (None, first_ep) and c.get("characters")]
    for c in sorted(mine, key=lambda c: bool(str(c.get("dialogue") or "").strip())):
        v = selected_version(c, "video") if c.get("video") else None
        if v and v.get("path") and (base / v["path"]).exists():
            src_rel = v["path"]
            break
    if not src_rel:                                                  # 無ければ、つないだ動画（合格版 → 最新の回）
        rs = [r for r in project.get("short_rounds") or [] if r.get("file")]
        mine = [r for r in rs if (r.get("ep") or first_ep) == first_ep] or rs
        if mine:
            src_rel = (next((x for x in mine if x.get("accepted")), None) or max(mine, key=lambda x: x["n"]))["file"]
    if not src_rel or not (base / src_rel).exists():                 # 動画が無い（消した・写しただけ）：前に取った 1 コマがあればそれ
        made = sorted((base / "exports").glob("poster_cut_*.jpg")) if (base / "exports").exists() and not ep_id else []
        if made:
            out.append(slug + "/exports/" + made[0].name)
            src_rel = None
    if src_rel:
        rel = f"exports/poster_{Path(src_rel).stem}.jpg"
        dest, src = base / rel, base / src_rel
        if not dest.exists() and src.exists() and slug not in _poster_busy:
            import threading
            _poster_busy.add(slug)
            threading.Thread(target=_poster_make, args=(slug, src, dest), daemon=True).start()
        out.append(slug + "/" + rel)
    film = (project.get("settings") or {}).get("studio") == "film"
    ep_cuts = [c for c in project.get("cuts") or [] if c.get("episode") == ep_id] if ep_id else []
    ep_ids = {str(x).lstrip("@") for c in ep_cuts for x in [c.get("location"), *(c.get("characters") or [])] if x}
    for k in ("locations", "characters"):                            # 素材の画は参考の並べ絵：舞台（2x2）は左上の 1 コマ、人物は左端の顔の寄りを切り出す。証明写真のような顔は表紙に向かないので舞台を先に
        for a in sorted(project["assets"].get(k) or [], key=lambda a: a.get("id") not in ep_ids):   # 話の札はその話に出る舞台・人物を先に
            im = primary_image(a)
            if not im:
                continue
            src = base / im["path"]
            box = (0, 0, .35, 1) if k == "characters" else (None if film else (0, 0, .5, .5))
            if box is None:
                out.append(slug + "/" + im["path"])
                break
            rel = f"exports/cover_{k}_{Path(im['path']).parent.name}_{Path(im['path']).stem}.jpg"
            if not (base / rel).exists() and src.exists() and (slug, rel) not in _poster_busy:
                import threading
                _poster_busy.add((slug, rel))
                threading.Thread(target=_crop_make, args=(slug, rel, src, base / rel, box), daemon=True).start()
            out.append(slug + "/" + rel)
            break
    return out[:4]


def _crop_make(slug, key, src, dest, box):
    """並べ絵の 1 コマを表紙に切り出す（幅が高さの 1.5 倍以上の並べ絵だけ。1 枚の絵はそのまま縮める）"""
    try:
        from PIL import Image
        with Image.open(src) as im:
            im = im.convert("RGB")
            w, h = im.size
            if w >= h * 1.5:
                im = im.crop((int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h)))
            im.thumbnail((720, 720))
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.stem + ".tmp.jpg")
            im.save(tmp, "JPEG", quality=86)
            tmp.replace(dest)
    except Exception as e:
        print(f"[表紙] {slug}: 素材の画を切り出せませんでした（{e}）", flush=True)
    finally:
        _poster_busy.discard((slug, key))


def summary(project):
    """作品の進み具合を数える"""
    cuts = project.get("cuts", [])
    boards_done = sum(1 for c in cuts if c["board"]["selected"] is not None)
    videos_done = sum(1 for c in cuts if c["video"]["status"] == "done")
    assets_total = sum(len(project["assets"][k]) for k in ASSET_KINDS)
    assets_done = sum(1 for k in ASSET_KINDS for a in project["assets"][k] if a["images"])
    thumbs = []                                           # 一覧カードのサムネイル（人物 → 場所 → 小道具の代表画像、最大 4 枚）
    for k in ASSET_KINDS:
        for a in project["assets"][k]:
            im = primary_image(a)
            if im and len(thumbs) < 4:
                thumbs.append(project["slug"] + "/" + im["path"])
    return {
        "thumbs": thumbs,
        "covers": cover_candidates(project),                   # 一覧カードの表紙の候補（先頭から使える物）
        "created_at": project.get("created_at"),
        "owner": project.get("owner"), "team": project.get("team"), "org": project.get("org"),
        **({"shares": project["shares"]} if isinstance(project.get("shares"), list) else {}),   # v2：組織への共有（権限の判定に使う）
        "archived": bool(project.get("archived")),               # アーカイブ（トップの一覧から隠す）
        "deleted": project.get("deleted") or None,               # ゴミ箱（{at, by, purged_at?}）。統計には残す
        "last_activity": last_activity(project["slug"]),      # 最終更新（誰が・いつ・何を）
        "slug": project["slug"],
        "title_ja": project.get("title_ja") or project["slug"],
        "concept_ja": project.get("concept_ja", ""),
        "logline_ja": project.get("logline_ja", ""),
        "art_style": project.get("style", {}).get("art_style", ""),
        "studio": project.get("settings", {}).get("studio") or "drama",   # Drama Studio ／ Film Studio
        "genres": project.get("settings", {}).get("genres", []),
        "episodes": len(project.get("episodes", [])),
        "scripts_done": sum(1 for e in project.get("episodes", []) if episode_has_script(e)),
        "cuts": len(cuts),
        "assets_done": assets_done,
        "assets_total": assets_total,
        "boards_done": boards_done,
        "videos_done": videos_done,
        "updated_at": project.get("updated_at"),
        "stage": stage(project),
        "short": short_progress(project) if is_short(project) else None,   # Motto Studio Shot の段階バー
    }


def undecided_settings(project):
    """未設定の企画項目（日本語名）。validate と next_step で共用"""
    return [ja for key, ja in (("art_style", "アートスタイル"), ("target_seconds", "1 話の長さ"), ("language", "言語"), ("age_rating", "年齢対象"), ("genres", "ジャンル"))
            if not (project["style"].get(key) if key == "art_style" else project["settings"].get(key))]


NEXT_STAGES = ("settings", "logline", "script", "char_images", "loc_images", "cuts", "prompts", "gen_errors", "videos", "generating", "done")
PHASES = ("企画", "脚本", "素材", "動画", "書き出し")                      # 画面の段階の表示（数字 8/10 でなく名前で見せる）
STAGE_PHASE = {"settings": 0, "logline": 0, "script": 1, "char_images": 2, "loc_images": 2, "cuts": 3, "prompts": 3, "gen_errors": 3, "videos": 3, "generating": 3, "done": 4}


def next_step(project, gen_errors=None):
    """「次にやること」（画面の上に今の段階と次の 1 手を常に出す）。
    最初に満たしていない段階を返す：{stage, text, action{kind,…}, progress{done,total}}"""
    def R(stage, text, action):
        return {"stage": stage, "text": text, "action": action, "progress": {"done": NEXT_STAGES.index(stage), "total": len(NEXT_STAGES) - 1},
                "phase": STAGE_PHASE[stage], "phases": list(PHASES)}
    und = undecided_settings(project)
    if not (project.get("logline_ja") or "").strip():                 # 最初に 5 項目を決めさせない：構想を送ればアシストが設定も提案する
        return R("logline", "構想を送って、方向と概要を決める（設定もアシストが提案します）", {"kind": "assist", "text": "構想をもとに立ち位置を提案して", "tab": "overview"})
    if und:
        return R("settings", "未設定の項目を決める（" + "・".join(und) + "）。アシストに「設定を提案して」と頼んでもよい", {"kind": "tab", "tab": "settings"})
    eps = project.get("episodes") or []
    has_script = lambda e: bool((e.get("scenes") or []) or (e.get("script_md") or "").strip())
    ep = next((e for e in eps if not has_script(e)), None)
    if ep is not None or not eps:
        n = ep.get("n") if ep else 1
        return R("script", f"{ep_name(project, n)}の脚本を書いてもらう", {"kind": "assist", "text": f"{ep_name(project, n)}の脚本を書いて", "tab": "overview"})
    chars_no = [a for a in project["assets"].get("characters", []) if not a.get("images")]
    if chars_no:
        return R("char_images", f"登場人物の画像を作る（残り {len(chars_no)}：" + "・".join(a.get("name_ja") or a["id"] for a in chars_no[:3]) + ("…" if len(chars_no) > 3 else "") + "）", {"kind": "tab", "tab": "characters"})
    locs_no = [a for a in project["assets"].get("locations", []) if not a.get("images")]
    if locs_no:
        return R("loc_images", f"舞台の画像を作る（残り {len(locs_no)}）", {"kind": "tab", "tab": "locations"})
    gaps = [(g, [ja for ja, _sc, f in g["spots"] if f]) for g in uncovered_spots(project) if g["new"]]   # 画像を作った後でシーンに立ち位置を足した（確実に写っていない・作り直せば写る）
    gaps = [(g, js) for g, js in gaps if js]
    if gaps:
        g, js = gaps[0]
        return R("loc_images", f"舞台「{g['name']}」の画像を作り直す（{'・'.join(js[:2])}が写っていない）", {"kind": "tab", "tab": "locations"})
    for e in eps:
        ep_cuts = [c for c in project.get("cuts", []) if c.get("episode") == e["id"]]
        label = f"{ep_name(project, e.get('n'))}" if len(eps) > 1 else ""
        if not ep_cuts:
            return R("cuts", f"{label}の脚本からビートを作る（「動画制作へ進む」）".lstrip("の"), {"kind": "produce", "ep": e["id"]})
        no_prompt = [c for c in ep_cuts if not (c.get("prompt_en") or "").strip()]
        if no_prompt:
            return R("prompts", f"{label}プロンプトを書いてもらう（残り {len(no_prompt)} ビート。動画制作画面を開くと自動で頼みます）", {"kind": "produce", "ep": e["id"]})
        ns = {c["n"] for c in ep_cuts}
        ge = [x for x in (gen_errors or []) if re.match(r"カット (\d+): ", x) and int(re.match(r"カット (\d+): ", x).group(1)) in ns]
        if ge:
            return R("gen_errors", f"{label}生成前のエラーを直す（{len(ge)} 件。「仕上げる」で頼めます）", {"kind": "finish", "ep": e["id"]})
        no_video = [c for c in ep_cuts if selected_version(c, "video") is None]
        generating = [c for c in ep_cuts if any(en.get("status") in ("submitted", "waiting") for en in (c["video"].get("pending") or []))]
        if no_video:
            if generating and len(generating) >= len(no_video):
                return R("generating", f"{label}動画を生成中（{len(generating)} 本）。終わるまで待つ", {"kind": "produce", "ep": e["id"]})
            return R("videos", f"{label}動画を生成する（残り {len(no_video)} ビート。まとめて作るなら「{ep_name(project, e['n'])}のビートを一括生成」）", {"kind": "produce", "ep": e["id"], "night": True})
    return R("done", "全ビートに動画があります。動画制作画面の「エクスポート → ビートごとに書き出し（.zip）」で書き出し、字幕・BGM は動画編集ソフトで仕上げる", {"kind": "produce", "ep": (eps[-1] if eps else {}).get("id")})


def episode_no(project, ep_id):
    """話の id → 話数（無ければ 1）"""
    ep = next((e for e in project.get("episodes", []) if e.get("id") == ep_id), None)
    return (ep or {}).get("n") or 1


def beat_label(project, n):
    """ビートの呼び名（話数が複数なら「何話のビート●●」。通し番号では分かりにくい）。
    複数話の作品は「第 2 話のビート 3」、1 話だけなら「ビート 3」。番号はその話の中での並び順（画面のビート帯と同じ）"""
    cuts = project.get("cuts", [])
    c = next((x for x in cuts if x["n"] == int(n)), None)
    if c is None:
        return f"ビート {n}"
    same = [x for x in cuts if x.get("episode") == c.get("episode")]
    idx = c.get("label") or same.index(c) + 1                            # 表示の番号（途中に足したビートは 3-01）
    eps = project.get("episodes") or []
    ep = next((e for e in eps if e["id"] == c.get("episode")), None)
    return f"{ep_name(project, ep.get('n'))}のビート {idx}" if ep and len(eps) > 1 else f"ビート {idx}"


def relabel_warnings(project, msgs):
    """validate の「カット N: 」を「第 2 話のビート 3（番号 N）: 」に言い換える（アシストと CLI の表示用）"""
    return [re.sub(r"^カット (\d+): ", lambda m: f"{beat_label(project, m.group(1))}（番号 {m.group(1)}）: ", w) for w in msgs]


def stage(project):
    """今どの段階か（UI の左メニューの現在位置）"""
    cuts = project.get("cuts", [])
    if not cuts:
        return 1                                          # 構想（脚本待ち）
    if any(c["video"]["status"] == "done" for c in cuts):
        return 5                                          # 動画
    if any(c["board"]["selected"] is not None for c in cuts):
        return 4                                          # 絵コンテ
    if any(a["images"] for k in ASSET_KINDS for a in project["assets"][k]):
        return 3                                          # 素材
    return 2                                              # 脚本


def new_project(slug, title_ja="", concept_ja="", owner=None):
    """雛形から新しい作品を作る（カットと素材は空）。owner＝作った人のユーザー ID（共有するとき）"""
    if not ID_RE.match(slug):
        raise ValueError("作品名（slug）は英小文字・数字・_ のみ、先頭は英字にしてください")
    if project_path(slug).exists():
        raise FileExistsError(f"作品 '{slug}' はすでにあります")
    with open(TEMPLATE, encoding="utf-8") as f:
        pj = json.load(f)
    pj.update({
        "slug": slug,
        "title_ja": title_ja or slug,
        "concept_ja": concept_ja,
        "logline_ja": "",
        "promise_ja": "",
        "synopsis_ja": "",
        "world_ja": "",
        "created_at": now_iso(),
        "owner": owner, "team": None,                          # 持ち主、チーム
        "episodes": [new_episode(pj, 1)],
        "cuts": [],
    })
    pj["settings"].update({"genres": [], "tropes": [], "tropes_note_ja": "",     # 企画で決める項目は未設定で始める（AI アシストとの会話で埋める）
                           "target_seconds": None, "language": "", "age_rating": ""})
    pj["style"].update({"art_style": "", "visual_en": ""})
    for k in ASSET_KINDS:
        pj["assets"][k] = []
    save(pj)
    paths(pj)
    return pj


def new_from_template(slug):
    """雛形の中身ごとコピーして作る（動作確認用の demo）"""
    with open(TEMPLATE, encoding="utf-8") as f:
        pj = json.load(f)
    pj["slug"] = slug
    pj["created_at"] = now_iso()
    if project_path(slug).exists():
        raise FileExistsError(f"作品 '{slug}' はすでにあります")
    save(pj)
    paths(pj)
    return pj


def set_archived(slug, on, user=None, source="画面"):
    """アーカイブにする／戻す（トップページを軽くする）。トップの一覧から隠すだけで中身は消さない。更新日時は変えない"""
    update_fresh(slug, lambda pj: pj.__setitem__("archived", True) if on else pj.pop("archived", None), touch=False)
    log_activity(slug, "アーカイブにした" if on else "アーカイブから戻した", user=user, source=source)


def delete_project(slug):
    """作品フォルダごと消す（試験の後片付けだけ。画面とコマンドの「削除」は trash → purge で、記録と費用は残す）"""
    shutil.rmtree(PROJECTS_DIR / slug)


TRASH_DAYS = 30                                             # ゴミ箱に入れてから、画像・動画を消すまでの日数
MEDIA_DIRS = ("clips", "assets", "exports", "boards", "review", "uploads", "frames", "original")   # 消すのは大きいファイルだけ
KEEP_FILES = ("project.json", "activity.jsonl", "costs.jsonl")   # 作品の記録・操作の履歴・費用は消さない（統計はいつまでも数える）


def is_deleted(pj):
    return bool((pj or {}).get("deleted"))


def state_of(pj):
    """統計に添える作品の状態：None｜"archived"｜"trash"｜"purged"（統計はいつまでも数え、状態だけ示す）"""
    return deleted_state(pj) or ("archived" if (pj or {}).get("archived") else None)


def state_by_slug(slug):
    try:
        return state_of(json.loads((PROJECTS_DIR / slug / "project.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return "missing"


def deleted_state(pj):
    """None｜"trash"（ゴミ箱。戻せる）｜"purged"（画像・動画を消した。記録だけ残る）"""
    d = (pj or {}).get("deleted")
    return None if not d else ("purged" if d.get("purged_at") else "trash")


def trash(slug, user=None, source="画面"):
    """ゴミ箱に入れる。中身は消さず、一覧・工場・ほかの作品からの参照から外す。TRASH_DAYS 日たつと画像・動画を消す"""
    who = (user or {}).get("id") if isinstance(user, dict) else user
    update_fresh(slug, lambda pj: pj.__setitem__("deleted", {"at": now_iso(), "by": who}), touch=False)
    log_activity(slug, "ゴミ箱に入れた", user=user, source=source)


def restore(slug, user=None, source="画面"):
    pj = load(slug)
    if deleted_state(pj) == "purged":
        raise ValueError("画像・動画をもう消した作品は戻せません（記録と費用だけ残っています）")
    update_fresh(slug, lambda pj: pj.pop("deleted", None), touch=False)
    log_activity(slug, "ゴミ箱から戻した", user=user, source=source)


def purge(slug, user=None, source="画面"):
    """ゴミ箱の作品の画像・動画を消す（元に戻せない）。作品の記録（project.json）・操作の履歴・費用の記録は残し、統計には「削除済み」として出る。返り値：消したバイト数"""
    pj = load(slug)
    if not is_deleted(pj):
        raise ValueError("ゴミ箱に入っていない作品は消せません（先にゴミ箱に入れてください）")
    d = PROJECTS_DIR / slug
    freed = 0
    for name in MEDIA_DIRS:
        sub = d / name
        if sub.is_dir():
            freed += sum(f.stat().st_size for f in sub.rglob("*") if f.is_file())
            shutil.rmtree(sub, ignore_errors=True)
    for f in d.glob("*.bak"):
        freed += f.stat().st_size
        f.unlink()
    who = (user or {}).get("id") if isinstance(user, dict) else user
    update_fresh(slug, lambda p2: p2["deleted"].update(purged_at=now_iso(), purged_by=who, freed=freed), touch=False)
    log_activity(slug, f"画像・動画を消した（{freed / 1e6:.1f} MB。記録と費用は残す）", user=user, source=source)
    return freed


def purge_expired(days=TRASH_DAYS):
    """ゴミ箱に入れて days 日たった作品の画像・動画を消す（サーバーの見回りから 1 時間おき）。返り値：消した作品の slug"""
    import datetime as _dt
    out = []
    limit = (_dt.datetime.now() - _dt.timedelta(days=days)).isoformat(timespec="seconds")
    for pr in list_projects():
        d = pr.get("deleted") or {}
        if d and not d.get("purged_at") and (d.get("at") or "9") < limit:
            try:
                purge(pr["slug"], user=d.get("by"), source="自動（ゴミ箱の期限）")
                out.append(pr["slug"])
            except Exception as e:
                print(f"[ゴミ箱] {pr['slug']}: {e}", flush=True)
    return out


# ----------------------------------------------------------------------
# 素材・カットの操作
# ----------------------------------------------------------------------

def all_assets(project):
    """id → (kind, asset) の辞書。人物の追加の外見（looks）は "id:外見id" のキーで、素材と同じ形の辞書として入る"""
    out = {}
    for k in ASSET_KINDS:
        for a in project["assets"].get(k, []):
            out[a["id"]] = (k, a)
            for lk in a.get("looks", []) or []:
                out[lk["id"]] = (k, lk)
    return out


LOOK_FIELDS = ("name_ja", "name_en", "appearance_ja", "description_en", "image_prompt_en", "short_en", "images", "primary", "extra_refs", "status", "error")


def add_look(project, aid, look_id, name_ja, appearance_ja="", description_en=""):
    """人物に「別の外見」を追加する（場面で見た目が変わるとき）。プロンプトでは @id:外見id で参照する"""
    found = find_asset(project, aid)
    if not found or ":" in aid:
        raise KeyError(f"素材 '{aid}' がありません")
    kind, asset = found
    if not ID_RE.match(look_id):
        raise ValueError("外見の id は英小文字・数字・_ のみ、先頭は英字にしてください")
    full = f"{asset['id']}:{look_id}"
    if full in all_assets(project):
        raise ValueError(f"外見 '{look_id}' はすでにあります")
    look = {"id": full, "look": look_id, "parent": asset["id"], "name_ja": name_ja or look_id, "appearance_ja": appearance_ja,
            "description_en": description_en or asset.get("description_en", ""), "short_en": asset.get("short_en", ""),
            "voice_en": asset.get("voice_en", ""), "images": [], "primary": 0, "extra_refs": [], "status": "pending", "error": None}
    asset.setdefault("looks", []).append(look)
    return look


def delete_look(project, full_id):
    parent_id, _, look_id = full_id.partition(":")
    found = find_asset(project, parent_id)
    if not found:
        raise KeyError(f"素材 '{parent_id}' がありません")
    kind, asset = found
    users = [c["n"] for c in project.get("cuts", []) if "@" + full_id in list(c.get("characters", [])) + list(c.get("props", []))]
    if users:
        raise ValueError(f"@{full_id} はカット {', '.join(map(str, users))} で使われています。先にカットから外してください")
    before = len(asset.get("looks", []))
    asset["looks"] = [lk for lk in asset.get("looks", []) if lk["id"] != full_id]
    if len(asset["looks"]) == before:
        raise KeyError(f"外見 '{full_id}' がありません")
    shutil.rmtree(paths(project)["assets"] / kind / parent_id / "looks" / look_id, ignore_errors=True)
    return kind


def set_main_look(project, full_id):
    """指定した外見を「メイン」にする（メインの中身と入れ替える。画像のパスはそのまま有効）"""
    parent_id, _, look_id = full_id.partition(":")
    kind, asset = find_asset(project, parent_id)
    look = next((lk for lk in asset.get("looks", []) if lk["id"] == full_id), None)
    if look is None:
        raise KeyError(f"外見 '{full_id}' がありません")
    main_name = asset.get("main_look_name_ja") or "デフォルト外見"
    for key in ("appearance_ja", "description_en", "image_prompt_en", "images", "primary", "extra_refs", "status", "error"):
        asset[key], look[key] = look.get(key), asset.get(key)
    asset["main_look_name_ja"], look["name_ja"] = look["name_ja"], main_name
    for c in project.get("cuts", []):                       # カットの参照を入れ替えたメイン／外見に付け替える
        for key in ("characters", "props"):
            c[key] = ["@" + full_id if r == "@" + parent_id else "@" + parent_id if r == "@" + full_id else r for r in c.get(key, [])]



VOICE_EXT = (".wav", ".mp3", ".m4a", ".ogg", ".flac")      # 声の見本（動画モデルの参照音声として渡す）
VOICE_SECONDS = (2.0, 30.0)                                  # Seedance の条件（2〜30 秒）
VOICE_MAX_BYTES = 8 * 1024 * 1024                            # 声の見本の大きさの上限


def set_voice(project, aid, rel_path, name, seconds):
    """人物の声の見本を付ける（外見の違いがあっても声は人物ごとに 1 つ＝親の人物に付ける）"""
    pid = str(aid).lstrip("@").split(":")[0]
    found = find_asset(project, pid)
    if not found or found[0] != "characters":
        raise KeyError(f"人物 '{pid}' がありません")
    found[1]["voice"] = {"path": rel_path, "name": str(name)[:120], "seconds": round(float(seconds), 2), "uploaded_at": now_iso()}
    return found[1]


def clear_voice(project, aid):
    pid = str(aid).lstrip("@").split(":")[0]
    found = find_asset(project, pid)
    if not found:
        raise KeyError(f"人物 '{pid}' がありません")
    found[1].pop("voice", None)
    return found[1]


def narrator_asset(project):
    """語り手の人物（settings.narrator＝人物の id か名前。フレームワークの設計の段が決める）。決めていない・人物表に無ければ None＝だれでもない語り"""
    want = str(((project or {}).get("settings") or {}).get("narrator") or "").strip().lstrip("@")
    if not want:
        return None
    return next((a for a in ((project.get("assets") or {}).get("characters") or []) if want in (a.get("id"), a.get("name_ja"))), None)


def find_asset(project, ref):
    """'@id' または 'id' から素材を探す。無ければ None"""
    aid = ref.lstrip("@")
    return all_assets(project).get(aid)


def primary_image(asset):
    """代表画像（無ければ None）"""
    if not asset["images"]:
        return None
    idx = asset.get("primary") or 0
    idx = min(idx, len(asset["images"]) - 1)
    return asset["images"][idx]



def set_route(project, n, route, by=None):
    """ビートだけ別の動画モデルで作る（route＝動画モデルのキー。"" か "main" で作品のモデルに戻す）。提案が出ていれば、その結末を記録する"""
    from . import models as _Mm
    if route in (None, "", "main"):
        route = None
    elif route not in _Mm.VIDEO_MODELS:
        raise ValueError(f"動画モデル '{route}' はありません")
    c = get_cut(project, n)
    if route is None:
        c.pop("route", None)
    else:
        c["route"] = route
    prop = c.get("route_proposal")
    if prop and prop.get("status") == "proposed":
        prop.update(status="approved" if prop.get("route") == route else "overridden", decided_by=by, decided_at=now_iso())
    return c


def propose_route(project, n, route, reason):
    """アシストの提案（このビートを別の動画モデルで作る。理由つき）。管理者が承認するまで効かない"""
    from . import models as _Mm
    if route not in _Mm.VIDEO_MODELS:
        raise ValueError(f"提案できるのは動画モデルのキーだけです（{', '.join(_Mm.VIDEO_MODELS)}）")
    c = get_cut(project, n)
    c["route_proposal"] = {"route": route, "reason": str(reason or "").strip()[:300], "status": "proposed", "at": now_iso()}
    return c


def decide_route(project, n, approve, by=None):
    """管理者の承認（approve=True で提案どおりに）・見送り"""
    c = get_cut(project, n)
    prop = c.get("route_proposal")
    if not prop or prop.get("status") != "proposed":
        raise ValueError("このビートに承認待ちの提案はありません")
    if approve:
        return set_route(project, n, prop["route"], by)
    prop.update(status="rejected", decided_by=by, decided_at=now_iso())
    return c


def get_cut(project, n):
    for c in project["cuts"]:
        if c["n"] == n:
            return c
    raise KeyError(f"カット {n} がありません")


def add_asset(project, kind, aid, name_ja, description_en, role_ja="", voice_en="", staging_en="", appearance_ja="", personality_ja="", extras_ja="", extras_en=""):
    if kind not in ASSET_KINDS:
        raise ValueError(f"素材の種類が不正です: {kind}")
    if not ID_RE.match(aid):
        raise ValueError("id は英小文字・数字・_ のみ、先頭は英字にしてください")
    if aid in all_assets(project):
        raise ValueError(f"id '{aid}' はすでに使われています")
    asset = {"id": aid, "name_ja": name_ja, "description_en": description_en, "appearance_ja": appearance_ja,
             "images": [], "primary": 0, "status": "pending", "error": None}
    if kind == "characters":
        asset["role_ja"] = role_ja
        asset["voice_en"] = voice_en
        asset["personality_ja"] = personality_ja
    if kind == "locations":
        asset["staging_en"] = staging_en          # 立ち位置・カメラの向き（この場所の全カットに付く）
        asset["extras_ja"] = extras_ja            # 背景の人（画面用の日本語。空＝誰もいない）
        asset["extras_en"] = extras_en            # 背景の人（素材画像と動画の送る文に入る英語）
    project["assets"][kind].append(asset)
    return asset


def delete_asset(project, aid):
    """素材を削除する（カットが参照していれば拒否）。画像フォルダも消す。戻り値は種類"""
    found = find_asset(project, aid)
    if not found:
        raise KeyError(f"素材 '{aid}' がありません")
    kind, asset = found
    if ":" in aid:
        return delete_look(project, aid.lstrip("@"))
    users = [c["n"] for c in project.get("cuts", []) if any(r == "@" + asset["id"] or r.startswith("@" + asset["id"] + ":") for r in list(c.get("characters", [])) + list(c.get("props", [])) + [c.get("location") or ""])]
    if users:
        raise ValueError(f"@{asset['id']} はカット {', '.join(map(str, users))} で使われています。先にカットから外してください")
    project["assets"][kind] = [a for a in project["assets"][kind] if a["id"] != asset["id"]]
    shutil.rmtree(paths(project)["assets"] / kind / asset["id"], ignore_errors=True)
    return kind


def add_image(project, kind, aid, path, source, prompt_en="", note_ja="", upload_url=None):
    """素材に画像を 1 枚追加し、代表にする"""
    _, asset = find_asset(project, aid)
    rel = str(Path(path).relative_to(PROJECTS_DIR / project["slug"]))
    asset["images"].append({"path": rel, "upload_url": upload_url, "upload_url_at": None,
                            "source": source, "prompt_en": prompt_en, "note_ja": note_ja,
                            "created_at": now_iso()})
    asset["primary"] = len(asset["images"]) - 1
    asset["status"] = "done"
    asset["error"] = None
    return asset["images"][-1]


def toggle_ref(project, aid, idx, on):
    """代表画像以外の画像を「参照に含める」（extra_refs）に入れる／外す。場所の別アングルなどに使う"""
    _, asset = find_asset(project, aid)
    if not 0 <= idx < len(asset["images"]):
        raise IndexError("画像の番号が範囲外です")
    refs = [i for i in asset.get("extra_refs", []) if isinstance(i, int) and 0 <= i < len(asset["images"])]
    if on and idx not in refs and idx != asset["primary"]:
        refs.append(idx)
    if not on and idx in refs:
        refs.remove(idx)
    asset["extra_refs"] = sorted(refs)
    for c in project["cuts"]:                          # 参照が変わったので、この素材を使うカットは絵コンテ作り直し
        if "@" + aid in list(c.get("characters", [])) + list(c.get("props", [])) + [c.get("location")]:
            mark_dirty(project, c["n"], board=True)


def remove_image(project, aid, idx):
    """素材の画像を 1 枚だけ削除する（ファイルも消す）。代表・参照の番号を詰め直す。
    カードに取り込んだ画像だけを消すボタン用"""
    _, asset = find_asset(project, aid)
    imgs = asset["images"]
    if not 0 <= idx < len(imgs):
        raise IndexError("画像の番号が範囲外です")
    removed = imgs.pop(idx)
    prim = asset.get("primary") or 0
    was_primary = idx == prim
    if idx < prim:
        prim -= 1
    asset["primary"] = max(0, min(prim, len(imgs) - 1))
    asset["extra_refs"] = sorted({(i - 1 if i > idx else i) for i in asset.get("extra_refs", []) if isinstance(i, int) and i != idx and 0 <= i <= len(imgs)} - {asset["primary"]})
    if not imgs:
        asset["status"] = "pending"
    try:                                                   # ほかの画像と同じファイルを指していなければ消す
        if removed.get("path") and not any(im.get("path") == removed["path"] for im in imgs):
            (PROJECTS_DIR / project["slug"] / removed["path"]).unlink(missing_ok=True)
    except OSError:
        pass
    if was_primary:                                        # 代表が変わった＝参照画像が変わった。この素材を使うカットは作り直しの印
        for c in project["cuts"]:
            if "@" + aid in list(c.get("characters", [])) + list(c.get("props", [])) + [c.get("location")]:
                mark_dirty(project, c["n"], board=True)
    return removed


def set_primary(project, aid, idx):
    _, asset = find_asset(project, aid)
    if not 0 <= idx < len(asset["images"]):
        raise IndexError("画像の番号が範囲外です")
    asset["primary"] = idx


def mark_dirty(project, n, board=True, video=True):
    """カットの内容が変わったので作り直しが必要、と印を付ける"""
    c = get_cut(project, n)
    if board:
        c["board"]["dirty"] = True
    if video:
        c["video"]["dirty"] = True


def add_version(project, n, kind, entry):
    """絵コンテ／動画のバージョンを追加して採用する。kind = 'board' | 'video'"""
    c = get_cut(project, n)
    entry.setdefault("created_at", now_iso())
    c[kind]["versions"].append(entry)
    c[kind]["selected"] = len(c[kind]["versions"]) - 1
    c[kind]["dirty"] = False
    if kind == "video":
        c["video"]["status"] = "done"
        c["video"]["error"] = None
        refresh_video_status(c)                                    # 見張り中のキューが残っていれば submitted のまま
    else:
        c["board"]["status"] = "done"
    return entry


def select_version(project, n, kind, idx):
    c = get_cut(project, n)
    if not 0 <= idx < len(c[kind]["versions"]):
        raise IndexError("バージョン番号が範囲外です")
    c[kind]["selected"] = idx


def refresh_video_status(cut):
    """video.status の要約を作り直す（生成中のキュー video.pending[] を複数持てるようにした）：
    submitted＝見張り中のキューがある／done＝採用できる版がある／blocked・failed＝最後のキューが失敗／pending＝何も無い"""
    v = cut["video"]
    pend = v.setdefault("pending", [])
    if any(e.get("status") in ("submitted", "waiting") for e in pend):   # waiting＝Motto Studio の順番待ち
        v["status"] = "submitted"
    elif v.get("versions"):
        v["status"] = "done"
    elif pend and pend[-1].get("status") in ("blocked", "failed"):
        v["status"] = pend[-1]["status"]
    else:
        v["status"] = "pending"
    v["error"] = next((e.get("error") for e in reversed(pend) if e.get("status") in ("blocked", "failed")), None)
    return v["status"]


def selected_version(cut, kind):
    """採用中のバージョン（無ければ None）"""
    sel = cut[kind]["selected"]
    if sel is None or not cut[kind]["versions"]:
        return None
    return cut[kind]["versions"][min(sel, len(cut[kind]["versions"]) - 1)]


PUBLISH_PLATFORMS = {                                       # 公開用の文（動画サイトに上げるタイトル・説明・タグをアシストが提案）。話ごと
    "youtube": ("title", "description", "tags"), "tiktok": ("caption",), "instagram": ("caption",)}
PUBLISH_APP = ("title", "synopsis", "genres", "tags")        # ショートドラマの専用アプリ（作品全体）


def merge_publish(project, patch):
    """project["publish"] = {app:{title,synopsis,genres,tags}, episodes:{ep_id:{youtube:{title,description,tags}, tiktok:{caption}, instagram:{caption}}}, note}
    に patch を重ねる（知らない項目は捨てる）"""
    pub = project.setdefault("publish", {})
    if isinstance(patch.get("app"), dict):
        app = pub.setdefault("app", {})
        for k in PUBLISH_APP:
            if k in patch["app"]:
                app[k] = patch["app"][k]
    for ep_id, ep_patch in (patch.get("episodes") or {}).items():
        if not any(e["id"] == ep_id for e in project.get("episodes", [])) or not isinstance(ep_patch, dict):
            continue
        ep = pub.setdefault("episodes", {}).setdefault(ep_id, {})
        for plat, keys in PUBLISH_PLATFORMS.items():
            if isinstance(ep_patch.get(plat), dict):
                d = ep.setdefault(plat, {})
                for k in keys:
                    if k in ep_patch[plat]:
                        d[k] = ep_patch[plat][k]
    if "note" in patch:
        pub["note"] = patch["note"]
    pub["updated_at"] = now_iso()


def reset_unmade_framework_eps(project):
    """フレームワークを変えたとき、まだビートの無い話の段の進み具合と失敗の記録を消す（次の全自動で、新しい版の脚本の段から書き直す）。
    ビートのある話（作り終えた・作っている話）と、全話の設計（series）はそのまま。
    前は版を変えても済んだ段は古い版の答えのまま続き、新しい版で書き直せなかった（切り替えたら書き直す）"""
    fw = project.get("framework") or {}
    have = {c.get("episode") for c in project.get("cuts") or [] if not c.get("orphan")}
    for eid in [e for e in (fw.get("eps") or {}) if e not in have]:
        fw["eps"].pop(eid)
        for key in [k for k in (fw.get("errors") or {}) if k.startswith(eid + ":")]:
            fw["errors"].pop(key)


def update_fields(project, patch):
    """UI からの部分更新。対応する項目だけ上書きし、影響するカットに dirty を付ける"""
    if isinstance(patch.get("publish"), dict):
        merge_publish(project, patch["publish"])
    for key in ("title_ja", "concept_ja", "logline_ja", "promise_ja", "synopsis_ja", "world_ja", "bible_md"):   # bible_md＝長編のバイブル
        if key in patch:
            project[key] = patch[key]
    if "settings" in patch:
        patch["settings"] = {k: v for k, v in patch["settings"].items() if k not in ("assist_model", "assist_effort")}   # アシストのモデル・深さは固定。画面やコマンドから変えさせない
        old_fw = project["settings"].get("framework") or ""
        project["settings"].update(patch["settings"])
        if (project["settings"].get("framework") or "") != old_fw:
            reset_unmade_framework_eps(project)
        if "video_model" in patch["settings"] and patch["settings"]["video_model"] not in _Mm_enabled():
            raise ValueError(f"動画モデル '{patch['settings']['video_model']}' はいま選べません")
        if "speech_tempo" in patch["settings"]:
            project["settings"]["speech_tempo_manual"] = True     # 画面で選んだ速さ（ジャンルでは変えない。基本は普通）
    if "style" in patch:
        if (patch["style"].get("art_style") or "") and patch["style"]["art_style"] != project["style"].get("art_style"):
            from . import framework as FW, presets
            ok = FW.styles_of(project)
            if ok and patch["style"]["art_style"] not in ok:            # FW が画風を決めている作品（Spine v8.1 はスターだけ）
                raise ValueError("この作品のフレームワークでは、画風は " + "・".join(presets.art_style(k)["ja"] for k in ok) + " だけ選べます")
        if "art_style" in patch["style"] and patch["style"]["art_style"] != project["style"].get("art_style") and "visual_en" not in patch["style"]:
            from . import presets                                        # アートスタイルを変えたら画風文もそのプリセットに差し替える
            project["style"]["visual_en"] = presets.art_style(patch["style"]["art_style"])["en"]
        project["style"].update(patch["style"])
    for ep_patch in patch.get("episodes", []):
        ep = next((e for e in project.get("episodes", []) if e["id"] == ep_patch.get("id")), None)
        if ep is None:
            continue
        for key in ("title_ja", "summary_ja", "script_md", "scenes", "act", "end_state_md", "twist"):   # twist＝その話の反転の型（TWIST_TYPES）。act・end_state_md＝長編の幕と章の終わりの状態
            if key in ep_patch:
                ep[key] = ep_patch[key]
    for cp in patch.get("cuts", []):
        c = get_cut(project, cp["n"])
        changed = False
        for key in ("action_ja", "prompt_en", "camera_en", "camera_sel", "camera_who", "camera_extra_en", "acting", "extra_ja", "dialogue", "telop", "characters", "props", "location", "mode", "trim", "beat", "seconds", "negative_en", "episode", "placements", "blocking_en", "action_en", "prompt_ja", "prompt_en_stale", "ack_warnings", "keyframe", "keyframe_on", "plan"):
            if key in cp and cp[key] != c.get(key):
                c[key] = cp[key]
                changed = True
                if key in ("characters", "props", "location"):
                    c["refs_manual"] = True                            # 画面で参照を手直しした印（脚本から更新しても上書きしない。ただし「映る:」の宣言があればそちらが勝つ）
                    c["refs_source"] = "manual"
        if cp.get("refs_manual") is False:
            c["refs_manual"] = False
        if "camera_sel" in cp:                                        # チップ選択から英語を組み立てて保存
            from . import camera as CAM
            c["camera_en"] = CAM.compose(c.get("camera_sel"), c.get("camera_who"), c.get("camera_extra_en", ""))
        if changed:
            if "prompt_ja" in cp and "prompt_en" not in cp and (c.get("prompt_en") or "").strip():
                c["prompt_en_stale"] = True                       # 日本語版だけ変わった → 送信用の英語版が古い（画面で「英語版を更新」を促す）
            if "prompt_en" in cp:
                c["prompt_en_stale"] = False
            if "prompt_en" in cp or "prompt_ja" in cp:
                apply_on_screen(project, c)                       # 「映る:」の宣言 → 参照
            mark_dirty(project, c["n"], board=any(k in cp for k in ("prompt_en", "camera_en", "camera_sel", "camera_who", "camera_extra_en", "characters", "props", "location", "extra_ja")))
    for kind in ASSET_KINDS:
        for ap in patch.get("assets", {}).get(kind, []):
            found = find_asset(project, ap["id"])
            if not found:
                continue
            _, a = found
            if "image_prompt_en" not in ap and any(k in ap and ap[k] != a.get(k, "") for k in ("description_en", "appearance_ja")):
                a.pop("image_prompt_en", None)                       # 見た目を画面で直したら、FW が書いた画像の文は古いので外す（次の画像は見た目の文から作る）
            for key in ("name_ja", "name_en", "role_ja", "description_en", "image_prompt_en", "voice_en", "staging_en", "extras_ja", "extras_en", "appearance_ja", "personality_ja", "short_en", "shows_en", "anchors", "minor"):   # shows_en＝見せる物の文字・画面の中身
                if key in ap:
                    if key == "staging_en" and ap[key] != a.get(key, ""):        # 立ち位置が変わったら、その場所のカットは絵コンテ作り直し
                        for c in project["cuts"]:
                            if c.get("location") == "@" + a["id"]:
                                mark_dirty(project, c["n"], board=True)
                    a[key] = ap[key]


def _renumber(project):
    """カットの n を 1 から振り直す（生成済みファイルのパスは versions に入っているので影響しない）"""
    for i, c in enumerate(project["cuts"], 1):
        c["n"] = i


def new_cut(project, like=None):
    """空のカット。like（隣のカット）があれば場所と秒数を引き継ぐ"""
    import uuid
    return {"n": 0, "id": uuid.uuid4().hex[:8], "beat": (like or {}).get("beat", "setup"), "location": (like or {}).get("location"),
            "characters": [], "props": [], "action_ja": "", "prompt_ja": "", "prompt_en": "", "camera_en": "", "extra_ja": "", "negative_en": "",
            "seconds": (like or {}).get("seconds") or project["settings"].get("cut_seconds", 8),
            "dialogue": [], "telop": [], "mode": "storyboard", "trim": None,
            "board": {"status": "pending", "versions": [], "selected": None, "dirty": False},
            "video": {"status": "pending", "endpoint": None, "request_id": None, "submitted_at": None, "attempts": 0,
                      "error": None, "versions": [], "selected": None, "dirty": False, "pending": []}}


def _exact_id(project, kind, ref):
    """素材の id か name_ja の完全一致だけで id を引く（あいまい一致はしない。無ければ None）"""
    ref = (ref or "").strip().lstrip("@")
    if not ref:
        return None
    for a in project["assets"].get(kind, []):
        if a["id"] == ref or (a.get("name_ja") or "").strip() == ref:
            return a["id"]
        for lk in a.get("looks", []) or []:                     # 外見 id:look もそのまま受ける
            if lk["id"] == ref:
                return lk["id"]
    return None


KANJI_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf々〆]")           # 漢字（読みに残っていてはいけない）


def speech_problem(text, speech):
    """セリフの読み（speech）の問題を日本語で返す。無ければ None。読みは ひらがな／カタカナ／ー／、。！？／空白 だけ（正しく読み上げるため）"""
    if not (text or "").strip():
        return None
    sp = (speech or "").strip()
    if not sp:
        return "読み（speech）がありません"
    if KANJI_RE.search(sp):
        return f"読みに漢字が残っています《{sp}》"
    if re.search(r"[0-9０-９]", sp):
        return f"読みに数字が残っています《{sp}》"
    if re.search(r"[A-Za-zＡ-Ｚａ-ｚ]", sp):
        return f"読みにローマ字が残っています《{sp}》（カタカナで書く）"
    return None


def apply_on_screen(project, cut):
    """プロンプトの「映る:」宣言から、そのビートの参照（characters / props）を決める（参照は宣言だけで決める）。
    英語版に宣言があればそれ、無ければ日本語版。宣言が無いカットは何もしない。戻り値：変えたら True"""
    from . import prompts as _pr
    text = cut.get("prompt_en") if _pr.has_on_screen(cut.get("prompt_en")) else (cut.get("prompt_ja") if _pr.has_on_screen(cut.get("prompt_ja")) else None)
    if text is None:
        return False
    assets = all_assets(project)
    chars, props = [], []
    for mid in _pr.on_screen_refs(text):
        if mid not in assets:
            continue
        kind = assets[mid][0]
        if kind == "characters" and "@" + mid not in chars:
            chars.append("@" + mid)
        elif kind == "props" and "@" + mid not in props:
            props.append("@" + mid)
    cut["characters"], cut["props"], cut["refs_source"], cut["refs_manual"] = chars, props, "declared", False
    return True                                                      # 宣言があった（内容が同じでも True。変化の有無は呼び手が比べる）


TO_ALL, TO_SELF, TO_OFF = "全員", "独り言", "画面外"                # 話す相手（to）の特別な値（人物の name_ja か、この 3 つ）
VIA_INNER = "心の声"                                               # 行の via のうち、本人が映ったまま口を閉じ、本人の声で鳴る考え（電話・録音と違い本人は映る。口に出さずに心の中で思う）
GAZE_KINDS = ("見る", "手元", "そらす", "遠く", "後で見る")
TEMPO_KINDS = {"平静": 7.5, "速い": 9.5, "遅い": 5.5}                 # 行ごとの話す速さ（lines[].tempo、モーラ/秒。調査：日常会話 6.6〜8、口論 9〜10、衝撃・悲嘆 5〜6。国語研 CEJC・日本音響学会誌）
def plan_pauses(plan):
    """演出表の間（plan.pauses）のうち、正しい形（{after_line, kind, sec, why, fill_en} の組）のものだけ。
    アシストが書いている途中に文字列などが入っても、画面や送る文を止めない（"0-3s …" の文字列が入り作品が開けなくなったことがある）"""
    pz = (plan or {}).get("pauses") if isinstance(plan, dict) else None
    return [x for x in pz if isinstance(x, dict)] if isinstance(pz, list) else []


def _num(x, default=0.0):
    """数として読めなければ default（演出表の秒数が「3秒」などと書かれても止めない）"""
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


PAUSE_KINDS = {"かぶせ": (0.0, 0.1), "通常": (0.2, 0.5), "溜め": (0.6, 1.2), "衝撃": (1.5, 2.0)}   # 間の 4 段（cuts[].plan.pauses[].kind。Stivers 2009・Shiwa 2009・遠藤 2015）
AFFECT_KINDS = ("サスペンス", "好奇心", "驚き")                      # ビートで起こす感情（Brewer & Lichtenstein 1982）
EMOTION_WORDS_RE = re.compile(r"(悲しい|うれしい|嬉しい|楽しい|寂しい|さみしい|つらい|辛い|苦しい|くやしい|悔しい|怖い|こわい|許せない|腹が立つ|むかつく|大好き|愛してる|憎い|不安だ|幸せだ)")   # 感情をそのまま言う語（1 シーン 3 行まで。新井一・坂元裕二・CHI 2025 の「不要な説明」）            # 視線の細部（lines[].gaze。必ずしも特定の誰かを見て話すわけではない）：相手を見て／手元・物を見ながら／目をそらして／遠くを見て／言い切ってから相手を見る
ADDRESS_WORDS_RE = re.compile(r"(あなた|あんた|お前|おまえ|きみ|君|おたく|そちら|先生|社長|部長|課長|係長|店長|主任|先輩|後輩|お母さん|お父さん|母さん|父さん|ママ|パパ|おばあちゃん|おじいちゃん|お兄ちゃん|お姉ちゃん|兄さん|姉さん|奥さん|旦那|お客さん|お客様|皆さん|みんな|みなさん|ねえ|なあ|おい|ちょっと)")


def _char_id(project, ref):
    """相手の名前 → 人物の id。完全一致のほか、人物表の名前の頭か終わりで 1 人にだけ当たる書き方（「絵茉の母・絵里子」の「絵里子」）も読む。話す人の読み方（framework._speaker_names）と同じ
    （演技の欄が相手を名前で書くと、相手なしとして生成の前の点検で止まっていた）"""
    cid = _exact_id(project, "characters", ref)
    if cid:
        return cid
    r = (ref or "").strip().lstrip("@")
    hits = [a["id"] for a in project["assets"].get("characters", []) if len(r) >= 2 and ((a.get("name_ja") or "").startswith(r) or (a.get("name_ja") or "").endswith(r))]
    return hits[0] if len(hits) == 1 else None


def to_kind(project, to):
    """行の to → ("person", 本体 id) / ("all", None) / ("self", None) / ("offscreen", id か None) / ("unknown", None) / ("none", None)。
    「画面外」は「画面外：佐伯」「画面外の佐伯」のように名前を添えてもよい（視線の向きに使う）"""
    t = (to or "").strip()
    if not t:
        return ("none", None)
    if t == TO_ALL or t in ("みんな", "その場の全員"):
        return ("all", None)
    if t == TO_SELF or t in ("自分", "ひとりごと"):
        return ("self", None)
    if TO_OFF in t:
        rest = re.sub(r"画面外[：:の ]*", "", t).strip()
        cid = _char_id(project, rest) if rest else None
        return ("offscreen", cid.split(":")[0] if cid else None)
    cid = _char_id(project, t)
    if cid:
        return ("person", cid.split(":")[0])
    part = [c["id"] for c in (project.get("assets") or {}).get("characters") or []      # 姓だけ・名だけ（「誠」＝森川誠）：当てはまる人物が 1 人だけのとき、その人（演技の欄が名だけで書き、3 回直らず止まった）
            if (n := re.sub(r"\s+", "", c.get("name_ja") or "")) and n != t and (n.startswith(t) or n.endswith(t))]
    if len(part) == 1:
        return ("person", part[0])
    pid = _exact_id(project, "props", t)                              # 物に話しかける（骨壺・スマホ・写真）＝視線はその物へ
    return ("object", pid) if pid else ("unknown", None)


def _name_aliases(project, cast_ids):
    """場面の出演者ごとに、ト書きで使われる呼び名（姓名・空白なし・名前だけ）を返す。名前だけは場面内で一意なときだけ"""
    base = [(cid, find_asset(project, cid.split(":")[0])) for cid in cast_ids]
    tokens_all = {}
    for cid, found in base:
        name = ((found[1].get("name_ja") if found else "") or "").strip()
        for t in re.split(r"[ 　・]+", name):
            if len(t) >= 2:
                tokens_all.setdefault(t, set()).add(cid.split(":")[0])
    out = {}
    for cid, found in base:
        name = ((found[1].get("name_ja") if found else "") or "").strip()
        al = [a for a in (name, name.replace(" ", "").replace("　", "")) if a]
        al += [t for t in re.split(r"[ 　・]+", name) if len(t) >= 2 and len(tokens_all.get(t, ())) == 1]
        out[cid] = sorted(set(al), key=len, reverse=True)
    return out


def _beat_characters(project, lines, cast_ids, look_of, speakers, prev_chars):
    """このビートに映る人物（参照）を決める：話す人 → ト書き・演技指示に名前が出る人 → 既存プロンプトの @id。
    誰も見つからなければ直前のビートの人物（無言の反応など）、それも無ければ場面の出演者全員。順序は話す人が先"""
    aliases = _name_aliases(project, cast_ids)
    texts = []
    for l in lines:
        if l.get("kind") != "line":
            texts.append(l.get("text") or "")
        if l.get("direction"):
            texts.append(l["direction"])
    blob = "\n".join(texts)
    found = [look_of.get(i, i) for i in speakers]
    for cid in cast_ids:
        if cid in found:
            continue
        if any(a in blob for a in aliases.get(cid, [])):
            found.append(cid)
    for m in mentions(blob):                                           # ト書きに @id で直接書かれた人物
        cid = _exact_id(project, "characters", m)
        if cid:
            cid = look_of.get(cid.split(":")[0], cid) if ":" not in cid else cid
            if cid not in found:
                found.append(cid)
    for l in lines:                                                    # 話しかける相手（to）も映る（相手の参照漏れが多いため）。「画面外」と書いた相手は除く
        if l.get("kind") == "line" and l.get("to") and "画面外" not in (l.get("direction") or "") and to_kind(project, l.get("to"))[0] == "person":
            cid = _exact_id(project, "characters", l["to"])
            if cid and cid.split(":")[0] not in {f.split(":")[0] for f in found}:
                found.append(look_of.get(cid.split(":")[0], cid) if ":" not in cid else cid)
    if found:
        return found
    return list(prev_chars) if prev_chars else list(cast_ids)


EXIT_RE = re.compile(r"退場|去る|去って|出て行く|出ていく|立ち去|部屋を出|店を出|外へ出")   # ト書きの退場を表す語


HONORIFIC_RE = re.compile(r"(さん|くん|君|ちゃん|様|さま|殿|先生|先輩|社長|部長|課長|係長|会長|委員長|店長|院長|校長|監督)$")   # 呼び方の敬称・役職


def _call_names(project, cast_ids):
    """場面の人物ごとに、ほかの人物からの呼び方（calls）から敬称を外した呼び名（「剛田さん」→「剛田」）。場面の中で 1 人にしか当たらないものだけ。
    name_ja「剛田誠一」のように区切りが無いと、ト書きの「剛田が…出ていく」を退場として拾えなかった"""
    bases = {cid.split(":")[0]: cid for cid in cast_ids}
    names = {}
    for a in (project.get("assets") or {}).get("characters") or []:
        for to, call in (a.get("calls") or {}).items():
            n = HONORIFIC_RE.sub("", call.strip()) if isinstance(call, str) else ""
            if to in bases and len(n) >= 2:
                names.setdefault(n, set()).add(to)
    out = {}
    for n, who in names.items():
        if len(who) == 1:
            out.setdefault(bases[next(iter(who))], []).append(n)
    return out


def _exits_in(project, lines, cast_ids, aliases):
    """このビートの行で退場する人物（本体 id の集合）：行の exit（@id のリスト）か、ト書き・演技指示に退場の語＋名前"""
    out = set()
    for l in lines:
        for x in (l.get("exit") or []):
            cid = _exact_id(project, "characters", str(x).lstrip("@"))
            if cid:
                out.add(cid.split(":")[0])
        text = (l.get("text") if l.get("kind") != "line" else "") or ""
        text += " " + (l.get("direction") or "")
        if EXIT_RE.search(text):
            calls = _call_names(project, cast_ids)                     # 姓や名だけで書かれた人も拾う（「剛田が…出ていく」）
            for cid in cast_ids:
                if any(a in text for a in aliases.get(cid, []) + calls.get(cid, [])):
                    out.add(cid.split(":")[0])
                elif l.get("kind") == "line" and _exact_id(project, "characters", l.get("char") or "") == cid and EXIT_RE.search(l.get("direction") or ""):
                    out.add(cid.split(":")[0])            # 「（去りながら）」のような自分の演技指示
    return out


def sync_cuts_from_scenes(project, ep_id):
    """エピソードの脚本（scenes → ショット）から、1 ショット＝1 カットを作る／更新する。
    参照（場所・人物・小道具）はシーンの location_id / cast_ids / prop_ids と、行の話者（name_ja の完全一致）からだけ作る。
    cast_ids に "id:look"（人物の別の外見）があれば、その場面ではその人物の参照をその外見にする（話者の name_ja 一致でも同じ）。
    既存のカット（shot_ref が同じ）は秒数・セリフ・登場・場所を更新し、prompt_en やカメラ・動画は残す。
    refs_manual（画面で参照を手直しした印）のあるカットは参照を上書きしない。
    脚本から消えたショットのカットは、動画が無ければ消す。戻り値は (作った数, 更新した数, 消した数)"""
    ep = next((e for e in project.get("episodes", []) if e["id"] == ep_id), None)
    if ep is None:
        raise KeyError(f"エピソード {ep_id} がありません")
    existing = {c.get("shot_ref"): c for c in project["cuts"] if c.get("episode") == ep_id and c.get("shot_ref")}
    keep_refs, new_cuts, made, updated = set(), [], 0, 0
    shot_no = 0
    for si, sc in enumerate(ep.get("scenes", []) or []):
        loc = _exact_id(project, "locations", sc.get("location_id")) or _exact_id(project, "locations", sc.get("location"))
        cast_ids, unresolved, look_of = [], [], {}          # look_of: 人物 id → このシーンでの外見 id（cast_ids に "misaki:suit" と書かれたとき）
        for ref in (sc.get("cast_ids") or []) + (sc.get("cast") or []):
            cid = _exact_id(project, "characters", ref)
            if cid and ":" in cid:
                look_of[cid.split(":")[0]] = cid
            if cid and cid not in cast_ids:
                cast_ids.append(cid)
            elif not cid and ref not in unresolved:
                unresolved.append(ref)
        cast_ids = [look_of.get(i, i) for i in cast_ids]      # 外見が指定された人物は、その場面ではその外見だけを参照にする（メインと二重にしない）
        cast_ids = [i for n, i in enumerate(cast_ids) if i not in cast_ids[:n]]
        prop_ids = [i for i in (_exact_id(project, "props", r) for r in (sc.get("prop_ids") or [])) if i]
        if not loc and sc.get("location"):
            unresolved.append(sc["location"])
        prev_chars = []                                          # 直前のビートに映った人物（名前の出ない無言のビートに引き継ぐ）
        gone = set()                                              # このシーンで退場した人物（本体 id）。退場した次のビートから立ち位置・参照に出さない
        aliases_sc = _name_aliases(project, cast_ids)
        for shi, (lines, secs) in enumerate(scene_shots(sc)):
            shot_no += 1
            ref = f"{sc.get('id') or 's' + str(si + 1)}#{shi}"
            keep_refs.add(ref)
            dialogue, speakers, actions, missing = [], [], [], list(unresolved)
            for l in lines:
                if l.get("kind") == "line":
                    who = l.get("char") or ""
                    cid = None if who in ("テロップ", NARRATOR) else _exact_id(project, "characters", who)
                    if cid:
                        d = {"char": "@" + cid, "ja": l.get("text", ""), **({"speech": l["speech"]} if l.get("speech") else {}), **({"via": l["via"]} if l.get("via") else {})}   # via：電話・録音など画面にいない人の声（本人は映らない）
                        for k in ("voice_en", "face_en", "direction_en", "gaze", "tempo", "tactic", "shift"):  # 声の出し方・表情・演技指示（英語）・視線の細部・速さ・戦術・敬語の切り替え
                            v = l.get(k)
                            v = v.strip() if isinstance(v, str) else v   # shift は true／false（文字として strip すると落ちる）
                            if v:
                                d[k] = v
                        kind_to, to_id = to_kind(project, l.get("to"))    # 誰に向かって話すか（視線の相手。全員／独り言／画面外（名前）も持てる）
                        if kind_to == "person":
                            d["to"] = "@" + to_id
                        elif kind_to == "offscreen":
                            d["to"] = ("@" + to_id) if to_id else TO_OFF
                            d["to_offscreen"] = True
                        elif kind_to in ("all", "self"):
                            d["to"] = TO_ALL if kind_to == "all" else TO_SELF
                        elif kind_to == "object":
                            d["to"] = "@" + to_id
                            d["to_object"] = True
                        dialogue.append(d)
                        if cid not in speakers and (not l.get("via") or l.get("via") == VIA_INNER):   # 心の声の人は映っている
                            speakers.append(cid)
                    elif who == NARRATOR:                              # ナレーション：話者は素材ではなく、画面外の語りとして読み上げる
                        dialogue.append({"char": NARRATOR, "ja": l.get("text", ""), **({"speech": l["speech"]} if l.get("speech") else {})})
                    elif who == "テロップ":
                        actions.append("（テロップ）" + l.get("text", ""))
                    else:
                        actions.append(f"{who}「{l.get('text', '')}」")
                        if who not in missing:
                            missing.append(who)
                    if l.get("direction"):
                        actions.append(f"（{who}：{l['direction']}）")
                else:
                    actions.append(l.get("text", ""))
            actions_en = []
            for l in lines:                                        # 英語のト書き（lines[].en / direction_en）→ cuts[].action_en
                if l.get("kind") == "action":
                    actions_en.append((l.get("en") or "").strip())
                elif l.get("char") not in ("テロップ",):
                    if l.get("direction_en"):
                        actions_en.append(f"({l.get('char')}: {l['direction_en'].strip()})")
                    if l.get("en"):
                        actions_en.append(f"{l.get('char')}: \"{l['en'].strip()}\"")
            c = existing.get(ref)
            beat_chars = _beat_characters(project, lines, cast_ids, look_of, speakers, prev_chars)   # 宣言が無いビートの推測：話す人・ト書きの名前（プロンプトの @id からは推測しない）
            beat_chars = [i for i in beat_chars if i.split(":")[0] not in gone or i in [look_of.get(x, x) for x in speakers]]   # 退場済みは外す（このビートで話すなら残す）
            prev_chars = beat_chars
            chars = ["@" + i for i in beat_chars]
            spk = [d.get("char") for d in dialogue if d.get("char") != NARRATOR and not d.get("via")]
            for di, d in enumerate(dialogue):                      # 相手が未指定なら：直前（無ければ直後）の別の話者＝返事の相手。それも無ければ、このビートに映る他の人物が 1 人だけのときその人
                if d.get("to") or d.get("char") == NARRATOR or d.get("via"):
                    continue
                me = d["char"].lstrip("@").split(":")[0]
                partner = next((w for w in reversed(spk[:di]) if w and w.lstrip("@").split(":")[0] != me), None) \
                    or next((w for w in spk[di + 1:] if w and w.lstrip("@").split(":")[0] != me), None)
                if partner:
                    d["to"] = "@" + look_of.get(partner.lstrip("@"), partner.lstrip("@"))
                    continue
                others = [i for i in beat_chars if i.split(":")[0] != me]
                if len(others) == 1:
                    d["to"] = "@" + others[0]
            patch = {"episode": ep_id, "shot_ref": ref, "seconds": max(1.0, round(secs, 1)) if secs else project["settings"].get("cut_seconds", 8),
                     "seconds_est": estimate_beat_seconds(lines, speech_cps(project), speech_pad(project)),          # 内容から計算した目安（validate がずれを警告する）
                     "action_ja": " ".join(a for a in actions if a).strip() or (sc.get("story") or ""), "dialogue": dialogue,
                     "scene_title": f"シーン {si + 1}　{sc.get('location') or ''}（{sc.get('setting') or ''}）", "shot_no": shot_no,
                     "unresolved": missing,
                     "telop": [{"text": l.get("text", ""), "start": 0, "end": min(3, max(1, round(secs or 3))), "pos": "bottom"} for l in lines if l.get("kind") == "line" and l.get("char") == "テロップ"][:1]}
            placements = {}                                       # シーンの配置（blocking: 人物 id → アンカー id か自由記述）をカットに写す（毎回上書き。脚本が真実）
            for who, where in (sc.get("blocking") or {}).items():
                wid = _exact_id(project, "characters", who)
                if wid and where and wid.split(":")[0] not in gone:
                    placements["@" + look_of.get(wid.split(":")[0], wid)] = where
            patch["placements"] = placements
            gone |= _exits_in(project, lines, cast_ids, aliases_sc)   # このビートで退場した人物は次のビートから外す（このビートは出て行く動作を描くので残す）
            for l in lines:                                        # 行の look で、着る・脱ぐ人の姿を次のビートから替える（このビートは着る・脱ぐ動作を前の姿で描く）
                for x in (l.get("look") if isinstance(l.get("look"), list) else [l.get("look")] if l.get("look") else []):
                    cid = _exact_id(project, "characters", str(x).lstrip("@"))
                    base = cid.split(":")[0] if cid else ""
                    if not base or base not in {i.split(":")[0] for i in cast_ids}:
                        continue
                    if ":" in cid:
                        look_of[base] = cid
                    else:
                        look_of.pop(base, None)
                    swap = lambda ids: [cid if i.split(":")[0] == base else i for i in ids]
                    cast_ids, prev_chars = swap(cast_ids), swap(prev_chars)
                    aliases_sc = _name_aliases(project, cast_ids)
            patch["blocking_en"] = (sc.get("blocking_en") or "").strip()
            patch["action_en"] = " ".join(a for a in actions_en if a).strip()
            refs_patch = {"characters": chars, "props": ["@" + i for i in prop_ids], "location": ("@" + loc) if loc else None}
            if c is None:
                c = new_cut(project)
                c.update({"mode": "reference", "prompt_en": ""})
                c.update(patch)
                c.update(refs_patch)
                c["refs_source"] = "guessed"
                made += 1
            else:
                c.update(patch)
                c.pop("orphan", None)                                 # 脚本に戻ったショットの「脚本から外れた印」を消す（消えずに残り、カメラの検査が 11 ビートを飛ばしていた）
                if not apply_on_screen(project, c):                   # 宣言があればそれが正本。無ければ推測（手直し済みは残す）
                    if not c.get("refs_manual"):
                        c.update(refs_patch)
                        c["refs_source"] = "guessed"
                    else:
                        c["refs_source"] = "manual"
                updated += 1
            new_cuts.append(c)
    others = [c for c in project["cuts"] if c.get("episode") != ep_id
              and (c.get("episode") or c["board"].get("versions") or c["video"].get("versions"))]   # 話に属さず生成物も無い古いカットは片づける（画面に出ない）
    dropped = [c for c in project["cuts"] if c.get("episode") == ep_id and c.get("shot_ref") not in keep_refs]
    kept_old = [c for c in dropped if c["video"].get("versions")]     # 動画があるものは消さずに残す（脚本から外れた印を付ける）
    for c in kept_old:
        c["orphan"] = True
    ep_index = {e["id"]: i for i, e in enumerate(project.get("episodes", []))}
    project["cuts"] = sorted(others, key=lambda c: (ep_index.get(c.get("episode"), 99), c["n"])) + new_cuts + kept_old
    _renumber(project)
    return made, updated, len(dropped) - len(kept_old)


def insert_cut(project, after_n=None, cut=None):
    """after_n の後ろにカットを挿入する（None なら先頭、0 でも先頭）。返り値は新しいカット"""
    cuts = project["cuts"]
    idx = 0
    if after_n:
        idx = next((i + 1 for i, c in enumerate(cuts) if c["n"] == after_n), len(cuts))
    like = cuts[idx - 1] if idx > 0 else (cuts[0] if cuts else None)
    c = cut or new_cut(project, like)
    cuts.insert(idx, c)
    _renumber(project)
    return c


def delete_cut(project, n):
    """カットを削除する（生成済みファイルは削除しない）"""
    before = len(project["cuts"])
    project["cuts"] = [c for c in project["cuts"] if c["n"] != n]
    if len(project["cuts"]) == before:
        raise KeyError(f"カット {n} がありません")
    _renumber(project)


NEW_BEAT_TEXT = "（新しいビート）ここに動きやセリフを書く"        # 画面で追加したビートのプレースホルダ（アシストが本文に置き換える）


def _shot_ranges(scene):
    """シーンの各ショット（ビート）の行の範囲 [(start, end), …]（scene_shots と同じ切り方）"""
    lines = scene.get("lines", [])
    breaks = sorted({int(b) for b in scene.get("shot_breaks", []) if 0 < int(b) < len(lines)})
    idx = [0] + breaks + [len(lines)]
    return [(a, b) for a, b in zip(idx, idx[1:]) if lines[a:b]]


def _scene_by_ref(ep, shot_ref):
    """shot_ref（"s2#3"）からシーンと、そのシーン内のショット番号を返す"""
    sid, _, k = (shot_ref or "").partition("#")
    scenes = ep.get("scenes", []) or []
    for si, sc in enumerate(scenes):
        if (sc.get("id") or f"s{si + 1}") == sid:
            return sc, sid, int(k or 0)
    raise KeyError(f"ビート {shot_ref} のシーンが見つかりません")


def _shift_shot_refs(project, ep_id, sid, from_k, delta):
    """同じシーンの from_k 番以降のショット番号を delta だけずらす（挿入・削除で既存のカットの対応を保つ）"""
    for c in project.get("cuts", []):
        if c.get("episode") != ep_id or not c.get("shot_ref"):
            continue
        csid, _, ck = c["shot_ref"].partition("#")
        if csid == sid and ck.isdigit() and int(ck) >= from_k:
            c["shot_ref"] = f"{sid}#{int(ck) + delta}"


def insert_beat(project, ep_id, after_n=None, seconds=5):
    """動画制作画面のビート帯からビートを追加する。脚本のシーンに 1 行（プレースホルダ）を足して独立したビートにし、
    既存のカットの shot_ref をずらしてから cuts を同期する。after_n=None なら先頭。戻り値：新しいカットの n"""
    ep = next((e for e in project.get("episodes", []) if e["id"] == ep_id), None)
    if ep is None:
        raise KeyError(f"エピソード {ep_id} がありません")
    cuts = [c for c in project["cuts"] if c.get("episode") == ep_id and c.get("shot_ref")]
    if not cuts:
        raise ValueError("このエピソードにはまだビートがありません（脚本を書いてから）")
    if after_n is None:
        sc, sid, k = _scene_by_ref(ep, cuts[0]["shot_ref"]); new_k = 0; line_idx = 0
    else:
        base = next((c for c in cuts if c["n"] == after_n), None)
        if base is None:
            raise KeyError(f"ビート {after_n} がありません")
        sc, sid, k = _scene_by_ref(ep, base["shot_ref"])
        ranges = _shot_ranges(sc)
        line_idx = ranges[k][1] if k < len(ranges) else len(sc.get("lines", []))
        new_k = k + 1
    lines = sc.setdefault("lines", [])
    new_line = {"kind": "action", "text": NEW_BEAT_TEXT, "en": "", "sec": float(seconds)}
    lines.insert(line_idx, new_line)
    breaks = {int(b) for b in sc.get("shot_breaks", []) if 0 < int(b) < len(lines) - 1}
    breaks = {b + 1 if b >= line_idx else b for b in breaks}                     # 挿入行より後ろの区切りをずらす
    if line_idx > 0:
        breaks.add(line_idx)                                                     # 新しい行の前で切る
    if line_idx + 1 < len(lines):
        breaks.add(line_idx + 1)                                                 # 新しい行の後ろで切る
    sc["shot_breaks"] = sorted(b for b in breaks if 0 < b < len(lines))
    _shift_shot_refs(project, ep_id, sid, new_k, +1)
    sync_cuts_from_scenes(project, ep_id)
    new = next((c for c in project["cuts"] if c.get("episode") == ep_id and c.get("shot_ref") == f"{sid}#{new_k}"), None)
    return new["n"] if new else None


def delete_beat(project, ep_id, n):
    """ビートを削除する：脚本からそのビートの行を消し、区切りを詰め、後ろのカットの shot_ref をずらし、カットを消す（生成済みファイルは残す）"""
    ep = next((e for e in project.get("episodes", []) if e["id"] == ep_id), None)
    c = next((x for x in project["cuts"] if x["n"] == n and x.get("episode") == ep_id), None)
    if ep is None or c is None:
        raise KeyError(f"ビート {n} がありません")
    sc, sid, k = _scene_by_ref(ep, c["shot_ref"])
    ranges = _shot_ranges(sc)
    if k < len(ranges):
        a, b = ranges[k]
        lines = sc.get("lines", [])
        del lines[a:b]
        width = b - a
        breaks = {int(x) for x in sc.get("shot_breaks", [])}
        breaks = {x - width if x >= b else x for x in breaks if not (a < x < b) and x != a} | ({a} if 0 < a < len(lines) and k < len(ranges) - 1 else set())
        sc["shot_breaks"] = sorted(x for x in breaks if 0 < x < len(lines))
    project["cuts"] = [x for x in project["cuts"] if x["n"] != n]
    _shift_shot_refs(project, ep_id, sid, k + 1, -1)
    _renumber(project)
    sync_cuts_from_scenes(project, ep_id)


def move_cut(project, n, direction):
    """direction = -1（前へ）| +1（後ろへ）"""
    cuts = project["cuts"]
    i = next((i for i, c in enumerate(cuts) if c["n"] == n), None)
    if i is None:
        raise KeyError(f"カット {n} がありません")
    j = i + direction
    if not 0 <= j < len(cuts):
        return
    cuts[i], cuts[j] = cuts[j], cuts[i]
    _renumber(project)


# ----------------------------------------------------------------------
# 検証
# ----------------------------------------------------------------------

def mentions(text):
    """テキスト内の @id を順番に（重複なし）返す"""
    seen = []
    for m in MENTION_RE.findall(text or ""):
        if m not in seen:
            seen.append(m)
    return seen


def _strip_quotes(text):
    return QUOTED_RE.sub("", text or "")


def warning_hash(text):
    """警告本文（「カット N: 」を外したもの）の短いハッシュ。本文が変われば（秒数を直すなど）承知は自動で失効する"""
    import hashlib
    body = re.sub(r"^カット \d+: ", "", text or "")
    return hashlib.sha1(body.encode("utf-8")).hexdigest()[:8]


def split_acked(project, warnings):
    """警告を（表示する, 承知済み）に分ける。承知は cuts[].ack_warnings（ハッシュの一覧）。既知の警告を毎回報告しないため"""
    acked_by_n = {c["n"]: set(c.get("ack_warnings") or []) for c in project.get("cuts", [])}
    acked_all = set(project.get("ack_warnings") or [])                 # ビートに付かない警告（シーン・行・話）の承知
    kept, acked = [], []
    for w in warnings:
        m = re.match(r"^カット (\d+): ", w)
        if (m and warning_hash(w) in acked_by_n.get(int(m.group(1)), set())) or (not m and warning_hash(w) in acked_all):
            acked.append(w)
        else:
            kept.append(w)
    return kept, acked


def ack_warning(project, n, text, undo=False):
    """警告 text（validate の表示のまま・本文の前方一致でもよい）を承知済みにする／解除する。n＝ビート番号（None ならシーン・行・話の警告も探す）。
    戻り値：対象の警告文（無ければ None）"""
    from . import models as M                                          # 画面・CLI と同じ条件で validate しないと、モデル依存の警告（参照枚数など）が見つからない
    m = M.video_model(project)
    _, warnings = validate(project, model_max_refs=m.max_refs, allowed_seconds=M.allowed_seconds(m), board_only_model=bool(m.i2v_endpoint), japanese_prompt_ok=m.japanese_prompt_ok)
    strip = lambda t: re.sub(r"^(?:警告: )?(カット \d+|[^:：「]*?（番号 \d+）|第 \d+ 話[^:：「]*?): ", "", (t or "").strip())   # 「カット N: 」「第 2 話のビート 3（番号 16）: 」「第 10 話 シーン 1: 」のどれでも受ける
    want = strip(text)
    if not want:
        return None
    if n is not None:
        cands = [w for w in warnings if re.match(rf"^カット {n}: ", w)]
    else:
        cands = [w for w in relabel_warnings(project, warnings)]
    full = re.sub(r"^警告: ", "", (text or "").strip())
    hit = next((w for w in cands if w.startswith(full)), None) if full != want else None   # 「第 9 話 シーン 1: …」と場所ごと書かれていれば、その場所の警告だけ（同じ文の警告がほかの話にもある）
    hit = hit or (next((w for w in cands if strip(w).startswith(want)), None) if full == want else None)
    if hit is None:
        return None
    mm = re.search(r"（番号 (\d+)）: ", hit) if n is None else None
    target = hit if n is not None else (next((w for w in warnings if mm and re.match(rf"^カット {mm.group(1)}: ", w) and strip(w) == strip(hit)), None) if mm else hit)
    if target is None:
        return None
    h = warning_hash(target)
    cm = re.match(r"^カット (\d+): ", target)
    holder = get_cut(project, int(cm.group(1))) if cm else project
    acks = [x for x in (holder.get("ack_warnings") or []) if x != h]
    if not undo:
        acks.append(h)
    holder["ack_warnings"] = acks
    return target


LINE_SET_KEYS = ("text", "speech", "en", "to", "gaze", "tempo", "tactic", "shift", "face_en", "voice_en", "direction", "direction_en", "sec", "exit", "look", "orig_text")   # orig_text＝制作段階で短くした・分けた行の元の文（消さない）。look＝この行で着る・脱ぐ人の次のビートからの姿（@id:外見、元に戻すなら @id）


def apply_line_patch(project, patch):
    """line-set：脚本の行を、行の文（validate の警告に出る「…」の文）で探して項目を書き換える（Grep・Read・Edit をせずに 1 回で）。
    patch = {"ep": "ep10", "lines": [{"find": "吉岡さん、だから言ったんです", "set": {"tactic": "…", "face_en": "…"}}]}。
    見つからない・2 か所以上・使えない項目があれば何も書かずに ValueError。戻り値：書き換えた行の数と、セリフ・読みを変えたか"""
    if not isinstance(patch, dict) or not isinstance(patch.get("lines"), list) or not patch["lines"]:
        raise ValueError('中身が空です（{"ep": "ep1", "lines": [{"find": "行の文", "set": {...}}]} の形で書いてください）')
    eps = [e for e in project.get("episodes") or [] if not patch.get("ep") or e.get("id") == patch.get("ep")]
    if not eps:
        raise ValueError(f"話 {patch.get('ep')} がありません")
    pool = [l for e in eps for sc in e.get("scenes") or [] for l in sc.get("lines") or []]
    todo, spoken = [], False
    for i, it in enumerate(patch["lines"], 1):
        find, sets = str((it or {}).get("find") or "").strip().strip("「」"), (it or {}).get("set")
        if not find or not isinstance(sets, dict) or not sets:
            raise ValueError(f"{i} つ目：find（行の文）と set（書き換える項目）が要ります")
        bad = [k for k in sets if k not in LINE_SET_KEYS]
        if bad:
            raise ValueError(f"{i} つ目：使えない項目 {', '.join(bad)}（書けるのは {'・'.join(LINE_SET_KEYS)}）")
        hits = [l for l in pool if find in (l.get("text") or "")] or [l for l in pool if find in (l.get("speech") or "")]
        if len(hits) != 1:
            raise ValueError(f"{i} つ目：「{find[:30]}」の行が{'見つかりません' if not hits else f' {len(hits)} か所あります（もっと長く引いてください）'}")
        todo.append((hits[0], sets))
        spoken = spoken or any(k in sets for k in ("sec", "look"))         # 秒数と姿の切り替えは sync-cuts でビートを組み直す（文と読みは下でビートのセリフにも写す）
    ep_ids = {e.get("id") for e in eps}
    for l, sets in todo:
        old = (l.get("text") or "").strip()
        for k, v in sets.items():
            if v is None or v == "":
                l.pop(k, None)
            else:
                l[k] = v
        if old and ("text" in sets or "speech" in sets):              # ビートのセリフ（cuts[].dialogue）も同じ行を揃える（脚本だけ直すと、古いセリフが送る文の最後のカットに足されて 2 回言う）
            for c in project.get("cuts") or []:
                if c.get("episode") not in ep_ids:
                    continue
                for d in c.get("dialogue") or []:
                    if (d.get("ja") or "").strip() == old:
                        d["ja"] = l.get("text", "")
                        if l.get("speech"):
                            d["speech"] = l["speech"]
                        else:
                            d.pop("speech", None)
    return {"lines": len(todo), "spoken": spoken}


INTRO_TITLES = ("会長", "社長", "部長", "課長", "係長", "主任", "店長", "院長", "校長", "先生", "女将", "大将", "親方", "大家", "所長", "署長", "教頭", "師匠", "監督", "局長", "支店長", "班長", "組長", "町長", "市長")   # 役職での呼びかけ


def _intro_warnings(project, ep):
    """人物の初登場から 2 行以内に、名前（姓名か名前だけ）がセリフ・ナレーション・テロップに出ているか（誰が誰だか分からなくならないように）"""
    if is_original(project):   # 原作の作品では出さない（原作を変えないと消えない警告のため）
        return []
    warns, seen = [], set()
    chars = project["assets"].get("characters", [])
    aliases = {}
    for a in chars:
        name = (a.get("name_ja") or "").strip()
        toks = [t for t in re.split(r"[ 　・]+", name) if len(t) >= 2]
        flat = name.replace(" ", "").replace("　", "")
        if len(flat) >= 4 and not re.search(r"[ 　・]", name):           # 空白の無い姓名（野上ミツ・瀬尾麗子）：頭の 2 字（姓）と残り（名）も名前として数える
            toks += [flat[:2], flat[2:]]
        toks += [w for w in INTRO_TITLES if w in (a.get("role_ja") or "")]   # 役職での呼び方（会長さん・課長）も「誰か」が分かる呼び方として数える（自分で名乗らせないため）
        aliases[a["id"]] = sorted(set([name, flat] + toks), key=len, reverse=True)
    minor = {a["id"] for a in chars if a.get("minor") or re.search(r"脇役|端役|モブ|通行人|その他", a.get("role_ja") or "")}   # 名乗り不要の役（「男性客」など）は検査しない
    for si, sc in enumerate(ep.get("scenes", []) or [], 1):
        lines = sc.get("lines", []) or []
        for i, l in enumerate(lines):
            if l.get("kind") != "line" or l.get("char") in ("テロップ", NARRATOR, None, ""):
                continue
            cid = _exact_id(project, "characters", l.get("char"))
            if not cid or cid in seen or cid.split(":")[0] in minor:
                continue
            seen.add(cid)
            window = " ".join((x.get("text") or "") for x in lines[max(0, i - 2): i + 3] if x.get("kind") == "line" and _exact_id(project, "characters", x.get("char")) != cid)   # 前 2 行〜後 2 行の、ほかの人のセリフ（本人の名乗りは数えない。警告を消すための不自然な名乗りを避ける）
            if not any(al and al in window for al in aliases.get(cid.split(":")[0], [])):
                warns.append(f"{ep_name(project, ep.get('n'))} {scene_word(project)} {si}: 「{l.get('char')}」が初めて話す前後 2 行に、ほかの人のセリフで名前が出ていません（誰か分からない。ほかの人の呼びかけで名前と立場を出す。自分で名乗るのは、初対面の挨拶・窓口・電話など名乗るのが自然な場面だけ）")
    return warns


CUE_RE = re.compile(r"震え|鳴る|鳴っ|通知|着信|ノック|呼び出し|バイブ")      # 合図の行（電話・通知・物音）
FACE_WORDS_RE = re.compile(r"\b(smil|grin|laugh|frown|scowl|glare|glar|stern|grim|tear|cry|cries|weep|sob|pale|blank|stunned|shock|sneer|smirk|winc|flinch|trembl|brow|jaw|lips? (pressed|tight|parted)|bit(es|ing) (his|her) lip|eyes? (widen|narrow|wide|dart|drop|lower|fill)|wide-eyed|expression|expressionless|deadpan|beam|pout|clench|gulp|swallow|blush|flush|teeth)", re.I)


NEGATION_RE = re.compile(r"\b(no|never|nobody|nothing|not|don't|doesn't|without)\b", re.I)


def _negation_warnings(project):
    """英語版に否定語が 3 つ以上あるカットを警告（動画モデルは否定を読み落とす。「no bystanders」→「the aisle is empty」のように不在を描写する）"""
    warns = []
    for c in project.get("cuts", []):
        body = (c.get("prompt_en") or "").strip()
        if not body or c.get("orphan"):
            continue
        hits = NEGATION_RE.findall(body)
        if len(hits) >= 3:
            warns.append(f"カット {c['n']}: 英語版に否定語が {len(hits)} 個（{'/'.join(sorted(set(h.lower() for h in hits))[:4])}）。動画モデルは否定を読み落とすので、「無い」ことは肯定形で描写する（例 no bystanders → the aisle behind is empty）")
    return warns


def _face_warnings(project):
    """映る人がいるのに表情の語が 1 つも無いカットを警告する（聞き手が笑顔になる失敗が多いため。話す行の face_en はセリフの句に入るので、ここでは本文だけを見る）"""
    from . import prompts as _pr
    warns = []
    for c in project.get("cuts", []):
        body = (c.get("prompt_en") or "").strip()
        if not body or c.get("orphan") or _pr.is_skill_prompt(body):
            continue
        for i, sh in enumerate(_pr.parse_shots(body, c.get("seconds")), 1):
            people = [r for r in (sh.get("on_screen") or c.get("characters") or []) if (lambda a: a and a[0] == "characters")(find_asset(project, str(r).lstrip("@")))]
            if not people:
                continue
            text = " ".join(sh.get("prose") or []) + " " + (sh.get("label") or "")
            if not FACE_WORDS_RE.search(text):
                warns.append(f"カット {c['n']}: {i} カット目に表情の語がありません（映る人ごとに顔の様子を 1 語。書かないと笑顔になりがち）")
        script = " ".join(f"{l.get('text') or ''} {l.get('direction') or ''}" for l in (cut_lines(project, c) or []))
        if not LAUGH_JA_RE.search(script):                                 # 笑う所以外の smile の語（否定形・forced も）は笑顔を呼ぶ。作り直しの実績で消すと 82〜90%、書くと 43〜52%
            where = (["生成プロンプト"] if SMILE_EN_RE.search(body) else []) + sorted({f"{d.get('char', '')} の行の {k}" for d in c.get("dialogue") or [] for k in ("face_en", "voice_en", "direction_en") if SMILE_EN_RE.search(d.get(k) or "")})
            if where:
                warns.append(f"カット {c['n']}: 脚本で笑う場面ではないのに、{'・'.join(where)}に smile／laugh の語があります（「not smiling」「forced smile」でも笑顔が出ます。眉・目・口の動きで書き直してください）")
    return warns


SMILE_EN_RE = re.compile(r"\b(smil\w*|grin\w*|laugh\w*|chuckl\w*|giggl\w*)\b", re.I)   # 笑顔の語
LAUGH_JA_RE = re.compile(r"(笑|微笑|ほほえ|にっこり|にこっ|にやり|にや|クスッ|くすっ)")


def _slop_phrases():
    """AI らしい言い回しのリスト（templates/slop_ja.txt。1 行 1 句、# はコメント）"""
    try:
        path = Path(__file__).resolve().parent.parent / "templates" / "slop_ja.txt"
        return [l.strip() for l in path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    except Exception:
        return []


POLITE_END_RE = re.compile(r"(です|ます|でした|ました|ません|ですか|ますか|ましょう|ください|ございます)[。！？!?…]*[」』]?\s*$")


def _scene_voice_warnings(project, sc):
    """シーン単位：①人物の作法カード（characters[].voice_card.keigo）と行末の敬語の段が違う（shift の行は除く）②感情をそのまま言う行が 4 行以上 ③同じ戦術が 3 行続く ④AI らしい言い回し"""
    warns = []
    lines = [l for l in sc.get("lines", []) if l.get("kind") == "line" and l.get("char") not in ("テロップ", NARRATOR, None, "")]
    emo = 0
    prev_tactic, run = None, 0
    slop = _slop_phrases()
    for l in lines:
        text = (l.get("text") or "")
        me = _exact_id(project, "characters", l.get("char"))
        card = (find_asset(project, me.split(":")[0])[1].get("voice_card") if me and find_asset(project, me.split(":")[0]) else None) or {}
        kt, to_id = to_kind(project, l.get("to"))
        want = (card.get("keigo") or {}).get(to_id) if kt == "person" else None
        if want and not l.get("shift"):
            polite = bool(POLITE_END_RE.search(text))
            if "常体" in want and polite:
                warns.append(f"「{text[:14]}」：作法カードでは {l.get('to')} には常体なのに敬体で終わっています（意図した切り替えなら行に shift: true）")
            elif "敬体" in want and not polite and len(_SPEECH_STRIP_RE.sub("", text)) >= 8 and not re.search(r"[！？!?]$", text):
                warns.append(f"「{text[:14]}」：作法カードでは {l.get('to')} には敬体なのに常体で終わっています（意図した切り替えなら行に shift: true）")
        if EMOTION_WORDS_RE.search(text):
            emo += 1
        t = (l.get("tactic") or "").strip()
        if t and t == prev_tactic:
            run += 1
            if run == 2:
                warns.append(f"「{text[:14]}」：同じ戦術「{t}」が 3 行続いています（戦術を変えるか行を削る）")
        else:
            run = 0
        prev_tactic = t or None
        for ph in slop:
            if ph in text:
                warns.append(f"「{text[:14]}」：AI らしい言い回し「{ph}」（普通の言葉に）")
                break
    for l in sc.get("lines", []):
        if l.get("kind") == "action":
            for ph in slop:
                if ph in (l.get("text") or ""):
                    warns.append(f"ト書き「{(l.get('text') or '')[:14]}」：AI らしい言い回し「{ph}」（見えるものだけを書く）")
                    break
    if emo >= 4 and not is_original(project):   # 原作の作品では出さない（原作を変えないと消えない警告のため）
        warns.append(f"感情をそのまま言う行が {emo} 行あります（1 シーン 3 行まで。感情は動作・沈黙・相手の受けで見せ、事実は口に出す）")
    return warns


def _plan_warnings(project):
    """演出表（cuts[].plan）の点検（調査の数値）：無い／目的が無い／間の種類と秒が合わない・理由が無い・合計が長い／受けが長い／無音テストに「いいえ」／同じ目的が 3 ビート連続／驚きに仕込みが無い・近すぎる・遠すぎる"""
    warns = []
    cuts = [c for c in project.get("cuts", []) if not c.get("orphan")]
    by_n = {c["n"]: i for i, c in enumerate(cuts)}
    prev_obj, run = None, 0
    missing = {}
    for c in cuts:
        tag = f"カット {c['n']}: "
        plan = c.get("plan") or {}
        if not isinstance(plan, dict):
            warns.append(tag + "演出表（plan）は項目の組（{objective_en, affect, …}）で書いてください")
            prev_obj, run = None, 0
            continue
        if not plan:
            if c.get("prompt_en"):
                missing.setdefault(c.get("episode"), []).append(c["n"])
            prev_obj, run = None, 0
            continue
        obj = (plan.get("objective_en") or plan.get("objective") or "").strip()
        if not obj:
            warns.append(tag + "演出表に目的（objective_en：動詞 1 つ）がありません")
        if obj and obj == prev_obj:
            run += 1
            if run == 2:
                warns.append(tag + f"同じ目的「{obj}」が 3 ビート続いています（統合か削除）")
        else:
            run = 0
        prev_obj = obj or None
        aff = (plan.get("affect") or "").strip()
        if aff and aff not in AFFECT_KINDS:
            warns.append(tag + f"起こす感情「{aff}」は サスペンス／好奇心／驚き のどれかで")
        if not (plan.get("open_question") or "").strip() and c is not cuts[-1]:
            warns.append(tag + "演出表に「開いている問い」（このビートで視聴者が知りたがること）がありません")
        if aff == "驚き":
            ref = plan.get("setup_ref")
            if ref is None:
                warns.append(tag + "驚きのビートに仕込み（setup_ref：仕込みのビート番号）がありません（唐突になる）")
            elif isinstance(ref, int) and ref in by_n:
                dist = by_n[c["n"]] - by_n[ref]
                if dist < 2:
                    warns.append(tag + f"仕込み（ビート番号 {ref}）が近すぎます（2 ビート以上前に）")
                elif dist > 10:
                    warns.append(tag + f"仕込み（ビート番号 {ref}）が遠すぎます（10 ビート以内。視聴者が忘れる）")
        total = 0.0
        raw_pz = plan.get("pauses")
        if raw_pz and (not isinstance(raw_pz, list) or len(plan_pauses(plan)) < len(raw_pz)):
            warns.append(tag + "間（pauses）は {after_line, kind, sec, why, fill_en} の組の並びで書いてください（文字列は読み飛ばします）")
        for pz in plan_pauses(plan):
            kind = str(pz.get("kind") or "").strip(); sec = _num(pz.get("sec"))
            total += sec
            if kind not in PAUSE_KINDS:
                warns.append(tag + f"間の種類「{kind}」は かぶせ／通常／溜め／衝撃 のどれかで")
            else:
                lo, hi = PAUSE_KINDS[kind]
                if not (lo <= sec <= hi):
                    warns.append(tag + f"間「{kind}」の秒数 {sec} が範囲外（{lo}〜{hi} 秒。2 秒を超える間は「反応なし」に見える）")
            if kind in ("溜め", "衝撃") and not (pz.get("why") or pz.get("why_ja") or "").strip():
                warns.append(tag + f"間「{kind}」に理由（why：何を溜めるか）がありません")
            if kind == "衝撃" and not (pz.get("fill_en") or "").strip():
                warns.append(tag + "衝撃の間は表情の変化＋動作で埋める（fill_en：例 the eyes drop, a slow breath）")
        secs = float(c.get("seconds") or 0)
        if secs and total > secs * 0.3:
            warns.append(tag + f"間の合計 {total:.1f} 秒がビートの 3 割を超えています（{secs} 秒中）")
        rs = plan.get("reaction_sec")
        if rs is not None and _num(rs) > 3:
            warns.append(tag + f"受けの秒数 {rs} が長すぎます（通常 1〜2 秒、山場・締め 2〜3 秒）")
        mute = plan.get("mute_test") if isinstance(plan.get("mute_test"), dict) else {}
        nos = [k for k in ("who", "where", "what", "why") if str(mute.get(k, "")).strip().lower() in ("no", "いいえ", "×", "false", "0")]
        if nos:
            warns.append(tag + f"無音テストで言えないもの：{'・'.join({'who': '誰', 'where': 'どこ', 'what': '何を', 'why': 'なぜ'}[k] for k in nos)}（画・動作・セリフ・テロップで補う）")
        if plan.get("reset") and not (plan.get("reset_how") or "").strip():
            warns.append(tag + "新しい行動のビート（reset）なのに、最初のカットで「誰・どこ」をどう見せるか（reset_how）がありません")
    for ep_id, ns in missing.items():                                    # 演出表の無いビートは話ごとに 1 行（既存の作品で数百行にならないように）
        n_ep = episode_no(project, ep_id)
        warns.append(f"{ep_name(project, n_ep)}：演出表（cuts[].plan＝目的・起こす感情・開いている問い・間・受け・無音テスト）の無いビートが {len(ns)} 本あります（番号 {', '.join(map(str, ns[:8]))}{'…' if len(ns) > 8 else ''}。「仕上げて」で作れます）")
    return warns


OTS_RE = re.compile(r"over[- ]the[- ]shoulder|\b(?:over|past) (?:@\w+|[A-Z][a-z]+(?: [A-Z][a-z]+)?)'s (?:shoulder|back|head)\b"   # 肩越し（手前に人の肩・背中・頭）の書き方。
                    r"|shoulder[^.;]{0,50}\bforeground\b|\bforeground\b[^.;]{0,50}\b(?:shoulder|back of|head of)\b", re.I)          # 実際の作品で、あるビートの分身は約 24%、無いビートは約 8%




TWIST_TYPES = ("正体", "関係", "動機", "陣営", "立場の逆転", "証拠", "過去の真相", "罠の裏返し", "勝って失う")   # 反転の型（アリストテレス詩学の二軸＋英語圏・中国語圏の実務で分けた）
TWIST_ALIAS = {"裏切り": "陣営", "思わぬ味方": "陣営", "誤解が解ける": "動機"}   # 以前の名前


def _twist_lints(project):
    """連続もの（2 話以上）の反転の型：①話の構成（summary_ja）があるのに型が無い ②型が一覧に無い ③前の 2 話と同じ型（
    ヒット脚本の分析で、同じ反転が続くと慣れて効かなくなる）"""
    eps = project.get("episodes") or []
    if len(eps) < 2 or is_original(project):   # 原作の作品では出さない（原作を変えないと消えない警告のため）
        return []
    warns, prev = [], []
    for ep in eps:
        t = (ep.get("twist") or "").strip()
        name = ep_name(project, ep.get("n"))
        if not t:
            if (ep.get("summary_ja") or "").strip():
                warns.append(f"{name}の反転の型（twist）がありません（{'・'.join(TWIST_TYPES)} から 1 つ）")
        elif t not in TWIST_TYPES:
            warns.append(f"{name}の反転の型「{t}」は一覧にありません（{'・'.join(TWIST_TYPES)} から 1 つ）")
        elif t in prev[-2:]:
            warns.append(f"{name}の反転の型「{t}」が、すぐ前の話と同じです（隣り合う 3 話で同じ型を使わない）")
        prev.append(t)
    return warns


def _continuity_lints(project):
    """カット割りのつながり：①同じシーンで配置の左右と逆の文（軸越え）②肩越し（使わない）"""
    from . import prompts as _pr
    warns = []
    lab = camera_lab(project)                                             # 映画の技法の辞典を使う作品（既定）は、カメラの禁止（話す人だけの画・肩越し）を警告しない
    for c in project.get("cuts", []):
        body = (c.get("prompt_en") or "").strip()
        if not body or c.get("orphan") or _pr.is_skill_prompt(body):
            continue
        note = (c.get("blocking_en") or "").strip()
        tag = f"カット {c['n']}: "
        for sh in _pr.parse_shots(body, c.get("seconds")):          # 2 人以上が映るカットで話すと、別の人が話す失敗が出る（ある作品では 33 カット中 7 が斜めの 2 人の画で話していた）
            on = {r.lstrip("@").split(":")[0] for r in (sh.get("on_screen") or [])}
            if sh.get("dialogue") and len(on) >= 2 and not lab:
                warns.append(tag + f"カット {sh['start']:g}-{sh['end']:g}s は {len(on)} 人が映る画で話しています。別の人が話す失敗が出やすいので、話す人だけの画にするか、聞き手は奥に小さく・顔を大きくしないと書いてください")
                break
        m = None if lab else OTS_RE.search(body)
        if m:
            warns.append(tag + f"肩越しの画があります（「{' '.join(body[max(0, m.start() - 20):m.end() + 20].split())}」）。手前の人が奥にも描かれて分身しやすいので、1 人ずつの単独の画か斜めのツーショットにしてください")
        people = [r.lstrip("@").split(":")[0] for r in (c.get("characters") or [])]
        if people:                                                    # 映らない人の名前が本文にある（画面外と書いても名前があると描かれる）
            plain = re.sub(r"「[^」]*」|\"[^\"]*\"", "", "\n".join(ln for ln in body.split("\n") if not _pr.ON_SCREEN_RE.match(ln)))   # 映る: の行とセリフの文言は除く
            hid = [m.split(":")[0] for m in mentions(plain) if m.split(":")[0] not in people and (find_asset(project, m) or ("",))[0] == "characters"]
            hid += [cid for cid, pat in _pr.hidden_name_patterns(project, c) if pat.search(plain)]
            if hid:
                labels = [(find_asset(project, cid)[1].get("name_ja") or cid) for cid in dict.fromkeys(hid)]
                warns.append(tag + f"映らない人物（{'、'.join(labels)}）の名前が本文にあります。画面外でも名前を書くとその人が描かれるので、「画面の外の相手に向かって」「戸口の方を見て」のように名前を出さずに書いてください")
        names = {}
        for pid in people:
            f = find_asset(project, pid)
            if f:
                names[pid] = (f[1].get("name_en") or f[1].get("short_en") or f[1].get("name_ja") or pid)
        for sh in _pr.parse_shots(body, c.get("seconds")):
            prose = " ".join(sh.get("prose") or [])
            for pid, nm in names.items():                                # 軸越え：配置の文と本文の両方に「X … on the left/right side of the frame」のはっきりした書き方があるときだけ比べる（緩い判定は誤検知が多かった）
                first = nm.split()[0].lower()
                pat = re.compile(rf"\b{re.escape(first)}\b[^.;]{{0,60}}?\b(?:on|at) (?:the |screen )?(left|right)(?:-hand)? (?:side|edge|third)(?: of the (?:frame|screen))?", re.I)
                mb = pat.search(note or "")
                if not mb:
                    continue
                side = mb.group(1).lower()
                for sent in re.split(r"(?<=[.;])\s+", prose):
                    mp = pat.search(sent)
                    if mp and mp.group(1).lower() != side and not re.search(r"\b(looks?|glances?|turns?|gazes?|walks?|moves?|steps?|crosses)\b", sent, re.I):
                        warns.append(tag + f"{nm} は配置では画面の{'左' if side == 'left' else '右'}なのに、この文では{'右' if side == 'left' else '左'}にいます（軸越え。「{sent.strip()[:60]}」）")
                        break
    return warns


def _address_forms(project, cid):
    """人物 cid を呼ぶときの語：姓名・姓・名・呼び方表（他の人物の calls[cid]）"""
    found = find_asset(project, cid)
    if not found:
        return []
    name = ((found[1].get("name_ja") or "")).strip()
    forms = {name, name.replace(" ", "").replace("　", "")}
    forms |= {t for t in re.split(r"[ 　・]+", name) if len(t) >= 2}
    for ch in project.get("assets", {}).get("characters", []):
        c = (ch.get("calls") or {}).get(cid)
        if isinstance(c, dict):
            c = c.get("name") or c.get("呼称") or ""
        if isinstance(c, str) and c.strip():
            forms.add(re.sub(r"[（(].*?[）)]", "", c).strip())
    return sorted((f for f in forms if f), key=len, reverse=True)


def _scene_address_warnings(project, sc):
    """シーン単位：①出演 3 人以上で、相手が直前の話者と違う行に呼びかけ（名前・役職・二人称）が無い ②場の表（state.present）が無い／話者が present にいない。戻り値は tag 無しの文"""
    warns = []
    cast = sc.get("cast_ids") or [ _exact_id(project, "characters", n) for n in (sc.get("cast") or []) ]
    cast = [c.split(":")[0] for c in cast if c]
    state = sc.get("state") or {}
    present = [str(x).lstrip("@").split(":")[0] for x in (state.get("present") or [])]
    present = [(_exact_id(project, "characters", x) or x).split(":")[0] for x in present]
    if len(cast) >= 2 and not present:
        warns.append("場の表（scenes[].state：present＝その場にいる人、knows＝誰が何を知っているか、wants＝誰が何を欲しいか）がありません。書く前に作ると相手の取り違えと矛盾が減ります")
    lines = [l for l in sc.get("lines", []) if l.get("kind") == "line" and l.get("char") not in ("テロップ", NARRATOR, None, "")]
    prev_speaker = None
    for l in lines:
        me = _exact_id(project, "characters", l.get("char"))
        me = me.split(":")[0] if me else None
        if present and me and me not in present:
            warns.append(f"「{(l.get('text') or '')[:14]}」の話者 {l.get('char')} は場の表（present）にいません（退場した人が話している？ 表を直すか行を直す）")
        kt, to_id = to_kind(project, l.get("to"))
        if len(cast) >= 3 and kt == "person" and to_id != prev_speaker and me != to_id:
            forms = _address_forms(project, to_id)
            text = (l.get("text") or "") + " " + (l.get("speech") or "")
            if not any(f in text for f in forms) and not ADDRESS_WORDS_RE.search(l.get("text") or ""):
                warns.append(f"3 人以上の場面で「{(l.get('text') or '')[:14]}」の相手が直前の話者と違うのに、呼びかけ（{'／'.join(forms[:2]) or '名前'}・役職・あなた等）が本文にありません（視聴者にも動画モデルにも相手が伝わらない）")
        prev_speaker = me
    return warns


def check_script(project, ep_id=None):
    """脚本の独立検査（会話の記憶に頼らず、脚本本文と場の表・呼び方表だけを見て、行を引用して矛盾を列挙する）。
    見るもの：相手（to）の有無・不明・退場者・その場にいない相手／話者が present にいない・退場後に話す／3 人以上で相手が変わる行の呼びかけ／本文に別人物の呼称があり to と違う（取り違え候補）／場の表の有無。
    戻り値 {"items":[{"scene":…, "line":…, "quote":…, "kind":…, "text":…}], "text": Markdown}"""
    items = []
    for ep in project.get("episodes", []):
        if ep_id and ep.get("id") != ep_id:
            continue
        for si, sc in enumerate(ep.get("scenes", []), 1):
            head = f"{ep_name(project, ep.get('n') or 1)} {scene_word(project)} {si}"
            cast = [c.split(":")[0] for c in (sc.get("cast_ids") or []) if c]
            aliases = _name_aliases(project, cast)
            state = sc.get("state") or {}
            present = [(_exact_id(project, "characters", str(x).lstrip("@")) or str(x)).split(":")[0] for x in (state.get("present") or [])]
            def add(kind, l, i, text):
                items.append({"scene": head, "line": i, "quote": (l.get("text") or "")[:30] if l else "", "who": (l or {}).get("char") or "", "kind": kind, "text": text})
            if len(cast) >= 2 and not present:
                add("場の表", None, 0, "場の表（state.present／knows／wants）がありません")
            gone = set()
            prev_speaker = None
            lines = sc.get("lines", [])
            for i, l in enumerate(lines, 1):
                if l.get("kind") != "line" or l.get("char") in ("テロップ", NARRATOR, None, ""):
                    if l.get("kind") == "action":
                        gone |= _exits_in(project, [l], cast, aliases)
                    continue
                me_full = _exact_id(project, "characters", l.get("char"))
                me = me_full.split(":")[0] if me_full else None
                if me and me in gone:
                    add("退場後の発言", l, i, f"{l.get('char')} は退場した後なのに話しています")
                if present and me and me not in present:
                    add("場にいない話者", l, i, f"{l.get('char')} は場の表（present）にいません")
                kt, to_id = to_kind(project, l.get("to"))
                if kt == "none":
                    add("相手なし", l, i, "話す相手（to）がありません（名前／全員／独り言／画面外：名前）")
                elif kt == "unknown":
                    add("相手が不明", l, i, f"相手「{l.get('to')}」が登場人物と一致しません")
                elif kt == "person":
                    if to_id == me:
                        add("相手が自分", l, i, "相手が自分自身です（独り言なら「独り言」）")
                    if to_id in gone:
                        add("退場者に話す", l, i, f"相手 {l.get('to')} はすでに退場しています（画面外なら「画面外：{l.get('to')}」）")
                    elif present and to_id not in present:
                        add("場にいない相手", l, i, f"相手 {l.get('to')} は場の表（present）にいません")
                    if len(cast) >= 3 and to_id != prev_speaker:
                        forms = _address_forms(project, to_id)
                        text = (l.get("text") or "") + " " + (l.get("speech") or "")
                        if not any(f in text for f in forms) and not ADDRESS_WORDS_RE.search(l.get("text") or ""):
                            add("呼びかけなし", l, i, f"3 人以上の場面で相手が変わるのに、{l.get('to')} への呼びかけが本文にありません")
                    for other in cast:                                  # 本文に別の人物の呼び名があるのに to が違う → 取り違え候補
                        if other in (to_id, me):
                            continue
                        forms = [f for f in _address_forms(project, other) if len(f) >= 2]
                        if any(f in (l.get("text") or "") for f in forms):
                            add("取り違え候補", l, i, f"本文に {other} の呼び名がありますが、相手は {l.get('to')} です（呼びかけなら to を直す。話題に出しただけなら問題なし）")
                            break
                if l.get("exit"):
                    gone |= {str(x).lstrip("@").split(":")[0] for x in l["exit"]}
                gone |= _exits_in(project, [l], cast, aliases)
                prev_speaker = me
    out = ["# 脚本の点検（独立検査）", ""]
    if not items:
        out.append("指摘なし")
    else:
        cur = None
        for it in items:
            if it["scene"] != cur:
                cur = it["scene"]; out += ["", f"## {cur}"]
            q = f"行 {it['line']} {it['who']}「{it['quote']}」：" if it["line"] else ""
            out.append(f"- [{it['kind']}] {q}{it['text']}")
        out += ["", f"合計 {len(items)} 件。直したら python -m motto_studio sync-cuts を実行する"]
    return {"items": items, "text": "\n".join(out)}


def _camera_monotony(project):
    """同じシーンのビートを順に見て、カメラが単調な所を警告する（同じサイズ 3 連続・冒頭以外のワイド・シーン全体で動きなし・サイズ無し）"""
    from . import prompts as _pr
    warns, scenes = [], {}
    for c in project.get("cuts", []):
        ref = c.get("shot_ref") or ""
        if "#" not in ref or c.get("orphan"):
            continue
        text = (c.get("prompt_en") or "").strip() or (c.get("prompt_ja") or "").strip()
        if not text or re.search(r"^(SCENE CONTEXT|ACTIVE REFERENCES|POSITIVE LOCKS)\s*$", text, re.M) or not any(_pr.SHOT_HEAD_RE.match(l) for l in text.split("\n")):
            continue                                                  # プロンプト無し・作法書形式・見出し無しは見ない
        key = (c.get("episode"), ref.split("#")[0])
        scenes.setdefault(key, []).append((c, _pr.camera_profile(text, c.get("seconds") or 0)))
    for key, items in scenes.items():
        run, run_size, run_start = 0, "", None
        any_move = False
        for bi, (c, prof) in enumerate(items):
            tag = f"カット {c['n']}: "
            if any(not p["size"] for p in prof):
                warns.append(tag + "見出しにショットサイズが無いカットがあります（例 [0-3s · クローズアップ／目線の高さ · 意図]）")
            for p in prof:
                any_move = any_move or p["moves"]
                if p["size"] and p["size"] == run_size:
                    run += 1
                    if run == 3:
                        warns.append(tag + f"同じサイズ（{_pr.SIZE_JA[p['size']]}）がカット {run_start} から 3 つ続いています。狙いが変わる所でサイズかアングルを変える")
                else:
                    run, run_size, run_start = 1, p["size"], c["n"]
        if len(items) >= 2 and not any_move:
            warns.append(f"カット {items[0][0]['n']}〜{items[-1][0]['n']}: このシーンはカメラが一度も動きません。気づく・迫る・追い詰める・心が離れる瞬間に、カメラの動きか辞典の技法を入れる")
    return warns


NEW_PANEL_MARK = "the spot where people stand in the story"           # images.location_panels が立ち位置を写す面に入れる語（今の作り方の目印）


def spot_usage(project, loc_id):
    """舞台 loc_id の立ち位置（anchors の id）が、シーンの配置（blocking）で使われている回数"""
    from collections import Counter
    use = Counter()
    for ep in project.get("episodes") or []:
        for sc in ep.get("scenes") or []:
            if str(sc.get("location_id") or "").lstrip("@") == loc_id:
                use.update(v for v in (sc.get("blocking") or {}).values() if isinstance(v, str))
    return use


def spots_for_image(project, asset):
    """舞台の画像（4 面）に写す立ち位置：シーンの配置で使う回数が多い順（同じなら anchors の順）に 3 つ。
    シーンで使う立ち位置が 4 つ以上なら 4 面すべてを立ち位置にする（全体の引きを省く）。
    先頭 3 つだけ写すと、4 つ目以降で演じる場面が写らない穴があった"""
    anchors = [a for a in asset.get("anchors") or [] if (a.get("en") or "").strip()]
    use = spot_usage(project, asset["id"]) if project else {}
    k = 4 if sum(1 for a in anchors if use.get(a["id"])) > 3 else 3
    return sorted(anchors, key=lambda a: (-use.get(a["id"], 0), anchors.index(a)))[:k]


def uncovered_spots(project):
    """シーンで演じる立ち位置のうち、その舞台の代表画像を作ったときの指示に入っていないもの。
    返り値 [{loc, name, new, spots: [(立ち位置の日本語名, シーン名の一覧, fixable)]}]。new＝新しい作り方の画像。
    fixable＝作り直せば写る（spots_for_image に入る）。入らない＝1 枚に写せる数を超えている（舞台を分ける）"""
    out = []
    for loc in project["assets"].get("locations", []):
        imgs = loc.get("images") or []
        im = imgs[min(loc.get("primary") or 0, len(imgs) - 1)] if imgs else None
        if not im or im.get("source") != "generated" or not im.get("prompt_en"):
            continue                                                       # 画像が無い（別の手順で知らせる）・取り込んだ画像は見ない
        anchors = {a["id"]: a for a in loc.get("anchors") or [] if (a.get("en") or "").strip()}
        where = {}
        for ep in project.get("episodes") or []:
            for k, sc in enumerate(ep.get("scenes") or [], 1):
                if str(sc.get("location_id") or "").lstrip("@") != loc["id"]:
                    continue
                for v in (sc.get("blocking") or {}).values():
                    a = anchors.get(v) if isinstance(v, str) else None
                    if a and a["en"].strip().rstrip(".") not in im["prompt_en"]:
                        where.setdefault(a.get("ja") or a["id"], []).append(f"{ep_name(project, ep.get('n'))}の{scene_word(project)} {k}")
        if where:
            can = {a.get("ja") or a["id"] for a in spots_for_image(project, loc)}
            out.append({"loc": loc["id"], "name": loc.get("name_ja") or loc["id"], "new": NEW_PANEL_MARK in im["prompt_en"],
                        "spots": [(ja, sorted(set(sc)), ja in can) for ja, sc in where.items()]})
    return out


def validate(project, for_generation=False, model_max_refs=None, allowed_seconds=None, board_only_model=False, japanese_prompt_ok=True):
    """(errors, warnings) を返す。for_generation=True なら生成直前の条件も見る"""
    errors, warnings, gen_errors = validate_both(project, model_max_refs, allowed_seconds, board_only_model, japanese_prompt_ok)
    return (gen_errors, _gen_warnings(warnings)) if for_generation else (errors, list(warnings))


def _merge_at(base, extra):
    """base に extra（(位置, 文) の並び。位置は足した時点の base の長さ）を元の順番どおりに差し込む"""
    out, i = [], 0
    for pos, msg in extra:
        out.extend(base[i:pos])
        out.append(msg)
        i = pos
    out.extend(base[i:])
    return out


class _Warnings(list):
    """validate_both の警告。生成直前の点検ではエラーに回る警告（gen_moved＝(位置, 文)）を覚えておく"""
    gen_moved = ()


def _gen_warnings(warnings):
    """生成直前の点検の警告（エラーに回した分を除く）"""
    moved = {pos for pos, _ in warnings.gen_moved}
    return [w for k, w in enumerate(warnings) if k not in moved]


def validate_both(project, model_max_refs=None, allowed_seconds=None, board_only_model=False, japanese_prompt_ok=True):
    """普通の点検と生成直前の点検を 1 回でまとめて行う。返り値 (errors, warnings, 生成直前の errors)。
    2 回別々に回すと大きい作品で 1 回 0.6 秒かかり、画面が作品を開くたびに 2 回回していた"""
    errors, warnings = [], _Warnings()
    gen_only, gen_moved = [], []                                        # 生成直前だけのエラー・生成直前ではエラーに回る警告（どちらも (足した時点の位置, 文)）

    def gen_err(msg):                                                   # 生成直前だけのエラー
        gen_only.append((len(errors), msg))

    def gen_err_else_warn(msg):                                         # 生成直前はエラー、普段は警告
        gen_only.append((len(errors), msg))
        gen_moved.append((len(warnings), msg))
        warnings.append(msg)
    assets = all_assets(project)
    flow2 = is_flow2(project)                                           # 新しい流れ：脚本段階の話には読み・英訳・演技の欄・ビートを求めない。素材の英文はビートで使う素材だけ
    script_eps = script_only_eps(project)
    used_ids = used_asset_ids(project) if flow2 else None
    no_tempo = sum(1 for ep in project.get("episodes") or [] if ep.get("id") not in script_eps for sc in ep.get("scenes") or [] for l in sc.get("lines") or []
                   if l.get("kind") == "line" and l.get("char") not in ("テロップ", "ナレーション") and (l.get("tempo") or "").strip() not in TEMPO_KINDS)   # 「normal」など 3 つ以外の値も（ルールパックの脚本が全行 normal で、全部同じ速さになっていた）
    if no_tempo:                                                        # 速さの無い行は作品の既定（普通）になる
        warnings.append(f"速さ（tempo：平静／速い／遅い のどれか。normal などは読めない）の付いていないセリフが {no_tempo} 行あります。基本は平静、言い合い・焦りは速い、悲しみ・衝撃のあと・打ち明けは遅い、を付けてください（脚本の秒数と動画の話す速さがこれで決まります）")
    LATER_RE = re.compile(r"\b(later|then|afterwards|after that|eventually|finally|by the end|until|moves? (to|over)|walks? (over|in|to|away)|sits? down|kneels? down|stands? up|gets? up|jumps? to)\b", re.I)
    for ep in project.get("episodes") or []:                            # シーンごとの見直し（情緒の量・配置の説明）
        for k, sc in enumerate(ep.get("scenes") or [], 1):
            name = f"{ep_name(project, ep.get('n'))}の{scene_word(project)} {k}" + (f"「{sc.get('title_ja')}」" if sc.get("title_ja") else "")
            ls = [l for l in sc.get("lines") or [] if l.get("kind") in ("line", "action")]
            tot = sum(_num(l.get("sec")) for l in ls)
            quiet = sum(_num(l.get("sec")) for l in ls if l.get("kind") == "action")
            if tot >= 15 and quiet / tot > 0.4 and not flow2:          # 新しい流れは無言の割合の数字を使わない（物語が進まない場面は 0）。無言が 4 割を超えると間が長くテンポが悪いので知らせる
                warnings.append(f"{name}：セリフの無い時間が {quiet / tot * 100:.0f}%（{quiet:.0f} / {tot:.0f} 秒）あります。2.5〜3.5 割までにしてください（様子・受け・間は 1 シーンで 1 か所。セリフを足すか、ト書きの秒を削る）")
            m = LATER_RE.search(sc.get("blocking_en") or "")
            if m:                                                         # 全ビートに同じ文が入るので、後の動き（あとで座る等）を冒頭から描いて分身・余計な人が出た
                warnings.append(f"{name}：配置の説明（blocking_en）に途中の動き「{m.group(0)}」が書かれています。配置の説明はシーンの始まりの立ち位置だけにし、途中で移る・座る・立ち上がるなら、動いたビートからそのビートの立ち位置（cuts[].placements）を書き替えてください（beat-set）。全員を 1 か所に寄せないでください（全ビートに同じ文が入るので、後の様子まで冒頭から描かれ、分身や余計な人が出ます）")
    gaps = uncovered_spots(project)                                     # 玄関で話す場面なのに舞台の画像が奥の座敷だけで、動画が玄関を想像して変な画になった
    if gaps:
        def _g(g):
            return f"{g['name']}（" + "、".join(f"{ja}＝{'・'.join(sc[:2])}{' ほか' if len(sc) > 2 else ''}" for ja, sc, _f in g["spots"][:3]) + "）"
        warnings.append("舞台の画像に、シーンで演じる場所が写っていないかもしれません：" + "、".join(_g(g) for g in gaps[:4]) + (f" ほか {len(gaps) - 4} 件" if len(gaps) > 4 else "")
                        + "。変な背景になる場面があれば、その舞台を素材の「生成」で作り直すと、シーンでよく使う場所を写した 4 面になります")
        over = [(g["name"], ja) for g in gaps for ja, sc, f in g["spots"] if not f]
        if over:                                                          # 1 枚（4 面）に写せる数を超えた立ち位置は、作り直しても写らない
            warnings.append("舞台の画像 1 枚に写せる立ち位置（4 か所）を超えています：" + "、".join(f"{n}の{ja}" for n, ja in over[:4])
                            + "。その場所で演じる場面が多いなら、舞台を分けてください（例：店の入口と台所を別の舞台に）")
    ids = [a["id"] for k in ASSET_KINDS for a in project["assets"].get(k, [])]
    for aid in ids:
        if not ID_RE.match(aid):
            errors.append(f"素材 id '{aid}' の形式が不正です（英小文字・数字・_）")
    for k in ASSET_KINDS:
        for a in project["assets"].get(k, []):
            for lk in a.get("looks", []) or []:
                if not ID_RE.match(lk.get("look", "")):
                    errors.append(f"素材 '{a['id']}' の外見 id '{lk.get('look')}' の形式が不正です")
                if not lk.get("description_en") and (used_ids is None or lk.get("id") in used_ids):
                    errors.append(f"人物 '{a['id']}' の外見 '{lk.get('name_ja')}' に description_en がありません")
    dup = {i for i in ids if ids.count(i) > 1}
    for d in sorted(dup):
        errors.append(f"素材 id '{d}' が重複しています")
    if project["settings"].get("aspect_ratio") not in ("9:16", "16:9"):
        errors.append("settings.aspect_ratio は 9:16（ショート）か 16:9（長編）にしてください")
    for _ep in project.get("episodes") or []:
        if _ep.get("act") not in (None, 1, 2, 3):
            errors.append(f"{ep_name(project, _ep.get('n'))}の act（幕）は 1・2・3 のどれかにしてください")
    for ep in project.get("episodes", []):
        prep = ep.get("id") not in script_eps                           # 制作の準備のあとの話（新しい流れ以外は常に True）
        for si, sc in enumerate(ep.get("scenes", []) or [], 1):
            tag = f"{ep_name(project, ep.get('n'))} {scene_word(project)} {si}: "
            if not sc.get("lines"):
                warnings.append(tag + "行（セリフ・ト書き）がありません")
            if not (_exact_id(project, "locations", sc.get("location_id")) or _exact_id(project, "locations", sc.get("location"))):
                warnings.append(tag + f"場所「{sc.get('location') or '（未設定）'}」に対応する舞台の素材がありません（location_id を付けるか、舞台の名前を合わせる）")
            for ref in (sc.get("cast_ids") or []) + (sc.get("cast") or []):
                if not _exact_id(project, "characters", ref):
                    warnings.append(tag + f"出演「{ref}」に対応する人物の素材がありません（cast_ids を付けるか、名前を合わせる）")
            missing_en = sum(1 for l in sc.get("lines", []) if not (l.get("en") or "").strip())
            if missing_en and prep:
                warnings.append(tag + f"英語の脚本（lines[].en）が無い行が {missing_en} 本あります（脚本形式の書き出しは原文のまま）")
            warnings.extend(tag + w for w in _scene_address_warnings(project, sc))   # 3 人以上で相手が変わる行の呼びかけ・場の表
            warnings.extend(tag + w for w in _scene_voice_warnings(project, sc))     # 敬語の段・感情の言語化・戦術の連続・AI 語彙
            if len(sc.get("cast_ids") or sc.get("cast") or []) >= 2 and not (sc.get("blocking") or {}) and prep:
                warnings.append(tag + "配置（blocking：誰がどこに座る・立つ）がありません。ビートごとに人物の位置が変わりやすくなります（アシストに「配置を決めて」と頼む）")
            for l in sc.get("lines", []):
                if l.get("kind") == "line" and l.get("char") not in ("テロップ", NARRATOR, None, "") and not _exact_id(project, "characters", l.get("char")):
                    warnings.append(tag + f"話者「{l.get('char')}」が人物の名前と一致しません（素材の name_ja と同じ表記にする）")
            for l in sc.get("lines", []):
                if l.get("kind") == "line" and not l.get("char"):
                    errors.append(tag + f"話者の無いセリフがあります（{(l.get('text') or '')[:12]}）")
                if l.get("kind") == "line" and l.get("char") != "テロップ" and prep:
                    prob = speech_problem(l.get("text"), l.get("speech"))
                    if prob:
                        warnings.append(tag + f"セリフ「{(l.get('text') or '')[:14]}」：{prob}。全行にひらがなの読みが必要です（「仕上げる」で直せます）")
                    if l.get("char") != NARRATOR:
                        lack = [ja for k, ja in (("voice_en", "声の出し方"), ("face_en", "表情")) if not (l.get(k) or "").strip()]
                        if lack:
                            warnings.append(tag + f"セリフ「{(l.get('text') or '')[:14]}」に{'・'.join(lack)}の指示（{'／'.join(k for k in ('voice_en', 'face_en') if not (l.get(k) or '').strip())}）がありません（声が平坦・機械的になる。「仕上げる」で直せます）")
                        kt, _ = to_kind(project, l.get("to"))
                        if kt == "none":
                            warnings.append(tag + f"セリフ「{(l.get('text') or '')[:14]}」に話す相手（to）がありません。人物の名前か「全員」「独り言」「画面外：名前」を必ず書く（推測させると相手を取り違える。生成時はエラー）")
                        elif kt == "unknown":
                            warnings.append(tag + f"セリフ「{(l.get('text') or '')[:14]}」の相手「{l.get('to')}」が登場人物の名前と一致しません（name_ja と同じ表記か「全員」「独り言」「画面外：名前」）")
                if not l.get("sec") and not (l.get("kind") == "line" and l.get("char") == "テロップ") and prep:   # テロップは画面の文字なので 0 秒で正しい（毎回「問題なし」と報告させていた）
                    warnings.append(tag + f"秒数の無い行があります（{(l.get('text') or '')[:12]}）")
            limit = float(project["settings"].get("cut_seconds") or 30)
            from . import models as _M
            _vm = _M.video_model(project)
            if flow2 and prep and not any(c.get("episode") == ep.get("id") and (c.get("video") or {}).get("versions") for c in project.get("cuts", [])):   # まだ動画を作っていない話だけ（作り終えた話の作り直しを止めない）。セリフが 1 ビートに入るか・秒を縮めていないか（目安 14 秒の語りの行の秒を 9.6 秒に書き換えて 10 秒のビートに入れると、声が最後のコマまで続いて語尾が切れる）
                _cps_l, _pad_l = speech_cps(project), speech_pad(project)
                for l in sc.get("lines", []):
                    if l.get("kind") != "line" or l.get("char") == "テロップ" or not (l.get("speech") or "").strip():
                        continue
                    _est = estimate_line_seconds(l, _cps_l, _pad_l)
                    _said = f"「{(l.get('text') or '')[:14]}」"
                    if _est > float(beat_max_seconds(project, ep)):
                        errors.append(tag + f"セリフ{_said}は話すのに約 {_est:g} 秒かかり、1 ビートの最長 {float(beat_max_seconds(project, ep)):g} 秒に入りません。言葉を変えずに、文の切れ目（。や、）で 2 行に分ける（秒を縮めない）")
                    elif l.get("sec") and float(l["sec"]) < _est - 0.05:    # 目安より短ければ直させる（目安 − ゆとり 1 秒まで通すと、ゆとりの無い秒でビートが組めて声が切れる。切れた例はどれも、行の秒が今の目安より 1.4〜2.2 秒短かった）
                        errors.append(tag + f"セリフ{_said}の秒 {float(l['sec']):g} は、話す長さの目安 {_est:g} 秒より短く、声が途切れます。秒を目安に戻す（ビートに入らないなら、言葉を変えずに行かビートを分ける）")
            min_secs = beat_min_seconds(project, float(min(_M.allowed_seconds(_vm)) if _vm.fixed_seconds else _vm.min_seconds))
            shots_here = scene_shots(sc) if prep else []
            if flow2:                                                   # 新しい流れ：ビートの秒は動画生成モデルの最短〜beat_max_seconds。外れたらエラー（プログラムが数えて直させる）
                limit = float(beat_max_seconds(project, ep))
            for i, (_, secs) in enumerate(shots_here, 1):
                if secs > limit:
                    (errors if flow2 else warnings).append(tag + f"ビート {i} が {secs:g} 秒で、1 クリップの上限 {limit:g} 秒を超えます（" + ("話者が変わる所か出来事の区切りで 2 つに分ける。収まらないときだけセリフを少し短くする" if flow2 else "点をクリックして分割") + "）")
                elif secs and secs < min_secs:
                    (errors if flow2 else warnings).append(tag + f"ビート {i} が {secs:g} 秒で、動画生成モデル（{_vm.name_ja}）の最短 {min_secs:g} 秒より短い（" + ("前後のビートと合わせる" if flow2 else "次のビートと合わせるか、無言のカットで埋める") + "）")
            loc_found = _exact_id(project, "locations", sc.get("location_id")) or _exact_id(project, "locations", sc.get("location"))
            if sc.get("blocking") and prep:
                la = find_asset(project, loc_found) if loc_found else None
                anchor_ids = {x.get("id") for x in ((la[1].get("anchors") if la else None) or [])}
                for who, where in (sc.get("blocking") or {}).items():
                    if anchor_ids and isinstance(where, str) and ID_RE.match(where) and where not in anchor_ids:
                        warnings.append(tag + f"配置のアンカー '{where}'（{who}）が舞台にありません（舞台を差し替えた？ アシストに「素材を差し替えたので脚本を見直して」）")
                if la and not (la[1].get("staging_en") or "").strip():
                    warnings.append(tag + "舞台に staging_en（部屋の中の奥・手前・入口など空間の配置）がありません。blocking_en（画面の左右）と両方要ります")
                if not (sc.get("blocking_en") or "").strip():
                    warnings.append(tag + "blocking_en（画面の左右と立ち位置）がありません。staging_en（空間）と両方要ります")
            sid = sc.get("id") or f"s{si}"
            has_prompt = any(c.get("episode") == ep.get("id") and (c.get("shot_ref") or "").startswith(sid + "#") and ((c.get("prompt_ja") or c.get("prompt_en") or "").strip())
                             for c in project.get("cuts", []))
            if len(shots_here) >= 2 and has_prompt and not (sc.get("continuity_md") or "").strip():
                warnings.append(tag + "連続性表（continuity_md）がありません。ビートごとに人物・物の出入りや位置が食い違いやすい（アシストは動画プロンプトの前に必ず作る）")
    undecided = [x for x in undecided_settings(project) if not (x == "ジャンル" and is_original(project))]   # 原作の作品はジャンルを決めない
    if undecided:
        warnings.append("設定が未決定です: " + "・".join(undecided) + "（AI アシストと相談して決めるか、設定タブで選びます）")
    if project["settings"].get("episode_mode") == "multi" and len(project.get("episodes", [])) < 2:
        warnings.append("連続もの（multi）なのにエピソードが 1 つです（概要と脚本で追加できます）")
    if True:                                                          # 送る文は常に英語
        missing_en = [a.get("name_ja") or a["id"] for k in ASSET_KINDS for a in project["assets"].get(k, []) if not (a.get("name_en") or a.get("short_en")) and (used_ids is None or a["id"] in used_ids)]
        if missing_en:
            warnings.append("英語名（name_en）が無い素材: " + "・".join(missing_en[:6]) + ("…" if len(missing_en) > 6 else "") + "（動画プロンプトでは日本語名のまま使われます。「編集」か AI アシストで付けられます）")
    for ch in project["assets"].get("characters", []):
        if used_ids is not None and ch["id"] not in used_ids:           # 新しい流れ：まだビートで使っていない人物の英文は制作の準備で書く
            continue
        if not ch.get("voice_en"):
            warnings.append(f"人物 '{ch['id']}' に voice_en（声の指定）がありません")
        if not ch.get("description_en"):
            errors.append(f"人物 '{ch['id']}' に description_en がありません")

    cuts = project.get("cuts", [])
    if not cuts and not flow2:
        warnings.append("カットがまだありません（アシストで脚本を書いてください）")
    for _ep in (project.get("episodes") or [None]):                 # ビート数の推奨は 1 話ごと（3 話ぶんを合計して「39 は多い」と毎回出ていた）
        _n = sum(1 for c in cuts if not c.get("orphan") and (_ep is None or c.get("episode") == _ep["id"]))
        if _n and not (6 <= _n <= 20) and not is_original(project):   # 原作の作品では出さない（原作を変えないと消えない警告のため）
            warnings.append((f"{ep_name(project, _ep.get('n'))}の" if _ep and len(project.get("episodes") or []) > 1 else "") + f"ビート数 {_n}（推奨 6〜20）")
    warnings.extend(_twist_lints(project))                            # 連続もので反転の型が続いていないか
    if is_short(project):   # ルールパックのジャンル（8 つ・2 つまで）
        from . import rulepack as _RP
        _gs = [str(g).strip() for g in (project.get("settings") or {}).get("genres") or []]
        _bad = [g for g in _gs if g not in _RP.ALL_GENRES and g not in _RP.GENRE_ALIAS]
        if _bad:
            warnings.append(f"ジャンル「{'・'.join(_bad)}」はルールパックに無い（{'・'.join(_RP.GENRES)} から 2 つまで。職場・家族・学園は舞台や題材なので構想に書く）")
        if len(_gs) > 2:
            warnings.append(f"ジャンルが {len(_gs)} つあります（2 つまで。先頭が主、2 つ目が副）")
    # 見せ所の寄りの回数の点検（1 話 3 回未満で知らせる）はやめた（回数を満たすために意味の無い寄りが足された。回数は決めず、効果的なら入れる）
    if cuts and not cuts[0].get("dialogue") and float(cuts[0].get("seconds") or 0) > 5:   # 情緒を重視：出だしは声でなくてよいが、最初のセリフは 5 秒以内
        warnings.append(f"カット 1: 最初のビートにセリフが無く {float(cuts[0].get('seconds') or 0):g} 秒あります。冒頭 3 秒で気になる画か出来事を見せ、最初のセリフは 5 秒以内に入れてください（冒頭 3 秒で 30〜50% が離脱）")
    for c in cuts:                                                    # 1 ビート 1 話者（2 人が交互に話すツーショットが最も壊れる＝MTAVG-Bench、Veo 公式例も 1 クリップ 1 話者）
        if c.get("orphan"):
            continue
        spk = [d.get("char") for d in (c.get("dialogue") or []) if d.get("char") and d.get("char") != NARRATOR]
        if len(set(spk)) >= 2 and (len(spk) >= 3 or float(c.get("seconds") or 0) > 6):
            warnings.append(f"カット {c['n']}: 話者が {len(set(spk))} 人（{len(spk)} 行）います。1 ビート 1 話者に分け、返事は次のビートに（短い掛け合い 2 本・6 秒以内だけ可）。2 人が交互に話す 1 本は話者と口の対応が最も崩れます")
    seen_n = set()
    for c in cuts:
        n = c["n"]
        tag = f"カット {n}: "
        if n in seen_n:
            errors.append(tag + "番号が重複しています")
        seen_n.add(n)
        secs = float(c.get("seconds") or project["settings"].get("cut_seconds", 8))   # 以前はカット数の検査の後で代入していて、前のビートの秒数で平均を計算していた（誤検知 74 件）
        refs = list(c.get("characters", [])) + list(c.get("props", []))
        if c.get("location"):
            refs.append(c["location"])
        for r in refs:
            if not r.startswith("@") or r[1:] not in assets:
                errors.append(tag + f"参照 '{r}' の素材が登録されていません")
        for m in mentions(c.get("prompt_en", "")):
            if m not in assets:
                errors.append(tag + f"プロンプト内の @{m} が登録されていません")
        from . import prompts as _prm
        p_text = c.get("prompt_en") if _prm.has_on_screen(c.get("prompt_en")) else (c.get("prompt_ja") if _prm.has_on_screen(c.get("prompt_ja")) else None)
        if p_text is not None:                                          # 「映る:」の宣言あり：宣言の id が正しいか、本文に宣言外の人物が出ていないか
            declared = set(m.split(":")[0] for m in _prm.on_screen_refs(p_text))
            for m in _prm.on_screen_refs(p_text):
                if m not in assets:
                    errors.append(tag + f"「映る:」の @{m} が登録されていません")
            for d in c.get("dialogue") or []:                          # 生成直前だけ：相手（to）の無いセリフは生成を止める（LLM の推測は当たらない＝Inoue ら 2025）
                if d.get("char") != NARRATOR and not d.get("via") and not (d.get("to") or "").strip():
                    gen_err(tag + f"セリフ「{(d.get('ja') or '')[:14]}」に話す相手（to）がありません。脚本の行に相手（名前／全員／独り言／画面外：名前）を書いて「脚本から更新」してください")
                    break
            for d in c.get("dialogue") or []:                          # 話しかける相手が映る: に無い（相手役の参照漏れ）
                if d.get("to_offscreen") or (d.get("to") or "") in (TO_ALL, TO_SELF, TO_OFF):
                    continue
                to = (d.get("to") or "").lstrip("@")
                if to and to in assets and to.split(":")[0] not in declared and not re.search(r"画面外|off[- ]?screen", (d.get("direction_en") or "") + (d.get("ja") or "")):
                    warnings.append(tag + f"{d.get('char')} が @{to} に話しかけていますが、「映る:」に @{to} がありません（相手も映るなら 映る: に足す。画面外なら演技指示に「画面外」と書く）")
                    break
            for sh in _prm.parse_shots(p_text, c.get("seconds")):
                prose = " ".join(sh["prose"])
                if re.search(r"off[- ]?screen|out of frame|画面外|フレーム外", prose, re.I):
                    continue
                sh_decl = set(m.split(":")[0] for m in sh.get("on_screen") or []) or declared
                for m in mentions(prose):
                    if m in assets and assets[m][0] == "characters" and m.split(":")[0] not in sh_decl:
                        warnings.append(tag + f"本文に @{m} が出ますが、そのカットの「映る:」にありません（映らないなら書かない、または「画面外で」と書く。映るなら映る: に足す）")
        p_ment = set(mentions((c.get("prompt_ja") or "") + "\n" + (c.get("prompt_en") or "")))
        if p_ment and p_text is None:
            warnings.append(tag + "プロンプトに「映る:」の行がありません（参照を推測しています。カットごとに 映る: @id, @id を書くと正確になります。「仕上げる」で直せます）")
        if p_ment and p_text is None:                                   # 宣言が無いときだけ、従来の食い違い検査
            for r in c.get("characters", []):
                rid = r.lstrip("@")
                if rid in assets and rid not in p_ment and rid.split(":")[0] not in {m.split(":")[0] for m in p_ment}:
                    warnings.append(tag + f"参照に {r} がありますがプロンプトに出てきません（このビートに映らないなら参照の「×」で外す。映るならプロンプトに @{rid} と書く）")
            for m in p_ment:
                if m in assets and assets[m][0] == "characters" and m.split(":")[0] not in {r.lstrip("@").split(":")[0] for r in c.get("characters", [])}:
                    warnings.append(tag + f"プロンプトに @{m} がいますが参照（characters）に入っていません（＋参照で足す）")
        if not (c.get("prompt_en") or "").strip() and not (c.get("prompt_ja") or "").strip():
            gen_err_else_warn(tag + "プロンプトがありません（prompt_ja / prompt_en。「動画制作へ進む」か「仕上げる」で書きます）")   # 物語の確定前はプロンプトを空にしておくので、生成時だけエラー
        elif not (c.get("prompt_en") or "").strip():
            errors.append(tag + "送信用の英語版（prompt_en）がありません。送る文は英語だけなので生成できません（「仕上げる」か「このビートを書き直してもらう」で作れます）")
        elif c.get("prompt_en_stale"):
            warnings.append(tag + "日本語版を直した後、英語版（prompt_en）を更新していません（古い英語版が送られます）")
        if not (c.get("prompt_en") or "").strip():
            pass
        elif not re.search(r"^(SCENE CONTEXT|ACTIVE REFERENCES|POSITIVE LOCKS)\s*$", c["prompt_en"], re.M):   # 作法書（Higgsfield）形式は本文の型を検査しない
            pe = c["prompt_en"]
            n_shots = sum(1 for ln in pe.split("\n") if re.match(r"^\s*\[\s*(?:Shot\s*\d+\s*[·|:]\s*)?\d+(?:\.\d+)?\s*-\s*\d+", ln, re.I))
            if n_shots > 3:
                warnings.append(tag + f"1 ビートにカットが {n_shots} 個（{secs:g} 秒）。1 ビートは最大 3 カット（公式ガイド：詰め込むとカメラが乱れる）")
            elif n_shots >= 2 and secs / n_shots < 1.5:
                warnings.append(tag + f"1 ビートにカットが {n_shots} 個で 1 カット平均 {secs / n_shots:.1f} 秒。短すぎると画が崩れやすい（1 カット 1〜3 秒。反応や余韻は長く）")
            if n_shots <= 1 and secs >= 7:                             # 視聴維持（調査：同じ構図が 5 秒を超えると離脱、8 秒で確実に）
                warnings.append(tag + f"{secs:g} 秒のビートがカット 1 つです。同じ構図が 5 秒を超えると離脱しやすいので、2 カットに分けるか、人物の移動・カメラの寄りを本文に入れてください")
            _cue_lines = [l for l in (cut_lines(project, c) or []) if l.get("kind") == "action" and CUE_RE.search(l.get("text") or "")]   # 合図（震える・鳴る・通知・ノック）の行
            _shots_parsed = _prm.parse_shots(pe, secs)
            for _k, _sh in enumerate(_shots_parsed or [], 1):                # セリフの無いカットが長い（見ているだけのシーンが長いとテンポが崩れる）
                _len = float(_sh.get("end") or 0) - float(_sh.get("start") or 0)
                _lab = (_sh.get("label") or "").lower()
                if not _sh.get("dialogue") and _len > 2.5 and not re.search(r"wide|full|establishing|insert", _lab):
                    warnings.append(tag + f"カット {_k} はセリフが無いのに {_len:.1f} 秒あります（無言のカットは動きに要る時間だけ、目安 1〜2 秒。見せ場の状況や大きな動きだけ長くしてよい。意図した間なら ack）")
            if _cue_lines and _shots_parsed and _shots_parsed[0].get("dialogue") and n_shots >= 1:   # 合図とセリフを同じカットに入れると合図が映らない
                warnings.append(tag + f"合図の行「{(_cue_lines[0].get('text') or '')[:14]}」があるのに、最初のカットにセリフが入っています。合図はセリフの無い 1.5〜2 秒のカットにして、次のカットで見る → 話す、の順に")
            for _sh in _shots_parsed:
                if n_shots >= 2 and (_sh["end"] - _sh["start"]) > 5:
                    warnings.append(tag + f"カット {_sh['start']:g}-{_sh['end']:g}s が 5 秒を超えています。3〜5 秒に 1 回は画面（構図・動き・文字・音）を変えてください")
                    break
            if re.search(r"\b(fast|rapid|whip|crash zoom|quick(ly)?)\b", pe, re.I) and not camera_lab(project):   # 映画の技法の辞典を使う作品（既定）は速い動きも使う
                warnings.append(tag + "プロンプトに fast／quick／whip などの速い動きの語があります（Seedance 公式：品質を最も落とす語。slow・steady に）")
            if re.search(r"\bcut(s)? to\b", pe, re.I) and n_shots <= 1:
                warnings.append(tag + "本文の中に「cut to」があります。カットは [Shot 2 · 開始-終了s · …] の見出しで区切ってください")
            # 脚本を直した後にプロンプトが古いまま、を検出する（セリフ行の数で見る）
            n_prompt = sum(1 for ln in c["prompt_en"].split("\n") if re.match(r"^\s*(?:Dialogue|セリフ)\s*[:：]", ln))
            n_script = len(c.get("dialogue") or [])
            if n_prompt and n_prompt != n_script:
                _msg = tag + f"プロンプトのセリフ行が {n_prompt} 本、脚本のセリフが {n_script} 本で合いません（脚本のセリフが抜けると別の人が話します。脚本を直したならプロンプトを書き直す）"
                gen_err_else_warn(_msg)   # 生成は止める（英語版でセリフが 1 本抜けて別の人が話した）
        if not c.get("action_ja") and not c.get("dialogue"):
            errors.append(tag + "action_ja かセリフのどちらかを書いてください")
        if CJK_RE.search(_strip_quotes(c.get("prompt_en", ""))) and not japanese_prompt_ok:
            warnings.append(tag + "プロンプトが日本語です。選択中の動画モデル（Veo）は英語のほうが意図どおりになりやすいので、英訳するか Seedance に切り替えるのがおすすめです")
        speakers = []
        for d in c.get("dialogue", []):
            ch = d.get("char", "")
            if ch == NARRATOR:                                          # ナレーションは画面外の語り（素材ではない）。以前はここでエラーになり、アシストが「ナレーションは生成できない」とテロップに置き換えていた
                continue
            if not ch.startswith("@") or ch[1:] not in assets:
                errors.append(tag + f"セリフの話者 '{ch}' が登録されていません")
            elif d.get("via"):                                          # 電話・録音の声：本人は映らない（characters に入れない）。心の声は本人が映っていても、映っていなくてもよい（映らない人の心の声＝その人が見ている物の画に考えだけが聞こえる）
                pass
            elif ch.split(":")[0] not in [x.split(":")[0] for x in c.get("characters", [])]:   # 外見（@id:look）で参照している場合も同じ人物として扱う
                errors.append(tag + f"セリフの話者 {ch} がこのカットの characters に入っていません")
            if ch not in speakers:
                speakers.append(ch)
            prob = speech_problem(d.get("ja"), d.get("speech"))
            if prob:                                                  # 読みが無い／漢字が残るセリフは送らせない（音声が読み間違える）
                errors.append(tag + f"セリフ「{d.get('ja','')}」：{prob}。脚本の全行にひらがなの読みを付けてから「脚本から更新」（「仕上げる」で直せます）")
            ln = len(d.get("ja", ""))
            if ln > 40:                                               # 冗長になっても伝わることを第一：長さは止めない。極端に長い行だけ注意
                warnings.append(tag + f"セリフ「{d.get('ja','')[:20]}…」が {ln} 文字。伝わるなら長くてよいが、1 行 1 つの内容に分けると聞き取りやすい（約 {ln / SPEECH_CPS:.0f} 秒）")
        from . import framework as _FWv
        _mx = int(_FWv.limit(project, "max_speakers", 2))                 # 1 ビートの話者の上限（FW の limits.max_speakers。書かなければ 2 人）
        if len(speakers) > _mx:
            from . import prompts as _prm                                # カットごとの話者を読む
            _sp_shots = _prm.parse_shots(c.get("prompt_en") or "", c.get("seconds")) if (c.get("prompt_en") or "").strip() else []   # 生成プロンプトのカット
            if len(_sp_shots) >= 2 and all(len({s for s, _ in (sh.get("dialogue") or [])}) <= 1 for sh in _sp_shots):   # どのカットも話す人が 1 人以下なら止めない（3 カットに 1 人ずつなら危なくない）
                warnings.append(tag + f"話者が {len(speakers)} 人います。カットごとに 1 人ずつなので生成はできますが、口と声の対応を確かめてください")
            else:
                errors.append(tag + f"話者が {_mx + 1} 人以上います（上限 {_mx} 人。カットごとに 1 人ずつなら可）")
        _lo = 3
        if not (_lo <= secs <= 30):
            errors.append(tag + f"秒数 {secs:g} が範囲外です（{_lo}〜30 秒）")
        total_ja = sum(len(d.get("ja", "")) for d in c.get("dialogue", []))
        _cps = speech_cps(project) or SPEECH_CPS                       # モデルの話す速さ（値は models.Model.speech_cps）
        _kana = sum(len(_SPEECH_STRIP_RE.sub("", d.get("speech") or d.get("ja") or "")) for d in c.get("dialogue", []))   # 話す長さは読み（かな）で数える（漢字の字数では 51 字＝76 拍の語りが 10 秒に収まると出た）
        if _kana > secs * _cps:
            warnings.append(tag + f"セリフの読み合計 {_kana} 文字は {secs:g} 秒に収まりにくいです（目安 1 秒 {_cps:g} 文字）")
        elif c.get("dialogue") and secs >= 5 and total_ja < secs * 1.6:
            warnings.append(tag + f"セリフ合計 {total_ja} 文字に対して {secs:g} 秒は長め（話しが間延びして遅く聞こえる。1 秒 {_cps:g} 文字＋間で見積もる）")
        est = c.get("seconds_est")
        if not est:                                                   # 同期前の作品でも目安を出す（脚本の行から計算）
            _ls = cut_lines(project, c)
            est = estimate_beat_seconds(_ls, _cps, speech_pad(project)) if _ls else None
        if est and abs(secs - est) > max(2.0, 0.4 * est):            # 内容の目安と大きくずれる秒数（アシストの手付けが長すぎ／短すぎ）
            n_ja = sum(len(d.get("ja", "")) for d in c.get("dialogue", []))
            warnings.append(tag + f"秒数 {secs:g} 秒は内容の目安 {est:g} 秒（セリフ {n_ja} 文字＋動き）とずれています。目安に揃えるなら python -m motto_studio seconds <slug> --force、演出で伸ばすなら理由を持って ±1〜2 秒まで")
        if c.get("dialogue") and secs >= 5:   # 1 ビートの無言は 4 割まで（6〜7 秒のビートにセリフ 1 本 2 秒だと無言 7 割）。原作の作品にも出す（原作がどうであれこのスタイルに寄せる）
            _talk = sum(len(d.get("ja") or "") for d in c["dialogue"]) / _cps + 0.3 * len(c["dialogue"])
            if _talk / secs < 0.6:
                warnings.append(tag + f"{secs:g} 秒のビートで話す時間が約 {_talk:.1f} 秒（無言 {100 - _talk / secs * 100:.0f}%）です。1 ビートの無言は 4 割までにしてください（セリフを足す・秒数を削る・受けの画は 1〜2 秒）")
        if not c.get("dialogue") and secs > 3:   # 情緒・高品質なドラマ体験を重視：様子・受けの画（セリフ無し）は 1〜2 秒。動画の最短（5 秒）に合わせて前後と組むので、セリフ無しで 5 秒を超えるビートだけ知らせる
            warnings.append(tag + f"セリフの無いビートが {secs:g} 秒あります。様子や受けの画は 1〜2 秒にし、前後のセリフのビートと合わせるか、秒数を削ってください")
        cam = (c.get("camera_en") or "").strip().lower()
        idx = project["cuts"].index(c)
        prev = project["cuts"][idx - 1] if idx > 0 else None
        if prev is not None and cam and cam == (prev.get("camera_en") or "").strip().lower():
            warnings.append(tag + "カメラ（camera_en）が直前のカットと同じです。ショットサイズかアングルを変えてください")
        prev_end = -1
        for t in sorted(c.get("telop", []), key=lambda t: t["start"]):
            if not (0 <= t["start"] < t["end"] <= secs):
                errors.append(tag + f"テロップ「{t['text']}」の時刻が 0〜{secs:g} 秒の範囲外です")
            if t["start"] < prev_end:
                errors.append(tag + f"テロップ「{t['text']}」が前のテロップと重なっています")
            prev_end = t["end"]
            if len(t["text"]) > 18:
                warnings.append(tag + f"テロップ「{t['text']}」が {len(t['text'])} 文字（推奨 18 以内）")
        if n == 1 and not any(d for d in c.get("dialogue", [])) and not any(t["start"] <= 3 for t in c.get("telop", [])):
            warnings.append("カット 1 の 3 秒以内にセリフもテロップもありません（掴みが弱い）")
        if allowed_seconds and int(round(secs)) not in allowed_seconds:
            warnings.append(tag + f"秒数 {secs:g} は選択モデルでは指定できません（{'/'.join(str(x) for x in allowed_seconds[:8])}{'…' if len(allowed_seconds) > 8 else ''} 秒に丸めます）")
        uses_board = c.get("mode", "storyboard") == "storyboard" and selected_version(c, "board") is not None
        if model_max_refs and not (board_only_model and uses_board):   # 実際に送る枚数で数える（以前は reference モードでも絵コンテ分 +1 を足していて、4 枚ちょうどで誤検知していた＝192 件）
            _sent, _dropped, _cont = _prm.plan_refs(project, c, model_max_refs, uses_board=uses_board, extract=False)
            if _dropped and not (_cont and all(k == "locations" for k, _, _ in _dropped)):   # 最初の 1 コマのために場所だけ省くのは設計どおり（最初の 1 コマが場所を写している）なので黙る
                _names = "、".join(dict.fromkeys(a.get("name_ja") or a["id"] for _, a, _ in _dropped))
                warnings.append(tag + f"参照画像が上限 {model_max_refs} 枚を超えるので {_names} を省いて送ります（優先：{'最初の 1 コマ → ' if _cont else ''}人物・小道具 → 場所）")
        for r in refs:                                                  # ここから生成直前だけ
            found = assets.get(r[1:])
            if found and not found[1]["images"]:
                gen_err(tag + f"{r} に画像がまだありません（素材の段階で作ってください）")
        if c.get("mode", "storyboard") == "storyboard" and selected_version(c, "board") is None:
            gen_err(tag + "絵コンテがまだありません（絵コンテの段階で作ってください）")
    # 合計尺と目標（target_seconds）の比較はしない（だいたい合わないため。画面の「/ 目標 N 秒（超過）」も無い）
    for ep in project.get("episodes", []):
        warnings.extend(_intro_warnings(project, ep))                  # 人物の初登場で名前が出ているか
    warnings.extend(_camera_monotony(project))                         # シーン単位のカメラの単調さ
    warnings.extend(_face_warnings(project))                           # 表情の語が無いカット（怒る・泣く場面で笑顔になるのを防ぐ）
    warnings.extend(_negation_warnings(project))                       # 否定語の多いカット（否定は 36〜38% 違反＝NEGATE。肯定形へ）
    warnings.extend(_plan_warnings(project))                           # 演出表
    warnings.extend(_continuity_lints(project))                        # 軸越え・肩越しの前景
    bgm = project["settings"].get("bgm", {}).get("path")
    if bgm and not Path(bgm).exists():
        warnings.append(f"BGM ファイルが見つかりません: {bgm}")
    warnings.gen_moved = gen_moved
    return errors, warnings, _merge_at(errors, gen_only)


# ----------------------------------------------------------------------
# 変更の履歴（誰がいつ行ったかを追えるように）
# projects/<slug>/activity.jsonl に 1 行 1 件 {at, user, name, source, action, detail}。画面の「🕘 履歴」と作品カードの「最終更新」が読む
# ----------------------------------------------------------------------

ACTIVITY_FILE = "activity.jsonl"
ACTIVITY_MAX = 5000                                              # これを超えたら古い分を捨てる
_activity_cache = {}                                             # slug → (mtime, 最後の 1 件)。作品一覧が毎回ファイルを読まないように


def activity_path(slug):
    return PROJECTS_DIR / slug / ACTIVITY_FILE


def log_activity(slug, action, detail="", user=None, source="画面"):
    """1 件記録する。user は {id, name} か None（コマンド・認証なしのとき）。失敗しても本体の処理は止めない"""
    try:
        path = activity_path(slug)
        if not path.parent.exists():
            return
        row = {"at": now_iso(), "user": (user or {}).get("id") if user else None, "name": (user or {}).get("name") if user else None,
               "source": source, "action": str(action)[:80], "detail": str(detail or "")[:400]}
        last = last_activity(slug)                                     # 同じ出来事を 2 つの見張り（サーバーとコマンド）が同時に記録するのを防ぐ
        if last and all(last.get(k) == row[k] for k in ("user", "source", "action", "detail")):
            try:
                if abs((datetime.fromisoformat(row["at"]) - datetime.fromisoformat(last["at"])).total_seconds()) < 120:
                    return
            except Exception:
                pass
        with _ProjectLock(slug):
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            try:
                if path.stat().st_size > ACTIVITY_MAX * 300:
                    lines = path.read_text(encoding="utf-8").splitlines()[-ACTIVITY_MAX:]
                    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            except OSError:
                pass
        _activity_cache.pop(slug, None)
    except Exception:
        pass


def read_activity(slug, limit=300, user=None):
    """新しい順に最大 limit 件。user を渡すとその人の分だけ"""
    path = activity_path(slug)
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except Exception:
            continue
        if user and r.get("user") != user:
            continue
        rows.append(r)
    return list(reversed(rows[-limit:] if not user else rows))[:limit]


def last_activity(slug):
    path = activity_path(slug)
    try:
        mt = path.stat().st_mtime
    except OSError:
        return None
    c = _activity_cache.get(slug)
    if c and c[0] == mt:
        return c[1]
    last = None
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 4096))
            tail = f.read().decode("utf-8", "ignore").strip().splitlines()
        for line in reversed(tail):
            try:
                last = json.loads(line); break
            except Exception:
                continue
    except OSError:
        last = None
    _activity_cache[slug] = (mt, last)
    return last


def describe_patch(patch):
    """update_fields に渡された変更を、履歴用の短い日本語にする"""
    JA = {"title_ja": "題名", "concept_ja": "構想", "logline_ja": "ログライン", "promise_ja": "大きな期待", "synopsis_ja": "あらすじ", "world_ja": "世界観",
          "settings": "設定", "style": "画風", "assets": "素材", "episodes": "脚本", "cuts": "ビート", "budget_usd": "予算", "publish": "公開用のタイトル・説明・タグ"}
    parts = []
    for k, v in (patch or {}).items():
        if k == "settings" and isinstance(v, dict):
            parts.append("設定（" + "・".join(JA.get(x, x) for x in v.keys())[:80] + "）")
        elif k == "assets" and isinstance(v, dict):
            parts.append("素材（" + "・".join(f"{kind} {len(items) if isinstance(items, list) else ''}" for kind, items in v.items()) + "）")
        elif k == "cuts" and isinstance(v, list):
            ns = [str(c.get("n")) for c in v if isinstance(c, dict) and c.get("n") is not None]
            keys = sorted({x for c in v if isinstance(c, dict) for x in c.keys() if x != "n"})
            parts.append("ビート " + "・".join(ns[:6]) + ("…" if len(ns) > 6 else "") + "（" + "・".join(keys)[:60] + "）")
        elif k == "episodes" and isinstance(v, list):
            parts.append("脚本（" + "・".join(str(e.get("id")) for e in v if isinstance(e, dict)) + "）")
        else:
            parts.append(JA.get(k, k))
    return "、".join(parts)[:200]
