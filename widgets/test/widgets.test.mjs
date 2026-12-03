import test from "node:test";
import assert from "node:assert/strict";

import {
  DEFAULT_WIDGETS,
  LAYOUT_VERSION,
  applyPaletteToTokens,
  computeDefaultWidgets,
  contrastRatio,
  ensureReadableColor,
  mergeWidgetConfig,
  snapToGrid,
} from "../renderer/widgets.js";

test("snapToGrid aligns coordinates to grid size", () => {
  assert.equal(snapToGrid(0, 16), 0);
  assert.equal(snapToGrid(7, 16), 0);
  assert.equal(snapToGrid(9, 16), 16);
  assert.equal(snapToGrid(31, 16), 32);
  assert.equal(snapToGrid(105, 16), 112);
});

test("ensureReadableColor enforces WCAG >= 4.5:1 against dark and light surfaces", () => {
  const fixedOnDark = ensureReadableColor("#222233", "#111827", 4.5);
  assert.ok(contrastRatio(fixedOnDark, "#111827") >= 4.5);

  const fixedOnLight = ensureReadableColor("#dddddd", "#f8fafc", 4.5);
  assert.ok(contrastRatio(fixedOnLight, "#f8fafc") >= 4.5);
});

test("applyPaletteToTokens produces contrast-safe CSS custom properties", () => {
  const tokens = applyPaletteToTokens({
    surface: "#12151f",
    foreground: "#2b3040",
    accent: "#3b4252",
    secondary: "#434c5e",
    on_accent: "#555555",
    mode: "dark",
  });
  assert.ok(contrastRatio(tokens["--aurora-foreground"], tokens["--aurora-surface"]) >= 4.5);
  assert.ok(contrastRatio(tokens["--aurora-accent-text"], tokens["--aurora-surface"]) >= 4.5);
  assert.ok(contrastRatio(tokens["--aurora-on-accent"], tokens["--aurora-accent"]) >= 4.5);
});

test("mergeWidgetConfig includes all 5 widgets and clamps bounds/opacity", () => {
  const merged = mergeWidgetConfig(DEFAULT_WIDGETS, {
    version: LAYOUT_VERSION,
    grid_size: 16,
    widgets: {
      clock: { enabled: false, x: 25, y: 41, width: 50, height: 20, opacity: 0.05 },
    },
  });
  assert.deepEqual(Object.keys(merged.widgets).sort(), ["clock", "media", "sysmon", "theme", "weather"]);
  assert.equal(merged.version, LAYOUT_VERSION);
  assert.equal(merged.widgets.clock.enabled, false);
  assert.equal(merged.widgets.clock.x, 32);
  assert.equal(merged.widgets.clock.y, 48);
  assert.equal(merged.widgets.clock.width, 160);
  assert.equal(merged.widgets.clock.height, 80);
  assert.equal(merged.widgets.clock.opacity, 0.2);
});

test("computeDefaultWidgets places widgets on right side and upgrades legacy v1 coords", () => {
  const defs = computeDefaultWidgets(1920, 16);
  assert.ok(defs.clock.x > 1500);
  assert.ok(defs.theme.x > 1200);
  const upgraded = mergeWidgetConfig(defs, {
    grid_size: 16,
    widgets: { clock: { enabled: false, x: 32, y: 32, opacity: 0.5 } },
  });
  assert.equal(upgraded.widgets.clock.enabled, false);
  assert.equal(upgraded.widgets.clock.opacity, 0.5);
  assert.equal(upgraded.widgets.clock.x, defs.clock.x);
});
