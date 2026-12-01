// Helpers shared by the burn-up and project summary pages (loaded before each page's own script).

const $ = (id) => document.getElementById(id);
const fmtMinutes = (n) => (n < 60 ? `${Number(n).toLocaleString()} min` : `${fmtHours(n)} h`);
const fmtHours = (n) => (n / 60).toLocaleString(undefined, { maximumFractionDigits: 1 });
const fmtMinutesBoth = (n) => (n < 60 ? fmtMinutes(n) : `${fmtMinutes(n)} (${Number(n).toLocaleString()} min)`);
const params = () => new URLSearchParams(location.search);
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

function fmtHM(n) {
  const h = Math.floor(n / 60), m = n % 60;
  if (!h) return `${m} m`;
  return m ? `${h} h ${m} m` : `${h} h`;
}

function parseDay(iso) {            // yyyy-mm-dd -> local Date (no time zone shifting)
  const [y, m, d] = iso.split('-').map(Number);
  return new Date(y, m - 1, d);
}

function fmtDate(iso, opts) {
  return parseDay(iso).toLocaleDateString(undefined, opts || { weekday: 'short', month: 'short', day: 'numeric' });
}

async function api(url) {
  const res = await fetch(url);
  let data = null;
  try { data = await res.json(); } catch (e) { /* no body */ }
  if (!res.ok) throw new Error((data && data.error) || `Request failed (${res.status})`);
  return data;
}

function sprintLabel(s) {
  const dates = s.start_date ? `${fmtDate(s.start_date, { month: 'short', day: 'numeric' })} to ${fmtDate(s.end_date, { month: 'short', day: 'numeric' })}`
    : `ends ${fmtDate(s.end_date, { month: 'short', day: 'numeric' })}`;
  return `${s.name} · ${s.state} · ${dates}`;
}

function table(headers, rows, numericFrom) {
  const t = el('table', 'bu-table');
  const head = el('tr');
  headers.forEach((h, i) => head.appendChild(el('th', i >= numericFrom ? 'num' : '', h)));
  t.appendChild(el('thead')).appendChild(head);
  const body = el('tbody');
  rows.forEach((r) => {
    const tr = el('tr');
    r.forEach((cell, i) => tr.appendChild(el('td', i >= numericFrom ? 'num' : '', cell)));
    body.appendChild(tr);
  });
  t.appendChild(body);
  return t;
}

