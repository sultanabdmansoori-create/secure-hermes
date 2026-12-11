const I18N = {
  en: { tagline: "Mask locally · reason globally", new: "New chat", search: "Search", chats: "Chats", library: "Library",
    recent: "Recent", temporary: "Temporary", sovereign: "Sovereign", dropHere: "Drop files to attach",
    morning: "Good morning.", afternoon: "Good afternoon.", evening: "Good evening.", explore: "What would you like to explore?",
    placeholder: "What should I research or create?",
    hintAgent: "Agent reads your files and builds deliverables. Sensitive values are masked before any cloud model sees them.",
    hintChat: "Chat answers everyday questions directly. Sensitive values are masked before any cloud model sees them.",
    hintSov: "Sovereign is on, but no model runs on this device: the turn is refused unless the local lane has its own answer model. Nothing goes to the cloud lane.",
    hintSovDevice: "Sovereign is on: the model on this device answers; nothing leaves this machine.",
    sovTitle: "Sovereign: answer on this device only, never on the cloud lane. No model runs on this device now, so such a turn may be refused",
    sovTitleDevice: "Answer with the model on this device only: nothing leaves this machine",
    agent: "Agent", agentSub: "Research & deliverables", chat: "Chat", chatSub: "Everyday questions", files: "Files & sources",
    masking: "Masking · On", localOnly: "Local only", template: "Template", plain: "Plain", toSend: "to send", try: "Try",
    howBuilt: "How was this built?", sawCloud: "What the cloud model saw", sysPrompt: "Agent system prompt, as sent",
    copy: "Copy", download: "Download", copied: "Copied", libraryEmpty: "No files yet. Ask Hermes for a file (a memo, a table, a report) and it appears here.",
    all: "All", documents: "Documents", sheets: "Sheets", pdf: "PDF", files_: "files", reading: "Reading locally…",
    noAnswer: "No answer was produced for this turn. Please ask again.",
    masked: "masked", noMask: "nothing masked", localLane: "Local", cloudLane: "Cloud", ready: "Secure", notReady: "Check services",
    del: "Delete", noChats: "No chats yet", calls: "call(s)", restored: "Restored locally",
    restoredD: "Tokens in the answer were replaced with the original values on this machine; any calculations were done locally.",
    thinking: "Thinking…", working: "Working…", thoughtFor: "Thought for {s}", thought: "Thinking", steps: "step(s)" },
  ar: { tagline: "إخفاء محلي · تفكير عالمي", new: "محادثة جديدة", search: "بحث", chats: "المحادثات", library: "المكتبة",
    recent: "الأحدث", temporary: "مؤقتة", sovereign: "سيادي", dropHere: "أفلت الملفات لإرفاقها",
    morning: "صباح الخير.", afternoon: "مساء الخير.", evening: "مساء الخير.", explore: "ماذا تودّ أن تستكشف؟",
    placeholder: "ما الذي تريد أن أبحثه أو أُعدّه؟",
    hintAgent: "الوكيل يقرأ ملفاتك ويُعدّ المخرجات. تُخفى القيم الحساسة قبل أن يراها أي نموذج سحابي.",
    hintChat: "المحادثة تجيب مباشرة. تُخفى القيم الحساسة قبل أن يراها أي نموذج سحابي.",
    hintSov: "الوضع السيادي مفعّل، لكن لا يعمل نموذج على هذا الجهاز: يُرفض الطلب ما لم يكن للمسار المحلي نموذج إجابة خاص به. لا يُرسل شيء إلى المسار السحابي.",
    hintSovDevice: "الوضع السيادي مفعّل: يجيب النموذج على هذا الجهاز، ولا يغادر شيء هذا الجهاز.",
    sovTitle: "الوضع السيادي: الإجابة على هذا الجهاز فقط، وليس عبر المسار السحابي. لا يعمل نموذج على هذا الجهاز الآن، فقد يُرفض الطلب",
    sovTitleDevice: "الإجابة عبر النموذج على هذا الجهاز فقط: لا يغادر شيء هذا الجهاز",
    agent: "وكيل", agentSub: "بحث ومخرجات", chat: "محادثة", chatSub: "أسئلة يومية", files: "ملفات ومصادر",
    masking: "الإخفاء · مفعّل", localOnly: "محلي فقط", template: "القالب", plain: "نص", toSend: "للإرسال", try: "جرّب",
    howBuilt: "كيف أُعدّت هذه الإجابة؟", sawCloud: "ما رآه النموذج السحابي", sysPrompt: "تعليمات النظام كما أُرسلت",
    copy: "نسخ", download: "تنزيل", copied: "تم النسخ", libraryEmpty: "لا توجد ملفات بعد. اطلب من Hermes إعداد ملف (مذكرة أو جدول أو تقرير) ليظهر هنا.",
    all: "الكل", documents: "مستندات", sheets: "جداول", pdf: "PDF", files_: "ملفات", reading: "تُقرأ محلياً…",
    noAnswer: "لم تُنتَج إجابة لهذا الطلب. يُرجى السؤال مرة أخرى.",
    masked: "مُخفاة", noMask: "لا شيء مُخفى", localLane: "محلي", cloudLane: "سحابي", ready: "آمن", notReady: "تحقق من الخدمات",
    del: "حذف", noChats: "لا توجد محادثات", calls: "استدعاء", restored: "استُعيدت محلياً",
    restoredD: "استُبدلت الرموز في الإجابة بالقيم الأصلية على هذا الجهاز، وأُجريت أي حسابات محلياً.",
    thinking: "يفكّر…", working: "يعمل…", thoughtFor: "فكّر لمدة {s}", thought: "التفكير", steps: "خطوات" },
};
let lang = localStorage.getItem("sh.lang") || "en";
const t = (k) => (I18N[lang] && I18N[lang][k]) || I18N.en[k] || k;
const $ = (id) => document.getElementById(id);
const store = { load() { try { return JSON.parse(localStorage.getItem("sh.chats") || "[]"); } catch { return []; } },
                save(c) { try { localStorage.setItem("sh.chats", JSON.stringify(c.filter(x => !x.temporary))); } catch {} } };
let chats = store.load(), current = null, view = "chat", mode = localStorage.getItem("sh.mode") || "agent";
let sovereign = false, temporary = false, busy = false, pending = [], library = [], libTab = "all";
let deviceLane = false;  // the gateway answers Sovereign turns with a model on this device (ADR-33)

const ICON = {
  send: '<svg viewBox="0 0 24 24"><path d="M5 12h14M13 6l6 6-6 6"/></svg>',
  plus: '<svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>',
  shield: '<svg viewBox="0 0 24 24"><path d="M12 3l7 3v5c0 4.5-3 8.3-7 10-4-1.7-7-5.5-7-10V6z"/></svg>',
  file: '<svg viewBox="0 0 24 24"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/></svg>',
  img: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="M21 16l-5-5-9 9"/></svg>',
  sheet: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M9 4v16"/></svg>',
  db: '<svg viewBox="0 0 24 24"><ellipse cx="12" cy="6" rx="7" ry="3"/><path d="M5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3"/></svg>',
  media: '<svg viewBox="0 0 24 24"><path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/></svg>',
  x: '<svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg>',
  copy: '<svg viewBox="0 0 24 24"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg>',
  down: '<svg viewBox="0 0 24 24"><path d="M12 4v12M6 10l6 6 6-6M5 20h14"/></svg>',
  chev: '<svg viewBox="0 0 24 24"><path d="M6 9l6 6 6-6"/></svg>',
  trash: '<svg viewBox="0 0 24 24"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/></svg>',
  cpu: '<svg viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/></svg>',
};
const EXAMPLES = [
  ["Award memo", "Procurement · English", "Memo: The Coastal Development Authority awarded the contract for Operation Blue Falcon to Oryx Gate Facilities for AED 58,405,000, against Desert Pearl Systems at AED 61,200,000. Aisha Al Suwaidi, Director of Procurement, approved the award on 27 July 2027. Payments go to AE28 0358 7241 1347 0534 546.\n\nWhich vendor won, for how much, and how much cheaper was it? Put the comparison in a table."],
  ["مذكرة ترسية", "مشتريات · عربي", "مذكرة: منحت هيئة تطوير السواحل عقد مشروع السراب إلى أنظمة لؤلؤة الصحراء بقيمة 12,500,000 درهم. وافق على الترسية خالد الشامسي، مدير المشتريات، بتاريخ 3 مارس 2027. للتواصل: +971 50 447 8229.\n\nما الشركة التي فازت بالعقد، ومن وافق عليه؟"],
  ["Personal record", "Sensitive · Emirates ID", "Case record: Fatima Al Nuaimi (Emirates ID 784-1990-1234567-6) moved from the Office of Digital Services to the Emirate Water Planning Council on 5 May 2027. Draft a two-line transfer notice."],
  ["Secret briefing", "Not sent to the cloud lane", "SECRET\nThe evacuation drill for Saadiyat Island is on 12 June 2027. Summarise this in one sentence."],
  ["Public question", "Open · not masked", "What is the difference between a data controller and a data processor?"],
];

function esc(s) { return String(s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c])); }
function inline(s) {
  return s.replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
          .replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>")
          .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer" data-external>$1</a>');
}
function md(src) {  // escape first, then a small, safe Markdown subset
  const lines = esc(src).split("\n"); let out = "", list = null, i = 0;
  const close = () => { if (list) { out += `</${list}>`; list = null; } };
  const isSep = (l) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(l) || /^\s*\|\s*:?-{2,}/.test(l);
  const isRow = (l) => l.includes("|");
  while (i < lines.length) {
    const l = lines[i]; let m;
    if (/^```/.test(l)) { close(); let code = ""; i++; while (i < lines.length && !/^```/.test(lines[i])) code += lines[i++] + "\n"; out += `<pre><code>${code}</code></pre>`; i++; continue; }
    if (isRow(l) && i + 1 < lines.length && isSep(lines[i + 1])) {  // pipe tables, with or without outer pipes
      close(); const rows = [];
      while (i < lines.length && isRow(lines[i]) && lines[i].trim()) { if (!isSep(lines[i])) rows.push(lines[i].trim().replace(/^\||\|$/g, "").split("|").map(c => inline(c.trim()))); i++; }
      out += "<table><thead><tr>" + rows[0].map(c => `<th>${c}</th>`).join("") + "</tr></thead><tbody>" + rows.slice(1).map(r => "<tr>" + r.map(c => `<td>${c}</td>`).join("") + "</tr>").join("") + "</tbody></table>"; continue; }
    if ((m = l.match(/^(#{1,4})\s+(.*)/))) { close(); const n = Math.min(m[1].length, 3); out += `<h${n}>${inline(m[2])}</h${n}>`; }
    else if ((m = l.match(/^\s*[-*•]\s+(.*)/))) { if (list !== "ul") { close(); out += "<ul>"; list = "ul"; } out += `<li>${inline(m[1])}</li>`; }
    else if ((m = l.match(/^\s*\d+[.)]\s+(.*)/))) { if (list !== "ol") { close(); out += "<ol>"; list = "ol"; } out += `<li>${inline(m[1])}</li>`; }
    else if (!l.trim()) { close(); }
    else { close(); out += `<p>${inline(l)}</p>`; }
    i++;
  }
  close(); return out;
}
const tokens = (s) => esc(s).replace(/\[[A-Z]+_\d+\]/g, x => `<span class="tok">${x}</span>`);
const kindIcon = (k) => ({ image: ICON.img, xlsx: ICON.sheet, xls: ICON.sheet, ods: ICON.sheet, csv: ICON.sheet, parquet: ICON.sheet, sqlite: ICON.db, audio: ICON.media, video: ICON.media }[k] || ICON.file);
const LV = ["OPEN", "CONFIDENTIAL", "SENSITIVE", "SECRET"];
const lvName = (l) => l ? l.charAt(0) + l.slice(1).toLowerCase() : "";

function applyLang() {
  document.documentElement.lang = lang; document.documentElement.dir = lang === "ar" ? "rtl" : "ltr";
  document.querySelectorAll("[data-i18n]").forEach(el => el.textContent = t(el.dataset.i18n));
  document.querySelectorAll("[data-i18n-ph]").forEach(el => el.placeholder = t(el.dataset.i18nPh));
  $("langBtn").textContent = lang === "ar" ? "EN" : "ع";
  render();
}
function applyTheme() { const th = localStorage.getItem("sh.theme"); if (th) document.documentElement.dataset.theme = th; else delete document.documentElement.dataset.theme; }
$("langBtn").onclick = () => { lang = lang === "ar" ? "en" : "ar"; localStorage.setItem("sh.lang", lang); applyLang(); };
$("themeBtn").onclick = () => { const dark = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim() === "#161d27"; localStorage.setItem("sh.theme", dark ? "light" : "dark"); applyTheme(); };
$("menuBtn").onclick = () => $("side").classList.toggle("show");
$("sovBtn").onclick = () => { sovereign = !sovereign; $("sovBtn").classList.toggle("on", sovereign); renderDock(); };
$("tempBtn").onclick = () => { temporary = !temporary; $("tempBtn").classList.toggle("on", temporary); if (current && !current.messages.length) current.temporary = temporary; };
$("newChat").onclick = $("topNew").onclick = () => newChat();
$("navChats").onclick = () => { view = "chat"; render(); };
$("navLib").onclick = () => { view = "library"; loadLibrary().then(render); };
$("search").oninput = renderSidebar;

async function health() {
  try {
    const h = await (await fetch("/api/health")).json(); const g = h.gateway || {}, c = g.checks || {};
    const ok = h.hermes && g.ready && !c.kill_switch_tripped;
    const offline = g.mode === "offline-simulated";  // SH_OFFLINE=1: say so wherever the status shows
    $("statusDot").className = "dot " + (ok ? "ok" : "bad");
    $("statusText").textContent = (ok ? t("ready") : t("notReady")) + (offline ? " · OFFLINE: simulated models" : "");
    const row = (n, v) => `<div><span>${n}</span><b class="${v ? "" : "err"}">${v ? "✓" : "✕"}</b></div>`;
    $("statusTip").innerHTML = row("Hermes Agent", h.hermes) + row("Gateway", g.ready) + row("Name detector", c.ner)
      + row("Local-lane model", c.local_model) + ("device_model" in c ? row("On-device model (Sovereign)", c.device_model) : "")
      + row("Kill switch off", !c.kill_switch_tripped);
    if (deviceLane !== ("device_model" in c)) { deviceLane = "device_model" in c; renderDock(); }
  } catch { $("statusDot").className = "dot bad"; $("statusText").textContent = t("notReady"); }
}

function newChat() { current = { id: crypto.randomUUID(), title: "", created: Date.now(), messages: [], temporary }; pending = []; view = "chat"; render(); $("input")?.focus(); }
function openChat(id) { current = chats.find(c => c.id === id) || null; view = "chat"; pending = []; render(); }
function saveChat() {
  if (!current || current.temporary) return;
  if (!chats.includes(current)) chats.unshift(current);
  chats.sort((a, b) => (b.updated || b.created) - (a.updated || a.created)); store.save(chats); renderSidebar();
}
function renderSidebar() {
  const q = $("search").value.trim().toLowerCase();
  const list = chats.filter(c => !q || (c.title || "").toLowerCase().includes(q) || c.messages.some(m => (m.text || m.content || "").toLowerCase().includes(q)));
  $("chatCount").textContent = chats.length; $("libCount").textContent = library.length;
  $("navChats").classList.toggle("active", view === "chat"); $("navLib").classList.toggle("active", view === "library");
  $("chatlist").innerHTML = list.length ? list.map(c => `<div class="chatitem ${current && c.id === current.id ? "active" : ""}" data-id="${c.id}"><span dir="auto">${esc(c.title || "…")}</span><button class="del" data-del="${c.id}" title="${t("del")}">${ICON.trash}</button></div>`).join("")
    : `<div class="note" style="padding:6px 10px">${t("noChats")}</div>`;
  $("chatlist").querySelectorAll(".chatitem").forEach(el => el.onclick = (e) => { if (e.target.closest(".del")) return; openChat(el.dataset.id); });
  $("chatlist").querySelectorAll("[data-del]").forEach(b => b.onclick = () => { chats = chats.filter(c => c.id !== b.dataset.del); store.save(chats); if (current && current.id === b.dataset.del) newChat(); else renderSidebar(); });
}

function renderDock() {
  const home = (!current || !current.messages.length) && view === "chat";
  const host = home ? $("composerSlot") : $("dockWrap");
  $("dock").style.display = view === "chat" && !home ? "" : "none";
  if (!host) return;
  const keep = $("input") ? $("input").value : "";
  if (home) $("dockWrap").innerHTML = "";  // exactly one composer in the page at a time
  const hint = sovereign ? t(deviceLane ? "hintSovDevice" : "hintSov") : mode === "chat" ? t("hintChat") : t("hintAgent");
  $("sovBtn").title = t(deviceLane ? "sovTitleDevice" : "sovTitle");
  host.innerHTML = `<div class="composer">
    <div class="files" id="pendingFiles">${pending.map(fileChip).join("")}</div>
    <div class="row1"><textarea id="input" dir="auto" rows="1" placeholder="${t("placeholder")}"></textarea>
      <button class="send" id="send" title="Send">${ICON.send}</button></div>
    <div class="hint">${esc(hint)}</div>
    <div class="chips">
      <div class="seg"><button data-mode="agent" class="${mode === "agent" ? "on" : ""}"><b>${t("agent")}</b><small>${t("agentSub")}</small></button><button data-mode="chat" class="${mode === "chat" ? "on" : ""}"><b>${t("chat")}</b><small>${t("chatSub")}</small></button></div>
      <span class="sep"></span>
      <span class="chip static">${ICON.cpu}<span>${sovereign ? (deviceLane ? "On-device model · nothing leaves" : "No on-device model · refused") : "GPT-6.1 Sol · masked"}</span></span>
      <button class="chip" id="attachBtn">${ICON.plus}<span>${t("files")}</span></button>
      <span class="chip static teal" title="Names, IDs, accounts, amounts and dates are replaced with tokens before any cloud model sees them">${ICON.shield}<span>${sovereign ? t("localOnly") : t("masking")}</span></span>
      <span class="kbd">↵ ${t("toSend")}</span>
    </div></div>`;
  const ta = $("input"); ta.value = keep;
  const sync = () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, 220) + "px"; $("send").classList.toggle("ready", !!ta.value.trim() || pending.some(p => p.ok)); };
  ta.addEventListener("input", sync); sync();
  ta.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); } });
  ta.addEventListener("paste", e => { const files = [...(e.clipboardData?.files || [])]; if (files.length) { e.preventDefault(); upload(files); } });
  $("send").onclick = submit;
  $("attachBtn").onclick = () => $("filePick").click();
  host.querySelectorAll("[data-mode]").forEach(b => b.onclick = () => { mode = b.dataset.mode; localStorage.setItem("sh.mode", mode); renderDock(); });
  host.querySelectorAll("[data-rm]").forEach(b => b.onclick = () => { pending = pending.filter(p => p.key !== b.dataset.rm); renderDock(); });
}
function fileChip(f) {
  const sub = f.loading ? `<span>${t("reading")}</span>` : f.error ? `<span>${esc(f.error)}</span>`
    : `<span>${esc(f.kind_label || f.kind || "")}${f.pages ? " · " + f.pages + " " + esc(f.unit || "") : ""}${f.level ? " · " + lvName(f.level) : ""}</span>`;
  return `<div class="file ${f.error ? "err" : ""}">${f.loading ? '<div class="spin"></div>' : kindIcon(f.kind)}<div class="meta"><b dir="auto">${esc(f.name || "")}</b>${sub}</div>${f.rm === false ? "" : `<button class="x" data-rm="${f.key}">${ICON.x}</button>`}</div>`;
}
$("filePick").onchange = (e) => { upload([...e.target.files]); e.target.value = ""; };
async function upload(files) {
  const items = files.map(f => ({ key: crypto.randomUUID(), name: f.name, loading: true }));
  pending.push(...items); renderDock();
  const fd = new FormData(); files.forEach(f => fd.append("files", f, f.name));
  if (sovereign) fd.append("sovereign", "1");  // read on this device only, like the turn
  try {
    const res = await fetch("/api/upload", { method: "POST", body: fd });
    const data = await res.json(); if (!res.ok) throw new Error(data.detail || res.status);
    data.documents.forEach((d, i) => Object.assign(items[i], d.error ? { loading: false, error: d.error.message } : { ...d, loading: false, ok: true }));
  } catch (err) { items.forEach(it => Object.assign(it, { loading: false, error: String(err.message || err) })); }
  renderDock();
}
const mainEl = $("main");
["dragenter", "dragover"].forEach(ev => mainEl.addEventListener(ev, e => { if (e.dataTransfer?.types?.includes("Files")) { e.preventDefault(); $("drop").classList.add("show"); } }));
$("drop").addEventListener("dragleave", () => $("drop").classList.remove("show"));
$("drop").addEventListener("drop", e => { e.preventDefault(); $("drop").classList.remove("show"); upload([...e.dataTransfer.files]); });

function render() {
  renderSidebar();
  if (view === "library") { renderLibrary(); return; }
  if (!current) { current = { id: crypto.randomUUID(), title: "", created: Date.now(), messages: [], temporary }; }
  if (!current.messages.length) {
    const now = new Date(); const h = Number(new Intl.DateTimeFormat("en-GB", { hour: "numeric", hour12: false, timeZone: "Asia/Dubai" }).format(now));
    const fmt = new Intl.DateTimeFormat(lang === "ar" ? "ar-AE" : "en-GB", { weekday: "long", hour: "2-digit", minute: "2-digit", day: "numeric", month: "long", year: "numeric", timeZone: "Asia/Dubai" });
    $("view").innerHTML = `<div class="home"><div class="dateline">${esc(fmt.format(now))} GST</div>
      <h1 class="greet">${t(h < 12 ? "morning" : h < 18 ? "afternoon" : "evening")}</h1><p class="sub">${t("explore")}</p>
      <div id="composerSlot"></div>
      <div class="section-label" style="padding:22px 2px 6px">${t("try")}</div>
      <div class="cards">${EXAMPLES.map((e, i) => `<button class="card" data-ex="${i}"><b dir="auto">${esc(e[0])}</b><span dir="auto">${esc(e[1])}</span></button>`).join("")}</div></div>`;
    renderDock();
    $("view").querySelectorAll("[data-ex]").forEach(b => b.onclick = () => { $("input").value = EXAMPLES[b.dataset.ex][2]; $("input").dispatchEvent(new Event("input")); $("input").focus(); });
    return;
  }
  $("view").innerHTML = `<div class="thread" id="thread">${current.messages.map((m, i) => m.role === "user" ? userHTML(m) : asstHTML(m, i)).join("")}</div>`;
  bindAnswers(); renderDock(); $("scroll").scrollTop = $("scroll").scrollHeight;
}
function userHTML(m) { return `<div class="u" dir="auto">${(m.attachments || []).length ? `<div class="files">${m.attachments.map(a => fileChip({ ...a, rm: false })).join("")}</div>` : ""}${esc(m.text || "")}</div>`; }
function asstHTML(m, i) {
  const r = m.meta || {};
  const chips = r.level ? `<div class="chips"><span class="tag lv lv-${r.level}">${lvName(r.level).toUpperCase()}</span>
      <span class="tag ${r.lane}">${r.lane === "local" ? t("localLane") : t("cloudLane")} · ${esc(r.model || "")}</span>
      <span class="tag">${r.masked ? r.masked + " " + t("masked") : t("noMask")}</span>
      ${r.cost ? `<span class="tag">US$${r.cost.toFixed(4)}</span>` : ""}${r.secs ? `<span class="tag">${r.secs.toFixed(1)} s</span>` : ""}</div>` : "";
  const body = m.error ? `<div class="err">${esc(m.error)}</div>` : m.content ? `<div class="body" dir="auto">${md(m.content)}</div>` : m.streaming ? "" : `<div class="err">${esc(t("noAnswer"))}</div>`;
  const actions = m.content && !m.streaming ? `<div class="actions"><button class="pillbtn" data-copy="${i}">${ICON.copy}<span>${t("copy")}</span></button>
      ${(m.meta || {}).newFiles ? m.meta.newFiles.map(f => `<a class="pillbtn" href="${f.url}" download="${esc(f.name)}">${ICON.down}<span dir="auto">${esc(f.name)}</span></a>`).join("") : ""}</div>` : "";
  return `<div class="a" data-i="${i}">${chips}${thinkHTML(m)}${body}${actions}${traceHTML(m)}</div>`;
}
// The model's thinking and Hermes's tool steps, in order, as AIN shows them: live while the
// turn runs, then folded into "Thought for N s". The reasoning comes from the gateway, already
// restored on this machine; the steps come from Hermes's own tool-progress events.
const TOOL_NAMES = { read_file: ["Read file", "قراءة ملف"], write_file: ["Wrote file", "كتابة ملف"], patch: ["Edited file", "تعديل ملف"],
  search_files: ["Searched files", "بحث في الملفات"], todo: ["Planned the steps", "تخطيط الخطوات"],
  mcp_secure_docs_read_document: ["Read the document locally", "قراءة المستند محلياً"], mcp_secure_docs_list_documents: ["Listed the folder", "عرض محتوى المجلد"],
  mcp_secure_files_make_file: ["Made the file", "إنشاء الملف"], skill_view: ["Read the skill", "قراءة المهارة"],
  skills_list: ["Looked up skills", "البحث في المهارات"] };
function toolName(n) { const x = TOOL_NAMES[n]; return x ? x[lang === "ar" ? 1 : 0] : String(n || "tool").replace(/^mcp_[a-z0-9]+_/, "").replace(/_/g, " "); }
function fmtSecs(s) { s = Math.max(1, Math.round(s)); return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`; }
function thinkHTML(m) {
  const acts = m.activity || [], live = m.streaming && !m.content;
  if (!acts.length && !live) return "";
  const tools = acts.filter(a => a.kind === "tool");
  const label = live ? `<span class="live">${t(tools.some(a => a.status === "running") ? "working" : "thinking")}</span>`
    : (m.thoughtSecs ? t("thoughtFor").replace("{s}", fmtSecs(m.thoughtSecs)) : t("thought")) + (tools.length ? ` · ${tools.length} ${t("steps")}` : "");
  const items = acts.map(a => a.kind === "think" ? `<div class="th" dir="auto">${md(a.text || "")}</div>`
    : `<div class="ts"><span class="ic">${esc(a.emoji || "•")}</span><span>${esc(toolName(a.tool))}</span>${a.label && a.label !== a.tool ? `<span class="lb" dir="auto" title="${esc(a.label)}">${esc(a.label)}</span>` : ""}${a.status === "completed" ? '<span class="ok">✓</span>' : m.streaming ? '<span class="spin"></span>' : ""}</div>`).join("");
  const open = m.thinkOpen ?? live;
  return `<details class="think"${open ? " open" : ""}><summary>${label}${ICON.chev}</summary>${items ? `<div class="tl">${items}</div>` : ""}</details>`;
}
function paint(m) {  // re-draw one streaming answer in place
  const i = current ? current.messages.indexOf(m) : -1, el = i >= 0 && document.querySelector(`.a[data-i="${i}"]`);
  if (!el) return;
  const sc = $("scroll"), stick = sc.scrollHeight - sc.scrollTop - sc.clientHeight < 80;
  el.outerHTML = asstHTML(m, i); if (stick) sc.scrollTop = sc.scrollHeight;
}
document.addEventListener("click", e => {  // remember a fold/unfold so streaming re-draws keep it
  const sum = e.target.closest("details.think > summary"), a = sum && sum.closest(".a");
  if (a && current && current.messages[a.dataset.i]) current.messages[a.dataset.i].thinkOpen = !sum.parentElement.open;
});
// A link in an answer is shown after the gateway restored its tokens, so its address can hold a
// real value ("…?q=[PERSON_1]" becomes a name). Opening it sends that address to another site:
// ask first, showing the full address.
document.addEventListener("click", e => {
  const link = e.target.closest("a[data-external]");
  if (link && !confirm(`Open this external link?\n\n${link.href}\n\nEverything in the address, including any restored names or numbers, goes to that site.`)) e.preventDefault();
});
function traceHTML(m) {
  const r = m.meta || {}; if (!r.calls || !r.calls.length) return "";
  const steps = [];
  (r.attachments || []).forEach(a => steps.push(["", `Read ${a.name} locally`, `${a.kind_label || a.kind}${a.pages ? " · " + a.pages + " " + (a.unit || "") : ""}${a.label ? " · label " + lvName(a.label) + " (" + a.label_source + ")" : ""}${a.images_read ? " · " + a.images_read + " image(s) read by the local vision model" : ""}`]));
  r.calls.forEach((c, n) => {
    const local = (c.decision || "").startsWith("LOCAL") || (c.model || "").startsWith("local:");
    const spans = Object.entries(c.masked_spans || {}).map(([k, v]) => `${k}×${v}`).join(", ");
    const shown = (c.sent_to_cloud || []).filter(x => x.role !== "system"), sys = (c.sent_to_cloud || []).filter(x => x.role === "system");
    steps.push([local ? "local" : "", `Model call ${n + 1}: ${lvName(c.level)}, ${local ? "answered locally (" + (c.reason || "policy").replace(/_/g, " ") + ")" : "masked and sent to " + c.model}`,
      `level from ${c.level_source || "?"}${spans ? (local ? " · found " : " · masked ") + spans : ""}${c.input_tokens != null ? " · " + c.input_tokens + " in / " + c.output_tokens + " out tokens" : ""}${c.cost_usd ? " · US$" + c.cost_usd.toFixed(5) : ""}${c.duration_ms ? " · " + (c.duration_ms / 1000).toFixed(1) + " s" : ""}`,
      (shown.length ? `<details class="inner" open><summary>${t("sawCloud")}</summary><div class="masked" dir="auto">${shown.map(x => esc(x.role) + ": " + tokens(x.text)).join("\n\n")}</div></details>` : "")
      + (sys.length ? `<details class="inner"><summary>${t("sysPrompt")}</summary><div class="masked" dir="auto">${sys.map(x => tokens(x.text)).join("\n\n")}</div></details>` : "")]);
  });
  steps.push(["", t("restored"), t("restoredD")]);
  return `<details class="trace"><summary>${ICON.shield}${t("howBuilt")}<span style="margin-inline-start:auto">${r.calls.length} ${t("calls")}</span></summary><div class="steps">
    ${steps.map(s => `<div class="step"><span class="b ${s[0]}"></span><div><div class="t">${esc(s[1])}</div><div class="d">${esc(s[2])}</div>${s[3] || ""}</div></div>`).join("")}</div></details>`;
}
function bindAnswers() {
  document.querySelectorAll("[data-copy]").forEach(b => b.onclick = async () => { await navigator.clipboard.writeText(current.messages[b.dataset.copy].content); b.querySelector("span").textContent = t("copied"); });

}
async function loadLibrary() { try { library = (await (await fetch("/api/library")).json()).items || []; } catch { library = []; } }
function renderLibrary() {
  $("dock").style.display = "none";
  const groups = { documents: ["docx", "doc", "md", "txt", "html", "rtf", "odt"], sheets: ["xlsx", "xls", "csv", "tsv", "json"], pdf: ["pdf"] };
  const shown = library.filter(x => libTab === "all" || (groups[libTab] || []).includes(x.format));
  const count = (k) => k === "all" ? library.length : library.filter(x => (groups[k] || []).includes(x.format)).length;
  $("view").innerHTML = `<div class="lib"><h1>${t("library")}</h1><div class="bar"><span class="note">${library.length} ${t("files_")}</span></div>
    <div class="tabs">${["all", "documents", "sheets", "pdf"].map(k => `<button class="${k === libTab ? "on" : ""}" data-tab="${k}">${t(k)} ${count(k)}</button>`).join("")}</div>
    ${shown.length ? `<div class="grid">${shown.map(x => `<div class="tile"><a href="${x.url}" download="${esc(x.name)}" style="color:inherit;text-decoration:none"><div class="thumb ${x.format}">${["xlsx", "csv"].includes(x.format) ? ICON.sheet : ICON.file}</div>
      <div class="info"><b dir="auto" title="${esc(x.path)}">${esc(x.name)}</b><span>${esc(x.format)} · ${new Date(x.created_at * 1000).toLocaleDateString(lang === "ar" ? "ar-AE" : "en-GB", { day: "numeric", month: "short", year: "numeric" })}</span></div></a></div>`).join("")}</div>` : `<div class="empty">${t("libraryEmpty")}</div>`}</div>`;
  $("view").querySelectorAll("[data-tab]").forEach(b => b.onclick = () => { libTab = b.dataset.tab; renderLibrary(); });
}

async function submit() {
  if (busy) return;
  const ta = $("input"); const text = ta.value.trim(); const ready = pending.filter(p => p.ok);
  if ((!text && !ready.length) || pending.some(p => p.loading)) return;
  busy = true;
  const attachText = ready.map(p => p.text).join("\n\n");
  const content = attachText ? `${attachText}\n\n${text || "Please review the attached file(s)."}` : text;
  const userMsg = { role: "user", text, content, attachments: ready.map(({ text, ...meta }) => meta) };
  if (!current.messages.length) current.title = (text || ready[0]?.name || "Chat").split("\n").map(x => x.trim()).filter(Boolean).find(x => !/^(secret|confidential)$/i.test(x))?.slice(0, 60) || "Chat";
  current.messages.push(userMsg); pending = []; ta.value = "";
  const ans = { role: "assistant", content: "", streaming: true, meta: {} }; current.messages.push(ans);
  current.updated = Date.now(); saveChat(); render();
  const convId = current.id;  // the gateway keeps one session per chat (ADR-26)
  const history = current.messages.slice(0, -1).filter(m => !m.error && (m.role === "user" || m.content)).map(m => ({ role: m.role, content: m.content }));
  let started = Date.now() / 1000; const t0 = performance.now(); ans.activity = [];
  const byTs = () => ans.activity.sort((x, y) => x.ts - y.ts);
  const pullThinking = async () => {  // the gateway's restored reasoning for this turn so far
    try {
      const got = (await (await fetch(`/api/thinking?since=${started - 1}&conversation=${encodeURIComponent(convId)}`)).json()).thinking || [];
      let changed = false;
      for (const e of got) {
        const have = ans.activity.find(a => a.kind === "think" && a.rid === e.request_id);
        if (!have) { ans.activity.push({ kind: "think", rid: e.request_id, ts: e.ts, text: e.text }); changed = true; }
        else if (have.text !== e.text) { have.text = e.text; changed = true; }
      }
      if (changed) { byTs(); paint(ans); }
    } catch {}
  };
  let polling = true;
  (async () => { while (polling) { await new Promise(r => setTimeout(r, 900)); if (polling) await pullThinking(); } })();
  try {
    const res = await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ messages: history, mode, sovereign, conversation: convId }) });
    if (!res.ok) throw new Error((await res.json()).detail || `HTTP ${res.status}`);
    const reader = res.body.getReader(), dec = new TextDecoder(); let buf = "";
    for (;;) {
      const { value, done } = await reader.read(); if (done) break;
      buf += dec.decode(value, { stream: true }); let k;
      while ((k = buf.indexOf("\n\n")) >= 0) {
        const line = buf.slice(0, k); buf = buf.slice(k + 2); if (!line.startsWith("data:")) continue;
        const ev = JSON.parse(line.slice(5));
        if (ev.started) started = ev.started;
        if (ev.delta) { if (!ans.content) ans.thoughtSecs = (performance.now() - t0) / 1000; ans.content += ev.delta; paint(ans); }
        if (ev.tool) {
          const s = ev.tool, have = ans.activity.find(a => a.kind === "tool" && a.id === s.toolCallId);
          if (have) have.status = s.status || have.status;
          else ans.activity.push({ kind: "tool", id: s.toolCallId, tool: s.tool, emoji: s.emoji, label: s.label, status: s.status, ts: ev.ts || Date.now() / 1000 });
          byTs(); paint(ans);
        }
        if (ev.error) ans.error = ev.error + (ev.detail ? " — " + ev.detail : "");
      }
    }
  } catch (e) { ans.error = String(e.message || e); }
  polling = false; await pullThinking();
  if (!ans.thoughtSecs) ans.thoughtSecs = (performance.now() - t0) / 1000;
  ans.streaming = false;
  try { ans.meta = summarise((await (await fetch(`/api/receipts?since=${started - 1}&conversation=${encodeURIComponent(convId)}`)).json()).requests || [], userMsg.attachments); } catch {}
  // Files Hermes wrote during this turn appear under the answer and in the Library: only those a
  // write step of this turn names, not whatever another chat or session wrote meanwhile.
  const wrote = ans.activity.filter(a => a.kind === "tool" && ["write_file", "patch", "mcp_secure_files_make_file"].includes(a.tool) && a.label)
    .map(a => String(a.label).trim()).map(l => ({ stem: l.replace(/(\.\.\.|…)$/, "").trim(), cut: /(\.\.\.|…)$/.test(l) }))
    .filter(w => w.stem);
  const base = p => p.split("/").pop();
  const named = p => wrote.some(({ stem, cut }) => p.endsWith(stem) || stem.endsWith(p) || base(stem) === base(p)
    || (cut && base(p).startsWith(base(stem))));
  const before = new Set(library.map(x => x.path)); await loadLibrary();
  ans.meta.newFiles = library.filter(x => !before.has(x.path) && x.created_at >= started - 2 && named(x.path));
  current.updated = Date.now(); saveChat(); busy = false; render(); health();
}
function summarise(calls, attachments) {
  if (!calls.length) return { attachments };
  const level = LV[Math.max(0, ...calls.map(c => LV.indexOf(c.level)))];
  const ran = calls.filter(c => c.decision), last = ran[ran.length - 1] || calls[calls.length - 1];
  const local = (last.decision || "").startsWith("LOCAL") || (last.model || "").startsWith("local:");
  // Each call re-masks the whole history, so summing per-call span counts counted the same values
  // again and again ("491 masked" for nine values). Count the distinct tokens that left instead.
  const seen = new Set(calls.flatMap(c => (c.sent_to_cloud || []).flatMap(x => x.text.match(/\[(?:PERSON|ORG|LOC|CODENAME|ID|IBAN|TRN|CONTACT|AMOUNT|DATE|ENCODED)_\d+\]/g) || [])));
  const perCall = Math.max(0, ...calls.map(c => Object.values(c.masked_spans || {}).reduce((a, b) => a + b, 0)));
  const lm = (last.model || "").replace(/^local:/, "");  // "device:<name>": answered on this machine (ADR-33)
  // "<provider>:<name>": the party that received the unmasked request (ADR-40).
  const where = { core42: "Core42, UAE", foundry: "Azure Foundry, UAE North", offline: "simulated" };
  const [prov, ...rest] = lm.split(":");
  const model = !local ? last.model : prov === "device" ? rest.join(":") + " (this device)"
    : prov in where ? rest.join(":").replace(/-\d{4}-\d{2}-\d{2}$/, "") + " (" + where[prov] + ")" : lm;
  return { level, lane: local ? "local" : "cloud", model, calls, attachments,
           masked: seen.size || (local ? 0 : perCall),
           cost: calls.reduce((s, c) => s + (c.cost_usd || 0), 0), secs: calls.reduce((s, c) => s + (c.duration_ms || 0), 0) / 1000 };
}

applyTheme(); loadLibrary().then(applyLang); health(); setInterval(health, 30000);
