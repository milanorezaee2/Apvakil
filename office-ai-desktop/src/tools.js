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
      window._authState = s;
      if (!s.unlocked) {
        $('auth-overlay').classList.remove('hidden');
        $('auth-username').classList.toggle('hidden', !s.has_users);
        $('auth-password').placeholder = s.has_users
          ? 'رمز ورود شما' : 'رمز ورود';
        return false;
      }
    } catch (e) { /* never brick the UI */ }
    return true;
  }

  async function login() {
    try {
      const body = { password: $('auth-password').value };
      if (!$('auth-username').classList.contains('hidden')) {
        body.username = $('auth-username').value.trim();
      }
      const r = await api('/api/auth/login', {
        method: 'POST', body: JSON.stringify(body) });
      if (r.token) localStorage.setItem('sy_user_token', r.token);
      $('auth-overlay').classList.add('hidden');
      location.reload();
    } catch (e) { toast(e.message); }
  }

  async function logout() {
    try { await api('/api/auth/logout', { method: 'POST' }); } catch (e) { /* best effort */ }
    localStorage.removeItem('sy_user_token');
    location.reload();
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
      } else if (act === 'embed-index') {
        const state = $('embed-state');
        if (state) state.textContent = 'در حال ساخت… کمی صبر کنید.';
        const r = await api('/api/system/embed-index', { method: 'POST' });
        if (state) state.textContent = r.message;
        toast(r.ok ? 'جست‌وجوی معنایی آماده شد ✅' : r.message);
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
      } else if (act === 'user-add') {
        const username = $('u-username').value.trim();
        const password = $('u-password').value;
        if (!username || !password) return toast('نام کاربری و رمز را بنویسید.');
        const wasLegacy = !!(window._me && window._me.legacy);
        await api('/api/users', {
          method: 'POST',
          body: JSON.stringify({ username,
            display_name: $('u-name').value.trim(), password,
            role: $('u-role').value }) });
        ['u-username', 'u-name', 'u-password'].forEach((i) => { $(i).value = ''; });
        if (wasLegacy) {
          toast('کاربر ساخته شد؛ حالا با نام کاربری و رمز همان کاربر وارد شوید.');
          setTimeout(() => logout(), 1200);
          return;
        }
        toast('کاربر ساخته شد ✅');
        loadUsers();
      } else if (act === 'my-password') {
        await api('/api/users/me/password', {
          method: 'POST',
          body: JSON.stringify({ current: $('my-cur-password').value,
                                 new: $('my-new-password').value }) });
        $('my-cur-password').value = '';
        $('my-new-password').value = '';
        toast('رمز شما عوض شد ✅');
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

  // ---------------------------------------------------- users (manager)
  const ROLE_FA = { admin: 'مدیر', lawyer: 'وکیل', secretary: 'منشی' };

  async function loadUsers() {
    const card = $('users-card');
    if (!card) return;
    const me = window._me
      || await api('/api/users/me').catch(() => null);
    const isAdmin = !!(me && me.role === 'admin');
    card.classList.toggle('hidden', !isAdmin);
    const myBox = $('my-password-box');
    if (myBox) myBox.classList.toggle('hidden', !(me && !me.legacy));
    if (!isAdmin) return;
    const list = $('users-list');
    try {
      const users = await api('/api/users');
      $('users-legacy-note').classList.toggle('hidden', users.length > 0);
      list.innerHTML = users.map((u) => `
        <div class="users-row">
          <span class="u-name${u.active ? '' : ' u-off'}">${esc(u.display_name)}</span>
          <span class="muted" dir="ltr">${esc(u.username)}</span>
          <select data-uid="${u.id}" class="u-role-sel" ${u.active ? '' : 'disabled'}>
            ${['admin', 'lawyer', 'secretary'].map((r) =>
              `<option value="${r}" ${r === u.role ? 'selected' : ''}>${ROLE_FA[r]}</option>`).join('')}
          </select>
          <button data-uact="toggle" data-uid="${u.id}">${u.active ? 'غیرفعال کردن' : 'فعال کردن'}</button>
          <button data-uact="password" data-uid="${u.id}">رمز تازه</button>
          ${u.active ? '' : '<span class="muted">(غیرفعال)</span>'}
        </div>`).join('') || '<p class="muted">هنوز کاربری نیست.</p>';
      list.querySelectorAll('.u-role-sel').forEach((sel) => {
        sel.addEventListener('change', async () => {
          try {
            await api(`/api/users/${sel.dataset.uid}`, {
              method: 'PATCH',
              body: JSON.stringify({ role: sel.value }) });
            toast('نقش ذخیره شد ✅');
          } catch (e) { toast(e.message); loadUsers(); }
        });
      });
      list.querySelectorAll('button[data-uact]').forEach((btn) => {
        btn.addEventListener('click', async () => {
          const uid = btn.dataset.uid;
          try {
            if (btn.dataset.uact === 'toggle') {
              const users2 = await api('/api/users');
              const u = users2.find((x) => x.id === Number(uid));
              await api(`/api/users/${uid}`, {
                method: 'PATCH',
                body: JSON.stringify({ active: !(u && u.active) }) });
            } else {
              const pw = prompt('رمز تازه این کاربر (دست‌کم ۶ نویسه):');
              if (!pw) return;
              await api(`/api/users/${uid}`, {
                method: 'PATCH',
                body: JSON.stringify({ password: pw }) });
              toast('رمز تازه گذاشته شد ✅');
            }
            loadUsers();
          } catch (e) { toast(e.message); }
        });
      });
    } catch (e) { /* card simply stays empty for non-managers */ }
  }

  async function loadEmbedState() {
    const state = $('embed-state');
    if (!state) return;
    try {
      const h = await api('/api/health');
      const e = h.embed || {};
      state.textContent = e.available
        ? `مدل معنایی فعال است: ${e.model} — ${faNum(e.vectors)} بخش از اسناد معنایی شده‌اند.`
        : 'مدل معنایی روی این رایانه نصب نیست؛ جست‌وجو با روش کلیدواژه‌ای انجام می‌شود.';
    } catch (err) { /* best effort */ }
  }

  // ------------------------------------------------------------- finance
  const fmtMoney = (n) => Number(n || 0).toLocaleString('fa-IR');

  async function renderFinance() {
    const root = $('finance-root');
    if (!root) return;
    try {
      const f = await api('/api/finance/summary');
      const monthPaid = {};
      (f.month.paid || []).forEach((m) => { monthPaid[m.currency] = m.amount; });
      const cards = f.by_currency.map((c) => `
        <div class="fin-grid">
          <div class="fin-card danger">طلب دفتر (${esc(c.currency)}) — پرداخت‌نشده<b>${fmtMoney(c.unpaid)}</b></div>
          <div class="fin-card danger">از آن عقب‌افتاده<b>${fmtMoney(c.overdue)}</b></div>
          <div class="fin-card good">گرفته‌شده تا امروز<b>${fmtMoney(c.paid)}</b></div>
          <div class="fin-card good">گرفته‌شده این ماه (${esc(f.month.jalali)})<b>${fmtMoney(monthPaid[c.currency] || 0)}</b></div>
        </div>`).join('');
      const rows = f.per_case.map((r) => `
        <tr><td>${esc(r.title)}</td><td>${esc(r.currency)}</td>
        <td>${fmtMoney(r.unpaid)}</td><td>${fmtMoney(r.paid)}</td>
        <td>${r.overdue ? faNum(r.overdue) + ' مورد' : '—'}</td></tr>`).join('');
      root.innerHTML = (cards || '<p class="muted">هنوز مبلغی ثبت نشده است.</p>') + `
        <div class="pv-card"><h3>به تفکیک پرونده</h3>
        <table class="pv"><tr><th>پرونده</th><th>ارز</th><th>طلب (پرداخت‌نشده)</th><th>گرفته‌شده</th><th>عقب‌افتاده</th></tr>
        ${rows || '<tr><td colspan="5" class="muted">موردی نیست.</td></tr>'}</table>
        <p class="muted">این فقط جمع مبالغی است که از اسناد استخراج و ثبت شده‌اند؛ گزارش حسابداری رسمی نیست.</p></div>`;
    } catch (e) {
      root.innerHTML = '<p class="muted">داشبورد مالی فقط برای مدیر و وکیل نمایش داده می‌شود.</p>';
    }
  }

  function switchView(view) {
    document.body.dataset.view = view;
    ['home', 'cases', 'chat', 'freechat', 'prevention', 'calendar', 'tools', 'settings', 'finance'].forEach((v) => {
      const el = document.getElementById(`view-${v}`);
      if (el) el.classList.toggle('hidden', v !== view);
      const nav = document.getElementById(`nav-${v}`);
      if (nav) nav.classList.toggle('active', v === view);
    });
    if (view === 'calendar') renderCalendar();
    if (view === 'tools') { fillDocSelectors(); }
    if (view === 'settings') { listBackups(); loadOnline(); loadLan(); loadServerCfg(); loadUsers(); loadEmbedState(); }
    if (view === 'finance') renderFinance();
  }

  document.addEventListener('DOMContentLoaded', async () => {
    const today = jalaliToday();
    calYear = today.year; calMonth = today.month;
    await checkAuth();
    $('btn-auth-login').onclick = login;
    $('auth-password').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') login();
    });
    ['home', 'cases', 'chat', 'freechat', 'prevention', 'calendar', 'tools', 'settings', 'finance'].forEach((v) => {
      const nav = $(`nav-${v}`);
      if (nav) nav.addEventListener('click', () => switchView(v), true);
    });
    const logoutBtn = $('btn-logout');
    if (logoutBtn) logoutBtn.onclick = logout;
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
