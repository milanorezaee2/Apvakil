// Calendar + tools views + password lock + reminders.
// Loaded after renderer.js; reuses its globals via window hooks below.
(function () {
  const $ = (id) => document.getElementById(id);
  const FA_MONTHS = ['فروردین', 'اردیبهشت', 'خرداد', 'تیر', 'مرداد', 'شهریور',
    'مهر', 'آبان', 'آذر', 'دی', 'بهمن', 'اسفند'];
  const faNum = (n) => String(n ?? '').replace(/\d/g, (d) => '۰۱۲۳۴۵۶۷۸۹'[d]);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
      (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
  let calYear, calMonth, casesDocs = [];

  function api(path, opts) { return window._api(path, opts); }
  function toast(t) { window._toast(t); }
  function caseId() { return window._currentCaseId(); }

  // ---------------------------------------------------------- password lock
  async function checkAuth() {
    try {
      const s = await api('/api/auth/status');
      if (s.has_password && !s.unlocked) {
        $('auth-overlay').classList.remove('hidden');
        return false;
      }
    } catch (e) { /* never brick the UI */ }
    return true;
  }

  async function login() {
    try {
      await api('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ password: $('auth-password').value }) });
      $('auth-overlay').classList.add('hidden');
      location.reload();
    } catch (e) { toast(e.message); }
  }

  // -------------------------------------------------------------- reminders
  async function checkReminders() {
    const cid = caseId();
    if (!cid) return;
    try {
      const r = await api(`/api/cases/${cid}/reminders?days=3`);
      if (r.items.length) {
        const first = r.items[0];
        toast(`⏰ ${r.items.length} مورد تا ۳ روز آینده سررسید دارد`);
        if ('Notification' in window && Notification.permission === 'granted') {
          new Notification('یادآوری مهلت', {
            body: `${first.title || first.amount_text || ''} — موعد نزدیک است` });
        } else if ('Notification' in window
                   && Notification.permission === 'default') {
          Notification.requestPermission();
        }
      }
    } catch (e) { /* reminders are best-effort */ }
  }

  // --------------------------------------------------------------- calendar
  function jalaliToday() {
    const parts = new Intl.DateTimeFormat('fa-IR', {
      year: 'numeric', month: 'numeric' }).formatToParts(new Date());
    const get = (t) => Number(parts.find((p) => p.type === t).value
      .replace(/[۰-۹]/g, (d) => '۰۱۲۳۴۵۶۷۸۹'.indexOf(d)));
    return { year: get('year'), month: get('month') };
  }

  async function renderCalendar() {
    const cid = caseId();
    $('cal-title').textContent = cid
      ? `${FA_MONTHS[calMonth - 1]} ${faNum(calYear)}` : 'پرونده‌ای انتخاب نشده';
    const grid = $('calendar-grid');
    grid.innerHTML = '';
    if (!cid) return;
    const data = await api(`/api/cases/${cid}/calendar?year=${calYear}&month=${calMonth}`);
    (data.weekdays || []).forEach((w) => {
      const h = document.createElement('div');
      h.className = 'cal-weekday';
      h.textContent = w;
      grid.appendChild(h);
    });
    for (let b = 0; b < (data.first_offset || 0); b++) {
      const blank = document.createElement('div');
      blank.className = 'cal-cell blank';
      grid.appendChild(blank);
    }
    for (let d = 1; d <= (data.days_in_month || 31); d++) {
      const cell = document.createElement('div');
      cell.className = 'cal-cell';
      const items = data.days[String(d).padStart(2, '0')] || [];
      cell.innerHTML = `<span class="cal-day">${faNum(d)}</span>` +
        items.map((i) => `<span class="cal-item ${i.status}">${esc(i.title)}</span>`).join('');
      cell.onclick = () => {
        $('cal-day-detail').innerHTML = items.length
          ? items.map((i) => `<div>• ${esc(i.title)} — ${esc(i.status)} (${esc(i.due)})</div>`).join('')
          : '<span class="muted">برای این روز مهلتی ثبت نشده است.</span>';
      };
      grid.appendChild(cell);
    }
  }

  // ------------------------------------------------------------------ tools
  async function fillDocSelectors() {
    const cid = caseId();
    if (!cid) return;
    const docs = await api(`/api/cases/${cid}/documents`);
    casesDocs = docs;
    ['tool-doc', 'cmp-a', 'cmp-b'].forEach((id) => {
      $(id).innerHTML = docs.map(
        (d) => `<option value="${d.id}">${esc(d.filename)}</option>`).join('');
    });
  }

  async function loadLan() {
    const state = $('lan-state');
    if (!state) return;
    if (!window.assistantAPI || !window.assistantAPI.getServerConfig) {
      state.textContent = 'این تنظیم فقط در برنامه نصب‌شده (دسکتاپ) فعال است.';
      return;
    }
    try {
      const cfg = await window.assistantAPI.getServerConfig();
      const check = (id, on) => { const n = $(id); if (n) n.checked = !!on; };
      check('lan-local', cfg.mode === 'local');
      check('lan-server', cfg.mode === 'server');
      check('lan-client', cfg.mode === 'client');
      if (cfg.serverUrl) $('lan-server-url').value = cfg.serverUrl;
      const h = await api('/api/health').catch(() => null);
      if (cfg.mode === 'server' && h && h.lan_ips && h.lan_ips.length) {
        state.textContent = `این سیستم سرور دفتر است. بقیه این آدرس را در برنامه یا مرورگر بزنند: http://${h.lan_ips[0]}:8000`;
      } else if (cfg.mode === 'client') {
        state.textContent = `حالت اتصال به سرور دفتر: ${cfg.serverUrl || ''}`;
      } else {
        state.textContent = 'حالت فعلی: فقط همین سیستم.';
      }
    } catch (e) { /* best-effort */ }
  }

  async function saveLan() {
    if (!window.assistantAPI || !window.assistantAPI.saveServerConfig) {
      return toast('این تنظیم فقط در برنامه نصب‌شده (دسکتاپ) فعال است.');
    }
    const mode = $('lan-server').checked ? 'server'
      : $('lan-client').checked ? 'client' : 'local';
    const serverUrl = $('lan-server-url').value.trim();
    if (mode === 'client' && !serverUrl) {
      return toast('آدرس سرور دفتر را بنویسید (مثل http://192.168.1.20:8000).');
    }
    toast('ذخیره شد؛ برنامه دوباره راه‌اندازی می‌شود…');
    await window.assistantAPI.saveServerConfig({ mode, serverUrl });
  }

  async function loadServerCfg() {
    const st = $('srv-state');
    if (!st) return;
    try {
      const r = await api('/api/settings/server');
      if (r.server_url) $('srv-url').value = r.server_url;
      if (r.office_name) $('srv-office').value = r.office_name;
      st.textContent = r.server_url
        ? `سرور فروشنده: ${r.server_url}${r.bundled ? ' (داخل نصب‌کننده تنظیم شده)' : ''}`
        : 'سروری تنظیم نشده؛ فعال‌سازی با کد دستی است.';
    } catch (e) { /* best-effort */ }
  }

  async function onTool(act) {
    const cid = caseId();
    const out = $('tool-output');
    const docId = Number($('tool-doc').value);
    try {
      if (act === 'summarize') {
        const r = await api(`/api/documents/${docId}/summarize`, { method: 'POST' });
        out.textContent = r.summary;
      } else if (act === 'ocr') {
        const r = await api(`/api/documents/${docId}/ocr`, { method: 'POST' });
        out.textContent = r.ok
          ? `OCR انجام شد؛ ${faNum(r.pages_ocr_done)} صفحه خوانده شد.`
          : r.message;
      } else if (act === 'compare') {
        const r = await api(`/api/cases/${cid}/compare`, {
          method: 'POST',
          body: JSON.stringify({ doc_a: Number($('cmp-a').value),
                                 doc_b: Number($('cmp-b').value) }) });
        out.textContent = `شباهت دو سند: ${faNum(Math.round(r.similarity * 100))}٪\n` +
          r.fields.map((f) => `${f.same ? '✔' : '⚠️'} ${f.field}: ` +
            `[${f.doc_a_values.join('، ') || '—'}] در برابر [${f.doc_b_values.join('، ') || '—'}]`).join('\n') +
          `\n${r.note}`;
      } else if (act === 'letter') {
        const r = await api(`/api/cases/${cid}/letters`, {
          method: 'POST',
          body: JSON.stringify({ kind: $('letter-kind').value,
                                 title: $('letter-title').value }) });
        out.textContent = `${r.draft}\n\n(${r.note})`;
      } else if (act === 'excel') {
        window.open(`/api/cases/${cid}/reports/excel`, '_blank');
      } else if (act === 'print') {
        window.open(`/api/cases/${cid}/reports/print`, '_blank');
      } else if (act === 'server-save') {
        await api('/api/settings/server', { method: 'POST',
          body: JSON.stringify({ server_url: $('srv-url').value,
                                 office_name: $('srv-office').value }) });
        toast('تنظیمات سرور ذخیره شد ✅'); loadServerCfg();
      } else if (act === 'lan-save') {
        await saveLan();
      } else if (act === 'backup') {
        const r = await api('/api/system/backup', { method: 'POST' });
        toast(`پشتیبان ساخته شد: ${r.name}`);
        listBackups();
      } else if (act === 'set-password') {
        await api('/api/auth/set', {
          method: 'POST',
          body: JSON.stringify({ password: $('new-password').value }) });
        $('new-password').value = '';
        toast('رمز ذخیره شد. از اجرای بعد، برنامه رمز می‌خواهد.');
      } else if (act === 'online-save') {
        const r = await api('/api/settings/online', {
          method: 'POST',
          body: JSON.stringify({
            enabled: $('online-enabled').checked,
            base_url: $('online-base').value.trim() || 'https://api.openai.com/v1',
            model: $('online-model').value.trim() || 'gpt-4o-mini',
            api_key: $('online-key').value.trim() }) });
        $('online-key').value = '';
        toast(r.enabled ? 'حالت آنلاین فعال شد.' : 'تنظیمات آنلاین ذخیره شد.');
        showOnlineState(r);
      } else if (act === 'case-online') {
        const cases = await api('/api/cases');
        const cur = cases.find((c) => c.id === cid);
        const target = !(cur && cur.online_allowed);
        if (target && !confirm('⚠️ با این کار، بخش‌هایی از اسناد این پرونده در حالت آنلاین به اینترنت فرستاده می‌شود. این پرونده حساس نیست؟')) return;
        const r = await api(`/api/cases/${cid}/online`, {
          method: 'POST', body: JSON.stringify({ allowed: target }) });
        toast(r.online_allowed ? 'آنلاین برای این پرونده مجاز شد.' : 'آنلاین برای این پرونده بسته شد.');
        loadOnline();
      } else if (act === 'update-check') {
        const r = await api('/api/system/update-check');
        $('update-result').textContent = r.update_available
          ? `نسخه جدید ${r.latest} آماده است! ${r.notes || ''}` +
            (r.url ? ` دانلود: ${r.url}` : ' از فروشنده فایل نصب تازه را بگیرید.')
          : (r.message || `نسخه فعلی (${r.current}) به‌روز است.`);
      }
    } catch (e) { toast(e.message); }
  }

  function showOnlineState(r) {
    $('online-state').textContent = r.enabled
      ? `حالت آنلاین روشن است — مدل: ${r.model} — کلید: ${r.has_key ? 'وارد شده' : 'وارد نشده'}`
      : 'حالت آنلاین خاموش است؛ برنامه کاملاً آفلاین کار می‌کند.';
  }

  async function loadOnline() {
    try {
      const r = await api('/api/settings/online');
      $('online-enabled').checked = r.enabled;
      $('online-base').value = r.base_url;
      $('online-model').value = r.model;
      showOnlineState(r);
      const cid = caseId();
      if (cid) {
        const cases = await api('/api/cases');
        const cur = cases.find((c) => c.id === cid);
        $('btn-case-online').textContent = cur && cur.online_allowed
          ? '🌐 آنلاین برای این پرونده: مجاز است (برای بستن بزنید)'
          : 'اجازه آنلاین برای این پرونده';
      }
    } catch (e) { /* settings are best-effort */ }
  }

  async function listBackups() {
    const items = await api('/api/system/backup').catch(() => []);
    $('backup-list').innerHTML = items.map((b) =>
      `<li><span>${esc(b.name)}<br><span class="doc-meta">${faNum(Math.round(b.size / 1024))} کیلوبایت</span></span>
       <a href="/api/system/backup/${encodeURIComponent(b.name)}">دانلود</a></li>`).join('') ||
      '<li class="muted">هنوز پشتیبانی نیست.</li>';
  }

  function switchView(view) {
    document.body.dataset.view = view;
    ['home', 'cases', 'chat', 'freechat', 'prevention', 'calendar', 'tools', 'settings'].forEach((v) => {
      const el = document.getElementById(`view-${v}`);
      if (el) el.classList.toggle('hidden', v !== view);
      const nav = document.getElementById(`nav-${v}`);
      if (nav) nav.classList.toggle('active', v === view);
    });
    if (view === 'calendar') renderCalendar();
    if (view === 'tools') { fillDocSelectors(); }
    if (view === 'settings') { listBackups(); loadOnline(); loadLan(); loadServerCfg(); }
  }

  document.addEventListener('DOMContentLoaded', async () => {
    const today = jalaliToday();
    calYear = today.year; calMonth = today.month;
    await checkAuth();
    $('btn-auth-login').onclick = login;
    $('auth-password').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') login();
    });
    ['home', 'cases', 'chat', 'freechat', 'prevention', 'calendar', 'tools', 'settings'].forEach((v) => {
      const nav = $(`nav-${v}`);
      if (nav) nav.addEventListener('click', () => switchView(v), true);
    });
    $('cal-prev').onclick = () => {
      calMonth -= 1; if (calMonth < 1) { calMonth = 12; calYear -= 1; }
      renderCalendar();
    };
    $('cal-next').onclick = () => {
      calMonth += 1; if (calMonth > 12) { calMonth = 1; calYear += 1; }
      renderCalendar();
    };
    document.querySelectorAll('#view-tools button[data-tool], #view-settings button[data-tool]').forEach((b) => {
      b.addEventListener('click', () => onTool(b.dataset.tool));
    });
    document.querySelector('#view-calendar').classList.add('view');
    setTimeout(checkReminders, 4000);
  });

  window._switchExtraView = switchView;
})();
