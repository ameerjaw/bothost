"""قوالب البوتات الجاهزة. كل قالب = حقول إعداد + دالة تبني معالج التحديثات."""
import asyncio
import re
import time

from . import db
from .tg import NetError, TGError

_DIAC = re.compile("[\u064B-\u065F\u0670\u0640]")
_MAP = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"})


def norm(s: str) -> str:
    """توحيد النص العربي: إزالة التشكيل وتوحيد الألف والياء والتاء المربوطة."""
    return _DIAC.sub("", (s or "").casefold()).translate(_MAP)


def parse_rules(text: str):
    """سطر لكل قاعدة:  كلمة1|كلمة2 => الرد   (ابدأ الكلمة بـ * لتطابق جزءاً من الكلمة)."""
    out = []
    for line in (text or "").splitlines():
        if "=>" not in line:
            continue
        keys, reply = line.split("=>", 1)
        reply = reply.strip().replace("\\n", "\n")
        pats = []
        for k in keys.split("|"):
            k = k.strip()
            contains = k.startswith("*")
            k = norm(k.lstrip("*").strip())
            if not k:
                continue
            e = re.escape(k)
            pats.append(e if contains else rf"(?<!\w){e}(?!\w)")
        if pats and reply:
            out.append((re.compile("|".join(pats)), reply))
    return out


class Ctx:
    def __init__(self, tg, cfg, bot_id, me, log, spawn=None, sleep=asyncio.sleep, clock=time.time):
        self.tg, self.cfg, self.bot_id, self.me, self.log = tg, cfg, bot_id, me, log
        self._spawn, self.sleep, self.clock = spawn, sleep, clock

    async def q(self, *a, **k):
        return await asyncio.to_thread(db.q, *a, **k)

    async def send(self, chat_id, text, reply_to=None):
        p = {"chat_id": chat_id, "text": text[:4096]}
        if reply_to:
            p["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        return await self.tg.call("sendMessage", **p)

    def spawn(self, coro):
        return self._spawn(coro) if self._spawn else asyncio.create_task(coro)


def _cmd(txt):
    return (txt.split() or [""])[0].split("@")[0].lower()


# ───────────────────────── الرد التلقائي ─────────────────────────
def build_autoreply(ctx):
    rules = parse_rules(ctx.cfg.get("rules"))
    start = ctx.cfg.get("start_text") or "أهلاً بك! 👋"
    default = ctx.cfg.get("default_reply")

    async def handle(u):
        m = u.get("message")
        if not m or not m.get("text") or (m.get("from") or {}).get("is_bot"):
            return
        cid, txt = m["chat"]["id"], m["text"]
        if _cmd(txt) == "/start":
            await ctx.send(cid, start)
            return
        n = norm(txt)
        for rx, reply in rules:
            if rx.search(n):
                await ctx.send(cid, reply, m["message_id"])
                return
        if default and m["chat"].get("type") == "private":
            await ctx.send(cid, default)
    return handle


# ───────────────────────── ترحيب وحماية المجموعة ─────────────────────────
LINK_RX = re.compile(r"(https?://|t\.me/|telegram\.me/|www\.)", re.I)


def has_link(m):
    for ent in (m.get("entities") or []) + (m.get("caption_entities") or []):
        if ent.get("type") in ("url", "text_link"):
            return True
    return bool(LINK_RX.search(m.get("text") or m.get("caption") or ""))


def build_welcome_guard(ctx):
    text = ctx.cfg.get("welcome_text") or "أهلاً {name} 🌹"
    block, clean = bool(ctx.cfg.get("block_links")), bool(ctx.cfg.get("clean_service"))
    admins, warned = {}, {}

    async def is_admin(cid, uid):
        now = ctx.clock()
        hit = admins.get((cid, uid))
        if hit and now - hit[0] < 300:
            return hit[1]
        st = (await ctx.tg.call("getChatMember", chat_id=cid, user_id=uid)).get("status")
        v = st in ("administrator", "creator")
        if len(admins) > 2000:
            admins.clear()
        admins[(cid, uid)] = (now, v)
        return v

    async def delete(m):
        try:
            await ctx.tg.call("deleteMessage", chat_id=m["chat"]["id"], message_id=m["message_id"])
        except TGError as e:
            cid, now = m["chat"]["id"], ctx.clock()
            if now - warned.get(cid, 0) > 3600:
                warned[cid] = now
                ctx.log(f"تعذر الحذف ({e.desc}) — اجعل البوت مشرفاً بصلاحية حذف الرسائل")

    async def handle(u):
        m = u.get("message") or u.get("edited_message")
        if not m or m["chat"].get("type") not in ("group", "supergroup"):
            return
        cid = m["chat"]["id"]
        joined = m.get("new_chat_members") or []
        for n in joined:
            if not n.get("is_bot"):
                await ctx.send(cid, text.replace("{name}", n.get("first_name", "")))
        if joined or m.get("left_chat_member"):
            if clean:
                await delete(m)
            return
        if block and has_link(m) and not m.get("sender_chat"):
            frm = m.get("from") or {}
            try:
                admin = await is_admin(cid, frm["id"])
            except TGError as e:
                ctx.log(f"تعذر فحص المشرفين ({e.desc})")
                return
            if not admin:
                await delete(m)
    return handle


# ───────────────────────── التواصل مع المالك ─────────────────────────
def build_contact(ctx):
    owner = int(ctx.cfg["owner_id"])
    start = ctx.cfg.get("start_text") or "أرسل رسالتك وسأوصلها للمسؤول 📨"
    ack = ctx.cfg.get("ack_text") or ""
    n = [0]

    async def handle(u):
        m = u.get("message")
        if not m:
            return
        cid, txt = m["chat"]["id"], m.get("text") or ""
        if cid == owner:
            rp = m.get("reply_to_message")
            row = (await ctx.q("SELECT chat_id FROM contact_map WHERE bot_id=? AND msg_id=?",
                               (ctx.bot_id, rp["message_id"]), one=True)) if rp else None
            if row:
                try:
                    await ctx.tg.call("copyMessage", chat_id=row["chat_id"], from_chat_id=owner,
                                      message_id=m["message_id"])
                except TGError as e:
                    await ctx.send(owner, "تعذر إيصال الرد: " + ("المستخدم حظر البوت." if e.code == 403 else e.desc))
            elif _cmd(txt) != "/start":
                await ctx.send(owner, "اعمل Reply على رسالة مستخدم حتى أوصل ردك له.")
            return
        if m["chat"].get("type") != "private":
            return
        if _cmd(txt) == "/start":
            await ctx.send(cid, start)
            return
        try:
            fw = await ctx.tg.call("forwardMessage", chat_id=owner, from_chat_id=cid, message_id=m["message_id"])
        except TGError as e:
            ctx.log(f"تعذر تحويل الرسالة للمالك ({e.desc}) — تأكد أنه ضغط Start على البوت")
            await ctx.send(cid, "تعذر إيصال رسالتك الآن، حاول لاحقاً.")
            return
        await ctx.q("INSERT OR REPLACE INTO contact_map(bot_id,msg_id,chat_id,ts) VALUES(?,?,?,?)",
                    (ctx.bot_id, fw["message_id"], cid, ctx.clock()), soft=True)
        n[0] += 1
        if n[0] % 200 == 0:
            await ctx.q("DELETE FROM contact_map WHERE bot_id=? AND ts<?",
                        (ctx.bot_id, ctx.clock() - 30 * 86400), soft=True)
        if ack:
            await ctx.send(cid, ack)
    return handle


# ───────────────────────── الإذاعة ─────────────────────────
def build_broadcast(ctx):
    owner = int(ctx.cfg["owner_id"])
    start = ctx.cfg.get("start_text") or "أهلاً بك! تم تسجيلك ✅ (أرسل /stop لإلغاء الاشتراك)"
    busy = [False]

    async def count():
        r = await ctx.q("SELECT COUNT(*) c FROM subscribers WHERE bot_id=?", (ctx.bot_id,), one=True)
        return r["c"]

    async def blast(src, body):
        busy[0] = True
        ok = fail = 0
        try:
            rows = await ctx.q("SELECT chat_id FROM subscribers WHERE bot_id=?", (ctx.bot_id,))
            for r in rows:
                cid = r["chat_id"]
                try:
                    if src:
                        await ctx.tg.call("copyMessage", chat_id=cid, from_chat_id=owner, message_id=src)
                    else:
                        await ctx.tg.call("sendMessage", chat_id=cid, text=body[:4096])
                    ok += 1
                except TGError as e:
                    fail += 1
                    if e.code == 403 or (e.code == 400 and "chat not found" in e.desc.lower()):
                        await ctx.q("DELETE FROM subscribers WHERE bot_id=? AND chat_id=?", (ctx.bot_id, cid), soft=True)
                except NetError:
                    fail += 1
                await ctx.sleep(0.05)
            await ctx.send(owner, f"✅ انتهت الإذاعة: وصلت {ok}، فشلت {fail}.")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            ctx.log(f"فشل الإذاعة: {type(e).__name__}")
        finally:
            busy[0] = False

    async def handle(u):
        m = u.get("message")
        if not m:
            return
        cid, txt = m["chat"]["id"], m.get("text") or ""
        cmd = _cmd(txt)
        if cid == owner:
            if cmd == "/stats":
                await ctx.send(owner, f"👥 عدد المشتركين: {await count()}")
            elif cmd == "/broadcast":
                if busy[0]:
                    await ctx.send(owner, "هناك إذاعة جارية، انتظر حتى تنتهي.")
                    return
                rp = m.get("reply_to_message")
                body = txt[len(txt.split()[0]):].strip()
                if rp:
                    ctx.spawn(blast(rp["message_id"], None))
                elif body:
                    ctx.spawn(blast(None, body))
                else:
                    await ctx.send(owner, "الاستخدام: /broadcast نص الرسالة\nأو اعمل Reply على أي رسالة (صورة/نص) واكتب /broadcast")
                    return
                await ctx.send(owner, f"بدأت الإذاعة إلى {await count()} مشترك…")
            else:
                await ctx.send(owner, "أوامر المالك:\n/stats — عدد المشتركين\n/broadcast نص — إذاعة (أو Reply على رسالة)")
            return
        if m["chat"].get("type") != "private":
            return
        if cmd == "/stop":
            await ctx.q("DELETE FROM subscribers WHERE bot_id=? AND chat_id=?", (ctx.bot_id, cid), soft=True)
            await ctx.send(cid, "تم إلغاء اشتراكك. أرسل /start للعودة.")
        elif cmd == "/start":
            await ctx.q("INSERT OR IGNORE INTO subscribers(bot_id,chat_id,joined) VALUES(?,?,?)",
                        (ctx.bot_id, cid, ctx.clock()), soft=True)
            await ctx.send(cid, start)
    return handle


# ───────────────────────── السجل والتحقق ─────────────────────────
TEMPLATES = {
    "autoreply": {
        "title": "💬 رد تلقائي", "desc": "يرد على كلمات محددة. يفهم العربية بدون تشكيل ولا فرق في الألف والهمزة.",
        "updates": ["message"], "build": build_autoreply,
        "fields": [
            {"key": "start_text", "label": "رسالة /start", "type": "text", "max": 500},
            {"key": "rules", "label": "القواعد (سطر لكل قاعدة: كلمة|كلمة => الرد)", "type": "textarea", "max": 4000,
             "ph": "سلام|مرحبا => وعليكم السلام\nسعر|*اسعار => تواصل معنا على الخاص"},
            {"key": "default_reply", "label": "رد افتراضي في الخاص (اختياري)", "type": "text", "max": 500},
        ]},
    "welcome_guard": {
        "title": "🛡️ ترحيب وحماية مجموعة", "desc": "يرحب بالأعضاء ويحذف الروابط (ويشمل الروابط المخفية والرسائل المعدّلة). أضفه مشرفاً.",
        "updates": ["message", "edited_message"], "build": build_welcome_guard,
        "fields": [
            {"key": "welcome_text", "label": "رسالة الترحيب ({name} = اسم العضو)", "type": "text", "max": 500},
            {"key": "block_links", "label": "حذف الروابط من غير المشرفين", "type": "bool"},
            {"key": "clean_service", "label": "حذف إشعارات الانضمام والمغادرة", "type": "bool"},
        ]},
    "contact": {
        "title": "📨 تواصل مع المالك", "desc": "يحوّل رسائل المستخدمين إليك وتردّ عليهم بـ Reply. الربط يبقى بعد إعادة التشغيل.",
        "updates": ["message"], "build": build_contact,
        "fields": [
            {"key": "owner_id", "label": "رقم حسابك (ID) — احصل عليه من @userinfobot", "type": "text", "required": True, "digits": True, "max": 20},
            {"key": "start_text", "label": "رسالة /start", "type": "text", "max": 500},
            {"key": "ack_text", "label": "تأكيد الاستلام (اختياري)", "type": "text", "max": 300},
        ]},
    "broadcast": {
        "title": "📢 إذاعة للمشتركين", "desc": "يجمع من يضغط /start ثم ترسل لهم جميعاً بأمر /broadcast (نص أو Reply على صورة/رسالة).",
        "updates": ["message"], "build": build_broadcast,
        "fields": [
            {"key": "owner_id", "label": "رقم حسابك (ID) — احصل عليه من @userinfobot", "type": "text", "required": True, "digits": True, "max": 20},
            {"key": "start_text", "label": "رسالة /start", "type": "text", "max": 500},
        ]},
}


def public_schema():
    return {k: {"title": v["title"], "desc": v["desc"], "fields": v["fields"]} for k, v in TEMPLATES.items()}


def clean_config(template: str, cfg: dict) -> dict:
    if template not in TEMPLATES:
        raise ValueError("قالب غير معروف")
    cfg, out = cfg or {}, {}
    for f in TEMPLATES[template]["fields"]:
        k, v = f["key"], cfg.get(f["key"])
        if f["type"] == "bool":
            out[k] = v is True
            continue
        out[k] = str(v if v is not None else "").strip()[: f.get("max", 2000)]
        if f.get("required") and not out[k]:
            raise ValueError(f"الحقل «{f['label']}» مطلوب")
        if f.get("digits") and out[k] and not re.fullmatch(r"\d{1,20}", out[k]):
            raise ValueError(f"الحقل «{f['label']}» يجب أن يكون أرقاماً فقط")
    if template == "autoreply" and len(parse_rules(out.get("rules"))) > 100:
        raise ValueError("الحد الأقصى 100 قاعدة")
    return out
