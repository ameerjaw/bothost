"""تحديد SECRET_KEY و BACKUP_REPO تلقائياً حتى لا يحتاج المستخدم لأسرار كثيرة.

الأولوية: متغير SECRET_KEY ← ملف secret.key داخل الـ Dataset الخاص ← ملف محلي (بدون نسخ احتياطي).
"""
import os
import secrets as _s
import sys
from pathlib import Path

from . import hfutil


def resolve_repo(token: str, repo: str) -> str:
    if repo or not token:
        return repo
    from huggingface_hub import HfApi
    api = HfApi(token=token)
    try:
        name = hfutil.retry(lambda: api.whoami()["name"], attempts=6)
    except Exception as e:  # noqa: BLE001
        sys.exit(f"[fatal] HF_TOKEN غير صالح أو لا يمكن الوصول لـ Hugging Face: {type(e).__name__}")
    return f"{name}/bothost-data"


def _remote_key(token: str, repo: str, workdir: Path) -> str:
    from huggingface_hub import HfApi, hf_hub_download
    api = HfApi(token=token)
    tmp = workdir / "_key"
    tmp.mkdir(parents=True, exist_ok=True)

    def get():
        try:
            p = hf_hub_download(repo_id=repo, filename="secret.key", repo_type="dataset",
                                token=token, local_dir=str(tmp), force_download=True)
            return Path(p).read_text().strip()
        except Exception as e:  # noqa: BLE001
            if hfutil.is_missing(e):
                return None
            raise

    key = hfutil.retry(get, attempts=8)
    if key:
        return key
    key = _s.token_urlsafe(48)

    def put():
        api.create_repo(repo, repo_type="dataset", private=True, exist_ok=True)
        api.upload_file(path_or_fileobj=key.encode(), path_in_repo="secret.key",
                        repo_id=repo, repo_type="dataset", commit_message="init key")

    hfutil.retry(put, attempts=8)
    return key


def load(data_dir: Path, token: str, repo: str) -> str:
    env = os.getenv("SECRET_KEY", "").strip()
    if env:
        return env
    if token and repo:
        try:
            return _remote_key(token, repo, data_dir)
        except Exception as e:  # noqa: BLE001
            sys.exit(f"[fatal] تعذر الحصول على مفتاح التشفير من Hugging Face: {type(e).__name__}")
    f = data_dir / "secret.key"
    if f.exists():
        return f.read_text().strip()
    key = _s.token_urlsafe(48)
    f.write_text(key)
    return key
