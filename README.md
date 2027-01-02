# PorchBoard

**[Try the live demo](https://board-demo.porchlab.app/)** · [Preview a wall display](https://board-demo.porchlab.app/#preview)

PorchBoard is a touch-friendly household calendar for a shared wall display. It puts the week’s appointments, today’s tasks and dinner plans in one place. The built-in display preview lets you compare screen sizes and orientations in a browser before choosing hardware.

This repository contains the **interactive browser demo**. It opens on a fictional household, with sample events around today and a simulated forecast. No account, calendar connection or API key is required.

## Run locally

Download [demo/index.html](demo/index.html) and open the file in a modern browser, or serve the same page locally with Git and Docker Compose v2.

```sh
git clone https://github.com/porchlab/porchboard.git
cd porchboard
docker compose up -d
```

Open [the calendar](http://127.0.0.1:8080/) or [the display preview](http://127.0.0.1:8080/#preview). Stop the local server with `docker compose down` from the same directory.

## Try the demo

- **Calendar** — Switch among Month, Week and Agenda. Tap a date to see its full schedule. Select a name to show or hide that person’s events.
- **Events** — Create a weekly appointment, assign two people and check the next week. Editing a repeating event updates the whole series.
- **Household** — Check off a task, copy a meal to another day and add an item to a shopping list.
- **Display preview** — Open Settings → Display preview. Compare landscape and portrait, then select Actual pixels to judge text size at your current browser zoom.

## How it works

The self-contained page in `demo/` includes the interface, icons, styles and sample data. A new session places sample entries around the current date in the demo’s time zone. The calendar, lists and display preview share the same in-memory household.

Edits stay in the current tab’s session storage and survive a refresh when storage is available. With storage disabled, edits last until reload. **Settings → Reset demo** restores the sample household. Use fictional details while exploring. The demo has no shared database, cross-device synchronization, live calendar access or real weather requests.

Compose serves the page through Nginx with a read-only file mount and listens on `127.0.0.1:8080`. The live site uses Cloudflare Pages Direct Upload. To refresh it, publish only the contents of `demo/` to the `board-demo` project with `index.html` at the root. No build step is needed. Pushing to GitHub alone does not update the site.

## Design goals

- Make the daily schedule readable from across a room. Keep event labels legible in both themes and use color as a secondary cue.
- Support touch and narrow screens. Every crowded day should have a way to reach the complete schedule. Small screens open in Agenda.
- Keep public examples independent of private household data. A future shared service would need authenticated access, durable storage, backups and recovery.

## Checking changes

Before publishing, test a busy six-row month, overlapping Week entries and a narrow Agenda. Try both themes and rotate the display preview. Create, edit and delete a repeating event, refresh the tab, then reset the demo and confirm that the sample data returns. Check that edits make no requests to a backend.

Use only invented names, places and routines in examples, screenshots and issue reports. Keep credentials, private deployment settings and household exports out of the repository.

## Private pilot

For a private HTTPS host, use the [installation and recovery guide](ops/README.md).
Only `demo/index.html` belongs on the public site.

From a checkout with [uv](https://docs.astral.sh/uv/) installed, run
`uv run --locked python -m pilot` and open http://127.0.0.1:8090/.
The same loopback service serves editable HTML, CSS and JavaScript from
`pilot/static/` and a JSON API from `pilot/`. Restart for Python changes,
reload for client changes. The regular app starts signed out.

For an isolated, disposable test calendar, stop the server and start it with
`uv run --locked python -m pilot --fictional`. Anyone with access to that
local process can edit its in-memory data. Use invented entries only.
This switch is server-side and never enabled by a URL or connection failure.
Only publish `demo/` to Pages. Keep configuration, secrets, databases and
exports outside this checkout, for example under `~/.local/share/porchboard/`.

The browser's `api()` reads `/api/settings`, `/api/members` and
`/api/events?start=YYYY-MM-DD&end=YYYY-MM-DD` (overlap with a half-open
household date range of up to 62 days). POST JSON to `/api/events` with
a title and local start/end timestamps in the fictional mode.

Run the checks from the repository root. Browser tests use Chromium and
disposable services. Set DEMO_URL to a local Compose URL to test that copy.

```sh
uv run --locked playwright install chromium
uv run --locked python -m pytest -q
uv run --locked ruff check pilot tests
uv run --locked ruff format --check pilot tests
```

### Household access

Run the pilot on a trusted machine. One private data directory represents one
household. Use an absolute path outside Git with mode 700, owned by the service
account. Set `PORCH_DATA` consistently for the server and all operator commands.
The default is `~/.local/share/porchboard`. Startup and the commands below
initialize an empty household in UTC and run pending SQLite migrations in order.
Follow the [encrypted backup and upgrade steps](ops/README.md#upgrade-and-rollback)
before changing releases.

```sh
uv run --locked python -m pilot invite first manager
uv run --locked python -m pilot invite second member
uv run --locked python -m pilot
# To revoke all sessions and the code for one label
uv run --locked python -m pilot revoke second
```

Use unique labels. Deliver each printed random code privately and store it like
a password. It is reusable across devices until revoked. Revoke and issue a
fresh code if lost. There is no public registration. A manager can set the
household IANA time zone, add display members and manage calendar connections.
Adding a name and color grants no access. Both roles can see shared schedules
and may edit where enabled. Only an operator grants access. Never enter Apple
credentials in the sign-in form.

Sessions expire after seven days and are checked on API access, window focus
and at 30-second intervals. Without successful verification, the browser clears private data after at most two minutes of active use. Sign out on shared devices. The local HTTP command
is for loopback development only. For a private HTTPS reverse proxy, start with
`uv run --locked python -m pilot --secure` to require Secure, host-only cookies.
Never expose the HTTP listener directly.
Device navigation and filters stay in browser memory.

### Calendar resources

`pilot/ical.py` reads one CalDAV resource at a time. Pass the original bytes,
source, resource identity, version and household zone to `Resource`. Its
`between(first, stop)` returns occurrences overlapping a half-open range of up
to 62 dates. The API and iCalendar use exclusive all-day ends. The picker
shows the last included day. Floating times follow the household.
Series edits use the original master dates in `editor`, never the displayed
occurrence dates. The adapter preserves unsupported properties when rewriting
the title or interval of a simple event or weekly master. Invitations, series
exceptions and unsupported rewrites carry a view-only reason. Keep original
payloads server-side. Only invented ICS files belong in `tests/fixtures/`.

The fictional mode uses the same mapping for its editable in-memory resources.
The private household has no provider until connected. The adapter rejects
sub-daily expansion, multiple times per day and recurrence starts more than
120 calendar years before the query end. Queries must stay within years 2–9998.
Supported filters include weekdays, monthly days and annual months.
Unsupported combinations and unreachable filters fail visibly.
The work limit is 4,096 rule candidates per resource. Simple weekly rules
with up to 4,096 occurrences can also skip nonexistent local times, up to a
hard limit of 6,400 candidates. Report unsupported calendars as
unavailable and keep the last successful range.

### Connect a private household to iCloud

Use a trusted device and a private HTTPS deployment. Sign in to PorchBoard as
a manager. Keep the public demo separate. Start with a disposable calendar.

1. Enable two-factor authentication for your Apple Account. At
   [account.apple.com](https://account.apple.com) go to **Sign-In and Security →
   App-Specific Passwords**. Generate one for PorchBoard. Follow
   [Apple’s instructions](https://support.apple.com/en-us/102654) for setup and revocation.
2. In **Household settings → iCloud calendars**, enter the Apple Account email
   and the generated app-specific password. Never use the primary password.
   Decline any browser prompt to save it. Select **Connect iCloud**.
3. Nothing is shared until you choose **Share calendar**. Pick a household
   display name and explicitly allow edits if desired. The server uses the
   account principal and collection path as identity, so changing a title
   does not move sharing to a different calendar. Only event collections
   are listed. Missing write privileges mean read-only. A saved edit preference
   can become effective again when the provider restores write access.
4. **List iCloud calendars** checks current permissions. **Check sharing**
   shows saved selections even during an outage. **Stop sharing** removes a
   selection. Reconnect the same account with a fresh app-specific password
   to preserve selections. Disconnect before switching accounts.
5. **Disconnect** removes the stored credential and selections locally.
   Stop sharing and disconnect never delete provider events. To revoke a
   credential at Apple, return to **App-Specific Passwords** and remove the
   entry for PorchBoard. Revoke unused passwords there after rotation too.

The server performs [CalDAV discovery](https://www.rfc-editor.org/rfc/rfc4791#section-6.2.1)
over verified HTTPS. The account email and app-specific password are encrypted
together in SQLite using Fernet. Protect the private data directory (0700) and
its separate server key file `provider.key` (0600). Anyone with both files can
recover the credential. Keep them out of source control, web roots and shared
folders. Disable request body logging, debugging and credential capture in
proxies and monitoring tools. The browser uses no persistent calendar or
provider credential storage. Use the tests' simulated provider for development.

### Read the household schedule

Choose an optional member when sharing a calendar. Use **Everyone** to clear
the member filter. Month covers six full weeks, Week shows seven days and
Agenda shows fourteen. **Next seven days** follows today in the household time
zone even while browsing another month. **Refresh** checks live permissions
and requests the visible and upcoming ranges from selected calendars. Times
beside **Last synced** use the browser's local zone.

On a phone the calendar opens in Agenda. Switch views with **View**.
In Month, the number beside a date counts matching appointments. Choose a
date to open the full schedule, including overlaps. Use **Today** to jump
back. On a keyboard, Tab to a date and use the arrow keys, Home or End
within the displayed period. Enter opens that day. Escape cancels a draft.
**Dark mode** starts with the device preference and can be changed for the
current page.

Check the destination and member under **Calendar** before saving. Member
filters change what you see, never who can read the event. The form scrolls
when space is limited. A successful edit opens Agenda for the affected day.
For a weekly series, changing the first date takes you to the new first
occurrence. Other edits return to the occurrence you opened.

Complete responses replace the corresponding days per calendar. PorchBoard
uses collection, resource, UID, recurrence identity and ETag to reconcile
changes. The server stores mapped events and sync times in the private household
database. A temporary or partial response leaves previous results marked stale
and read-only. Incomplete means some dates have no successful result yet.
Revoked credentials, removed collections and lost read access hide affected
events. Stop sharing or disconnect to remove the corresponding cached records.
Switching the household time zone clears cached local times.

When upgrading, use **List iCloud calendars** to verify sharing. Older records
store only a fingerprint of the calendar address. If the provider changed its
spelling before the first upgrade sync, a previously selected calendar may
appear as **Unmatched**. Retry discovery. If it remains unmatched, verify the
calendar in Apple Calendar, stop sharing the unmatched entry, and explicitly
share the correct calendar again. PorchBoard never links by title alone.

### Edit a connected calendar

Both household roles can use **Add event** when a shared calendar allows
edits and the latest provider check confirms access. Choose the destination
and check its household label and member mapping. Everyone in the household
and anyone with access to that calendar can see the result. The manager's
member mapping is local to PorchBoard. Changing it sends no invitation.

Enter times in the displayed household zone. For an all-day event, choose
the first day and **Last day (included)**. Monday through Wednesday covers
three days. For one day, choose the same date in both fields.
**Repeat weekly** creates a weekly
series. Editing an occurrence opens the series master. Saving or deleting
affects the whole series, including past dates. Use Apple Calendar for
individual exceptions, invitations, calendar moves and other view-only items.

PorchBoard checks live access and uses
[conditional CalDAV requests](https://www.rfc-editor.org/rfc/rfc4791.html#section-5.3.2).
A create has a stable submission identifier, UID and destination through
retries. SQLite retains opaque submission, calendar and generated event IDs
across deselection to prevent duplicate retries. It stores no pending draft or
write queue. A temporary session lock hides the draft until the same session
and calendar access are verified again.
Updates and deletes require the original strong ETag. PorchBoard reads the
provider object before rewriting it and checks the resulting event after PUT.
Delete requires explicit confirmation and a successful provider response.

If a change conflicts, compare the iCloud details with the open draft.
Keep a private copy of the changes you want before cancelling and reopening
the latest version. Retry an unconfirmed create from the same open form.
If the event has moved or is missing after an ambiguous attempt, PorchBoard
will only check the original destination. It never automatically repeats
the create. Check Apple Calendar for moves or deletions before starting
another create. Drafts are held in memory.
Closing the page, losing household access or signing out clears them.

### Refresh across devices

The pilot target is **60 seconds** from a confirmed PorchBoard change, or
from a change becoming readable through CalDAV, to the updated schedule and
upcoming list in another active browser. This assumes a visible, online tab
with a responsive household server and provider. Apple Calendar's own upload
and fetch schedules are outside this interval.

A healthy view checks the current range and upcoming week 20 seconds after
each refresh finishes. Returning to the foreground or coming back online
requests a fresh check immediately. A temporary failure displays a warning
and retries after 5, 10, 20, 40 and then 60 seconds. A successful read resets
the delay. Use **Refresh** to check sooner. If iCloud access has expired, a
manager can open connection settings to reconnect the account. The pilot
keeps checking household authorization separately.

Keep the tab open while editing. The selected day, view, filter and draft
stay local during refresh. A background change never silently replaces a
draft's original version. A save while offline is blocked. After reconnecting,
review the draft and submit it yourself. There is no background write queue.
A temporary lock hides household data and only resumes a draft after verifying
the same session and calendar access. Sign-out clears the view and stops
refreshes. Run the simulated two-browser scenarios with
`uv run --locked python -m pytest tests/test_refresh.py`. Before daily use,
complete the [real-device sync checklist](ops/device-checklist.md) using
disposable calendars and separate browser sessions.
