import {sharing} from './sharing.js';

const $ = s => document.querySelector(s);
const status = $('#status');
const dialog = $('dialog');
const form = $('dialog form');

// Order successful reads. A conflicting rejection requires fresh authorization.
let requestOrder = 0, lastVerified = 0;
export async function api(path, method = 'GET', body) {
  const session = sessionVersion;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    return await requestJSON(path, method, body, session, controller.signal, ++requestOrder);
  } catch (error) {
    if (session === sessionVersion && path.startsWith('connection') && (method !== 'GET' || path.includes('?discover')) &&
        (!error.status || error.status >= 500)) {
      invalidateSchedule();
      void load(focus);
    }
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

async function requestJSON(path, method, body, session, signal, order) {
  const response = await fetch('/api/' + path, {
    method, signal, keepalive: path === 'session' && method === 'DELETE', headers: {'Content-Type':'application/json', 'X-PorchBoard':'1'}, body: JSON.stringify(body)
  });
  if (response.status === 401) {
    const error = Object.assign(new Error('Signed out'), {status:401});
    if (session === sessionVersion && path !== 'session') {
      if (order < lastVerified) {
        lockCalendar();
        if (locked) {
          status.prepend('Access changed. The request failed. ');
          void checkSession();
        }
      } else clearCalendar(error);
    }
    throw error;
  }
  if (response.status === 403 && session === sessionVersion &&
      (path.startsWith('connection') || (method !== 'GET' && ['settings','members'].includes(path)))) {
    foreground();
    status.textContent = 'Access denied. Check your role and calendar permissions.';
  }
  const value = await response.json();
  // A panel can close while the server is still changing sharing.
  if (session === sessionVersion && path.startsWith('connection') &&
      ([409,424].includes(response.status) || (response.ok && (method !== 'GET' || value.revision !== displayed?.revision || value.visibility !== displayed?.visibility)))) {
    invalidateSchedule();
    void load(focus);
  }
  if (!response.ok) throw Object.assign(new Error(value.error), {status:response.status});
  if (session === sessionVersion && path === 'settings' && method === 'GET') {
    if (value.role !== 'manager') hideManager();
    if (displayed && (value.revision !== displayed.revision || value.visibility !== displayed.visibility) && order >= lastVerified) invalidateSchedule();
    lastVerified = Math.max(lastVerified, order);
    value.order = order;
  }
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
let activeZone, focus, today, members, events, generation = 0;
const view = $('#view');
if (innerWidth >= 760) view.value = 'Month';

function range() {
  if (view.value === 'Agenda') return [focus, 14];
  const anchor = view.value === 'Month' ? focus.slice(0,8)+'01' : focus;
  return [add(anchor, -day(anchor).getUTCDay()), view.value === 'Month' ? 42 : 7];
}

let calendarState, filter = null;
function who(item) {
  return members.filter(person => item.member_ids.includes(person.id)).map(p => p.name).join(', ') || 'Everyone';
}

function render() {
  const [start, count] = range();
  const days = $('#days');
  days.hidden = $('#sync').hidden = false;
  days.className = view.value === 'Agenda' ? '' : 'grid';
  days.replaceChildren();
  $('h1').textContent = format(focus, {month:'long', year:'numeric'});
  const visible = events.filter(item => !filter || item.member_ids.includes(filter));
  const choose = id => {
    if (loading || !calendarState) return;
    filter = id;
    render();
    $('#members [aria-pressed=true]')?.focus();
  };
  const all = button('Everyone', () => choose(null));
  all.setAttribute('aria-pressed', String(!filter));
  $('#members').replaceChildren(all,...members.map(member => {
    const label = button('', () => choose(member.id));
    label.setAttribute('aria-pressed', String(filter === member.id));
    const swatch = document.createElement('i');
    swatch.style.backgroundColor = member.color;
    label.append(swatch, member.name);
    return label;
  }));
  const calendars = calendarState.calendars || [];
  const incomplete = calendarState.unavailable || calendarState.attention || calendars.some(c => !c.complete || c.stale);
  $('#sync').replaceChildren(...calendars.map(c => {
    const line = document.createElement('div');
    line.textContent = c.label+' · '+(c.stale ? (c.complete ? 'Stale · ' : 'Incomplete · ') : '')+
      (c.last_success ? 'Last synced '+new Date(c.last_success).toLocaleString() : 'Sync unavailable');
    return line;
  }));
  $('#dashboard').hidden = !calendars.length;
  let now = today+'T00:00:00';
  try {
    now = new Date().toLocaleString('sv-SE',{timeZone:activeZone}).replace(' ','T');
  } catch { /* The time-zone warning remains visible on older devices. */ }
  const upcoming = (calendars.length ? visible : []).filter(e => e.start < add(today,7) && (e.end > now || e.start >= now));
  $('#upcoming').replaceChildren(...upcoming.map(e => button(
    format(e.start.slice(0,10),{month:'short',day:'numeric'})+' · '+(e.all_day ? 'All day' : e.start.slice(11,16))+' '+(e.title || 'Untitled')+' · '+e.calendar,
    () => openEditor(e))));
  if (!upcoming.length) $('#upcoming').textContent = incomplete ? 'Upcoming schedule incomplete.' : 'No upcoming events.';
  let total = 0;
  for (let i=0; i<count; i++) {
    const date = add(start, i);
    const rows = visible.filter(e => e.start < add(date, 1) &&
      (e.end > date+'T00:00:00' || (e.start === e.end && e.start.startsWith(date))));
    total += rows.length;
    const cell = document.createElement('section');
    if (date === today) cell.className = 'today';
    const label = format(date, {weekday:'short', day:'numeric', month:'short'});
    const link = button(label + (rows.length ? ' · '+rows.length : ''), () => {
      view.value = 'Agenda';
      load(date);
    }, 'date');
    cell.append(link);
    for (const item of rows) {
      const when = item.all_day ? 'All day' : item.start.slice(0,10) < date ? 'Continues' : item.start.slice(11,16);
      const entry = button(when + ' ' + (item.title || 'Untitled'), () => openEditor(item), 'event');
      cell.append(entry);
    }
    days.append(cell);
  }
  $('#empty').textContent = total || incomplete ? '' : 'No events in this view.';
}

const {clear:clearSharing, refreshMembers} = sharing(api, button, () => members);
function hideManager() {
  $('#manage').hidden = true;
  $('#manage').open = false;
  clearSharing();
}
let expiryTimer, validUntil, expiresAt, zoneEdited = false, sessionVersion = 0, locked = false;
$('#zone').elements.timezone.oninput = () => { zoneEdited = $('#zone').elements.timezone.value !== activeZone; };
function renew(settings, requestedAt) {
  if (settings.fictional) return true;
  clearTimeout(expiryTimer);
  expiresAt = requestedAt + settings.remaining * 1000;
  validUntil = Math.min(requestedAt + 120000, expiresAt);
  const expire = lockCalendar;
  if (validUntil <= Date.now()) {
    expire();
    return false;
  }
  expiryTimer = setTimeout(expire, validUntil - Date.now());
  return true;
}

let loading = false, verifyAfterLoad = false, displayed;
function invalidateSchedule() {
  events = [];
  calendarState = null;
  for (const id of ['#details','#empty','#sync','#upcoming','#days','#members']) $(id).replaceChildren();
  dialog.close();
  form.reset();
  editing = null;
}

async function load(date, retryConflict = true) {
  loading = true;
  $('#days').inert = true;
  if (locked) {
    // Neither old authorization probes nor the old deadline apply to a replacement cookie.
    locked = false;
    sessionVersion++;
    clearTimeout(expiryTimer);
    // Keep the known expiry as a fallback if verification cannot reach the server.
    validUntil = undefined;
  }
  const requestedAt = Date.now();
  focus = date || today;
  $('#create').disabled = true;
  const token = ++generation;
  const requestedView = view.value;
  let fictional = false;
  status.textContent = 'Opening calendar…';
  try {
    const settings = await api('settings');
    if (token !== generation) return;
    if (!renew(settings, requestedAt)) return;
    fictional = !!settings.fictional;
    let zoneWarning = '';
    try {
      today = new Date().toLocaleDateString('sv-SE', {timeZone:settings.timezone});
    } catch {
      // Keep manager settings reachable even on devices with older time zone data.
      today = new Date().toISOString().slice(0,10);
      zoneWarning = 'Time zone unavailable on this device. Choose another zone or update this browser.';
    }
    focus = date || today;
    const [start, count] = range();
    const [people, schedule] = await Promise.all([
      api('members'), api('events?start='+start+'&end='+add(start, count)+(fictional ? '' : '&today='+today)).catch(error => {
        if (fictional || error.status === 401 || error.status === 403) throw error;
        if (error.status === 409) return {conflict:true,unavailable:true,calendars:[],events:[]};
        // A slow provider must not block local disconnect and deselection.
        return {events:[], calendars:[], unavailable:true};
      })
    ]);
    if (token !== generation) return;
    if (schedule.conflict) {
      invalidateSchedule();
      if (retryConflict) return load(date,false);
    }
    if (schedule.unavailable && calendarState?.calendars?.length) {
      // The server may have committed a revocation before the response
      // was lost. Revalidate before reusing any browser-held data.
      verifyAfterLoad = true;
      $('#days').hidden = $('#dashboard').hidden = $('#sync').hidden = true;
    }
    // Drain focus changes before rendering. Coalesce bursts and fail closed
    // if foreground verification cannot settle within the request budget.
    const verificationDeadline = Date.now() + 30000;
    while (verifyAfterLoad && !settings.fictional) {
      if (Date.now() >= verificationDeadline) return lockCalendar(true);
      verifyAfterLoad = false;
      const started = Date.now();
      const current = await api('settings');
      if (token !== generation || !renew(current, started)) return;
      if (current.timezone !== settings.timezone || current.role !== settings.role || current.revision !== settings.revision || current.visibility !== settings.visibility) {
        return load(date);
      }
    }
    locked = false;
    activeZone = settings.timezone;
    $('#zoneWarning').textContent = zoneWarning;
    if (schedule.timezone && schedule.timezone !== activeZone) return load(date);
    if (schedule.unavailable && calendarState?.calendars?.length &&
        displayed?.start === start && displayed.stop === add(start,count) &&
        displayed.zone === activeZone && displayed.revision === settings.revision && displayed.visibility === settings.visibility &&
        displayed.today === today && displayed.role === settings.role) {
      schedule.calendars = calendarState.calendars.map(c => ({...c, stale:true, editable:false}));
      schedule.events = calendarState.events.map(e => ({...e, editor:null, reason:'Stale calendar. Refresh before editing.'}));
    }
    members = people;
    refreshMembers();
    calendarState = schedule;
    if (!members.some(p => p.id === filter)) filter = null;
    events = schedule.events.sort((a,b) => a.start.localeCompare(b.start));
    $('#source').textContent = (settings.fictional ? 'Fictional test data · ' : '') + settings.timezone;
    render();
    displayed = {focus, view:view.value, fictional:settings.fictional, start, stop:add(start,count), zone:activeZone, revision:schedule.revision ?? settings.revision, visibility:schedule.visibility ?? settings.visibility, today, role:settings.role};
    $('#signin').hidden = true;
    $('#account').hidden = !!settings.fictional;
    $('#manage').hidden = settings.role !== 'manager';
    if ($('#manage').hidden) hideManager();
    $('#role').textContent = settings.role || '';
    if ($('#zone').elements.timezone.value === settings.timezone) zoneEdited = false;
    if (!zoneEdited) $('#zone').elements.timezone.value = settings.timezone;
    $('#setup').textContent = schedule.unavailable ? 'Schedule unavailable. Retry or check sharing in Household settings.'
      : schedule.reconnect ? 'Reconnect iCloud in Household settings. Ask a manager for help.'
      : schedule.attention ? 'A calendar needs attention. A manager can check sharing in Household settings.'
      : settings.fictional || schedule.calendars?.length ? '' : settings.role === 'manager'
      ? 'No calendars shared yet. Open Household settings to choose the time zone, add members and connect iCloud.'
      : 'No calendars shared yet. Ask a manager to set up your household.';
    $('#create').hidden = !settings.fictional;
    $('#create').disabled = false;
    $('main').hidden = false;
    status.textContent = '';
    if (schedule.unavailable) status.append(button('Retry', () => load(focus)));
  } catch (error) {
    if (token !== generation) return;
    if (error.status === 422 && fictional) {
      if (displayed?.fictional) {
        focus = displayed.focus;
        view.value = displayed.view;
        status.textContent = 'Unsupported calendar. Showing the previous schedule. ';
      } else {
        clearCalendar({});
        status.textContent = 'Unsupported calendar. Schedule unavailable. ';
      }
      status.append(button('Retry', () => { view.value = requestedView; load(date); }));
      return;
    }
    lockCalendar(true);
  } finally {
    if (token === generation) {
      loading = false;
      $('#days').inert = false;
      verifyAfterLoad = false;
    }
  }
}

function lockCalendar(unavailable = false) {
  const remaining = expiresAt - Date.now();
  if (remaining <= 0) return clearCalendar({status:401});
  clearCalendar({});
  locked = true;
  if (Number.isFinite(remaining)) expiryTimer = setTimeout(() => clearCalendar({status:401}), remaining);
  status.textContent = (unavailable ? 'Household server unavailable. ' : '') + 'Session unverified. Private calendar hidden. ';
  status.append(button('Verify session', () => load()), button('Sign out', $('#signout').onclick));
}

const sessionChannel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('porch-session') : null;
function showSignout(state) {
  clearCalendar({status: state === 'done' ? 401 : 0});
  if (state === 'pending') {
    status.textContent = 'Signing out… ';
    status.append(button('Retry sign-out', $('#signout').onclick));
  } else if (state === 'failed') {
    status.textContent = 'Server sign-out failed. Clear site cookies on this device or retry.';
    status.append(button('Retry', $('#signout').onclick));
  }
}
sessionChannel?.addEventListener('message', e => showSignout(e.data));
let memberSubmission;

function clearCalendar(error) {
    generation++;
    loading = verifyAfterLoad = false;
    sessionVersion++;
    locked = false;
    if (error.status === 401) {
      memberSubmission = undefined;
      expiresAt = undefined;
    }
    clearTimeout(expiryTimer);
    zoneEdited = false;
    $('main').hidden = true;
    displayed = focus = today = activeZone = undefined;
    $('#manage').open = false;
    clearSharing();
    for (const f of document.forms) f.reset();
    for (const id of ['#role','#zoneWarning','#setup','#setupError','h1','dialog form p']) $(id).textContent = '';
    $('#signin').hidden = error.status !== 401;
    dialog.close();
    editing = null;
    form.reset();
    events = members = [];
    calendarState = null;
    if (error.status === 401) filter = null;
    for (const id of ['#details','#empty','#sync','#upcoming']) $(id).replaceChildren();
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
$('#refresh').onclick = () => load(focus);
view.onchange = () => load(focus);
let editing;
function openEditor(item) {
  if (loading) return;
  editing = item && {...item, view_start:displayed.start, view_stop:displayed.stop};
  form.reset();
  const fields = item?.calendar ? item : item?.editor || item;
  const readOnly = !!item && (!!item.calendar || !item.editor || !!item.reason);
  $('#details').textContent = item?.calendar ? item.calendar+' · '+who(item)+' · '+(item.reason ? 'Read-only' : 'Viewing only · provider permits edits') : '';
  $('dialog h2').textContent = readOnly ? 'Event details' : item?.series ? 'Edit whole series' : item ? 'Edit event' : 'New event';
  form.elements.title.value = fields?.title || '';
  for (const key of ['start','end']) {
    const field = form.elements[key];
    field.type = fields?.all_day ? 'date' : 'datetime-local';
    field.value = fields ? fields[key].slice(0,fields.all_day ? 10 : 19) : focus+(key==='start'?'T09:00':'T10:00');
    field.disabled = readOnly;
  }
  form.elements.title.disabled = readOnly;
  $('dialog .primary').hidden = readOnly;
  $('dialog form p').textContent = item?.reason || (fields?.all_day ? 'All day. End is the first day after the event.' : '');
  dialog.showModal();
}
$('#create').onclick = () => openEditor(null);
$('#cancel').onclick = () => dialog.close();
let saving = false;
dialog.oncancel = e => { if (saving) e.preventDefault(); };
form.onsubmit = async e => {
  e.preventDefault();
  if (saving || (editing && (editing.calendar || !editing.editor || editing.reason))) return;
  saving = true;
  const draft = Object.fromEntries(new FormData(form));
  if (editing) Object.assign(draft, {resource:editing.resource, version:editing.version,
    all_day:editing.all_day, whole_series:editing.series, view_start:editing.view_start, view_stop:editing.view_stop});
  for (const field of form.elements) field.disabled = true;
  try {
    await api('events', editing ? 'PUT' : 'POST', draft);
    dialog.close();
    await load(draft.start.slice(0,10));
  } catch (error) {
    if (error.status === 401) return;
    $('dialog form p').textContent = 'Could not save. Check the times and connection.';
  } finally {
    saving = false;
    for (const field of form.elements) field.disabled = false;
  }
};

// Serialize sign-in attempts in same-origin tabs. The version also invalidates
// queued sign-ins when a peer signs out or a page leaves the document.
const withSessionLock = action => navigator.locks
  ? navigator.locks.request('porch-session', action) : action();

$('#signin').onsubmit = async e => {
  e.preventDefault();
  const submit = $('#signin button');
  if (submit.disabled) return;
  submit.disabled = true;
  const code = $('#signin').elements.code.value.trim();
  $('#signin').reset();
  const version = sessionVersion;
  try {
    await withSessionLock(async () => {
      if (version !== sessionVersion) return;
      await api('session','POST',{code});
      if (version !== sessionVersion) {
        await api('session','DELETE').catch(error => { if (error.status !== 401) throw error; });
        return;
      }
    });
    if (version === sessionVersion) await load();
  } catch (err) {
    if (version !== sessionVersion) return;
    if (err.status !== 401) return lockCalendar(true);
    // A different tab may have obtained a valid cookie since this form opened.
    try {
      const requestedAt = Date.now();
      const settings = await api('settings');
      if (version !== sessionVersion) return;
      expiresAt = requestedAt + settings.remaining * 1000;
      lockCalendar();
      if (!locked) return;
      status.prepend('Code rejected. Another session is active in this browser. ');
    } catch (check) {
      if (version === sessionVersion) lockCalendar(true);
      else if (check.status === 401 && !$('#signin').hidden) status.textContent = 'Check your access code.';
    }
  } finally {
    submit.disabled = false;
  }
};
$('#signout').onclick = async () => {
  showSignout('pending');
  sessionChannel?.postMessage('pending');
  let state = 'done';
  try {
    // Start keepalive immediately, even when another tab is signing in.
    // Confirm the final cookie under the lock even if the old one was revoked.
    const immediate = api('session','DELETE').catch(() => {});
    await withSessionLock(async () => {
      await immediate;
      await api('session','DELETE');
    });
  } catch (err) {
    if (err.status !== 401) state = 'failed';
  }
  showSignout(state);
  sessionChannel?.postMessage(state);
};
for (const [id,path,method] of [['zone','settings','PUT'],['member','members','POST']]) {
  const target = $('#'+id);
  target.onsubmit = async e => {
    e.preventDefault();
    const submit = target.querySelector('button');
    if (submit.disabled) return;
    submit.disabled = true;
    $('#setupError').textContent = '';
    const token = sessionVersion;
    try {
      if (id === 'zone') new Intl.DateTimeFormat('en', {timeZone: target.elements.timezone.value});
      const values = Object.fromEntries(new FormData(target));
      if (id === 'member') {
        memberSubmission ??= crypto.randomUUID();
        values.submission = memberSubmission;
      }
      for (const input of target.querySelectorAll('input')) input.disabled = true;
      await api(path,method,values);
      if (token !== sessionVersion) return;
      if (id === 'member') { target.reset(); memberSubmission = undefined; }
      else zoneEdited = false;
      await load(focus);
    } catch (err) {
      if (token !== sessionVersion) return;
      if (err.status === 409 && id === 'member') {
        memberSubmission = undefined;
        $('#setupError').textContent = 'The previous member was already added. Review the list before adding another.';
        await load(focus);
      } else if (err.status !== 401) $('#setupError').textContent = 'Could not update settings. Check the values and access.';
    } finally {
      for (const field of target.elements) field.disabled = false;
    }
  };
}
let foregroundEpoch = 0;
function foreground() {
  foregroundEpoch++;
  hideManager();
  void checkSession();
}

async function checkSession() {
  const epoch = foregroundEpoch;
  if (loading) {
    // Verification will run after navigation. Do not leave discovery data
    // or an unsubmitted password available while waiting for the provider.
    hideManager();
    if (!$('main').hidden && !$('#account').hidden && Date.now() >= validUntil) return lockCalendar();
    verifyAfterLoad = true;
    return;
  }
  if (locked) {
    // A 401 returns to sign-in. Success alone must never uncover the calendar.
    const version = sessionVersion;
    const requestedAt = Date.now();
    try {
      const settings = await api('settings');
      if (version !== sessionVersion || !locked || settings.fictional || settings.order < lastVerified) return;
      expiresAt = requestedAt + settings.remaining * 1000;
      clearTimeout(expiryTimer);
      expiryTimer = setTimeout(() => clearCalendar({status:401}), Math.max(0,expiresAt - Date.now()));
    } catch { /* Keep private data hidden. */ }
    return;
  }
  if (!$('main').hidden && !$('#account').hidden) {
    const token = generation;
    const requestedAt = Date.now();
    if (requestedAt >= validUntil) return lockCalendar();
    try {
      const [settings, people] = await Promise.all([api('settings'), api('members')]);
      if (token !== generation || epoch !== foregroundEpoch || settings.order < lastVerified) return;
      if (!renew(settings, requestedAt)) return;
      if (settings.role === 'manager' && $('#role').textContent === 'manager') $('#manage').hidden = false;
      if (settings.revision !== displayed?.revision || settings.visibility !== displayed?.visibility || settings.timezone !== activeZone || settings.role !== $('#role').textContent ||
          JSON.stringify(people) !== JSON.stringify(members)) await load(focus);
    } catch { /* api clears an invalid session */ }
  }
}
window.addEventListener('pagehide', () => clearCalendar({}));
window.addEventListener('pageshow', e => { if (e.persisted) load(); });
window.addEventListener('focus', foreground);
document.addEventListener('visibilitychange', () => { if (!document.hidden) foreground(); });
setInterval(checkSession, 30000);
load();
