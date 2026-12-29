// Prevention view logic (window.PreventionView). UI only: all rules and
// scoring live in the backend prevention engine; this renders its payload.
(function () {
  const faNum = (n) => String(n ?? '').replace(/\d/g, (d) => '۰۱۲۳۴۵۶۷۸۹'[d]);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
      (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));

  function urgClass(u) {
    return u === 'overdue' ? 'urg-overdue'
      : (u === 'today' || u === 'week') ? 'urg-week'
      : u === 'candidate' ? 'urg-candidate' : '';
  }

  function assigneeField(id) {
    const team = window._teamList || [];
    if (!team.length) {
      return `<input class="assignee-input" id="asg-${id}" placeholder="مسئول (اختیاری)">`;
    }
    return `<select class="assignee-input" id="asg-${id}">`
      + '<option value="">مسئول (اختیاری)</option>'
      + team.map((u) => `<option value="${esc(u.name)}">${esc(u.name)}</option>`).join('')
      + '</select>';
  }

  function namedAssigneeField(id) {
    const team = window._teamList || [];
    if (!team.length) return `<input id="${id}" placeholder="مسئول">`;
    return `<select id="${id}"><option value="">مسئول</option>`
      + team.map((u) => `<option value="${esc(u.name)}">${esc(u.name)}</option>`).join('')
      + '</select>';
  }

  function render(root, dash, handlers) {
    const c = dash.counters;
    const alertsHtml = dash.alerts.map((a) =>
      `<div class="alert ${a.severity}">${esc(a.text)}</div>`).join('') ||
      '<p class="muted">هشداری وجود ندارد.</p>';

    const deadlineRows = dash.deadlines.map((d) => {
      const manage = `<button data-act="deadline-edit" data-id="${d.id}">ویرایش</button>
           <button data-act="deadline-delete" data-id="${d.id}">حذف</button>`;
      const actions = (d.status === 'candidate'
        ? `${assigneeField(d.id)}
           <button class="confirm" data-act="confirm" data-id="${d.id}">تأیید</button>
           <button data-act="reject" data-id="${d.id}">رد</button>`
        : d.status) + ' ' + manage;
      return `<tr><td>${esc(d.title)}</td><td>${d.due_jalali}</td>
        <td class="${urgClass(d.urgency)}">${d.urgency_fa}${d.days_left !== null && d.days_left !== undefined ? ` (${faNum(d.days_left)} روز)` : ''}</td>
        <td>${esc(d.source_filename || '')}</td><td>${actions}</td></tr>`;
    }).join('');

    const taskRows = dash.tasks.map((t) =>
      `<tr><td>${esc(t.title)}</td><td>${esc(t.assignee || '—')}</td><td>${t.due_date || '—'}</td>
       <td class="${urgClass(t.urgency)}">${t.status}</td>
       <td>${t.status !== 'done' ? `<button data-act="task-done" data-id="${t.id}">انجام شد</button>` : '✔'}</td></tr>`
    ).join('') || '<tr><td colspan="5" class="muted">وظیفه‌ای ثبت نشده است.</td></tr>';

    const recvRows = dash.receivables.map((r) =>
      `<tr><td>${esc(r.amount_text)}</td><td>${r.due_date || '—'}</td>
       <td class="${urgClass(r.urgency)}">${r.status === 'paid' ? 'پرداخت‌شده' : 'پرداخت‌نشده'}</td>
       <td>${r.status !== 'paid' ? `<button data-act="recv-paid" data-id="${r.id}">ثبت پرداخت</button>` : '✔'}</td></tr>`
    ).join('') || '<tr><td colspan="4" class="muted">مبلغی یافت نشد.</td></tr>';

    const checklistHtml = dash.checklist.map((c2) =>
      `<div>${c2.ok ? '<span class="check-ok">✔</span>' : '<span class="check-missing">✘ ناقص:</span>'} ${esc(c2.label)}</div>`
    ).join('');

    const inconsistenciesHtml = dash.inconsistencies.map((i) =>
      `<div class="alert warning"><b>${esc(i.field)}:</b> ` +
      i.values.map((v) => `${esc(v.value)} (در: ${esc(v.documents.join('، '))})`).join(' در برابر ') +
      `<br><small>${esc(i.note)}</small></div>`).join('') ||
      '<p class="muted">ناسازگاری‌ای بین اسناد یافت نشد.</p>';

    root.innerHTML = `
      <div class="pv-grid">
        <div class="pv-stat health">امتیاز سلامت<br><span class="score">${faNum(dash.health.score)}</span><br>${dash.health.label}</div>
        <div class="pv-stat"><b>${faNum(c.candidate_deadlines)}</b>مهلت نامزدِ در انتظار تأیید</div>
        <div class="pv-stat danger"><b>${faNum(c.overdue_deadlines)}</b>مهلت گذشته</div>
        <div class="pv-stat warn"><b>${faNum(c.week_deadlines)}</b>مهلت این هفته</div>
        <div class="pv-stat danger"><b>${faNum(c.overdue_tasks)}</b>وظیفه عقب‌افتاده</div>
        <div class="pv-stat warn"><b>${faNum(c.missing_checklist)}</b>مورد ناقص چک‌لیست</div>
        <div class="pv-stat danger"><b>${faNum(c.overdue_receivables)}</b>دریافتنی عقب‌افتاده</div>
      </div>
      <p class="muted">امروز: ${dash.today.jalali} (${dash.today.gregorian}) — مهلت‌های «نامزد» تا تأیید شما هیچ اثری ندارند.</p>
      <div class="pv-card"><h3>🔔 هشدارها</h3>${alertsHtml}
        <button data-act="re-extract">استخراج دوباره از اسناد</button></div>
      <div class="pv-card"><h3>⚖️ مهلت قانونی از تاریخ ابلاغ</h3>
        <p class="muted">نوع مهلت و تاریخ ابلاغ را بزنید؛ برنامه فقط تاریخ سررسید را حساب می‌کند و به‌صورت «نامزد» ثبت می‌کند تا خودتان تأیید کنید. قانون‌ها ممکن است عوض شده باشند — پیش از اقدام حتماً با متن فعلی قانون بررسی کنید.</p>
        <div class="tool-row"><select id="lg-kind">${(window._legalKinds || []).map((k) => `<option value="${k.key}">${esc(k.title)} — ${esc(k.span_fa)}</option>`).join('')}</select><input id="lg-date" type="date"><button class="confirm" data-act="legal-add">＋ محاسبه و ثبت مهلت</button></div></div>
      <div class="pv-card"><h3>مهلت‌ها</h3><table class="pv"><tr><th>عنوان</th><th>سررسید (شمسی)</th><th>وضعیت</th><th>سند منبع</th><th>اقدام</th></tr>${deadlineRows}</table>
        <div class="tool-row"><input id="dl-title" placeholder="مهلت جدید (دستی)"><input id="dl-date" type="date">${namedAssigneeField('dl-asg')}<button class="confirm" data-act="deadline-add">＋ افزودن مهلت</button></div></div>
      <div class="pv-card"><h3>وظایف</h3><table class="pv"><tr><th>عنوان</th><th>مسئول</th><th>سررسید</th><th>وضعیت</th><th>اقدام</th></tr>${taskRows}</table>
        <div class="tool-row"><input id="tk-title" placeholder="وظیفه جدید">${namedAssigneeField('tk-asg')}<input id="tk-date" type="date"><button class="confirm" data-act="task-create">＋ افزودن وظیفه</button></div></div>
      <div class="pv-card"><h3>📜 گزارش کارها (کی چه کاری کرده)</h3><div id="audit-list"><span class="muted">…</span></div></div>
      <div class="pv-card"><h3>دریافتنی‌ها</h3><table class="pv"><tr><th>مبلغ</th><th>سررسید</th><th>وضعیت</th><th>اقدام</th></tr>${recvRows}</table></div>
      <div class="pv-card"><h3>چک‌لیست کامل‌بودن اسناد</h3>${checklistHtml}</div>
      <div class="pv-card"><h3>ناسازگاری‌های احتمالی (فقط برای بررسی انسانی)</h3>${inconsistenciesHtml}</div>`;

    root.querySelectorAll('button[data-act]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = Number(btn.dataset.id);
        const assigneeEl = document.getElementById(`asg-${id}`);
        handlers.onAction(btn.dataset.act, id,
          assigneeEl ? assigneeEl.value.trim() : '');
      });
    });
  }

  window.PreventionView = { render, faNum };
})();
