import {
  DEFAULT_GRID_SIZE,
  applyPaletteToTokens,
  computeDefaultWidgets,
  mergeWidgetConfig,
  snapToGrid,
} from "./widgets.js";

const stage = document.getElementById("widgets-stage");
const settingsToggle = document.getElementById("settings-toggle");
const settingsDrawer = document.getElementById("settings-drawer");
const settingsList = document.getElementById("settings-list");
const resetLayoutBtn = document.getElementById("reset-layout-btn");

let apiBase = "http://127.0.0.1:17842";
const getDefaults = () => computeDefaultWidgets(window.innerWidth || 1920, DEFAULT_GRID_SIZE);
let configState = mergeWidgetConfig(getDefaults(), {});
let themeState = { active: { palette: {} }, pending: null };
let sysmonState = {};
let mediaState = { playing: false };
let weatherState = { available: false };
let isDraggingOrResizing = false;
let lastIgnoreMouse = true;
let overlayActive = true;
let hitRects = [];
let lastHitTestTs = 0;

function refreshHitRects() {
  const rects = [];
  for (const el of document.querySelectorAll(".interactive-surface")) {
    if (el.classList.contains("hidden")) continue;
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) {
      rects.push({ left: r.left, top: r.top, right: r.right, bottom: r.bottom });
    }
  }
  hitRects = rects;
}

function isPointOverInteractive(x, y) {
  for (let i = 0; i < hitRects.length; i++) {
    const r = hitRects[i];
    if (x >= r.left && x <= r.right && y >= r.top && y <= r.bottom) return true;
  }
  return false;
}

function setMousePassThrough(ignore) {
  const next = Boolean(ignore);
  if (next === lastIgnoreMouse) return;
  lastIgnoreMouse = next;
  window.auroraOverlay?.setIgnoreMouseEvents(next);
}

window.addEventListener("mousemove", (e) => {
  if (!overlayActive) {
    setMousePassThrough(true);
    return;
  }
  if (isDraggingOrResizing) {
    setMousePassThrough(false);
    return;
  }
  const now = performance.now();
  if (now - lastHitTestTs < 50) return;
  lastHitTestTs = now;
  setMousePassThrough(!isPointOverInteractive(e.clientX, e.clientY));
});

window.addEventListener("blur", () => {
  if (!isDraggingOrResizing) setMousePassThrough(true);
});
document.addEventListener("mouseleave", () => {
  if (!isDraggingOrResizing) setMousePassThrough(true);
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden && !isDraggingOrResizing) setMousePassThrough(true);
});

settingsToggle.addEventListener("click", () => {
  if (window.auroraOverlay?.openControlPanel) {
    window.auroraOverlay.openControlPanel();
  } else {
    settingsDrawer.classList.toggle("hidden");
    refreshHitRects();
  }
});

resetLayoutBtn.addEventListener("click", async () => {
  configState = mergeWidgetConfig(getDefaults(), {});
  await saveConfig();
  renderAll();
});

async function saveConfig() {
  localStorage.setItem("aurora_widgets_cfg", JSON.stringify(configState));
  try {
    await fetch(`${apiBase}/api/widgets/config`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(configState),
    });
  } catch {
    // Offline/standalone fallback already saved in localStorage
  }
}

async function loadConfig() {
  const defaults = getDefaults();
  try {
    const res = await fetch(`${apiBase}/api/widgets/config`);
    if (res.ok) {
      const data = await res.json();
      configState = mergeWidgetConfig(defaults, data);
      return;
    }
  } catch {
    // Fallback to localStorage
  }
  try {
    const local = JSON.parse(localStorage.getItem("aurora_widgets_cfg") || "{}");
    configState = mergeWidgetConfig(defaults, local);
  } catch {
    configState = mergeWidgetConfig(defaults, {});
  }
}

function applyThemeTokens(palette) {
  const tokens = applyPaletteToTokens(palette);
  for (const [k, v] of Object.entries(tokens)) {
    document.documentElement.style.setProperty(k, v);
  }
}

function makeWidgetContent(id) {
  if (id === "clock") {
    const now = new Date();
    const timeStr = now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    const dateStr = now.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
    return `<div class="big-clock">${timeStr}</div><div class="muted">${dateStr}</div>`;
  }
  if (id === "sysmon") {
    const cpu = Number(sysmonState.cpu_percent ?? 0);
    const ram = Number(sysmonState.ram_percent ?? 0);
    return `
      <div class="bar-row"><span>CPU</span><div class="bar-track"><div class="bar-fill" style="width:${Math.min(100, cpu)}%"></div></div><strong>${cpu.toFixed(0)}%</strong></div>
      <div class="bar-row"><span>RAM</span><div class="bar-track"><div class="bar-fill" style="width:${Math.min(100, ram)}%"></div></div><strong>${ram.toFixed(0)}%</strong></div>
      <div class="muted">${sysmonState.ram_used_gb ?? "--"} / ${sysmonState.ram_total_gb ?? "--"} GB · ↓${sysmonState.net_rx_kbps ?? 0} ↑${sysmonState.net_tx_kbps ?? 0} KB/s</div>
    `;
  }
  if (id === "media") {
    if (!mediaState.title) {
      return `<div class="muted">No active media session</div>`;
    }
    const badge = [mediaState.app, mediaState.status].filter(Boolean).join(" · ");
    return `
      ${badge ? `<div class="media-pill">${badge}</div>` : ""}
      <div><strong>${mediaState.title}</strong></div>
      <div class="muted">${mediaState.artist || ""}</div>
    `;
  }
  if (id === "weather") {
    if (!weatherState.available) {
      return `<div>${weatherState.location || "Weather"}</div><div class="muted">Unavailable</div>`;
    }
    const temp = weatherState.temp_f != null ? `${weatherState.temp_f}°F` : `${Math.round(weatherState.temp_c)}°C`;
    const sub = [weatherState.location, weatherState.condition].filter(Boolean).join(" · ");
    return `<div class="big-clock">${temp}</div><div class="muted">${sub}</div>`;
  }
  if (id === "theme") {
    const pal = themeState.active?.palette || {};
    const moods = (themeState.active?.mood_tags || []).join(", ") || "ready";
    const score = themeState.active?.aesthetic_score != null ? Number(themeState.active.aesthetic_score).toFixed(2) : "--";
    const thumbKey = themeState.active?.applied_at || themeState.active?.path || "live";
    return `
      <div class="theme-card-top">
        <img class="theme-thumb" src="${apiBase}/api/wallpaper-thumb?t=${encodeURIComponent(thumbKey)}" onerror="this.style.display='none'" alt="" />
        <div style="min-width:0">
          <div><strong>${pal.mode || "dark"}</strong> · score ${score}</div>
          <div class="muted">${moods}</div>
        </div>
      </div>
      <div class="swatch-row">
        <div class="swatch-pill" style="background:${pal.accent || "#3b82f6"}" title="Accent ${pal.accent || ""}"></div>
        <div class="swatch-pill" style="background:${pal.secondary || "#8b5cf6"}" title="Secondary ${pal.secondary || ""}"></div>
        <div class="swatch-pill" style="background:${pal.surface || "#111827"}" title="Surface ${pal.surface || ""}"></div>
        <div class="swatch-pill" style="background:${pal.foreground || "#f8fafc"}" title="Foreground ${pal.foreground || ""}"></div>
      </div>
      <div class="action-row">
        <button class="action-btn" data-action="next">Next</button>
        <button class="action-btn secondary" data-action="revert">Revert</button>
      </div>
    `;
  }
  return "";
}

function attachDragAndResize(card, header, handle, wCfg) {
  header.addEventListener("mousedown", (e) => {
    e.preventDefault();
    isDraggingOrResizing = true;
    setMousePassThrough(false);
    const startX = e.clientX - wCfg.x;
    const startY = e.clientY - wCfg.y;
    const onMove = (mv) => {
      wCfg.x = Math.max(0, snapToGrid(mv.clientX - startX, configState.grid_size));
      wCfg.y = Math.max(0, snapToGrid(mv.clientY - startY, configState.grid_size));
      card.style.left = `${wCfg.x}px`;
      card.style.top = `${wCfg.y}px`;
    };
    const onUp = async (up) => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      isDraggingOrResizing = false;
      refreshHitRects();
      setMousePassThrough(!isPointOverInteractive(up.clientX, up.clientY));
      await saveConfig();
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  });

  handle.addEventListener("mousedown", (e) => {
    e.preventDefault();
    e.stopPropagation();
    isDraggingOrResizing = true;
    setMousePassThrough(false);
    const startW = wCfg.width;
    const startH = wCfg.height;
    const ox = e.clientX;
    const oy = e.clientY;
    const onMove = (mv) => {
      wCfg.width = Math.max(160, snapToGrid(startW + (mv.clientX - ox), configState.grid_size));
      wCfg.height = Math.max(80, snapToGrid(startH + (mv.clientY - oy), configState.grid_size));
      card.style.width = `${wCfg.width}px`;
      card.style.height = `${wCfg.height}px`;
    };
    const onUp = async (up) => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      isDraggingOrResizing = false;
      refreshHitRects();
      setMousePassThrough(!isPointOverInteractive(up.clientX, up.clientY));
      await saveConfig();
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  });
}

function renderSettingsDrawer() {
  settingsList.innerHTML = "";
  for (const wCfg of Object.values(configState.widgets)) {
    const row = document.createElement("div");
    row.className = "setting-row";
    row.innerHTML = `
      <label>${wCfg.label}</label>
      <input type="checkbox" ${wCfg.enabled ? "checked" : ""} />
      <input type="range" min="0.2" max="1" step="0.05" value="${wCfg.opacity}" />
    `;
    const [chk, rng] = row.querySelectorAll("input");
    chk.addEventListener("change", async () => {
      wCfg.enabled = chk.checked;
      await saveConfig();
      renderWidgets();
    });
    rng.addEventListener("input", async () => {
      wCfg.opacity = Number(rng.value);
      const card = document.getElementById(`widget-${wCfg.id}`);
      if (card) card.style.opacity = String(wCfg.opacity);
      await saveConfig();
    });
    settingsList.appendChild(row);
  }
}

function renderWidgets() {
  if (isDraggingOrResizing) return;

  const enabledIds = new Set(
    Object.values(configState.widgets)
      .filter((w) => w.enabled)
      .map((w) => `widget-${w.id}`)
  );

  for (const existing of Array.from(stage.querySelectorAll(".widget-card"))) {
    if (!enabledIds.has(existing.id)) {
      existing.remove();
    }
  }

  for (const wCfg of Object.values(configState.widgets)) {
    if (!wCfg.enabled) continue;
    const cardId = `widget-${wCfg.id}`;
    let card = document.getElementById(cardId);
    let body;

    if (!card) {
      card = document.createElement("section");
      card.id = cardId;
      card.className = "widget-card interactive-surface";

      const header = document.createElement("div");
      header.className = "widget-header";
      header.textContent = wCfg.label;

      body = document.createElement("div");
      body.className = "widget-body";

      const handle = document.createElement("div");
      handle.className = "resize-handle";

      card.append(header, body, handle);
      attachDragAndResize(card, header, handle, wCfg);

      card.addEventListener("click", async (e) => {
        const btn = e.target.closest("[data-action]");
        if (!btn) return;
        const act = btn.getAttribute("data-action");
        if (act === "next") await fetch(`${apiBase}/api/actions/next`, { method: "POST" });
        if (act === "revert") await fetch(`${apiBase}/api/actions/revert`, { method: "POST", body: JSON.stringify({ which: "latest" }) });
      });

      stage.appendChild(card);
    } else {
      body = card.querySelector(".widget-body");
    }

    const left = `${wCfg.x}px`;
    const top = `${wCfg.y}px`;
    const width = `${wCfg.width}px`;
    const height = `${wCfg.height}px`;
    const opacity = String(wCfg.opacity);

    if (card.style.left !== left) card.style.left = left;
    if (card.style.top !== top) card.style.top = top;
    if (card.style.width !== width) card.style.width = width;
    if (card.style.height !== height) card.style.height = height;
    if (card.style.opacity !== opacity) card.style.opacity = opacity;

    const nextHtml = makeWidgetContent(wCfg.id);
    if (body && body.dataset.lastHtml !== nextHtml) {
      body.dataset.lastHtml = nextHtml;
      body.innerHTML = nextHtml;
    }
  }
  refreshHitRects();
}

function renderAll() {
  applyThemeTokens(themeState.active?.palette);
  renderSettingsDrawer();
  renderWidgets();
}

async function pollSysmon() {
  if (!overlayActive || document.hidden || !configState.widgets.sysmon?.enabled) return;
  try {
    sysmonState = await fetch(`${apiBase}/api/sysmon`).then((r) => r.json());
    renderWidgets();
  } catch {
    // Ignore transient errors
  }
}

async function pollMedia() {
  if (!overlayActive || document.hidden || !configState.widgets.media?.enabled) return;
  try {
    mediaState = await fetch(`${apiBase}/api/media`).then((r) => r.json());
    renderWidgets();
  } catch {
    // Ignore transient errors
  }
}

async function pollWeather() {
  if (!configState.widgets.weather?.enabled) return;
  try {
    weatherState = await fetch(`${apiBase}/api/weather`).then((r) => r.json());
    renderWidgets();
  } catch {
    // Ignore transient errors
  }
}

function tickClock() {
  if (!overlayActive || document.hidden || !configState.widgets.clock?.enabled) return;
  renderWidgets();
}

function pollActiveWidgets() {
  pollSysmon();
  pollMedia();
  tickClock();
}

async function boot() {
  if (window.auroraOverlay?.getApiBaseUrl) {
    apiBase = await window.auroraOverlay.getApiBaseUrl();
  }
  window.auroraOverlay?.onActiveChange?.((active) => {
    overlayActive = active;
    if (active) {
      refreshHitRects();
      pollActiveWidgets();
    } else {
      setMousePassThrough(true);
    }
  });
  await loadConfig();
  try {
    themeState = await fetch(`${apiBase}/api/theme`).then((r) => r.json());
  } catch {
    // Default theme tokens
  }
  renderAll();
  pollActiveWidgets();
  await pollWeather();

  try {
    const es = new EventSource(`${apiBase}/api/events`);
    es.addEventListener("theme", (ev) => {
      const payload = JSON.parse(ev.data);
      themeState = payload.active ? payload : { active: payload, pending: null };
      applyThemeTokens(themeState.active?.palette);
      renderWidgets();
    });
  } catch {
    // Fallback if SSE unavailable
  }

  setInterval(pollSysmon, 5000);
  setInterval(pollMedia, 8000);
  setInterval(tickClock, 15000);
  setInterval(pollWeather, 600000);
}

boot();
