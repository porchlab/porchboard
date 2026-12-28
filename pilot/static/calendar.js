const $ = s => document.querySelector(s);
const status = $('#status');
const dialog = $('dialog');
const form = $('form');

export async function api(path, method = 'GET', body) {
  const response = await fetch('/api/' + path, {
    method, headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
  });
  if (response.status === 401) throw Object.assign(new Error('Signed out'), {status:401});
  const value = await response.json();
  if (!response.ok) throw Object.assign(new Error(value.error), {status:response.status});
  return value;
}

export function button(label, action, style = '') {
  const b = document.createElement('button');
  b.className = style;
  b.type = 'button';
  b.textContent = label;
  b.onclick = action;
  return b;
}

// UTC here is just arithmetic on ISO calendar dates. Instants use household time.
const day = iso => new Date(iso + 'T00:00:00Z');
const add = (iso, n) => new Date(+day(iso) + 86400000*n).toISOString().slice(0,10);
const format = (iso, options) => day(iso).toLocaleDateString('en-US', {timeZone:'UTC', ...options});
let focus, today, members, events, generation = 0;
const view = $('#view');
if (innerWidth >= 760) view.value = 'Month';

function range() {
  if (view.value === 'Agenda') return [focus, 14];
  const anchor = view.value === 'Month' ? focus.slice(0,8)+'01' : focus;
  return [add(anchor, -day(anchor).getUTCDay()), view.value === 'Month' ? 42 : 7];
}

function render() {
  const [start, count] = range();
  const days = $('#days');
  days.className = view.value === 'Agenda' ? '' : 'grid';
  days.replaceChildren();
  $('h1').textContent = format(focus, {month:'long', year:'numeric'});
  $('#members').textContent = members.map(m => m.name).join(' · ');
  for (let i=0; i<count; i++) {
    const date = add(start, i);
    const rows = events.filter(e => e.start < add(date, 1) && e.end > date+'T00:00');
    const cell = document.createElement('section');
    if (date === today) cell.className = 'today';
    const label = format(date, {weekday:'short', day:'numeric', month:'short'});
    const link = button(label + (rows.length ? ' · '+rows.length : ''), () => {
      view.value = 'Agenda';
      load(date);
    }, 'date');
    cell.append(link);
    for (const item of rows) {
      const entry = document.createElement('div');
      entry.className = 'event';
      entry.textContent = (item.start.slice(0,10) < date ? 'Continues' : item.start.slice(11,16)) + ' ' + item.title;
      cell.append(entry);
    }
    days.append(cell);
  }
}

async function load(date) {
  focus = date || today;
  $('#create').disabled = true;
  const token = ++generation;
  status.textContent = 'Opening calendar…';
  try {
    const settings = await api('settings');
    if (token !== generation) return;
    today = new Date().toLocaleDateString('sv-SE', {timeZone:settings.timezone});
    focus = date || today;
    const [start, count] = range();
    const [people, schedule] = await Promise.all([
      api('members'), api('events?start='+start+'&end='+add(start, count))
    ]);
    if (token !== generation) return;
    members = people;
    events = schedule.events.sort((a,b) => a.start.localeCompare(b.start));
    $('#source').textContent = (settings.fictional ? 'Fictional test data · ' : '') + settings.timezone;
    render();
    $('#create').disabled = false;
    $('main').hidden = false;
    status.textContent = '';
  } catch (error) {
    if (token !== generation) return;
    clearCalendar(error);
  }
}

function clearCalendar(error) {
    generation++;
    $('main').hidden = true;
    dialog.close();
    form.reset();
    events = members = [];
    $('#days').replaceChildren();
    $('#members').replaceChildren();
    $('#source').textContent = '';
    status.textContent = error.status === 401 ? 'Signed out' : 'Household server unavailable. Reload to retry.';
}

function move(n) {
  if (view.value !== 'Month') return load(add(focus, n*range()[1]));
  const d = day(focus.slice(0,8)+'01');
  d.setUTCMonth(d.getUTCMonth()+n);
  load(d.toISOString().slice(0,10));
}
$('#previous').onclick = () => move(-1);
$('#next').onclick = () => move(1);
$('#today').onclick = () => load();
view.onchange = () => load(focus);
$('#create').onclick = () => {
  form.reset();
  form.elements.start.value = focus+'T09:00';
  form.elements.end.value = focus+'T10:00';
  $('form p').textContent = '';
  dialog.showModal();
};
$('#cancel').onclick = () => dialog.close();
let saving = false;
dialog.oncancel = e => { if (saving) e.preventDefault(); };
form.onsubmit = async e => {
  e.preventDefault();
  if (saving) return;
  saving = true;
  const draft = Object.fromEntries(new FormData(form));
  for (const field of form.elements) field.disabled = true;
  try {
    await api('events', 'POST', draft);
    dialog.close();
    await load(draft.start.slice(0,10));
  } catch (error) {
    if (error.status === 401) return clearCalendar(error);
    $('form p').textContent = 'Could not save. Check the times and connection.';
  } finally {
    saving = false;
    for (const field of form.elements) field.disabled = false;
  }
};
load();
