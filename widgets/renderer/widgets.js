/**
 * Pure widget layout, grid-snap, WCAG contrast, and config-merge helpers.
 * Shared by the Electron renderer and Node unit tests (`node --test`).
 */

export const DEFAULT_GRID_SIZE = 16;
export const LAYOUT_VERSION = 2;

export function computeDefaultWidgets(viewportWidth = 1920, gridSize = DEFAULT_GRID_SIZE) {
  const col1X = Math.max(16, snapToGrid(viewportWidth - 288, gridSize));
  const col2X = Math.max(16, snapToGrid(viewportWidth - 608, gridSize));
  return {
    clock: { id: "clock", label: "Clock + Date", enabled: true, x: col1X, y: 48, width: 256, height: 112, opacity: 0.92 },
    weather: { id: "weather", label: "Weather", enabled: true, x: col1X, y: 176, width: 256, height: 112, opacity: 0.92 },
    media: { id: "media", label: "Now Playing", enabled: true, x: col1X, y: 304, width: 256, height: 112, opacity: 0.92 },
    sysmon: { id: "sysmon", label: "System Monitor", enabled: true, x: col1X, y: 432, width: 256, height: 144, opacity: 0.92 },
    theme: { id: "theme", label: "Current Theme", enabled: true, x: col2X, y: 48, width: 304, height: 240, opacity: 0.95 },
  };
}

export const DEFAULT_WIDGETS = computeDefaultWidgets(1920, DEFAULT_GRID_SIZE);

export function snapToGrid(value, gridSize = DEFAULT_GRID_SIZE) {
  const g = Math.max(1, Number(gridSize) || DEFAULT_GRID_SIZE);
  return Math.round(Number(value) / g) * g;
}

export function clamp(val, min, max) {
  return Math.max(min, Math.min(max, val));
}

export function hexToRgb(hex) {
  let h = String(hex || "").replace(/^#/, "");
  if (h.length === 3) h = h.split("").map((c) => c + c).join("");
  if (h.length !== 6) return [17, 24, 39];
  return [
    parseInt(h.slice(0, 2), 16),
    parseInt(h.slice(2, 4), 16),
    parseInt(h.slice(4, 6), 16),
  ];
}

export function rgbToHex([r, g, b]) {
  const toH = (v) => clamp(Math.round(v), 0, 255).toString(16).padStart(2, "0");
  return `#${toH(r)}${toH(g)}${toH(b)}`;
}

export function relativeLuminance(hex) {
  const [r, g, b] = hexToRgb(hex).map((c) => {
    const s = c / 255;
    return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrastRatio(hex1, hex2) {
  const l1 = relativeLuminance(hex1);
  const l2 = relativeLuminance(hex2);
  const hi = Math.max(l1, l2);
  const lo = Math.min(l1, l2);
  return (hi + 0.05) / (lo + 0.05);
}

/**
 * Ensure `fgHex` achieves at least `minRatio` contrast against `bgHex`
 * by blending monotonically toward white or black.
 */
export function ensureReadableColor(fgHex, bgHex, minRatio = 4.5) {
  if (contrastRatio(fgHex, bgHex) >= minRatio) return fgHex;
  const fg = hexToRgb(fgHex);
  const whiteRatio = contrastRatio("#ffffff", bgHex);
  const blackRatio = contrastRatio("#000000", bgHex);
  const target = whiteRatio >= blackRatio ? [255, 255, 255] : [0, 0, 0];

  let lo = 0;
  let hi = 1;
  let best = rgbToHex(target);
  for (let i = 0; i < 20; i++) {
    const mid = (lo + hi) / 2;
    const cand = rgbToHex([
      fg[0] + (target[0] - fg[0]) * mid,
      fg[1] + (target[1] - fg[1]) * mid,
      fg[2] + (target[2] - fg[2]) * mid,
    ]);
    if (contrastRatio(cand, bgHex) >= minRatio) {
      best = cand;
      hi = mid;
    } else {
      lo = mid;
    }
  }
  return best;
}

export function applyPaletteToTokens(palette) {
  const surface = palette?.surface || "#111827";
  const rawFg = palette?.foreground || "#f8fafc";
  const rawAccent = palette?.accent || "#3b82f6";
  const rawSecondary = palette?.secondary || "#8b5cf6";

  const foreground = ensureReadableColor(rawFg, surface, 4.5);
  const accentText = ensureReadableColor(rawAccent, surface, 4.5);
  const secondaryText = ensureReadableColor(rawSecondary, surface, 4.5);
  const onAccent = ensureReadableColor(palette?.on_accent || "#ffffff", rawAccent, 4.5);

  return {
    "--aurora-surface": surface,
    "--aurora-foreground": foreground,
    "--aurora-accent": rawAccent,
    "--aurora-accent-text": accentText,
    "--aurora-secondary": rawSecondary,
    "--aurora-secondary-text": secondaryText,
    "--aurora-on-accent": onAccent,
    "--aurora-mode": palette?.mode || "dark",
  };
}

export function mergeWidgetConfig(defaults = DEFAULT_WIDGETS, saved = {}) {
  const useSavedCoords = Number(saved?.version || 0) >= LAYOUT_VERSION;
  const savedWidgets = saved?.widgets || {};
  const grid = Number(saved?.grid_size || DEFAULT_GRID_SIZE);
  const merged = {};
  for (const [id, def] of Object.entries(defaults)) {
    const s = savedWidgets[id] || {};
    merged[id] = {
      id,
      label: def.label,
      enabled: typeof s.enabled === "boolean" ? s.enabled : def.enabled,
      x: snapToGrid(useSavedCoords ? (s.x ?? def.x) : def.x, grid),
      y: snapToGrid(useSavedCoords ? (s.y ?? def.y) : def.y, grid),
      width: Math.max(160, snapToGrid(useSavedCoords ? (s.width ?? def.width) : def.width, grid)),
      height: Math.max(80, snapToGrid(useSavedCoords ? (s.height ?? def.height) : def.height, grid)),
      opacity: clamp(Number(s.opacity ?? def.opacity), 0.2, 1.0),
    };
  }
  return {
    version: LAYOUT_VERSION,
    grid_size: grid,
    widgets: merged,
  };
}
