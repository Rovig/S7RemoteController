"use strict";

/* Interface du robot : interroge /api/state, dessine le plan, envoie les commandes. */

const $ = (sel) => document.querySelector(sel);
const ACCENT = [47, 59, 209];
const PLASTER = [238, 240, 236];
const POLL_MS = 2500;
const POLL_HIDDEN_MS = 20000;
const MAP_SCALE = 4; // = maprender.MAP_SCALE (vérifié par tests/test_contract.py)
const SEND_EVERY_MS = 200; // télécommande : un ordre toutes les 200 ms, chacun dure gamepad.MOVE_MS
const MIN_ZONE_M = 0.5; // = zones.MIN_SIDE_M
const APP_VERSION = document.querySelector('meta[name="app-version"]').content;

const store = {
  get(key, fallback) {
    try { const v = localStorage.getItem(key); return v === null ? fallback : JSON.parse(v); } catch { return fallback; }
  },
  set(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* stockage indisponible */ }
  },
};

const S = {
  data: null,
  offline: false,
  meta: null,          // métadonnées de la carte (version courante)
  mapVersion: "",
  sig: {},             // empreintes du dernier rendu, pour ne pas reconstruire à chaque interrogation
  base: null,          // ImageData d'origine
  w: 0, h: 0,
  roomAt: null,        // Uint8Array : index de pièce (+1) pour chaque pixel
  rooms: [],           // pièces dans l'ordre de l'index
  labelAt: new Map(),  // id de pièce -> {x, y} en pixels image
  selected: new Set(),
  rotation: store.get("roborock.rotation", 0),
  repeat: 1,
  busy: false,
  timer: null,
};

/* ------------------------------------------------------------ utilitaires */

const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const mix = (a, b, t) => Math.round(a + (b - a) * t);
const listFr = (() => {
  try { const f = new Intl.ListFormat("fr", { style: "long", type: "conjunction" }); return (xs) => f.format(xs); }
  catch { return (xs) => xs.join(", "); }
})();
const num = (n, digits = 0) => Number(n).toLocaleString("fr-FR", { maximumFractionDigits: digits });

function roomName(id) {
  const room = S.data.rooms.find((r) => r.id === id);
  return room ? room.name : `Pièce ${id}`; // le robot peut être dans une zone sans nom
}

function selectionPhrase() {
  const names = [...S.selected].map(roomName);
  if (names.length > 3) return `${names.length} pièces`;
  return listFr(names);
}

let toastTimer = null;
function toast(text, tone = "") {
  const el = $("#toast");
  el.textContent = text;
  el.dataset.tone = tone;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), tone === "error" ? 6000 : 3000);
}

/* ------------------------------------------------------------ réseau */

async function poll() {
  clearTimeout(S.timer);
  try {
    const res = await fetch("/api/state", { cache: "no-store" });
    if (!res.ok && res.status !== 503) throw new Error(res.statusText);
    const data = await res.json();
    S.offline = false;
    apply(data);
  } catch {
    S.offline = true;
    renderHeader();
    renderNotices();
  }
  S.timer = setTimeout(poll, document.hidden ? POLL_HIDDEN_MS : POLL_MS);
}

document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });

async function post(url, body) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  let data = {};
  try { data = await res.json(); } catch { /* corps vide */ }
  if (!res.ok) throw new Error(data.error || "Le serveur n'a pas pu envoyer la commande.");
  return data;
}

const DONE = {
  start: "Nettoyage lancé",
  resume: "Nettoyage repris",
  pause: "Robot en pause",
  stop: "Nettoyage arrêté",
  home: "Le robot rentre à la base",
  locate: "Le robot sonne",
  rc_end: "Pilotage arrêté",
  rc_start: "Télécommande prête",
  clean_here: "Le robot aspire autour de lui",
  zone: "Nettoyage de la zone lancé",
  vacuum_only: "Nettoyage lancé sans eau. Le débit d'eau reste sur Arrêt.",
};

async function act(action, extra = {}) {
  if (S.busy) return false;
  let ok = false;
  S.busy = true;
  renderControls();
  try {
    await post("/api/action", { action, ...extra });
    toast(extra.toast || DONE[extra.done || action]);
    if (extra.rooms?.length) {
      S.selected.clear();
      renderSelection();
    }
    if (action === "clean_zone") endZone();
    ok = true;
  } catch (err) {
    toast(err.message, "error");
  } finally {
    S.busy = false;
    setTimeout(poll, 800);
    renderControls();
  }
  return ok;
}

/* ------------------------------------------------------------ rendu général */

function apply(data) {
  if (data.version !== APP_VERSION) {
    // Le Pi a été mis à jour : on recharge, sinon cette page enverrait des ordres périmés.
    location.reload();
    return;
  }
  S.data = data;
  renderHeader();
  renderNotices();
  if (data.map && data.map.version !== S.mapVersion) {
    loadMap(data.map);
  } else if (data.map) {
    S.meta = data.map;
    renderOverlay();
  }
  renderRooms();
  renderControls();
  renderSettings();
  renderSpotSize();
  renderSound();
  renderPad();
  renderCare();
  renderDrive();
}

function renderPad() {
  const pad = S.data?.gamepad;
  const panel = $("#pad-panel");
  panel.hidden = !pad || !pad.available || S.offline;
  if (panel.hidden) return;
  const status = $("#pad-status");
  if (pad.connected) {
    status.dataset.driving = String(pad.driving);
    status.innerHTML = pad.driving
      ? `<strong>Pilotage en cours</strong> avec ${esc(pad.name)}.`
      : `<strong>${esc(pad.name)}</strong> est branchée. Appuyez sur le bouton du bas pour piloter.`;
  } else {
    status.dataset.driving = "false";
    status.textContent = "Branchez une manette sur le Raspberry Pi (USB ou Bluetooth) pour piloter le robot.";
  }
  $("#pad-keys").hidden = !pad.connected;
}

function family() {
  if (S.offline) return "offline";
  return S.data?.status?.family || "";
}

function renderHeader() {
  const d = S.data;
  const st = d?.status;
  $("#robot-name").textContent = d?.robot?.name || "Robot aspirateur";
  const dot = $("#state-dot");
  dot.dataset.family = family();
  let label = "Connexion…";
  if (S.offline) label = "Hors de portée";
  else if (d?.setup_needed) label = "À configurer";
  else if (st) label = st.label;
  else if (d?.robot) label = "Injoignable";
  $("#state-label").textContent = label;
  document.title = st ? `${st.label} · Robot` : "Robot aspirateur";

  let live = "";
  if (st && !S.offline) {
    const here = S.meta?.current_room;
    const area = num(st.clean_area, 1);
    if (st.family === "remote") {
      live = S.data?.gamepad?.connected ? "Pilotage à la manette" : "Pilotage manuel";
    } else if (st.family === "spot") {
      live = `Nettoyage localisé depuis ${st.clean_minutes} min`;
    } else if (st.family === "cleaning" || st.family === "paused") {
      live = `Depuis ${st.clean_minutes} min, ${area} m² nettoyés`;
      if (here && st.family === "cleaning") live += `. Pièce en cours : ${roomName(here)}`;
    } else if (st.family === "returning") {
      live = `${area} m² nettoyés en ${st.clean_minutes} min`;
    } else if (st.clean_minutes > 0) {
      live = `Dernier nettoyage : ${area} m² en ${st.clean_minutes} min`;
    }
  }
  $("#live").textContent = live;

  const bat = $("#battery");
  if (st && st.battery != null && !S.offline) {
    bat.hidden = false;
    $("#battery-text").textContent = `${st.battery} %`;
    $("#battery-fill").setAttribute("width", String(Math.max(1.5, 23 * st.battery / 100)));
    bat.dataset.charging = String(!!st.charging);
    bat.dataset.level = st.battery <= 20 ? "low" : "ok";
    bat.setAttribute("aria-label", `Batterie ${st.battery} %${st.charging ? ", en charge" : ""}`);
  } else {
    bat.hidden = true;
  }
}

function renderNotices() {
  const d = S.data;
  const items = [];
  if (S.offline) {
    items.push(["error", "<strong>Le serveur ne répond pas.</strong> Vérifiez que le Raspberry Pi est allumé et que vous êtes sur le Wi-Fi de la maison."]);
  } else if (d?.setup_needed) {
    items.push(["error", "<strong>Le compte Roborock n'est pas encore relié.</strong> Sur le Raspberry Pi, lancez <code>./venv/bin/python login.py</code> puis redémarrez le service."]);
  } else if (d && !d.ready && d.message) {
    items.push(["", esc(d.message)]);
  }
  const st = d?.status;
  if (st?.error_label && !S.offline) {
    items.push(["error", `<strong>${esc(st.error_label)}.</strong> Vérifiez le robot, puis relancez le nettoyage.`]);
  }
  if (d?.demo) {
    items.push(["demo", "Mode démo : le robot et l'appartement sont simulés."]);
  }
  $("#notices").innerHTML = items.map(([tone, html]) => `<p class="notice" data-tone="${tone}">${html}</p>`).join("");
}

/* ------------------------------------------------------------ plan */

function loadMap(meta) {
  const img = new Image();
  img.onload = () => {
    const c = document.createElement("canvas");
    c.width = img.naturalWidth;
    c.height = img.naturalHeight;
    const ctx = c.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(img, 0, 0);
    S.base = ctx.getImageData(0, 0, c.width, c.height);
    S.w = c.width;
    S.h = c.height;
    S.meta = meta;
    S.mapVersion = meta.version;
    indexRooms();
    renderMap();
    renderRooms();
  };
  img.src = `/api/map.png?v=${meta.version}`;
}

/* Chaque pièce a une couleur unique : on retrouve la pièce d'un pixel par sa couleur. */
function indexRooms() {
  const { w, h } = S;
  const px = S.base.data;
  S.rooms = S.meta.rooms;
  const byColor = new Map(S.rooms.map((r, i) => [(r.color[0] << 16) | (r.color[1] << 8) | r.color[2], i + 1]));
  S.roomAt = new Uint8Array(w * h);
  for (let p = 0; p < w * h; p++) {
    const i = p * 4;
    S.roomAt[p] = byColor.get((px[i] << 16) | (px[i + 1] << 8) | px[i + 2]) || 0;
  }

  // Étiquette de chaque pièce : le point de la pièce le plus proche de son centre,
  // à distance des murs quand c'est possible (pièces en L, couloirs).
  const samples = new Map();
  for (let y = 0; y < h; y += MAP_SCALE) {
    for (let x = 0; x < w; x += MAP_SCALE) {
      const r = S.roomAt[y * w + x];
      if (!r) continue;
      if (!samples.has(r)) samples.set(r, []);
      samples.get(r).push([x, y]);
    }
  }
  const margin = 10 * MAP_SCALE;
  const clear = (x, y, r) =>
    [[0, 0], [margin, 0], [-margin, 0], [0, margin], [0, -margin]].every(([dx, dy]) => roomIndexAt(x + dx, y + dy) === r);
  S.labelAt = new Map();
  for (const [r, pts] of samples) {
    const cx = pts.reduce((sum, p) => sum + p[0], 0) / pts.length;
    const cy = pts.reduce((sum, p) => sum + p[1], 0) / pts.length;
    const cost = ([x, y]) => (x - cx) ** 2 + (y - cy) ** 2 + (clear(x, y, r) ? 0 : 1e12);
    const best = pts.reduce((a, b) => (cost(b) < cost(a) ? b : a));
    S.labelAt.set(S.rooms[r - 1].id, { x: best[0], y: best[1] });
  }
}

/* Index (+1) de la pièce sous un pixel de l'image d'origine, 0 si aucune ou hors du plan. */
function roomIndexAt(x, y) {
  x = Math.floor(x);
  y = Math.floor(y);
  return x >= 0 && y >= 0 && x < S.w && y < S.h ? S.roomAt[y * S.w + x] : 0;
}

/* Rotation du plan par quarts de tour : de l'image d'origine vers l'écran, et retour. */
function rotatedSize() {
  return S.rotation % 180 === 0 ? [S.w, S.h] : [S.h, S.w];
}
function toView(x, y) {
  switch (S.rotation) {
    case 90: return [S.h - y, x];
    case 180: return [S.w - x, S.h - y];
    case 270: return [y, S.w - x];
    default: return [x, y];
  }
}
function fromView(x, y) {
  switch (S.rotation) {
    case 90: return [y, S.h - x];
    case 180: return [S.w - x, S.h - y];
    case 270: return [S.w - y, x];
    default: return [x, y];
  }
}
function rotateTransform() {
  switch (S.rotation) {
    case 90: return `translate(${S.h} 0) rotate(90)`;
    case 180: return `translate(${S.w} ${S.h}) rotate(180)`;
    case 270: return `translate(0 ${S.w}) rotate(270)`;
    default: return "";
  }
}

function renderMap() {
  if (!S.base) return;
  const { w, h } = S;
  const src = S.base.data;
  const out = new ImageData(w, h);
  const o = out.data;
  const sel = S.selected.size > 0;
  const chosen = new Uint8Array(S.rooms.length + 1);
  S.rooms.forEach((r, i) => { chosen[i + 1] = S.selected.has(r.id) ? 1 : 0; });
  for (let p = 0, i = 0; p < w * h; p++, i += 4) {
    let r = src[i], g = src[i + 1], b = src[i + 2];
    const room = S.roomAt[p];
    if (sel && room) {
      if (chosen[room]) { r = mix(r, ACCENT[0], 0.8); g = mix(g, ACCENT[1], 0.8); b = mix(b, ACCENT[2], 0.8); }
      else { r = mix(r, PLASTER[0], 0.55); g = mix(g, PLASTER[1], 0.55); b = mix(b, PLASTER[2], 0.55); }
    }
    o[i] = r; o[i + 1] = g; o[i + 2] = b; o[i + 3] = src[i + 3];
  }
  const tmp = document.createElement("canvas");
  tmp.width = w; tmp.height = h;
  tmp.getContext("2d").putImageData(out, 0, 0);

  const [vw, vh] = rotatedSize();
  const canvas = $("#map");
  canvas.width = vw;
  canvas.height = vh;
  const ctx = canvas.getContext("2d");
  ctx.save();
  if (S.rotation === 90) { ctx.translate(h, 0); ctx.rotate(Math.PI / 2); }
  else if (S.rotation === 180) { ctx.translate(w, h); ctx.rotate(Math.PI); }
  else if (S.rotation === 270) { ctx.translate(0, w); ctx.rotate(-Math.PI / 2); }
  ctx.drawImage(tmp, 0, 0);
  ctx.restore();

  $("#frame").hidden = false;
  $("#stage-empty").hidden = true;
  renderOverlay();
}

/* Unités du plan par pixel d'écran : pour garder textes et robot lisibles sur mobile. */
function unitsPerPx() {
  const canvas = $("#map");
  return canvas.width / canvas.getBoundingClientRect().width;
}

function changed(name, value) {
  const sig = JSON.stringify(value);
  if (S.sig[name] === sig) return false;
  S.sig[name] = sig;
  return true;
}

function renderOverlay() {
  if (!S.base || !S.meta) return;
  const svg = $("#overlay");
  const [vw, vh] = rotatedSize();
  const k = unitsPerPx();
  const spot = S.data.settings.spot_size;
  if (!changed("overlay", [S.mapVersion, S.rotation, k.toFixed(3), [...S.selected], family(), zone.rect, spot])) return;
  svg.setAttribute("viewBox", `0 0 ${vw} ${vh}`);
  const m = S.meta;
  const cleaning = family() === "cleaning" || family() === "remote";
  let inner = "";

  if (m.path && m.path.length > 1) {
    const pts = m.path.map(([x, y]) => `${x},${y}`).join(" ");
    inner += `<polyline class="path-line" points="${pts}" stroke-width="${1.6 * k}"/>`;
  }
  if (m.charger) {
    const r = Math.max(9, 8 * k);
    inner += `<g transform="translate(${m.charger.x} ${m.charger.y})">
      <rect class="dock-body" x="${-r}" y="${-r}" width="${2 * r}" height="${2 * r}" rx="${r * 0.35}"/>
      <path class="dock-bolt" transform="scale(${r / 10})" d="M1.5-7 -4.5 1h4l-1.5 6 6-8h-4z"/></g>`;
  }
  if (zone.rect) {
    const [x0, y0, x1, y1] = zone.rect;
    inner += `<rect class="zone-rect" x="${Math.min(x0, x1)}" y="${Math.min(y0, y1)}" width="${Math.abs(x1 - x0)}"
      height="${Math.abs(y1 - y0)}" rx="${3 * k}" stroke-width="${2 * k}"/>`;
  }
  if (m.robot && family() === "remote") {
    // Ce que « Aspirer ici » nettoierait : un carré autour du robot.
    const half = (spot * m.px_per_m) / 2;
    inner += `<rect class="spot-zone" x="${m.robot.x - half}" y="${m.robot.y - half}" width="${2 * half}" height="${2 * half}"
      stroke-width="${1.5 * k}" stroke-dasharray="${6 * k} ${4 * k}"/>`;
  }
  if (m.robot) {
    const r = Math.max(15, 11 * k);
    const a = -m.robot.a; // cap du robot, en degrés, sens trigonométrique
    inner += `<g transform="translate(${m.robot.x} ${m.robot.y})">
      <circle class="robot-halo" r="${r}"/>
      <g transform="rotate(${a})">
        <circle class="robot-body" r="${r}" stroke-width="${r * 0.16}"/>
        <circle class="robot-lidar" r="${r * 0.34}"/>
        <circle class="robot-nose" cx="${r * 0.66}" r="${r * 0.17}"/>
      </g></g>`;
  }

  let labels = "";
  const shownPx = $("#map").getBoundingClientRect().width;
  const basePx = Math.min(17, Math.max(12.5, 11 + shownPx / 150));
  for (const room of S.rooms) {
    const p = S.labelAt.get(room.id);
    const [x, y] = toView(p.x, p.y);
    const on = S.selected.has(room.id);
    const fit = fitLabel(room, x, y, basePx * k, 10 * k);
    const lh = fit.size * 1.15;
    const tspans = fit.lines.map((line, i) =>
      `<tspan x="${x}" dy="${i === 0 ? -((fit.lines.length - 1) * lh) / 2 : lh}">${esc(line)}</tspan>`).join("");
    labels += `<text class="room-label${on ? " on" : ""}" x="${x}" y="${y}" font-size="${fit.size}" stroke-width="${3.2 * k}">${tspans}</text>`;
  }
  svg.innerHTML = `<g class="${cleaning ? "cleaning" : ""}" transform="${rotateTransform()}">${inner}</g>${labels}`;
}

/* Les noms doivent tenir dans leur pièce : retour à la ligne, puis texte plus petit. */
const measureCtx = document.createElement("canvas").getContext("2d");
function textWidth(text, size) {
  measureCtx.font = `700 ${size}px "Atkinson Hyperlegible", system-ui, sans-serif`;
  return measureCtx.measureText(text).width;
}
function roomSpan(roomIndex, vx, vy) {
  // Largeur de la pièce à hauteur de l'étiquette, dans le sens de lecture à l'écran.
  const inRoom = (x) => roomIndexAt(...fromView(x, vy)) === roomIndex;
  let left = vx, right = vx;
  while (inRoom(left - MAP_SCALE)) left -= MAP_SCALE;
  while (inRoom(right + MAP_SCALE)) right += MAP_SCALE;
  return Math.max(MAP_SCALE, right - left);
}
function fitLabel(room, vx, vy, size, minSize) {
  const index = S.rooms.indexOf(room) + 1;
  const room_w = roomSpan(index, vx, vy) * 0.88;
  let lines = [room.name];
  let widest = textWidth(room.name, size);
  if (widest > room_w && room.name.includes(" ")) {
    const words = room.name.split(" ");
    let best = null;
    for (let i = 1; i < words.length; i++) {
      const pair = [words.slice(0, i).join(" "), words.slice(i).join(" ")];
      const wmax = Math.max(textWidth(pair[0], size), textWidth(pair[1], size));
      if (!best || wmax < best.w) best = { lines: pair, w: wmax };
    }
    lines = best.lines;
    widest = best.w;
  }
  if (widest > room_w) size = Math.max(minSize, size * room_w / widest);
  return { lines, size };
}

function roomFromView(vx, vy) {
  const [x0, y0] = fromView(vx, vy);
  let hit = roomIndexAt(x0, y0);
  // Le doigt tombe parfois sur un mur ou une porte : on cherche la pièce la plus proche.
  for (let rad = 3; !hit && rad <= 8 * MAP_SCALE; rad += 3) {
    for (let t = 0; t < 16 && !hit; t++) {
      const ang = (t / 16) * Math.PI * 2;
      hit = roomIndexAt(x0 + Math.cos(ang) * rad, y0 + Math.sin(ang) * rad);
    }
  }
  return hit ? S.rooms[hit - 1].id : null;
}

/* Point touché, en pixels de l'écran du plan (avant rotation inverse). */
function viewPoint(e) {
  const canvas = $("#map");
  const rect = canvas.getBoundingClientRect();
  return [((e.clientX - rect.left) * canvas.width) / rect.width, ((e.clientY - rect.top) * canvas.height) / rect.height];
}

$("#map").addEventListener("click", (e) => {
  // Le plan n'est cliquable qu'une fois affiché (le cadre est masqué avant).
  if (zone.mode) return; // on trace une zone : pas de choix de pièce
  const id = roomFromView(...viewPoint(e));
  if (id != null) toggleRoom(id);
});

/* ------------------------------------------------------------ zone tracée au doigt */

const zone = { mode: false, rect: null, start: null, small: false };

function imagePoint(e) {
  const [x, y] = fromView(...viewPoint(e));
  return [Math.min(Math.max(x, 0), S.w), Math.min(Math.max(y, 0), S.h)];
}

function zoneSize() {
  const [x0, y0, x1, y1] = zone.rect;
  return [Math.abs(x1 - x0) / S.meta.px_per_m, Math.abs(y1 - y0) / S.meta.px_per_m];
}

function endZone() {
  zone.mode = false;
  zone.rect = null;
  zone.start = null;
  zone.small = false;
  renderZone();
}

function renderZone() {
  $("#zone-btn").setAttribute("aria-pressed", String(zone.mode));
  $("#frame").classList.toggle("zoning", zone.mode);
  renderOverlay();
  renderRooms();
  renderControls();
}

$("#zone-btn").addEventListener("click", () => {
  if (zone.mode) { endZone(); return; }
  zone.mode = true;
  S.selected.clear(); // une zone ou des pièces, pas les deux
  renderMap();
  renderZone();
});

$("#map").addEventListener("pointerdown", (e) => {
  if (!zone.mode) return;
  e.preventDefault();
  e.currentTarget.setPointerCapture(e.pointerId);
  zone.start = imagePoint(e);
  zone.rect = null;
  zone.small = false;
});
$("#map").addEventListener("pointermove", (e) => {
  if (!zone.start) return;
  zone.rect = [...zone.start, ...imagePoint(e)];
  renderOverlay();
});
for (const type of ["pointerup", "pointercancel"]) {
  $("#map").addEventListener(type, () => {
    if (!zone.start) return;
    zone.start = null;
    zone.small = !zone.rect || Math.min(...zoneSize()) < MIN_ZONE_M;
    if (zone.small) zone.rect = null;
    renderZone();
  });
}

$("#rotate").addEventListener("click", () => {
  S.rotation = (S.rotation + 90) % 360;
  store.set("roborock.rotation", S.rotation);
  renderMap();
});

if ("ResizeObserver" in window) {
  new ResizeObserver(() => renderOverlay()).observe($("#stage"));
}

/* ------------------------------------------------------------ pièces */

function toggleRoom(id) {
  if (zone.mode) endZone();
  if (S.selected.has(id)) S.selected.delete(id);
  else S.selected.add(id);
  renderSelection();
}

function renderSelection() {
  renderMap();
  renderRooms();
  renderControls();
}

function renderRooms() {
  const rooms = S.data?.rooms || [];
  const box = $("#rooms");
  const here = family() === "cleaning" ? S.meta?.current_room : null;
  const colorOf = new Map((S.meta?.rooms || []).map((r) => [r.id, r.color]));
  // On oublie les pièces qui n'existent plus.
  for (const id of [...S.selected]) if (!rooms.some((r) => r.id === id)) S.selected.delete(id);
  const colorsReady = [...colorOf.keys()].length;
  const focused = document.activeElement?.closest?.("[data-room]")?.dataset.room;
  if (changed("rooms", [rooms, here, [...S.selected], colorsReady])) box.innerHTML = rooms.map((r) => {
    const c = colorOf.get(r.id);
    const swatch = c ? `background: rgb(${c[0]} ${c[1]} ${c[2]})` : "background: var(--stage)";
    const on = S.selected.has(r.id);
    return `<button type="button" class="room-chip${here === r.id ? " here" : ""}" data-room="${r.id}" aria-pressed="${on}">
      <span class="swatch" style="${swatch}"></span>${esc(r.name)}</button>`;
  }).join("");
  if (focused) box.querySelector(`[data-room="${focused}"]`)?.focus();
  const hint = $("#hint");
  if (zone.rect) {
    const [w, h] = zoneSize();
    hint.textContent = `Zone de ${num(w, 1)} × ${num(h, 1)} m. Glissez à nouveau pour la retracer.`;
  } else if (zone.mode) {
    hint.textContent = zone.small
      ? "Zone trop petite : tracez au moins 50 cm de côté."
      : "Glissez sur le plan pour tracer la zone à nettoyer.";
  } else if (!rooms.length) hint.textContent = S.data?.ready ? "Aucune pièce sur la carte pour l'instant." : "";
  else if (S.selected.size) hint.textContent = `${S.selected.size} pièce${S.selected.size > 1 ? "s" : ""} choisie${S.selected.size > 1 ? "s" : ""}. Touchez encore pour retirer.`;
  else hint.textContent = "Touchez les pièces à nettoyer, ou nettoyez tout.";
}

$("#rooms").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-room]");
  if (btn) toggleRoom(Number(btn.dataset.room));
});

/* ------------------------------------------------------------ commandes */

function cleanRoomsAction(prefix = "Nettoyer") {
  const label = selectionPhrase();
  const toast = `Nettoyage lancé : ${label}`;
  return { text: `${prefix} ${label}`, run: () => act("clean_rooms", { rooms: [...S.selected], repeat: S.repeat, toast }) };
}

function zoneAction(text) {
  return { text, run: () => act("clean_zone", { zone: zone.rect.map(Math.round), repeat: S.repeat, done: "zone" }) };
}

/* « Aspirer sans eau » : seulement si la serpillière est en place et l'eau ouverte. */
function vacuumOnlyAction(st) {
  const off = S.data.options?.water.find((o) => o.value === "off");
  if (!off || st?.mop_attached !== true || st.water === off.code) return [];
  const text = S.selected.size ? `Aspirer ${selectionPhrase()} sans eau` : "Tout aspirer sans eau";
  return [{ text, run: () => act("vacuum_only", { rooms: [...S.selected], repeat: S.repeat }) }];
}

/* Chaque commande est définie une seule fois ; renderControls choisit lesquelles montrer. */
const BUTTONS = {
  cleanAll: { text: "Tout nettoyer", run: () => act("start") },
  pause: { text: "Mettre en pause", run: () => act("pause") },
  resume: { text: "Reprendre", run: () => act("start", { done: "resume" }) },
  stop: { text: "Arrêter", run: () => act("stop") },
  home: { text: "Rentrer à la base", run: () => act("home") },
  locate: { text: "Faire sonner", run: () => act("locate") },
  spot: { text: "Aspirer ici", run: () => act("clean_here") },
  clearZone: { text: "Effacer la zone", run: () => endZone() },
  remote: { text: "Télécommander", run: () => startDriving() },
  remoteHere: { text: "Télécommander depuis cet écran", run: () => openDrive() },
  stopRemote: { text: "Arrêter le pilotage", tone: "pause", run: () => stopDriving() },
};

function renderControls() {
  const st = S.data?.status;
  const ready = !!(S.data?.ready && st) && !S.offline;
  const fam = st?.family;
  const B = BUTTONS;
  let instead = [];
  if (zone.rect) instead = [{ ...zoneAction("Nettoyer plutôt la zone"), cls: "instead" }];
  else if (S.selected.size) instead = [{ ...cleanRoomsAction("Nettoyer plutôt"), cls: "instead" }];
  let main;
  let extra;
  if (fam === "remote") {
    main = B.stopRemote;
    extra = drive.open ? [B.home, B.locate] : [B.remoteHere, B.spot, B.home, B.locate];
  } else if (fam === "spot") {
    main = { ...B.stop, tone: "pause" }; // pas de pause : reprendre relancerait peut-être tout l'appartement
    extra = [B.home, B.locate, B.remote];
  } else if (fam === "cleaning") {
    main = { ...B.pause, tone: "pause" };
    extra = [...instead, B.home, B.locate, B.remote];
  } else if (fam === "paused") {
    main = B.resume;
    extra = [...instead, B.home, B.stop, B.remote];
  } else {
    main = S.selected.size ? cleanRoomsAction() : B.cleanAll;
    if (zone.rect) main = zoneAction("Nettoyer la zone");
    extra = [B.locate, B.remote];
    if (fam === "returning") extra.unshift(B.pause);
    else if (fam !== "docked") extra.unshift(B.home, B.spot); // robot arrêté hors de sa base
    extra.unshift(...(zone.rect ? [B.clearZone] : vacuumOnlyAction(st)));
  }
  const primary = $("#primary");
  primary.hidden = fam === "remote" && drive.open; // le panneau a déjà son bouton d'arrêt
  primary.textContent = S.busy ? "Envoi…" : main.text;
  primary.dataset.tone = main.tone || "";
  primary.disabled = !ready || S.busy;
  primary.onclick = main.run;

  const sec = $("#secondary");
  S.secondary = extra;
  if (!changed("secondary", [ready, S.busy, extra.map((b) => [b.text, b.cls || ""])])) return;
  sec.innerHTML = "";
  if (!ready) return;
  for (const [i, b] of extra.entries()) {
    const el = document.createElement("button");
    el.type = "button";
    el.textContent = b.text;
    if (b.cls) el.className = b.cls;
    el.disabled = S.busy;
    el.onclick = () => S.secondary[i].run(); // toujours l'action à jour
    sec.append(el);
  }
}

/* ------------------------------------------------------------ réglages */

const pendingOption = {};

function renderSettings() {
  const d = S.data;
  const st = d?.status;
  for (const kind of ["fan", "water", "mop_route"]) {
    const opts = d?.options?.[kind] || [];
    const wrap = $(`#set-${kind}`);
    wrap.hidden = opts.length === 0;
    if (!opts.length) continue;
    const seg = wrap.querySelector(".seg");
    const current = pendingOption[kind] ?? st?.[kind];
    const blocked = kind !== "fan" && st?.mop_attached === false;
    const sig = JSON.stringify([opts, current, blocked]);
    if (seg.dataset.sig === sig) continue;
    seg.dataset.sig = sig;
    seg.innerHTML = opts.map((o) =>
      `<button type="button" data-code="${o.code}" aria-pressed="${o.code === current}" ${blocked ? "disabled" : ""}>${esc(o.label)}</button>`).join("");
  }
  $("#water-note").hidden = st?.mop_attached !== false;
}

document.querySelectorAll(".seg[data-kind]").forEach((seg) => {
  seg.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-code]"); // un bouton désactivé n'émet pas de clic
    if (!btn) return;
    const kind = seg.dataset.kind;
    const code = Number(btn.dataset.code);
    pendingOption[kind] = code;
    renderSettings();
    try {
      await post("/api/option", { kind, code });
      toast(`${btn.textContent} : c'est réglé`);
    } catch (err) {
      toast(err.message, "error");
    } finally {
      delete pendingOption[kind];
      setTimeout(poll, 500);
    }
  });
});

let pendingSpot = null;

function renderSpotSize() {
  const set = S.data?.settings;
  $("#set-spot").hidden = !set;
  if (!set) return;
  const current = pendingSpot ?? set.spot_size;
  $("#drive-spot").textContent = `Aspirer ici (${num(current, 1)} m)`;
  const seg = $("#spot-size");
  if (!changed("spot", [set.spot_sizes, current])) return;
  seg.innerHTML = set.spot_sizes.map((v) =>
    `<button type="button" data-size="${v}" aria-pressed="${v === current}">${num(v, 1)} m</button>`).join("");
  for (const btn of seg.querySelectorAll("button")) btn.onclick = () => setSpotSize(Number(btn.dataset.size));
}

async function setSpotSize(size) {
  pendingSpot = size;
  renderSpotSize();
  try {
    await post("/api/setting", { spot_size: size });
    toast(`« Aspirer ici » : ${num(size, 1)} m de côté`);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    pendingSpot = null;
    poll();
  }
}

$("#repeat").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-repeat]");
  if (!btn) return;
  S.repeat = Number(btn.dataset.repeat);
  $("#repeat").querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
});

/* ------------------------------------------------------------ voix et volume */

const sound = { voices: null, error: "", loading: false, dragging: false };

async function loadVoices() {
  sound.loading = true;
  sound.error = "";
  renderSound();
  try {
    const res = await fetch("/api/voices", { cache: "no-store" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error);
    sound.voices = data.voices;
  } catch (err) {
    sound.error = err.message;
  } finally {
    sound.loading = false;
    renderSound();
  }
}

function voiceNote(install) {
  if (sound.error) return sound.error;
  if (sound.loading) return "Chargement des voix Roborock…";
  if (install?.state === "installing") return `Installation de « ${install.title} » : ${install.progress} %`;
  if (install?.state === "done") return `Voix « ${install.title} » installée.`;
  if (install?.state === "failed") return install.message;
  return "Voix proposées par Roborock. Le robot télécharge celle que vous choisissez.";
}

function renderSound() {
  const panel = $("#sound-panel");
  panel.hidden = !S.data?.ready || S.offline;
  if (panel.hidden) return;
  if (sound.voices === null && !sound.loading && !sound.error) loadVoices(); // une fois, à la première ouverture
  const v = S.data.voice;
  const volume = $("#volume");
  if (!sound.dragging && v.volume !== null) volume.value = v.volume;
  $("#volume-out").textContent = `${volume.value} %`;

  const sel = $("#voice-select");
  const list = sound.voices || [];
  if (changed("voices", [list, v.current])) {
    sel.innerHTML = list.map((x) => {
      const here = x.id === v.current;
      return `<option value="${x.id}"${here ? " selected" : ""}>${esc(x.title)}${here ? " (actuelle)" : ""}</option>`;
    }).join("");
  }
  const busy = v.install?.state === "installing";
  sel.disabled = busy || !list.length;
  const apply = $("#voice-apply");
  apply.textContent = sound.error ? "Réessayer" : "Installer";
  apply.disabled = sound.loading || busy || (!sound.error && Number(sel.value) === v.current);
  const note = $("#voice-note");
  note.dataset.tone = sound.error || v.install?.state === "failed" ? "error" : "";
  note.textContent = voiceNote(v.install);
}

$("#voice-select").addEventListener("change", renderSound);

$("#voice-apply").addEventListener("click", async () => {
  if (sound.error) { loadVoices(); return; }
  try {
    await post("/api/voice", { id: Number($("#voice-select").value) });
    toast("Installation de la voix lancée");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    poll();
  }
});

$("#volume").addEventListener("input", () => {
  sound.dragging = true;
  $("#volume-out").textContent = `${$("#volume").value} %`;
});
$("#volume").addEventListener("change", async () => {
  const value = Number($("#volume").value);
  try {
    await post("/api/volume", { volume: value });
    toast(`Volume réglé à ${value} %`);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    sound.dragging = false;
    poll();
  }
});

/* ------------------------------------------------------------ entretien */

function renderCare() {
  const items = S.data?.consumables || [];
  const ul = $("#care");
  if (!items.length) {
    ul.innerHTML = `<li class="care-empty">Les informations d'entretien arrivent dès que le robot répond.</li>`;
    return;
  }
  ul.innerHTML = items.map((c) => {
    const due = c.percent <= 5;
    const level = due ? "due" : c.percent <= 20 ? "warn" : "ok";
    const verb = c.key === "sensor" ? "À nettoyer" : "À remplacer";
    const left = due ? verb : `encore ${num(c.hours_left)} h`;
    return `<li data-level="${level}"><span>${esc(c.label)}</span><span class="left">${left}</span>
      <span class="bar" role="img" aria-label="${c.percent} % restant"><span style="width:${Math.max(2, c.percent)}%"></span></span></li>`;
  }).join("");
}

/* ------------------------------------------------------------ télécommande au doigt */

const drive = {
  open: false,
  openedAt: 0,
  pointer: null,
  forward: 0,
  turn: 0,
  keys: new Set(),
  shift: false,
  fast: false,
  loop: null,
  moving: false,
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function openDrive() {
  drive.open = true;
  drive.openedAt = Date.now();
  renderDrive();
  renderControls();
  // Sur téléphone, on remonte au plan pour voir le robot au-dessus du joystick.
  if (!window.matchMedia("(min-width: 900px)").matches) {
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    $("#stage").scrollIntoView({ block: "start", behavior: reduce ? "auto" : "smooth" });
  }
}

function closeDrive() {
  drive.open = false;
  releaseStick();
  drive.keys.clear();
  renderDrive();
  renderControls();
}

async function startDriving() {
  openDrive();
  const ok = await act("rc_start");
  if (!ok) closeDrive();
}

async function stopDriving() {
  closeDrive();
  await act("rc_end");
}

function renderDrive() {
  // Le panneau se ferme si le robot quitte la télécommande (sauf juste après l'ouverture).
  if (drive.open && family() !== "remote" && Date.now() - drive.openedAt > 6000) {
    drive.open = false;
    releaseStick();
  }
  $("#drive").hidden = !drive.open;
  document.body.classList.toggle("driving", drive.open);
  $("#drive-fast").setAttribute("aria-pressed", String(drive.fast || drive.shift));
}

function driveInput() {
  if (drive.pointer !== null) return [drive.forward, drive.turn];
  const k = drive.keys;
  return [(k.has("up") ? 1 : 0) - (k.has("down") ? 1 : 0), (k.has("right") ? 1 : 0) - (k.has("left") ? 1 : 0)];
}

/* Tant qu'on pousse : un ordre toutes les 200 ms (chacun dure 0,6 s au plus).
   Au relâchement : un ordre d'arrêt, puis on relit l'entrée (une touche a pu être enfoncée
   pendant l'envoi). Si le réseau coupe, le robot s'arrête seul. */
function kickDrive() {
  if (!drive.loop) drive.loop = driveLoop().finally(() => { drive.loop = null; });
}

async function driveLoop() {
  while (drive.open) {
    const [forward, turn] = driveInput();
    const moving = Math.abs(forward) > 0.01 || Math.abs(turn) > 0.01;
    if (!moving && !drive.moving) return;
    const started = performance.now();
    try {
      await post("/api/rc/move", { forward, turn, fast: drive.fast || drive.shift });
    } catch (err) {
      toast(err.message, "error");
      closeDrive();
      return;
    }
    drive.moving = moving;
    if (moving) await sleep(Math.max(0, SEND_EVERY_MS - (performance.now() - started)));
  }
  // Panneau fermé en roulant : rien à envoyer, la sortie de télécommande arrête le robot
  // et chaque mouvement expire de lui-même au bout de 0,6 s.
  drive.moving = false;
}

const stickEl = $("#stick");
const thumbEl = $("#stick-thumb");

function moveStick(e) {
  const r = stickEl.getBoundingClientRect();
  const reach = (r.width / 2) * 0.72;
  let dx = (e.clientX - (r.left + r.width / 2)) / reach;
  let dy = (e.clientY - (r.top + r.height / 2)) / reach;
  const len = Math.hypot(dx, dy);
  if (len > 1) { dx /= len; dy /= len; }
  thumbEl.style.transform = `translate(${dx * reach}px, ${dy * reach}px)`;
  // Petite zone morte par axe : tout droit reste tout droit.
  drive.turn = Math.abs(dx) < 0.12 ? 0 : dx;
  drive.forward = Math.abs(dy) < 0.12 ? 0 : -dy;
}

function releaseStick() {
  drive.pointer = null;
  drive.forward = 0;
  drive.turn = 0;
  stickEl.classList.remove("active");
  thumbEl.style.transform = "";
}

stickEl.addEventListener("pointerdown", (e) => {
  e.preventDefault();
  stickEl.setPointerCapture(e.pointerId);
  drive.pointer = e.pointerId;
  stickEl.classList.add("active");
  moveStick(e);
  if (navigator.vibrate) navigator.vibrate(8);
  kickDrive();
});
stickEl.addEventListener("pointermove", (e) => {
  if (e.pointerId !== drive.pointer) return;
  moveStick(e);
  kickDrive(); // sans effet si les envois sont déjà en cours
});
for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
  stickEl.addEventListener(type, (e) => { if (e.pointerId === drive.pointer) releaseStick(); });
}

const KEYS = {
  ArrowUp: "up", z: "up", w: "up",
  ArrowDown: "down", s: "down",
  ArrowLeft: "left", q: "left", a: "left",
  ArrowRight: "right", d: "right",
};
document.addEventListener("keydown", (e) => {
  if (!drive.open || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === "Shift") { drive.shift = true; renderDrive(); return; }
  if (e.key === "Escape") { stopDriving(); return; }
  const k = KEYS[e.key.length === 1 ? e.key.toLowerCase() : e.key];
  if (!k) return;
  e.preventDefault();
  drive.keys.add(k);
  kickDrive();
});
document.addEventListener("keyup", (e) => {
  if (e.key === "Shift") { drive.shift = false; renderDrive(); return; }
  const k = KEYS[e.key.length === 1 ? e.key.toLowerCase() : e.key];
  if (k) drive.keys.delete(k);
});
const letGo = () => { releaseStick(); drive.keys.clear(); drive.shift = false; };
window.addEventListener("blur", letGo);
document.addEventListener("visibilitychange", () => { if (document.hidden) letGo(); });

$("#drive-fast").addEventListener("click", () => { drive.fast = !drive.fast; renderDrive(); });
$("#drive-stop").addEventListener("click", stopDriving);
$("#drive-spot").addEventListener("click", () => {
  closeDrive();
  act("clean_here"); // le service attend que le robot ait quitté la télécommande, puis lance la zone
});

poll();
