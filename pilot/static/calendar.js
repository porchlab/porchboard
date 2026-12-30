import {eventEditor} from './editor.js';
import {sharing} from './sharing.js';
import {setupSchedule, showAppointment, showDate} from './schedule.js';

setupSchedule();

const $ = s => document.querySelector(s);
const status = $('#status');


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
  if (session === sessionVersion && path === 'events' && value.session_changed && order >= lastVerified) {
    editor.close();
    lockCalendar();
  }
  // A panel can close while the server is still changing sharing.
  if (session === sessionVersion && path.startsWith('connection') &&
      ([409,424].includes(response.status) || (response.ok && (method !== 'GET' || value.revision !== displayed?.revision || value.visibility !== displayed?.visibility)))) {
    invalidateSchedule();
    void load(focus);
  }
  if (!response.ok) throw Object.assign(new Error(value.error), {status:response.status, current:value.current});
  if (session === sessionVersion && path === 'settings' && method === 'GET') {
    if (value.role !== 'manager') hideManager();
    if (order >= lastVerified) {
      editor.verifySession(value.session);
      if (displayed && displayed.session !== value.session) {
        hideManager();
        invalidateSchedule(false);
      }
    }
    if (displayed && (value.revision !== displayed.revision || value.visibility !== displayed.visibility || value.timezone !== displayed.zone) && order >= lastVerified) invalidateSchedule();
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

let calendarState, displacedFocus, filter = null;
function who(item) {
  return members.filter(person => item.member_ids.includes(person.id)).map(p => p.name).join(', ') || 'Everyone';
}

function render(previousFocus) {
  // Preserve focus by event identity and date, independent of sorting.
  const focused = document.activeElement === document.body
    ? previousFocus || displacedFocus : document.activeElement?.dataset.calendarFocus;
  displacedFocus = undefined;
  const scroll = $('#upcoming').scrollLeft;
  const [start, count] = range();
  const days = $('#days');
  days.hidden = $('#sync').hidden = false;
  const month = view.value === 'Month';
  days.className = view.value.toLowerCase();
  days.replaceChildren();
  if (month) {
    for (let i=0; i<7; i++) {
      const title = document.createElement('span');
      title.className = 'weekday';
      title.textContent = format(add(start,i), {weekday:'short'});
      days.append(title);
    }
  }
  $('h1').textContent = format(focus, {month:'long', year:'numeric'});
  const visible = events.filter(item => !filter || item.member_ids.includes(filter));
  const choose = id => {
    if ((loading && !background) || !calendarState) return;
    filter = id;
    render();
    $('#members [aria-pressed=true]')?.focus();
  };
  const all = button('Everyone', () => choose(null));
  all.dataset.calendarFocus = 'all';
  all.setAttribute('aria-pressed', String(!filter));
  $('#members').replaceChildren(all,...members.map(member => {
    const label = button('', () => choose(member.id));
    label.dataset.calendarFocus = 'member-'+member.id;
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
  const identity = (e,area) => JSON.stringify([area,e.source,e.uid,e.recurrence_id]);
  $('#upcoming').replaceChildren(...upcoming.map(e => {
    const appointment = button('', () => openEditor(e));
    const time = format(e.start.slice(0,10),{month:'short',day:'numeric'})+
      ' · '+(e.all_day ? 'All day' : e.start.slice(11,16));
    showAppointment(appointment,e,time,who(e));
    appointment.dataset.calendarFocus = identity(e,'upcoming');
    return appointment;
  }));
  $('#upcoming').scrollLeft = scroll;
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
    const outside = month && date.slice(0,7) !== focus.slice(0,7);
    if (outside) cell.classList.add('outside');
    const link = button('', () => openDay(date), 'date');
    showDate(link, date, label, rows.length, date === today, month, outside && format(date,{month:'short'}));
    link.dataset.calendarFocus = date;
    cell.append(link);
    for (const item of rows) {
      const when = item.all_day ? 'All day' : item.start.slice(0,10) < date ? 'Continues' : item.start.slice(11,16);
      const entry = button('', () => openEditor(item), 'event');
      showAppointment(entry, item, when, who(item));
      entry.dataset.calendarFocus = identity(item,date);
      cell.append(entry);
    }
    days.append(cell);
  }
  if (focused) {
    const next = Array.from(document.querySelectorAll('[data-calendar-focus]'))
      .find(control => control.dataset.calendarFocus === focused);
    const visibleControl = next?.getClientRects().length ? next : next?.closest('section')?.querySelector('.date');
    (visibleControl || $('#view')).focus({preventScroll:true});
  }
  $('#empty').textContent = total || incomplete ? '' : 'No events in this view.';
}

const {clear:clearSharing, refreshMembers} = sharing(api, button, () => members);
let reconnectFocus = false;
function hideManager() {
  if (document.activeElement === $('#reconnectSettings')) reconnectFocus = true;
  $('#reconnectSettings').hidden = true;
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
let timer, failures = 0, background = false, wake, refreshQueued = false;

function notice(message = '') {
  $('#connectionState').textContent = $('#editorState').textContent = message;
}

function planRefresh(failed = false) {
  clearTimeout(timer);
  if (!wake && (!displayed || displayed.fictional)) return;
  const seconds = failed ? Math.min(60, 5 * 2 ** Math.min(4, failures++)) : 20;
  if (!failed) failures = 0;
  if (!navigator.onLine) notice('Offline · Schedule may be stale. Changes will not be sent.');
  else if (failed) notice('Schedule may be stale. Retrying in '+seconds+' seconds.');
  else notice();
  if (!document.hidden) timer = setTimeout(refreshActive, seconds * 1000);
}

function refreshActive() {
  if (document.hidden || (!wake && (!displayed || displayed.fictional))) return;
  if (loading) { refreshQueued = true; return; }
  if (!navigator.onLine) { planRefresh(true); return; }
  if (editor.saving()) {
    clearTimeout(timer);
    timer = setTimeout(refreshActive, 1000);
    return;
  }
  if (!locked && Date.now() >= validUntil) return lockCalendar();
  void load(wake?.focus || focus, true, true);
}

function invalidateSchedule(preserve = true) {
  // Return focus from read-only details before removing their opener.
  if (preserve) editor.suspend();
  else editor.close();
  if (!preserve) displacedFocus = undefined;
  else if (document.activeElement?.closest('#days,#members,#upcoming')) {
    displacedFocus = document.activeElement.dataset.calendarFocus;
  }
  events = [];
  calendarState = null;
  for (const id of ['#details','#empty','#sync','#upcoming','#days','#members']) $(id).replaceChildren();
}

async function load(date, retryConflict = true, automatic = false) {
  clearTimeout(timer);
  loading = true;
  $('#days').setAttribute('aria-busy','true');
  const recovering = !!wake || locked;
  background = automatic && !recovering;
  $('#days').inert = !background;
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
  $('#create').disabled = !background;
  const token = ++generation;
  const requestedView = view.value;
  let fictional = false, verifiedSession;
  if (recovering) {
    status.textContent = 'Checking access…';
    $('#verifySession').setAttribute('aria-disabled','true');
  }
  else if (!background) status.textContent = 'Opening calendar…';
  try {
    const settings = await api('settings');
    if (token !== generation) return;
    verifiedSession = settings.session;
    if (wake?.session && settings.session !== wake.session) {
      editor.close();
      wake = undefined;
      if (automatic) return lockCalendar();
      date = undefined;
      filter = null;
    }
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
    if (schedule.session && schedule.session !== settings.session) {
      editor.close();
      return lockCalendar();
    }
    if (schedule.conflict) {
      invalidateSchedule();
      if (retryConflict) return load(date,false,automatic);
    }
    let hiddenFocus;
    if (schedule.unavailable && calendarState?.calendars?.length) {
      // The server may have committed a revocation before the response
      // was lost. Revalidate before reusing any browser-held data.
      background = false;
      verifyAfterLoad = true;
      editor.suspend();
      hiddenFocus = document.activeElement?.closest('#days,#dashboard') && document.activeElement.dataset.calendarFocus;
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
      if (current.session !== settings.session || current.timezone !== settings.timezone || current.role !== settings.role || current.revision !== settings.revision || current.visibility !== settings.visibility) {
        return load(date, true, automatic);
      }
    }
    locked = false;
    activeZone = settings.timezone;
    $('#zoneWarning').textContent = zoneWarning;
    if (schedule.timezone && schedule.timezone !== activeZone) return load(date, true, automatic);
    if (schedule.unavailable && calendarState?.calendars?.length &&
        displayed?.start === start && displayed.stop === add(start,count) &&
        displayed.session === settings.session && displayed.zone === activeZone && displayed.revision === settings.revision && displayed.visibility === settings.visibility &&
        displayed.today === today && displayed.role === settings.role) {
      schedule.calendars = calendarState.calendars.map(c => ({...c, stale:true, editable:false}));
      schedule.events = calendarState.events.map(e => ({...e, editor:null, reason:'Stale calendar. Refresh before editing.'}));
    }
    if (displayed && !settings.fictional && !schedule.unavailable &&
        (displayed.visibility !== schedule.visibility || displayed.revision !== schedule.revision)) editor.suspend();
    members = people;
    refreshMembers();
    calendarState = schedule;
    if (!members.some(p => p.id === filter)) filter = null;
    events = schedule.events.sort((a,b) => a.start.localeCompare(b.start));
    $('#source').textContent = (settings.fictional ? 'Fictional test data · ' : '') + settings.timezone;
    render(hiddenFocus);
    displayed = {focus, session:settings.session, expiresAt, view:view.value, fictional:settings.fictional, start, stop:add(start,count), zone:activeZone, revision:schedule.revision ?? settings.revision, visibility:schedule.visibility ?? settings.visibility, today, role:settings.role};
    editor.resume(schedule, displayed, members);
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
    const canCreate = settings.fictional || schedule.calendars?.some(c => c.editable);
    if (!canCreate && document.activeElement === $('#create')) $('#view').focus();
    $('#create').hidden = !canCreate;
    $('#create').disabled = false;
    $('main').hidden = false;
    if ($('#recovery').contains(document.activeElement)) {
      (document.activeElement === $('#exitSession') ? $('#signout') : $('#view')).focus();
    }
    $('#recovery').hidden = true;
    status.textContent = '';
    const retry = $('#retrySchedule');
    if (!schedule.unavailable && document.activeElement === retry) $('#refresh').focus();
    retry.hidden = !schedule.unavailable;
    wake = undefined;
    if (!fictional) {
      planRefresh(schedule.unavailable || schedule.calendars?.some(c => c.stale));
      const reconnect = $('#reconnectSettings');
      const needsReconnect = schedule.reconnect && settings.role === 'manager';
      if (!needsReconnect && document.activeElement === reconnect) $('#refresh').focus();
      reconnect.hidden = !needsReconnect;
      if (reconnectFocus && document.activeElement === document.body) {
        (needsReconnect ? reconnect : $('#refresh')).focus();
      }
      reconnectFocus = false;
    }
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
    // Initial navigation can encounter a server restart before the first
    // schedule. Retry the read, never a rejected sign-in or a mutation.
    if (!fictional && !displayed && !wake && (!error.status || error.status >= 500)) {
      wake = {session:verifiedSession, focus:date};
    }
    lockCalendar(true);
  } finally {
    if (token === generation) {
      loading = background = false;
      if (refreshQueued) {
        refreshQueued = false;
        clearTimeout(timer);
        timer = setTimeout(refreshActive, 0);
      }
      $('#days').inert = false;
      $('#days').setAttribute('aria-busy','false');
      verifyAfterLoad = false;
    }
  }
}

function lockCalendar(unavailable = false) {
  const remaining = expiresAt - Date.now();
  if (remaining <= 0) return clearCalendar({status:401});
  if (displayed?.session) wake = {session:displayed.session, focus:focus || displayed.focus};
  clearCalendar({}, true);
  locked = true;
  if (wake) planRefresh(true);
  if (Number.isFinite(remaining)) expiryTimer = setTimeout(() => clearCalendar({status:401}), remaining);
  $('#lockedOffline').hidden = navigator.onLine;
  status.textContent = (unavailable ? 'Household server unavailable. ' : '') + 'Session unverified. Private calendar hidden. ';
  $('#verifySession').removeAttribute('aria-disabled');
  $('#recovery').hidden = false;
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

function clearCalendar(error, temporary = false) {
    generation++;
    clearTimeout(timer);
    reconnectFocus = false;
    displacedFocus = undefined;
    if (!temporary) {
      wake = undefined;
      failures = 0;
      $('#recovery').hidden = true;
    }
    notice();
    loading = background = verifyAfterLoad = refreshQueued = false;
    $('#days').removeAttribute('aria-busy');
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
    if (temporary) editor.suspend();
    else editor.close();
    for (const f of document.forms) f.reset();
    for (const id of ['#role','#zoneWarning','#setup','#setupError','h1','dialog form p']) $(id).textContent = '';
    $('#signin').hidden = error.status !== 401;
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
$('#today').onclick = async () => {
  const previous = document.activeElement;
  await load();
  if (!loading && focus === today && document.activeElement === previous) {
    $('#days [aria-current=date]')?.focus();
  }
};
$('#verifySession').onclick = () => { if (!loading && locked) void load(wake?.focus); };
$('#exitSession').onclick = () => $('#signout').click();
$('#retrySchedule').onclick = $('#refresh').onclick = () => load(focus);
$('#reconnectSettings').onclick = () => {
  if ($('#manage').hidden) return;
  $('#manage').open = true;
  $('#appleId').focus();
};
view.onchange = () => load(focus);
async function openDay(date) {
  view.value = 'Agenda';
  const session = displayed?.session;
  const previous = document.activeElement;
  await load(date);
  if (!displayed || session !== displayed.session || date !== displayed.focus ||
      loading || (document.activeElement !== previous && document.activeElement !== document.body)) return;
  const link = $('#days .date');
  link?.focus({preventScroll:true});
  link?.scrollIntoView({block:'start'});
}

const editor = eventEditor(api, async (date,createdFor,opener,showDay) => {
  const session = displayed?.session;
  if (createdFor !== undefined && filter && filter !== createdFor) filter = null;
  invalidateSchedule(false);
  if (showDay) return openDay(date);
  await load(date);
  if (opener && session && session === displayed?.session && document.activeElement === document.body) {
    const control = Array.from(document.querySelectorAll('[data-calendar-focus]'))
      .find(node => node.dataset.calendarFocus === opener && node.getClientRects().length && !node.disabled);
    (control || $('#view')).focus({preventScroll:true});
  }
}, () => { if (displayed && !displayed.fictional) void checkSession(); });

function openEditor(item) {
  if ((loading && !background) || !displayed || !calendarState) return;
  const choices = (calendarState.calendars || []).filter(c => c.editable).map(c => ({
    ...c, person:members.find(member => member.id === c.member)?.name || 'Everyone'
  }));
  editor.open(item, displayed, choices, filter, item && who(item));
}
$('#create').onclick = () => openEditor(null);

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
  if (wake && locked) return refreshActive();
  void checkSession(true);
}

async function checkSession(refresh = false) {
  const epoch = foregroundEpoch;
  if (loading) {
    // Verification will run after navigation. Do not leave discovery data
    // or an unsubmitted password available while waiting for the provider.
    hideManager();
    if (!$('main').hidden && !$('#account').hidden && Date.now() >= validUntil) return lockCalendar();
    verifyAfterLoad = true;
    if (refresh) refreshQueued = true;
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
      if (token !== generation || epoch !== foregroundEpoch) return;
      if (settings.order < lastVerified) {
        if (refresh) refreshActive();
        return;
      }
      if (!renew(settings, requestedAt)) return;
      if (settings.role === 'manager' && $('#role').textContent === 'manager') $('#manage').hidden = false;
      if (settings.session !== displayed?.session || settings.revision !== displayed?.revision || settings.visibility !== displayed?.visibility || settings.timezone !== activeZone || settings.role !== $('#role').textContent ||
          JSON.stringify(people) !== JSON.stringify(members)) await load(focus, true, true);
      else if (refresh) refreshActive();
    } catch {
      if (token === generation && !locked && epoch === foregroundEpoch) planRefresh(true);
    }
  }
}
window.addEventListener('pagehide', e => {
  if (e.persisted && (displayed?.session || wake)) {
    lockCalendar();
    clearTimeout(timer);
  } else clearCalendar({});
});
window.addEventListener('pageshow', e => { if (e.persisted) load(wake?.focus,true,true); });
window.addEventListener('focus', foreground);
window.addEventListener('online', () => {
  $('#lockedOffline').hidden = true;
  foreground();
});
window.addEventListener('offline', () => {
  $('#lockedOffline').hidden = false;
  if (displayed?.session || wake) planRefresh(true);
});
document.addEventListener('visibilitychange', () => {
  if (document.hidden) clearTimeout(timer);
  else foreground();
});
// Maintain household access independently of provider retry intervals.
setInterval(() => { if (!loading && !document.hidden) void checkSession(); }, 30000);
load();
