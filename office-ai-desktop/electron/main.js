// Electron main process: frameless window, Python backend sidecar on
// 127.0.0.1:<random free port> with a per-session token, single-instance lock.
const { app, BrowserWindow, ipcMain, dialog } = require('electron');
const { spawn, execFile } = require('child_process');
const crypto = require('crypto');
const http = require('http');
const net = require('net');
const path = require('path');
const fs = require('fs');

const isDev = !app.isPackaged;
let mainWindow = null;
let backendProcess = null;
let backendPort = null;
let sessionToken = crypto.randomBytes(32).toString('hex');
let backendStatus = 'starting';

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.once('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

function dataDir() {
  const base = process.env.LOCALAPPDATA || app.getPath('appData');
  return path.join(base, 'OfficeAssistant', 'data');
}

function backendCommand() {
  if (app.isPackaged) {
    const exe = path.join(process.resourcesPath, 'backend-dist',
      'office-backend', 'office-backend.exe');
    return { command: exe, args: [] };
  }
  const python = process.platform === 'win32' ? 'python' : 'python3';
  return { command: python, args: [path.join(__dirname, '..', 'backend', 'main.py')] };
}

function staticDir() {
  return app.isPackaged
    ? path.join(process.resourcesPath, 'renderer')
    : path.join(__dirname, '..', 'src');
}

async function startBackend() {
  backendPort = await freePort();
  const { command, args } = backendCommand();
  const env = {
    ...process.env,
    HOST: '127.0.0.1',
    PORT: String(backendPort),
    STATIC_DIR: staticDir(),
    ASSISTANT_DATA_DIR: dataDir(),
    ASSISTANT_SESSION_TOKEN: sessionToken,
    PYTHONUTF8: '1',
  };
  backendProcess = spawn(command, args, {
    env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'],
  });
  // Logs must never contain document text or user questions: metadata only.
  backendProcess.stdout.on('data', (d) => console.log('[backend]', String(d).trim().split('\n').pop()));
  backendProcess.stderr.on('data', (d) => console.error('[backend]', String(d).trim().split('\n').pop()));
  backendProcess.on('exit', (code) => {
    backendStatus = 'stopped';
    sendStatus();
    if (mainWindow && code !== 0 && code !== null) {
      dialog.showErrorBox('خطای سرویس محلی',
        'سرویس محلی متوقف شد. برنامه را دوباره اجرا کنید.');
    }
  });
}

function pollHealth(timeoutMs = 45000) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    const attempt = () => {
      const req = http.get(
        { host: '127.0.0.1', port: backendPort, path: '/api/health', timeout: 2000 },
        (res) => {
          res.resume();
          if (res.statusCode === 200) return resolve();
          retry();
        });
      req.on('error', retry);
      req.on('timeout', () => { req.destroy(); retry(); });
    };
    const retry = () => {
      if (Date.now() > deadline) reject(new Error('backend health timeout'));
      else setTimeout(attempt, 400);
    };
    attempt();
  });
}

function sendStatus() {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('backend:status', {
      status: backendStatus, port: backendPort,
    });
  }
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1280, height: 820, minWidth: 960, minHeight: 620,
    frame: false, backgroundColor: '#0f172a', show: false,
    icon: path.join(__dirname, '..', 'src', 'assets', 'icon.png'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true, nodeIntegration: false, sandbox: true,
    },
  });
  mainWindow.loadURL(`http://127.0.0.1:${backendPort}/`);
  mainWindow.once('ready-to-show', () => mainWindow.show());
  mainWindow.on('maximize', sendStatus);
  mainWindow.on('unmaximize', sendStatus);
  mainWindow.on('closed', () => { mainWindow = null; });
}

function killBackendTree() {
  if (!backendProcess || backendProcess.killed) return;
  if (process.platform === 'win32') {
    execFile('taskkill', ['/PID', String(backendProcess.pid), '/T', '/F'],
      () => {});
  } else {
    backendProcess.kill('SIGTERM');
  }
  backendProcess = null;
}

ipcMain.handle('window:minimize', () => mainWindow && mainWindow.minimize());
ipcMain.handle('window:toggle-maximize', () => {
  if (!mainWindow) return false;
  if (mainWindow.isMaximized()) mainWindow.unmaximize();
  else mainWindow.maximize();
  return mainWindow.isMaximized();
});
ipcMain.handle('window:close', () => mainWindow && mainWindow.close());
ipcMain.handle('window:is-maximized', () => !!(mainWindow && mainWindow.isMaximized()));
ipcMain.handle('app:session-info', () => ({
  baseUrl: `http://127.0.0.1:${backendPort}`,
  token: sessionToken, status: backendStatus,
}));

// Single-instance lock: a second launch focuses the running window.
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
    }
  });

  // Optional auto-update: only when the seller configures an update feed.
  // Fully offline otherwise; a failed check never blocks the app.
  function setupAutoUpdate() {
    if (!app.isPackaged || !process.env.UPDATE_FEED_URL) return;
    try {
      const { autoUpdater } = require('electron-updater');
      autoUpdater.setFeedURL({ provider: 'generic', url: process.env.UPDATE_FEED_URL });
      autoUpdater.checkForUpdatesAndNotify().catch(() => {});
    } catch (e) { /* updater is optional */ }
  }

  app.whenReady().then(async () => {
    setupAutoUpdate();
    try {
      await startBackend();
      backendStatus = 'starting';
      await pollHealth(45000);
      backendStatus = 'running';
      createWindow();
      sendStatus();
    } catch (err) {
      dialog.showErrorBox('خطای راه‌اندازی',
        'سرویس محلی در مهلت مقرر آماده نشد. لطفاً برنامه را دوباره اجرا کنید.');
      killBackendTree();
      app.quit();
    }
  });

  app.on('window-all-closed', () => app.quit());
  app.on('before-quit', killBackendTree);
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0 && backendPort) createWindow();
  });
}
