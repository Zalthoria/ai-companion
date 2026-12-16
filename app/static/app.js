// AI Companion: single-page app, no build step.
const $app = document.getElementById("app");
const state = { status: null, me: null, tab: "chats", characters: [], personas: [] };

// ---------------------------------------------------------------- helpers
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const h = (html) => { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstElementChild; };
// *actions* -> styled action text (asterisks hidden); "speech" -> highlighted dialogue.
const fmt = (s) => esc(s)
  .replace(/\*([^*]+)\*/g, '<span class="act">$1</span>')
  .replace(/(&quot;|“)([^\n]*?)(&quot;|”)/g, '<span class="say">“$2”</span>');

function toast(msg, error = false) {
  const t = document.getElementById("toast");
  t.textContent = msg; t.className = "toast" + (error ? " error" : "");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.add("hidden"), 3500);
}

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: {}, credentials: "same-origin" };
  if (opts.body instanceof FormData) init.body = opts.body;
  else if (opts.body !== undefined) { init.body = JSON.stringify(opts.body); init.headers["Content-Type"] = "application/json"; }
  const r = await fetch("/api" + path, init);
  if (r.status === 423) { await boot(); throw new Error("Locked"); }
  if (r.status === 401 && !path.startsWith("/login") && !path.startsWith("/unlock")) { state.me = null; render(); throw new Error("Please log in"); }
  const data = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error(errText(data) || `Error ${r.status}`);
  return data;
}
function errText(d) {
  if (!d) return "";
  if (typeof d === "string") return d;
  if (Array.isArray(d.detail)) return d.detail.map((e) => (e.msg || "").replace(/^Value error, /, "")).join("\n");
  return d.detail || "";
}

// Streams Server-Sent Events from a POST.
async function stream(path, body, onEvent) {
  const r = await fetch("/api" + path, { method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  if (!r.ok) { let d; try { d = await r.json(); } catch { d = null; } throw new Error(errText(d) || `Error ${r.status}`); }
  const reader = r.body.getReader(); const dec = new TextDecoder(); let buf = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
      for (const line of chunk.split("\n")) if (line.startsWith("data:")) onEvent(JSON.parse(line.slice(5)));
    }
  }
}

function avatar(c, size = 44) {
  if (c?.avatar_media_id) return `<img class="avatar" style="width:${size}px;height:${size}px" src="/api/media/${esc(c.avatar_media_id)}" alt="">`;
  return `<div class="avatar" style="width:${size}px;height:${size}px">${esc((c?.name || "?")[0])}</div>`;
}

function openSheet(title, el) {
  document.getElementById("sheet-title").textContent = title;
  const body = document.getElementById("sheet-body"); body.innerHTML = ""; body.append(el);
  document.getElementById("sheet").classList.remove("hidden");
}
function closeSheet() { document.getElementById("sheet").classList.add("hidden"); }
document.getElementById("sheet").addEventListener("click", (e) => { if (e.target.closest("[data-close]")) closeSheet(); });

function formData(form) {
  const o = {};
  for (const el of form.elements) {
    if (!el.name) continue;
    if (el.type === "checkbox") o[el.name] = el.checked;
    else if (el.type === "number") o[el.name] = el.value === "" ? null : Number(el.value);
    else o[el.name] = el.value;
  }
  return o;
}

// ---------------------------------------------------------------- boot / auth
async function boot() {
  state.status = await (await fetch("/api/status", { credentials: "same-origin" })).json();
  state.me = state.status.user;
  render();
}

function render() {
  const s = state.status;
  if (!s) return;
  if (!s.initialised) return renderSetup();
  if (!s.unlocked) return renderUnlock();
  if (!state.me) return renderLogin();
  renderHome();
}

function renderSetup() {
  $app.innerHTML = "";
  const el = h(`<div class="scroll"><form class="center-card" autocomplete="off">
    <h1>Welcome</h1>
    <p>Set up your private companion server. Type these yourself. They never leave this server.</p>
    <fieldset><legend>Encryption passphrase</legend>
      <p class="hint">Locks every chat, memory and image on disk. You'll enter it whenever the server starts.</p>
      <div class="warn" style="margin-top:10px">If you forget it, your data <b>cannot be recovered</b>. There is no reset. Write it down somewhere safe.</div>
      <label>Passphrase (8+ characters; longer is stronger)</label><input type="password" name="passphrase" minlength="8" required autocomplete="new-password">
      <label>Repeat passphrase</label><input type="password" name="passphrase2" required autocomplete="new-password">
    </fieldset>
    <fieldset><legend>Admin login</legend>
      <p class="hint">Used to sign in from your phone. Make it different from the passphrase.</p>
      <label>Username</label><input type="text" name="username" required pattern="[A-Za-z0-9_.\\-]{3,64}" autocapitalize="off">
      <label>Password (8+ characters)</label><input type="password" name="password" minlength="8" required autocomplete="new-password">
      <label>Repeat password</label><input type="password" name="password2" required autocomplete="new-password">
    </fieldset>
    <button class="primary" style="width:100%">Create</button><div class="err"></div></form></div>`);
  const f = el.querySelector("form");
  f.onsubmit = async (e) => {
    e.preventDefault();
    const d = formData(f), err = f.querySelector(".err"); err.textContent = "";
    if (d.passphrase !== d.passphrase2) return (err.textContent = "Passphrases don't match.");
    if (d.password !== d.password2) return (err.textContent = "Passwords don't match.");
    if (d.password === d.passphrase) return (err.textContent = "Use a different password and passphrase.");
    f.querySelector("button").disabled = true;
    try { await api("/setup", { method: "POST", body: { passphrase: d.passphrase, username: d.username, password: d.password } }); f.reset(); await boot(); }
    catch (x) { err.textContent = x.message; f.querySelector("button").disabled = false; }
  };
  $app.append(el);
}

function renderUnlock() {
  $app.innerHTML = "";
  const el = h(`<div class="scroll"><form class="center-card">
    <h1>Locked</h1><p class="hint">The server restarted. Enter the encryption passphrase to unlock your data.</p>
    <input type="text" name="username" value="encryption passphrase" autocomplete="username" readonly tabindex="-1" aria-hidden="true" style="position:absolute;opacity:0;height:0;width:0;pointer-events:none">
    <label>Passphrase</label><input type="password" name="passphrase" id="unlock-pass" required autocomplete="current-password" autofocus>
    <p class="hint">Tip: let your phone's password manager save this (it's stored as "encryption passphrase", separate from your login), then unlocking is one fingerprint tap.</p>
    <div style="height:14px"></div><button class="primary" style="width:100%">Unlock</button><div class="err"></div></form></div>`);
  const f = el.querySelector("form");
  f.onsubmit = async (e) => {
    e.preventDefault(); const b = f.querySelector("button"); b.disabled = true; b.textContent = "Unlocking…";
    try { await api("/unlock", { method: "POST", body: { passphrase: f.passphrase.value } }); await boot(); }
    catch (x) { f.querySelector(".err").textContent = x.message; b.disabled = false; b.textContent = "Unlock"; }
  };
  $app.append(el);
}

function renderLogin() {
  $app.innerHTML = "";
  const el = h(`<div class="scroll"><form class="center-card">
    <h1>Sign in</h1>
    <label>Username</label><input type="text" name="username" required autocapitalize="off" autocomplete="username">
    <label>Password</label><input type="password" name="password" required autocomplete="current-password">
    <div style="height:14px"></div><button class="primary" style="width:100%">Sign in</button>
    ${state.status.registration_open ? '<button type="button" class="secondary" id="reg" style="width:100%;margin-top:8px">Create account</button>' : ""}
    <div class="err"></div></form></div>`);
  const f = el.querySelector("form");
  const go = async (path) => {
    try { state.me = await api(path, { method: "POST", body: formData(f) }); await boot(); }
    catch (x) { f.querySelector(".err").textContent = x.message; }
  };
  f.onsubmit = (e) => { e.preventDefault(); go("/login"); };
  el.querySelector("#reg")?.addEventListener("click", () => go("/register"));
  $app.append(el);
}

// ---------------------------------------------------------------- home
async function renderHome() {
  $app.innerHTML = "";
  const titles = { chats: "Chats", characters: "Characters", me: "Me" };
  const top = h(`<div class="topbar"><h1>${titles[state.tab]}</h1></div>`);
  const body = h(`<div class="scroll"></div>`);
  const tabs = h(`<nav class="tabs">${Object.entries(titles).map(([k, v]) => `<button data-tab="${k}" class="${k === state.tab ? "on" : ""}">${v}</button>`).join("")}</nav>`);
  tabs.onclick = (e) => { const t = e.target.closest("[data-tab]"); if (t) { state.tab = t.dataset.tab; renderHome(); } };
  $app.append(top, body, tabs);
  try {
    if (state.tab === "chats") await viewChats(body);
    else if (state.tab === "characters") await viewCharacters(body);
    else await viewMe(body);
  } catch (x) { toast(x.message, true); }
}

async function loadCharacters() { state.characters = await api("/characters"); return state.characters; }
async function loadPersonas() { state.personas = await api("/personas"); return state.personas; }

async function viewChats(body) {
  const [chats, chars] = await Promise.all([api("/chats"), loadCharacters()]);
  const byId = Object.fromEntries(chars.map((c) => [c.id, c]));
  if (!chats.length) body.innerHTML = `<div class="empty">No chats yet.<br>${chars.length ? "Tap + to start one." : `Add a character first.<br><br><button class="primary" id="ps">✨ Pick a ready-made character</button>`}</div>`;
  body.querySelector("#ps")?.addEventListener("click", presetSheet);
  const sc = h(`<div class="pad" style="padding-bottom:0"><button class="secondary" style="width:100%">🎭 Start a ready-made scenario</button></div>`);
  sc.querySelector("button").onclick = scenarioSheet;
  body.append(sc);
  const ul = h(`<ul class="list"></ul>`);
  for (const c of chats) {
    const lead = byId[c.character_ids[0]];
    const li = h(`<li class="item">${avatar(lead)}<div class="meta"><div class="name">${esc(c.title)}</div>
      <div class="desc">${c.mode === "scenario" ? "Scenario" : "Companion"}${c.scene?.location ? " · " + esc(c.scene.location) : ""}</div></div></li>`);
    li.onclick = () => openChat(c.id);
    ul.append(li);
  }
  body.append(ul);
  if (chars.length) { const fab = h(`<button class="fab" aria-label="New chat">+</button>`); fab.onclick = newChatSheet; body.append(fab); }
}

async function newChatSheet() {
  const [chars, personas] = await Promise.all([loadCharacters(), loadPersonas()]);
  const f = h(`<form>
    <label>Mode</label><select name="mode"><option value="companion">Companion (one character, their own life)</option><option value="scenario">Scenario (story with a narrator)</option></select>
    <label>Characters</label><div id="cc">${chars.map((c) => `<label class="row" style="color:var(--text);margin:6px 0"><input type="checkbox" value="${c.id}"> ${esc(c.name)} <span class="badge">${c.age}</span></label>`).join("")}</div>
    <p class="hint" id="modehint">Pick one character.</p>
    <label>You are playing as</label><select name="persona_id">${personas.map((p) => `<option value="${p.id}" ${p.is_default ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select>
    <div id="scen" class="hidden">
      <label>Premise</label><textarea name="premise" placeholder="Set up the situation, the setting and how it starts."></textarea>
      <label>Narration style (optional)</label><input type="text" name="narrator_style" placeholder="e.g. second person, slow burn, vivid descriptions">
    </div>
    <label class="row" style="color:var(--text)" id="pro"><input type="checkbox" name="proactive"> Let them message me first sometimes</label>
    <div style="height:14px"></div><button class="primary" style="width:100%">Start</button><div class="err"></div></form>`);
  const sync = () => {
    const scen = f.mode.value === "scenario";
    f.querySelector("#scen").classList.toggle("hidden", !scen);
    f.querySelector("#pro").classList.toggle("hidden", scen);
    f.querySelector("#modehint").textContent = scen ? "Pick one or more characters." : "Pick one character.";
  };
  f.mode.onchange = sync;
  f.onsubmit = async (e) => {
    e.preventDefault();
    const d = formData(f);
    const ids = [...f.querySelectorAll("#cc input:checked")].map((i) => Number(i.value));
    try {
      const chat = await api("/chats", { method: "POST", body: { mode: d.mode, character_ids: ids, persona_id: Number(d.persona_id) || null,
        premise: d.premise || "", narrator_style: d.narrator_style || "", proactive: d.mode === "companion" && d.proactive } });
      closeSheet(); openChat(chat.id, d.mode === "scenario");
    } catch (x) { f.querySelector(".err").textContent = x.message; }
  };
  openSheet("New chat", f);
}

async function viewCharacters(body) {
  const chars = await loadCharacters();
  if (!chars.length) body.innerHTML = `<div class="empty">No characters yet.<br>Pick a ready-made one to start, or tap + to make your own.</div>`;
  const starter = h(`<div class="pad" style="padding-bottom:0"><button class="${chars.length ? "secondary" : "primary"}" style="width:100%">✨ Add a ready-made character</button></div>`);
  starter.querySelector("button").onclick = presetSheet;
  body.append(starter);
  const ul = h(`<ul class="list"></ul>`);
  for (const c of chars) {
    const li = h(`<li class="item">${avatar(c)}<div class="meta"><div class="name">${esc(c.name)} <span class="badge">${c.age}</span></div><div class="desc">${esc(c.tagline || c.occupation || "")}</div></div></li>`);
    li.onclick = () => editCharacter(c);
    ul.append(li);
  }
  body.append(ul);
  const fab = h(`<button class="fab" aria-label="New character">+</button>`); fab.onclick = () => editCharacter(null); body.append(fab);
}

async function scenarioSheet() {
  const list = await api("/scenarios");
  const el = h(`<div><p class="hint">Each one sets up the premise and the cast. The narrator opens the scene, and you take it from there.</p><ul class="list"></ul></div>`);
  const ul = el.querySelector("ul");
  for (const sc of list) {
    const li = h(`<li class="item" style="cursor:default"><div class="meta"><div class="name">${esc(sc.title)}</div>
      <div class="desc" style="white-space:normal">${esc(sc.tagline)}<br><span class="badge">You play: ${esc(sc.you_play)}</span></div></div><button class="primary">Choose</button></li>`);
    li.querySelector("button").onclick = () => castSheet(sc);
    ul.append(li);
  }
  openSheet("Ready-made scenarios", el);
}

async function castSheet(sc) {
  const chars = await loadCharacters();
  const f = h(`<form><p><b>${esc(sc.title)}</b><br><span class="hint">${esc(sc.tagline)}</span></p>
    <label>Who plays ${esc(sc.role)}?</label>
    <select name="who"><option value="">${esc(sc.default_character)} (written for this scenario)</option>
      ${chars.filter((c) => c.name !== sc.default_character).map((c) => `<option value="${c.id}">${esc(c.name)} (${c.age})</option>`).join("")}</select>
    <p class="hint">Any of your characters can take the role. They keep their personality and looks, and the scenario sets the situation.</p>
    <div style="height:10px"></div><button class="primary" style="width:100%">Start</button><div class="err"></div></form>`);
  f.onsubmit = async (e) => {
    e.preventDefault(); f.querySelector("button").disabled = true;
    try {
      const id = Number(f.who.value) || null;
      const chat = await api(`/scenarios/${sc.key}`, { method: "POST", body: id ? { character_id: id } : {} });
      closeSheet(); openChat(chat.id, true);
    } catch (x) { f.querySelector(".err").textContent = x.message; f.querySelector("button").disabled = false; }
  };
  openSheet("Cast the scenario", f);
}

async function presetSheet() {
  const [list, mine] = await Promise.all([api("/presets"), loadCharacters()]);
  const have = new Set(mine.map((c) => c.name));
  const el = h(`<div><p class="hint">Tap Add to use her as she is, or tap her name to change anything first.</p><ul class="list"></ul></div>`);
  const ul = el.querySelector("ul");
  for (const p of list) {
    const li = h(`<li class="item" style="cursor:default">${avatar(p)}<div class="meta"><div class="name">${esc(p.name)} <span class="badge">${p.age}</span></div>
      <div class="desc" style="white-space:normal">${esc(p.tagline)}</div></div><button class="secondary">${have.has(p.name) ? "Edit" : "Add"}</button></li>`);
    li.style.cursor = "pointer";
    li.onclick = async (e) => {  // tap the row: customise before adding
      if (e.target.closest("button")) return;
      const mineNow = await loadCharacters(); const c = mineNow.find((x) => x.name === p.name);
      if (c) return editCharacter(c);
      editCharacter(null, await api(`/presets/${p.key}`));
    };
    const b = li.querySelector("button");
    b.onclick = async () => {
      if (b.textContent === "Edit") {
        const mineNow = await loadCharacters(); const c = mineNow.find((x) => x.name === p.name);
        if (c) editCharacter(c);
        return;
      }
      b.disabled = true;
      try { await api(`/presets/${p.key}`, { method: "POST" }); b.textContent = "Edit"; b.disabled = false; toast(`${p.name} added. Tap Edit to customise her.`); if (state.tab === "characters") renderHome(); }
      catch (x) { b.disabled = false; toast(x.message, true); }
    };
    ul.append(li);
  }
  openSheet("Ready-made characters", el);
}

const APPEARANCE = [["hair", "Hair"], ["eyes", "Eyes"], ["body", "Body"], ["style", "Clothing style"], ["height", "Height"], ["skin", "Skin"], ["face", "Face"], ["features", "Distinguishing features"], ["other", "Other"]];

function editCharacter(c, draft = null) {
  const v = draft || c || {};
  const ap = v.appearance || {};
  const f = h(`<form>
    ${draft?.warnings?.length ? `<div class="warn">${draft.warnings.map(esc).join("<br>")}</div>` : ""}
    ${c ? `<div class="row" style="margin-top:8px">${avatar(c, 64)}<label class="secondary" style="margin:0;cursor:pointer;padding:8px 12px;border-radius:10px;border:1px solid var(--line)">Change picture<input type="file" accept="image/*" id="av" hidden></label></div>` : ""}
    <div class="grid2"><div><label>Name</label><input type="text" name="name" required value="${esc(v.name)}"></div>
      <div><label>Age (18+)</label><input type="number" name="age" min="18" required value="${esc(v.age ?? "")}"></div></div>
    <div class="grid2"><div><label>Gender</label><input type="text" name="gender" value="${esc(v.gender)}"></div>
      <div><label>Occupation</label><input type="text" name="occupation" value="${esc(v.occupation)}"></div></div>
    <label>Personality</label><textarea name="personality" placeholder="A few words or sentences: how they act, what they love, what annoys them">${esc(v.personality)}</textarea>
    <div class="grid2">${APPEARANCE.slice(0, 4).map(([k, l]) => `<div><label>${l}</label><input type="text" data-ap="${k}" value="${esc(ap[k])}"></div>`).join("")}</div>
    <details class="more" ${draft ? "open" : ""}><summary>More details (optional)</summary>
    <label>Tagline</label><input type="text" name="tagline" value="${esc(v.tagline)}" placeholder="One line that sums them up">
    <label>Background</label><textarea name="backstory">${esc(v.backstory)}</textarea>
    <fieldset><legend>More appearance (used for images later)</legend><div class="grid2">
      ${APPEARANCE.slice(4).map(([k, l]) => `<div><label>${l}</label><input type="text" data-ap="${k}" value="${esc(ap[k])}"></div>`).join("")}</div></fieldset>
    <fieldset><legend>Their own life (companion mode)</legend>
      <label>Daily routine</label><textarea name="daily_routine" placeholder="e.g. 07:00 gym, 09:00–18:00 work at the studio, evenings at home">${esc(v.daily_routine)}</textarea>
      <label>Interests</label><input type="text" name="interests" value="${esc(v.interests)}">
      <label>Relationship with you</label><textarea name="relationship_to_user">${esc(v.relationship_to_user)}</textarea></fieldset>
    <label>Speech style</label><input type="text" name="speech_style" value="${esc(v.speech_style)}">
    <label>Example dialogue</label><textarea name="example_dialogue" placeholder="{{user}}: ...&#10;{{char}}: ...">${esc(v.example_dialogue)}</textarea>
    <p class="hint">You can use {{char}} and {{user}} in any field.</p>
    </details>
    <label>First message</label><textarea name="first_message" placeholder="How they greet you when a chat starts">${esc(v.first_message)}</textarea>
    <div class="row savebar"><button class="primary grow">Save</button>
      ${!c ? `<label class="secondary" style="margin:0;cursor:pointer;padding:11px 16px;border-radius:10px;border:1px solid var(--line);color:var(--text)">Import card<input type="file" id="imp" accept=".json,.png,image/png,application/json" hidden></label>` : ""}</div>
    ${c ? `<div class="row" style="margin-top:10px"><button type="button" class="secondary grow" id="exp">Export card</button><button type="button" class="danger" id="del">Delete</button></div>` : ""}
    <div class="err"></div></form>`);
  const err = f.querySelector(".err");
  f.onsubmit = async (e) => {
    e.preventDefault(); err.textContent = "";
    const d = formData(f);
    d.appearance = Object.fromEntries([...f.querySelectorAll("[data-ap]")].map((i) => [i.dataset.ap, i.value.trim()]).filter(([, x]) => x));
    d.tags = v.tags || []; d.extensions = v.extensions || {};
    try { await api(c ? `/characters/${c.id}` : "/characters", { method: c ? "PUT" : "POST", body: d }); closeSheet(); toast("Saved"); renderHome(); }
    catch (x) { err.textContent = x.message; toast("Couldn't save: " + x.message, true); err.scrollIntoView({ block: "center" }); }
  };
  f.querySelector("#imp")?.addEventListener("change", async (e) => {
    const fd = new FormData(); fd.append("file", e.target.files[0]);
    try { const dr = await api("/characters/import", { method: "POST", body: fd }); editCharacter(null, dr); }
    catch (x) { err.textContent = x.message; }
  });
  f.querySelector("#av")?.addEventListener("change", async (e) => {
    const fd = new FormData(); fd.append("file", e.target.files[0]);
    try { const nc = await api(`/characters/${c.id}/avatar`, { method: "POST", body: fd }); editCharacter(nc); renderHome(); }
    catch (x) { err.textContent = x.message; }
  });
  f.querySelector("#exp")?.addEventListener("click", async () => {
    const card = await api(`/characters/${c.id}/export`);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(card, null, 2)], { type: "application/json" }));
    a.download = `${c.name}.json`; a.click();
  });
  f.querySelector("#del")?.addEventListener("click", async () => {
    if (!confirm(`Move ${c.name} and their chats to the Trash? You can restore them for 30 days.`)) return;
    await api(`/characters/${c.id}`, { method: "DELETE" }); closeSheet(); renderHome();
  });
  openSheet(c ? c.name : draft ? (draft.name || "Imported character") : "New character", f);
}

async function viewMe(body) {
  const personas = await loadPersonas();
  const el = h(`<div class="pad">
    <p>Signed in as <b>${esc(state.me.username)}</b>${state.me.is_admin ? ' <span class="badge">admin</span>' : ""}</p>
    <h3>Your personas</h3><p class="hint">Who you are in the story. The default is used for new chats.</p>
    <ul class="list" id="pl"></ul><button class="secondary" id="np" style="margin-top:10px">Add persona</button>
    <h3 style="margin-top:28px">Trash</h3><button class="secondary" id="trash">Open Trash</button>
    <p class="hint">Deleted chats and characters stay here for 30 days, then are removed for good.</p>
    <h3 style="margin-top:28px">Model server</h3><div id="llm" class="hint">Checking…</div>
    ${state.me.is_admin ? `<h3 style="margin-top:28px">Admin</h3><button class="secondary" id="lock">Lock server now</button><p class="hint">Locks all data until the passphrase is entered again.</p>` : ""}
    <div style="height:28px"></div><button class="danger" id="out">Sign out</button></div>`);
  const pl = el.querySelector("#pl");
  for (const p of personas) {
    const li = h(`<li class="item"><div class="meta"><div class="name">${esc(p.name)} ${p.is_default ? '<span class="badge">default</span>' : ""}</div><div class="desc">${esc(p.description)}</div></div></li>`);
    li.onclick = () => editPersona(p); pl.append(li);
  }
  el.querySelector("#np").onclick = () => editPersona(null);
  el.querySelector("#trash").onclick = trashSheet;
  el.querySelector("#out").onclick = async () => { await api("/logout", { method: "POST" }); state.me = null; boot(); };
  el.querySelector("#lock")?.addEventListener("click", async () => { if (confirm("Lock the server?")) { await api("/lock", { method: "POST" }); boot(); } });
  body.append(el);
  api("/llm/health").then((r) => { el.querySelector("#llm").innerHTML = r.ok ? `In use: <b>${esc(String(r.model).split(/[\\/]/).pop().replace(/\.gguf$/i, ""))}</b><br>Context: ${Math.round(r.context_size / 1024)}K tokens<br>Server: ${esc(r.base_url)}` : `<span style="color:var(--danger)">Can't reach ${esc(r.base_url)}</span>. Is the model server running?`; }).catch(() => {});
}

async function trashSheet() {
  const t = await api("/trash");
  const left = (d) => Math.max(0, t.days - Math.floor((Date.now() - new Date(d).getTime()) / 864e5));
  const row = (kind, id, name, sub, d) => `<div class="mem" data-kind="${kind}" data-id="${id}"><div class="grow"><b>${esc(name)}</b> <span class="badge">${sub}</span>
    <div class="hint">${left(d)} days left</div></div><button class="secondary" data-a="restore">Restore</button><button class="icon" data-a="purge" title="Delete forever">🗑</button></div>`;
  const el = h(`<div>
    ${!t.chats.length && !t.characters.length ? '<p class="hint">The Trash is empty.</p>' : ""}
    ${t.characters.length ? `<h3>Characters</h3>${t.characters.map((c) => row("characters", c.id, c.name, c.age, c.deleted_at)).join("")}` : ""}
    ${t.chats.length ? `<h3>Chats</h3>${t.chats.map((c) => row("chats", c.id, c.title, c.mode, c.deleted_at)).join("")}` : ""}
    ${t.chats.length || t.characters.length ? '<div style="height:16px"></div><button class="danger" id="empty" style="width:100%">Empty Trash now</button>' : ""}
    <p class="hint" style="margin-top:14px">Restoring a character also restores the chats deleted with them. Deleting forever removes messages, memories and images completely.</p></div>`);
  el.onclick = async (e) => {
    const a = e.target.dataset.a; const r = e.target.closest("[data-kind]");
    try {
      if (a === "restore") { await api(`/trash/${r.dataset.kind}/${r.dataset.id}/restore`, { method: "POST" }); toast("Restored"); trashSheet(); }
      if (a === "purge" && confirm("Delete forever? This can't be undone.")) { await api(`/trash/${r.dataset.kind}/${r.dataset.id}`, { method: "DELETE" }); trashSheet(); }
      if (e.target.id === "empty" && confirm("Permanently delete everything in the Trash?")) { await api("/trash", { method: "DELETE" }); trashSheet(); }
    } catch (x) { toast(x.message, true); }
  };
  openSheet("Trash", el);
}

function editPersona(p) {
  const f = h(`<form><label>Name</label><input type="text" name="name" required value="${esc(p?.name)}">
    <label>Description</label><textarea name="description" placeholder="Appearance, personality, anything the characters should know about you">${esc(p?.description)}</textarea>
    <label class="row" style="color:var(--text)"><input type="checkbox" name="is_default" ${p?.is_default ? "checked" : ""}> Default</label>
    <div class="row" style="margin-top:14px"><button class="primary grow">Save</button>${p ? '<button type="button" class="danger" id="del">Delete</button>' : ""}</div><div class="err"></div></form>`);
  f.onsubmit = async (e) => {
    e.preventDefault();
    try { await api(p ? `/personas/${p.id}` : "/personas", { method: p ? "PUT" : "POST", body: formData(f) }); closeSheet(); renderHome(); }
    catch (x) { f.querySelector(".err").textContent = x.message; }
  };
  f.querySelector("#del")?.addEventListener("click", async () => { await api(`/personas/${p.id}`, { method: "DELETE" }); closeSheet(); renderHome(); });
  openSheet(p ? "Edit persona" : "New persona", f);
}

// ---------------------------------------------------------------- chat view
async function openChat(chatId, autoStart = false) {
  const [chat, chars] = await Promise.all([api(`/chats/${chatId}`), loadCharacters()]);
  const byId = Object.fromEntries(chars.map((c) => [c.id, c]));
  const lead = byId[chat.character_ids[0]];
  $app.innerHTML = "";
  const top = h(`<div class="topbar"><button class="icon" id="back" aria-label="Back">‹</button>${avatar(lead, 36)}
    <div class="grow" style="min-width:0"><h1>${esc(chat.title)}</h1><div class="sub" id="where"></div></div>
    <button class="icon" id="menu" aria-label="Chat menu">⋯</button></div>`);
  const list = h(`<div class="messages"></div>`);
  const status = h(`<div class="status-line hidden"></div>`);
  const chips = h(`<div class="chips hidden"></div>`);
  const comp = h(`<form class="composer"><button type="button" class="secondary idea" aria-label="Suggest replies">💡</button><textarea rows="1" placeholder="Message" enterkeyhint="send"></textarea><button class="primary" aria-label="Send">➤</button></form>`);
  $app.append(top, list, status, chips, comp);
  const ta = comp.querySelector("textarea"), sendBtn = comp.querySelector("button.primary"), ideaBtn = comp.querySelector(".idea");
  ideaBtn.onclick = async () => {
    if (busy) return;
    ideaBtn.disabled = true; chips.classList.remove("hidden"); chips.innerHTML = `<span class="hint">Thinking of replies…</span>`;
    try {
      const { replies } = await api(`/chats/${chatId}/suggestions`, { method: "POST" });
      chips.innerHTML = "";
      for (const r of replies) {
        const c = h(`<button type="button" class="chip">${fmt(r)}</button>`);
        c.onclick = () => { ta.value = r; ta.dispatchEvent(new Event("input")); ta.focus(); chips.classList.add("hidden"); };
        chips.append(c);
      }
      const x = h(`<button type="button" class="chip close" aria-label="Hide suggestions">✕</button>`);
      x.onclick = () => chips.classList.add("hidden"); chips.append(x);
    } catch (e) { chips.classList.add("hidden"); toast(e.message, true); }
    finally { ideaBtn.disabled = false; }
  };
  let busy = false, messages = [];

  const setWhere = (c) => { top.querySelector("#where").textContent = [c.scene?.location, c.scene?.mood].filter(Boolean).join(" · "); };
  setWhere(chat);
  top.querySelector("#back").onclick = () => { state.tab = "chats"; renderHome(); };
  top.querySelector("#menu").onclick = () => chatMenu(chat, reload);

  function bubble(m) {
    const scen = chat.mode === "scenario" && m.role === "assistant";
    const who = m.role === "assistant" && chat.character_ids.length > 1 && !scen ? byId[m.character_id]?.name : "";
    const el = h(`<div class="msg ${m.role} ${scen ? "scenario" : ""} ${m.proactive ? "proactive" : ""}">${who ? `<div class="who">${esc(who)}</div>` : ""}<div class="txt">${fmt(m.content)}</div></div>`);
    el.dataset.id = m.id;
    el.onclick = (e) => { if (!busy && !e.target.closest(".msg-actions")) toggleActions(el, m); };
    return el;
  }
  function toggleActions(el, m) {
    const open = el.querySelector(".msg-actions");
    list.querySelectorAll(".msg-actions").forEach((x) => x.remove());
    if (open) return;
    const isLast = messages.length && messages[messages.length - 1].id === m.id;
    const bar = h(`<div class="msg-actions"><button data-a="copy">Copy</button><button data-a="edit">Edit</button>${isLast && m.role === "assistant" ? '<button data-a="regen">Retry</button>' : ""}<button data-a="del">Delete</button></div>`);
    bar.onclick = async (e) => {
      const a = e.target.dataset.a; if (!a) return;
      if (a === "copy") { navigator.clipboard?.writeText(m.content); toast("Copied"); }
      if (a === "edit") {
        const nt = prompt("Edit message", m.content);
        if (nt && nt !== m.content) { await api(`/chats/${chatId}/messages/${m.id}`, { method: "PUT", body: { content: nt } }); reload(); }
      }
      if (a === "del" && confirm("Delete this message?")) { await api(`/chats/${chatId}/messages/${m.id}`, { method: "DELETE" }); reload(); }
      if (a === "regen") run(`/chats/${chatId}/regenerate`, null, true);
    };
    el.append(bar);
  }
  async function reload() {
    messages = await api(`/chats/${chatId}/messages?limit=200`);
    list.innerHTML = "";
    messages.forEach((m) => list.append(bubble(m)));
    const lastMsg = messages[messages.length - 1];
    if (lastMsg?.truncated && lastMsg.role === "assistant") {
      const c = h(`<div class="msg-actions" style="align-self:flex-start"><button class="secondary">Continue ▸</button><span class="hint" style="align-self:center">The reply hit the length limit.</span></div>`);
      c.querySelector("button").onclick = () => run(`/chats/${chatId}/messages/${lastMsg.id}/continue`, null, false, lastMsg);
      list.append(c);
    }
    list.scrollTop = list.scrollHeight;
    if (!messages.length && chat.mode === "scenario") {
      const b = h(`<div class="empty">The story hasn't started.<br><br><button class="primary">Begin</button></div>`);
      b.querySelector("button").onclick = () => run(`/chats/${chatId}/continue`, null);
      list.append(b);
    }
  }

  async function run(path, body, replaceLast = false, extend = null) {
    if (busy) return;
    busy = true; sendBtn.disabled = true; chips.classList.add("hidden");
    list.querySelectorAll(".msg-actions, .empty").forEach((x) => x.remove());
    if (replaceLast) { list.lastElementChild?.remove(); messages.pop(); }
    if (body) { const um = { id: -1, role: "user", content: body.content }; messages.push(um); list.append(bubble(um)); }
    let live, text = "";
    if (extend) { live = list.querySelector(`.msg[data-id="${extend.id}"]`); text = extend.content + " "; }
    else { live = bubble({ id: -2, role: "assistant", content: "", character_id: lead?.id }); list.append(live); }
    live.classList.add("streaming"); list.scrollTop = list.scrollHeight;
    try {
      await stream(path, body, (ev) => {
        if (ev.status) { status.textContent = ev.status; status.classList.remove("hidden"); }
        if (ev.delta) { status.classList.add("hidden"); text += ev.delta; live.querySelector(".txt").innerHTML = fmt(text);
          if (list.scrollHeight - list.scrollTop - list.clientHeight < 160) list.scrollTop = list.scrollHeight; }
        if (ev.warning) toast(ev.warning, true);
        if (ev.error) throw new Error(ev.error);
      });
    } catch (x) { toast(x.message, true); }
    finally {
      busy = false; sendBtn.disabled = false; status.classList.add("hidden");
      await reload();
      setTimeout(async () => { try { const c = await api(`/chats/${chatId}`); Object.assign(chat, c); setWhere(c); } catch {} }, 4000);
    }
  }

  comp.onsubmit = (e) => {
    e.preventDefault(); const t = ta.value.trim(); if (!t || busy) return;
    ta.value = ""; ta.style.height = ""; run(`/chats/${chatId}/messages`, { content: t });
  };
  ta.addEventListener("input", () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, innerHeight * 0.4) + "px"; });
  ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && matchMedia("(pointer:fine)").matches) { e.preventDefault(); comp.requestSubmit(); } });

  await reload();
  if (autoStart && chat.mode === "scenario" && !messages.length) run(`/chats/${chatId}/continue`, null);
}

function chatMenu(chat, reload) {
  const el = h(`<div class="list">
    <div class="item" data-v="scene"><div class="meta"><div class="name">Scene</div><div class="desc">Where you are, who's there, what they see</div></div></div>
    <div class="item" data-v="memory"><div class="meta"><div class="name">Memory</div><div class="desc">Long-term facts and story summaries</div></div></div>
    <div class="item" data-v="context"><div class="meta"><div class="name">Context budget</div><div class="desc">Exactly what the model sees each turn</div></div></div>
    <div class="item" data-v="settings"><div class="meta"><div class="name">Chat settings</div><div class="desc">Reply length, title, persona, author's note${chat.mode === "scenario" ? ", premise" : ""}</div></div></div>
    <div class="item" data-v="delete"><div class="meta"><div class="name" style="color:var(--danger)">Move to Trash</div></div></div></div>`);
  el.onclick = async (e) => {
    const v = e.target.closest("[data-v]")?.dataset.v; if (!v) return;
    if (v === "scene") sceneSheet(chat);
    if (v === "memory") memorySheet(chat);
    if (v === "context") contextSheet(chat);
    if (v === "settings") settingsSheet(chat);
    if (v === "delete" && confirm("Move this chat to the Trash? You can restore it for 30 days.")) { await api(`/chats/${chat.id}`, { method: "DELETE" }); closeSheet(); state.tab = "chats"; renderHome(); }
  };
  openSheet("Chat", el);
}

function sceneSheet(chat) {
  const s = chat.scene || {};
  const kv = (o) => Object.entries(o || {}).map(([k, v]) => `${k}: ${v}`).join("\n");
  const unkv = (t) => Object.fromEntries(t.split("\n").map((l) => l.split(/:(.*)/s)).filter((p) => p[0]?.trim() && p[1] !== undefined).map(([k, v]) => [k.trim(), v.trim()]));
  const f = h(`<form><p class="hint">Updated automatically after each reply. Fix anything that's wrong and the model will follow it.</p>
    <label>Location</label><input type="text" name="location" value="${esc(s.location)}">
    <label>Time</label><input type="text" name="time" value="${esc(s.time)}">
    <label>Mood</label><input type="text" name="mood" value="${esc(s.mood)}">
    <label>Present (comma separated)</label><input type="text" name="present" value="${esc((s.present || []).join(", "))}">
    <label>Doing (name: activity, one per line)</label><textarea name="activity">${esc(kv(s.activity))}</textarea>
    <label>Wearing (name: outfit, one per line)</label><textarea name="outfits">${esc(kv(s.outfits))}</textarea>
    <label>Open threads (one per line)</label><textarea name="ongoing">${esc((s.ongoing || []).join("\n"))}</textarea>
    <label>What ${chat.mode === "companion" ? "they see" : "you see"} right now (drives images later)</label><textarea name="sees">${esc(s.sees)}</textarea>
    <div style="height:14px"></div><button class="primary" style="width:100%">Save scene</button></form>`);
  f.onsubmit = async (e) => {
    e.preventDefault(); const d = formData(f);
    const scene = { ...s, location: d.location, time: d.time, mood: d.mood, sees: d.sees,
      present: d.present.split(",").map((x) => x.trim()).filter(Boolean), activity: unkv(d.activity), outfits: unkv(d.outfits),
      ongoing: d.ongoing.split("\n").map((x) => x.trim()).filter(Boolean) };
    Object.assign(chat, await api(`/chats/${chat.id}`, { method: "PATCH", body: { scene } })); closeSheet(); toast("Scene saved");
  };
  openSheet("Scene", f);
}

async function memorySheet(chat) {
  const [mems, sums] = await Promise.all([api(`/chats/${chat.id}/memories`), api(`/chats/${chat.id}/summaries`)]);
  const el = h(`<div><p class="hint">Facts are picked up automatically and the relevant ones are recalled each turn. Pinned facts are always included.</p>
    <form class="row" id="add"><input type="text" class="grow" name="content" placeholder="Add a fact to remember" style="flex:1;width:auto"><button class="primary">Add</button></form>
    <div id="ml"></div><h3>Story so far</h3><div id="sl"></div></div>`);
  const ml = el.querySelector("#ml");
  if (!mems.length) ml.innerHTML = `<p class="hint">Nothing stored yet.</p>`;
  for (const m of mems) {
    const row = h(`<div class="mem"><div class="grow">${esc(m.content)} <span class="badge">${esc(m.kind)}</span></div>
      <button class="icon" data-a="pin" title="Pin">${m.pinned ? "★" : "☆"}</button><button class="icon" data-a="del" title="Delete">🗑</button></div>`);
    row.onclick = async (e) => {
      const a = e.target.dataset.a;
      if (a === "pin") { await api(`/chats/${chat.id}/memories/${m.id}`, { method: "PUT", body: { ...m, pinned: !m.pinned } }); memorySheet(chat); }
      if (a === "del") { await api(`/chats/${chat.id}/memories/${m.id}`, { method: "DELETE" }); memorySheet(chat); }
    };
    ml.append(row);
  }
  el.querySelector("#sl").innerHTML = sums.length ? sums.map((s) => `<p>${esc(s.content)}</p>`).join("") : `<p class="hint">Older messages get summarised here once the chat grows long.</p>`;
  const add = el.querySelector("#add");
  add.onsubmit = async (e) => {
    e.preventDefault(); const c = add.content.value.trim(); if (!c) return;
    try { await api(`/chats/${chat.id}/memories`, { method: "POST", body: { content: c, kind: "fact", importance: 0.7, pinned: false } }); memorySheet(chat); }
    catch (x) { toast(x.message, true); }
  };
  openSheet("Memory", el);
}

function healthBlock(s) {
  const hl = s.health || {};
  const row = (ok, label, detail) => `<div class="row" style="gap:6px;margin:4px 0"><span>${ok === null ? "⚪" : ok ? "🟢" : "🔴"}</span><span class="grow">${label}</span><span class="hint">${detail}</span></div>`;
  return `<h3>Memory health</h3>
    ${row(hl.scene ? hl.scene === "ok" : null, "Scene tracking", hl.scene === "failed" ? `failing (${hl.scene_fail_streak}× in a row)` : hl.scene ? "working" : "not run yet")}
    ${row(s.summaries_total !== undefined ? true : null, "Story summaries", `${s.summaries_total ?? 0} so far`)}
    ${row(hl.facts_added_last !== undefined ? true : null, "Long-term facts", hl.facts_added_last !== undefined ? `${hl.facts_added_last} added last check` : "not run yet")}
    ${row(s.server_prompt_tokens ? !s.overflow : null, "Prompt fits the model", s.server_prompt_tokens ? `${s.server_prompt_tokens} of ${s.context_size} tokens` : "unknown")}
    ${row(!s.history_dropped_unsummarised, "Nothing dropped", s.history_dropped_unsummarised ? `${s.history_dropped_unsummarised} old message(s) not yet summarised` : "all history kept or summarised")}`;
}

async function contextSheet(chat) {
  const { stats: s, messages } = await api(`/chats/${chat.id}/context`);
  const parts = [["pinned", "Character + persona (pinned)", "#c77dff"], ["summaries", "Story so far", "#7b5cff"], ["memories", "Recalled memories", "#4ade80"],
    ["scene", "Scene", "#f59e0b"], ["history", `Recent messages (${s.history_messages})`, "#38bdf8"]];
  const avail = s.context_size;
  const el = h(`<div>
    <div class="budget">${parts.map(([k, , c]) => `<span style="width:${(100 * s[k]) / avail}%;background:${c}"></span>`).join("")}<span style="width:${(100 * s.reply_reserved) / avail}%;background:#555"></span></div>
    <div class="legend">${parts.map(([k, l, c]) => `<i style="background:${c}"></i><span>${l}</span><span>${s[k]}</span>`).join("")}
      <i style="background:#555"></i><span>Reserved for the reply</span><span>${s.reply_reserved}</span>
      <i></i><b>Total of ${s.context_size}</b><b>${s.total + s.reply_reserved}</b></div>
    ${s.history_dropped_unsummarised ? `<div class="warn" style="margin-top:12px">${s.history_dropped_unsummarised} older message(s) don't fit and aren't summarised yet. They'll be summarised after the next reply.</div>` : ""}
    ${healthBlock(s)}
    <p class="hint">Token counts are estimates, corrected using the real counts your model server reports.</p>
    <details><summary>Show the full prompt</summary><pre class="prompt">${esc(messages.map((m) => `--- ${m.role} ---\n${m.content}`).join("\n\n"))}</pre></details></div>`);
  openSheet("Context budget", el);
}

async function settingsSheet(chat) {
  const personas = await loadPersonas();
  const f = h(`<form><label>Title</label><input type="text" name="title" value="${esc(chat.title)}">
    <label>You are playing as</label><select name="persona_id">${personas.map((p) => `<option value="${p.id}" ${p.id === chat.persona_id ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select>
    ${chat.mode === "scenario" ? `<label>Premise</label><textarea name="premise">${esc(chat.premise)}</textarea>
      <label>Narration style</label><input type="text" name="narrator_style" value="${esc(chat.narrator_style)}">` :
      `<label class="row" style="color:var(--text)"><input type="checkbox" name="proactive" ${chat.proactive ? "checked" : ""}> Let them message me first sometimes</label>`}
    <label>Reply length</label><select name="reply_length">
      ${[["short", "Short (a few sentences)"], ["medium", "Normal (a paragraph or two)"], ["long", "Long (several paragraphs)"]].map(([v, l]) => `<option value="${v}" ${(chat.reply_length || "medium") === v ? "selected" : ""}>${l}</option>`).join("")}</select>
    <label>Author's note</label><textarea name="author_note" placeholder="Short standing instruction added near the end of every prompt, e.g. 'Keep replies under 80 words.'">${esc(chat.author_note)}</textarea>
    <div style="height:14px"></div><button class="primary" style="width:100%">Save</button><div class="err"></div></form>`);
  f.onsubmit = async (e) => {
    e.preventDefault(); const d = formData(f); d.persona_id = Number(d.persona_id) || null;
    try { Object.assign(chat, await api(`/chats/${chat.id}`, { method: "PATCH", body: d })); closeSheet(); toast("Saved"); }
    catch (x) { f.querySelector(".err").textContent = x.message; }
  };
  openSheet("Chat settings", f);
}

// ---------------------------------------------------------------- PWA
if ("serviceWorker" in navigator && (location.protocol === "https:" || location.hostname === "localhost" || location.hostname === "127.0.0.1")) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}
boot().catch((x) => { $app.innerHTML = `<div class="empty">Can't reach the server. ${esc(x.message)}</div>`; });
