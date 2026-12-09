"""データ層（SQLite。標準ライブラリの sqlite3 だけ）。
ユーザー・セッション・チーム・設定（config）・使用量の台帳など「作品の外」の共有データをここに置く。作品の中身は今までどおり projects/<slug>/project.json。

- 置き場所：MOTTO_DB があればそのファイル、無ければ MOTTO_AUTH_DIR（無ければリポジトリのルート）の motto_studio.db
- スキーマは MIGRATIONS の順に 1 つずつ当てる（PRAGMA user_version が今の版）。版を足すときは末尾に追加するだけ（既存の版は書き換えない）
- 接続はスレッドごと（ThreadingHTTPServer・ジョブのスレッド・子プロセスから同時に使う）。WAL ＋ busy_timeout で書き込みの競合を待つ
"""
import json
import os
import pathlib
import sqlite3
import threading
import time

from . import project as P


def _default_dir():
    d = os.environ.get("MOTTO_AUTH_DIR")
    return pathlib.Path(d).expanduser() if d else P.ROOT


def path():
    p = os.environ.get("MOTTO_DB")
    return pathlib.Path(p).expanduser() if p else _default_dir() / "motto_studio.db"


MIGRATIONS = [
    # 1：ユーザー・セッション・チーム・設定・使用量の台帳
    """
    CREATE TABLE users (
        id          TEXT PRIMARY KEY,
        name        TEXT NOT NULL,
        pw          TEXT NOT NULL,
        admin       INTEGER NOT NULL DEFAULT 0,
        created_at  TEXT,
        extra       TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE sessions (
        sid      TEXT PRIMARY KEY,
        user     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created  REAL NOT NULL,
        last     REAL NOT NULL,
        ua       TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX sessions_user ON sessions(user);
    CREATE TABLE teams (
        id          TEXT PRIMARY KEY,
        name        TEXT NOT NULL,
        created_by  TEXT,
        created_at  TEXT
    );
    CREATE TABLE team_members (
        team  TEXT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
        user  TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        pos   INTEGER NOT NULL,
        PRIMARY KEY (team, user)
    );
    CREATE TABLE settings (
        scope       TEXT NOT NULL,
        key         TEXT NOT NULL,
        value       TEXT NOT NULL,
        updated_at  TEXT,
        updated_by  TEXT,
        PRIMARY KEY (scope, key)
    );
    CREATE TABLE usage (
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        at        TEXT NOT NULL,
        user      TEXT,
        project   TEXT,
        task      TEXT NOT NULL,
        provider  TEXT,
        model     TEXT,
        input_tokens   INTEGER NOT NULL DEFAULT 0,
        output_tokens  INTEGER NOT NULL DEFAULT 0,
        usd       REAL NOT NULL DEFAULT 0,
        meta      TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX usage_user_at ON usage(user, at);
    CREATE INDEX usage_project ON usage(project);
    CREATE TABLE meta (
        key    TEXT PRIMARY KEY,
        value  TEXT NOT NULL
    );
    """,
    # 2：ユーザーの停止・言語・メール、上限、招待コード、使用量の mode
    """
    ALTER TABLE users ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE users ADD COLUMN email TEXT;
    ALTER TABLE users ADD COLUMN lang TEXT;
    ALTER TABLE usage ADD COLUMN mode TEXT NOT NULL DEFAULT 'real';
    CREATE INDEX usage_mode_at ON usage(mode, at);
    CREATE TABLE quotas (
        user        TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        usd_month   REAL,
        gen_month   INTEGER,
        updated_at  TEXT,
        updated_by  TEXT
    );
    CREATE TABLE invites (
        code        TEXT PRIMARY KEY,
        created_by  TEXT,
        created_at  TEXT,
        expires_at  TEXT,
        max_uses    INTEGER NOT NULL DEFAULT 1,
        uses        INTEGER NOT NULL DEFAULT 0,
        note        TEXT NOT NULL DEFAULT '',
        team        TEXT
    );
    """,
    # 3：AI の送り先のアカウント（API キーは暗号化して保存）
    """
    CREATE TABLE ai_accounts (
        id          TEXT PRIMARY KEY,
        provider    TEXT NOT NULL,
        name        TEXT NOT NULL,
        secret      TEXT,
        base_url    TEXT,
        enabled     INTEGER NOT NULL DEFAULT 1,
        note        TEXT NOT NULL DEFAULT '',
        created_at  TEXT,
        created_by  TEXT
    );
    """,
    # 4：API トークン（外部のツール・MCP から使う。トークンそのものは保存せず SHA-256 だけ）
    """
    CREATE TABLE api_tokens (
        id          TEXT PRIMARY KEY,
        user        TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        name        TEXT NOT NULL,
        hash        TEXT NOT NULL UNIQUE,
        prefix      TEXT NOT NULL,
        scopes      TEXT NOT NULL,
        created_at  TEXT,
        expires_at  TEXT,
        last_used_at TEXT,
        revoked     INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX api_tokens_user ON api_tokens(user);
    """,
    # 5：費用の集計の固定費（月額のサービス・自前の機材・サブスクリプションなど）
    """
    CREATE TABLE cost_items (
        id          TEXT PRIMARY KEY,
        name        TEXT NOT NULL,
        kind        TEXT NOT NULL,
        resource    TEXT NOT NULL,
        amount      REAL NOT NULL,
        currency    TEXT NOT NULL DEFAULT 'USD',
        start_month TEXT NOT NULL,
        end_month   TEXT,
        note        TEXT NOT NULL DEFAULT '',
        created_at  TEXT,
        created_by  TEXT
    );
    """,
    # 6（組織）：ユーザーの所属の組織、使用量の「払う人」（＝作品の持ち主）と組織。共有しても持ち主と費用の付け先は変わらない
    """
    ALTER TABLE users ADD COLUMN org TEXT;
    ALTER TABLE usage ADD COLUMN payer TEXT;
    ALTER TABLE usage ADD COLUMN org TEXT;
    UPDATE usage SET payer = user WHERE payer IS NULL;
    CREATE INDEX usage_payer_at ON usage(payer, at);
    """,
    # 7（制作リストと工場）：物語・ユーザーごとの工場の設定・工場の記録
    """
    CREATE TABLE stories (
        id TEXT PRIMARY KEY, owner TEXT, org TEXT, title TEXT NOT NULL, author TEXT, text TEXT NOT NULL, chars INTEGER,
        genres TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'new', slug TEXT, score REAL,
        created_at TEXT, updated_at TEXT
    );
    CREATE INDEX stories_status ON stories(status, created_at);
    CREATE TABLE factory (
        user TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0, daily_cap INTEGER NOT NULL DEFAULT 3, episodes INTEGER NOT NULL DEFAULT 1,
        target_seconds INTEGER NOT NULL DEFAULT 120, min_score INTEGER NOT NULL DEFAULT 80, max_rounds INTEGER NOT NULL DEFAULT 3,
        publish INTEGER NOT NULL DEFAULT 1, updated_at TEXT
    );
    CREATE TABLE factory_runs (
        id TEXT PRIMARY KEY, user TEXT NOT NULL, story TEXT NOT NULL, slug TEXT, state TEXT NOT NULL, rounds INTEGER NOT NULL DEFAULT 0,
        score REAL, detail TEXT NOT NULL DEFAULT '{}', log TEXT NOT NULL DEFAULT '[]', reason TEXT, started_at TEXT, updated_at TEXT, published_at TEXT
    );
    CREATE INDEX factory_runs_user ON factory_runs(user, started_at);
    """,
    # 8（使っていない版。版の番号をそろえるため空のまま残す）
    "",
    # 9：セッションごとの有効期限
    """
    ALTER TABLE sessions ADD COLUMN ttl REAL;
    """,
    # 10（物語の収集と改編の簡易審査）：どこから取ったか（aozora:<作品ID>。同じ作品を 2 度取らない）、改編に向くかの点（はいの数）と一言
    """
    ALTER TABLE stories ADD COLUMN source TEXT;
    ALTER TABLE stories ADD COLUMN fit INTEGER;
    ALTER TABLE stories ADD COLUMN fit_note TEXT;
    CREATE INDEX stories_source ON stories(source);
    """,
    # 11（候補と制作リスト）：あらすじ（日本語・中国語。選ぶ人が読む）、止まった理由の種類（returned＝審査で戻した／withdrawn＝人が下げた）
    """
    ALTER TABLE stories ADD COLUMN intro_ja TEXT;
    ALTER TABLE stories ADD COLUMN intro_zh TEXT;
    """,
    # 12（推す・見送るの理由を残す）：簡易審査の問いごとの答えと理由・総評（JSON）、人が「使わない」にした理由
    """
    ALTER TABLE stories ADD COLUMN triage TEXT;
    ALTER TABLE stories ADD COLUMN skip_reason TEXT;
    """,
    # 13（試しに先の数話だけ。反応を見てから続きを作る）：工場の 1 本ごとに先に作る話の数（0＝全部）
    """
    ALTER TABLE factory ADD COLUMN trial_eps INTEGER NOT NULL DEFAULT 0;
    """,
    # 14（物語ごとに動画の生成先を決める）：NULL＝自動（旧版の値は今は使わない。版の番号を保つため残す）
    """
    ALTER TABLE stories ADD COLUMN studio TEXT;
    """,
    # 15（物語ごとに画面の向きを決める。登録のときに選べる）：NULL・9:16＝縦、16:9＝横
    """
    ALTER TABLE stories ADD COLUMN aspect TEXT;
    """,
    # 16（物語ごとに原作の改編の幅を決める）：NULL・core＝核抽出（大綱で主な線を残し、人物を合わせ、見せ場を並べる）、faithful＝原作どおり
    """
    ALTER TABLE stories ADD COLUMN adapt TEXT;
    """,
]

_local = threading.local()
_init_lock = threading.Lock()
_ready = set()                       # スキーマを当て終えた DB のパス（プロセス内）


def _connect(p):
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=30, isolation_level=None)   # 自動コミット。まとめて書くときは tx() を使う
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    return con


def _migrate(con):
    ver = con.execute("PRAGMA user_version").fetchone()[0]
    for i, sql in enumerate(MIGRATIONS[ver:], start=ver + 1):
        con.execute("BEGIN IMMEDIATE")
        try:
            if con.execute("PRAGMA user_version").fetchone()[0] >= i:   # 別のプロセスが先に当てた
                con.execute("ROLLBACK")
                continue
            for stmt in [s.strip() for s in sql.split(";") if s.strip()]:
                con.execute(stmt)
            con.execute(f"PRAGMA user_version={i}")
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise


def conn():
    """このスレッドの接続（初回にスキーマを当て、古い JSON があれば取り込む）"""
    p = path()
    c = getattr(_local, "con", None)
    if c is not None and getattr(_local, "path", None) == p:
        return c
    c = _connect(p)
    key = str(p)
    if key not in _ready:
        with _init_lock:
            if key not in _ready:
                _migrate(c)
                _ready.add(key)
                _import_legacy_json(c, p.parent)
                try:
                    os.chmod(p, 0o600)
                except OSError:
                    pass
    _local.con, _local.path = c, p
    return c


def reset_for_tests():
    """試験用：このスレッドの接続を閉じ、スキーマ済みの印を消す（MOTTO_DB を差し替えた後に呼ぶ）"""
    c = getattr(_local, "con", None)
    if c is not None:
        c.close()
    _local.con = _local.path = None
    _ready.clear()


class tx:
    """まとめて書く（with tx() as c: …）。途中で失敗したら全部取り消す"""
    def __enter__(self):
        self.c = conn()
        self.c.execute("BEGIN IMMEDIATE")
        return self.c

    def __exit__(self, et, ev, tb):
        self.c.execute("ROLLBACK" if et else "COMMIT")
        return False


def q(sql, args=()):
    return conn().execute(sql, args).fetchall()


def q1(sql, args=()):
    return conn().execute(sql, args).fetchone()


def ex(sql, args=()):
    return conn().execute(sql, args)


# --- meta ---------------------------------------------------------------

def meta_get(key, default=None):
    r = q1("SELECT value FROM meta WHERE key=?", (key,))
    return json.loads(r["value"]) if r else default


def meta_set(key, value, c=None):
    (c or conn()).execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (key, json.dumps(value, ensure_ascii=False)))


# --- 旧形式（users.json・sessions.json・teams.json）の取り込み -----------------

def _read_json(f, default):
    try:
        with open(f, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _import_legacy_json(c, d):
    """初回だけ、同じフォルダにある旧版の JSON を DB に写す（元のファイルは消さない・書き換えない）。
    ユーザーがすでに DB にいれば何もしない（2 回目以降・別に作った DB を上書きしない）"""
    if c.execute("SELECT value FROM meta WHERE key='legacy_imported'").fetchone():
        return
    users = _read_json(d / "users.json", {}).get("users") or []
    sessions = _read_json(d / "sessions.json", {}) or {}
    teams = _read_json(d / "teams.json", {}).get("teams") or []
    c.execute("BEGIN IMMEDIATE")
    try:
        if c.execute("SELECT value FROM meta WHERE key='legacy_imported'").fetchone():
            c.execute("ROLLBACK")
            return
        n_users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        stats = {"users": 0, "sessions": 0, "teams": 0}
        if n_users == 0:
            ids = set()
            for u in users:
                if not u.get("id") or not u.get("pw"):
                    continue
                extra = {k: v for k, v in u.items() if k not in ("id", "name", "pw", "admin", "created_at")}
                c.execute("INSERT INTO users(id,name,pw,admin,created_at,extra) VALUES(?,?,?,?,?,?)",
                          (u["id"], u.get("name") or u["id"], u["pw"], 1 if u.get("admin") else 0, u.get("created_at"), json.dumps(extra, ensure_ascii=False)))
                ids.add(u["id"])
                stats["users"] += 1
            for sid, s in sessions.items():
                if isinstance(s, dict) and s.get("user") in ids:
                    c.execute("INSERT INTO sessions(sid,user,created,last,ua) VALUES(?,?,?,?,?)",
                              (sid, s["user"], float(s.get("created") or 0), float(s.get("last") or 0), s.get("ua") or ""))
                    stats["sessions"] += 1
            for t in teams:
                if not t.get("id"):
                    continue
                c.execute("INSERT INTO teams(id,name,created_by,created_at) VALUES(?,?,?,?)",
                          (t["id"], t.get("name") or t["id"], t.get("created_by"), t.get("created_at")))
                for i, m in enumerate([m for m in t.get("members", []) if m in ids]):
                    c.execute("INSERT OR IGNORE INTO team_members(team,user,pos) VALUES(?,?,?)", (t["id"], m, i))
                stats["teams"] += 1
        c.execute("INSERT INTO meta(key,value) VALUES('legacy_imported',?)",
                  (json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), **stats}),))
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise
    if any(stats.values()):
        print(f"[db] 旧形式の JSON を取り込みました: ユーザー {stats['users']}・セッション {stats['sessions']}・チーム {stats['teams']}（{d}）", flush=True)
