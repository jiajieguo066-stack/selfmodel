const state = {
  snapshot: null,
  nodes: [],
  links: [],
  layers: { root: true, volume: true, face: true, point: true, line: true },
  query: "",
  asOf: null,
  selected: null,
  hover: null,
  settled: false,
};

const canvas = document.getElementById("graph");
const ctx = canvas.getContext("2d");

function api(path, options) {
  return fetch(path, Object.assign({ credentials: "same-origin" }, options || {})).then(async (res) => {
    if (!res.ok) throw new Error(await res.text());
    const type = res.headers.get("content-type") || "";
    return type.includes("application/json") ? res.json() : res.text();
  });
}

function resize() {
  const rect = canvas.getBoundingClientRect();
  canvas.width = Math.floor(rect.width * devicePixelRatio);
  canvas.height = Math.floor(rect.height * devicePixelRatio);
  ctx.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
}

function colorFor(kind) {
  return { root: "#f2c14e", volume: "#7aa2ff", face: "#d08cff", point: "#7ee0c8", context: "#8b9bb0" }[kind] || "#fff";
}

function buildGraph(snapshot) {
  const nodes = [];
  const links = [];
  const byId = {};
  const add = (node) => {
    nodes.push(node);
    byId[node.id] = node;
  };
  if (snapshot.root) {
    add({ id: snapshot.root.id, kind: "root", label: snapshot.root.signature, raw: snapshot.root, r: 18 });
  }
  (snapshot.volumes || []).forEach((item) => {
    add({ id: item.id, kind: "volume", label: item.signature, raw: item, r: 12 });
    if (snapshot.root) links.push({ source: snapshot.root.id, target: item.id, kind: "hierarchy" });
  });
  (snapshot.faces || []).forEach((item) => {
    add({ id: item.id, kind: "face", label: item.signature, raw: item, r: 9 });
    const parent = (snapshot.volumes || []).find((vol) => (vol.members || []).includes(item.id));
    if (parent) links.push({ source: parent.id, target: item.id, kind: "hierarchy" });
    else if (snapshot.root) links.push({ source: snapshot.root.id, target: item.id, kind: "hierarchy" });
  });
  (snapshot.points || []).forEach((item) => {
    if (!item.is_latest || item.status !== "active") return;
    add({ id: item.id, kind: "point", label: item.content, raw: item, r: 5 });
    const face = (snapshot.faces || []).find((f) => (f.members || []).includes(item.id));
    if (face) links.push({ source: face.id, target: item.id, kind: "hierarchy" });
  });
  (snapshot.lines || []).forEach((line) => {
    if (byId[line.source] && byId[line.target]) {
      links.push({ source: line.source, target: line.target, kind: line.kind, raw: line });
    }
  });
  layoutGraph(nodes, links);
  state.nodes = nodes;
  state.links = links;
  state.settled = true;
}

function layoutGraph(nodes, links) {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const cx = width / 2;
  const cy = height / 2;
  const maxR = Math.max(110, Math.min(width, height) * 0.42);
  const byKind = { root: [], volume: [], face: [], point: [] };
  nodes.forEach((node) => (byKind[node.kind] || byKind.point).push(node));
  byKind.root.forEach((node) => {
    node.x = cx;
    node.y = cy;
  });
  placeRing(byKind.volume, cx, cy, Math.min(130, maxR * 0.42));
  placeRing(byKind.face, cx, cy, Math.min(230, maxR * 0.78));
  const faces = byKind.face;
  byKind.point.forEach((point, index) => {
    const parentLink = links.find((link) => link.target === point.id && faces.some((face) => face.id === link.source));
    const parent = parentLink ? faces.find((face) => face.id === parentLink.source) : null;
    const siblings = byKind.point.filter((item) => {
      const link = links.find((entry) => entry.target === item.id && faces.some((face) => face.id === entry.source));
      return (link && parent && link.source === parent.id) || (!link && !parent);
    });
    const slot = Math.max(siblings.indexOf(point), 0);
    const count = Math.max(siblings.length, 1);
    if (parent) {
      const angle = (slot / count) * Math.PI * 2 - Math.PI / 2;
      const radius = Math.min(34, maxR * 0.16) + (slot % 3) * 8;
      point.x = parent.x + Math.cos(angle) * radius;
      point.y = parent.y + Math.sin(angle) * radius;
    } else {
      const angle = (index / Math.max(byKind.point.length, 1)) * Math.PI * 2;
      point.x = cx + Math.cos(angle) * maxR * 0.86;
      point.y = cy + Math.sin(angle) * maxR * 0.86;
    }
    point.x = Math.min(Math.max(point.x, 16), width - 16);
    point.y = Math.min(Math.max(point.y, 16), height - 16);
  });
}

function placeRing(items, cx, cy, radius) {
  items.forEach((node, index) => {
    const angle = (index / Math.max(items.length, 1)) * Math.PI * 2 - Math.PI / 2;
    node.x = cx + Math.cos(angle) * radius;
    node.y = cy + Math.sin(angle) * radius;
  });
}

function visible(node) {
  if (!state.layers[node.kind]) return false;
  if (!state.query) return true;
  return (node.label || "").toLowerCase().includes(state.query);
}

function draw() {
  const w = canvas.clientWidth;
  const h = canvas.clientHeight;
  ctx.clearRect(0, 0, w, h);
  state.links.forEach((link) => {
    const a = state.nodes.find((n) => n.id === link.source);
    const b = state.nodes.find((n) => n.id === link.target);
    if (!a || !b || !visible(a) || !visible(b)) return;
    if (link.kind !== "hierarchy" && !state.layers.line) return;
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x, b.y);
    ctx.strokeStyle = link.kind === "evolution" ? "rgba(242,193,78,0.45)" : "rgba(139,155,176,0.28)";
    ctx.lineWidth = link.kind === "hierarchy" ? 1 : 1.4;
    ctx.stroke();
  });
  state.nodes.filter(visible).forEach((node) => {
    ctx.beginPath();
    ctx.arc(node.x, node.y, node.r, 0, Math.PI * 2);
    ctx.fillStyle = colorFor(node.kind);
    ctx.globalAlpha = state.selected && state.selected.id !== node.id ? 0.55 : 1;
    ctx.fill();
    ctx.globalAlpha = 1;
    const narrow = canvas.clientWidth < 640;
    const showLabel = (!narrow && node.kind !== "point") || state.query || (state.selected && state.selected.id === node.id);
    if (showLabel) {
      ctx.fillStyle = "#dbe6f3";
      ctx.font = "12px ui-sans-serif, system-ui, sans-serif";
      ctx.fillText((node.label || "").slice(0, 36), node.x + node.r + 4, node.y + 4);
    }
  });
}

function loop() {
  draw();
  requestAnimationFrame(loop);
}

function hitTest(x, y) {
  return state.nodes.filter(visible).slice().reverse().find((node) => Math.hypot(node.x - x, node.y - y) <= node.r + 6);
}

async function openDrawer(node) {
  state.selected = node;
  const drawer = document.getElementById("drawer");
  drawer.classList.remove("hidden");
  document.querySelectorAll("[data-drawer]").forEach((btn) => btn.classList.toggle("active", btn.dataset.drawer === "overview"));
  ["overview", "evidence", "history"].forEach((name) => {
    document.getElementById(`drawer-${name}`).classList.toggle("hidden", name !== "overview");
  });
  document.getElementById("drawer-kind").textContent = node.kind;
  document.getElementById("drawer-title").textContent = (node.label || node.id).slice(0, 120);
  document.getElementById("drawer-body").textContent = node.raw.content || node.raw.signature || "";
  const evidence = await api(`/model/evidence?ref=${encodeURIComponent(node.id)}${state.asOf ? `&as_of=${encodeURIComponent(state.asOf)}` : ""}`);
  document.getElementById("drawer-overview").innerHTML = `<div class="card"><small>${node.id}</small><p>${evidence.label || ""}</p></div>`;
  document.getElementById("drawer-evidence").innerHTML = (evidence.sources || []).map((item) => `<div class="card"><strong>${item.label}</strong><br><small>${item.reference}</small></div>`).join("")
    + `<p class="hint">Nearby context is not direct proof.</p>`
    + (evidence.context || []).map((item) => `<div class="card"><strong>${item.label}</strong><br><small>${item.note || item.reference}</small></div>`).join("");
  document.getElementById("drawer-history").innerHTML = (evidence.history || []).map((item) => `<div class="card"><strong>${item.relation}</strong><p>${item.label}</p></div>`).join("") || "<p class='hint'>No predecessor or successor.</p>";
  if (window.innerWidth <= 980) {
    drawer.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
}

async function loadGraph() {
  const suffix = state.asOf ? `?as_of=${encodeURIComponent(state.asOf)}` : "";
  const payload = await api(`/model/graph${suffix}`);
  state.snapshot = payload.model;
  const root = state.snapshot.root;
  document.getElementById("root-line").textContent = root ? root.signature : "The model is still forming.";
  resize();
  buildGraph(state.snapshot);
}

function setTab(name) {
  document.querySelectorAll(".tabs button").forEach((btn) => btn.classList.toggle("active", btn.dataset.tab === name));
  document.querySelectorAll(".panel").forEach((panel) => panel.classList.toggle("active", panel.id === `tab-${name}`));
  document.title = `SelfModel · ${name}`;
  if (name === "status") refreshStatus();
  if (name === "graph") {
    resize();
    if (state.snapshot) buildGraph(state.snapshot);
  }
}

async function refreshStatus() {
  const status = await api("/status");
  document.getElementById("status-view").textContent = JSON.stringify(status, null, 2);
}

document.querySelectorAll(".tabs button").forEach((btn) => btn.addEventListener("click", () => setTab(btn.dataset.tab)));
document.querySelectorAll("[data-layer]").forEach((input) => {
  input.addEventListener("change", () => {
    state.layers[input.dataset.layer] = input.checked;
  });
});
document.getElementById("graph-search").addEventListener("input", (event) => {
  state.query = event.target.value.trim().toLowerCase();
});
document.getElementById("drawer-close").addEventListener("click", () => {
  document.getElementById("drawer").classList.add("hidden");
  state.selected = null;
});
document.querySelectorAll("[data-drawer]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("[data-drawer]").forEach((other) => other.classList.toggle("active", other === btn));
    ["overview", "evidence", "history"].forEach((name) => {
      document.getElementById(`drawer-${name}`).classList.toggle("hidden", name !== btn.dataset.drawer);
    });
  });
});
canvas.addEventListener("click", (event) => {
  const rect = canvas.getBoundingClientRect();
  const node = hitTest(event.clientX - rect.left, event.clientY - rect.top);
  if (node) openDrawer(node);
});

const slider = document.getElementById("as-of");
slider.addEventListener("input", async () => {
  if (!state.snapshot) return;
  const stamps = (state.snapshot.points || []).map((p) => p.occurred_at || p.created_at).filter(Boolean).sort();
  if (!stamps.length || slider.value === "100") {
    state.asOf = null;
    document.getElementById("as-of-label").textContent = "Now";
  } else {
    const idx = Math.floor((Number(slider.value) / 100) * (stamps.length - 1));
    state.asOf = stamps[idx];
    document.getElementById("as-of-label").textContent = state.asOf;
  }
  document.getElementById("drawer").classList.add("hidden");
  await loadGraph();
});

document.getElementById("search-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const q = document.getElementById("search-q").value;
  const payload = await api(`/model/search?q=${encodeURIComponent(q)}`);
  document.getElementById("search-results").innerHTML = (payload.results || []).map((item) => `<div class="card"><strong>${item.file_name}</strong><p>${item.content}</p><small>${item.id}</small></div>`).join("") || "<p>No matches.</p>";
});

document.getElementById("remember-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const content = document.getElementById("remember-text").value;
  const payload = await api("/model/remember", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ content }) });
  document.getElementById("edit-result").textContent = JSON.stringify(payload, null, 2);
  await refreshStatus();
});

document.getElementById("correct-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const payload = await api("/model/correct", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      target_id: document.getElementById("correct-id").value,
      replacement: document.getElementById("correct-text").value,
    }),
  });
  document.getElementById("edit-result").textContent = JSON.stringify(payload, null, 2);
  await refreshStatus();
});
document.getElementById("revoke-btn").addEventListener("click", async () => {
  const payload = await api("/model/correct", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target_id: document.getElementById("correct-id").value, revoke: true }),
  });
  document.getElementById("edit-result").textContent = JSON.stringify(payload, null, 2);
  await refreshStatus();
});

async function boot() {
  resize();
  window.addEventListener("resize", () => {
    resize();
    if (state.snapshot) buildGraph(state.snapshot);
  });
  await loadGraph();
  const human = await api("/model/human");
  document.getElementById("human-view").textContent = human.markdown || "HUMAN.md is not written yet.";
  await refreshStatus();
  document.title = "SelfModel · graph";
  loop();
}

boot().catch((err) => {
  document.getElementById("root-line").textContent = String(err);
});
