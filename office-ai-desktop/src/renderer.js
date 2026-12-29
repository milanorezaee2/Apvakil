// Renderer: chat + cases + documents UI logic. No business logic here —
// every rule (retrieval, prevention, scoring) runs in the Python backend.
(function () {
  const $ = (id) => document.getElementById(id);
  const fa = window.PreventionView.faNum;
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
      (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
  let session = { baseUrl: '', token: '' };
  let currentCaseId = null;
  let casesById = new Map();
  const CASE_STATUS = { active: 'در جریان', closed: 'مختومه', archived: 'بایگانی‌شده' };
  let currentView = 'chat';

  async function initSession() {
    if (window.assistantAPI) {
      try { session = await window.assistantAPI.getSessionInfo(); } catch (e) { /* web preview */ }
    }
  }

  async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (session.token) headers['X-Session-Token'] = session.token;
    const userToken = localStorage.getItem('sy_user_token');
    if (userToken) headers['X-User-Token'] = userToken;
    if (options.body && typeof options.body === 'string') {
      headers['Content-Type'] = 'application/json';
    }
    const res = await fetch(`${session.baseUrl}${path}`, { ...options, headers });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `خطای ${res.status}`);
    return data;
  }

  // hooks for tools.js (calendar/tools/auth live there)
  window._api = (...args) => api(...args);
  window._toast = (...args) => toast(...args);
  window._currentCaseId = () => currentCaseId;

  function warnConflicts(conflicts) {
    if (!conflicts || !conflicts.length) return;
    const lines = conflicts.map((x) =>
      `• پرونده «${x.title}» — مطابقت: ${x.matched.join('، ')}`).join('\n');
    alert('⚠️ هشدار بررسی تعارض منافع\n\nاین شخص در پرونده دیگری هم دیده می‌شود:\n'
      + lines + '\n\nکار انجام شد، اما لطفاً خودتان بررسی کنید که تعارض منافع نباشد.');
  }

  function toast(text) {
    const el = $('toast');
    el.textContent = text;
    el.classList.remove('hidden');
    setTimeout(() => el.classList.add('hidden'), 3500);
  }

  // ---------------------------------------------------------- window chrome
  function bindWindowControls() {
    if (!window.assistantAPI) return;
    $('btn-min').onclick = () => window.assistantAPI.minimize();
    $('btn-max').onclick = () => window.assistantAPI.toggleMaximize();
    $('btn-close').onclick = () => window.assistantAPI.close();
  }

  // ---------------------------------------------------------------- status
  async function refreshHealth() {
    try {
      const h = await api('/api/health');
      const ok = h.status === 'ok';
      $('status-service').textContent = `سرویس محلی: ${ok ? 'متصل و سالم' : 'نامشخص'}`;
      $('status-service').className = ok ? 'ok' : 'bad';
      const o = h.ollama || {};
      const mn = $('model-name');
      if (mn && o.model) mn.textContent = o.model;
      $('model-status').textContent = o.available && o.model_present
        ? '✅ مدل محلی فعال است'
        : o.available ? '⚠️ Ollama فعال است اما مدل نصب نیست — حالت استخراجی'
        : 'حالت استخراجی فعال است (Ollama در دسترس نیست) — پاسخ‌ها از متن اسناد استخراج می‌شوند.';
    } catch (e) {
      $('status-service').textContent = 'سرویس محلی: قطع';
      $('status-service').className = 'bad';
    }
  }

  async function loadMe() {
    try {
      const me = await api('/api/users/me');
      window._me = me;
      const chip = $('user-chip');
      if (chip && me) {
        chip.classList.remove('hidden');
        $('user-chip-text').textContent =
          `👤 ${me.display_name} (${me.role_fa})`;
      }
      if (me && me.role === 'secretary') {
        const nf = $('nav-finance');
        if (nf) nf.classList.add('hidden');
      }
    } catch (e) { /* lock screen: after login the page reloads anyway */ }
  }

  async function loadTeam() {
    try { window._teamList = await api('/api/team'); }
    catch (e) { window._teamList = window._teamList || []; }
  }
  window._reloadTeam = loadTeam;

  // ----------------------------------------------------------------- cases
  async function loadCases() {
    const cases = await api('/api/cases');
    casesById = new Map(cases.map((c) => [c.id, c]));
    const list = $('cases-list');
    list.innerHTML = '';
    const select = $('toolbar-case');
    select.innerHTML = '<option value="">انتخاب پرونده…</option>';
    for (const c of cases) {
      const li = document.createElement('li');
      if (c.id === currentCaseId) li.className = 'selected';
      const dateStr = c.created_at
        ? new Intl.DateTimeFormat('fa-IR', { dateStyle: 'medium' }).format(new Date(c.created_at))
        : '';
      const st = CASE_STATUS[c.status] || CASE_STATUS.active;
      const stCls = c.status === 'closed' ? 'st-closed' : c.status === 'archived' ? 'st-archived' : 'st-active';
      const extra = [c.case_number ? `ش.پ ${c.case_number}` : '', c.client_phone || '', dateStr]
        .filter(Boolean).join(' — ');
      li.innerHTML = `<span>${esc(c.title)} <span class="chip ${stCls}">${st}</span><br><span class="doc-meta">${esc(c.client || '')} — ${fa(c.doc_count)} سند${extra ? ` — ${extra}` : ''}</span></span>`;
      const del = document.createElement('button');
      del.className = 'del'; del.textContent = '🗑';
      del.title = 'حذف پرونده';
      del.onclick = async (ev) => {
        ev.stopPropagation();
        if (!confirm(`پرونده «${c.title}» و همه اسنادش حذف شود؟`)) return;
        await api(`/api/cases/${c.id}`, { method: 'DELETE' });
        if (currentCaseId === c.id) selectCase(null);
        loadCases();
      };
      li.appendChild(del);
      li.onclick = () => selectCase(c.id);
      list.appendChild(li);
      const opt = document.createElement('option');
      opt.value = c.id; opt.textContent = c.title;
      if (c.id === currentCaseId) opt.selected = true;
      select.appendChild(opt);
    }
    const hc = $('home-cases-count');
    if (hc) hc.textContent = fa(cases.length);
    const chatSel = $('chat-case-select');
    if (chatSel) {
      chatSel.innerHTML = select.innerHTML;
      chatSel.value = currentCaseId || '';
    }
  }

  async function selectCase(id) {
    currentCaseId = id;
    $('status-case').textContent = id
      ? `پرونده انتخاب‌شده: ${$('toolbar-case').selectedOptions[0]?.textContent || id}`
      : 'پرونده انتخاب‌شده: —';
    await loadCases();
    await loadDocuments();
    fillClientForm(id);
    await loadChatHistory();
    if (id) await refreshPreventionBadge();
    else $('alert-badge').classList.add('hidden');
    if (currentView === 'prevention') await showPrevention();
  }

  function fillClientForm(id) {
    const c = id ? casesById.get(id) : null;
    const set = (elId, v) => { const n = $(elId); if (n) n.value = v || ''; };
    set('ci-client', c && c.client);
    set('ci-phone', c && c.client_phone);
    set('ci-nid', c && c.client_national_id);
    set('ci-number', c && c.case_number);
    set('ci-notes', c && c.notes);
    const st = $('ci-status');
    if (st) st.value = (c && c.status) || 'active';
  }

  async function saveClientInfo() {
    if (!currentCaseId) return toast('ابتدا یک پرونده انتخاب کنید.');
    try {
      const saved = await api(`/api/cases/${currentCaseId}`, {
        method: 'PATCH',
        body: JSON.stringify({
          client: $('ci-client').value.trim(),
          client_phone: $('ci-phone').value.trim(),
          client_national_id: $('ci-nid').value.trim(),
          case_number: $('ci-number').value.trim(),
          status: $('ci-status').value,
          notes: $('ci-notes').value.trim(),
        }),
      });
      await loadCases();
      toast('اطلاعات موکل ذخیره شد.');
      warnConflicts(saved.conflicts);
    } catch (e) { toast(e.message); }
  }

  async function createCase() {
    const title = $('new-case-title').value.trim();
    if (!title) return toast('عنوان پرونده را وارد کنید.');
    const c = await api('/api/cases', {
      method: 'POST',
      body: JSON.stringify({
        title, client: $('new-case-client').value.trim(),
        client_phone: $('new-case-phone').value.trim(),
        client_national_id: $('new-case-nid').value.trim(),
        case_number: $('new-case-number').value.trim(),
      }),
    });
    warnConflicts(c.conflicts);
    ['new-case-title', 'new-case-client', 'new-case-phone', 'new-case-nid',
     'new-case-number'].forEach((i) => { $(i).value = ''; });
    await selectCase(c.id);
    toast('پرونده ساخته شد.');
  }

  async function createSample() {
    const r = await api('/api/cases/0/sample', { method: 'POST' });
    await selectCase(r.case_id);
    toast('پرونده نمونه با دو سند ساخته شد و موتور پیشگیری اجرا شد. حالا بپرسید: «مهلت پرداخت قرارداد نمونه کی است؟»');
    addMessage('bot', 'پرونده نمونه آماده است. می‌توانید بپرسید: «مهلت پرداخت قرارداد نمونه کی است؟» یا «مبلغ کل قرارداد چقدر است؟» و در نمای «موتور پیشگیری» مهلت‌های استخراج‌شده را تأیید کنید.');
  }

  // ------------------------------------------------------------- documents
  async function loadDocuments() {
    const list = $('documents-list');
    list.innerHTML = '';
    if (!currentCaseId) {
      $('status-docs').textContent = 'تعداد اسناد: ۰';
      const hd0 = $('home-docs-count');
      if (hd0) hd0.textContent = '۰';
      return;
    }
    const docs = await api(`/api/cases/${currentCaseId}/documents`);
    $('status-docs').textContent = `تعداد اسناد: ${fa(docs.length)}`;
    const hd = $('home-docs-count');
    if (hd) hd.textContent = fa(docs.length);
    $('chat-context-bar').textContent = `گفت‌وگو محدود به اسناد همین پرونده است (${fa(docs.length)} سند).`;
    for (const d of docs) {
      const li = document.createElement('li');
      li.innerHTML = `<span>${esc(d.filename)}<br><span class="doc-meta">${fa(d.chunk_count)} بخش — صفحات: ${fa(d.pages_without_text)} بدون متن</span>
        ${d.pages_without_text > 0 ? '<br><span class="ocr-flag">⚠️ صفحه اسکن‌شده: نیازمند OCR است (متن قابل استخراج نیست)</span>' : ''}</span>`;
      const view = document.createElement('button');
      view.textContent = '👁 مشاهده';
      view.title = 'دیدن فایل اصلی';
      view.onclick = async (ev) => {
        ev.stopPropagation();
        try {
          const headers = {};
          if (session.token) headers['X-Session-Token'] = session.token;
          const ut = localStorage.getItem('sy_user_token');
          if (ut) headers['X-User-Token'] = ut;
          const res = await fetch(`${session.baseUrl}/api/documents/${d.id}/file`,
            { headers });
          if (!res.ok) throw new Error('باز نشد');
          const url = URL.createObjectURL(await res.blob());
          window.open(url, '_blank');
        } catch (e) { toast(e.message); }
      };
      li.appendChild(view);
      const ana = document.createElement('button');
      ana.textContent = '🔍 تحلیل';
      ana.title = 'نوع سند، اطلاعات و چک‌لیست بازبینی';
      ana.onclick = (ev) => { ev.stopPropagation(); showDocAnalysis(d.id); };
      li.appendChild(ana);
      const del = document.createElement('button');
      del.className = 'del'; del.textContent = '🗑';
      del.onclick = async (ev) => {
        ev.stopPropagation();
        await api(`/api/documents/${d.id}`, { method: 'DELETE' });
        loadDocuments(); refreshPreventionBadge();
      };
      li.appendChild(del);
      list.appendChild(li);
    }
  }

  async function uploadToCase(caseId, file) {
    const form = new FormData();
    form.append('file', file);
    return api(`/api/cases/${caseId}/documents`, { method: 'POST', body: form });
  }

  async function uploadFile(file) {
    if (!currentCaseId) return toast('ابتدا یک پرونده انتخاب کنید.');
    try {
      const r = await uploadToCase(currentCaseId, file);
      if (r.needs_ocr) toast('سند بارگذاری شد؛ برخی صفحات اسکن‌شده‌اند و نیازمند OCR هستند.');
      else toast(`سند «${r.filename}» نمایه شد و استخراج پیشگیری انجام شد.`);
      await loadDocuments();
      await refreshPreventionBadge();
    } catch (e) {
      toast(e.message); // duplicate hash (409) and unsupported type land here
    }
  }

  async function uploadMany(files) {
    if (!currentCaseId) return toast('ابتدا یک پرونده انتخاب کنید.');
    const list = [...files];
    let done = 0;
    for (const f of list) {
      try { await uploadToCase(currentCaseId, f); done += 1; }
      catch (e) { toast(e.message); }
    }
    await loadDocuments();
    await refreshPreventionBadge();
    if (list.length > 1) toast(`${fa(done)} سند از ${fa(list.length)} سند وارد پرونده شد.`);
  }

  const IMPORTABLE = ['.pdf', '.docx', '.xlsx', '.txt'];
  async function importFolder(files) {
    const all = [...files].filter((f) =>
      IMPORTABLE.some((x) => f.name.toLowerCase().endsWith(x)));
    if (!all.length) {
      return toast('در این پوشه فایل قابل پشتیبانی (PDF، Word، Excel، متن) پیدا نشد.');
    }
    const groups = new Map();
    for (const f of all) {
      const parts = (f.webkitRelativePath || f.name).split('/');
      const title = parts.length >= 3 ? parts[1] : parts[0];
      if (!groups.has(title)) groups.set(title, []);
      groups.get(title).push(f);
    }
    toast(`در حال وارد کردن ${fa(all.length)} فایل در ${fa(groups.size)} پرونده…`);
    const existing = await api('/api/cases');
    const byTitle = new Map(existing.map((c) => [c.title, c.id]));
    let okCount = 0; let skipCount = 0; let firstCase = null;
    for (const [title, groupFiles] of groups) {
      let caseId = byTitle.get(title);
      if (!caseId) {
        const c = await api('/api/cases', {
          method: 'POST', body: JSON.stringify({ title, client: '' }),
        });
        caseId = c.id; byTitle.set(title, caseId);
      }
      if (!firstCase) firstCase = caseId;
      for (const f of groupFiles) {
        try { await uploadToCase(caseId, f); okCount += 1; }
        catch (e) { skipCount += 1; }
      }
    }
    await loadCases();
    if (firstCase) await selectCase(firstCase);
    toast(`وارد کردن تمام شد: ${fa(okCount)} سند در ${fa(groups.size)} پرونده.` +
      (skipCount ? ` ${fa(skipCount)} فایل رد شد (تکراری یا خراب).` : ''));
  }

  async function exportCasePackage() {
    if (!currentCaseId) return toast('ابتدا یک پرونده انتخاب کنید.');
    try {
      const res = await fetch(
        `${session.baseUrl}/api/cases/${currentCaseId}/export`,
        { headers: session.token ? { 'X-Session-Token': session.token } : {} });
      if (!res.ok) throw new Error('بسته ساخته نشد.');
      const blob = await res.blob();
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `SanadYar-case-${currentCaseId}.zip`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 4000);
      toast('بسته پرونده ساخته و دانلود شد.');
    } catch (e) { toast(e.message); }
  }

  async function importCasePackage(file) {
    const form = new FormData();
    form.append('file', file);
    try {
      const r = await api('/api/cases/import', { method: 'POST', body: form });
      await loadCases();
      await selectCase(r.id);
      toast(`پرونده کامل وارد شد (${fa(r.documents)} سند).`);
    } catch (e) { toast(e.message); }
  }

  function bindUpload() {
    const zone = $('drop-zone');
    zone.onclick = () => $('file-input').click();
    $('file-input').onchange = (e) => {
      if (e.target.files.length) uploadMany(e.target.files);
      e.target.value = '';
    };
    zone.ondragover = (e) => { e.preventDefault(); zone.classList.add('drag'); };
    zone.ondragleave = () => zone.classList.remove('drag');
    zone.ondrop = (e) => {
      e.preventDefault(); zone.classList.remove('drag');
      if (e.dataTransfer.files.length) uploadMany(e.dataTransfer.files);
    };
    const expBtn = $('btn-export-case');
    if (expBtn) expBtn.onclick = exportCasePackage;
    const impCaseBtn = $('btn-import-case');
    if (impCaseBtn) impCaseBtn.onclick = () => $('case-import-input').click();
    const caseImp = $('case-import-input');
    if (caseImp) caseImp.onchange = (e) => {
      if (e.target.files[0]) importCasePackage(e.target.files[0]);
      e.target.value = '';
    };
    const impBtn = $('btn-import-folder');
    if (impBtn) impBtn.onclick = () => $('folder-input').click();
    const folderInput = $('folder-input');
    if (folderInput) folderInput.onchange = (e) => {
      if (e.target.files.length) importFolder(e.target.files);
      e.target.value = '';
    };
  }

  // ------------------------------------------------------------------ chat
  function addMessage(role, text, extra) {
    const div = document.createElement('div');
    div.className = `msg ${role}${extra && extra.mode === 'extractive' ? ' extract' : ''}`;
    div.textContent = text;
    if (extra) {
      const wrap = document.createElement('div');
      wrap.className = 'sources';
      if (extra.mode) {
        const m = document.createElement('span');
        m.className = 'chip mode';
        m.textContent = extra.mode === 'llm' ? 'پاسخ مدل محلی'
          : extra.mode === 'online' ? '☁️ پاسخ آنلاین'
          : 'حالت استخراجی (بدون مدل)';
        wrap.appendChild(m);
      }
      (extra.sources || []).forEach((s) => {
        const chip = document.createElement('span');
        chip.className = 'chip';
        chip.textContent = `📄 ${s.filename}، صفحه ${fa(s.page)}`;
        chip.title = s.text || '';
        wrap.appendChild(chip);
      });
      if (extra.needs_ocr) {
        const w = document.createElement('span');
        w.className = 'chip warn';
        w.textContent = '⚠️ برخی صفحات اسکن‌شده‌اند و نیازمند OCR هستند؛ پاسخ ممکن است ناقص باشد.';
        wrap.appendChild(w);
      }
      div.appendChild(wrap);
    }
    $('chat-messages').appendChild(div);
    const sc = $('chat-scroll') || $('chat-messages');
    sc.scrollTop = sc.scrollHeight;
    return div;
  }

  async function sendChat(ev) {
    ev.preventDefault();
    const q = $('chat-input').value.trim();
    if (!q) return;
    $('chat-input').value = '';
    const hero = $('chat-hero');
    if (hero) hero.classList.add('hidden');
    addMessage('user', q);
    const bubble = addMessage('bot', 'در حال جست‌وجو در اسناد…');
    let textNode = bubble.firstChild;
    let answer = '', meta = null, started = false;
    try {
      const headers = { 'Content-Type': 'application/json' };
      if (session.token) headers['X-Session-Token'] = session.token;
      const res = await fetch(`${session.baseUrl}/api/chat/stream`, {
        method: 'POST', headers,
        body: JSON.stringify({ query: q, case_id: currentCaseId }),
      });
      if (!res.ok || !res.body) throw new Error('stream unavailable');
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const events = buffer.split('\n\n');
        buffer = events.pop();
        for (const raw of events) {
          const line = raw.trim();
          if (!line.startsWith('data:')) continue;
          const obj = JSON.parse(line.slice(5));
          if (obj.type === 'sources') {
            meta = { sources: obj.sources, needs_ocr: obj.needs_ocr, mode: '' };
          } else if (obj.type === 'delta') {
            if (!started) { textNode.textContent = ''; started = true; }
            answer += obj.text;
            textNode.textContent = answer;
            const sc = $('chat-scroll') || $('chat-messages');
            sc.scrollTop = sc.scrollHeight;
          } else if (obj.type === 'done' && meta) {
            meta.mode = obj.mode;
          }
        }
      }
      if (meta && answer) {
        // rebuild bubble with citations/mode chips now that we know them
        const keep = answer;
        bubble.remove();
        addMessage('bot', keep, meta);
        return;
      }
      if (!answer) throw new Error('empty stream');
    } catch (e) {
      // graceful fallback to the non-streaming endpoint
      try {
        const r = await api('/api/chat', {
          method: 'POST',
          body: JSON.stringify({ query: q, case_id: currentCaseId }),
        });
        bubble.remove();
        addMessage('bot', r.answer, r);
      } catch (e2) {
        bubble.remove();
        addMessage('bot', `خطا: ${e2.message}`);
      }
    }
  }

  async function loadChatHistory() {
    const box = $('chat-messages');
    box.innerHTML = '';
    const hero = $('chat-hero');
    if (hero) hero.classList.toggle('hidden', !!currentCaseId);
    if (!currentCaseId) return;
    try {
      const items = await api(`/api/cases/${currentCaseId}/chat`);
      for (const m of items) {
        if (m.role === 'user') addMessage('user', m.text);
        else addMessage('bot', m.text, m.sources && m.sources.length
          ? { sources: m.sources, mode: m.mode } : null);
      }
      if (!items.length) {
        addMessage('bot', 'گفت‌وگوی این پرونده خالی است؛ پرسش خود را بپرسید.');
      }
    } catch (e) { /* history is best-effort */ }
  }

  // ------------------------------------------------------------- prevention
  async function refreshPreventionBadge() {
    if (!currentCaseId) return;
    try {
      const dash = await api(`/api/cases/${currentCaseId}/prevention`);
      const n = dash.counters.candidate_deadlines + dash.counters.overdue_deadlines
        + dash.counters.overdue_tasks + dash.counters.overdue_receivables;
      const badge = $('alert-badge');
      badge.textContent = fa(n);
      badge.classList.toggle('hidden', n === 0);
      const ha = $('home-alerts-count');
      if (ha) ha.textContent = fa(n);
      return dash;
    } catch (e) { /* badge is best-effort */ }
  }

  async function showDocAnalysis(docId) {
    const box = $('doc-analysis');
    if (!box || !currentCaseId) return;
    box.classList.remove('hidden');
    box.innerHTML = '<span class="muted">در حال تحلیل سند…</span>';
    try {
      const r = await api(`/api/cases/${currentCaseId}/documents/analysis`);
      const item = (r.items || []).find((x) => x.id === docId);
      if (!item) {
        box.innerHTML = '<span class="muted">تحلیل این سند پیدا نشد.</span>';
        return;
      }
      const fields = item.fields.length
        ? item.fields.map((f) =>
            `<div>• <b>${esc(f.label)}:</b> ${esc(f.value)}</div>`).join('')
        : '<span class="muted">اطلاعات مشخصی پیدا نشد.</span>';
      const review = item.review.map((x) =>
        `<div>${x.found ? '<span class="check-ok">✔</span>'
                         : '<span class="check-missing">✘</span>'} ${esc(x.label)}`
        + (x.hint ? `<br><small class="muted">${esc(x.hint)}</small>` : '')
        + '</div>').join('');
      box.innerHTML = '<h3>🔍 تحلیل خودکار سند</h3>'
        + `<div>نوع سند (حدس خودکار): <b>${esc(item.doc_type_fa)}</b>`
        + ` — فایل: ${esc(item.filename)}</div>`
        + `<h4>اطلاعات دیده‌شده در متن</h4>${fields}`
        + `<h4>چک‌لیست بازبینی (برای وکیل)</h4>${review}`
        + `<p class="muted">⚠️ ${esc(r.warning)}</p>`;
      box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } catch (e) {
      box.innerHTML = `<span class="muted">${esc(e.message)}</span>`;
    }
  }

  async function showPrevention() {
    await loadTeam();
    try {
      const lk = await api('/api/legal/deadlines');
      window._legalKinds = lk.items || [];
    } catch (e) { /* card simply stays empty */ }
    const root = $('prevention-root');
    if (!currentCaseId) {
      root.innerHTML = '<p class="muted">ابتدا یک پرونده انتخاب کنید.</p>';
      return;
    }
    const dash = await api(`/api/cases/${currentCaseId}/prevention`);
    window.PreventionView.render(root, dash, { onAction });
    refreshPreventionBadge();
    loadAudit();
  }

  const AUDIT_FA = {
    document_added: 'بارگذاری سند', deadline_confirmed: 'تأیید مهلت',
    deadline_added: 'ساخت مهلت دستی', deadline_edited: 'ویرایش مهلت',
    deadline_deleted: 'حذف مهلت', task_done: 'انجام وظیفه',
    receivable_paid: 'ثبت پرداخت', license_activated: 'فعال‌سازی برنامه',
    case_created: 'ساخت پرونده', case_updated: 'ویرایش مشخصات موکل',
    user_created: 'ساخت کاربر', user_updated: 'ویرایش کاربر',
    user_login: 'ورود کاربر', user_password: 'تغییر رمز',
    legal_deadline: 'محاسبه مهلت قانونی', case_imported: 'وارد کردن پرونده',
  };

  async function loadAudit() {
    const el = $('audit-list');
    if (!el || !currentCaseId) return;
    try {
      const items = await api(`/api/cases/${currentCaseId}/audit`);
      el.innerHTML = items.length ? items.map((i) =>
        `<div>• ${esc(AUDIT_FA[i.event] || i.event)} — ${esc(i.detail || '')}${i.actor ? ` — توسط ${esc(i.actor)}` : ''} <span class="muted">(${i.created_at.replace('T', ' ')})</span></div>`).join('')
        : '<span class="muted">هنوز رویدادی ثبت نشده است.</span>';
    } catch (e) { /* audit is best-effort */ }
  }

  async function onAction(act, id, assignee) {
    if (act === 'task-create') {
      const title = $('tk-title').value.trim();
      if (!title) return toast('عنوان وظیفه را بنویسید.');
      const r = await api(`/api/cases/${currentCaseId}/tasks`, {
        method: 'POST',
        body: JSON.stringify({ title, assignee: $('tk-asg').value.trim(),
                               due_date: $('tk-date').value || null }) });
      window.PreventionView.render($('prevention-root'), r.dashboard, { onAction });
      return loadAudit();
    }
    if (act === 'legal-add') {
      const kindEl = $('lg-kind');
      const dateEl = $('lg-date');
      if (!kindEl || !kindEl.value || !dateEl || !dateEl.value) {
        return toast('نوع مهلت و تاریخ ابلاغ را انتخاب کنید.');
      }
      try {
        const r = await api(`/api/cases/${currentCaseId}/legal-deadline`, {
          method: 'POST',
          body: JSON.stringify({ kind: kindEl.value,
                                 notified_date: dateEl.value }) });
        window.PreventionView.render($('prevention-root'), r.dashboard, { onAction });
        refreshPreventionBadge();
        toast(`سررسید: ${r.due_jalali} (${r.basis}) — به‌صورت نامزد ثبت شد؛ لطفاً بررسی و تأیید کنید.`);
        return loadAudit();
      } catch (e) { return toast(e.message); }
    }
    if (act === 'deadline-add') {
      const title = $('dl-title').value.trim();
      const due = $('dl-date').value;
      if (!title || !due) return toast('عنوان و تاریخ مهلت لازم است.');
      const r = await api(`/api/cases/${currentCaseId}/deadlines`, {
        method: 'POST',
        body: JSON.stringify({ title, due_date: due,
                               assignee: $('dl-asg').value.trim() || null }) });
      window.PreventionView.render($('prevention-root'), r.dashboard, { onAction });
      return loadAudit();
    }
    if (act === 'deadline-edit') {
      const title = prompt('عنوان جدید مهلت:');
      if (title === null) return;
      const due = prompt('تاریخ جدید (میلادی، مثل 2027-03-06) — خالی یعنی بدون تغییر:');
      const r = await api(`/api/deadlines/${id}`, {
        method: 'PUT',
        body: JSON.stringify({ title: title || null, due_date: due || null }) });
      window.PreventionView.render($('prevention-root'), r.dashboard, { onAction });
      return loadAudit();
    }
    if (act === 'deadline-delete') {
      if (!confirm('این مهلت حذف شود؟')) return;
      const r = await api(`/api/deadlines/${id}`, { method: 'DELETE' });
      window.PreventionView.render($('prevention-root'), r.dashboard, { onAction });
      return loadAudit();
    }
    const paths = {
      confirm: () => api(`/api/deadlines/${id}/confirm`, {
        method: 'POST', body: JSON.stringify({ assignee: assignee || null }) }),
      reject: () => api(`/api/deadlines/${id}/reject`, { method: 'POST' }),
      'task-done': () => api(`/api/tasks/${id}/done`, { method: 'POST' }),
      'recv-paid': () => api(`/api/receivables/${id}/paid`, { method: 'POST' }),
      're-extract': () => api(`/api/cases/${currentCaseId}/prevention/extract`, { method: 'POST' }),
    };
    try {
      const r = await paths[act]();
      if (act === 'confirm') toast(assignee ? 'مهلت تأیید و وظیفه برای مسئول ساخته شد.' : 'مهلت تأیید شد.');
      if (r && r.dashboard) {
        window.PreventionView.render($('prevention-root'), r.dashboard, { onAction });
        refreshPreventionBadge();
      } else await showPrevention();
    } catch (e) { toast(e.message); }
  }

  function switchView(view) {
    currentView = view;
    document.body.dataset.view = view;
    ['home', 'cases', 'chat', 'freechat', 'prevention', 'finance'].forEach((v) => {
      const el = $(`view-${v}`);
      if (el) el.classList.toggle('hidden', v !== view);
      const nav = $(`nav-${v}`);
      if (nav) nav.classList.toggle('active', v === view);
    });
    const vCal = $('view-calendar');
    if (vCal && view !== 'calendar') vCal.classList.add('hidden');
    const vTools = $('view-tools');
    if (vTools && view !== 'tools') vTools.classList.add('hidden');
    const vSettings = $('view-settings');
    if (vSettings && view !== 'settings') vSettings.classList.add('hidden');
    if (view === 'prevention') showPrevention();
  }

  // ------------------------------------------------------------- free chat
  const fcHistory = [];
  let fcOnline = false;
  function fcAdd(role, text, mode) {
    const box = $('freechat-messages');
    if (!box) return null;
    const div = document.createElement('div');
    div.className = `msg ${role === 'user' ? 'user' : 'bot'}`;
    const span = document.createElement('span');
    span.textContent = text;
    div.appendChild(span);
    const out = { div, span };
    out.setMode = (m) => {
      const wrap = document.createElement('div');
      wrap.className = 'sources';
      const chip = document.createElement('span');
      chip.className = 'chip mode';
      chip.textContent = m === 'online' ? '☁️ پاسخ آنلاین' : '🤖 مدل آفلاین';
      wrap.appendChild(chip);
      div.appendChild(wrap);
    };
    if (mode) out.setMode(mode);
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
    return out;
  }
  async function sendFreeChat(ev) {
    ev.preventDefault();
    const input = $('freechat-input');
    const q = input.value.trim();
    if (!q) return;
    input.value = '';
    fcAdd('user', q);
    const pending = fcAdd('bot', 'در حال فکر کردن…');
    try {
      const r = await api('/api/freechat', {
        method: 'POST',
        body: JSON.stringify({ message: q, history: fcHistory.slice(-12), online: fcOnline }),
      });
      fcHistory.push({ role: 'user', content: q }, { role: 'assistant', content: r.reply });
      if (pending) { pending.span.textContent = r.reply; pending.setMode(r.mode); }
    } catch (e) {
      if (pending) pending.span.textContent = `نشد: ${e.message} — دکمه «🔧 درست کردن خودکار موتور» در بالای همین صفحه را بزنید.`;
    }
  }

  // --------------------------------------------------------------- license
  async function checkLicense() {
    try {
      const s = await api('/api/license/status');
      window._licenseState = s;
      $('machine-code').textContent = s.machine_code;
      initOnlineActivation();
      const badge = $('license-trial-note');
      if (badge) badge.remove();
      if (s.state === 'trial') {
        const el = document.createElement('span');
        el.id = 'license-trial-note';
        el.textContent = `دوره آزمایشی: ${fa(s.trial_days_left)} روز مانده`;
        $('statusbar').appendChild(el);
      }
      if (!s.active) {
        $('license-message').textContent =
          'دوره آزمایشی ۷ روزه تمام شده است. برای ادامه استفاده، کد فعال‌سازی را وارد کنید — کد این رایانه را برای فروشنده بفرستید تا کد مخصوص همین رایانه را دریافت کنید.';
        $('license-overlay').classList.remove('hidden');
        return false;
      }
      $('license-overlay').classList.add('hidden');
      return true;
    } catch (e) { return true; } // never brick the app on a status hiccup
  }

  let onlinePollTimer = null;
  async function initOnlineActivation() {
    const box = $('online-act');
    if (!box) return;
    try {
      const info = await api('/api/activation/online-info');
      if (!info.available) { box.classList.add('hidden'); return; }
      box.classList.remove('hidden');
      if (info.office_name) $('lic-name').value = info.office_name;
      if (info.office_phone) $('lic-phone').value = info.office_phone;
      if (info.requested) {
        $('lic-online-state').textContent =
          'درخواست شما برای فروشنده فرستاده شده؛ منتظر تأیید هستیم…';
        pollOnlineActivation();
        startOnlinePolling();
      }
    } catch (e) { /* best-effort */ }
  }

  async function pollOnlineActivation() {
    try {
      const r = await api('/api/activation/online-status');
      if (r.status === 'approved') {
        stopOnlinePolling();
        window._licenseState = r.license;
        $('license-overlay').classList.add('hidden');
        toast('برنامه فعال شد. ممنون از خرید شما!');
      } else if (r.status === 'denied') {
        stopOnlinePolling();
        $('lic-online-state').textContent =
          'درخواست رد شد؛ با فروشنده تماس بگیرید یا کد دستی وارد کنید.';
      } else if (r.status === 'pending' || r.status === 'unknown') {
        $('lic-online-state').textContent =
          'درخواست فرستاده شده؛ منتظر تأیید فروشنده هستیم…';
      }
    } catch (e) { /* keep polling quietly */ }
  }

  function startOnlinePolling() {
    stopOnlinePolling();
    onlinePollTimer = setInterval(pollOnlineActivation, 8000);
  }
  function stopOnlinePolling() {
    if (onlinePollTimer) { clearInterval(onlinePollTimer); onlinePollTimer = null; }
  }

  async function requestOnlineActivation() {
    const name = $('lic-name').value.trim();
    if (!name) return toast('نام شما یا نام دفتر را بنویسید.');
    try {
      await api('/api/activation/request-online', {
        method: 'POST',
        body: JSON.stringify({ name, phone: $('lic-phone').value.trim() }) });
      $('lic-online-state').textContent =
        'درخواست فرستاده شد ✅ منتظر تأیید فروشنده هستیم…';
      startOnlinePolling();
    } catch (e) { toast(e.message); }
  }

  async function activateLicense() {
    const key = $('license-key').value.trim();
    if (!key) return toast('کد فعال‌سازی را وارد کنید.');
    try {
      const s = await api('/api/license/activate', {
        method: 'POST', body: JSON.stringify({ key }) });
      window._licenseState = s;
      $('license-overlay').classList.add('hidden');
      toast('برنامه فعال شد. ممنون از خرید شما!');
    } catch (e) { toast(e.message); }
  }

  async function fixAi() {
    toast('دارم موتور را بررسی و روشن می‌کنم…');
    try {
      const r = await api('/api/system/fix-ai', { method: 'POST' });
      toast(r.message);
      refreshHealth();
    } catch (e) { toast('نشد؛ برنامه را ببندید و دوباره باز کنید.'); }
  }

  // -------------------------------------------------------------------- boot
  document.addEventListener('DOMContentLoaded', async () => {
    $('btn-activate').onclick = activateLicense;
    const oaBtn = $('btn-online-activate');
    if (oaBtn) oaBtn.onclick = requestOnlineActivation;
    const fixBtn = $('btn-fix-ai');
    if (fixBtn) fixBtn.onclick = fixAi;
    $('btn-copy-machine').onclick = async () => {
      try { await navigator.clipboard.writeText($('machine-code').textContent); toast('کد رایانه کپی شد.'); } catch (e) {}
    };
    bindWindowControls();
    bindUpload();
    $('btn-new-case').onclick = createCase;
    const saveClientBtn = $('btn-save-client');
    if (saveClientBtn) saveClientBtn.onclick = saveClientInfo;
    $('btn-create-sample').onclick = createSample;
    $('toolbar-case').onchange = (e) =>
      selectCase(e.target.value ? Number(e.target.value) : null);
    $('global-search').oninput = (e) => {
      const q = e.target.value.trim().toLowerCase();
      document.querySelectorAll('#cases-list li, #documents-list li').forEach((li) => {
        li.style.display = !q || li.textContent.toLowerCase().includes(q) ? '' : 'none';
      });
    };
    $('chat-form').addEventListener('submit', sendChat);
    document.querySelectorAll('.chip-q[data-q]').forEach((chip) => {
      chip.addEventListener('click', () => {
        $('chat-input').value = chip.dataset.q;
        $('chat-form').requestSubmit();
      });
    });
    const heroSample = $('hero-sample');
    if (heroSample) heroSample.addEventListener('click', createSample);
    const navHomeBtn = $('nav-home');
    if (navHomeBtn) navHomeBtn.onclick = () => switchView('home');
    const navCasesBtn = $('nav-cases');
    if (navCasesBtn) navCasesBtn.onclick = () => switchView('cases');
    const navFcBtn = $('nav-freechat');
    if (navFcBtn) navFcBtn.onclick = () => switchView('freechat');
    const homeSample = $('home-sample');
    if (homeSample) homeSample.addEventListener('click', createSample);
    const chatSelEl = $('chat-case-select');
    if (chatSelEl) chatSelEl.addEventListener('change', () => selectCase(chatSelEl.value || null));
    const gotoChat = $('btn-goto-chat');
    if (gotoChat) gotoChat.addEventListener('click', () => $('nav-chat').click());
    const fcForm = $('freechat-form');
    if (fcForm) fcForm.addEventListener('submit', sendFreeChat);
    const fcLocal = $('fc-mode-local');
    const fcOnlineBtn = $('fc-mode-online');
    const setFcMode = (online) => {
      fcOnline = online;
      if (fcLocal) fcLocal.classList.toggle('active', !online);
      if (fcOnlineBtn) fcOnlineBtn.classList.toggle('active', online);
    };
    if (fcLocal) fcLocal.onclick = () => setFcMode(false);
    if (fcOnlineBtn) fcOnlineBtn.onclick = () => setFcMode(true);
    const fcClear = $('freechat-clear');
    if (fcClear) fcClear.onclick = () => {
      fcHistory.length = 0;
      $('freechat-messages').innerHTML = '';
      fcAdd('bot', 'گفت‌وگوی تازه شروع شد. هرچه می‌خواهید بپرسید.');
    };
    if ($('freechat-messages') && !$('freechat-messages').children.length) {
      fcAdd('bot', 'سلام! من چت آزاد سندیارم. هر سؤالی دارید بپرسید؛ برای پرسش درباره اسناد، از «گفت‌وگو با اسناد» استفاده کنید.');
    }
    document.querySelectorAll('[data-goto]').forEach((el) => {
      el.addEventListener('click', () => {
        const nav = document.getElementById('nav-' + el.dataset.goto);
        if (nav) nav.click();
      });
    });
    $('nav-chat').onclick = () => switchView('chat');
    $('nav-prevention').onclick = () => switchView('prevention');
    if (window.assistantAPI && window.assistantAPI.onBackendStatus) {
      window.assistantAPI.onBackendStatus(() => refreshHealth());
    }
    await initSession();
    await refreshHealth();
    loadMe();
    loadTeam();
    await loadCases();
    addMessage('bot', 'سلام! من دستیار آفلاین اسناد دفتر شما هستم. یک پرونده بسازید یا «ایجاد پرونده نمونه» را بزنید، اسناد را بارگذاری کنید و پرسش خود را بپرسید. پاسخ‌ها فقط از اسناد خودتان و همراه با نام فایل و شماره صفحه داده می‌شوند.');
    setInterval(refreshHealth, 30000);
  });
})();
