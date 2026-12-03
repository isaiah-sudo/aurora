const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("auroraOverlay", {
  setIgnoreMouseEvents: (ignore) => ipcRenderer.send("aurora:set-ignore-mouse", Boolean(ignore)),
  getApiBaseUrl: () => ipcRenderer.invoke("aurora:get-api-url"),
  openControlPanel: () => ipcRenderer.invoke("aurora:open-panel"),
});

contextBridge.exposeInMainWorld("auroraApp", {
  getApiBaseUrl: () => ipcRenderer.invoke("aurora:get-api-url"),
  pickFolder: () => ipcRenderer.invoke("aurora:pick-folder"),
  windowControl: (action) => ipcRenderer.invoke("aurora:window-control", action),
  setOverlayVisible: (visible) => ipcRenderer.invoke("aurora:set-overlay-visible", Boolean(visible)),
  getOverlayVisible: () => ipcRenderer.invoke("aurora:get-overlay-visible"),
});
