// contextBridge only: the renderer gets window.assistantAPI and nothing else.
// contextIsolation stays ON, nodeIntegration stays OFF.
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('assistantAPI', {
  minimize: () => ipcRenderer.invoke('window:minimize'),
  toggleMaximize: () => ipcRenderer.invoke('window:toggle-maximize'),
  close: () => ipcRenderer.invoke('window:close'),
  isMaximized: () => ipcRenderer.invoke('window:is-maximized'),
  getSessionInfo: () => ipcRenderer.invoke('app:session-info'),
  getServerConfig: () => ipcRenderer.invoke('app:server-config'),
  saveServerConfig: (cfg) => ipcRenderer.invoke('app:save-server-config', cfg),
  onBackendStatus: (callback) => {
    const listener = (_event, payload) => callback(payload);
    ipcRenderer.on('backend:status', listener);
    return () => ipcRenderer.removeListener('backend:status', listener);
  },
});
