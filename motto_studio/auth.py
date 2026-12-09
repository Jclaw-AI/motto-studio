"""ユーザー管理とログイン（ブラウザからアクセスし、ログインして使う）。
標準ライブラリのみ。ユーザー・セッション・組織は SQLite（motto_studio/db.py）に置く（パスワードは PBKDF2 のハッシュ）。
旧版の users.json・sessions.json・teams.json は初回に DB へ取り込む（元のファイルは触らない）。
ユーザーが 1 人もいなければ「認証なし（従来どおり自分の PC だけ）」で動く。"""
import re
import hashlib
import json
import os
import pathlib
import secrets
import threading
import time

from . import db as DB
from . import project as P

AUTH_DIR = pathlib.Path(os.environ["MOTTO_AUTH_DIR"]).expanduser() if os.environ.get("MOTTO_AUTH_DIR") else P.ROOT   # 試験用に置き場所を変えられる
COOKIE = "motto_sid"
SESSION_DAYS = 30                      # 最後に使ってからこの日数で失効
PBKDF2_ITER = 200_000
_lock = threading.RLock()
_local = threading.local()             # 今のリクエスト／ジョブのユーザー（費用の記録用）


# --- ユーザー ---------------------------------------------------------

def _user_row(r):
    """DB の行 → 旧版と同じ形の dict（id・name・pw・admin・created_at と、extra に入れた残りの項目）"""
    if r is None:
        return None
    u = json.loads(r["extra"] or "{}")
    u.update({"id": r["id"], "name": r["name"], "pw": r["pw"], "admin": bool(r["admin"]), "created_at": r["created_at"],
              "disabled": bool(r["disabled"]), "email": r["email"], "lang": r["lang"], "org": r["org"] if "org" in r.keys() else None})
    return u


def _all_users():
    return [_user_row(r) for r in DB.q("SELECT * FROM users ORDER BY rowid")]


def enabled():
    """認証が有効か（ユーザーが 1 人以上登録されている）"""
    try:
        return DB.q1("SELECT 1 FROM users LIMIT 1") is not None
    except Exception:
        return False


def hash_password(pw, salt=None, iters=PBKDF2_ITER):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt.encode("utf-8"), iters).hex()
    return f"pbkdf2${iters}${salt}${h}"


def _check_password(pw, stored):
    try:
        _, iters, salt, h = stored.split("$")
        return secrets.compare_digest(hash_password(pw, salt, int(iters)), stored)
    except Exception:
        return False


def get_user(uid):
    return _user_row(DB.q1("SELECT * FROM users WHERE id=?", (uid,))) if uid else None


def public(u):
    """画面に返す形（ハッシュを含めない）"""
    if not u:
        return None
    return {"id": u["id"], "name": u.get("name") or u["id"], "admin": bool(u.get("admin")), "created_at": u.get("created_at"),
            "disabled": bool(u.get("disabled")), "email": u.get("email"), "lang": u.get("lang"), "org": u.get("org")}


LANGS = ("ja", "zh", "en")
EMAIL_MAX = 200


def list_users():
    return [public(u) for u in _all_users()]


def _norm_uid(uid):
    uid = (uid or "").strip().lower()
    if not uid or not P.ID_RE.match(uid) or not 2 <= len(uid) <= 32:
        raise ValueError("ユーザー名は英字・数字・_ で 2〜32 文字、先頭は英字にしてください")
    return uid


def _gen_uid(email=None, name=None):
    """ユーザー ID を自動で決める（ID は入力させず自動で決める）：メールの @ の前 → 無ければ u＋乱数。重なったら数字を足す"""
    import secrets
    base = re.sub(r"[^a-z0-9_]+", "_", str(email or "").split("@")[0].strip().lower()).strip("_")[:20]
    if base and not base[0].isalpha():
        base = "u_" + base
    if not base or not P.ID_RE.match(base):
        base = "u" + secrets.token_hex(3)
    uid, n = base, 1
    while DB.q1("SELECT 1 FROM users WHERE id=?", (uid,)):
        n += 1
        uid = f"{base[:28]}{n}"
    return uid


def _email_free(email, but=None):
    """メールアドレスはログインにも使うので、ほかの人と同じものは受け付けない"""
    if email and DB.q1("SELECT 1 FROM users WHERE lower(email)=? AND id<>?", (email.lower(), but or "")):
        raise ValueError("このメールアドレスはもう使われています")


def resolve_user(ident):
    """ユーザー ID かメールアドレスから、その人の id（いなければ None）"""
    ident = (ident or "").strip()
    if "@" in ident:
        r = DB.q1("SELECT id FROM users WHERE lower(email)=?", (ident.lower(),))
        return r["id"] if r else None
    ident = ident.lower()
    return ident if ident and get_user(ident) else None


def _check_new_password(pw):
    if len(pw or "") < 8:
        raise ValueError("パスワードは 8 文字以上にしてください")
    if len(pw) > 256:
        raise ValueError("パスワードが長すぎます")


def _norm_email(email):
    email = (email or "").strip()
    if email and (len(email) > EMAIL_MAX or "@" not in email or any(ch.isspace() for ch in email)):
        raise ValueError("メールアドレスの形が正しくありません")
    return email or None


def _insert_user(c, uid, name, pw, admin=False, email=None):
    if c.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
        raise ValueError(f"ユーザー名「{uid}」はもう使われています")
    c.execute("INSERT INTO users(id,name,pw,admin,created_at,email) VALUES(?,?,?,?,?,?)",
              (uid, ((name or "").strip() or uid)[:60], hash_password(pw), 1 if admin else 0, P.now_iso(), email))


def _after_add(uid):
    """「全員」組織への自動参加（設定 workspace.join_default_team が on のときだけ。旧版は常に入れていた）"""
    from . import config as C
    if C.get("workspace.join_default_team") and get_team(DEFAULT_TEAM):
        set_member(DEFAULT_TEAM, uid, True)


def add_user(uid, name, pw, admin=False, email=None):
    """uid が空なら自動で決める（メールの @ の前。無ければ乱数）"""
    _check_new_password(pw)
    email = _norm_email(email)
    _email_free(email)
    uid = _norm_uid(uid) if (uid or "").strip() else _gen_uid(email, name)
    with DB.tx() as c:
        _insert_user(c, uid, name, pw, admin, email)
    _after_add(uid)
    return public(get_user(uid))


def update_profile(uid, name=None, email=None, lang=None):
    """本人・管理者が名前・メール・言語を変える（None の項目は変えない。email="" で消す）"""
    u = get_user(uid)
    if u is None:
        raise KeyError(f"ユーザー '{uid}' がいません")
    name = u["name"] if name is None else ((name or "").strip()[:60] or uid)
    email = u.get("email") if email is None else _norm_email(email)
    _email_free(email if isinstance(email, str) and '@' in email else None, but=uid)
    if lang is not None and lang not in LANGS + ("",):
        raise ValueError("言語は ja・zh・en のどれかです")
    lang = u.get("lang") if lang is None else (lang or None)
    DB.ex("UPDATE users SET name=?, email=?, lang=? WHERE id=?", (name, email, lang, uid))
    return public(get_user(uid))


def change_own_password(uid, old, new):
    """本人がパスワードを変える（今のパスワードが要る）。ほかの端末のセッションは切れる"""
    u = get_user(uid)
    if u is None or not _check_password(old or "", u.get("pw", "")):
        raise PermissionError("今のパスワードが違います")
    set_password(uid, new)


def set_disabled(uid, disabled):
    """管理者がユーザーを止める／戻す。止めるとセッションは切れ、ログインできない。最後の（止まっていない）管理者は止められない"""
    with DB.tx() as c:
        if c.execute("UPDATE users SET disabled=? WHERE id=?", (1 if disabled else 0, uid)).rowcount == 0:
            raise KeyError(f"ユーザー '{uid}' がいません")
        if not c.execute("SELECT 1 FROM users WHERE admin=1 AND disabled=0 LIMIT 1").fetchone():
            raise ValueError("使える管理者が 0 人になる変更はできません")
    if disabled:
        _drop_sessions(uid)
    return public(get_user(uid))


# --- 新規登録と招待 --------------------------------------------

def signup_mode():
    from . import config as C
    return C.get("auth.signup")


def signup(uid, name, pw, invite=None, email=None):
    """自分で登録する。設定 auth.signup：off＝不可／invite＝招待コードが要る／open＝誰でも（コードがあればその組織に入る）"""
    mode = signup_mode()
    if mode == "off":
        raise PermissionError("今は新規登録を受け付けていません")
    _check_new_password(pw)
    email = _norm_email(email)
    _email_free(email)
    if not (uid or "").strip():
        raise ValueError("ユーザー名を入れてください")
    uid = _norm_uid(uid) if (uid or "").strip() else _gen_uid(email, name)
    code = (invite or "").strip()
    if mode == "invite" and not code:
        raise PermissionError("招待コードが要ります")
    team = None
    with DB.tx() as c:
        if code:
            r = c.execute("SELECT * FROM invites WHERE code=?", (code,)).fetchone()
            if r is None or r["uses"] >= r["max_uses"] or (r["expires_at"] and r["expires_at"] < P.now_iso()):
                raise PermissionError("招待コードが無効か、期限切れです")
            c.execute("UPDATE invites SET uses=uses+1 WHERE code=?", (code,))
            team = r["team"]
        _insert_user(c, uid, name, pw, False, email)
    _after_add(uid)
    if team and get_team(team):
        set_member(team, uid, True)
    return public(get_user(uid))


def create_invite(created_by, max_uses=1, days=14, note="", team=None):
    max_uses = int(1 if max_uses is None else max_uses)
    if not 1 <= max_uses <= 1000:
        raise ValueError("使える回数は 1〜1000 にしてください")
    days = int(days or 0)
    if days < 0 or days > 365:
        raise ValueError("期限は 0〜365 日にしてください（0＝期限なし）")
    if team and not get_team(team):
        raise KeyError(f"組織 '{team}' がありません")
    code = secrets.token_urlsafe(9)
    exp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + days * 86400)) if days else None
    DB.ex("INSERT INTO invites(code,created_by,created_at,expires_at,max_uses,uses,note,team) VALUES(?,?,?,?,?,0,?,?)",
          (code, created_by, P.now_iso(), exp, max_uses, (note or "")[:200], team or None))
    return dict(DB.q1("SELECT * FROM invites WHERE code=?", (code,)))


def list_invites():
    return [dict(r) for r in DB.q("SELECT * FROM invites ORDER BY created_at DESC")]


def delete_invite(code):
    if DB.ex("DELETE FROM invites WHERE code=?", (code,)).rowcount == 0:
        raise KeyError("その招待コードはありません")


def set_password(uid, pw):
    if len(pw or "") < 8:
        raise ValueError("パスワードは 8 文字以上にしてください")
    if DB.ex("UPDATE users SET pw=? WHERE id=?", (hash_password(pw), uid)).rowcount == 0:
        raise KeyError(f"ユーザー '{uid}' がいません")
    _drop_sessions(uid)


def set_admin(uid, admin):
    with DB.tx() as c:
        if c.execute("UPDATE users SET admin=? WHERE id=?", (1 if admin else 0, uid)).rowcount == 0:
            raise KeyError(f"ユーザー '{uid}' がいません")
        if not c.execute("SELECT 1 FROM users WHERE admin=1 AND disabled=0 LIMIT 1").fetchone():
            raise ValueError("管理者が 0 人になる変更はできません")


def delete_user(uid):
    with DB.tx() as c:                                                  # セッション・組織のメンバーは外部キーで一緒に消える
        if c.execute("DELETE FROM users WHERE id=?", (uid,)).rowcount == 0:
            raise KeyError(f"ユーザー '{uid}' がいません")
        rest = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if rest and not c.execute("SELECT 1 FROM users WHERE admin=1 AND disabled=0 LIMIT 1").fetchone():
            raise ValueError("最後の管理者は削除できません")


# --- セッション -------------------------------------------------------

def _drop_sessions(uid):
    DB.ex("DELETE FROM sessions WHERE user=?", (uid,))


LOCK_AFTER = 10                        # 同じ IP からこの回数だけ続けて失敗したら待たせる（総当たり攻撃への備え：20 回で 1 分だけだと 1 日に約 3 万回試せてしまう）
LOCK_STEPS = [60, 300, 1800]           # 待ち時間は 1 分 → 5 分 → 30 分（それ以降も 30 分）。成功すれば元に戻る
LOCK_SECONDS = LOCK_STEPS[0]
ACCOUNT_LOCK_AFTER = 30                # 1 つの ID に対して（IP を問わず）1 時間に 30 回失敗したら、その ID を 15 分止める（ばらばらの IP からの総当たり対策）
ACCOUNT_LOCK_SECONDS = 900
_fails = {}                            # {ip: [連続失敗の回数, 解除時刻, これまでに待たせた回数]}
_acct_fails = {}                       # {uid: [失敗の時刻…]}
_acct_lock = {}                        # {uid: 解除時刻}


def _record_failure(kind, who, ip, detail=""):
    """ログインの失敗と止めた記録：サーバーの出力（journalctl）と AUTH_DIR/login_failures.jsonl。止めたときは管理者に知らせる"""
    try:
        print(f"[ログイン失敗] {kind} id={who} ip={ip} {detail}", flush=True)
        with open(AUTH_DIR / "login_failures.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, "id": who, "ip": ip, "detail": detail}, ensure_ascii=False) + "\n")
    except Exception:
        pass
    if kind in ("ip_locked", "account_locked"):
        try:
            from . import notify as NT
            for u in _all_users():
                if u.get("admin"):
                    NT.push(u["id"], "security", "ログインの失敗が続いています",
                            (f"IP {ip} から失敗が続いたので {detail} 止めました" if kind == "ip_locked" else f"ID「{who}」への失敗が続いたので {detail} 止めました"))
        except Exception:
            pass


def _fail_state(ip):
    """IP の [連続失敗の回数, 解除時刻, これまでに待たせた回数]（古い形の 2 項目にも対応）"""
    v = list(_fails.get(ip) or [])
    return (v + [0, 0, 0])[:3]


def login(uid, pw, ip="", ua=""):
    """ID とパスワードを確かめてセッション id を返す。失敗が続くと、IP ごと（10 回で 1 分 → 5 分 → 30 分）と ID ごと（1 時間に 30 回で 15 分）に止める"""
    now = time.time()
    uid = (uid or "").strip().lower()
    if "@" in uid:                                                 # メールアドレスでもログインできる
        uid = resolve_user(uid) or uid
    with _lock:
        cnt, until, locks = _fail_state(ip)
        if now < until:
            raise PermissionError(f"失敗が続いたので {int(until - now) + 1} 秒待ってください")
        if now < _acct_lock.get(uid, 0):
            raise PermissionError("このアカウントは失敗が続いたので一時的に止めています。しばらくしてからお試しください")
    u = get_user(uid)
    if u is not None and u.get("disabled") and _check_password(pw or "", u.get("pw", "")):
        raise PermissionError("このアカウントは停止されています。管理者に問い合わせてください")
    if u is None or not _check_password(pw or "", u.get("pw", "")):
        locked_ip = locked_acct = None
        with _lock:
            cnt, until, locks = _fail_state(ip)
            cnt += 1
            if cnt >= LOCK_AFTER:
                wait = LOCK_STEPS[min(locks, len(LOCK_STEPS) - 1)]
                _fails[ip] = [0, now + wait, locks + 1]
                locked_ip = wait
            else:
                _fails[ip] = [cnt, 0, locks]
            if uid:
                lst = [t for t in _acct_fails.get(uid, []) if now - t < 3600] + [now]
                _acct_fails[uid] = lst
                if len(lst) >= ACCOUNT_LOCK_AFTER:
                    _acct_lock[uid] = now + ACCOUNT_LOCK_SECONDS
                    _acct_fails[uid] = []
                    locked_acct = ACCOUNT_LOCK_SECONDS
        _record_failure("fail", uid, ip, "ID なし" if u is None else "")
        if locked_ip:
            _record_failure("ip_locked", uid, ip, f"{locked_ip // 60} 分")
        if locked_acct:
            _record_failure("account_locked", uid, ip, f"{locked_acct // 60} 分")
        raise PermissionError("ID かパスワードが違います")
    with _lock:
        _fails.pop(ip, None)
    sid = secrets.token_urlsafe(32)
    with DB.tx() as c:
        c.execute("DELETE FROM sessions WHERE last<=?", (now - SESSION_DAYS * 86400,))
        c.execute("INSERT INTO sessions(sid,user,created,last,ua) VALUES(?,?,?,?,?)", (sid, u["id"], now, now, (ua or "")[:120]))
    return sid


def new_session(uid, ua="", ttl=None):
    """パスワードを確かめずにセッションを作る（1 回だけのログインのリンク・外部ログイン用。呼ぶ側が本人であることを確かめてから使う）。
    ttl＝作ってからの有効秒数（外部ログインは短くする。外部側で権限を外したのを、次のログインで反映するため）"""
    u = get_user(uid)
    if u is None or u.get("disabled"):
        raise PermissionError("このアカウントは使えません")
    sid = secrets.token_urlsafe(32)
    now = time.time()
    with DB.tx() as c:
        c.execute("INSERT INTO sessions(sid,user,created,last,ua,ttl) VALUES(?,?,?,?,?,?)", (sid, u["id"], now, now, (ua or "")[:120], ttl))
    return sid


def logout(sid):
    if sid:
        DB.ex("DELETE FROM sessions WHERE sid=?", (sid,))


def user_of(sid):
    """セッション id からユーザー（画面用の形）。無効なら None。最後に使った時刻は 10 分に 1 回だけ書く"""
    if not sid:
        return None
    s = DB.q1("SELECT user, last, created, ttl FROM sessions WHERE sid=?", (sid,))
    if not s:
        return None
    now = time.time()
    if s["last"] < now - SESSION_DAYS * 86400 or (s["ttl"] and s["created"] + s["ttl"] < now):
        DB.ex("DELETE FROM sessions WHERE sid=?", (sid,))
        return None
    if now - s["last"] > 600:
        DB.ex("UPDATE sessions SET last=? WHERE sid=?", (now, sid))
    u = get_user(s["user"])
    if u is None or u.get("disabled"):
        return None
    return public(u)


# --- 今のユーザー（費用の記録などに使う） --------------------------------

def set_current(user):
    _local.user = user


def current():
    return getattr(_local, "user", None)


def current_id():
    u = current()
    return u["id"] if u else None


# --- 作品の権限 -------------------------------------------------------

def can_view(project, user):
    """自分の作品、組織に共有された作品、管理者は全部。認証なしのときは全部（全員への共有は「全員」組織で行う）"""
    if not enabled():
        return True
    if user is None:
        return False
    if user.get("admin"):
        return True
    owner = project.get("owner")
    return owner == user["id"] or share_role(project, user) is not None


def can_review(project, user):
    """審査（レビュー）の意見を書ける人＝持ち主と、共有された組織の人（編集・審査のどちらでも）。管理者の「見るだけ」は書けない"""
    if not enabled():
        return True
    if user is None:
        return False
    return project.get("owner") == user["id"] or share_role(project, user) is not None


def can_edit(project, user):
    """編集できる人＝持ち主と組織のメンバー。管理者でも、持ち主でも組織の一員でもない作品は見るだけ（管理者は非公開の作品も覗けるが、手は加えられない）"""
    if not enabled():
        return True
    if user is None:
        return False
    return project.get("owner") == user["id"] or in_team(project, user)


def can_own(project, user):
    """削除・共有先の変更ができる人＝持ち主と、その作品を編集できる管理者（他人の非公開作品は管理者でも不可）"""
    if not enabled():
        return True
    if user is None:
        return False
    return project.get("owner") == user["id"] or (bool(user.get("admin")) and can_edit(project, user))


def is_peeking(project, user):
    """管理者が「見るだけ」で他人の非公開作品を開いている状態（本人には一切見せない：閲覧中の表示・履歴に出さない）"""
    return bool(enabled() and user and user.get("admin") and can_view(project, user) and not can_edit(project, user))


# --- 組織（組織を組み、組織内で共有して編集できる） -----------------------
# 組織＝DB の teams と team_members（旧版の teams.json と同じ形 {"id", "name", "members": [uid…], "created_by", "created_at"} で返す）。作品側は project["team"]＝組織 id。
# 組織のメンバーは、その作品を持ち主と同じように開いて編集できる（削除・共有先の変更は持ち主と管理者だけ）。

DEFAULT_TEAM = "all"                  # 「全員」組織（小さなチームで使うなら全員 1 つの組織で足りる）。あれば、新しいユーザーは自動で入り、新しい作品は自動でここに共有される


def _team_row(r, c=None):
    if r is None:
        return None
    mem = [m["user"] for m in (c or DB.conn()).execute("SELECT user FROM team_members WHERE team=? ORDER BY pos", (r["id"],))]
    return {"id": r["id"], "name": r["name"], "members": mem, "created_by": r["created_by"], "created_at": r["created_at"]}


def _all_teams():
    return [_team_row(r) for r in DB.q("SELECT * FROM teams ORDER BY rowid")]


def list_teams(user=None):
    """組織の一覧。user を渡すと、その人が見てよいもの（管理者は全部、他は自分が入っているか作ったもの）"""
    teams = _all_teams()
    if user is None or user.get("admin"):
        return teams
    return [t for t in teams if user["id"] in t.get("members", []) or t.get("created_by") == user["id"]]


def get_team(tid):
    return _team_row(DB.q1("SELECT * FROM teams WHERE id=?", (tid,))) if tid else None


def team_name(tid):
    t = get_team(tid) if tid else None
    return t["name"] if t else ""


def can_manage_team(team, user):
    """メンバーの出し入れ・名前の変更・削除ができる人＝作った人と管理者"""
    if not enabled():
        return True
    return bool(user) and (user.get("admin") or team.get("created_by") == user["id"])


def add_team(tid, name, created_by, members=()):
    tid = (tid or "").strip().lower()
    if not tid:                                                    # ID は自動で決める
        import secrets
        tid = "org_" + secrets.token_hex(3)
        while DB.q1("SELECT 1 FROM teams WHERE id=?", (tid,)):
            tid = "org_" + secrets.token_hex(3)
    if not P.ID_RE.match(tid):
        raise ValueError("組織 ID は英小文字・数字・_ のみ、先頭は英字にしてください")
    if not (name or "").strip():
        raise ValueError("組織名を入れてください")
    mem = []
    for uid in list(members) + ([created_by] if created_by else []):
        if uid and uid not in mem and get_user(uid):
            mem.append(uid)
    with DB.tx() as c:
        if c.execute("SELECT 1 FROM teams WHERE id=?", (tid,)).fetchone():
            raise ValueError(f"組織 '{tid}' はすでにあります")
        c.execute("INSERT INTO teams(id,name,created_by,created_at) VALUES(?,?,?,?)", (tid, (name or tid).strip(), created_by, P.now_iso()))
        for i, uid in enumerate(mem):
            c.execute("INSERT INTO team_members(team,user,pos) VALUES(?,?,?)", (tid, uid, i))
    return get_team(tid)


def rename_team(tid, name):
    if DB.ex("UPDATE teams SET name=? WHERE id=?", ((name or tid).strip(), tid)).rowcount == 0:
        raise KeyError(f"組織 '{tid}' がありません")
    return get_team(tid)


def set_member(tid, uid, on):
    """メンバーを足す（on=True）／外す（on=False）"""
    with DB.tx() as c:
        if not c.execute("SELECT 1 FROM teams WHERE id=?", (tid,)).fetchone():
            raise KeyError(f"組織 '{tid}' がありません")
        if on:
            if not c.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
                raise KeyError(f"ユーザー '{uid}' がいません")
            pos = c.execute("SELECT COALESCE(MAX(pos),-1)+1 FROM team_members WHERE team=?", (tid,)).fetchone()[0]
            c.execute("INSERT OR IGNORE INTO team_members(team,user,pos) VALUES(?,?,?)", (tid, uid, pos))
        else:
            c.execute("DELETE FROM team_members WHERE team=? AND user=?", (tid, uid))
    return get_team(tid)


def delete_team(tid):
    if DB.ex("DELETE FROM teams WHERE id=?", (tid,)).rowcount == 0:
        raise KeyError(f"組織 '{tid}' がありません")


def drop_user_from_teams(uid):
    """ユーザー削除のときに、全組織から外す"""
    DB.ex("DELETE FROM team_members WHERE user=?", (uid,))


# --- 組織どうしの共有（内容を共有し、互いに編集・審査できる。ただし内容と費用の帰属は変えない）----
# 組織＝今までの組織（teams・team_members）。ユーザーは所属の組織（users.org）を 1 つ持ち、作品は作った人の組織のもの（project["org"]）。
# 共有＝project["shares"]＝[{"org": 組織の id, "role": "edit"|"review"}]。edit＝編集できる、review＝見て審査の意見を書ける（書き換え・生成はできない）。
# 共有しても owner・org は変わらない。費用と上限は持ち主に付く（motto_studio/usage.py の payer）。project["team"] は互換のため、最初の edit の共有先を写して残す。
ROLES = ("edit", "review")


def shares_of(project):
    """作品の共有先 [{"org", "role"}]（古い作品の team も edit として数える）"""
    out, seen = [], set()
    for s in (project.get("shares") or []):
        if isinstance(s, dict) and s.get("org") and s["org"] not in seen and s.get("role") in ROLES:
            out.append({"org": s["org"], "role": s["role"]})
            seen.add(s["org"])
    t = project.get("team")
    if t and t not in seen and project.get("shares") is None:
        out.append({"org": t, "role": "edit"})
    return out


def share_role(project, user):
    """その人が共有でもらっている権限："edit"・"review"・None（持ち主かどうかは別に見る）"""
    sh = shares_of(project)
    if not sh or not user:
        return None
    mine = {r["team"] for r in DB.q("SELECT team FROM team_members WHERE user=?", (user["id"],))}
    roles = {s["role"] for s in sh if s["org"] in mine}
    return "edit" if "edit" in roles else "review" if "review" in roles else None


def in_team(project, user):
    """共有で編集できるか（今までの「組織の一員」）"""
    return share_role(project, user) == "edit"


def home_org(uid):
    """その人の所属の組織の id（決めていなければ、入っている最初の組織。無ければ None）"""
    if not uid:
        return None
    r = DB.q1("SELECT org FROM users WHERE id=?", (uid,))
    if r and r["org"] and get_team(r["org"]):
        return r["org"]
    m = DB.q1("SELECT team FROM team_members WHERE user=? ORDER BY rowid LIMIT 1", (uid,))
    return m["team"] if m else None


def set_org(uid, tid):
    """所属の組織を決める（その組織のメンバーにもする）。tid=None で外す"""
    if not get_user(uid):
        raise KeyError(f"ユーザー '{uid}' はありません")
    if tid:
        if not get_team(tid):
            raise KeyError("その組織はありません")
        set_member(tid, uid, True)
    DB.ex("UPDATE users SET org=? WHERE id=?", (tid or None, uid))


def user_names():
    """id → 表示名（作品カードや履歴で名前を出す用）"""
    return {r["id"]: r["name"] or r["id"] for r in DB.q("SELECT id, name FROM users ORDER BY rowid")}


def default_team():
    """「全員」組織の id（無ければ None）。新しい作品の共有先の既定"""
    return DEFAULT_TEAM if get_team(DEFAULT_TEAM) else None
