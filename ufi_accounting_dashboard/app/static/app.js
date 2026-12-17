// file pickers show the chosen names
document.querySelectorAll('.dropzone input').forEach(inp => inp.addEventListener('change', () => {
  const z = inp.closest('.dropzone'); const n = inp.files.length;
  z.classList.toggle('has', n > 0);
  z.querySelector('span').textContent = n ? Array.from(inp.files).map(f => f.name).join(', ') : 'Drop files here or click to choose';
}));

// refresh while the AI is reading
if (document.getElementById('reading') && !document.getElementById('docform')) {
  const poll = () => fetch('/status.json').then(r => r.json()).then(s => { if (s.reading === 0) location.reload(); else setTimeout(poll, 4000); });
  setTimeout(poll, 4000);
}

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
