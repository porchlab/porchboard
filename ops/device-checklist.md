# Two-way calendar check

**Status · Real-device checks in progress.** A simulated provider or browser
viewport cannot supply this evidence. Start with the
[private installation](README.md) and use the approved pilot release.
Keep a private copy of the [blank worksheet](device-results.csv) outside
the checkout. Each of its 51 cases starts as Pending.

## Prepare three clients

- [ ] Sign in on a physical phone browser and a computer browser using
  independent sessions. Have Apple Calendar available as a third client.
  Record the device classes, browser and OS families and versions, Apple
  Calendar version, release commit and fetch policy. Use matching local
  time zones and synchronized clocks. Record only offsets in the summary.
- [ ] Get permission for three disposable calendars with invented entries.
  Use a writable test calendar, a separate calendar shared read-only with
  the pilot account, and a third calendar deliberately left unselected.
  The read-only source needs a separate authorized owner to seed it.
  Keep real schedules out of view. Confirm only the first two are shared
  with PorchBoard, and that only the first has edits enabled.
- [ ] Clear filters with **Everyone** and choose dates within the next
  seven days for the main tests. Keep both receiving browsers visible,
  online and awake. Use separate screens or visible windows as needed.
  Check the right time zone and the correct destination before every save.
  Use distinct invented titles for each run. Never invite attendees.

## Time and score each row

1. Check the starting state in all three clients. Start timing at the
   originating client's confirmation. Record seconds until **each** client
   shows the correct state without a manual refresh, including the original
   client. Check Agenda and the upcoming list where applicable. Use the
   later time if they differ. Before continuing check Week, Month, the
   previous slot and any spillover dates. For each client record the copy
   count per expected occurrence and whether local dates and times match.
   Expect one copy after creation, one in the new slot and zero in the old
   slot after a move, and zero after deletion. Count a spanning event once.

   **Open drafts take priority.** Keep the phone editor open from C2
   through C3 and N2 through N5. Keep any uncertain computer draft open
   through reconciliation in N7. Continue timing unobstructed clients.
   Record draft, connection and conflict messages as they appear. Defer
   hidden schedule checks on the editing client until after verifying
   the winner, the retained draft and the response to submission. Then
   dismiss the draft and check all views and counts. Record time from
   dismissal separately. Mark obscured automatic timings Unverified,
   never Pass or Fail from the time spent editing. Repeat the remote
   change with the receiver unobstructed on a separate row to measure
   refresh. Preserve the original observations.
2. Apply the [60-second browser target](../README.md#refresh-across-devices)
   to active receiving browsers. Start at confirmed PorchBoard save or
   CalDAV readability for an Apple-originated change. Record Apple Calendar
   lag separately. Use the same stopwatch origin for every observation.
   For Apple changes, record the **earliest** proof the same change was
   readable, in `readable_by_s`. Use the minimum of any independent
   CalDAV read and the first successful automatic observation on **either**
   receiving browser, even if only one browser has updated and no other
   provider reading exists. Use the first fresh view for this bound and
   the final convergence time for each client's elapsed seconds. Do not
   infer a deletion from a blank, filtered, incomplete or stale view.

   For each active receiver, mark **Fail** if its elapsed time minus this
   earliest proof exceeds 60 seconds. A phone update or a provider read
   at 10 seconds and a computer update at 80 seconds prove a delay of at
   least 70 seconds. A total trip of 60 seconds or less proves a pass.
   For longer trips with no definite failure, use a known provider start
   to score the result if available. Otherwise mark **Unverified**.
   A late observation by itself cannot prove a pass.
   Never copy credentials, provider URLs or response bodies into a sheet.
3. Use Pass, Fail, Unverified or N/A for browser targets. Reserve N/A for
   local actions and checks outside the online target. Measure wake and
   recovery separately from the moment the client is active and online.
   Record delays even for failed rows. Use a timeout marker if a client
   never converges. For multi-item cases use one copy of the row per
   item, keeping only anonymous suffixes. Time automatic convergence
   only for items in the visible range at the start. For occurrences
   outside that range, navigate after timing and check counts and dates
   only. Mark those timing targets N/A. To time a distant occurrence,
   repeat the change with its range already visible on a separate row.
   For no-change checks, confirm the original counts and dates on
   every client.
4. Mark a case Pass only after all applicable checks pass. Record Fail
   for wrong content, permissions, a missed target or missing safeguards.
   Mark unrun or inconclusive cases Pending and state what is missing.
   Stop on any unexpected write, data loss or exposure. Verify the
   provider state before any retry. File a defect with a fictional
   reproduction and link the fix and separate retest result to the row.

## Run the worksheet in order

- [ ] **TF / TR** — Create on the phone, reschedule on the computer,
  delete in Apple Calendar. Reverse with an Apple Calendar create,
  computer reschedule and phone delete. Cross midnight on the timed event.
- [ ] **AF / AR** — Repeat both directions for a two-day all-day entry.
  For Monday and Tuesday, choose Monday as **Start** and Tuesday as
  **Last day (included)** in PorchBoard. Reopen the event before moving
  it and verify the same two dates. Check for shifted or extra days on
  each client after each save. Record the release for each run. Repeat
  any earlier tests that used the first excluded date as the end.
- [ ] **WF / WR** — Repeat both directions with a simple weekly series.
  Edit the whole series before adding exceptions. Check at least three
  occurrences, including one beyond the initial view. Where applicable,
  check the intended wall time across a daylight-saving transition.
  Verify that deleting the series removes every tested occurrence.
- [ ] **X / Y** — Start separate weekly series on the phone and in Apple
  Calendar. In Apple Calendar move only one occurrence to another day.
  Check both browsers for the moved instance, an empty original slot
  and unchanged neighbors. Reschedule it again and delete just that
  occurrence in X. In Y verify both browsers explain why the series is
  view-only, with no Save or Delete. Manage exceptions in Apple Calendar.
  Delete the remaining test series there and check all three clients.
- [ ] **P** — Have the authorized owner add an invented read-only item.
  Verify its label, date and absence of mutation controls on both browsers,
  including after reopening and filtering. Confirm it is absent from new
  event destinations and unchanged in Apple Calendar. Reset **Everyone**
  on both browsers after filtering and verify it stays selected through
  P4–P6, including each view and the upcoming list. Change an item on
  the unselected calendar in Apple Calendar. Confirm the new version via
  a fresh provider read in a separate authorized calendar client, outside
  PorchBoard. Never select the hidden source in the pilot. If confirmation
  is unavailable, leave the privacy result Pending. Next add an invented
  marker on the selected writable calendar in Apple Calendar in the same
  date range. In **each** browser wait for the marker to appear
  automatically and check that every
  selected source has a newer successful sync with no stale or incomplete
  warning. Record the marker's timing and count on a separate copy of P4.
  Only then score P5 and P6. The hidden event must be absent from Agenda,
  Week, Month and upcoming events, and its calendar absent from the
  destination list. Any exposure, even transient, is a failure. Delete
  only the approved marker and verify its removal on all three clients.
- [ ] **C** — Open the same version in both browsers. Save the computer
  edit first. Submit a different stale phone draft. Check the conflict,
  preserved draft, winner on every client and no duplicate. Discard the
  losing draft and clean up the disposable entry.
- [ ] **S** — Create two entries. Sleep the phone, move one on the computer
  and delete the other in Apple Calendar. Check the active clients after
  each operation. Mark the sleeping client Pending until wake. Verify both
  outcomes after waking, including the original slots and upcoming list.
- [ ] **N** — Open a phone draft and disconnect the phone. Check the offline
  warning and that Save never reports success. Move the event in Apple
  Calendar. Reconnect, confirm the draft survived and submit the stale
  version. Verify a conflict and the unchanged remote winner. On the
  computer interrupt connectivity during a separate save. If delivery
  was uncertain, check Apple Calendar before retrying. Record whether
  the edit committed, the warning shown, any duplicate and recovery
  time. Repeat the interruption if the save had already finished.
  Verify one consistent final version on all three clients.

## Report without household details

Clean up only the approved disposable entries, including controls with
their owner's help. Check all clients after cleanup. Keep raw notes,
calendar exports, screenshots, logs, hostnames, account details and event
identifiers private. Share only device classes and software versions,
anonymous case codes, seconds, counts, date checks, outcomes, defects and
retests. Record any blocked cases explicitly. Keep the issue open until
the required real-client checks are complete. Resolve and retest every
privacy or data-loss defect before starting the daily household trial.
