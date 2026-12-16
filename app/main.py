import asyncio
import hashlib
import hmac
import json
import re
import sqlite3
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from . import backup, config as C, db, templates
from .engine import Engine
from .ratelimit import Limiter
from .security import DUMMY, SESSION_KEY, check_pw, encrypt, fingerprint, hash_pw
from .tg import TG, NetError, TGError

USER_RE = re.compile(r"^[a-z0-9_]{3,32}$")
TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,50}$")
SAFE = {"GET", "HEAD", "OPTIONS"}

engine = Engine()
LOGIN = Limiter(8, 300)
REG_IP = Limiter(5, 3600)
REG_ALL = Limiter(40, 3600)


class S:
    ready = False
    mode = "starting"
    error = ""


# ───────────────────────── الإقلاع والإصلاح الذاتي ─────────────────────────
def ensure_admin():
    name, pw = C.ADMIN_USERNAME, C.ADMIN_PASSWORD
    if not name or not pw:
        print("[admin] تنبيه: ADMIN_USERNAME / ADMIN_PASSWORD غير مضبوطين — لا يوجد مشرف.", flush=True)
        return
    if not USER_RE.match(name) or len(pw) < 8:
        print("[admin] تنبيه: اسم المشرف غير صالح أو كلمة المرور أقل من 8 أحرف.", flush=True)
        return
    u = db.q("SELECT * FROM users WHERE username=?", (name,), one=True)
    fp = fingerprint(pw)
    if not u:
        db.q("INSERT INTO users(username,pw,is_admin,created) VALUES(?,?,1,?)", (name, hash_pw(pw), time.time()), write=True)
        db.meta_set("admin_fp", fp)
        return
    if not u["is_admin"]:
        db.q("UPDATE users SET is_admin=1 WHERE id=?", (u["id"],), write=True)
    if db.meta_get("admin_fp") != fp:  # تغيير ADMIN_PASSWORD في Secrets = استعادة كلمة مرور المشرف
        db.q("UPDATE users SET pw=?, sv=sv+1 WHERE id=?", (hash_pw(pw), u["id"]), write=True)
        db.meta_set("admin_fp", fp)


async def boot():
    delay = 5.0
    while True:
        try:
            res = await asyncio.to_thread(backup.restore_once)
            await asyncio.to_thread(db.init)
            await asyncio.to_thread(ensure_admin)
            S.ready, S.mode, S.error = True, "ready", ""
            print(f"[boot] جاهز (الاستعادة: {res})", flush=True)
            if res == "disabled":
                print("[boot] ⚠️ النسخ الاحتياطي غير مفعّل: ضع HF_TOKEN في Secrets وإلا ستضيع البيانات عند إعادة التشغيل.", flush=True)
            return
        except Exception as e:  # noqa: BLE001
            S.mode, S.error = "recovering", f"{type(e).__name__}: {str(e)[:120]}"
            print("[boot] فشل، إعادة المحاولة بعد", delay, "ث:", S.error, flush=True)
            await asyncio.sleep(delay)
            delay = min(300.0, delay * 2)


async def selfping():
    if not C.SPACE_HOST:
        return
    url = f"https://{C.SPACE_HOST}/health"
    while True:
        await asyncio.sleep(480)
        try:
            await engine.client.get(url, timeout=20)
        except Exception:  # noqa: BLE001
            pass


@asynccontextmanager
async def lifespan(app):
    await engine.open()
    tasks = [asyncio.create_task(x) for x in (boot(), backup.loop(), engine.supervisor(), selfping())]
    yield
    for t in tasks:
        t.cancel()
    await engine.shutdown()
    if S.ready:
        try:
            await asyncio.wait_for(asyncio.to_thread(backup.backup_now), 20)
        except Exception as e:  # noqa: BLE001
            print("[shutdown] final backup failed:", type(e).__name__, flush=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=SESSION_KEY, max_age=14 * 86400,
                   same_site="lax", https_only=C.COOKIE_SECURE, session_cookie="bh_session")

CSP = ("default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'self'")


@app.middleware("http")
async def guard(request: Request, call_next):
    p = request.url.path
    if p.startswith("/api/") and p != "/api/status" and not S.ready:
        return JSONResponse({"detail": "الخدمة قيد التجهيز/الاستعادة من النسخة الاحتياطية، حاول بعد قليل"}, 503)
    if request.method not in SAFE and request.headers.get("x-requested-with") != "fetch":
        return JSONResponse({"detail": "طلب مرفوض"}, 403)
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["Content-Security-Policy"] = CSP
    if p.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ───────────────────────── أدوات ─────────────────────────
def ip_of(request: Request) -> str:
    xs = [x.strip() for x in request.headers.get("x-forwarded-for", "").split(",") if x.strip()]
    n = C.TRUSTED_PROXIES
    if xs and n > 0 and len(xs) >= n:
        return xs[-n]
    return request.client.host if request.client else "?"


def registration_open() -> bool:
    v = db.meta_get("registration")
    return C.REGISTRATION_OPEN if v is None else v == "1"


def user(request: Request):
    uid = request.session.get("uid")
    u = db.q("SELECT * FROM users WHERE id=?", (uid,), one=True) if uid else None
    if not u or u["sv"] != request.session.get("sv"):
        request.session.clear()
        raise HTTPException(401, "سجّل الدخول")
    return u


def admin(u=Depends(user)):
    if not u["is_admin"]:
        raise HTTPException(403, "للمشرف فقط")
    return u


def own(bot_id: int, u):
    b = db.q("SELECT * FROM bots WHERE id=?", (bot_id,), one=True)
    if not b or (b["user_id"] != u["id"] and not u["is_admin"]):
        raise HTTPException(404, "البوت غير موجود")
    return b


def bot_out(b, with_owner=False):
    d = {"id": b["id"], "name": b["name"], "username": b["username"], "template": b["template"],
         "config": json.loads(b["config"]), "status": engine.status(b), "error": b["last_error"]}
    if with_owner:
        d["owner"] = b["owner"]
    return d


async def check_token(token: str) -> dict:
    if not TOKEN_RE.match(token):
        raise HTTPException(400, "شكل التوكن غير صحيح (انسخه كاملاً من @BotFather)")
    try:
        return await TG(engine.client, token).call("getMe")
    except TGError as e:
        raise HTTPException(400, "التوكن مرفوض من تليجرام" if e.code == 401 else f"خطأ تليجرام: {e.desc[:80]}")
    except NetError:
        raise HTTPException(502, "تعذر الاتصال بتليجرام الآن، حاول بعد قليل")


def thash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AuthIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)
    invite: str = Field("", max_length=128)


class PwIn(BaseModel):
    old: str = Field(max_length=256)
    new: str = Field(max_length=256)


class BotIn(BaseModel):
    name: str = Field(max_length=80)
    template: str = Field(max_length=32)
    token: str = Field(max_length=120)
    config: dict = {}


class EditIn(BaseModel):
    name: str | None = Field(None, max_length=80)
    token: str | None = Field(None, max_length=120)
    config: dict = {}


class RegIn(BaseModel):
    open: bool


# ───────────────────────── عام ─────────────────────────
@app.get("/health")
def health():
    return {"ok": True, "ready": S.ready, "mode": S.mode, "running": engine.running_count()}


@app.get("/api/status")
def status():
    ok = S.ready
    return {"ready": ok, "mode": S.mode,
            "registration_open": registration_open() if ok else True,
            "needs_invite": bool(C.INVITE_CODE)}


@app.get("/api/templates")
def get_templates(u=Depends(user)):
    return templates.public_schema()


# ───────────────────────── الحساب ─────────────────────────
@app.post("/api/register")
def register(d: AuthIn, request: Request):
    ip = ip_of(request)
    if not (REG_IP.allowed(ip) and REG_ALL.allowed("all")):
        raise HTTPException(429, "محاولات تسجيل كثيرة، حاول لاحقاً")
    REG_IP.hit(ip)
    REG_ALL.hit("all")
    if not registration_open():
        raise HTTPException(403, "التسجيل مغلق حالياً")
    if C.INVITE_CODE and not hmac.compare_digest(d.invite.encode(), C.INVITE_CODE.encode()):
        raise HTTPException(403, "كود الدعوة غير صحيح")
    name = d.username.strip().lower()
    if not USER_RE.match(name):
        raise HTTPException(400, "اسم المستخدم: 3-32 حرفاً إنجليزياً/أرقام/_")
    if name == C.ADMIN_USERNAME:
        raise HTTPException(400, "هذا الاسم محجوز")
    if len(d.password) < 8:
        raise HTTPException(400, "كلمة المرور 8 أحرف على الأقل")
    try:
        uid = db.q("INSERT INTO users(username,pw,is_admin,created) VALUES(?,?,0,?)",
                   (name, hash_pw(d.password), time.time()), write=True)
    except sqlite3.IntegrityError:
        raise HTTPException(400, "اسم المستخدم مستخدم")
    request.session.update({"uid": uid, "sv": 0})
    return {"ok": True}


@app.post("/api/login")
def login(d: AuthIn, request: Request):
    name = d.username.strip().lower()
    keys = (f"ip:{ip_of(request)}", f"u:{name}")
    if not all(LOGIN.allowed(k) for k in keys):
        raise HTTPException(429, "محاولات كثيرة، انتظر 5 دقائق")
    u = db.q("SELECT * FROM users WHERE username=?", (name,), one=True)
    ok = check_pw(d.password, u["pw"] if u else DUMMY)
    if not (u and ok):
        for k in keys:
            LOGIN.hit(k)
        raise HTTPException(401, "بيانات الدخول غير صحيحة")
    for k in keys:
        LOGIN.reset(k)
    request.session.clear()
    request.session.update({"uid": u["id"], "sv": u["sv"]})
    return {"ok": True}


@app.post("/api/logout")
def logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.get("/api/me")
def me(u=Depends(user)):
    return {"username": u["username"], "is_admin": bool(u["is_admin"]), "max_bots": C.MAX_BOTS_PER_USER}


@app.post("/api/password")
def change_pw(d: PwIn, request: Request, u=Depends(user)):
    if not check_pw(d.old, u["pw"]):
        raise HTTPException(400, "كلمة المرور الحالية غير صحيحة")
    if len(d.new) < 8:
        raise HTTPException(400, "كلمة المرور الجديدة 8 أحرف على الأقل")
    db.q("UPDATE users SET pw=?, sv=sv+1 WHERE id=?", (hash_pw(d.new), u["id"]), write=True)
    request.session["sv"] = u["sv"] + 1  # يُنهي بقية الجلسات ويُبقي هذه
    return {"ok": True}


# ───────────────────────── البوتات ─────────────────────────
@app.get("/api/bots")
def list_bots(u=Depends(user)):
    rows = db.q("SELECT * FROM bots WHERE user_id=? ORDER BY id", (u["id"],))
    return [bot_out(b) for b in rows]


@app.post("/api/bots")
async def create_bot(d: BotIn, u=Depends(user)):
    token, name = d.token.strip(), d.name.strip()[:40] or "بوت"
    try:
        cfg = templates.clean_config(d.template, d.config)
    except ValueError as e:
        raise HTTPException(400, str(e))
    mine = (await asyncio.to_thread(db.q, "SELECT COUNT(*) c FROM bots WHERE user_id=?", (u["id"],), True))["c"]
    total = (await asyncio.to_thread(db.q, "SELECT COUNT(*) c FROM bots", (), True))["c"]
    if mine >= C.MAX_BOTS_PER_USER and not u["is_admin"]:
        raise HTTPException(400, f"الحد الأقصى {C.MAX_BOTS_PER_USER} بوتات لكل حساب")
    if total >= C.MAX_TOTAL_BOTS:
        raise HTTPException(400, "الاستضافة ممتلئة حالياً")
    info = await check_token(token)
    try:
        bid = await asyncio.to_thread(
            db.q, "INSERT INTO bots(user_id,name,username,template,token_enc,token_hash,config,desired,created) "
                  "VALUES(?,?,?,?,?,?,?,'running',?)",
            (u["id"], name, info.get("username", ""), d.template, encrypt(token), thash(token),
             json.dumps(cfg, ensure_ascii=False), time.time()), False, True)
    except sqlite3.IntegrityError:
        raise HTTPException(400, "هذا التوكن مضاف مسبقاً")
    await engine.sync()
    return {"id": bid}


@app.put("/api/bots/{bot_id}")
async def edit_bot(bot_id: int, d: EditIn, u=Depends(user)):
    b = own(bot_id, u)
    try:
        cfg = templates.clean_config(b["template"], d.config)
    except ValueError as e:
        raise HTTPException(400, str(e))
    name = (d.name or b["name"]).strip()[:40] or b["name"]
    if d.token and d.token.strip():
        token = d.token.strip()
        info = await check_token(token)
        try:
            await asyncio.to_thread(
                db.q, "UPDATE bots SET name=?, config=?, token_enc=?, token_hash=?, username=?, "
                      "last_error='', desired='running' WHERE id=?",
                (name, json.dumps(cfg, ensure_ascii=False), encrypt(token), thash(token),
                 info.get("username", ""), bot_id), False, True)
        except sqlite3.IntegrityError:
            raise HTTPException(400, "هذا التوكن مضاف مسبقاً")
    else:
        await asyncio.to_thread(db.q, "UPDATE bots SET name=?, config=? WHERE id=?",
                                (name, json.dumps(cfg, ensure_ascii=False), bot_id), False, True)
    await engine.sync()
    return {"ok": True}


@app.post("/api/bots/{bot_id}/{action}")
async def control(bot_id: int, action: str, u=Depends(user)):
    own(bot_id, u)
    if action == "stop":
        await asyncio.to_thread(db.q, "UPDATE bots SET desired='stopped' WHERE id=?", (bot_id,), False, True)
        await engine.sync()
    elif action == "start":
        await asyncio.to_thread(db.q, "UPDATE bots SET desired='running', last_error='' WHERE id=?", (bot_id,), False, True)
        await engine.restart(bot_id)
    elif action == "restart":
        await asyncio.to_thread(db.q, "UPDATE bots SET desired='running', last_error='' WHERE id=?", (bot_id,), False, True)
        await engine.restart(bot_id)
    else:
        raise HTTPException(400, "إجراء غير معروف")
    return {"ok": True}


@app.delete("/api/bots/{bot_id}")
async def delete_bot(bot_id: int, u=Depends(user)):
    own(bot_id, u)
    await asyncio.to_thread(db.q, "DELETE FROM bots WHERE id=?", (bot_id,), False, True)
    await engine.sync()
    return {"ok": True}


@app.get("/api/bots/{bot_id}/logs")
def bot_logs(bot_id: int, u=Depends(user)):
    own(bot_id, u)
    return {"logs": engine.logs(bot_id)}


# ───────────────────────── الإدارة ─────────────────────────
@app.get("/api/admin/overview")
def overview(u=Depends(admin)):
    users = db.q("SELECT u.id,u.username,u.is_admin,"
                 "(SELECT COUNT(*) FROM bots WHERE user_id=u.id) bots FROM users u ORDER BY u.id")
    bots = db.q("SELECT b.*, u.username owner FROM bots b JOIN users u ON u.id=b.user_id ORDER BY b.id")
    return {"users": [dict(x) for x in users], "bots": [bot_out(b, True) for b in bots],
            "running": engine.running_count(), "registration": registration_open(),
            "backup": {"enabled": backup.enabled(), "last_ok": backup.STATE["last_ok"],
                       "last_error": backup.STATE["last_error"]}}


@app.delete("/api/admin/users/{uid}")
async def delete_user(uid: int, u=Depends(admin)):
    if uid == u["id"]:
        raise HTTPException(400, "لا يمكنك حذف حسابك")
    await asyncio.to_thread(db.q, "DELETE FROM users WHERE id=?", (uid,), False, True)
    await engine.sync()
    return {"ok": True}


@app.post("/api/admin/registration")
def set_registration(d: RegIn, u=Depends(admin)):
    db.meta_set("registration", "1" if d.open else "0")
    return {"ok": True}


@app.post("/api/admin/backup")
async def force_backup(u=Depends(admin)):
    try:
        ok = await asyncio.to_thread(backup.backup_now)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"فشل النسخ: {type(e).__name__}")
    return {"ok": ok}


# ───────────────────────── الواجهة ─────────────────────────
app.mount("/static", StaticFiles(directory=str(C.BASE_DIR / "static")), name="static")


@app.get("/")
def index():
    return FileResponse(C.BASE_DIR / "static" / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)
