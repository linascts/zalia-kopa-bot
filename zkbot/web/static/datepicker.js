/* Lithuanian date picker (bottom sheet). Replaces the phone's own picker, which follows the
   phone's language (English on many iPhones). No libraries.

   - Every <input type="date"> becomes a hidden input (same name, ISO value, so the server sees
     no difference) plus a button that shows the date in Lithuanian and opens the sheet.
   - data-range-start="<name of the other input>" on an "until" field highlights the range.
   - window.ltDatePicker.open({value, min, max, rangeStart, onPick}) for custom triggers.
*/
(function () {
  'use strict';
  const MONTHS = ['Sausis', 'Vasaris', 'Kovas', 'Balandis', 'Gegužė', 'Birželis', 'Liepa', 'Rugpjūtis',
    'Rugsėjis', 'Spalis', 'Lapkritis', 'Gruodis'];
  const MONTHS_GEN = ['Sausio', 'Vasario', 'Kovo', 'Balandžio', 'Gegužės', 'Birželio', 'Liepos', 'Rugpjūčio',
    'Rugsėjo', 'Spalio', 'Lapkričio', 'Gruodžio'];
  const WD = ['Pr', 'An', 'Tr', 'Kt', 'Pn', 'Št', 'Sk'];

  const pad = n => String(n).padStart(2, '0');
  const iso = d => d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
  const parse = s => { const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s || ''); return m ? new Date(+m[1], +m[2] - 1, +m[3]) : null; };
  const wdIdx = d => (d.getDay() + 6) % 7;  // Monday = 0
  const label = s => { const d = parse(s); return d ? MONTHS_GEN[d.getMonth()] + ' ' + d.getDate() + ' d., ' + WD[wdIdx(d)].toLowerCase() : ''; };

  const css = `
.ltdp-back{position:fixed;inset:0;z-index:90;background:rgba(20,22,12,.45);opacity:0;transition:opacity .2s}
.ltdp-back.on{opacity:1}
.ltdp:focus{outline:none}
.ltdp{position:fixed;left:0;right:0;bottom:0;z-index:91;margin:0 auto;max-width:460px;background:var(--paper,#fff);color:var(--ink,#1a1d12);
  border-radius:22px 22px 0 0;padding:14px 14px calc(14px + env(safe-area-inset-bottom));box-shadow:0 -8px 30px rgba(0,0,0,.2);
  font-family:"Atkinson Hyperlegible",system-ui,sans-serif;transform:translateY(100%);transition:transform .26s cubic-bezier(.2,.8,.2,1)}
.ltdp.on{transform:none}
@media (min-width:700px){.ltdp{bottom:auto;top:50%;border-radius:22px;transform:translateY(-40%);opacity:0;transition:opacity .2s,transform .2s}
  .ltdp.on{transform:translateY(-50%);opacity:1}}
@media (prefers-reduced-motion:reduce){.ltdp,.ltdp-back{transition:none}}
.ltdp-grab{width:40px;height:5px;border-radius:9px;background:var(--line,#dcdac6);margin:0 auto 10px}
.ltdp-head{display:flex;align-items:center;gap:8px;margin-bottom:6px}
.ltdp-title{flex:1;font-size:21px;font-weight:700;padding-left:6px}
.ltdp-nav{width:48px;height:48px;border-radius:50%;border:0;background:var(--bg,#f4f3ea);color:var(--ink,#1a1d12);font-size:22px;cursor:pointer;display:grid;place-items:center}
.ltdp-nav:disabled{opacity:.3}
.ltdp-nav svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:2.4;stroke-linecap:round;stroke-linejoin:round}
.ltdp-grid{display:grid;grid-template-columns:repeat(7,1fr);gap:2px 0;text-align:center}
.ltdp-wd{font-size:14px;font-weight:700;color:var(--soft,#5e6352);padding:6px 0}
.ltdp-wd.we{color:#a35d2a}
.ltdp-day{position:relative;height:48px;border:0;background:none;font:inherit;font-size:19px;color:inherit;cursor:pointer;padding:0}
.ltdp-day span{display:inline-grid;place-items:center;width:44px;height:44px;border-radius:50%;transition:background-color .15s}
.ltdp-day.out{visibility:hidden}
.ltdp-day:disabled{color:var(--line,#c9c7b2);cursor:default}
.ltdp-day.today span{box-shadow:inset 0 0 0 2px var(--green2,#5b6139);font-weight:700}
.ltdp-day.in::before{content:"";position:absolute;inset:3px 0;background:var(--brand,#b6b891);opacity:.45}
.ltdp-day.in.first::before{left:50%}.ltdp-day.in.last::before{right:50%}
.ltdp-day.sel span{background:var(--green2,#5b6139);color:#fff;font-weight:700}
.ltdp-day:not(:disabled):active span{transform:scale(.92)}
.ltdp.marks .ltdp-day{height:58px}
.ltdp.marks .ltdp-day span{width:42px;height:42px;border-radius:12px}
.ltdp-day.free span{background:#e3ecd3;color:#2f4a1c}
.ltdp-day.busy span{background:repeating-linear-gradient(135deg,#e4e2d6 0 5px,#d9d7c8 5px 10px);color:#8a8c7c;text-decoration:line-through;text-decoration-thickness:1px}
.ltdp-day.turn span{background:linear-gradient(135deg,#d9d7c8 50%,#e3ecd3 50%);color:#3d4224;font-weight:700}
.ltdp-day.sel span{background:var(--green2,#5b6139)!important;color:#fff;text-decoration:none}
.ltdp-day small{position:absolute;left:0;right:0;bottom:0;font-size:10.5px;line-height:1;color:#7a5a1e;font-weight:700;white-space:nowrap}
.ltdp-legend{display:flex;flex-wrap:wrap;gap:6px 14px;justify-content:center;margin-top:8px;font-size:14px;color:var(--soft,#5e6352)}
.ltdp-legend i{display:inline-block;width:14px;height:14px;border-radius:4px;vertical-align:-2px;margin-right:5px}
.ltdp-legend .lf{background:#e3ecd3}.ltdp-legend .lt{background:linear-gradient(135deg,#d9d7c8 50%,#e3ecd3 50%)}
.ltdp-legend .lb{background:repeating-linear-gradient(135deg,#e4e2d6 0 3px,#d9d7c8 3px 6px)}
.ltdp-foot{display:flex;gap:10px;margin-top:12px}
.ltdp-foot button{flex:1;min-height:52px;border-radius:14px;font:inherit;font-size:18px;font-weight:700;cursor:pointer}
.ltdp-today{border:2px solid var(--green2,#5b6139);background:var(--paper,#fff);color:var(--green2,#5b6139)}
.ltdp-cancel{border:0;background:var(--bg,#f4f3ea);color:var(--ink,#1a1d12)}
.ltdp-field{display:flex;align-items:center;justify-content:space-between;gap:8px;width:100%;min-height:52px;padding:8px 12px;border-radius:12px;
  border:2px solid var(--line,#dcdac6);background:var(--paper,#fff);color:var(--ink,#1a1d12);font:inherit;font-size:17px;font-weight:700;text-align:left;cursor:pointer}
.ltdp-field.empty{color:var(--soft,#5e6352);font-weight:400}
.ltdp-field svg{flex:none;width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:2;color:var(--soft,#5e6352)}
.ltdp-field span{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}`;
  const style = document.createElement('style');
  style.textContent = css;
  document.head.appendChild(style);

  const ARROW = d => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`;
  let sheet, back, state;

  function build() {
    back = document.createElement('div');
    back.className = 'ltdp-back';
    sheet = document.createElement('div');
    sheet.className = 'ltdp';
    sheet.setAttribute('role', 'dialog');
    sheet.setAttribute('aria-modal', 'true');
    sheet.setAttribute('aria-label', 'Pasirinkite datą');
    sheet.innerHTML = '<div class="ltdp-grab"></div><div class="ltdp-head">' +
      '<div class="ltdp-title" aria-live="polite"></div>' +
      '<button type="button" class="ltdp-nav" data-m="-1" aria-label="Ankstesnis mėnuo">' + ARROW('M15 5l-7 7 7 7') + '</button>' +
      '<button type="button" class="ltdp-nav" data-m="1" aria-label="Kitas mėnuo">' + ARROW('M9 5l7 7-7 7') + '</button></div>' +
      '<div class="ltdp-grid"></div><div class="ltdp-legend" hidden><span><i class="lf"></i>Laisva</span><span><i class="lt"></i>Keičiasi svečiai</span><span><i class="lb"></i>Gyvena svečiai</span></div><div class="ltdp-foot">' +
      '<button type="button" class="ltdp-today">Šiandien</button><button type="button" class="ltdp-cancel">Atšaukti</button></div>';
    document.body.append(back, sheet);
    back.addEventListener('click', close);
    sheet.querySelector('.ltdp-cancel').addEventListener('click', close);
    sheet.querySelector('.ltdp-today').addEventListener('click', () => pick(iso(new Date())));
    sheet.querySelectorAll('.ltdp-nav').forEach(b => b.addEventListener('click', () => {
      state.month = new Date(state.month.getFullYear(), state.month.getMonth() + +b.dataset.m, 1);
      render();
    }));
    sheet.querySelector('.ltdp-grid').addEventListener('click', e => {
      const b = e.target.closest('.ltdp-day');
      if (b && !b.disabled && b.dataset.d) pick(b.dataset.d);
    });
    let y0 = null;  // swipe down to close, left/right to change month
    sheet.addEventListener('touchstart', e => { y0 = [e.touches[0].clientX, e.touches[0].clientY]; }, { passive: true });
    sheet.addEventListener('touchend', e => {
      if (!y0) return;
      const dx = e.changedTouches[0].clientX - y0[0], dy = e.changedTouches[0].clientY - y0[1];
      y0 = null;
      if (dy > 80 && Math.abs(dx) < 60) close();
      else if (Math.abs(dx) > 60 && Math.abs(dy) < 50) sheet.querySelector(`.ltdp-nav[data-m="${dx < 0 ? 1 : -1}"]`).click();
    }, { passive: true });
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && state) close(); });
  }

  function render() {
    const m = state.month, y = m.getFullYear(), mo = m.getMonth();
    sheet.querySelector('.ltdp-title').textContent = MONTHS[mo] + ' ' + y;
    const min = parse(state.min), max = parse(state.max);
    const prevEnd = new Date(y, mo, 0), nextStart = new Date(y, mo + 1, 1);
    sheet.querySelector('[data-m="-1"]').disabled = !!(min && prevEnd < min);
    sheet.querySelector('[data-m="1"]').disabled = !!(max && nextStart > max);
    const today = iso(new Date()), lead = wdIdx(new Date(y, mo, 1)), days = new Date(y, mo + 1, 0).getDate();
    const rs = state.rangeStart, sel = state.value, marks = state.days || null;
    sheet.classList.toggle('marks', !!marks);
    sheet.querySelector('.ltdp-legend').hidden = !marks;
    const horizon = marks ? iso(new Date(Date.now() + 119 * 864e5)) : null;  // the server marks 120 days ahead
    let h = WD.map((w, i) => `<div class="ltdp-wd${i > 4 ? ' we' : ''}">${w}</div>`).join('');
    for (let i = 0; i < lead; i++) h += '<button type="button" class="ltdp-day out" tabindex="-1" aria-hidden="true"></button>';
    for (let d = 1; d <= days; d++) {
      const s = y + '-' + pad(mo + 1) + '-' + pad(d), date = new Date(y, mo, d);
      const off = (min && date < min) || (max && date > max);
      const cls = ['ltdp-day'];
      if (s === today) cls.push('today');
      if (s === sel || (rs && s === rs)) cls.push('sel');
      if (rs && sel && s >= rs && s <= sel && rs !== sel) { cls.push('in'); if (s === rs) cls.push('first'); if (s === sel) cls.push('last'); }
      let sub = '', note = '';
      if (marks && !off) {
        const mk = marks[s];
        if (mk && mk.k === 'busy') { cls.push('busy'); note = ', gyvena svečiai'; }
        else if (mk && mk.k === 'turn') { cls.push('turn'); sub = `<small>${mk.t.replace(/:00/g, '')}</small>`; note = ', keičiasi svečiai, laisva ' + mk.t; }
        else if (s <= horizon) { cls.push('free'); note = ', laisva'; }
      }
      h += `<button type="button" class="${cls.join(' ')}" data-d="${s}"${off ? ' disabled' : ''} aria-label="${label(s)}${note}"${s === sel ? ' aria-pressed="true"' : ''}><span>${d}</span>${sub}</button>`;
    }
    sheet.querySelector('.ltdp-grid').innerHTML = h;
  }

  function open(opts) {
    if (!sheet) build();
    state = Object.assign({}, opts);
    const start = parse(opts.value) || parse(opts.rangeStart) || parse(opts.min) || new Date();
    state.month = new Date(start.getFullYear(), start.getMonth(), 1);
    state.back = document.activeElement;
    render();
    back.hidden = sheet.hidden = false;
    requestAnimationFrame(() => { back.classList.add('on'); sheet.classList.add('on'); });
    sheet.tabIndex = -1;
    sheet.focus({ preventScroll: true });  // keyboard users can Tab into the days; no ring on touch
  }

  function close() {
    if (!state) return;
    const st = state;
    state = null;
    back.classList.remove('on');
    sheet.classList.remove('on');
    setTimeout(() => { if (!state) { back.hidden = sheet.hidden = true; } }, 260);
    st.back && st.back.focus && st.back.focus({ preventScroll: true });
  }

  function pick(s) {
    const d = parse(s), min = parse(state.min), max = parse(state.max);
    if (!d || (min && d < min) || (max && d > max)) return;
    const cb = state.onPick;
    state.value = s;
    render();
    close();
    cb && cb(s);
  }

  // ---- turn every <input type="date"> into a hidden input + a Lithuanian button ----
  function enhance(inp) {
    if (inp.dataset.ltdp) return;
    inp.dataset.ltdp = '1';
    const custom = inp.hasAttribute('data-ltdp-trigger');  // the page provides its own button
    inp.type = 'hidden';
    if (custom) return;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'ltdp-field';
    btn.setAttribute('aria-label', (inp.getAttribute('aria-label') || 'Data') + ': pasirinkti');
    const show = () => {
      btn.classList.toggle('empty', !inp.value);
      btn.innerHTML = '<span>' + (inp.value ? label(inp.value) : (inp.dataset.placeholder || 'Pasirinkti')) + '</span>' +
        '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3.5" y="5" width="17" height="15" rx="2.5"/><path d="M3.5 10h17M8 3v4M16 3v4"/></svg>';
    };
    show();
    inp.addEventListener('ltdp:update', show);
    btn.addEventListener('click', () => {
      const other = inp.dataset.rangeStart && inp.form && inp.form.elements[inp.dataset.rangeStart];
      open({
        value: inp.value, min: (other && other.value) || inp.min || inp.getAttribute('min'), max: inp.getAttribute('max'),
        rangeStart: other ? other.value : null,
        days: inp.dataset.days ? JSON.parse(inp.dataset.days) : null,
        onPick: v => {
          inp.value = v;
          show();
          inp.dispatchEvent(new Event('change', { bubbles: true }));
        },
      });
    });
    inp.after(btn);
  }

  document.querySelectorAll('input[type=date]').forEach(enhance);
  window.ltDatePicker = { open, close, label, enhance };
})();
