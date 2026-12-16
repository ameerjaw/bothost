"""نسخ احتياطي آمن إلى Dataset خاص على Hugging Face.

قواعد الأمان:
  * لا يُرفع أي شيء قبل أن تنجح الاستعادة أو يثبت أن لا نسخة سابقة (لا يُكتب فوق نسخة سليمة بقاعدة فارغة).
  * قبل كل رفع يُفحص سلامة الملف.
  * نسخة يومية (آخر 7) تُستخدم تلقائياً إن تلفت النسخة الرئيسية.
  * فشل الرفع لا يضيع التغييرات: تُعاد المحاولة تلقائياً بتأخير متزايد.
"""
import asyncio
import datetime
import shutil
import sqlite3
import time
from pathlib import Path

from . import db, hfutil
from .config import BACKUP_REPO, DATA_DIR, DB_PATH, HF_TOKEN

STATE = {"can_upload": False, "last_ok": 0.0, "last_error": "", "snap_day": "", "squash_day": ""}
_repo_ok = False


def enabled() -> bool:
    return bool(HF_TOKEN and BACKUP_REPO)


def _download(name):
    from huggingface_hub import hf_hub_download
    tmp = DATA_DIR / "_restore"
    tmp.mkdir(exist_ok=True)
    try:
        p = hf_hub_download(repo_id=BACKUP_REPO, filename=name, repo_type="dataset",
                            token=HF_TOKEN, local_dir=str(tmp), force_download=True)
    except Exception as e:  # noqa: BLE001
        if hfutil.is_missing(e):
            return None
        raise
    return Path(p)


def _snapshots():
    from huggingface_hub import HfApi
    try:
        files = HfApi(token=HF_TOKEN).list_repo_files(BACKUP_REPO, repo_type="dataset")
    except Exception as e:  # noqa: BLE001
        if hfutil.is_missing(e):
            return []
        raise
    return sorted((f for f in files if f.startswith("snapshots/app-")), reverse=True)


def _install(p: Path):
    if DB_PATH.exists():
        shutil.move(str(DB_PATH), str(DB_PATH) + f".corrupt-{int(time.time())}")
    for ext in ("-wal", "-shm", "-journal"):
        Path(str(DB_PATH) + ext).unlink(missing_ok=True)
    shutil.copyfile(p, DB_PATH)


def restore_once() -> str:
    """يرجع: disabled | local | restored | none. يرفع استثناء عند أي عطل (ولا يسمح بالرفع)."""
    STATE["can_upload"] = False
    if not enabled():
        return "disabled"
    if DB_PATH.exists() and db.integrity_ok(DB_PATH):
        STATE["can_upload"] = True
        return "local"
    main = _download("app.db")
    if main and db.integrity_ok(main):
        _install(main)
        STATE["can_upload"] = True
        return "restored"
    snaps = _snapshots()
    for s in snaps:
        sp = _download(s)
        if sp and db.integrity_ok(sp):
            _install(sp)
            STATE["can_upload"] = True
            return "restored"
    if main is not None or snaps:
        raise RuntimeError("كل النسخ الاحتياطية تالفة")  # لا نبدأ من الصفر فوق بيانات موجودة
    STATE["can_upload"] = True
    return "none"


def backup_now() -> bool:
    global _repo_ok
    if not (enabled() and STATE["can_upload"] and DB_PATH.exists()):
        return False
    tmp = DATA_DIR / "backup.tmp.db"
    tmp.unlink(missing_ok=True)
    src, dst = sqlite3.connect(DB_PATH), sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    if not db.integrity_ok(tmp):
        raise RuntimeError("القاعدة المحلية لم تجتز فحص السلامة، تم تخطي الرفع")
    from huggingface_hub import CommitOperationAdd, CommitOperationDelete, HfApi
    api = HfApi(token=HF_TOKEN)
    if not _repo_ok:
        api.create_repo(BACKUP_REPO, repo_type="dataset", private=True, exist_ok=True)
        _repo_ok = True
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")
    ops = [CommitOperationAdd(path_in_repo="app.db", path_or_fileobj=str(tmp))]
    new_snap = STATE["snap_day"] != today
    if new_snap:
        name = f"snapshots/app-{today}.db"
        ops.append(CommitOperationAdd(path_in_repo=name, path_or_fileobj=str(tmp)))
        old = [s for s in _snapshots() if s != name]
        for s in old[6:]:  # نُبقي 6 قديمة + اليوم = 7
            ops.append(CommitOperationDelete(path_in_repo=s))
    api.create_commit(repo_id=BACKUP_REPO, repo_type="dataset", operations=ops,
                      commit_message=f"backup {datetime.datetime.now(datetime.timezone.utc):%Y-%m-%d %H:%M}")
    STATE.update(last_ok=time.time(), last_error="")
    if new_snap:
        STATE["snap_day"] = today
        # تنظيف أسبوعي لسجل الـ commits حتى لا يكبر الـ Dataset
        if datetime.datetime.now(datetime.timezone.utc).weekday() == 0 and STATE["squash_day"] != today:
            STATE["squash_day"] = today
            try:
                api.super_squash_history(repo_id=BACKUP_REPO, repo_type="dataset")
            except Exception:  # noqa: BLE001
                pass
    return True


async def loop():
    last, next_try, backoff = 0.0, 0.0, 0.0
    while True:
        await asyncio.sleep(15)
        if not STATE["can_upload"]:
            continue
        now = time.time()
        due = (db.dirty and now - last >= 60) or (db.soft_dirty and now - last >= 600)
        if not due or now < next_try:
            continue
        was_d, was_s = db.dirty, db.soft_dirty
        db.dirty = db.soft_dirty = False
        try:
            await asyncio.to_thread(backup_now)
            last, backoff = now, 0.0
        except Exception as e:  # noqa: BLE001
            db.dirty |= was_d
            db.soft_dirty |= was_s
            STATE["last_error"] = f"{type(e).__name__}: {str(e)[:160]}"
            backoff = min(600.0, max(30.0, backoff * 2))
            next_try = now + backoff
            print("[backup] failed, will retry:", STATE["last_error"], flush=True)
