// Sends edits to the server and swaps the parts of the page it returns.
const $ = (query, root = document) => root.querySelector(query);
const $$ = (query, root = document) => [...root.querySelectorAll(query)];
const id = $(".project")?.dataset.id.split("/").map(encodeURIComponent).join("/");

let hide;
function toast(text, bad = false) {
  const box = $("#toast");
  box.textContent = text;
  box.className = bad ? "bad show" : "show";
  clearTimeout(hide);
  hide = setTimeout(() => (box.className = ""), bad ? 8000 : 2500);
}

async function send(url, body) {
  const form = body instanceof FormData;
  const answer = await fetch(url, {
    method: "POST",
    headers: form || body === undefined ? {} : { "Content-Type": "application/json" },
    body: form ? body : body === undefined ? undefined : JSON.stringify(body),
  }).catch(() => { throw new Error("Программа не отвечает. Проверьте, что она запущена"); });
  const text = await answer.text();
  if (!answer.ok) throw new Error(text || "Не получилось");
  return text;
}

// Edits go one after another, so a quick second one never overtakes the first.
let line = Promise.resolve();
let waiting = 0;
function queue(work) {
  waiting++;
  const done = line.then(work);
  line = done.catch(() => {}).finally(() => waiting--);
  return done.catch((error) => { toast(error.message, true); throw error; });
}
addEventListener("beforeunload", (event) => { if (waiting) event.preventDefault(); });

// ---- Live parts ----
async function refresh(part) {
  if (part.busy) return void (part.again = true);
  part.busy = true;
  try {
    const answer = await fetch(part.dataset.live);
    if (answer.ok) swap(part, await answer.text());
  } catch { /* the next event tries again */ }
  part.busy = false;
  if (part.again) { part.again = false; refresh(part); }
}

/** Replace a part and keep what is open, focused and playing in it. */
function swap(part, text) {
  if (part.last === text) return;
  part.last = text;
  const fresh = document.createElement("div");
  fresh.innerHTML = text;
  const open = new Map($$("details[data-key]", part).map((d) => [d.dataset.key, d.open]));
  $$("details[data-key]", fresh).forEach((d) => { if (open.has(d.dataset.key)) d.open = open.get(d.dataset.key); });
  const playing = new Map($$("video", part).map((v) => [v.getAttribute("src"), v]));
  $$("video", fresh).forEach((v) => { const old = playing.get(v.getAttribute("src")); if (old && !old.paused) v.replaceWith(old); });
  const focus = part.contains(document.activeElement) && document.activeElement.dataset;
  part.replaceChildren(...fresh.childNodes);
  if (focus?.path) $$("[data-path]", part).find((e) => e.dataset.path === focus.path)?.focus();
}

let soon;
const live = () => $$("[data-live]").forEach(refresh);
if ($("[data-live]")) {
  const events = new EventSource("/events");
  events.addEventListener("change", () => { clearTimeout(soon); soon = setTimeout(live, 150); });
  events.addEventListener("open", live);
  // Takes and keyframes appear on the disk without an event of their own.
  setInterval(() => { if (!document.hidden) live(); }, 3000);
}

// ---- Direction ----
const kinds = {
  text: (v) => v.trim() || null,
  area: (v) => v.trim() || null,
  file: (v) => v.trim() || null,
  number: (v) => (v === "" ? null : Number(v)),
  whole: (v) => (v === "" ? null : Math.round(Number(v))),
  list: (v) => { const all = v.split("\n").map((s) => s.trim()).filter(Boolean); return all.length ? all : null; },
  json: (v) => (v.trim() ? JSON.parse(v) : null),
  answer: (v) => {
    const text = v.trim().toLowerCase();
    if (text === "да") return true;
    if (text === "нет") return false;
    if (/^\d{1,2}$/.test(text)) return Number(text);
    throw new Error("Ответ: да, нет или число до 99");
  },
  moment: (v) => {
    const text = v.trim().toLowerCase().replace(",", ".");
    if (!text) return null;
    const named = { "начало": "start", "конец": "end", "весь шот": "all" }[text];
    if (named) return named;
    if (/^\d+(\.\d+)?$/.test(text)) return Number(text);
    throw new Error("Когда: начало, конец, весь шот или секунда");
  },
};

let later;
function check() {
  const box = $("#verdict");
  if (!box) return;
  clearTimeout(later);
  box.innerHTML = '<p class="muted">Проверяю…</p>';
  later = setTimeout(async () => {
    try { box.innerHTML = await send(box.dataset.check); } catch (error) { toast(error.message, true); }
  }, 600);
}

/** Send an edit. Fields that change other fields get the form drawn anew. */
function edit(change, redraw) {
  return queue(async () => {
    const text = await send(`/api/edit/${id}`, change);
    $("#dirty")?.removeAttribute("hidden");
    if (redraw && $("#editor")) swap($("#editor"), text);
    else if ($("#editor")) $("#editor").last = null;
    check();
  });
}

function reads(input) {
  if (input.dataset.kind === "flag") {
    const usual = input.dataset.default === "true";
    return input.checked === usual ? null : input.checked;
  }
  return kinds[input.dataset.kind](input.value);
}

document.addEventListener("change", async (event) => {
  const input = event.target;
  const data = input.dataset;
  try {
    if (data.path) {
      input.removeAttribute("aria-invalid");
      let value;
      try { value = reads(input); } catch (error) { input.setAttribute("aria-invalid", "true"); return toast(error.message, true); }
      await edit({ op: "set", path: data.path, value }, input.tagName === "SELECT" || data.kind === "file");
    } else if (data.rename) {
      try { await edit({ op: "rename", path: data.rename, value: input.value }, true); } catch { input.value = input.defaultValue; }
    } else if (input.closest("[data-members]")) {
      const group = input.closest("[data-members]");
      const names = $$("input:checked", group).map((i) => i.value);
      await edit({ op: "set", path: group.dataset.members, value: names.length ? names : null }, true);
    } else if (data.upload) {
      const form = new FormData();
      form.append("file", input.files[0]);
      const name = await queue(() => send(`/api/upload/${id}`, form));
      await edit({ op: "set", path: data.upload, value: name }, true);
    } else if (data.setting) {
      const value = input.type === "number" ? Number(input.value) : input.value;
      await queue(() => send("/api/settings", { [data.setting]: value }));
    } else if (data.note) {
      await savePlot();
    } else if (data.picture) {
      await savePictures();
    }
  } catch { /* already shown */ }
});

document.addEventListener("click", async (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  const data = button.dataset;
  if (data.confirm && !confirm(data.confirm)) return;
  try {
    if (data.op) {
      const change = { op: data.op, path: data.at };
      if (data.value) change.value = JSON.parse(data.value);
      if (data.stem) change.stem = data.stem;
      await edit(change, true);
    } else if (data.save !== undefined) {
      await queue(async () => { $("#verdict").innerHTML = await send(`/api/save/${id}`); });
      $("#dirty").hidden = true;
      toast("Сохранено и проверено");
    } else if (data.raw !== undefined) {
      await queue(() => send(`/api/raw/${id}`, { text: $("#raw-text").value }));
      location.reload();
    } else if (data.run) {
      if (data.run === "rewrite" || data.run === "write") await savePlot();
      await queue(() => send(`/api/run/${data.run}/${id}`));
      toast("Поставлено в очередь");
      live();
    } else if (data.post) {
      const text = await queue(() => send(data.post));
      if (data.into) $(data.into).innerHTML = text;
    } else if (data.toggle) {
      $(data.toggle).toggleAttribute("hidden");
    } else if (data.zoom) {
      $("#zoom img").src = data.zoom;
      $("#zoom").showModal();
    } else if (button.closest("#zoom")) {
      $("#zoom").close();
    } else if (data.picture === "remove") {
      button.closest(".picture").remove();
      await savePictures();
    }
    if (data.reload !== undefined) location.reload();
  } catch { /* already shown */ }
});

document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (!form.dataset.form) return;
  event.preventDefault();
  try {
    const answer = await queue(() => send(form.dataset.form, Object.fromEntries(new FormData(form))));
    location.href = JSON.parse(answer).go;
  } catch { /* already shown */ }
});

// ---- Plot ----
function savePlot() {
  const form = {};
  for (const input of $$("[data-note]")) {
    const { note } = input.dataset;
    form[note] = input.type === "checkbox" ? input.checked : input.type === "number" ? (input.value ? Number(input.value) : null) : input.value;
  }
  return queue(() => send(`/api/plot/${id}`, form));
}

function savePictures() {
  const pictures = $$("#pictures .picture").map((row) => ({
    file: row.dataset.file,
    name: $("[data-picture=name]", row).value,
    kind: $("[data-picture=kind]", row).value,
  }));
  return queue(() => send(`/api/plot/${id}`, { pictures }));
}

async function addPictures(files) {
  for (const file of files) {
    const form = new FormData();
    form.append("file", file);
    try { $("#pictures").insertAdjacentHTML("beforeend", await queue(() => send(`/api/picture/${id}`, form))); } catch { /* shown */ }
  }
  await savePictures();
}

const plot = $("#plot");
if (plot) {
  let typing;
  plot.addEventListener("input", () => { clearTimeout(typing); typing = setTimeout(() => savePlot().catch(() => {}), 800); });
  $("#picture-file").addEventListener("change", (event) => { addPictures([...event.target.files]); event.target.value = ""; });
  $("#plot-file").addEventListener("change", async (event) => { plot.value = (await event.target.files[0].text()).replace(/^\uFEFF/, ""); savePlot(); event.target.value = ""; });
  const drop = $("#drop");
  addEventListener("dragover", (event) => { event.preventDefault(); drop.classList.add("over"); });
  addEventListener("dragleave", () => drop.classList.remove("over"));
  addEventListener("drop", (event) => { event.preventDefault(); drop.classList.remove("over"); addPictures([...event.dataTransfer.files]); });
  // A finished rewrite changes the text on the disk.
  const part = $("[data-live^='/part/plot']");
  let was = $(".badge.run, .badge.wait", part) !== null;
  new MutationObserver(() => {
    const now = $(".badge.run, .badge.wait", part) !== null;
    if (was && !now && $("section[aria-label='Правка сюжета'] .badge.done", part)) location.reload();
    was = now;
  }).observe(part, { childList: true });
}

$("[data-filter]")?.addEventListener("input", (event) => {
  const text = event.target.value.trim().toLowerCase();
  $$(event.target.dataset.filter).forEach((row) => (row.hidden = !row.textContent.toLowerCase().includes(text)));
});
check();
