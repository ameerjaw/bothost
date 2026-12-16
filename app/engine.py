"""محرك تشغيل البوتات: كل بوت مهمة asyncio داخل عملية واحدة (خفيف جداً) مع مشرف يصلح الأعطال تلقائياً.

الإصلاح الذاتي:
  * أي خطأ شبكة/تليجرام داخل البوت ← إعادة محاولة بتأخير متزايد دون إيقاف البوت.
  * انهيار مهمة البوت ← يعيد المشرف تشغيلها بتأخير متزايد (حتى 5 دقائق) بلا حد للمحاولات.
  * تعليق (لا نبض لأكثر من 3 دقائق) ← watchdog يلغي المهمة ويعيد تشغيلها.
  * تعارض 409 (نسخة أخرى تستخدم نفس التوكن مؤقتاً) ← انتظار وإعادة محاولة.
  * توكن ملغى ← يوقف البوت ويكتب السبب بوضوح للمستخدم (لا فائدة من التكرار).
"""
import asyncio
import collections
import json
import time

from . import db, templates
from .security import DecryptError, decrypt
from .tg import TG, NetError, TGError, Unauthorized

WATCHDOG = 180.0


class Runner:
    def __init__(self, bot_id, engine):
        self.id, self.engine = bot_id, engine
        self.logs = collections.deque(maxlen=300)
        self.task = None
        self.subtasks = set()
        self.ready = False
        self.token = ""
        self.sig = None
        self.beat = time.monotonic()
        self.started = 0.0
        self.fails = 0
        self.next_start = 0.0

    def alive(self):
        return self.task is not None and not self.task.done()

    def log(self, msg):
        msg = str(msg)
        if self.token:
            msg = msg.replace(self.token, "***")
        self.logs.append(f"{time.strftime('%H:%M:%S')} {msg}")

    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self.subtasks.add(t)
        t.add_done_callback(self.subtasks.discard)
        return t

    async def _w(self, sql, args):
        await asyncio.to_thread(db.q, sql, args, False, True)

    async def _fatal(self, msg):
        self.ready = False
        self.log(msg)
        await self._w("UPDATE bots SET desired='stopped', last_error=? WHERE id=?", (msg, self.id))

    async def run(self, row):
        try:
            await self._run(row)
        finally:
            for t in list(self.subtasks):
                t.cancel()

    async def _run(self, row):
        eng = self.engine
        try:
            self.token = decrypt(row["token_enc"])
        except DecryptError:
            await self._fatal("تعذر فك تشفير التوكن. أعد إدخاله من زر «تعديل».")
            return
        tg = eng.make_tg(self.token)
        try:
            me = await tg.call("getMe")
            await tg.call("deleteWebhook")
        except Unauthorized:
            await self._fatal("التوكن غير صالح أو أُلغي. ضع توكناً جديداً من «تعديل».")
            return
        tpl = templates.TEMPLATES[row["template"]]
        ctx = templates.Ctx(tg, json.loads(row["config"]), self.id, me, self.log, spawn=self.spawn, sleep=eng.sleep)
        handler = tpl["build"](ctx)
        self.ready, self.started = True, time.monotonic()
        self.log("✅ البوت يعمل: @" + str(me.get("username", "")))
        if row["last_error"]:
            await self._w("UPDATE bots SET last_error='' WHERE id=?", (self.id,))
        if me.get("username") and me["username"] != row["username"]:
            await self._w("UPDATE bots SET username=? WHERE id=?", (me["username"], self.id))
        offset, backoff = 0, 3
        while True:
            self.beat = time.monotonic()
            await asyncio.sleep(0)  # لا نحتكر الحلقة أبداً
            try:
                ups = await tg.call("getUpdates", offset=offset, timeout=50, allowed_updates=tpl["updates"])
                backoff = 3
            except Unauthorized:
                await self._fatal("التوكن لم يعد صالحاً (أُلغي أو أُعيد توليده في BotFather). ضع الجديد من «تعديل».")
                return
            except TGError as e:
                if e.code == 409:
                    self.log("تعارض: نسخة أخرى تستخدم نفس التوكن، إعادة المحاولة…")
                    await eng.sleep(15)
                else:
                    self.log(f"خطأ تليجرام {e.code}: {e.desc[:80]}")
                    await eng.sleep(max(backoff, e.retry_after))
                    backoff = min(60, backoff * 2)
                continue
            except NetError as e:
                self.log(f"انقطاع اتصال ({e})، إعادة المحاولة…")
                await eng.sleep(backoff)
                backoff = min(60, backoff * 2)
                continue
            for u in ups:
                offset = u["update_id"] + 1
                try:
                    await asyncio.wait_for(handler(u), 60)
                except asyncio.TimeoutError:
                    self.log("تجاوز معالجة رسالة 60 ثانية، تم تخطيها")
                except (TGError, NetError) as e:
                    self.log(f"تعذر الرد: {e}")
                except Exception as e:  # noqa: BLE001
                    self.log(f"خطأ في المعالج: {type(e).__name__}")


class Engine:
    def __init__(self, tg_factory=None, sleep=asyncio.sleep):
        self.runners: dict[int, Runner] = {}
        self.client = None
        self.tg_factory = tg_factory
        self.sleep = sleep
        self._lock = asyncio.Lock()

    async def open(self):
        import httpx
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(70.0, connect=15.0),
            limits=httpx.Limits(max_connections=500, max_keepalive_connections=100))

    def make_tg(self, token):
        return self.tg_factory(token) if self.tg_factory else TG(self.client, token)

    async def _stop(self, r):
        r.ready = False
        for s in list(r.subtasks):
            s.cancel()
        t = r.task
        if t is not None and not t.done():
            t.cancel()
            await asyncio.wait([t], timeout=5)
        r.task = None

    def _reap(self, r, now):
        t, r.task, r.ready = r.task, None, False
        if not t.cancelled() and t.exception():
            r.log(f"توقف غير متوقع: {type(t.exception()).__name__} — سيُعاد التشغيل تلقائياً")
        r.fails += 1
        r.next_start = now + min(300, 5 * 2 ** min(r.fails - 1, 6))

    async def sync(self):
        async with self._lock:
            rows = await asyncio.to_thread(db.q, "SELECT * FROM bots")
            ids = {x["id"] for x in rows}
            for rid in [i for i in self.runners if i not in ids]:
                await self._stop(self.runners.pop(rid))
            now = time.monotonic()
            for row in rows:
                r = self.runners.get(row["id"])
                if r is None:
                    r = self.runners[row["id"]] = Runner(row["id"], self)
                sig = (row["token_enc"], row["config"], row["template"])
                if row["desired"] != "running":
                    if r.alive():
                        await self._stop(r)
                        r.log("⏹ تم إيقاف البوت")
                    r.fails, r.next_start = 0, 0.0
                    continue
                if r.task is not None and r.task.done():
                    self._reap(r, now)
                if r.alive():
                    if r.sig != sig:
                        r.log("تغيّرت الإعدادات، إعادة تشغيل…")
                        await self._stop(r)
                    elif now - r.beat > WATCHDOG:
                        r.log("⚠️ watchdog: لا نبض، إعادة تشغيل تلقائية")
                        await self._stop(r)
                        r.fails += 1
                        r.next_start = now + min(300, 5 * 2 ** min(r.fails - 1, 6))
                    else:
                        if r.ready and now - r.started > 120:
                            r.fails = 0
                        continue
                if now >= r.next_start:
                    r.sig, r.ready, r.beat = sig, False, now
                    r.task = asyncio.create_task(r.run(row))

    async def restart(self, bot_id):
        async with self._lock:
            r = self.runners.get(bot_id)
            if r:
                await self._stop(r)
                r.fails, r.next_start = 0, 0.0
        await self.sync()

    async def supervisor(self):
        while True:
            try:
                await self.sync()
            except Exception as e:  # noqa: BLE001
                print("[engine] sync error:", type(e).__name__, flush=True)
            await asyncio.sleep(5)

    def status(self, row):
        r = self.runners.get(row["id"])
        if row["desired"] == "running":
            return "running" if (r and r.ready and r.alive()) else "starting"
        return "error" if row["last_error"] else "stopped"

    def logs(self, bot_id):
        r = self.runners.get(bot_id)
        return "\n".join(r.logs) if r else ""

    def running_count(self):
        return sum(1 for r in self.runners.values() if r.ready and r.alive())

    async def shutdown(self):
        for r in list(self.runners.values()):
            await self._stop(r)
        if self.client:
            await self.client.aclose()
