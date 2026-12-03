import {
  DEFAULT_GRID_SIZE,
  computeDefaultWidgets,
  ensureReadableColor,
  mergeWidgetConfig,
} from "./widgets.js";

let apiBase = "http://127.0.0.1:17842";
let statusState = {};
let themeState = { active: { palette: {} }, pending: null };
let widgetCfg = mergeWidgetConfig(computeDefaultWidgets(1920, DEFAULT_GRID_SIZE), {});
let heroTab = "active";
let imagesState = [];
let libraryQuery = "";

const $ = (id) => document.getElementById(id);

function showToast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.add("hidden"), 2600);
}

async function api(path, method = "GET", body = null) {
  const opts = { method, headers: {} };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(`${apiBase}${path}`, opts);
  return res.json();
}

function renderHero() {
  const active = themeState.active || {};
  const pending = themeState.pending;
  const showingCand = heroTab === "candidate" && pending;
  const target = showingCand ? pending : active;
  const pal = target.palette || active.palette || {};

  const accent = pal.accent || "#38bdf8";
  document.documentElement.style.setProperty("--accent", accent);
  document.documentElement.style.setProperty("--on-accent", ensureReadableColor("#071320", accent, 4.5));

  const thumbPath = showingCand ? "/api/candidate-thumb" : "/api/wallpaper-thumb";
  const cacheBust = encodeURIComponent(target.applied_at || target.prepared_at || target.path || Date.now());
  $("hero-img").src = `${apiBase}${thumbPath}?t=${cacheBust}`;

  const fileName = target.path ? target.path.split(/[\\/]/).pop() : "Current Desktop";
  $("hero-title").textContent = fileName;
  const moods = (target.mood_tags || []).join(" · ") || "ready";
  const score = target.aesthetic_score != null ? `score ${Number(target.aesthetic_score).toFixed(2)}` : "";
  $("hero-meta").textContent = [pal.mode || "dark", score].filter(Boolean).join(" · ");
  $("hero-tags").textContent = moods;

  $("tab-active").classList.toggle("active", heroTab === "active");
  $("tab-candidate").classList.toggle("active", heroTab === "candidate");
  $("tab-library").classList.toggle("active", heroTab === "library");
  $("hero-preview-view").classList.toggle("hidden", heroTab === "library");
  $("library-view").classList.toggle("hidden", heroTab !== "library");

  const grid = $("swatches-grid");
  grid.innerHTML = "";
  for (const [label, hex] of [
    ["Accent", pal.accent || "#38bdf8"],
    ["Secondary", pal.secondary || "#8b5cf6"],
    ["Surface", pal.surface || "#111827"],
    ["Foreground", pal.foreground || "#f8fafc"],
  ]) {
    const item = document.createElement("div");
    item.className = "swatch-item";
    item.innerHTML = `
      <div class="swatch-color" style="background:${hex}"></div>
      <div class="swatch-label">${label}</div>
      <div class="swatch-hex">${hex}</div>
    `;
    item.addEventListener("click", () => {
      navigator.clipboard?.writeText(hex);
      showToast(`Copied ${label} ${hex}`);
    });
    grid.appendChild(item);
  }
}

function renderStatus() {
  const s = statusState;
  $("baseline-badge").textContent = s.has_baseline
    ? "Protected · Baseline Saved"
    : "Baseline Pending";
  $("index-summary").textContent = `${s.image_count ?? 0} images indexed`;
  $("snap-summary").textContent = `Latest snapshot: ${s.latest_snapshot || "baseline"}`;
  $("mode-curated").classList.toggle("active", s.mode !== "random");
  $("mode-random").classList.toggle("active", s.mode === "random");
  $("chk-autorotate").checked = !s.paused;
  $("chk-dry-run").checked = Boolean(s.dry_run);

  const fl = $("folders-list");
  fl.innerHTML = "";
  for (const f of s.folders || []) {
    const row = document.createElement("div");
    row.className = "folder-pill";
    row.innerHTML = `<span class="folder-path" title="${f}">${f}</span><button class="folder-del" title="Remove">✕</button>`;
    row.querySelector("button").addEventListener("click", async () => {
      const res = await api("/api/folders", "POST", { action: "remove", path: f });
      if (res.status) statusState = res.status;
      if (res.theme) themeState = res.theme;
      renderStatus();
      renderHero();
      showToast("Folder removed & re-indexed");
    });
    fl.appendChild(row);
  }
}

function renderWidgetsList() {
  const wl = $("widgets-list");
  wl.innerHTML = "";
  for (const w of Object.values(widgetCfg.widgets)) {
    const row = document.createElement("div");
    row.className = "widget-row";
    row.innerHTML = `
      <label><input type="checkbox" ${w.enabled ? "checked" : ""} /> <span>${w.label}</span></label>
      <input type="range" min="0.2" max="1" step="0.05" value="${w.opacity}" />
      <span>${Math.round(w.opacity * 100)}%</span>
    `;
    const [chk, rng] = row.querySelectorAll("input");
    const pct = row.querySelectorAll("span")[1];
    chk.addEventListener("change", async () => {
      w.enabled = chk.checked;
      await api("/api/widgets/config", "POST", widgetCfg);
    });
    rng.addEventListener("input", async () => {
      w.opacity = Number(rng.value);
      pct.textContent = `${Math.round(w.opacity * 100)}%`;
      await api("/api/widgets/config", "POST", widgetCfg);
    });
    wl.appendChild(row);
  }
}

async function refreshAll() {
  const [st, th, wc, ov] = await Promise.all([
    api("/api/status"),
    api("/api/theme"),
    api("/api/widgets/config"),
    window.auroraApp?.getOverlayVisible?.() ?? Promise.resolve(true),
  ]);
  statusState = st;
  themeState = th;
  widgetCfg = mergeWidgetConfig(computeDefaultWidgets(window.screen?.width || 1920, DEFAULT_GRID_SIZE), wc);
  $("chk-overlay-visible").checked = Boolean(ov);
  renderStatus();
  renderHero();
  renderWidgetsList();
}

async function loadImages() {
  try {
    const res = await api("/api/images");
    imagesState = res.images || [];
  } catch {
    imagesState = [];
  }
  renderLibrary();
}

function renderLibrary() {
  const grid = $("library-grid");
  if (!grid) return;
  grid.innerHTML = "";
  const q = libraryQuery.trim().toLowerCase();
  const filtered = q
    ? imagesState.filter(
        (img) =>
          img.name.toLowerCase().includes(q) ||
          (img.mood_tags || []).some((t) => t.toLowerCase().includes(q))
      )
    : imagesState;

  if (!filtered.length) {
    const empty = document.createElement("div");
    empty.className = "library-empty";
    empty.textContent = imagesState.length
      ? "No photos match your search."
      : "No indexed photos yet. Add a folder or click Choose Photo.";
    grid.appendChild(empty);
    return;
  }

  const activeId = statusState.current_image_id ? Number(statusState.current_image_id) : null;
  for (const img of filtered) {
    const card = document.createElement("div");
    card.className = `library-item${activeId === img.id ? " active" : ""}`;
    card.title = img.path;
    card.innerHTML = `
      <img loading="lazy" src="${apiBase}/api/image-thumb?id=${img.id}" alt="" />
      <div class="library-caption">${img.name}</div>
    `;
    card.addEventListener("click", async () => {
      const res = await api("/api/actions/apply", "POST", {
        image_id: img.id,
        dry_run: $("chk-dry-run").checked,
      });
      if (res.theme) themeState = res.theme;
      if (res.status) statusState = res.status;
      heroTab = "active";
      renderStatus();
      renderHero();
      renderLibrary();
      showToast(res.dry_run ? `Dry-run: ${img.name}` : `Applied ${img.name}`);
    });
    grid.appendChild(card);
  }
}

async function pickAndApplyPhoto() {
  const chosen = await window.auroraApp?.pickImage?.();
  if (!chosen) return;
  showToast("Applying selected photo...");
  const res = await api("/api/actions/apply", "POST", {
    path: chosen,
    dry_run: $("chk-dry-run").checked,
  });
  if (!res.ok) {
    showToast(res.error || "Failed to apply photo");
    return;
  }
  if (res.theme) themeState = res.theme;
  if (res.status) statusState = res.status;
  heroTab = "active";
  renderStatus();
  renderHero();
  await loadImages();
  const name = chosen.split(/[\\/]/).pop();
  showToast(res.dry_run ? `Dry-run: ${name}` : `Applied ${name}`);
}

function wireEvents() {
  $("win-min").addEventListener("click", () => window.auroraApp?.windowControl("minimize"));
  $("win-close").addEventListener("click", () => window.auroraApp?.windowControl("close"));
  $("btn-quit").addEventListener("click", () => window.auroraApp?.windowControl("quit"));

  $("tab-active").addEventListener("click", () => {
    heroTab = "active";
    renderHero();
  });
  $("tab-candidate").addEventListener("click", async () => {
    if (!themeState.pending) {
      const res = await api("/api/actions/prepare", "POST", {});
      if (res.theme) themeState = res.theme;
    }
    heroTab = "candidate";
    renderHero();
  });
  $("tab-library").addEventListener("click", async () => {
    heroTab = "library";
    renderHero();
    await loadImages();
  });
  $("library-search").addEventListener("input", (e) => {
    libraryQuery = e.target.value || "";
    renderLibrary();
  });
  $("btn-choose-photo").addEventListener("click", pickAndApplyPhoto);
  $("btn-pick-photo").addEventListener("click", pickAndApplyPhoto);

  $("btn-apply-next").addEventListener("click", async () => {
    const res = await api("/api/actions/next", "POST", { dry_run: $("chk-dry-run").checked });
    if (res.theme) themeState = res.theme;
    if (res.status) statusState = res.status;
    heroTab = "active";
    renderStatus();
    renderHero();
    showToast(res.dry_run ? "Dry-run simulated (desktop unchanged)" : "Applied new wallpaper & theme");
  });

  $("btn-preview").addEventListener("click", async () => {
    const res = await api("/api/actions/prepare", "POST", {});
    if (res.theme) themeState = res.theme;
    heroTab = "candidate";
    renderHero();
    showToast(res.candidate ? "Prepared next candidate" : "No images available");
  });

  $("btn-veto").addEventListener("click", async () => {
    const res = await api("/api/actions/veto", "POST", {});
    if (res.theme) themeState = res.theme;
    heroTab = "candidate";
    renderHero();
    showToast("Vetoed candidate & picked another");
  });

  $("btn-keep").addEventListener("click", async () => {
    const res = await api("/api/actions/keep", "POST", {});
    showToast(res.ok ? "Marked current wallpaper as favorite" : "Apply a wallpaper first");
  });

  for (const btn of [$("mode-curated"), $("mode-random")]) {
    btn.addEventListener("click", async () => {
      const res = await api("/api/settings", "POST", { mode: btn.dataset.mode });
      if (res.status) statusState = res.status;
      renderStatus();
      showToast(`Mode: ${btn.dataset.mode}`);
    });
  }

  $("chk-dry-run").addEventListener("change", async () => {
    const res = await api("/api/settings", "POST", { dry_run: $("chk-dry-run").checked });
    if (res.status) statusState = res.status;
  });

  $("chk-autorotate").addEventListener("change", async () => {
    const res = await api("/api/settings", "POST", { paused: !$("chk-autorotate").checked });
    if (res.status) statusState = res.status;
    showToast($("chk-autorotate").checked ? "Auto-rotation enabled" : "Auto-rotation paused");
  });

  $("btn-add-folder").addEventListener("click", async () => {
    const chosen = await window.auroraApp?.pickFolder();
    if (!chosen) return;
    showToast("Indexing folder...");
    const res = await api("/api/folders", "POST", { action: "add", path: chosen });
    if (res.status) statusState = res.status;
    if (res.theme) themeState = res.theme;
    renderStatus();
    renderHero();
    showToast(`Indexed ${res.scanned ?? 0} files`);
  });

  $("btn-rescan").addEventListener("click", async () => {
    showToast("Rescanning folders...");
    const res = await api("/api/folders", "POST", { action: "reindex" });
    if (res.status) statusState = res.status;
    renderStatus();
    showToast(`Scanned ${res.scanned ?? 0} files`);
  });

  $("chk-overlay-visible").addEventListener("change", async () => {
    await window.auroraApp?.setOverlayVisible($("chk-overlay-visible").checked);
  });

  $("btn-reset-widgets").addEventListener("click", async () => {
    widgetCfg = mergeWidgetConfig(computeDefaultWidgets(window.screen?.width || 1920, DEFAULT_GRID_SIZE), {});
    await api("/api/widgets/config", "POST", widgetCfg);
    renderWidgetsList();
    showToast("Widget layout reset");
  });

  const doRevert = async (which) => {
    const res = await api("/api/actions/revert", "POST", { which });
    if (res.theme) themeState = res.theme;
    if (res.status) statusState = res.status;
    heroTab = "active";
    renderStatus();
    renderHero();
    showToast(`Restored ${which} snapshot (verified)`);
  };

  $("btn-revert-latest").addEventListener("click", () => doRevert("latest"));
  $("btn-revert-baseline").addEventListener("click", () => doRevert("baseline"));
  $("top-restore-btn").addEventListener("click", () => doRevert("baseline"));
}

async function boot() {
  if (window.auroraApp?.getApiBaseUrl) {
    apiBase = await window.auroraApp.getApiBaseUrl();
  }
  wireEvents();
  await refreshAll();

  try {
    const es = new EventSource(`${apiBase}/api/events`);
    es.addEventListener("theme", (ev) => {
      const payload = JSON.parse(ev.data);
      themeState = payload.active ? payload : { active: payload, pending: null };
      renderHero();
    });
  } catch {
    // Fallback
  }
}

boot();
