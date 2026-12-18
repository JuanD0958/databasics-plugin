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
| `config [--set key=value]` | Show or set `base_url`, `timezone`, `weekly_target` |
| `login` | Interactive; the USER runs it in their own terminal |
| `projects [--weeks N]` | Project/task lines the user billed recently (read-only) |
| `select-project --project P --task T --paycode C` | Remember the user's project (stored in config, with the ids copied from a week where it was billed) |
| `create-week --date D` | Open a new week and add the project line (writes; ask first). Does nothing if the line exists |
| `week [--date D]` | Period, status, lines, hours per day (read-only) |
| `plan-hours [--date D] [--days d1,d2] [--target H]` | Spread the weekly target across days (read-only) |
| `set-hours --date D --hours H [--line N]` | Set hours for one day (default: the selected project's line) |
| `add-note --date D --text T [--line N]` | Add a daily note (see caveats) |
| `save-draft [--date D]` | Persist as draft (hold) |

## First use

1. Run `doctor`. Fix what it reports, one item at a time:
   - `base_url` missing: ask the user for their Databasics URL, then `config --set base_url=...`.
   - Not logged in: tell the user to run `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/databasics.py login` in
     their own terminal (it prompts for the password). Never ask for the password in chat and never
     pass it as an argument.
   - No project selected: run `projects`, show the list, let the user pick, then `select-project`.
     One project per user is assumed for now.
2. Ask once for the weekly target if `config` still shows the default (40) and the user's weeks differ
   (`config --set weekly_target=N`).

## Each week

1. **Pick the week.** Default to the current period (Sat-Fri) or ask. Run `week` and read `statusName`:
   New, Draft and Open are editable. **Released (submitted) and Approved are not: stop** and tell the user.
   If `configuredProjectLine` is null the week has no line for the user's project yet (a brand-new week):
   say so, ask for confirmation, then run `create-week --date D`. It opens the sheet and adds the line, with
   no hours. Run `week` again to confirm `configuredProjectLine` is set.
2. **Gather activity** for the period (user's local time):
   - **Jira / Linear:** use the Jira and Linear plugins/MCP tools already installed in the user's Claude Code
     (issues assigned to or updated by the user, status transitions, comments in the period). If neither is
     installed, say so and continue with the sources that are available.
   - **Git:** `git log --author=<user> --since --until` in the repos the user names. Ask once which repos
     and offer to remember them.
3. **Propose, don't write.** Run `plan-hours` with `--days` set to the days that have activity (or the
   user's chosen days): it spreads the weekly target evenly in 0.5h steps. Show a table per day: hours and a
   one-line note per ticket in the user's style (`KEY-123: short description`). Hours are a distribution of the
   target, not measured time; say so. Flag days with no activity instead of padding them, and ask.
4. **Wait for explicit confirmation**, then for each day: `set-hours`, then `add-note` per ticket, then one
   `save-draft`. Finish by running `week` again and show the result so the user can compare it with the UI.

## Caveats

- `create-week` adds only the user's selected project line. Other lines (e.g. a holiday code) must be added in the UI.
- `add-note` has not been exercised against the live site much; try one note first and have the user check it.
- Holidays and leave: don't log work hours on them; ask the user.
- Login modes other than username/password (SSO, 2FA) are not supported.
- This talks to an undocumented web API. If `doctor` reports unexpected fields, the site changed: stop and tell the user.
