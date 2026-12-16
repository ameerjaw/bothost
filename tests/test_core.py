"""اختبارات المنطق الأساسي بلا شبكة:  python -m unittest discover -s tests -v"""
import asyncio
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

TMP = tempfile.mkdtemp()
os.environ.update(DATA_DIR=TMP, SECRET_KEY="test-secret", HF_TOKEN="", BACKUP_REPO="")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import backup, db, engine as E, security, templates as T  # noqa: E402
from app.ratelimit import Limiter  # noqa: E402
from app.tg import NetError, TG, TGError, Unauthorized  # noqa: E402

db.init()
run = asyncio.run


class Fake:
    """TG وهمي: يسجل الاستدعاءات ويرجع نتائج جاهزة."""
    def __init__(self, script=None):
        self.calls, self.script, self.n = [], script or {}, 100

    async def call(self, method, **p):
        self.calls.append((method, p))
        if method == "getUpdates":
            await asyncio.sleep(0.01)   # الشبكة الحقيقية تنتظر
        r = self.script.get(method)
        if isinstance(r, list):
            r = r.pop(0) if r else []
        if isinstance(r, Exception):
            raise r
        if callable(r):
            return r(p)
        if method in ("forwardMessage", "sendMessage", "copyMessage"):
            self.n += 1
            return {"message_id": self.n}
        return r if r is not None else {}

    def sent(self, method="sendMessage"):
        return [p for m, p in self.calls if m == method]


def ctx(tg, cfg, bot_id=1):
    return T.Ctx(tg, cfg, bot_id, {"username": "x"}, lambda m: None, sleep=lambda s: asyncio.sleep(0))


def msg(text, cid=10, mid=1, **extra):
    m = {"message_id": mid, "chat": {"id": cid, "type": "private"}, "from": {"id": cid, "first_name": "A"}, "text": text}
    m.update(extra)
    return {"update_id": mid, "message": m}


def add_bot(uid=1, desired="running", token="123456:" + "A" * 35, tpl="autoreply", cfg="{}"):
    db.q("INSERT OR IGNORE INTO users(id,username,pw,created) VALUES(?,?,?,0)", (uid, f"u{uid}", "x"), write=True)
    return db.q("INSERT INTO bots(user_id,name,template,token_enc,token_hash,config,desired,created) VALUES(?,?,?,?,?,?,?,0)",
                (uid, "b", tpl, security.encrypt(token), token, cfg, desired), write=True)


class Security(unittest.TestCase):
    def test_pw_and_crypto(self):
        h = security.hash_pw("secret123")
        self.assertTrue(security.check_pw("secret123", h))
        self.assertFalse(security.check_pw("wrong", h))
        self.assertFalse(security.check_pw("x", "garbage"))
        self.assertEqual(security.decrypt(security.encrypt("tok")), "tok")
        with self.assertRaises(security.DecryptError):
            security.decrypt("not-a-token")

    def test_limiter(self):
        t = [0.0]
        l = Limiter(2, 10, clock=lambda: t[0])
        l.hit("a"); l.hit("a")
        self.assertFalse(l.allowed("a"))
        t[0] = 11
        self.assertTrue(l.allowed("a"))
        l.hit("a"); l.reset("a")
        self.assertTrue(l.allowed("a"))


class DB(unittest.TestCase):
    def test_cascade_and_flags(self):
        bid = add_bot(uid=5, token="5:" + "B" * 35)
        db.q("INSERT INTO subscribers VALUES(?,?,0)", (bid, 9), soft=True)
        self.assertTrue(db.soft_dirty)
        db.q("DELETE FROM users WHERE id=5", write=True)
        self.assertEqual(db.q("SELECT COUNT(*) c FROM subscribers WHERE bot_id=?", (bid,), one=True)["c"], 0)

    def test_integrity(self):
        self.assertTrue(db.integrity_ok(db.DB_PATH))
        bad = Path(TMP) / "bad.db"
        bad.write_bytes(b"not a database" * 50)
        self.assertFalse(db.integrity_ok(bad))
        self.assertFalse(db.integrity_ok(Path(TMP) / "missing.db"))


class Templates(unittest.TestCase):
    def test_rules_matching(self):
        rules = T.parse_rules("hi|hello => A\n*سعر => B\nمرحبا => C")
        hit = lambda s: next((r for rx, r in rules if rx.search(T.norm(s))), None)
        self.assertEqual(hit("Hi there"), "A")
        self.assertIsNone(hit("this is it"))          # "hi" ليست كلمة كاملة
        self.assertEqual(hit("اسعارك؟"), None)        # * تعني جزء من كلمة: "سعر" داخل "اسعار"؟ لا (ا س ع ا ر)
        self.assertEqual(hit("كم السعرر"), "B")
        self.assertEqual(hit("مَرحَبـاً"), "C")        # تشكيل + ألف مقصورة
        self.assertEqual(T.norm("أهلاً"), "اهلا")

    def test_clean_config(self):
        with self.assertRaises(ValueError):
            T.clean_config("contact", {})
        with self.assertRaises(ValueError):
            T.clean_config("contact", {"owner_id": "abc"})
        self.assertEqual(T.clean_config("contact", {"owner_id": " 123 "})["owner_id"], "123")
        with self.assertRaises(ValueError):
            T.clean_config("nope", {})

    def test_autoreply(self):
        tg = Fake()
        h = T.build_autoreply(ctx(tg, {"rules": "سلام => وعليكم السلام", "default_reply": "؟"}))
        run(h(msg("/start")))
        run(h(msg("السلام عليكم")))   # "السلام" ≠ "سلام" كلمة كاملة → رد افتراضي
        run(h(msg("سلام")))
        run(h(msg("سلام", **{"from": {"id": 1, "is_bot": True}})))
        texts = [p["text"] for p in tg.sent()]
        self.assertEqual(texts, ["أهلاً بك! 👋", "؟", "وعليكم السلام"])

    def test_welcome_guard(self):
        tg = Fake({"getChatMember": [{"status": "member"}, {"status": "administrator"}]})
        h = T.build_welcome_guard(ctx(tg, {"block_links": True, "clean_service": True}))
        g = lambda **k: {"update_id": 1, "message": dict({"message_id": 7, "chat": {"id": -1, "type": "group"}, "from": {"id": 3}}, **k)}
        run(h(g(text="زوروا https://x.com")))
        run(h(g(text="خفي", entities=[{"type": "text_link"}])))   # مشرف (الاستدعاء الثاني من getChatMember مخزّن للمستخدم نفسه)
        run(h(g(new_chat_members=[{"first_name": "Ali"}])))
        run(h({"update_id": 2, "edited_message": g(text="t.me/abc")["message"]}))
        deleted = len(tg.sent("deleteMessage"))
        self.assertEqual(deleted, 4)   # رابط + رابط مخفي + إشعار انضمام + رسالة معدلة (نفس المستخدم، الكاش: غير مشرف)
        self.assertTrue(any("Ali" in p["text"] for p in tg.sent()))

    def test_contact_roundtrip_persists(self):
        bid = add_bot(uid=6, token="6:" + "C" * 35, tpl="contact")
        tg = Fake()
        h = T.build_contact(ctx(tg, {"owner_id": "999", "ack_text": "ok"}, bid))
        run(h(msg("hello", cid=50, mid=5)))
        fw_id = db.q("SELECT msg_id FROM contact_map WHERE bot_id=?", (bid,), one=True)["msg_id"]
        h2 = T.build_contact(ctx(tg, {"owner_id": "999"}, bid))   # «إعادة تشغيل»: معالج جديد، نفس DB
        run(h2(msg("reply", cid=999, mid=9, reply_to_message={"message_id": fw_id})))
        cp = tg.sent("copyMessage")
        self.assertEqual(cp[0]["chat_id"], 50)

    def test_broadcast(self):
        bid = add_bot(uid=7, token="7:" + "D" * 35, tpl="broadcast")
        tg = Fake({"copyMessage": [None, TGError(403, "blocked"), None]})
        h = T.build_broadcast(ctx(tg, {"owner_id": "1"}, bid))
        for cid in (11, 12, 13):
            run(h(msg("/start", cid=cid)))

        async def go():
            await h(msg("/broadcast", cid=1, mid=20, reply_to_message={"message_id": 20}))
            await asyncio.sleep(0.3)
        run(go())
        self.assertEqual(db.q("SELECT COUNT(*) c FROM subscribers WHERE bot_id=?", (bid,), one=True)["c"], 2)  # المحظور أُزيل
        self.assertTrue(any("وصلت 2" in p["text"] for p in tg.sent() if p["chat_id"] == 1))


class TGClient(unittest.TestCase):
    def test_429_retry_and_401(self):
        class R:
            def __init__(s, d, c=200): s.d, s.status_code = d, c
            def json(s): return s.d
        seq = [R({"ok": False, "error_code": 429, "parameters": {"retry_after": 1}}, 429), R({"ok": True, "result": 5})]

        class C:
            async def post(s, *a, **k): return seq.pop(0)
        sl = []
        async def fake_sleep(x): sl.append(x)
        self.assertEqual(run(TG(C(), "t", sleep=fake_sleep).call("m")), 5)
        self.assertEqual(sl, [2])

        class C2:
            async def post(s, *a, **k): return R({"ok": False, "error_code": 401, "description": "Unauthorized"}, 401)
        with self.assertRaises(Unauthorized):
            run(TG(C2(), "t").call("m"))

        class C3:
            async def post(s, *a, **k): raise ValueError("https://api.telegram.org/botSECRET/x")
        with self.assertRaises(NetError) as cm:
            run(TG(C3(), "t").call("m"))
        self.assertNotIn("SECRET", str(cm.exception))


class Engine(unittest.TestCase):
    def test_unauthorized_stops_bot_with_reason(self):
        bid = add_bot(uid=8, token="8:" + "E" * 35)
        fake = Fake({"getMe": {"username": "bot8"}, "getUpdates": Unauthorized(401, "x")})
        async def go():
            eng = E.Engine(tg_factory=lambda t: fake, sleep=lambda s: asyncio.sleep(0))
            await eng.sync(); await asyncio.sleep(0.2); await eng.sync()
            return eng
        eng = run(go())
        row = db.q("SELECT * FROM bots WHERE id=?", (bid,), one=True)
        self.assertEqual(row["desired"], "stopped")
        self.assertIn("التوكن", row["last_error"])
        self.assertEqual(eng.status(row), "error")

    def test_recovers_from_network_errors_and_stops_cleanly(self):
        bid = add_bot(uid=9, token="9:" + "F" * 35)
        fake = Fake({"getMe": {"username": "bot9"}, "getUpdates": [NetError("x"), TGError(409, "conflict"),
                     [{"update_id": 1, "message": msg("سلام")["message"]}]]})
        async def go():
            eng = E.Engine(tg_factory=lambda t: fake, sleep=lambda s: asyncio.sleep(0))
            await eng.sync(); await asyncio.sleep(0.3)
            st = eng.status(db.q("SELECT * FROM bots WHERE id=?", (bid,), one=True))
            db.q("UPDATE bots SET desired='stopped' WHERE id=?", (bid,), write=True)
            await eng.sync()
            return eng, st
        eng, st = run(go())
        self.assertEqual(st, "running")
        self.assertFalse(eng.runners[bid].alive())

    def test_crash_is_restarted_with_backoff(self):
        bid = add_bot(uid=10, token="10:" + "G" * 35)
        calls = {"n": 0}
        class Boom(Fake):
            async def call(s, method, **p):
                if method == "getMe":
                    calls["n"] += 1
                    raise RuntimeError("boom")
                return await super().call(method, **p)
        async def go():
            eng = E.Engine(tg_factory=lambda t: Boom(), sleep=lambda s: asyncio.sleep(0))
            await eng.sync(); await asyncio.sleep(0.1)
            await eng.sync()   # يلتقط الانهيار ويجدول إعادة (بتأخير)
            r = eng.runners[bid]
            return r.fails, r.next_start > 0
        fails, scheduled = run(go())
        self.assertEqual(calls["n"], 1)
        self.assertEqual(fails, 1)
        self.assertTrue(scheduled)


class Backup(unittest.TestCase):
    """استعادة آمنة: عطل شبكة ≠ «لا توجد نسخة»."""
    def setUp(self):
        class Entry(Exception): pass
        class Local(Entry): pass
        class Repo(Exception): pass
        self.Entry, self.Local, self.Repo = Entry, Local, Repo
        errs = types.ModuleType("huggingface_hub.errors")
        errs.EntryNotFoundError, errs.LocalEntryNotFoundError, errs.RepositoryNotFoundError = Entry, Local, Repo
        self.hub = types.ModuleType("huggingface_hub")
        self.hub.errors = errs
        self.files = {}
        outer = self

        def dl(repo_id, filename, repo_type, token, local_dir, force_download):
            v = outer.files.get(filename)
            if isinstance(v, Exception):
                raise v
            if v is None:
                raise Entry("missing")
            p = Path(local_dir) / filename.replace("/", "_")
            p.write_bytes(v)
            return str(p)

        class Api:
            def __init__(s, token=None): pass
            def list_repo_files(s, repo, repo_type): return list(outer.files)
        self.hub.hf_hub_download, self.hub.HfApi = dl, Api
        self.mods = mock.patch.dict(sys.modules, {"huggingface_hub": self.hub, "huggingface_hub.errors": errs})
        self.mods.start()
        self.p = [mock.patch.object(backup, "HF_TOKEN", "t"), mock.patch.object(backup, "BACKUP_REPO", "u/r"),
                  mock.patch.object(backup, "DB_PATH", Path(TMP) / "restore-test.db")]
        for p in self.p: p.start()
        backup.DB_PATH.unlink(missing_ok=True)
        good = Path(TMP) / "good.db"; good.unlink(missing_ok=True)
        import shutil; shutil.copyfile(db.DB_PATH, good)
        self.good = good.read_bytes()

    def tearDown(self):
        for p in self.p: p.stop()
        self.mods.stop()

    def test_network_failure_blocks_upload(self):
        self.files["app.db"] = self.Local("offline")
        with self.assertRaises(Exception):
            backup.restore_once()
        self.assertFalse(backup.STATE["can_upload"])

    def test_fresh_start_allows_upload(self):
        self.assertEqual(backup.restore_once(), "none")
        self.assertTrue(backup.STATE["can_upload"])

    def test_restore_main(self):
        self.files["app.db"] = self.good
        self.assertEqual(backup.restore_once(), "restored")
        self.assertTrue(db.integrity_ok(backup.DB_PATH))

    def test_corrupt_main_falls_back_to_snapshot(self):
        self.files["app.db"] = b"corrupt" * 100
        self.files["snapshots/app-20260101.db"] = self.good
        self.assertEqual(backup.restore_once(), "restored")

    def test_all_corrupt_never_starts_empty(self):
        self.files["app.db"] = b"corrupt" * 100
        with self.assertRaises(RuntimeError):
            backup.restore_once()
        self.assertFalse(backup.STATE["can_upload"])


if __name__ == "__main__":
    unittest.main()
