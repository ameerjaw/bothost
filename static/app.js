"use strict";
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const LBL = {running:"يعمل", starting:"يبدأ…", stopped:"متوقف", error:"خطأ"};
let TPL = {}, ME = null, ST = {}, BOTS = [], mode = "login", tab = "bots", editing = null, logId = null, timer = null;

async function api(path, method = "GET", body) {
  const r = await fetch("/api" + path, {method, headers: {"Content-Type": "application/json", "X-Requested-With": "fetch"},
    body: body ? JSON.stringify(body) : undefined, credentials: "same-origin"});
  let d = {}; try { d = await r.json(); } catch (e) {}
  if (!r.ok) { const m = typeof d.detail === "string" ? d.detail : "تحقق من المدخلات"; const e = new Error(m); e.status = r.status; throw e; }
  return d;
}
const ago = t => { if (!t) return "لم يتم بعد"; const m = Math.round((Date.now()/1000 - t)/60); return m < 1 ? "الآن" : m < 60 ? `قبل ${m} د` : `قبل ${Math.round(m/60)} س`; };

function banner(msg) { const b = $("#banner"); b.textContent = msg || ""; b.classList.toggle("hide", !msg); }
function iframeNotice() {
  if (window.top !== window.self) {
    const b = $("#banner"); b.classList.remove("hide");
    b.innerHTML = `⚠️ افتح الموقع في صفحة مستقلة لتعمل الجلسة: <a target="_blank" rel="noopener" href="${esc(location.href)}">فتح</a>`;
    return true;
  } return false;
}

async function refreshStatus() {
  try { ST = await api("/status"); } catch (e) { banner("لا يوجد اتصال بالخادم…"); return false; }
  if (!ST.ready) { banner("⏳ الخدمة قيد التجهيز/الاستعادة من النسخة الاحتياطية… ستعمل تلقائياً"); return false; }
  if (!iframeNotice()) banner("");
  return true;
}

function showAuth() {
  $("#auth").classList.remove("hide"); $("#dash").classList.add("hide");
  ["#pwBtn", "#outBtn"].forEach(s => $(s).classList.add("hide")); $("#who").textContent = "";
  const reg = mode === "register";
  $("#authTitle").textContent = reg ? "إنشاء حساب" : "تسجيل الدخول";
  $("#go").textContent = reg ? "تسجيل" : "دخول";
  $("#swap").textContent = reg ? "لديك حساب؟ ادخل" : "ليس لديك حساب؟ سجّل";
  $("#swap").classList.toggle("hide", !reg && ST.registration_open === false);
  $("#inviteBox").classList.toggle("hide", !(reg && ST.needs_invite));
}

async function enter() {
  try { ME = await api("/me"); } catch (e) { return showAuth(); }
  TPL = await api("/templates");
  $("#auth").classList.add("hide"); $("#dash").classList.remove("hide");
  ["#pwBtn", "#outBtn"].forEach(s => $(s).classList.remove("hide"));
  $("#who").textContent = ME.username; $("#adminTab").classList.toggle("hide", !ME.is_admin);
  load(); clearInterval(timer); timer = setInterval(() => { if (!$("#dlg").open && !$("#pwDlg").open) load(); }, 5000);
}

async function load() {
  if (!(await refreshStatus())) return;
  try {
    if (tab === "bots") { BOTS = await api("/bots"); renderBots(); } else await renderAdmin();
    if (logId && $("#logDlg").open) { const d = await api(`/bots/${logId}/logs`); $("#logs").textContent = d.logs || "(لا سجل بعد)"; }
  } catch (e) { if (e.status === 401) { clearInterval(timer); showAuth(); } }
}

function botCard(b, admin) {
  const t = TPL[b.template]?.title || b.template;
  return `<div class="card" data-id="${b.id}">
    <div class="row"><b>${esc(b.name)}</b><span class="mut" dir="ltr">${b.username ? "@" + esc(b.username) : ""}</span><span class="sp"></span><span class="badge ${b.status}">${LBL[b.status]}</span></div>
    <div class="mut">${esc(t)}${admin ? " · " + esc(b.owner) : ""}</div>
    ${b.error ? `<div class="err">⚠️ ${esc(b.error)}</div>` : ""}
    <div class="row" style="margin-top:8px">
      ${b.status === "stopped" || b.status === "error" ? `<button data-a="start">▶ تشغيل</button>` : `<button class="s" data-a="stop">⏹ إيقاف</button>`}
      <button class="s" data-a="restart">↻</button>
      ${admin ? "" : `<button class="s" data-a="edit">⚙ تعديل</button>`}
      <button class="s" data-a="logs">📜 السجل</button>
      <button class="d" data-a="del">🗑</button>
    </div></div>`;
}
function renderBots() {
  $("#bots").innerHTML = BOTS.length ? BOTS.map(b => botCard(b)).join("") : `<div class="card mut">لا توجد بوتات بعد. اضغط «إضافة بوت».</div>`;
  $("#addBtn").classList.toggle("hide", BOTS.length >= ME.max_bots && !ME.is_admin);
}

async function renderAdmin() {
  const d = await api("/admin/overview");
  $("#adminView").innerHTML = `
  <div class="card"><b>الحالة</b>
    <div class="mut">المستخدمون: ${d.users.length} · البوتات العاملة: ${d.running}</div>
    <div class="mut">النسخ الاحتياطي: ${d.backup.enabled ? "آخر نسخة " + ago(d.backup.last_ok) : "⚠️ غير مفعّل (ضع HF_TOKEN)"}</div>
    ${d.backup.last_error ? `<div class="err">${esc(d.backup.last_error)}</div>` : ""}
    <div class="row" style="margin-top:8px"><button class="s" data-x="backup">نسخ احتياطي الآن</button>
    <button class="s" data-x="reg" data-open="${d.registration ? 0 : 1}">${d.registration ? "إغلاق التسجيل" : "فتح التسجيل"}</button></div></div>
  <div class="card"><b>المستخدمون</b>${d.users.map(u => `<div class="row item"><span>${esc(u.username)}${u.is_admin ? " 👑" : ""}</span><span class="mut">${u.bots} بوت</span><span class="sp"></span>${u.is_admin ? "" : `<button class="d" data-x="deluser" data-uid="${u.id}">حذف</button>`}</div>`).join("")}</div>
  <b>كل البوتات</b>${d.bots.map(b => botCard(b, true)).join("") || `<div class="card mut">لا شيء</div>`}`;
}

function fieldHTML(f, v) {
  const id = "f_" + f.key;
  if (f.type === "bool") return `<label><input type="checkbox" id="${id}" ${v ? "checked" : ""}>${esc(f.label)}</label>`;
  if (f.type === "textarea") return `<label>${esc(f.label)}</label><textarea id="${id}" placeholder="${esc(f.ph || "")}">${esc(v || "")}</textarea>`;
  return `<label>${esc(f.label)}</label><input id="${id}" value="${esc(v || "")}" ${f.digits ? 'inputmode="numeric" dir="ltr"' : ""}>`;
}
function tplFields(key, cfg) { return (TPL[key]?.fields || []).map(f => fieldHTML(f, cfg?.[f.key])).join(""); }
function readCfg(key) {
  const o = {}; (TPL[key]?.fields || []).forEach(f => { const el = $("#f_" + f.key); o[f.key] = f.type === "bool" ? el.checked : el.value; }); return o;
}

function openForm(bot) {
  editing = bot || null; $("#dErr").textContent = "";
  $("#dTitle").textContent = bot ? "تعديل البوت" : "إضافة بوت";
  const keys = Object.keys(TPL);
  $("#dBody").innerHTML = (bot ? "" : `<label>القالب</label><select id="tpl">${keys.map(k => `<option value="${k}">${esc(TPL[k].title)}</option>`).join("")}</select><div id="tplDesc" class="mut"></div>`) +
    `<label>اسم للبوت (لك فقط)</label><input id="bn" value="${esc(bot?.name || "")}">` +
    `<label>${bot ? "توكن جديد (اتركه فارغاً للإبقاء على الحالي)" : "التوكن من @BotFather"}</label><input id="tk" dir="ltr" autocomplete="off">` +
    `<div id="cf">${tplFields(bot ? bot.template : keys[0], bot?.config)}</div>`;
  const sel = $("#tpl");
  if (sel) { const upd = () => { $("#cf").innerHTML = tplFields(sel.value, {}); $("#tplDesc").textContent = TPL[sel.value].desc; }; sel.onchange = upd; upd(); }
  $("#dlg").showModal();
}
async function saveForm() {
  $("#dErr").textContent = "";
  try {
    const key = editing ? editing.template : $("#tpl").value, body = {name: $("#bn").value, token: $("#tk").value, config: readCfg(key)};
    if (editing) await api("/bots/" + editing.id, "PUT", body); else await api("/bots", "POST", {...body, template: key});
    $("#dlg").close(); load();
  } catch (e) { $("#dErr").textContent = e.message; }
}

document.addEventListener("click", async ev => {
  const a = ev.target.closest("[data-a]"), x = ev.target.closest("[data-x]"), t = ev.target.closest("[data-tab]");
  try {
    if (t) { tab = t.dataset.tab; document.querySelectorAll(".tabs button").forEach(b => b.classList.toggle("on", b === t));
      $("#botsView").classList.toggle("hide", tab !== "bots"); $("#adminView").classList.toggle("hide", tab !== "admin"); load(); }
    if (a) {
      const id = +a.closest("[data-id]").dataset.id, b = BOTS.find(z => z.id === id), act = a.dataset.a;
      if (act === "edit") return openForm(b);
      if (act === "logs") { logId = id; $("#logs").textContent = "..."; $("#logDlg").showModal(); return load(); }
      if (act === "del") { if (!confirm("حذف هذا البوت نهائياً؟")) return; await api("/bots/" + id, "DELETE"); }
      else await api(`/bots/${id}/${act}`, "POST");
      load();
    }
    if (x) {
      const k = x.dataset.x;
      if (k === "backup") { await api("/admin/backup", "POST"); alert("تم النسخ الاحتياطي"); }
      if (k === "reg") await api("/admin/registration", "POST", {open: x.dataset.open === "1"});
      if (k === "deluser") { if (!confirm("حذف المستخدم وكل بوتاته؟")) return; await api("/admin/users/" + x.dataset.uid, "DELETE"); }
      load();
    }
  } catch (e) { alert(e.message); }
});

$("#addBtn").onclick = () => openForm(null);
$("#dSave").onclick = saveForm; $("#dCancel").onclick = () => $("#dlg").close();
$("#logClose").onclick = () => { logId = null; $("#logDlg").close(); };
$("#pwBtn").onclick = () => { $("#pErr").textContent = ""; $("#pwDlg").showModal(); };
$("#pCancel").onclick = () => $("#pwDlg").close();
$("#pSave").onclick = async () => { try { await api("/password", "POST", {old: $("#po").value, new: $("#pn").value}); $("#pwDlg").close(); $("#po").value = $("#pn").value = ""; alert("تم تغيير كلمة المرور"); } catch (e) { $("#pErr").textContent = e.message; } };
$("#outBtn").onclick = async () => { await api("/logout", "POST"); clearInterval(timer); mode = "login"; showAuth(); };
$("#swap").onclick = e => { e.preventDefault(); mode = mode === "login" ? "register" : "login"; $("#err").textContent = ""; showAuth(); };
$("#go").onclick = async () => {
  $("#err").textContent = "";
  try { await api(mode === "register" ? "/register" : "/login", "POST", {username: $("#u").value, password: $("#p").value, invite: $("#inv").value}); $("#p").value = ""; enter(); }
  catch (e) { $("#err").textContent = e.message; }
};
$("#p").addEventListener("keydown", e => { if (e.key === "Enter") $("#go").click(); });

(async function boot() {
  if (await refreshStatus()) enter(); else { showAuth(); const w = setInterval(async () => { if (await refreshStatus()) { clearInterval(w); enter(); } }, 5000); }
})();
