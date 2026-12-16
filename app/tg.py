import asyncio


class TGError(Exception):
    def __init__(self, code, desc="", retry_after=0):
        super().__init__(f"{code}: {desc}")
        self.code, self.desc, self.retry_after = code, desc, retry_after


class Unauthorized(TGError):
    pass


class NetError(Exception):
    pass


class TG:
    """عميل تليجرام صغير: يعالج 429 تلقائياً ولا يسرّب التوكن في رسائل الأخطاء."""

    def __init__(self, client, token, sleep=asyncio.sleep):
        self.client, self.token, self._sleep = client, token, sleep
        self.base = f"https://api.telegram.org/bot{token}/"

    async def call(self, method, **params):
        for attempt in range(3):
            try:
                r = await self.client.post(self.base + method, json=params)
            except Exception as e:  # noqa: BLE001  (CancelledError ليس Exception)
                raise NetError(type(e).__name__) from None
            try:
                d = r.json()
            except Exception:  # noqa: BLE001
                d = {}
            if d.get("ok"):
                return d["result"]
            code = int(d.get("error_code") or r.status_code)
            desc = str(d.get("description") or "")
            retry = int((d.get("parameters") or {}).get("retry_after") or 0)
            if code == 429 and attempt < 2 and 0 < retry <= 30 and method != "getUpdates":
                await self._sleep(retry + 1)
                continue
            if code == 401:
                raise Unauthorized(code, desc)
            raise TGError(code, desc, retry)
        raise TGError(429, "too many requests")
