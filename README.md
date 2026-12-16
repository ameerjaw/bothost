# 🤖 BotHost v2 — استضافة بوتات تليجرام (مجانية وتصلح نفسها)

يعمل على أي منصة تشغّل Docker (جُهّز لـ Render). ملاحظة: Hugging Face صار يطلب خطة مدفوعة لـ Docker Spaces،
لكن **Datasets** عندهم ما زالت مجانية، وهي مكان النسخ الاحتياطي هنا.

## النشر على Render
1. أنشئ حساباً في github.com وحساباً في huggingface.co (مجاني) وتوكن **Write** من huggingface.co/settings/tokens.
2. أنشئ مستودعاً **Private** جديداً في GitHub باسم `bothost` وارفع محتوى هذا المجلد إليه.
3. في render.com سجّل بحساب GitHub ← **New +** ← **Web Service** ← اختر المستودع.
4. اضبط: **Language = Docker**، **Instance Type = Free**، ثم أضف **Environment Variables**:

| الاسم | القيمة |
|---|---|
| `HF_TOKEN` | توكن Hugging Face |
| `ADMIN_USERNAME` | اسم المشرف (إنجليزي صغير) |
| `ADMIN_PASSWORD` | كلمة مرور المشرف (8+) |

5. اضغط **Deploy**. انتظر حتى تظهر **Live** وافتح الرابط `https://اسمك.onrender.com`.
6. **حتى لا ينام:** أنشئ مراقباً مجانياً (UptimeRobot أو cron-job.org) يفتح `https://اسمك.onrender.com/health` كل 5 دقائق.

## الإصلاح الذاتي
إعادة محاولة تلقائية للشبكة وتليجرام، إعادة تشغيل البوت المنهار أو المعلّق، استعادة القاعدة من الـ Dataset عند كل إقلاع
(ولا يُرفع شيء قبل نجاح الاستعادة)، نسخ يومية (آخر 7)، توكن ملغى يوقف البوت مع سبب واضح،
ونسيان كلمة المشرف: غيّر `ADMIN_PASSWORD` وأعد النشر.

## إعدادات اختيارية
`INVITE_CODE` · `REGISTRATION_OPEN=0` · `MAX_BOTS_PER_USER` (3) · `MAX_TOTAL_BOTS` (100) · `SECRET_KEY` (لفصل المفتاح عن البيانات).

## ملاحظات
- بدون `HF_TOKEN` تضيع البيانات عند كل إعادة تشغيل (القرص مؤقت).
- الاختبارات: `python -m unittest discover -s tests -v`
