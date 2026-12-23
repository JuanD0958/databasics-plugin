---
name: timesheet
description: Draft the user's weekly Databasics timesheet from their Jira, Linear and git activity. Use when the user asks to fill, draft, review or update their timesheet / hours for a week.
---

# Weekly Databasics timesheet

Drafts only. **Never submit**: there is no submit command on purpose. The user reviews the
draft in the Databasics UI and submits themselves.

CLI: `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/databasics.py <command>` (JSON output)

| Command | Purpose |
|---|---|
| `doctor` | Diagnose setup (config, project, session, API shape). Read-only |
| `config [--set key=value]` | Show or set `base_url`, `timezone`, `weekly_target`, `daily_max` (max hours per work day), `repos` (comma-separated git repo paths) |
| `login` | Interactive; the USER runs it in their own terminal |
| `projects [--weeks N]` | Project/task lines the user billed recently (read-only) |
| `select-project --project P --task T --paycode C` | Remember the user's project (stored in config, with the ids copied from a week where it was billed) |
| `create-week --date D` | Open a new week and add the project line (writes; ask first). Does nothing if the line exists |
| `week [--date D]` | Period, status, lines, hours per day (read-only) |
| `add-line --date D --paycode C` | Add the selected project/task under another pay code, e.g. `LV-01` Holiday (writes; ask first). Keeps the saved project. Does nothing if the line exists |
| `plan-hours [--date D] [--days d1,d2] [--target H] [--holidays d1,d2] [--holiday-hours H] [--daily-max H]` | Spread the weekly target across work days; holidays are reserved first and the daily cap is enforced (read-only) |
| `set-hours --date D --hours H [--line N] [--paycode C]` | Set hours for one day (default: the selected project's line; `--paycode LV-01` targets that pay code's line) |
| `add-note --date D --text T [--line N] [--paycode C]` | Add a daily note (see caveats) |
| `save-draft [--date D]` | Persist as draft (hold) |

## First use

1. Run `doctor`. Fix what it reports, one item at a time:
   - `base_url` missing: ask the user for their Databasics URL, then `config --set base_url=...`.
   - Not logged in (or the session expired and no stored credentials exist): tell the user to open a
     **separate terminal window** (the `!` prompt inside Claude Code has no interactive terminal, so `login`
     refuses to run there) and run `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/databasics.py login --remember`.
     It prompts for the password (hidden). `--remember` stores the credentials in
     `~/.config/databasics/credentials` (plain text, mode 600, outside any repo) so later expired sessions
     re-login silently; `login --forget` deletes it. Offer `--remember`, explain that it stores the password
     in plain text on this machine, and let the user decide: plain `login` stores nothing. Never ask for the
     password in chat, never write the file yourself, and never pass the password as an argument.
   - No project selected: run `projects`, show the list, let the user pick, then `select-project`.
     One project per user is assumed for now.
2. Ask once for the weekly target if `config` still shows the default (40) and the user's weeks differ
   (`config --set weekly_target=N`), and for the maximum hours on a single day if they have one
   (`config --set daily_max=N`). Ask once which git repos to scan and store them (`config --set repos=/a,/b`).

## Each week

0. **Run `doctor` first.** Fix an expired session before gathering anything. `silent re-login available`
   tells you whether an expired session will renew itself; if it reports a permissions problem, give the user
   the `chmod 600` command it prints.
1. **Pick the week.** Default to the current period (Sat-Fri) or ask. Run `week` and read `statusName`:
   New, Draft and Open are editable. **Released (submitted) and Approved are not: stop** and tell the user.
   If `configuredProjectLine` is null the week has no line for the user's project yet (a brand-new week):
   say so, ask for confirmation, then run `create-week --date D`. It opens the sheet and adds the line, with
   no hours. Run `week` again to confirm `configuredProjectLine` is set.
2. **Gather activity** for the period (user's local time):
   - **Jira / Linear:** use the Jira and Linear plugins/MCP tools already installed in the user's Claude Code
     (issues assigned to or updated by the user, status transitions, comments in the period). If neither is
     installed, say so and continue with the sources that are available.
   - **Git:** `git log --author=<user email> --since --until` in the repos from `config` (`repos`), asking if
     none are stored. Match the author by the user's own email (`git config user.email`): a name like `Juan`
     also matches teammates. Say which configured repos are missing locally instead of skipping them silently.
   - Source quirks: Jira timestamps are UTC, so evening activity can belong to the previous local day; the
     `commenter` JQL field may not exist on the site (use `assignee`, `reporter`, `status changed BY`); Linear
     date filters take `{"$after": "YYYY-MM-DD"}`.
3. **Ask about holidays, leave and the daily cap first.** Holiday/leave days are booked on their own pay-code
   line (e.g. `LV-01`), not as work hours. Don't offer tickets for holiday days.
4. **Let the user pick the tickets.** The gathered list is a candidate list, not the timesheet.
   - **Bucket by day:** put each ticket (Jira, Linear) or commit group (git) on the day of its last activity in the
     user's timezone, dropping anything outside the period. One ticket = one option; don't group related tickets.
   - **Ask per day with `AskUserQuestion`, multi-select, tick to keep:** a ticket the user doesn't tick is dropped.
     Max 4 options per question and 4 questions per call (16 tickets per call): split a day into groups of 4,
     newest activity first, and use more calls for more tickets. Header: the day and part, e.g. `Wed 12-23 2/3`.
     Option label: `KEY short title`; description: full title and status. The automatic "Other" field is a
     valid way to add a ticket key or note on the spot.
   - **Then ask "Anything missing?"** (options: `Nothing to add` / `Add tickets or notes`). If adding, take either
     a ticket key plus a day (look the title up in Jira or Linear; if it isn't found, ask before using the key
     as typed) or a free-text line plus a day (use it as the note exactly as written, no key). Repeat until the
     user says they are done.
   - **Empty days:** if a planned work day ends up with no tickets, say so and ask whether to leave it blank or
     move hours to other days. Don't pad it.
5. **Propose, don't write.** Run `plan-hours` with `--days` set to the days that have selected items (or the
   user's chosen days), plus `--holidays` and `--holiday-hours` when there are holidays: it reserves the holiday
   hours, then spreads the rest evenly in 0.5h steps within `daily_max`. If it errors because the cap can't be
   met, tell the user and ask (more days, or a different target) rather than overriding the cap. Show a table per
   day: hours and one note per selected item in the user's style (`KEY-123: short description`). Hours are a
   distribution of the target, not measured time; say so.
6. **Wait for explicit confirmation**, then for each day: `set-hours`, then `add-note` per selected item (each
   item is its own note), then one `save-draft`. For holidays: `add-line --paycode LV-01` (ask first), then
   `set-hours --paycode LV-01` and `add-note --paycode LV-01 --text Holiday` per day. Never switch the saved
   project with `select-project` as a workaround. Finish by running `week` again and show the result so the
   user can compare it with the UI. Nothing about the selection is stored: each week starts from a fresh list.

## Caveats

- `create-week` adds only the user's selected project line; use `add-line --paycode` for other pay codes. `add-line`
  can only copy ids from a week where that pay code was billed in the last `--weeks`; if not found, the user adds
  the line in the UI.
- `add-note` works against the live site, but `week` does not show note text (the API rows carry none; `notesFlag`
  is not reliable). Try one note first and have the user check the UI; say plainly that notes can't be verified
  from the CLI.
- Holidays and leave: don't log work hours on them; ask the user.
- Login modes other than username/password (SSO, 2FA) are not supported, so silent re-login can't work for them.
- A stored password that stops working (rotated) makes silent re-login fail: ask the user to run `login --remember` again.
- This talks to an undocumented web API. If `doctor` reports unexpected fields, the site changed: stop and tell the user.
