import os
from pathlib import Path

from . import secret

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", BASE_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "app.db"


def _int(name, default, lo, hi):
    try:
        v = int(os.getenv(name, default))
    except ValueError:
        v = default
    return max(lo, min(hi, v))


def _flag(name, default):
    v = os.getenv(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


# الدومين العام: يضبطه Hugging Face (SPACE_HOST) أو Render (RENDER_EXTERNAL_HOSTNAME) تلقائياً
SPACE_HOST = (os.getenv("SPACE_HOST") or os.getenv("RENDER_EXTERNAL_HOSTNAME") or os.getenv("PUBLIC_HOST") or "").strip()
HF_TOKEN = os.getenv("HF_TOKEN", "").strip()
BACKUP_REPO = secret.resolve_repo(HF_TOKEN, os.getenv("BACKUP_REPO", "").strip())
SECRET_KEY = secret.load(DATA_DIR, HF_TOKEN, BACKUP_REPO)

COOKIE_SECURE = _flag("COOKIE_SECURE", bool(SPACE_HOST))
REGISTRATION_OPEN = _flag("REGISTRATION_OPEN", True)
INVITE_CODE = os.getenv("INVITE_CODE", "").strip()
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "").strip().lower()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
MAX_BOTS_PER_USER = _int("MAX_BOTS_PER_USER", 3, 1, 100)
MAX_TOTAL_BOTS = _int("MAX_TOTAL_BOTS", 100, 1, 2000)
TRUSTED_PROXIES = _int("TRUSTED_PROXIES", 1, 0, 5)
