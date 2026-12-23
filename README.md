# databasics-timesheet

A [Claude Code](https://claude.com/claude-code) plugin that drafts your weekly
Databasics timesheet from your Jira, Linear and git activity.

You review and submit. The plugin only ever writes **drafts**: there is no submit command, on purpose.

> [!WARNING]
> This talks to Databasics' web UI API, which is undocumented and was reverse-engineered. It can break
> when the site changes (`doctor` tells you when). Use it only with your own account, and check that
> automating your timesheet is acceptable where you work.

## Contents

- [What it does](#what-it-does)
- [Requirements](#requirements)
- [Install](#install)
- [Quick start](#quick-start)
- [Using it each week](#using-it-each-week)
- [Command reference](#command-reference)
- [Configuration](#configuration)
- [Staying logged in](#staying-logged-in)
- [Security and privacy](#security-and-privacy)
- [Troubleshooting](#troubleshooting)
- [Development](#development)
- [Roadmap](#roadmap)

## What it does

Ask Claude *"draft my timesheet for this week"* and the `timesheet` skill:

1. Checks that your session works and that the week is editable (New, Draft or Open).
2. Gathers your activity for the period from Jira, Linear and the git repos you list.
3. Lets you **tick the tickets to keep**, day by day, and add anything missing (a ticket key or a free-text line).
4. Proposes hours per day and one note per ticket, for example `ABC-123: Fix login redirect`.
5. Writes nothing until you confirm, then sets the hours, adds the notes and saves a draft.

Hours are a distribution of your weekly target over the days you worked, not measured time. Holidays and
leave go on their own pay-code line (such as `LV-01`), and an optional daily maximum caps any one day.

## Requirements

- Claude Code
- Python 3.9+ (standard library only, nothing to `pip install`)
- A Databasics account that signs in with username and password (SSO and 2FA are not supported yet)
- Optional: the Jira and Linear plugins in Claude Code, for activity from those tools

## Install

```text
/plugin marketplace add JuanD0958/databasics-plugin
/plugin install databasics-timesheet@databasics
```

## Quick start

Each user does this once. Nothing company-specific lives in this repository.

```bash
S="python3 <plugin dir>/scripts/databasics.py"   # inside Claude Code: ${CLAUDE_PLUGIN_ROOT}/scripts/databasics.py

$S config --set base_url=https://<host>/<tenant-path>   # the site root: copy the browser URL, drop /databasics.ext
$S login --remember       # in a separate terminal; prompts for username and password (hidden). See "Staying logged in"
$S projects               # lists the projects you billed recently
$S select-project --project <level1> --task <level3> --paycode <code>
$S doctor                 # every check should be ok
```

Optional settings: `weekly_target` (default 40), `daily_max`, `repos` and `timezone`. See
[Configuration](#configuration).

Then ask Claude to draft your timesheet.

## Using it each week

Just ask: *"draft my timesheet for this week"*. Before anything is written, Claude will:

- ask about holidays, leave and your daily maximum;
- show each day's tickets as a multi-select list, newest activity first, with **one option per ticket**.
  Tick the ones to keep; anything unticked is dropped;
- ask *"Anything missing?"* so you can add a ticket key (the title is looked up) or a free-text note;
- show a table of hours and notes per day and wait for your confirmation.

A brand-new week has no project line yet. Claude asks before running `create-week`, which opens the week and
adds your line with no hours. Weeks that are Released (submitted) or Approved are never edited.

Nothing about your ticket selection is remembered between weeks.

## Command reference

All commands print JSON. In Claude Code the skill runs them for you.

| Command | Purpose |
|---|---|
| `doctor` | Diagnose setup: config, project, session, stored credentials, API shape. Read-only |
| `config [--set key=value]` | Show or set configuration |
| `login [--remember] [--forget]` | Sign in (interactive; run it yourself). See [Staying logged in](#staying-logged-in) |
| `projects [--weeks N]` | Project/task lines you billed recently. Read-only |
| `select-project --project P --task T --paycode C` | Remember your project |
| `create-week --date D` | Open a new week and add your project line. Does nothing if it exists |
| `add-line --date D --paycode C` | Add your project/task under another pay code, e.g. `LV-01` Holiday |
| `week [--date D]` | Period, status, lines and hours per day. Read-only |
| `plan-hours [--days ...] [--holidays ...] [--holiday-hours H] [--daily-max H] [--target H]` | Spread the weekly target across days. Read-only |
| `set-hours --date D --hours H [--line N] [--paycode C]` | Set hours for one day |
| `add-note --date D --text T [--line N] [--paycode C]` | Add a daily note |
| `save-draft [--date D]` | Persist the week as a draft |

## Configuration

`~/.config/databasics/config.json` (mode 600). Environment variables win over the file.

| Key | Variable | Default |
|---|---|---|
| `base_url` | `DATABASICS_BASE_URL` | none, required |
| `timezone` | `DATABASICS_TIMEZONE` | Eastern Time label |
| `weekly_target` | `DATABASICS_WEEKLY_TARGET` | 40 |
| `daily_max` | `DATABASICS_DAILY_MAX` | no cap |
| `repos` | none (`config --set repos=/a,/b`) | none |
| `project` | `DATABASICS_PROJECT` (`level1/level3/payCode`) | set by `select-project` |

## Staying logged in

Sessions expire. Run `login --remember` once, in a **separate terminal window** (Claude Code's `!` prompt has
no interactive terminal, so `login` refuses to run there). After a successful login it stores your
credentials in `~/.config/databasics/credentials`, so an expired session renews itself.

- **The password is stored in plain text** (mode 600, outside this repository). The script ignores the file
  if other users can read it. Only do this on a machine, and under a policy, where that is acceptable.
- Plain `login` stores nothing. `login --forget` deletes the file.
- `DATABASICS_USER` and `DATABASICS_PASSWORD` environment variables take precedence over the file.
- If you rotate your password, run `login --remember` again.

## Security and privacy

- Your password is typed only at the hidden `login` prompt. It is never accepted as an argument and never
  passed through Claude. Without `--remember`, only the session cookie is kept, in `~/.cache/databasics`
  (mode 600), bound to your base URL.
- With `--remember` the password is also kept in the credentials file described above.
- An environment variable is readable by every process you start. Prefer `login --remember` over exporting
  your password.
- **Never commit captured traffic (`*.har`), cookies, `.env` files, credentials or your config.** They are in
  `.gitignore`, and `tests/` fails if a capture, a credential-looking value or a real tenant URL is tracked.
  If you capture a new flow, keep the file outside this repository.
- Only drafts are written. Submitting is always done by you in the Databasics UI.

## Troubleshooting

| Symptom | What to do |
|---|---|
| `session expired or site changed` | Run `login --remember` in a separate terminal, then `doctor`. If it still fails, the site may have changed |
| `login needs an interactive terminal` | Open a separate terminal window; the `!` prompt in Claude Code is not interactive |
| `credentials file is readable by other users` | Run the `chmod 600 <file>` command the message prints |
| `unrecognized arguments: --remember` (or another new option) | You are running an older installed version. Update the plugin |
| `The selected project has no line on this timesheet` | Run `create-week` (project line) or `add-line --paycode CODE` (other pay codes) |
| `... not found in your last N weeks` (`add-line`) | That pay code's ids are copied from a week where you billed it; raise `--weeks`, or add the line in the UI once |
| `Timesheet status is Released` | The week is submitted or approved and cannot be edited |

Notes are written to the site but `week` does not show their text, so check notes in the Databasics UI.

## Development

```bash
python3 -m unittest discover -s tests    # offline, no credentials needed
```

The tests use a fake client and never touch the network. The CLI is a single dependency-free file,
`plugins/databasics-timesheet/scripts/databasics.py`; the skill that drives it is
`plugins/databasics-timesheet/skills/timesheet/SKILL.md`.

Changes that talk to the site should be tried against a throwaway draft week first, since the API is
undocumented.

## Roadmap

- More activity sources behind one record format: Grimoire tasks (only repos you list), then meetings
  (Teams calendar).
- Use from a Grimoire custom workflow with approval stages.
- SSO and 2FA logins.
