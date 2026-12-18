#!/usr/bin/env python3
"""Databasics timesheet client (reverse-engineered from the web UI). Python 3.9+, stdlib only.

Setup (once, in your own terminal):
  databasics.py config --set base_url=https://<host>/<tenant-path>
  databasics.py login                      # prompts for the password (hidden input)
  databasics.py projects                   # list the projects you billed recently
  databasics.py select-project --project P --task T --paycode C

Only the session cookie is stored (~/.cache/databasics, mode 600); the password is never written
to disk. All output is JSON on stdout. Writes only ever create or modify DRAFT data: there is
deliberately no submit command.

Configuration lives in ~/.config/databasics/config.json (override the path with
DATABASICS_CONFIG). Each key can also come from an environment variable, which wins:
  base_url       DATABASICS_BASE_URL        required, no default
  timezone       DATABASICS_TIMEZONE        label sent at login (default: Eastern Time)
  weekly_target  DATABASICS_WEEKLY_TARGET   hours per week (default 40)
  project        DATABASICS_PROJECT         "<level1Id>/<level3Id>/<payCodeId>"
DATABASICS_USER / DATABASICS_PASSWORD, if both set, allow silent re-login. Prefer `login`: an
environment variable is readable by every process you start.
"""
import argparse, base64, datetime as dt, getpass, http.cookiejar, json, os, re
import sys, time, urllib.error, urllib.parse, urllib.request, uuid

URI_SAFE = "-_.!~*'()"  # characters JavaScript's encodeURIComponent leaves alone
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0 Safari/537.36")
DEFAULT_TZ = "(GMT-05:00) Eastern Time (US & Canada)"
EDITABLE = ("H", "N", "O")  # Draft, New, Open: not yet submitted. R (Released) and A (Approved) are not.
STATUS_NAMES = {"N": "New", "H": "Draft", "O": "Open", "R": "Released (submitted)", "A": "Approved"}
CONFIG_KEYS = ("base_url", "timezone", "weekly_target", "project")


def die(msg, code=1):
    print(json.dumps({"error": msg}))
    sys.exit(code)


# -- configuration -------------------------------------------------------
def config_path():
    return os.environ.get("DATABASICS_CONFIG") or os.path.expanduser("~/.config/databasics/config.json")


def state_dir():
    return os.environ.get("DATABASICS_STATE_DIR") or os.path.expanduser("~/.cache/databasics")


def load_config(path=None):
    try:
        with open(path or config_path()) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_config(cfg, path=None):
    path = path or config_path()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f, indent=1)


def parse_project(value):
    """'level1/level3/payCode' -> dict, or None if malformed."""
    parts = str(value).split("/")
    if len(parts) != 3 or not all(parts):
        return None
    return {"level1Id": parts[0], "level3Id": parts[1],"payCodeId": parts[2]}


def normalize_base_url(url):
    """Accept what people paste from the browser: drop the query, fragment, trailing slash and the
    login page itself (`/databasics.ext`), leaving `https://<host>/<tenant-path>`."""
    url = (url or "").strip()
    parts = urllib.parse.urlsplit(url)
    path = re.sub(r"/databasics\.ext$", "", parts.path.rstrip("/"))
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return url.rstrip("/")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", "")).rstrip("/")


def settings(cfg=None):
    """Effective settings: environment beats the config file beats defaults."""
    cfg = load_config() if cfg is None else cfg
    env = os.environ.get
    project = parse_project(env("DATABASICS_PROJECT")) if env("DATABASICS_PROJECT") else cfg.get("project")
    try:
        target = float(env("DATABASICS_WEEKLY_TARGET") or cfg.get("weekly_target") or 40)
    except ValueError:
        target = 40.0
    return {
        "base_url": normalize_base_url(env("DATABASICS_BASE_URL") or cfg.get("base_url") or ""),
        "timezone": env("DATABASICS_TIMEZONE") or cfg.get("timezone") or DEFAULT_TZ,
        "weekly_target": target,
        "project": project,
    }


def require_base_url():
    base = settings()["base_url"]
    if not base:
        die("base_url is not configured. Run: databasics.py config --set base_url=https://<host>/<tenant-path> "
            "(or set DATABASICS_BASE_URL)")
    return base


def env_creds():
    u, p = os.environ.get("DATABASICS_USER"), os.environ.get("DATABASICS_PASSWORD")
    return (u, p) if u and p else None


# -- request encoding (port of the web app) -------------------------------
def _i32(x):
    x &= 0xFFFFFFFF
    return x - 2**32 if x >= 2**31 else x


def _crc_table():
    t = []
    for i in range(256):
        k = i
        for _ in range(8):
            k = _i32((k >> 1) ^ 3988292384) if k & 1 else (k >> 1)
        t.append(k)
    return t


_T = _crc_table()


def checksum(s):
    """Port of the web app's JS checksum() incl. its signed-int32 `>>` semantics.
    The server rejects bodies whose te_serial_num doesn't match (HTTP 500)."""
    b = 4294967295
    for ch in s:
        code = ord(ch)
        units = (code & 255, code >> 8) if code > 255 else (code,)
        for u in units:
            b = _i32(_i32(b) >> 8) ^ _T[(_i32(b) & 255) ^ u]
    return _i32(b ^ 4294967295)


def encode_body(params):
    """Browser-compatible body: querystring (+checksum) -> custom Base64 (+ -> *, / -> -)."""
    inner = "&".join(f"{k}={urllib.parse.quote(str(v), safe=URI_SAFE)}" for k, v in params)
    inner += f"&te_serial_num={checksum(inner)}"
    b64 = base64.b64encode(inner.encode()).decode().replace("+", "*").replace("/", "-")
    return urllib.parse.urlencode({"te_ec_queryId": b64}, safe="*-=").encode()


# -- client ----------------------------------------------------------------
class Client:
    def __init__(self):
        self.base = require_base_url()
        self.tz = settings()["timezone"]
        self.dir = state_dir()
        self.cookies_path = os.path.join(self.dir, "cookies.txt")
        self.state_path = os.path.join(self.dir, "state.json")
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        self.jar = http.cookiejar.MozillaCookieJar(self.cookies_path)
        if os.path.exists(self.cookies_path):
            try:
                self.jar.load(ignore_discard=True, ignore_expires=True)
            except Exception:
                pass
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.state = {}
        if os.path.exists(self.state_path):
            try:
                with open(self.state_path) as f:
                    self.state = json.load(f)
            except Exception:
                self.state = {}
        # A session is bound to the base URL; never reuse one issued for another tenant/host.
        if self.state.get("base") and self.state["base"] != self.base:
            self.state = {}
            self.jar.clear()
        # The server ties the session to this per-page-session key (the browser keeps one for
        # the whole session), so it must be persisted and reused, not regenerated per run.
        self.source_key = self.state.get("sourceKey") or f"{uuid.uuid4()}-{int(time.time()*1000)}"

    # -- low level
    def _save(self):
        old = os.umask(0o077)  # files are created 0600 from the start
        try:
            self.state["base"] = self.base
            self.jar.save(ignore_discard=True, ignore_expires=True)
            with open(self.state_path, "w") as f:
                json.dump(self.state, f)
            os.chmod(self.cookies_path, 0o600)
            os.chmod(self.state_path, 0o600)
        finally:
            os.umask(old)

    def _post(self, path, params):
        params = list(params.items()) if isinstance(params, dict) else params
        data = encode_body(params)
        url = f"{self.base}/{path}?sourceKey={self.source_key}"
        headers = {
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest", "Accept": "*/*", "User-Agent": UA,
            "Origin": urllib.parse.urlsplit(self.base)._replace(path="", query="").geturl(),
            "Referer": self.base + "/databasics.ext"}
        if self.state.get("csrf"):
            headers["X-CSRF-Token"] = self.state["csrf"]
        req = urllib.request.Request(url, data=data, headers=headers)
        with self.opener.open(req, timeout=30) as r:
            return r.read().decode("utf-8", "replace")

    def login(self, user=None, pw=None):
        if not (user and pw):
            creds = env_creds()
            if not creds:
                die("Not logged in or session expired. Run in your terminal: "
                    f"python3 {os.path.abspath(__file__)} login")
            user, pw = creds
        self.jar.clear()
        self.source_key = self.state["sourceKey"] = f"{uuid.uuid4()}-{int(time.time()*1000)}"
        # Step 0: load the login page so the server issues its session cookies.
        try:
            self.opener.open(urllib.request.Request(self.base + "/databasics.ext", headers={"User-Agent": UA}),
                             timeout=30).read()
        except urllib.error.HTTPError as e:
            die(f"Could not load the login page at {self.base}/databasics.ext (HTTP {e.code}). "
                "Check base_url: it should be https://<host>/<tenant-path> without a page name.")
        except urllib.error.URLError as e:
            die(f"Could not reach {self.base}: {e.reason}")
        # Step 1: pre-login. The browser sends the literal header "null"; the server replies
        # with the login mode and the CSRF token to use for the real login.
        self.state["csrf"] = "null"
        try:
            pre = json.loads(self._post("j_spring_security_check", [
                ("preLogin", "true"), ("verificationCode", ""), ("j_username", user), ("timezId", self.tz)]))
        except (urllib.error.HTTPError, json.JSONDecodeError) as e:
            die(f"Pre-login step failed ({type(e).__name__}); the site flow may have changed")
        info = (pre.get("data") or [{}])[0]
        if not pre.get("success") or not info.get("token"):
            die(f"Pre-login rejected: {pre.get('errors') or pre}")
        if info.get("loginMode") != "DB_REG":
            die(f"Login mode {info.get('loginMode')} (SSO/2FA) is not supported by this client yet")
        self.state["csrf"] = info["token"]
        # Step 2: real login, authenticated with the token from step 1. On success the server
        # redirects to a page whose body is the logged-in user's JSON.
        try:
            html = self._post("j_spring_security_check", [
                ("j_username", user), ("verificationCode", ""), ("j_password", pw),
                ("rememberMe", "on"), ("timezId", self.tz)])
        except urllib.error.HTTPError as e:
            die(f"Login failed (HTTP {e.code})")
        try:
            res = json.loads(html)
        except json.JSONDecodeError:
            res = {}
        if res.get("success") is False:
            die("Login rejected: " + str((res.get("errors") or {}).get("errorMsg", "invalid user or password")))
        m = re.search(r'"entryFlag":"\w*","id":"(\d+)"', html)
        if not m:
            die("Login failed (wrong username/password, or the site flow changed)")
        self.state["employeeId"] = m.group(1)
        t = re.search(r'"token":"([0-9a-fA-F-]{36})"', html)
        if t:
            self.state["csrf"] = t.group(1)
        self.state["user"] = user
        self._save()

    def call(self, path, params):
        for attempt in (0, 1):
            if not self.state.get("employeeId") and attempt == 0 and not len(self.jar):
                self.login()
            try:
                return json.loads(self._post(path, params))
            except (json.JSONDecodeError, urllib.error.HTTPError):
                if attempt == 1:
                    die(f"Request failed after re-login: {path}")
                self.login()
        return None

    @property
    def emp(self):
        if not self.state.get("employeeId"):
            self.login()
        return self.state["employeeId"]

    # -- API
    def period(self, date):
        r = self.call("timesheet/findcurrentreportingperiod.json",
                      {"employeeId": self.emp, "currentDate": date})
        return r["data"][0]

    def rows(self, start, end):
        return self.call("timesheet/findrowsforreportingperiod.json",
                         {"employeeId": self.emp, "reportingPeriodStartDate": start,
                          "reportingPeriodEndDate": end, "loginId": self.emp,
                          "loginUserType": "U"})["data"]

    def open_sheet(self, start, end):
        r = self.call("timesheet/open.json", {"employeeId": self.emp, "reportingPeriodStartDate": start,
                                              "reportingPeriodEndDate": end, "lockId": self.emp, "userType": "U"})
        return r["data"][0]  # lockedDate


# -- pure helpers (unit-tested) ---------------------------------------------
def line_view(rows):
    lines = {}
    for r in rows:
        ln = lines.setdefault(r["lineNo"], {
            "lineNo": r["lineNo"], "payCodeId": r["payCodeId"],
            "project": f'{r["level1Id"]} {r.get("level1Name","")}'.strip(),
            "task": f'{r["level3Id"]} {r.get("level3Name","")}'.strip(),
            "level2": r["level2Id"], "ids": {k: r.get(k) for k in (
                "level1Id", "level2Id", "level3Id", "level4Id", "operatingUnitId",
                "departmentId", "locationId", "functionId", "payCodeId")},
            "hours": {}})
        if r.get("eventDate") and r.get("value"):
            ln["hours"][r["eventDate"]] = r["value"]
    for ln in lines.values():
        ln["total"] = sum(ln["hours"].values())
    return list(lines.values())


def status_label(code):
    return f"{code} ({STATUS_NAMES[code]})" if code in STATUS_NAMES else f"{code} (unknown)"


def find_line(lines, project):
    """lineNo of the line matching the configured project, or None."""
    for ln in lines:
        ids = ln["ids"]
        if (str(ids["level1Id"]) == str(project["level1Id"]) and str(ids["level3Id"]) == str(project["level3Id"])
                and str(ids["payCodeId"]) == str(project["payCodeId"])):
            return ln["lineNo"]
    return None


def distribute_hours(target, days, step=0.5):
    """Spread `target` hours evenly over `days` in multiples of `step`; leftovers go to the
    earliest days. Deterministic: the result always sums to the target rounded to `step`."""
    days = sorted(dict.fromkeys(days))
    if not days:
        return {}
    units = round(target / step)
    base, extra = divmod(units, len(days))
    return {d: (base + (1 if i < extra else 0)) * step for i, d in enumerate(days)}


def weekdays(start, end):
    d, out = dt.date.fromisoformat(start), []
    while d <= dt.date.fromisoformat(end):
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


# -- commands -------------------------------------------------------------------
def cmd_config(a):
    cfg = load_config()
    for item in a.set or []:
        key, sep, value = item.partition("=")
        if not sep or key not in CONFIG_KEYS or key == "project":
            die(f"Use --set key=value with key in {[k for k in CONFIG_KEYS if k != 'project']} "
                "(choose the project with select-project)")
        cfg[key] = float(value) if key == "weekly_target" else value
    if a.set:
        save_config(cfg)
    print(json.dumps({"path": config_path(), "config": cfg, "effective": settings(cfg)}, indent=1))


def cmd_login(c, a):
    if not sys.stdin.isatty():
        die("login needs an interactive terminal (it prompts for your password). Run it yourself, not via Claude.")
    user = input(f"Databasics username [{c.state.get('user','')}]: ").strip() or c.state.get("user", "")
    pw = getpass.getpass("Databasics password (hidden): ")
    c.login(user, pw)
    print(json.dumps({"ok": True, "employeeId": c.emp, "next": "run `projects`, then `select-project`"}))


def cmd_check(c, a):
    p = c.period(a.date or dt.date.today().isoformat())
    print(json.dumps({"ok": True, "employeeId": c.emp, "period": p}))


def cmd_doctor(a):
    """Diagnose setup problems without changing anything."""
    s, checks = settings(), []

    def add(name, ok, detail=""):
        checks.append({"check": name, "ok": ok, "detail": detail})
        return ok
    if not add("base_url configured", bool(s["base_url"]), "" if s["base_url"] else "run: config --set base_url=..."):
        print(json.dumps({"ok": False, "checks": checks}, indent=1))
        return
    add("project selected", bool(s["project"]), "" if s["project"] else "run: projects, then select-project")
    c = Client()
    add("session cookie present", bool(c.state.get("employeeId")), "" if c.state.get("employeeId") else "run: login")
    if c.state.get("employeeId"):
        try:
            p = json.loads(c._post("timesheet/findcurrentreportingperiod.json",
                                   {"employeeId": c.emp, "currentDate": dt.date.today().isoformat()}))["data"][0]
            add("session accepted by server", True)
            missing = [k for k in ("startDate", "endDate", "currentStatusCode") if k not in p]
            add("period response has the expected fields", not missing, f"missing: {missing}" if missing else "")
            rows = c.rows(p["startDate"], p["endDate"])
            need = ("lineNo", "payCodeId", "level1Id", "level2Id", "level3Id")
            bad = [k for k in need if rows and k not in rows[0]]
            add("timesheet rows have the expected fields", not bad, f"missing: {bad}" if bad else "")
        except SystemExit:
            raise
        except Exception as e:  # noqa: BLE001 - diagnostic: report, don't crash
            add("session accepted by server", False, f"{type(e).__name__}: session expired or site changed")
    print(json.dumps({"ok": all(x["ok"] for x in checks), "checks": checks}, indent=1))


def cmd_week(c, a):
    p = c.period(a.date or dt.date.today().isoformat())
    lines = line_view(c.rows(p["startDate"], p["endDate"]))
    proj = settings()["project"]
    print(json.dumps({"period": {"start": p["startDate"], "end": p["endDate"], "status": p["currentStatusCode"],
                                 "location": p["locationCode"],
                                 "statusName": STATUS_NAMES.get(p["currentStatusCode"], "unknown")},
                      "editable": p["currentStatusCode"] in EDITABLE,
                      "configuredProjectLine": find_line(lines, proj) if proj else None,
                      "total": sum(l["total"] for l in lines), "lines": lines}, indent=1))


def cmd_projects(c, a):
    r = c.call("timesheet/findwithstatus.json", {"start": 0, "limit": 20, "loginId": c.emp, "loginUserType": "U",
               "total": 0, "groupid": "", "teamType": "P", "employeeId": c.emp, "status": "NN",
               "startdate": "", "enddate": "", "future": 1, "past": a.weeks})
    cat = {}
    for per in r["data"]:
        for ln in line_view(c.rows(per["startDate"], per["endDate"])):
            key = (ln["ids"]["level1Id"], ln["ids"]["level3Id"], ln["payCodeId"])
            e = cat.setdefault(key, {"project": ln["project"], "task": ln["task"], "payCode": ln["payCodeId"],
                                     "select": f'--project {key[0]} --task {key[1]} --paycode {key[2]}',
                                     "weeks": 0, "hours": 0})
            e["weeks"] += 1
            e["hours"] += ln["total"]
    print(json.dumps(sorted(cat.values(), key=lambda e: -e["hours"]), indent=1))


def recent_lines(c, weeks):
    r = c.call("timesheet/findwithstatus.json", {"start": 0, "limit": 20, "loginId": c.emp, "loginUserType": "U",
               "total": 0, "groupid": "", "teamType": "P", "employeeId": c.emp, "status": "NN",
               "startdate": "", "enddate": "", "future": 1, "past": weeks})
    for per in r["data"]:
        for ln in line_view(c.rows(per["startDate"], per["endDate"])):
            yield ln


def cmd_select_project(c, a):
    """Remember the project, including the full ids copied from a week where it was already billed
    (create-week needs them to add the line to a new sheet)."""
    want = {"level1Id": a.project, "level3Id": a.task, "payCodeId": a.paycode}
    for ln in recent_lines(c, a.weeks):
        if find_line([ln], want) is not None:
            cfg = load_config()
            cfg["project"] = {**want, "ids": ln["ids"]}
            save_config(cfg)
            print(json.dumps({"ok": True, "project": cfg["project"], "path": config_path()}))
            return
    die("That project/task/paycode was not found in your recent weeks. Run `projects` and copy the values, "
        "or raise --weeks.")


def add_line(c, start, end, ids, locked):
    """What the UI sends to add a project line: updatetimesheetline with lineNo=0 and no hours."""
    clean = lambda v: "" if v in (None, "N/A") else v
    return c.call("timesheet/updatetimesheetline.json", {
        "timeModified": "false", "ownerId": c.emp, "startDateForDisplay": start,
        "reportingPeriodStartDate": start, "reportingPeriodEndDate": end, "lineNo": 0,
        "changedHours": "", "changedDays": "", "payCodeId": ids["payCodeId"],
        "level1Id": ids["level1Id"], "level2Id": ids["level2Id"], "level3Id": ids["level3Id"],
        "level4Id": clean(ids.get("level4Id")), "operatingUnitId": ids["operatingUnitId"],
        "departmentId": ids["departmentId"], "locationId": ids["locationId"], "functionId": ids["functionId"],
        "isAddNew": "", "lockedDate": locked, "loginUserId": c.emp, "wbsModified": "true",
        "loginUserType": "U", "notes": ""})


def cmd_create_week(c, a):
    """Open a new week's sheet and add the selected project's line. Idempotent: does nothing if the line exists."""
    p = c.period(a.date)
    start, end = p["startDate"], p["endDate"]
    if p["currentStatusCode"] not in EDITABLE:
        die(f"Timesheet status is {status_label(p['currentStatusCode'])}; refusing to edit")
    proj = settings()["project"]
    if not proj:
        die("No project selected. Run `projects`, then `select-project`.")
    existing = find_line(line_view(c.rows(start, end)), proj)
    if existing is not None:
        print(json.dumps({"created": False, "line": existing, "period": [start, end],
                          "note": "The project line already exists; nothing to do."}))
        return
    if not proj.get("ids"):
        die("The selected project has no saved ids. Run `select-project` again.")
    locked = c.open_sheet(start, end)
    r = add_line(c, start, end, proj["ids"], locked)
    line = find_line(line_view(c.rows(start, end)), proj)
    print(json.dumps({"created": line is not None, "success": r.get("success"), "line": line,
                      "period": [start, end], "note": "Hours are not set yet; run plan-hours and set-hours."}))


def cmd_plan_hours(c, a):
    """Spread the weekly target across the given days (default Mon-Fri of the period)."""
    p = c.period(a.date or dt.date.today().isoformat())
    days = [d.strip() for d in a.days.split(",") if d.strip()] if a.days else weekdays(p["startDate"], p["endDate"])
    for d in days:
        if not (p["startDate"] <= d <= p["endDate"]):
            die(f"{d} is outside the period {p['startDate']}..{p['endDate']}")
    target = a.target if a.target is not None else settings()["weekly_target"]
    print(json.dumps({"period": [p["startDate"], p["endDate"]], "target": target,
                      "hours": distribute_hours(target, days)}, indent=1))


def resolve_line(c, a, lines):
    if a.line is not None:
        if a.line not in {l["lineNo"] for l in lines}:
            die(f"No line {a.line} in this period; existing: {sorted(l['lineNo'] for l in lines)}")
        return a.line
    proj = settings()["project"]
    if not proj:
        die("No project selected. Run `projects`, then `select-project`, or pass --line.")
    ln = find_line(lines, proj)
    if ln is None:
        die("The selected project has no line on this timesheet. Add the line in the Databasics UI first.")
    return ln


def cmd_set_hours(c, a):
    """Set hours for one day on an existing line (default: the selected project's line)."""
    p = c.period(a.date)
    start, end = p["startDate"], p["endDate"]
    if p["currentStatusCode"] not in EDITABLE:
        die(f"Timesheet status is {status_label(p['currentStatusCode'])}; refusing to edit")
    lines = line_view(c.rows(start, end))
    line = resolve_line(c, a, lines)
    ids = next(l for l in lines if l["lineNo"] == line)["ids"]
    day = (dt.date.fromisoformat(a.date) - dt.date.fromisoformat(start)).days + 1
    locked = c.open_sheet(start, end)
    clean = lambda v: "" if v in (None, "N/A") else v
    r = c.call("timesheet/updatetimesheetline.json", {
        "timeModified": "true", "ownerId": c.emp, "startDateForDisplay": start,
        "reportingPeriodStartDate": start, "reportingPeriodEndDate": end, "lineNo": line,
        "changedHours": a.hours, "changedDays": day, "payCodeId": ids["payCodeId"],
        "level1Id": ids["level1Id"], "level2Id": ids["level2Id"], "level3Id": ids["level3Id"],
        "level4Id": clean(ids["level4Id"]), "operatingUnitId": ids["operatingUnitId"],
        "departmentId": ids["departmentId"], "locationId": ids["locationId"], "functionId": ids["functionId"],
        "isAddNew": "", "lockedDate": locked, "loginUserId": c.emp, "wbsModified": "false",
        "loginUserType": "U", "notes": ""})
    print(json.dumps({"success": r.get("success"), "date": a.date, "line": line, "hours": a.hours,
                      "note": "Run save-draft to persist, then review in the UI"}))


def cmd_add_note(c, a):
    p = c.period(a.date)
    if p["currentStatusCode"] not in EDITABLE:
        die(f"Timesheet status is {status_label(p['currentStatusCode'])}; refusing to edit")
    line = resolve_line(c, a, line_view(c.rows(p["startDate"], p["endDate"])))
    locked = c.open_sheet(p["startDate"], p["endDate"])
    r = c.call("timesheet/inserttimesheetnote.json", {
        "employeeId": c.emp, "reportPeriodDate": p["endDate"], "tlineNo": line, "startDate": a.date,
        "endDate": a.date, "notes": a.text, "enterby": c.emp, "lockedDate": locked, "notePurpose": "O",
        "format": "F", "groupId": "", "StartDate": a.date, "EndDate": a.date})
    print(json.dumps({"success": r.get("success"), "line": line}))


def cmd_save_draft(c, a):
    p = c.period(a.date or dt.date.today().isoformat())
    if p["currentStatusCode"] not in EDITABLE:
        die(f"Timesheet status is {status_label(p['currentStatusCode'])}; refusing to edit")
    locked = c.open_sheet(p["startDate"], p["endDate"])
    r = c.call("timesheet/hold.json", {"ownerId": c.emp, "isapprover": "false", "isproxy": "false",
               "reportingPeriodEndDate": p["endDate"], "lockedDate": locked, "loginId": c.emp,
               "caller": "databasics-timesheet plugin"})
    print(json.dumps({"success": r.get("success"), "period": [p["startDate"], p["endDate"]]}))


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("config"); s.add_argument("--set", action="append", metavar="KEY=VALUE")
    s.set_defaults(f=cmd_config, client=False)
    s = sub.add_parser("doctor"); s.set_defaults(f=cmd_doctor, client=False)
    s = sub.add_parser("select-project")
    for flag in ("--project", "--task", "--paycode"):
        s.add_argument(flag, required=True)
    s.add_argument("--weeks", type=int, default=12, help="how far back to look for the project's ids")
    s.set_defaults(f=cmd_select_project, client=True)
    s = sub.add_parser("create-week"); s.add_argument("--date", required=True)
    s.set_defaults(f=cmd_create_week, client=True)
    s = sub.add_parser("login"); s.set_defaults(f=cmd_login, client=True)
    s = sub.add_parser("check"); s.add_argument("--date"); s.set_defaults(f=cmd_check, client=True)
    s = sub.add_parser("week"); s.add_argument("--date"); s.set_defaults(f=cmd_week, client=True)
    s = sub.add_parser("projects"); s.add_argument("--weeks", type=int, default=3)
    s.set_defaults(f=cmd_projects, client=True)
    s = sub.add_parser("plan-hours"); s.add_argument("--date"); s.add_argument("--target", type=float)
    s.add_argument("--days", help="comma-separated ISO dates; default Mon-Fri of the period")
    s.set_defaults(f=cmd_plan_hours, client=True)
    s = sub.add_parser("set-hours"); s.add_argument("--date", required=True)
    s.add_argument("--line", type=int, help="default: the selected project's line")
    s.add_argument("--hours", type=float, required=True); s.set_defaults(f=cmd_set_hours, client=True)
    s = sub.add_parser("add-note"); s.add_argument("--date", required=True)
    s.add_argument("--line", type=int, help="default: the selected project's line")
    s.add_argument("--text", required=True); s.set_defaults(f=cmd_add_note, client=True)
    s = sub.add_parser("save-draft"); s.add_argument("--date"); s.set_defaults(f=cmd_save_draft, client=True)
    return ap


def main(argv=None):
    a = build_parser().parse_args(argv)
    if a.client:
        a.f(Client(), a)
    else:
        a.f(a)


if __name__ == "__main__":
    main()
