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
