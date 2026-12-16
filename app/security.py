import base64
import hashlib
import hmac
import os

from cryptography.fernet import Fernet, InvalidToken

from .config import SECRET_KEY

ITER = 600_000


def _derive(label: bytes) -> bytes:
    return hmac.new(SECRET_KEY.encode(), label, hashlib.sha256).digest()


_f = Fernet(base64.urlsafe_b64encode(_derive(b"bothost-fernet-v2")))
SESSION_KEY = _derive(b"bothost-session-v2").hex()


class DecryptError(Exception):
    pass


def encrypt(s: str) -> str:
    return _f.encrypt(s.encode()).decode()


def decrypt(s: str) -> str:
    try:
        return _f.decrypt(s.encode()).decode()
    except (InvalidToken, ValueError) as e:
        raise DecryptError("cannot decrypt") from e


def fingerprint(s: str) -> str:
    return hmac.new(SECRET_KEY.encode(), s.encode(), hashlib.sha256).hexdigest()


def hash_pw(p: str) -> str:
    salt = os.urandom(16)
    h = hashlib.pbkdf2_hmac("sha256", p.encode(), salt, ITER)
    return f"pbkdf2${ITER}${salt.hex()}${h.hex()}"


def check_pw(p: str, stored: str) -> bool:
    try:
        _, it, salt, h = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", p.encode(), bytes.fromhex(salt), int(it)).hex()
    except Exception:  # noqa: BLE001
        return False
    return hmac.compare_digest(calc, h)


DUMMY = hash_pw("dummy-password")  # لتساوي زمن الرد عند مستخدم غير موجود
