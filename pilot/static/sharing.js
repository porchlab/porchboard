// Credentials are sent once to the same-origin server. No browser storage.
export function sharing(api, button, people) {
  const comparable = title => title.normalize('NFKC').trim().replace(/\s+/gu,' ').toLowerCase();
  const get = id => document.getElementById(id);
  const panel = get('icloud');
  const notice = get('providerStatus');
  const list = get('choices');
  const login = get('connect');
  let sequence = 0, snapshot;

  function clear() {
    sequence++;
    snapshot = undefined;
    login.reset();
    panel.inert = false;
    notice.textContent = '';
    list.replaceChildren();
    get('disconnect').hidden = get('discover').hidden = true;
    get('connectButton').disabled = true;
  }

  function render(value) {
    // A local status refresh may reveal another manager disconnected.
    // Preserve edits typed while the initial panel is still opening.
    if (snapshot && !value.connected) login.reset();
    snapshot = value;
    const selected = new Map(value.shared.map(s => [s.id,s]));
    list.replaceChildren();
    get('disconnect').hidden = get('discover').hidden = !value.connected;
    get('connectButton').disabled = false;
    get('connectButton').textContent = value.connected ? 'Reconnect iCloud' : 'Connect iCloud';
    notice.textContent = value.connected ? 'Connected · '+selected.size+' shared' : 'No account connected.';
    for (const calendar of value.calendars) {
      const share = selected.get(calendar.id);
      selected.delete(calendar.id);
      const row = document.createElement('form');
      const heading = document.createElement('strong');
      const duplicate = value.calendars.some(c => c.id !== calendar.id && comparable(c.title) === comparable(calendar.title));
      const suffix = duplicate ? ' · '+calendar.id.slice(0,10) : '';
      heading.textContent = calendar.title+' · '+calendar.id.slice(0,10)+' · '+(!calendar.readable ? 'Unavailable' : calendar.writable ? 'Can edit' : 'Read-only');
      row.append(heading);
      if (duplicate) row.append(' Same name. Rename one in Apple Calendar and list again if unsure.');
      if (calendar.readable) {
        const name = document.createElement('input');
        name.value = share?.label || Array.from(calendar.title).slice(0,80-suffix.length).join('')+suffix;
        name.maxLength = 80;
        name.required = true;
        const label = document.createElement('label');
        label.append('Household display name', name);
        const edits = document.createElement('input');
        edits.type = 'checkbox';
        edits.checked = !!calendar.editable;
        edits.disabled = !calendar.writable;
        const toggle = document.createElement('label');
        toggle.append(edits, 'Allow household edits');
        const submit = document.createElement('button');
        submit.textContent = share ? 'Update sharing' : 'Share calendar';
        const assigned = document.createElement('label');
        const member = document.createElement('select');
        member.add(new Option('Everyone',''));
        for (const person of people()) member.add(new Option(person.name,person.id));
        member.value = share?.member || '';
        assigned.append('Member for this calendar',member);
        row.append(label,assigned,toggle,submit);
        if (share?.edits && !calendar.writable) {
          row.append(' Editing is paused. Update sharing to remove the stored edit permission.');
        }
        row.onsubmit = e => {
          e.preventDefault();
          run('/'+calendar.id,'PUT',{label:name.value,edits:edits.checked,member:Number(member.value)||null});
        };
      }
      if (share) row.append(remove(share));
      list.append(row);
    }
    for (const share of selected.values()) {
      const row = document.createElement('p');
      const unmatched = value.unmatched?.includes(share.id);
      row.append(share.label+' · '+share.id.slice(0,10)+(unmatched
        ? ' · Unmatched. Retry listing. If the address changed, stop sharing this entry and select the calendar again. '
        : ' · Shared '),remove(share));
      list.append(row);
    }
  }

  function remove(share) {
    const control = button('Stop sharing', () => run('/'+share.id, 'DELETE', {}));
    control.setAttribute('aria-label','Stop sharing '+share.label+' · '+share.id.slice(0,10));
    return control;
  }

  async function run(path='', method='GET', data) {
    const token = ++sequence;
    if (method === 'DELETE' && !path) login.reset();
    panel.inert = true;
    notice.textContent = 'Checking connection…';
    try {
      if (data) data.revision = snapshot?.revision;
      const result = await api('connection'+path, method, data);
      if (token !== sequence) return;
      render(result);
    } catch (error) {
      if (token !== sequence) return;
      if (error.status === 409) {
        await run();
        if (sequence === token+1) notice.textContent = 'Sharing changed or account differs. Check sharing before retrying. Disconnect to switch accounts.';
        return;
      }
      if (error.status === 424) {
        login.reset();
        list.replaceChildren();
        if (!path && method === 'GET') {
          notice.textContent = 'Check sharing before reconnecting.';
          return;
        }
        await run();
        if (sequence === token+1) notice.textContent = 'Reconnect with a fresh app-specific password.';
        return;
      }
      notice.textContent = error.status === 400 ? 'Check the account, app-specific password format or display name.'
        : 'Could not confirm changes. Check sharing and retry.';
    } finally {
      if (token === sequence) panel.inert = false;
    }
  }

  login.onsubmit = e => {
    e.preventDefault();
    const data = {account:get('appleId').value.trim(),app_password:get('appPassword').value};
    login.reset();
    run('', 'POST', data);
  };
  get('discover').onclick = () => run('?discover=1');
  get('checkSharing').onclick = () => run();
  get('disconnect').onclick = () => {
    if (confirm('Stop sharing all calendars and remove the stored credential? Your iCloud calendars stay intact.')) run('', 'DELETE', {});
  };
  get('manage').ontoggle = () => {
    if (get('manage').open && !get('manage').hidden) run();
    else clear();
  };
  clear();
  function refreshMembers() {
    for (const field of list.querySelectorAll('select')) {
      const previous = field.value;
      field.replaceChildren(new Option('Everyone',''),...people().map(p => new Option(p.name,p.id)));
      field.value = previous;
    }
  }
  return {clear,refreshMembers};
}
