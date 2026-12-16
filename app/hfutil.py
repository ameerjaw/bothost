"""أدوات مشتركة للتعامل مع Hugging Face: إعادة المحاولة وتمييز «غير موجود» عن «عطل شبكة»."""
import time


def is_missing(e: Exception) -> bool:
    """True فقط إذا كان الملف/المستودع غير موجود فعلاً (وليس عطل اتصال)."""
    try:
        from huggingface_hub.errors import (EntryNotFoundError, LocalEntryNotFoundError,
                                            RepositoryNotFoundError)
    except ImportError:  # نسخ أقدم
        from huggingface_hub.utils import (EntryNotFoundError, LocalEntryNotFoundError,
                                           RepositoryNotFoundError)
    if isinstance(e, LocalEntryNotFoundError):  # يعني فشل اتصال وليس غياب الملف
        return False
    return isinstance(e, (EntryNotFoundError, RepositoryNotFoundError))


def retry(fn, attempts=6, base=2.0, cap=30.0, sleep=time.sleep):
    last = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            last = e
            if i < attempts - 1:
                sleep(min(cap, base * 2 ** i))
    raise last
