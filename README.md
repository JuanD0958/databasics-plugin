# databasics-plugin

A [Claude Code](https://claude.com/claude-code) plugin that drafts your weekly Databasics
timesheet from your Jira, Linear and git activity. It works on its own; it can also be driven from a
Grimoire workflow later.

**Drafts only.** There is no submit command, on purpose. You review the draft in the Databasics UI and
submit it yourself.

> This talks to Databasics' web UI API, which is undocumented and was reverse-engineered. It can break
> when the site changes. `doctor` tells you when that happens. Use it only with your own account.

## Install

```text
/plugin marketplace add JuanD0958/databasics-plugin
/plugin install databasics-timesheet@databasics
```

Requires Python 3.9+ (standard library only, nothing to `pip install`).

## First-time setup

Each user does this once. Nothing company-specific lives in this repository.

```bash
S="python3 <plugin dir>/scripts/databasics.py"     # inside Claude Code: ${CLAUDE_PLUGIN_ROOT}/scripts/databasics.py
$S config --set base_url=https://<host>/<tenant-path>   # the site root, without a page name: copy the browser URL and drop /databasics.ext
$S config --set timezone="(GMT-05:00) Eastern Time (US & Canada)"   # optional, label as shown at login
$S config --set weekly_target=40                         # optional, default 40
$S login                  # prompts for username and password (hidden); run it yourself
$S projects               # lists the projects you billed recently
$S select-project --project <level1> --task <level3> --paycode <code>
$S doctor                 # everything should be ok
$S create-week --date <any day of a new week>   # opens the week and adds your project line (new weeks only)
```

Then ask Claude: *"draft my timesheet for this week"* (the `timesheet` skill takes over).

## How hours are chosen

The weekly target is spread evenly over the days you worked, in 0.5h steps (`plan-hours`). It is a
distribution of your target, not measured time. Claude proposes the table and writes nothing until you
confirm.

## Configuration

`~/.config/databasics/config.json` (mode 600). Environment variables win over the file:

| Key | Variable | Default |
|---|---|---|
| `base_url` | `DATABASICS_BASE_URL` | none, required |
| `timezone` | `DATABASICS_TIMEZONE` | Eastern Time label |
| `weekly_target` | `DATABASICS_WEEKLY_TARGET` | 40 |
| `project` | `DATABASICS_PROJECT` (`level1/level3/payCode`) | set by `select-project` |

## Security

- Your password is only typed into `login` (hidden prompt). It is never stored, logged or accepted as an
  argument. Only the session cookie is kept, in `~/.cache/databasics` (mode 600), bound to the base URL.
- `DATABASICS_USER`/`DATABASICS_PASSWORD` enable silent re-login, but an environment variable is readable
  by every process you start. Prefer `login`.
- **Never commit captured traffic (`*.har`), cookies, `.env` files or your config.** They are in
  `.gitignore`, and `tests/` fails if a capture, a credential-looking value or a real tenant URL is
  tracked. If you capture a new flow, keep the file outside this repository.
- SSO/2FA logins are not supported yet.

## Development

```bash
python3 -m unittest discover -s tests    # offline, no credentials needed
```

## Roadmap

- More activity sources behind one record format: Grimoire tasks (only repos you list), then meetings
  (Teams calendar).
- Adding lines other than your project's (e.g. holiday codes) from the CLI.
- Use from a Grimoire custom workflow with approval stages.
