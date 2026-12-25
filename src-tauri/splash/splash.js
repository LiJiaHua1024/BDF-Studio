const statusEl = document.getElementById('status-text');
const progressEl = document.getElementById('progress-fill');
const errorEl = document.getElementById('error-box');
const actionsEl = document.getElementById('actions-row');
const logsEl = document.getElementById('tech-logs');
const retryBtn = document.getElementById('retry-btn');
const logsDirBtn = document.getElementById('logs-dir-btn');
const splashDragbar = document.getElementById('splash-dragbar');
const splashCloseBtn = document.getElementById('splash-close-btn');

function invoke(cmd, args) {
  const api = window.__TAURI__ && window.__TAURI__.core ? window.__TAURI__.core : window.__TAURI_INTERNALS__;
  return api ? api.invoke(cmd, args || {}) : Promise.reject(new Error('Tauri IPC unavailable'));
}

if (splashDragbar) {
  splashDragbar.addEventListener('mousedown', (event) => {
    if (event.button !== 0 || (event.target instanceof Element && event.target.closest('button'))) return;
    invoke('desktop_start_dragging').catch(() => {});
  });
}
if (splashCloseBtn) {
  splashCloseBtn.addEventListener('click', () => {
    invoke('desktop_close').catch(() => window.close());
  });
}
const logsDisclosure = document.getElementById('logs-disclosure');
const logsToggle = document.getElementById('logs-toggle');
if (logsDisclosure && logsToggle && logsEl) {
  logsToggle.addEventListener('click', () => {
    const next = logsDisclosure.getAttribute('data-open') !== 'true';
    logsDisclosure.setAttribute('data-open', next ? 'true' : 'false');
    logsToggle.setAttribute('aria-expanded', next ? 'true' : 'false');
    logsEl.hidden = !next;
  });
}
window.addEventListener('contextmenu', (event) => {
  if (event.target instanceof Element && event.target.closest('pre')) return;
  event.preventDefault();
});

function sanitizeSplashError(raw) {
  const text = String(raw || '')
    .replace(/Traceback \(most recent call last\):[\s\S]*/i, 'Local engine encountered a startup error. Open logs for details.')
    .replace(/(token=|token:\s*|Bearer\s+|X-BDF-Studio-(?:Desktop-)?Token:\s*)[^\s&"',;)]+/gi, '$1[REDACTED]')
    .replace(/\s+/g, ' ')
    .trim();
  return text.length > 320 ? text.slice(0, 317) + '...' : text;
}

async function pollState() {
  try {
    const status = await invoke('get_backend_status');
    if (status) {
      statusEl.textContent = status.message || statusEl.textContent;
      const pct = Math.max(8, Math.min(100, Math.round((status.progress || 0.25) * 100)));
      progressEl.style.width = pct + '%';
      if (status.error) {
        errorEl.textContent = sanitizeSplashError(status.error);
        errorEl.classList.add('visible');
        actionsEl.classList.add('visible');
      } else {
        errorEl.classList.remove('visible');
        actionsEl.classList.remove('visible');
      }
    }
    const logs = await invoke('get_startup_logs');
    if (Array.isArray(logs) && logs.length) {
      logsEl.textContent = logs.join('\n');
      logsEl.scrollTop = logsEl.scrollHeight;
    }
  } catch (_err) {
    // Keep polling gently during startup.
  }
}

retryBtn.addEventListener('click', () => {
  errorEl.classList.remove('visible');
  actionsEl.classList.remove('visible');
  invoke('retry_backend_start').catch(() => {});
});

logsDirBtn.addEventListener('click', () => {
  invoke('open_startup_log_dir').catch(() => {});
});

pollState();
window.setInterval(pollState, 350);
