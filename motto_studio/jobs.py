"""バックグラウンドジョブ：UI から頼まれた生成を別スレッドで動かし、進捗とログを返す"""
import threading
import time
import traceback
import uuid

from . import project as P

_jobs = {}                 # id → Job
_lock = threading.Lock()
GEN_STEPS = {"assets", "boards", "video"}   # 生成する（上限を消費する）ジョブ
MAX_LOG = 400              # 画面に返すログの上限行数


class Job:
    def __init__(self, slug, step, label, cuts=None):
        self.id = uuid.uuid4().hex[:10]
        self.slug = slug
        self.cuts = list(cuts) if cuts else None    # 動画ジョブの担当ビート番号（None は全部）。別のビートは別のジョブで同時に動ける
        self.entries = set()                        # 動画ジョブが見張っているキュー（video.pending[].id）。同じビートでも別のキューは別のジョブで同時に動ける
        self.step = step            # "assets" | "boards" | "video"
        self.label = label          # 画面に出す日本語の名前
        self.status = "running"     # running | done | failed | cancelled
        self.started_at = time.time()
        self.ended_at = None
        self.log = []
        self.done = None
        self.total = None
        self.expected = None        # 予想秒数（残り時間の目安。done/total が無いジョブ用）
        self.error = None
        self._cancel = threading.Event()
        self._thread = None

    def report(self, msg, done=None, total=None):
        """中核関数から呼ばれる進捗コールバック"""
        stamp = time.strftime("%H:%M:%S")
        self.log.append(f"{stamp} {msg}")
        if len(self.log) > MAX_LOG:
            del self.log[: len(self.log) - MAX_LOG]
        if done is not None:
            self.done = done
        if total is not None:
            self.total = total
        try:
            with open(P.PROJECTS_DIR / self.slug / "jobs.log", "a", encoding="utf-8") as f:   # 作品を読み直さない（1 行ごとに 4.8 MB を読み直し、427 件の警告で 1 本送るのに約 40 秒かかっていた）
                f.write(f"{stamp} [{self.step}] {msg}\n")
        except Exception:
            pass

    def cancel(self):
        self._cancel.set()

    def cancelled(self):
        return self._cancel.is_set()

    def to_dict(self, tail=60):
        return {
            "id": self.id, "slug": self.slug, "step": self.step, "label": self.label, "cuts": self.cuts, "entries": sorted(self.entries),
            "status": self.status, "elapsed": int((self.ended_at or time.time()) - self.started_at),
            "done": self.done, "total": self.total, "expected": self.expected, "started_at": self.started_at, "error": self.error, "log": self.log[-tail:],
        }


def running_for(slug):
    """その作品で動いているジョブ（無ければ None）"""
    with _lock:
        for j in _jobs.values():
            if j.slug == slug and j.status == "running":
                return j
    return None


def get(job_id):
    with _lock:
        return _jobs.get(job_id)


def latest_for(slug):
    with _lock:
        js = [j for j in _jobs.values() if j.slug == slug]
    return max(js, key=lambda j: j.started_at) if js else None


def running_entries(slug):
    """その作品で動いている動画ジョブが見張っているキュー id の集合"""
    out = set()
    with _lock:
        for j in _jobs.values():
            if j.slug == slug and j.status == "running" and j.step == "video":
                out |= set(j.entries)
    return out


def running_video_cuts(slug):
    """その作品で動いている動画ジョブが担当しているビート番号（None を含めば「全部」）"""
    out = set()
    with _lock:
        for j in _jobs.values():
            if j.slug == slug and j.status == "running" and j.step == "video":
                if j.cuts is None:
                    return None
                out.update(j.cuts)
    return out


def start(slug, step, label, fn, exclusive=True, cuts=None, user=None, expected=None):
    """fn(job) を別スレッドで動かす。exclusive=True なら同じ作品の他のジョブと同時には動かさない。user＝始めた人（費用の記録用。省略時は今のリクエストの人）"""
    if exclusive and running_for(slug):
        raise RuntimeError("この作品では別の処理が動いています。終わるまで待ってください")
    from . import auth as AUTH
    user = user or AUTH.current()
    if step in GEN_STEPS:                                  # v2：生成するジョブは始める前に月の上限を確かめる（超えていれば始めない）
        from . import generation as F
        from . import usage as U
        U.check(U.payer_of(slug, user), mode=F.MODE)       # 上限は作品の持ち主のもの（共有先の人が動かしても）
    job = Job(slug, step, label, cuts=cuts)
    job.expected = expected
    job.user = (user or {}).get("id") if isinstance(user, dict) else user

    def runner():
        AUTH.set_current(user if isinstance(user, dict) else ({"id": user} if user else None))
        try:
            from . import usage as _U
            with _U.bill_to(_U.payer_of(slug, user)):
                fn(job)
            job.status = "cancelled" if job.cancelled() else "done"
        except Exception as e:                      # 中核関数の例外は画面に日本語で出す
            job.status = "failed"
            job.error = str(e)
            job.report("エラー: " + str(e))
            print(f"[job {job.step} {job.slug}] 失敗:\n" + traceback.format_exc()[-3000:], flush=True)   # v2：細かい記録はサーバーの出力へ（前はジョブの記録に載せ、画面・API からサーバーのパスとコードが見えた）
        finally:
            job.ended_at = time.time()

    with _lock:
        _jobs[job.id] = job
    job._thread = threading.Thread(target=runner, daemon=True, name=f"job-{step}-{slug}")
    job._thread.start()
    return job
