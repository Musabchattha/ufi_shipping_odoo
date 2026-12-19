// ---------- UI helpers: dialog, busy overlay, top progress bar, toasts ----------
const UI = (() => {
  const el = (h) => { const d = document.createElement('div'); d.innerHTML = h.trim(); return d.firstChild; };
  const esc = (s) => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const top = el('<div class="topbar"><i></i></div>'); document.body.appendChild(top);
  let topT;
  const topStart = () => { clearInterval(topT); let w = 8; top.classList.add('on'); top.firstChild.style.width = w + '%';
    topT = setInterval(() => { w += (92 - w) * 0.06; top.firstChild.style.width = w + '%'; }, 200); };
  const topDone = () => { clearInterval(topT); top.firstChild.style.width = '100%'; setTimeout(() => top.classList.remove('on'), 300); };

  function dialog({ title = 'Please confirm', text = '', ok = 'OK', cancel = 'Cancel', danger = false }) {
    return new Promise(res => {
      const m = el(`<div class="modal-back"><div class="modal" role="dialog" aria-modal="true">
        <div class="modal-icon ${danger ? 'danger' : ''}">${danger ? '!' : '?'}</div>
        <h3>${esc(title)}</h3><p>${esc(text)}</p>
        <div class="modal-btns">${cancel ? `<button type="button" class="btn ghost" data-r="0">${esc(cancel)}</button>` : ''}
        <button type="button" class="btn ${danger ? 'danger' : 'primary'}" data-r="1">${esc(ok)}</button></div></div></div>`);
      document.body.appendChild(m); requestAnimationFrame(() => m.classList.add('on'));
      const close = (v) => { m.classList.remove('on'); setTimeout(() => m.remove(), 180); document.removeEventListener('keydown', key); res(v); };
      const key = (e) => { if (e.key === 'Escape') close(false); if (e.key === 'Enter') close(true); };
      document.addEventListener('keydown', key);
      m.addEventListener('click', e => { if (e.target === m) close(false); const r = e.target.dataset.r; if (r) close(r === '1'); });
      m.querySelector('[data-r="1"]').focus();
    });
  }

  let busyEl;
  function busy(text, pct) {
    if (!busyEl) { busyEl = el(`<div class="busy"><div class="busy-box"><div class="spinner"></div><b></b>
      <div class="progress"><i></i></div><small class="muted">Please keep this page open.</small></div></div>`); document.body.appendChild(busyEl); }
    busyEl.querySelector('b').textContent = text;
    const bar = busyEl.querySelector('.progress');
    bar.classList.toggle('indet', pct == null);
    if (pct != null) bar.firstChild.style.width = Math.max(2, Math.min(100, pct)) + '%';
    requestAnimationFrame(() => busyEl.classList.add('on'));
  }
  const unbusy = () => busyEl && busyEl.classList.remove('on');

  function toast(text, kind = 'ok') {
    let box = document.querySelector('.toasts'); if (!box) { box = el('<div class="toasts"></div>'); document.body.appendChild(box); }
    const t = el(`<div class="toast ${kind}"><span>${esc(text)}</span><button type="button" aria-label="Close">×</button></div>`);
    box.appendChild(t); requestAnimationFrame(() => t.classList.add('on'));
    const gone = () => { t.classList.remove('on'); setTimeout(() => t.remove(), 250); };
    t.querySelector('button').onclick = gone; if (kind === 'ok') setTimeout(gone, 6000);
  }
  return { dialog, busy, unbusy, topStart, topDone, toast };
})();
window.UI = UI;
window.addEventListener('pageshow', () => { UI.unbusy(); UI.topDone(); });

const BUSY = { save: 'Saving and checking…', draft: 'Creating drafts in Odoo…', update_draft: 'Updating the Odoo draft…', post: 'Posting in Odoo…',
  recheck: 'Checking again…', test: 'Testing the Odoo and OpenAI connections…', cutoff: 'Comparing every line with Odoo…', import: 'Sending lines to Odoo…',
  retry: 'Starting again…', skip: 'Saving…', unskip: 'Saving…', delete: 'Deleting…', reread: 'Reading the file again…' };

// Confirm with a styled dialog, then show the busy overlay while the server works.
document.addEventListener('click', async (e) => {
  const b = e.target.closest('button, input[type=submit]');
  if (!b || !b.form || b.type === 'button' || b.dataset.ok_) return;
  const f = b.form;
  const c = b.dataset.confirm ? b : (f.dataset.confirm ? f : null);
  if ((f.method || 'get').toLowerCase() !== 'post' || f.classList.contains('upload')) return;
  if (!f.checkValidity()) return;
  e.preventDefault();
  const need = (c && c.dataset.need) || b.dataset.need;
  if (need && !f.querySelector(need + ':checked')) { UI.toast('Tick at least one line first.', 'warn'); return; }
  if (c && !(await UI.dialog({ title: c.dataset.title, text: c.dataset.confirm, ok: c.dataset.ok || 'OK', danger: 'danger' in c.dataset }))) return;
  const text = (c && c.dataset.busy) || b.dataset.busy || BUSY[b.value] || 'Working…';
  UI.busy(text); UI.topStart();
  b.dataset.ok_ = '1'; f.requestSubmit(b); delete b.dataset.ok_;
});

// Uploads: real progress bar while the files go to the server.
document.querySelectorAll('form.upload').forEach(f => f.addEventListener('submit', (e) => {
  e.preventDefault();
  const inp = f.querySelector('input[type=file]');
  if (!inp.files.length) { UI.toast('Choose at least one file first.', 'warn'); return; }
  const mb = Array.from(inp.files).reduce((a, x) => a + x.size, 0) / 1048576;
  const x = new XMLHttpRequest();
  x.open('POST', f.action); x.setRequestHeader('X-Upload', '1');
  x.upload.onprogress = (ev) => { if (ev.lengthComputable) UI.busy(`Uploading ${inp.files.length} file(s), ${mb.toFixed(1)} MB…`, ev.loaded / ev.total * 100); };
  x.upload.onload = () => UI.busy('Saving the files…');
  x.onload = () => { sessionStorage.setItem('readTotal', '0'); let to = '/'; try { to = JSON.parse(x.responseText).redirect || '/'; } catch (_) { to = x.responseURL || '/'; } location.href = to; };
  x.onerror = () => { UI.unbusy(); UI.dialog({ title: 'Upload failed', text: 'The files did not reach the server. Check the connection and try again.', ok: 'OK', cancel: '' }); };
  UI.busy(`Uploading ${inp.files.length} file(s)…`, 0);
  x.send(new FormData(f));
}));

// Top bar for page changes (links and filter forms).
document.addEventListener('click', (e) => {
  const a = e.target.closest('a[href]');
  if (a && !a.target && !e.ctrlKey && !e.metaKey && a.origin === location.origin && !a.getAttribute('href').startsWith('#') && !a.href.includes('/raw') && !a.href.includes('/excel')) UI.topStart();
});
document.querySelectorAll('form[method=get]').forEach(f => f.addEventListener('submit', () => UI.topStart()));

// Flash messages become toasts that can be closed.
document.querySelectorAll('.flash[data-toast]').forEach(fl => { UI.toast(fl.textContent.trim(), fl.dataset.toast); fl.remove(); });

// AI reading progress (files read out of files uploaded in this batch).
const readBox = document.getElementById('readprog');
if (readBox) {
  const upd = (n) => {
    let tot = +(sessionStorage.getItem('readTotal') || 0); if (n > tot) { tot = n; sessionStorage.setItem('readTotal', tot); }
    const done = tot - n;
    readBox.querySelector('b').textContent = n ? `AI is reading: ${done} of ${tot} file(s) done` : 'All files read';
    readBox.querySelector('.progress i').style.width = (tot ? Math.max(6, done / tot * 100) : 100) + '%';
  };
  upd(+readBox.dataset.n);
  const poll = () => fetch('/status.json').then(r => r.json()).then(s => { upd(s.reading); if (s.reading === 0) { sessionStorage.setItem('readTotal', '0'); if (!document.getElementById('docform') && !document.querySelector('form.dirty')) setTimeout(() => location.reload(), 600); } else setTimeout(poll, 3000); }).catch(() => setTimeout(poll, 6000));
  setTimeout(poll, 3000);
}

// file pickers show the chosen names
document.querySelectorAll('.dropzone input').forEach(inp => inp.addEventListener('change', () => {
  const z = inp.closest('.dropzone'); const n = inp.files.length;
  z.classList.toggle('has', n > 0);
  z.querySelector('span').textContent = n ? Array.from(inp.files).map(f => f.name).join(', ') : 'Drop files here or click to choose';
}));

// live totals on the document screen (same rounding as Odoo for yen)
const form = document.getElementById('docform');
if (form) {
  const yen = v => '¥' + Math.round(v).toLocaleString('en-US');
  const r0 = v => Math.sign(v) * Math.round(Math.abs(v) + 1e-9);
  const num = s => parseFloat(String(s).replace(/[¥,\s]/g, '')) || 0;
  const taxes = Object.fromEntries((window.TAXES || []).map(t => [String(t.id), t]));
  const calc = () => {
    let sub = 0, tax = 0;
    form.querySelectorAll('tr.line').forEach(tr => {
      if (tr.closest('template')) return;
      const s = r0(num(tr.querySelector('.q').value) * num(tr.querySelector('.p').value));
      const t = taxes[tr.querySelector('.tx').value];
      const tx = t && t.amount_type === 'percent' ? r0(s * t.amount / 100) : 0;
      tr.querySelector('.amt').textContent = yen(s);
      sub += s; tax += tx;
    });
    document.getElementById('t_sub').textContent = yen(sub);
    document.getElementById('t_tax').textContent = yen(tax);
    document.getElementById('t_total').textContent = yen(sub + tax);
    const p = document.getElementById('printed_total').value, d = document.getElementById('t_diff');
    if (p === '') { d.textContent = ''; return; }
    const diff = sub + tax - num(p);
    d.className = 'diff ' + (Math.abs(diff) < 0.5 ? 'good' : 'bad');
    d.textContent = Math.abs(diff) < 0.5 ? '✓ Lines match the printed total' : '✗ Off by ' + yen(diff);
  };
  form.addEventListener('input', calc); form.addEventListener('change', calc);
  form.addEventListener('click', e => {
    if (e.target.classList.contains('x')) { e.target.closest('tr').remove(); calc(); }
  });
  const add = document.getElementById('addline');
  if (add) add.addEventListener('click', () => {
    const tpl = document.getElementById('rowtpl');
    tpl.parentNode.insertBefore(tpl.content.cloneNode(true), tpl);
    calc();
  });
  calc();
}

// statement line filters
document.querySelectorAll('.fbtn').forEach(b => b.addEventListener('click', () => {
  document.querySelectorAll('.fbtn').forEach(x => x.classList.remove('on')); b.classList.add('on');
  const f = b.dataset.f;
  document.querySelectorAll('table.stlines tr[data-s]').forEach(tr => {
    const s = tr.dataset.s;
    const show = f === 'all' || (f === 'attn' && (s === 'check' || s === 'nodate')) || (f === 'odoo' && (s === 'odoo' || s === 'covered')) || (f === 'send' && tr.dataset.send === '1');
    tr.style.display = show ? '' : 'none';
  });
}));

// ---------- Reconcile page: 🔍 Find what a bank/cash line pays, pick one or several ----------
(() => {
  const yen = (x) => '¥' + Math.round(x).toLocaleString('en-US');
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const form = () => document.querySelector('table.match')?.closest('form');
  const field = (name) => form()?.querySelector(`[name="${name}"]`);
  const setField = (name, val) => {
    let f = field(name);
    if (!f) { f = document.createElement('input'); f.type = 'hidden'; f.name = name; form().appendChild(f); }
    f.value = val;
  };
  function apply(lineId, amount, picked) {
    const kinds = new Set(picked.map(p => p.kind));
    const box = document.getElementById('picked_' + lineId);
    ['rcpt_', 'rest_', 'rest_acc_', 'parts_', 'pid_', 'pname_'].forEach(k => field(k + lineId)?.remove());
    const x = field('xfer_' + lineId); if (x) x.value = '';
    const acc = field('acc_' + lineId); if (acc && picked.length) acc.value = '';
    if (!picked.length) { box.innerHTML = ''; return; }
    // any mix: Odoo bills/invoices (a payment is made), payments already in Odoo (matched) and uploaded documents (posted + paid)
    setField('kind_' + lineId, 'mix');
    setField('docs_' + lineId, picked.filter(p => p.kind === 'doc').map(p => p.id).join(','));
    setField('items_' + lineId, picked.filter(p => p.kind !== 'doc').map(p => p.id).join(','));
    const total = picked.reduce((a, p) => a + p.amount, 0), diff = total - amount;
    box.innerHTML = `<b>Picked:</b> ${picked.map(p => esc(p.label)).join(', ')} · total ${yen(total)}` +
      (Math.abs(diff) >= 0.5 ? ` · <span class="bad">difference ${yen(diff)}</span> <small class="muted">(a small one goes to bank fees; a big one is refused)</small>` : ' · <span class="good">exact</span>');
    const tr = box.closest('tr'); const pick = tr.querySelector('input[name=pick]');
    if (pick) pick.checked = true;
    else { const c = document.createElement('input'); c.type = 'checkbox'; c.name = 'pick'; c.value = lineId; c.checked = true; tr.cells[0].prepend(c); }
  }
  document.addEventListener('click', async (e) => {
    const b = e.target.closest('.findbtn'); if (!b) return;
    const tr = b.closest('tr'), lineId = b.dataset.line, amount = parseFloat(b.dataset.amount);
    let panel = tr.nextElementSibling;
    if (panel && panel.classList.contains('findrow')) { panel.remove(); return; }
    panel = document.createElement('tr'); panel.className = 'findrow';
    panel.innerHTML = `<td></td><td colspan="${tr.cells.length - 1}"><div class="card findcard">
      <div class="row tight"><input class="grow findq" placeholder="Amount, contact, bill number or shop name (empty = same amount)">
      <button type="button" class="btn small findgo">Search</button><button type="button" class="btn small ghost findclear">Clear picks</button></div>
      <div class="findres muted small">Searching…</div></div></td>`;
    tr.after(panel);
    const picked = [];
    const run = async () => {
      const res = panel.querySelector('.findres'); res.textContent = 'Searching…';
      try {
        const r = await fetch(`/match/find?line_id=${lineId}&q=${encodeURIComponent(panel.querySelector('.findq').value)}`);
        const data = await r.json();
        if (data.error) { res.textContent = data.error; return; }
        if (!data.candidates.length) { res.textContent = 'Nothing found. Try a name, a number or another amount.'; return; }
        res.innerHTML = `<table class="list compact"><tr><th></th><th>What</th><th>Who</th><th>Date</th><th class="num">Open</th><th></th></tr>` +
          data.candidates.map((c, i) => `<tr><td><input type="checkbox" data-i="${i}" ${c.blocked ? 'disabled title="Check this document first"' : ''}
            ${picked.some(p => p.kind === c.kind && p.id === c.id) ? 'checked' : ''}></td><td>${esc(c.label)}</td><td>${esc(c.who)}</td>
            <td class="nowrap">${esc(c.date)}</td><td class="num">${yen(c.amount)}</td><td>${c.cont ? '<span class="tag blue">same container</span> ' : ''}<small class="muted">${esc(c.note)}</small>
            ${c.can_ack ? ` <button type="button" class="btn small ackbtn" data-doc="${c.id}" title="Same as ticking “I have checked the warnings” on its page">✓ Warnings checked</button>` : ''}
            ${c.kind === 'doc' && c.blocked ? ` <a class="small" target="_blank" href="/documents/${c.id}">open</a>` : ''}</td></tr>`).join('') + '</table>' +
          (data.container ? `<p class="small muted">Container ${esc(data.container)} on this line: its tickets come first; tickets of other containers are left out.</p>` : '');
        res.querySelectorAll('.ackbtn').forEach(btn => btn.onclick = async () => {
          btn.disabled = true;
          const fd = new FormData(); fd.append('doc', btn.dataset.doc);
          const r2 = await (await fetch('/match/ack', { method: 'POST', body: fd })).json();
          if (!r2.ok) UI.toast(r2.error || 'Still needs a look on its page.', 'warn');
          run();
        });
        res.querySelectorAll('input[type=checkbox]').forEach(cb => cb.onchange = () => {
          const c = data.candidates[+cb.dataset.i];
          const j = picked.findIndex(p => p.kind === c.kind && p.id === c.id);
          if (cb.checked) {
            picked.push(c);
          } else if (j >= 0) picked.splice(j, 1);
          apply(lineId, amount, picked);
        });
      } catch (err) { res.textContent = 'Could not search: ' + err; }
    };
    panel.querySelector('.findgo').onclick = run;
    panel.querySelector('.findq').addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); run(); } });
    panel.querySelector('.findclear').onclick = () => { picked.length = 0; apply(lineId, amount, picked); run(); };
    run();
  });
})();

// Reconcile page: confirm a held-back upload's warnings right on its suggestion, then reload
document.addEventListener('click', async (e) => {
  const b = e.target.closest('.ackbtn2'); if (!b) return;
  b.disabled = true;
  const fd = new FormData(); fd.append('doc', b.dataset.doc);
  const r = await (await fetch('/match/ack', { method: 'POST', body: fd })).json();
  if (!r.ok) { UI.toast(r.error || 'Still needs a look on its page.', 'warn'); b.disabled = false; return; }
  location.reload();
});
