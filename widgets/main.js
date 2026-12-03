const fs = require("fs");
const http = require("http");
const net = require("net");
const path = require("path");
const { spawn } = require("child_process");
const {
  app,
  BrowserWindow,
  dialog,
  globalShortcut,
  ipcMain,
  Menu,
  screen,
  Tray,
} = require("electron");

const OVERLAY_ONLY = process.argv.includes("--overlay-only");
const SMOKE_TEST = process.argv.includes("--smoke-test");

let apiBaseUrl = process.env.AURORA_API_URL || "";
let backendProc = null;
let controlWindow = null;
let overlayWindow = null;
let tray = null;
let overlayVisible = true;
app.isQuitting = false;

function getIconPath() {
  if (app.isPackaged) {
    const p = path.join(process.resourcesPath, "aurora.ico");
    if (fs.existsSync(p)) return p;
  }
  const devIco = path.join(__dirname, "..", "assets", "aurora.ico");
  return fs.existsSync(devIco) ? devIco : undefined;
}

function findFreePort(preferred = 17842) {
  return new Promise((resolve) => {
    const srv = net.createServer();
    srv.unref();
    srv.on("error", () => {
      const srv2 = net.createServer();
      srv2.unref();
      srv2.listen(0, "127.0.0.1", () => {
        const port = srv2.address().port;
        srv2.close(() => resolve(port));
      });
    });
    srv.listen(preferred, "127.0.0.1", () => {
      const port = srv.address().port;
      srv.close(() => resolve(port));
    });
  });
}

function httpRequest(urlStr, method = "GET", bodyObj = null) {
  return new Promise((resolve, reject) => {
    const u = new URL(urlStr);
    const body = bodyObj ? JSON.stringify(bodyObj) : null;
    const req = http.request(
      {
        hostname: u.hostname,
        port: u.port,
        path: u.pathname + u.search,
        method,
        headers: body
          ? { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body) }
          : {},
      },
      (res) => {
        let data = "";
        res.on("data", (c) => (data += c));
        res.on("end", () => {
          try {
            resolve({ status: res.statusCode, data: data ? JSON.parse(data) : {} });
          } catch {
            resolve({ status: res.statusCode, data: {} });
          }
        });
      }
    );
    req.on("error", reject);
    if (body) req.write(body);
    req.end();
  });
}

async function waitForBackend(baseUrl, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await httpRequest(`${baseUrl}/api/status`);
      if (res.status === 200) return res.data;
    } catch {
      // Retry until ready
    }
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error(`Aurora backend did not respond at ${baseUrl}`);
}

async function ensureBackend() {
  if (apiBaseUrl) {
    return waitForBackend(apiBaseUrl);
  }
  const port = await findFreePort(17842);
  apiBaseUrl = `http://127.0.0.1:${port}`;

  let cmd;
  let args;
  let cwd;
  if (app.isPackaged) {
    cmd = path.join(process.resourcesPath, "backend", "aurora-backend.exe");
    args = ["serve", "--with-scheduler", "--port", String(port)];
    cwd = path.dirname(cmd);
  } else {
    const rootDir = path.join(__dirname, "..");
    const pyw = path.join(rootDir, ".venv", "Scripts", "pythonw.exe");
    const py = path.join(rootDir, ".venv", "Scripts", "python.exe");
    cmd = fs.existsSync(pyw) ? pyw : py;
    args = ["-m", "aurora.cli", "serve", "--with-scheduler", "--port", String(port)];
    cwd = rootDir;
  }

  backendProc = spawn(cmd, args, {
    cwd,
    env: process.env,
    windowsHide: true,
    stdio: "ignore",
  });

  return waitForBackend(apiBaseUrl);
}

function createOverlayWindow() {
  const display = screen.getPrimaryDisplay();
  const { x, y, width, height } = display.workArea;

  overlayWindow = new BrowserWindow({
    x,
    y,
    width,
    height,
    show: !SMOKE_TEST && overlayVisible,
    transparent: true,
    frame: false,
    thickFrame: false,
    roundedCorners: false,
    autoHideMenuBar: true,
    alwaysOnTop: true,
    skipTaskbar: true,
    hasShadow: false,
    focusable: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  overlayWindow.on("will-resize", (e) => e.preventDefault());
  overlayWindow.setMenuBarVisibility(false);
  overlayWindow.setIgnoreMouseEvents(true, { forward: true });
  overlayWindow.loadFile(path.join(__dirname, "renderer", "index.html"));
}

function createControlWindow() {
  controlWindow = new BrowserWindow({
    width: 960,
    height: 660,
    minWidth: 860,
    minHeight: 600,
    show: !SMOKE_TEST,
    frame: false,
    backgroundColor: "#0b0f19",
    icon: getIconPath(),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  controlWindow.on("close", (e) => {
    if (!app.isQuitting && !SMOKE_TEST) {
      e.preventDefault();
      controlWindow.hide();
    }
  });

  controlWindow.loadFile(path.join(__dirname, "renderer", "panel.html"));
}

function showControlPanel() {
  if (!controlWindow || controlWindow.isDestroyed()) {
    createControlWindow();
  } else {
    controlWindow.show();
    controlWindow.focus();
  }
}

function setOverlayVisible(visible) {
  overlayVisible = Boolean(visible);
  if (overlayWindow && !overlayWindow.isDestroyed()) {
    if (overlayVisible && !SMOKE_TEST) overlayWindow.showInactive();
    else overlayWindow.hide();
  }
  if (tray) buildTrayMenu();
}

function buildTrayMenu() {
  if (!tray) return;
  const menu = Menu.buildFromTemplate([
    { label: "Open Aurora Control Center", click: () => showControlPanel() },
    { type: "separator" },
    { label: "Apply Next Wallpaper", click: () => httpRequest(`${apiBaseUrl}/api/actions/next`, "POST", {}).catch(() => {}) },
    { label: "Veto Candidate", click: () => httpRequest(`${apiBaseUrl}/api/actions/veto`, "POST", {}).catch(() => {}) },
    {
      label: overlayVisible ? "Hide Desktop Widgets" : "Show Desktop Widgets",
      click: () => setOverlayVisible(!overlayVisible),
    },
    { label: "Keep Current (Favorite)", click: () => httpRequest(`${apiBaseUrl}/api/actions/keep`, "POST", {}).catch(() => {}) },
    { type: "separator" },
    { label: "Undo Last Change", click: () => httpRequest(`${apiBaseUrl}/api/actions/revert`, "POST", { which: "latest" }).catch(() => {}) },
    { label: "Restore Original Baseline", click: () => httpRequest(`${apiBaseUrl}/api/actions/revert`, "POST", { which: "baseline" }).catch(() => {}) },
    { type: "separator" },
    {
      label: "Quit Aurora",
      click: () => {
        app.isQuitting = true;
        app.quit();
      },
    },
  ]);
  tray.setContextMenu(menu);
}

function setupTrayAndHotkey() {
  const ico = getIconPath();
  if (ico) {
    tray = new Tray(ico);
    tray.setToolTip("Aurora — Wallpaper & Theme Rotator");
    tray.on("double-click", () => showControlPanel());
    buildTrayMenu();
  }

  try {
    globalShortcut.register("CommandOrControl+Alt+Right", () => {
      httpRequest(`${apiBaseUrl}/api/actions/next`, "POST", {}).catch(() => {});
    });
  } catch {
    // Ignore if another app owns the shortcut
  }
}

ipcMain.on("aurora:set-ignore-mouse", (_event, ignore) => {
  if (!overlayWindow || overlayWindow.isDestroyed()) return;
  if (ignore) overlayWindow.setIgnoreMouseEvents(true, { forward: true });
  else overlayWindow.setIgnoreMouseEvents(false);
});

ipcMain.handle("aurora:get-api-url", () => apiBaseUrl);

ipcMain.handle("aurora:pick-folder", async () => {
  const res = await dialog.showOpenDialog(controlWindow || undefined, {
    title: "Select Wallpaper Folder",
    properties: ["openDirectory"],
  });
  if (res.canceled || !res.filePaths.length) return null;
  return res.filePaths[0];
});

ipcMain.handle("aurora:window-control", (_event, action) => {
  if (action === "minimize" && controlWindow) controlWindow.minimize();
  else if (action === "close" && controlWindow) controlWindow.hide();
  else if (action === "quit") {
    app.isQuitting = true;
    app.quit();
  }
});

ipcMain.handle("aurora:set-overlay-visible", (_event, visible) => {
  setOverlayVisible(visible);
  return overlayVisible;
});

ipcMain.handle("aurora:get-overlay-visible", () => overlayVisible);

ipcMain.handle("aurora:open-panel", () => {
  if (!OVERLAY_ONLY) showControlPanel();
});

function startFullscreenWatcher() {
  let hiddenByFullscreen = false;
  setInterval(async () => {
    if (!overlayWindow || overlayWindow.isDestroyed() || !overlayVisible || SMOKE_TEST) return;
    try {
      const res = await httpRequest(`${apiBaseUrl}/api/fullscreen`);
      const fs = Boolean(res.data && res.data.fullscreen);
      if (fs && !hiddenByFullscreen) {
        hiddenByFullscreen = true;
        overlayWindow.hide();
      } else if (!fs && hiddenByFullscreen) {
        hiddenByFullscreen = false;
        overlayWindow.showInactive();
      }
    } catch {
      // Ignore transient errors
    }
  }, 1000);
}

app.whenReady().then(async () => {
  Menu.setApplicationMenu(null);
  try {
    const status = await ensureBackend();
    createOverlayWindow();
    startFullscreenWatcher();
    if (!OVERLAY_ONLY) {
      createControlWindow();
      if (!SMOKE_TEST) setupTrayAndHotkey();
    }
    if (SMOKE_TEST) {
      if (!status || status.has_baseline !== true) {
        console.error("Smoke test failed: baseline not captured", status);
        app.isQuitting = true;
        app.exit(1);
        return;
      }
      console.log("Smoke test OK:", JSON.stringify({ version: status.version, has_baseline: status.has_baseline }));
      app.isQuitting = true;
      app.quit();
    }
  } catch (err) {
    console.error("Failed to start Aurora:", err);
    app.isQuitting = true;
    app.exit(1);
  }
});

app.on("before-quit", () => {
  app.isQuitting = true;
  globalShortcut.unregisterAll();
  if (backendProc && !backendProc.killed) {
    try {
      backendProc.kill();
    } catch {
      // Ignore
    }
  }
});

app.on("window-all-closed", () => {
  if (OVERLAY_ONLY || SMOKE_TEST || app.isQuitting) {
    app.quit();
  }
});
