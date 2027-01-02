// UTC here is just arithmetic on ISO calendar dates. Instants use household time.
export const day = iso => new Date(iso + 'T00:00:00Z');
export const add = (iso, n) => new Date(+day(iso) + 86400000*n).toISOString().slice(0,10);

// All calendar strings are text, including provider-supplied titles.
function text(tag, value, style = '') {
  const node = document.createElement(tag);
  node.className = style;
  node.textContent = value;
  return node;
}

export function showAppointment(control, item, time, person) {
  const readOnly = !item.editor || item.reason;
  const details = [item.calendar, person].filter(Boolean).join(' · ');
  const stamp = [time, item.series && 'Repeats', readOnly && 'Read-only'].filter(Boolean).join(' · ');
  control.append(text('span',stamp,'stamp'), ' ', text('strong',item.title || 'Untitled'),
    ' ', text('small',details));
}

export function showDate(link, date, label, count, today, month, spillover) {
  const events = count === 1 ? '1 event' : count+' events';
  const day = today ? 'Today · '+label : label;
  link.setAttribute('aria-label',day+', '+events+'. Open full schedule');
  if (today) link.setAttribute('aria-current','date');
  if (month) {
    const number = text('span',Number(date.slice(8)));
    if (spillover) number.prepend(text('small',spillover+' '));
    link.append(number);
    if (count) link.append(text('small',count,'count'));
  } else {
    link.append(text('span',day));
    if (count) link.append(text('small',events));
  }
}

// Narrow Month hides appointment buttons. Their date stays usable after rotation.
export function focusCalendar(key, preventScroll = false) {
  const match = Array.from(document.querySelectorAll('[data-calendar-focus]'))
    .find(node => node.dataset.calendarFocus === key);
  const available = node => node?.getClientRects().length && !node.disabled && !node.closest('[inert]');
  const date = match?.closest('section')?.querySelector('.date');
  const target = available(match) ? match : available(date) ? date : document.querySelector('#view');
  target.focus({preventScroll});
  if (!preventScroll) target.scrollIntoView({block:'nearest',inline:'nearest'});
}

export function setupSchedule() {
  const theme = document.querySelector('#theme');
  function dark(mode) {
    document.documentElement.dataset.theme = mode ? 'dark' : 'light';
    theme.setAttribute('aria-pressed',String(mode));
  }
  dark(matchMedia('(prefers-color-scheme: dark)').matches);
  theme.onclick = () => dark(theme.getAttribute('aria-pressed') !== 'true');

  const days = document.querySelector('#days');
  days.addEventListener('keydown', e => {
    if (!e.target.matches('.date') || e.altKey || e.ctrlKey || e.metaKey) return;
    const dates = Array.from(days.querySelectorAll('.date'));
    const i = dates.indexOf(e.target);
    const step = days.classList.contains('month') ? 7 : 1;
    const index = {ArrowRight:i+1, ArrowLeft:i-1, ArrowDown:i+step, ArrowUp:i-step,
      Home:0, End:dates.length-1}[e.key];
    if (!Number.isInteger(index)) return;
    e.preventDefault();
    dates[index]?.focus();
  });
}
