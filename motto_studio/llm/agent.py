"""API の送り先（Claude API・OpenAI API）で AI アシストの会話を回す。

アシストが使う道具を、作品のフォルダの範囲に絞って自前で用意する：
  read_file・list_files・grep        … この作品のフォルダ（と、読むだけなら @skills/・@templates/）
  write_file・edit_file              … この作品のフォルダだけ
  run_motto                         … python -m motto_studio <許可されたコマンド> <この作品> …（課金なし。assist.ALLOWED_CMDS）
  read_skill                         … templates/skills/<名前>/SKILL.md
会話の履歴は projects/<slug>/assist/api_session.json（送り先とモデルが変わったら新しく始める）。確認用の短い会話（fresh）は保存しない。
"""
import json
import re
import subprocess
import sys
from pathlib import Path

from .. import project as P
from . import provider_impl, _record
from .providers import IMG_NOTE, IMG_TYPES

MAX_STEPS = 120                         # 1 回の依頼で道具を使える回数
MAX_RESULT_CHARS = 30_000               # 道具の結果 1 つの上限（長いと履歴が膨らむ）
MAX_HISTORY_CHARS = 200_000             # 履歴がこれを超えたら古いやりとりから落とす（画像の中身は数えない。600_000 では 1 歩ごとに約 30 万トークンを送り直すことになり、API の使用量がかさむ）
OLD_RESULT_CHARS = 400                  # 前の依頼までの道具の結果はこの長さに縮める（読んだファイルの中身はもう要らない。今の依頼の中では縮めない＝キャッシュを崩さない）
MAX_IMAGE_BYTES = 5_000_000             # 道具で開ける画像 1 枚の上限
SKILLS_DIR = P.ROOT / "templates" / "skills"
TEMPLATES_DIR = P.ROOT / "templates"

TOOLS = [
    {"name": "read_file", "description": "Read a text file. Paths are relative to this project's folder; prefix @skills/ or @templates/ to read shared guides (read-only). Returns numbered lines.",
     "schema": {"type": "object", "properties": {"path": {"type": "string"}, "offset": {"type": "integer", "description": "1-based first line"}, "limit": {"type": "integer"}}, "required": ["path"], "additionalProperties": False}},
    {"name": "list_files", "description": "List files under a folder of this project (relative path, default the project root).",
     "schema": {"type": "object", "properties": {"path": {"type": "string"}}, "additionalProperties": False}},
    {"name": "grep", "description": "Search files of this project with a regular expression. Returns matching lines as path:line: text.",
     "schema": {"type": "object", "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}}, "required": ["pattern"], "additionalProperties": False}},
    {"name": "write_file", "description": "Create or overwrite a file inside this project's folder.",
     "schema": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"], "additionalProperties": False}},
    {"name": "edit_file", "description": "Replace an exact string in a file of this project. old must match exactly once unless replace_all is true.",
     "schema": {"type": "object", "properties": {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}, "replace_all": {"type": "boolean"}}, "required": ["path", "old", "new"], "additionalProperties": False}},
    {"name": "run_motto", "description": "Run a Motto Studio command for this project: python -m motto_studio <command> <this project> <args...>. No charges. Allowed commands are listed in the system prompt.",
     "schema": {"type": "object", "properties": {"command": {"type": "string"}, "args": {"type": "array", "items": {"type": "string"}}}, "required": ["command"], "additionalProperties": False}},
    {"name": "read_skill", "description": "Read a writing/production guide (skill) by name. Call with name='' to list the available skills.",
     "schema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"], "additionalProperties": False}},
]


class ToolError(Exception):
    pass


class Image(str):
    """read_file で開いた画像（文としては説明の 1 行。path を providers が画像にして渡す）"""
    def __new__(cls, path, text):
        o = super().__new__(cls, text)
        o.path = path
        return o


class Workspace:
    """1 つの作品のフォルダに閉じた道具の実行"""
    def __init__(self, slug, allow_skills=True):
        self.slug = slug
        self.root = (P.PROJECTS_DIR / slug).resolve()
        self.allow_skills = allow_skills
        self.attached = set()                                           # 依頼に付けて渡した画像（もう見えているので読み直させない）

    def _path(self, rel, write=False):
        rel = str(rel or "").strip()
        if rel.startswith("@skills/") or rel.startswith("@templates/"):
            if write:
                raise ToolError("共有の手引きは読むだけです")
            if rel.startswith("@skills/") and not self.allow_skills:
                raise ToolError("この作品では手引き（スキル）は使いません")
            base = SKILLS_DIR if rel.startswith("@skills/") else TEMPLATES_DIR
            rel = rel.split("/", 1)[1]
        else:
            base = self.root
            prefix = f"projects/{self.slug}/"
            for pre in (prefix, f"./{prefix}", str(self.root) + "/"):
                if rel.startswith(pre):
                    rel = rel[len(pre):]
        base = base.resolve()
        p = (base / rel).resolve()
        if p != base and base not in p.parents:
            raise ToolError("この作品のフォルダの外は使えません")
        return p

    def display(self, p):
        try:
            return f"projects/{self.slug}/" + str(p.relative_to(self.root))
        except ValueError:
            return str(p.relative_to(P.ROOT)) if P.ROOT in p.parents else p.name

    # --- 道具 ---
    def read_file(self, path, offset=None, limit=None):
        p = self._path(path)
        if not p.is_file():
            raise ToolError(f"ファイルがありません: {path}")
        if p.suffix.lower() in IMG_TYPES:                                # 画像（コマ並べ・顔の拡大・参照画像）：中身は画像として渡す
            if str(p) in self.attached:                                 # 付けた画像を何度も読み直すと、そのたびに全部を送り直すことになる
                return f"この画像（{self.display(p)}）は依頼に付けてあり、もう見えています。読み直さずに判定してください"
            if p.stat().st_size > MAX_IMAGE_BYTES:
                raise ToolError(f"画像が大きすぎます（{p.stat().st_size // 1024} KB）")
            return Image(p, f"画像を開きました: {self.display(p)}")
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(offset or 1))
        end = len(lines) if not limit else min(len(lines), start - 1 + int(limit))
        return "\n".join(f"{i}\t{lines[i - 1]}" for i in range(start, end + 1)) or "（空のファイル）"

    def list_files(self, path=""):
        p = self._path(path or ".")
        if not p.is_dir():
            raise ToolError(f"フォルダがありません: {path}")
        out = []
        for f in sorted(p.rglob("*")):
            if f.is_file() and not any(part.startswith(".") for part in f.relative_to(p).parts):
                out.append(f"{f.relative_to(self.root)}  ({f.stat().st_size} B)")
            if len(out) >= 500:
                out.append("…（500 件で打ち切り）")
                break
        return "\n".join(out) or "（ファイルなし）"

    def grep(self, pattern, path=""):
        try:
            rx = re.compile(pattern)
        except re.error as e:
            raise ToolError(f"正規表現が正しくありません: {e}")
        p = self._path(path or ".")
        files = [p] if p.is_file() else [f for f in sorted(p.rglob("*")) if f.is_file() and f.suffix in (".json", ".md", ".txt", ".jsonl", ".vtt", ".srt")]
        out = []
        for f in files:
            for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if rx.search(line):
                    out.append(f"{f.relative_to(self.root)}:{i}: {line[:300]}")
                    if len(out) >= 200:
                        return "\n".join(out + ["…（200 件で打ち切り）"])
        return "\n".join(out) or "（見つかりません）"

    def write_file(self, path, content):
        p = self._path(path, write=True)
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.name == "project.json":
            json.loads(content)                                        # 壊れた JSON で作品を上書きしない
        p.write_text(content, encoding="utf-8")
        return f"書き込みました（{len(content)} 字）"

    def edit_file(self, path, old, new, replace_all=False):
        p = self._path(path, write=True)
        if not p.is_file():
            raise ToolError(f"ファイルがありません: {path}")
        s = p.read_text(encoding="utf-8")
        n = s.count(old)
        if n == 0:
            raise ToolError("old の文が見つかりません（空白や改行も含めて同じにしてください）")
        if n > 1 and not replace_all:
            raise ToolError(f"old の文が {n} か所あります。前後を含めて 1 か所に絞るか replace_all を true にしてください")
        s2 = s.replace(old, new) if replace_all else s.replace(old, new, 1)
        if p.name == "project.json":
            try:
                json.loads(s2)
            except json.JSONDecodeError as e:
                raise ToolError(f"書き換えると project.json が壊れます: {e}")
        p.write_text(s2, encoding="utf-8")
        return f"書き換えました（{n if replace_all else 1} か所）"

    def run_motto(self, command, args=None):
        from .. import assist as A
        if command not in A.ALLOWED_CMDS:
            raise ToolError(f"そのコマンドは使えません: {command}")
        args = [str(a) for a in (args or [])]
        if any(a.startswith("/") or ".." in a for a in args):
            raise ToolError("引数に絶対パスや .. は使えません")
        cmd = [sys.executable, "-m", "motto_studio", command, self.slug, *args]
        r = subprocess.run(cmd, cwd=str(P.ROOT), capture_output=True, text=True, timeout=900, env=A._env(), stdin=subprocess.DEVNULL)
        out = (r.stdout or "") + (("\n[stderr]\n" + r.stderr) if r.stderr.strip() else "")
        return (f"（終了コード {r.returncode}）\n" if r.returncode else "") + (out.strip() or "（出力なし）")

    def read_skill(self, name):
        if not self.allow_skills:
            raise ToolError("この作品では手引き（スキル）は使いません")
        name = (name or "").strip()
        if not name:
            return "\n".join(sorted(d.name for d in SKILLS_DIR.iterdir() if (d / "SKILL.md").is_file()))
        if not re.match(r"^[a-z0-9-]+$", name):
            raise ToolError("スキルの名前が正しくありません")
        f = SKILLS_DIR / name / "SKILL.md"
        if not f.is_file():
            raise ToolError(f"スキルがありません: {name}")
        return f.read_text(encoding="utf-8")

    def call(self, name, inp):
        fn = {"read_file": self.read_file, "list_files": self.list_files, "grep": self.grep, "write_file": self.write_file,
              "edit_file": self.edit_file, "run_motto": self.run_motto, "read_skill": self.read_skill}.get(name)
        if fn is None:
            raise ToolError(f"知らない道具です: {name}")
        if not isinstance(inp, dict) or "_invalid_json" in inp:
            raise ToolError("道具の引数が JSON として読めません。もう一度送ってください")
        allowed = set(next(t for t in TOOLS if t["name"] == name)["schema"]["properties"])
        bad = set(inp) - allowed
        if bad:
            raise ToolError(f"知らない引数があります: {', '.join(sorted(bad))}")
        return fn(**inp)

    def line(self, name, inp):
        """画面の 1 行（assist.step_of がこの形を読んで「いまやっていること」を出す）"""
        if name in ("read_file", "read_skill"):
            p = inp.get("path") or ("@skills/" + str(inp.get("name") or ""))
            return f"読み込み: {p if str(p).startswith('@') else f'projects/{self.slug}/' + str(p)}"
        if name in ("write_file", "edit_file"):
            return f"書き込み: projects/{self.slug}/{inp.get('path')}"
        if name == "run_motto":
            return f"▶ 実行: python -m motto_studio {inp.get('command')} {self.slug} {' '.join(map(str, inp.get('args') or []))}".rstrip()
        return f"ツール: {name}"


def _session_file(slug):
    return P.PROJECTS_DIR / slug / "assist" / "api_session.json"


def _load_history(slug, provider, model):
    f = _session_file(slug)
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if d.get("provider") != provider or d.get("model") != model:     # 送り先・モデルが変わった：形が違うので新しく始める
        return []
    return d.get("history") or []


def _save_history(slug, provider, model, history):
    f = _session_file(slug)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f".api_session.{id(history)}.tmp")
    tmp.write_text(json.dumps({"provider": provider, "model": model, "history": _no_images(history)}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)


def reset(slug):
    _session_file(slug).unlink(missing_ok=True)


def _is_img(b):
    return isinstance(b, dict) and b.get("type") in ("image", "image_url")


def _no_images(x):
    """画像の中身を「[画像]」の文に置き換えた写し（保存と長さの計算用。画像は開いたその回だけ見せる）"""
    if isinstance(x, list):
        return [{"type": "text", "text": "[画像]"} if _is_img(b) else _no_images(b) for b in x]
    if isinstance(x, dict):
        return {k: _no_images(v) for k, v in x.items()}
    return x


def _is_user_text(e):
    """人の依頼（切れ目にしてよい user）：文字だけ、または文字＋添付の画像（道具の結果・道具で開いた画像の知らせは除く）"""
    if e.get("role") != "user":
        return False
    c = e.get("content")
    if isinstance(c, str):
        return True
    return (isinstance(c, list) and c and isinstance(c[0], dict) and c[0].get("type") == "text"
            and c[0].get("text") != IMG_NOTE and not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c))


def trim(history, limit=MAX_HISTORY_CHARS):
    """古いやりとりから落とす。切れ目は人の依頼（文字の user）の前だけ（道具の結果だけが残らないように）"""
    while len(json.dumps(_no_images(history), ensure_ascii=False)) > limit:
        cut = next((i for i in range(1, len(history)) if _is_user_text(history[i])), None)
        if cut is None:
            break
        history = history[cut:]
    return history


def _shrink_old(history):
    """前の依頼までの道具の結果を短くする（依頼の始めに 1 回だけ。会話の途中で書き換えるとキャッシュが効かなくなる）"""
    def cut(t):
        return t if not isinstance(t, str) or len(t) <= OLD_RESULT_CHARS else t[:OLD_RESULT_CHARS] + f"…（前の依頼の結果。{len(t) - OLD_RESULT_CHARS} 字を省略。要るなら読み直す）"
    out = []
    for e in history:
        if e.get("role") == "tool":                                     # OpenAI
            e = dict(e, content=cut(e.get("content")))
        elif e.get("role") == "user" and isinstance(e.get("content"), list):   # Anthropic
            e = dict(e, content=[dict(b, content=cut(b.get("content"))) if isinstance(b, dict) and b.get("type") == "tool_result" else b for b in e["content"]])
        out.append(e)
    return out


def _allowed_note(slug):
    from .. import assist as A
    return ("\n\n[道具の使い方（API 版）]\n"
            f"- ファイルの道具の path はこの作品のフォルダ（projects/{slug}/）からの相対パス。共有の手引きは @skills/…・@templates/… で読むだけ。\n"
            f"- run_motto で使えるコマンド: {', '.join(A.ALLOWED_CMDS)}（作品名は自動で付く。args にはその後ろだけを書く）。\n"
            "- 手引き（スキル）は read_skill。名前を空にすると一覧。\n"
            "- 返事の言語は依頼の先頭の [返事の言語] に従う（無ければ日本語）。\n"
            "- 道具は 1 回の返事でまとめて呼ぶ（順に実行される）。例：beat-get を前後のビートの分まで同時に／書く → beat-set → validate を同時に。1 回の往復ごとに指示書を全部送り直すので、往復を少なく。\n"
            "- 依頼に付けた画像（コマ並べ・顔の拡大）はもう見えている。read_file で開き直さない。\n"
            "- verdict を実行するとこの依頼は終わる（結果を見て返事を書く往復は無い）。prompt-fix・beat-set などの直しは verdict より前か、verdict と同じ返事の中で verdict より前に呼ぶ。")
PRE_RE = re.compile(r"python -m motto_studio beat-get (\S+) --cut (\d+)")


def _preload(slug, prompt, ws):
    """依頼の文が「beat-get … --cut N で読み」と指示していれば、先に実行して結果を付ける（往復を 1 回減らす）"""
    m = PRE_RE.search(prompt or "")
    if not m or m.group(1) != slug:
        return prompt
    try:
        out = ws.run_motto("beat-get", ["--cut", m.group(2)])
    except Exception:
        return prompt
    return prompt + f"\n\n## python -m motto_studio beat-get {slug} --cut {m.group(2)} の結果（実行済み。もう一度実行しなくてよい）\n\n" + out


def _verdict_done(calls, results):
    """この往復で verdict がうまく実行されたか（そこで依頼を終える）"""
    for c, r in zip(calls, results):
        if c["name"] == "run_motto" and (c["input"] or {}).get("command") == "verdict" and not r["error"] and not r["content"].startswith("（終了コード"):
            return True
    return False


def run_turn(run, prompt, task, route, system):
    """1 回の依頼を API の送り先で処理する（assist._worker から呼ぶ）。run.emit で画面に流し、使用量を記録する"""
    from .. import assist as A
    slug = run.slug
    impl = provider_impl(route["provider"])(route)
    ws = Workspace(slug, allow_skills=not A._unattended(slug))
    fresh = bool(getattr(run, "fresh", False))
    history = list(getattr(run, "api_history", None) or []) if fresh else _shrink_old(_load_history(slug, impl.name, impl.model))
    mat = A._review_inputs(slug, prompt) if fresh and not history else None   # 版の確認：check-video の結果と画像を先に付ける
    if mat:
        ws.attached = {str(Path(f).resolve()) for f in mat[1]}
    history.append(impl.user_entry(mat[0], mat[1]) if mat else impl.user_entry(_preload(slug, prompt, ws)))
    system = (system or "") + _allowed_note(slug)
    tot_in = tot_out = 0
    tot_usd = 0.0
    steps = 0
    try:
        for _ in range(MAX_STEPS):
            steps += 1
            if run._stop.is_set():
                run.emit("system", "停止しました")
                return
            history = trim(history)
            st = impl.step(system, history, TOOLS)
            tot_in, tot_out, tot_usd = tot_in + st.input_tokens, tot_out + st.output_tokens, tot_usd + st.usd
            history.append(st.assistant_entry)
            if st.text.strip():
                run.emit("assistant", st.text.strip())
            if st.done or not st.calls:
                if st.stop == "max_tokens":
                    run.emit("system", "返事が長すぎて途中で切れました。「続けて」と送ると続きから書きます")
                return
            results = []
            for c in st.calls:
                run.emit("tool", ws.line(c["name"], c["input"]))
                try:
                    res = ws.call(c["name"], c["input"])
                    out, err = str(res), False
                    imgs = [res.path] if isinstance(res, Image) else []
                    if c["name"] in ("write_file", "edit_file"):
                        who = (run.requester or {}).get("name") if run.requester else None
                        P.log_activity(slug, "アシストが書き換えた", f"projects/{slug}/{c['input'].get('path')}" + (f"（依頼: {who}）" if who else ""), user=run.requester, source="アシスト")
                except ToolError as e:
                    out, err = f"エラー: {e}", True
                    imgs = []
                except subprocess.TimeoutExpired:
                    out, err = "エラー: コマンドが時間内に終わりませんでした", True
                    imgs = []
                except Exception as e:                                  # 想定外も結果として返す（会話を止めない）
                    out, err = f"エラー: {type(e).__name__}: {e}", True
                    imgs = []
                if len(out) > MAX_RESULT_CHARS:
                    out = out[:MAX_RESULT_CHARS] + f"\n…（{len(out) - MAX_RESULT_CHARS} 字を省略。offset と limit で続きを読んでください）"
                results.append({"id": c["id"], "content": out, "error": err, "images": imgs})
            history.extend(impl.results_entries(results))
            if _verdict_done(st.calls, results):                        # 判定を出したら終わり（結果を見て「済み」と書くだけの往復を省く）
                history.append({"role": "assistant", "content": "済み"})
                return
        run.emit("system", f"作業が長く、一区切り（道具の使用 {MAX_STEPS} 回）で止まりました。「続けて」と送ると続きから再開します")
    finally:
        if fresh:
            run.api_history = history
        else:
            _save_history(slug, impl.name, impl.model, history)
        if tot_in or tot_out:
            from ..llm import Result
            _record(task, Result("", impl.name, impl.model, tot_in, tot_out, round(tot_usd, 6)), slug, meta={"steps": steps})
