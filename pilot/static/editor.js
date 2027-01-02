import {add, focusCalendar} from './schedule.js';

// Keep the version and destination opened by the user separate from later refreshes.
const $ = selector => document.querySelector(selector);
const dialog = $('dialog');
const form = $('dialog form');
const fields = form.elements;
const alert = $('dialog [role=alert]');
alert.tabIndex = -1;
const submit = $('dialog .primary');
const allDayHint = 'All day. Choose the same date twice for a one-day event.';

// A software keyboard can shrink just the visual viewport.
function adjustDialog() {
  if (!dialog.open || !window.visualViewport) return;
  const {height,offsetTop,scale} = window.visualViewport;
  if (scale !== 1) return;
  dialog.style.maxHeight = Math.max(1,height - 16)+'px';
  // Center in the exposed region of the fixed-position layout viewport.
  dialog.style.top = offsetTop+'px';
  dialog.style.bottom = Math.max(0,innerHeight-height-offsetTop)+'px';
  const control = document.activeElement;
  if (control !== dialog && dialog.contains(control)) control.scrollIntoView({block:'nearest'});
}
window.visualViewport?.addEventListener('resize',adjustDialog);
window.visualViewport?.addEventListener('scroll',adjustDialog);

function basis(event) {
  const [start,end] = event.time_basis || [];
  if (!start || event.all_day) return '';
  return end && end !== start ? 'Start in '+start+', end in '+end : start;
}

// Calendar data uses an exclusive end. Only the form and its messages
// use the last included day. Suspended drafts already contain form values.
function displayDate(event, key) {
  if (!event.all_day) return event[key].slice(0,19);
  const date = event[key].slice(0,10);
  return key === 'end' ? add(date, -1) : date;
}

function describe(event) {
  const stamp = key => displayDate(event, key).replace(/:00$/, '').replace('T',' ');
  return event.title + ' · ' + stamp('start') + ' – ' + stamp('end')
    + (event.all_day ? ' · All day' : '') + (event.series ? ' · '+(event.recurrence || 'Series') : '')
    + (basis(event) ? ' · Saved as '+basis(event) : '')
    + (event.reason ? ' · Read-only. '+event.reason : '');
}

export function eventEditor(api, refresh, verify) {
  let active, pending;
  function close(restore = false) {
    const opener = active?.opener;
    active = pending = null;
    $('#pendingDraft').hidden = true;
    dialog.close();
    if (restore && opener) focusCalendar(opener);
    form.reset();
    for (const field of form.elements) field.disabled = false;
    fields.source.replaceChildren();
    for (const node of [alert,$('#details'),$('#comparison'),$('#scope')]) node.textContent = '';
  }

  function suspend() {
    if (!active) return;
    if (active.readOnly && !active.copyOnly) return close(true);
    // Hide the draft pending a fresh household read. Never restore an
    // unselected calendar or keep options from a previous sharing revision.
    const saved = {context:active, source:active.item?.source || fields.source.value,
      title:fields.title.value, start:fields.start.value, end:fields.end.value,
      allDay:fields.all_day.checked, weekly:fields.weekly.checked,
      message:alert.textContent, comparison:$('#comparison').textContent};
    close();
    pending = saved;
  }

  function verifySession(id) {
    const opened = active?.opened || pending?.context.opened;
    if (opened && !opened.fictional && (!id || id !== opened.session || Date.now() >= opened.expiresAt)) close();
  }

  function resume(schedule, displayed, people) {
    verifySession(displayed.session);
    // Read-only details follow the current occurrence. A draft, even one
    // retained only for copying, must keep its original values and version.
    if (active?.readOnly && !active.copyOnly && !displayed.fictional) {
      const old = active.item;
      const current = schedule.events.find(e => e.source === old.source &&
        e.uid === old.uid && e.recurrence_id === old.recurrence_id);
      if (!current) return close(true);
      active.item = current;
      const person = people.filter(p => current.member_ids.includes(p.id)).map(p => p.name).join(', ') || 'Everyone';
      $('#details').textContent = current.calendar+' · '+person+' · Read-only · '+current.title;
      fields.title.value = current.title;
      fields.all_day.checked = current.all_day;
      for (const key of ['start','end']) {
        fields[key].type = current.all_day ? 'date' : 'datetime-local';
        fields[key].value = displayDate(current, key);
      }
      alert.textContent = current.reason || 'Reopen this event to edit it.';
      explain();
    }
    if (!pending) return;
    const saved = pending;
    const calendar = schedule.calendars?.find(c => c.id === saved.source);
    if (schedule.unavailable || calendar?.stale) {
      $('#pendingDraft').hidden = false;
      return;
    }
    $('#pendingDraft').hidden = true;
    pending = null;
    if (!calendar) return;
    const {item, opened, submission, saving} = saved.context;
    const person = people.find(p => p.id === calendar.member)?.name || 'Everyone';
    const choice = {...calendar,person};
    const old = saved.context.choices.find(c => c.id === saved.source);
    const changed = saved.context.copyOnly || !calendar.editable || calendar.member !== old?.member ||
      calendar.label !== old?.label || displayed.zone !== opened.zone;
    // Revalidate sharing only. Never replace a draft's original event version.
    open(item && {...item,calendar:calendar.label},displayed,[choice],null,person);
    active.opener = saved.context.opener;
    active.submission = submission;
    active.failed = true;
    fields.source.disabled = true;
    fields.title.value = saved.title;
    fields.all_day.checked = saved.allDay;
    fields.weekly.checked = saved.weekly;
    fields.start.type = fields.end.type = saved.allDay ? 'date' : 'datetime-local';
    fields.start.value = saved.start;
    fields.end.value = saved.end;
    if (changed) {
      active.opened = opened;
      active.readOnly = active.copyOnly = true;
      $('#editorHeading').textContent = 'Copy draft';
      fields.all_day.disabled = fields.weekly.disabled = true;
      submit.hidden = $('#remove').hidden = true;
      $('#destination').hidden = true;
      $('#details').textContent = calendar.label+' · '+person+' · Draft only';
      alert.textContent = 'Calendar permissions, assignment or time zone changed. Copy your draft before closing. Original times in '+opened.zone+'.';
    } else {
      alert.textContent = saving ? 'Change unconfirmed. Check iCloud before retrying.' : saved.message;
    }
    explain();
    $('#comparison').textContent = saved.comparison;
  }

  function explain() {
    const {item, opened, choices} = active;
    const lines = [];
    $('#endLabel').textContent = fields.all_day.checked ? 'Last day (included)' : 'End';
    if (active.copyOnly) {
      $('#scope').textContent = fields.all_day.checked
        ? allDayHint
        : 'Times in '+opened.zone+'.';
      if (item?.recurrence || fields.weekly.checked) $('#scope').textContent += ' '+(item?.recurrence || 'Weekly series')+'.';
      return;
    }
    if (!opened.fictional) {
      if (!item) {
        const chosen = choices.find(c => c.id === fields.source.value);
        $('#details').textContent = chosen ? chosen.label+' · '+chosen.person : '';
      }
      lines.push('Visible to the household and anyone with access to this calendar. Times in '+opened.zone+'.');
    }
    if (item && !active.readOnly && basis(item)) lines.push('Originally saved as '+basis(item)+'.');
    if (item?.recurrence) lines.push(item.recurrence+'.');
    if (item?.series && !active.readOnly) {
      lines.push('These are the first event’s dates. Changes affect the entire series, including past events.');
    } else if (!item && fields.weekly.checked) {
      lines.push('Repeats every week starting on the selected day.');
    }
    if (fields.all_day.checked) lines.push(active.readOnly ? 'All day.' : allDayHint);
    $('#scope').textContent = lines.join(' ');
  }

  function open(item, opened, choices, filter, person) {
    if (active || (!opened.fictional && !item && !choices.length)) return;
    if (pending) {
      if (!window.confirm('Discard your hidden draft to open a different event? Check iCloud before creating another copy.')) return;
      close();
    }
    const readOnly = !!item && (!item.editor || !!item.reason);
    active = {item, opened, readOnly, choices, saving:false, opener:document.activeElement?.dataset.calendarFocus};
    const values = item?.editor || item;
    form.reset();
    const creating = !item && !opened.fictional;
    $('#destination').hidden = $('#options').hidden = !creating;
    fields.source.replaceChildren(...choices.map(c => new Option(c.label+' · '+c.person,c.id)));
    const preferred = choices.find(c => c.member === filter);
    if (preferred) fields.source.value = preferred.id;
    fields.all_day.checked = !!values?.all_day;
    $('#details').textContent = item?.calendar ? item.calendar+' · '+person+' · '+(readOnly ? 'Read-only · '+item.title : 'Editable') : '';
    $('#editorHeading').textContent = readOnly ? 'Event details' : item?.series ? 'Edit whole series' : item ? 'Edit event' : 'New event';
    fields.title.value = values?.title || '';
    for (const key of ['start','end']) {
      const field = fields[key];
      field.type = values?.all_day ? 'date' : 'datetime-local';
      field.value = values ? displayDate(values, key) : opened.focus+(key==='start'?'T09:00':'T10:00');
      field.disabled = readOnly;
    }
    fields.title.disabled = readOnly;
    submit.hidden = readOnly;
    submit.textContent = !opened.fictional && item?.series ? 'Save entire series' : 'Save';
    $('#remove').hidden = !item || readOnly || !!opened.fictional;
    $('#remove').textContent = item?.series ? 'Delete entire series' : 'Delete';
    alert.textContent = item?.reason || '';
    explain();
    dialog.showModal();
    (readOnly ? $('#editorHeading') : creating ? fields.source : fields.title).focus();
    adjustDialog();
  }

  fields.source.onchange = fields.weekly.onchange = explain;
  fields.all_day.onchange = () => {
    const all = fields.all_day.checked;
    const start = fields.start.value.slice(0,10) || active.opened.focus;
    let end = fields.end.value.slice(0,10) || start;
    if (all && end < start) end = start;
    fields.start.type = fields.end.type = all ? 'date' : 'datetime-local';
    fields.start.value = start + (all ? '' : 'T09:00');
    fields.end.value = end + (all ? '' : 'T10:00');
    explain();
  };

  async function save(deleting) {
    const context = active;
    if (!context || context.saving || context.readOnly) return;
    const {item,opened} = context;
    if (!opened.fictional && !navigator.onLine) {
      alert.textContent = 'Offline. No change sent. Retry when connected.';
      return;
    }
    if (deleting && (!item || opened.fictional || !window.confirm(
      'Delete '+(item.series ? 'the entire series' : 'this event')+' “'+item.title+'” from '+item.calendar+' in iCloud?'))) return;
    const draft = {
      session:opened.session, revision:opened.revision, timezone:opened.zone, confirm_delete:deleting
    };
    // Deletion identifies the original item, regardless of unsaved field changes.
    if (!deleting) Object.assign(draft, {
      title:fields.title.value, start:fields.start.value, end:fields.end.value,
      all_day:fields.all_day.checked, weekly:fields.weekly.checked
    });
    if (draft.all_day) {
      if (draft.end < draft.start) {
        alert.textContent = 'Choose a last day on or after the start date.';
        return;
      }
      if (draft.end.length !== 10 || draft.end >= '9998-12-31') {
        alert.textContent = 'Choose an earlier last day.';
        return;
      }
      draft.end = add(draft.end, 1);
    }
    if (item) Object.assign(draft, {source:item.source, uid:item.uid, resource:item.resource, locator:item.locator,
      version:item.version, whole_series:item.series, view_start:opened.start, view_stop:opened.stop});
    else if (!opened.fictional) {
      context.submission ??= crypto.randomUUID();
      draft.submission = context.submission;
      draft.source = fields.source.value;
    }
    context.saving = true;
    for (const field of form.elements) field.disabled = true;
    alert.textContent = opened.fictional ? 'Saving…' : 'Waiting for iCloud…';
    $('#comparison').textContent = '';
    try {
      await api('events', deleting ? 'DELETE' : item ? 'PUT' : 'POST', draft);
      if (active !== context) return;
      close();
      // A weekly editor shows the master. Return to the opened occurrence
      // when the user kept the first date of the series.
      const sameSeries = !deleting && item?.series && draft.start.slice(0,10) === item.editor.start.slice(0,10);
      const date = deleting || sameSeries ? item.start.slice(0,10) : draft.start.slice(0,10);
      await refresh(date,
        !item && !opened.fictional ? context.choices.find(c => c.id === draft.source)?.member : undefined,
        undefined, !opened.fictional);
    } catch (error) {
      if (active !== context || error.status === 401) return;
      context.failed = true;
      if (error.status === 409) {
        alert.textContent = error.message === 'Conflict' ? 'Sharing or the time zone changed. Reopen the calendar before saving.' : error.message;
        if (error.current) $('#comparison').textContent = 'Current in iCloud\n'+describe(error.current);
      } else if (error.status === 400) {
        alert.textContent = draft.all_day
          ? 'Check the title and dates. The last day can be the same as the start.'
          : 'Check the title and dates. End must follow start. Avoid times during a clock change.';
      } else if (error.status === 403) {
        alert.textContent = 'Editing is unavailable. Check calendar permissions or use Apple Calendar.';
      } else if (error.status === 507) {
        alert.textContent = 'iCloud has insufficient storage. Free space before retrying this draft.';
      } else if (error.status === 429) {
        alert.textContent = 'iCloud is busy. Retry this draft later.';
      } else if (error.status === 424) {
        alert.textContent = 'A manager needs to reconnect iCloud. Check the event before trying again.';
      } else {
        alert.textContent = 'Change unconfirmed. Keep this draft and retry when connected. Check iCloud before adding a new copy.';
      }
      alert.focus();
      alert.scrollIntoView({block:'nearest'});
      if (!opened.fictional) verify();
    } finally {
      if (active === context) {
        context.saving = false;
        for (const field of form.elements) field.disabled = false;
        // Never send an ambiguous retry to a different calendar.
        fields.source.disabled = !!context.submission;
      }
    }
  }

  function cancel() {
    if (!active || active.saving) return;
    const {failed, opened, opener} = active;
    close(true);
    if (failed) void refresh(opened.focus,undefined,opener);
  }
  $('#cancel').onclick = cancel;
  dialog.oncancel = event => { event.preventDefault(); cancel(); };
  form.onsubmit = event => { event.preventDefault(); void save(false); };
  $('#remove').onclick = () => save(true);
  return {open,close,suspend,resume,verifySession, saving:() => !!active?.saving};
}
