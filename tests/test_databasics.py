"""Offline tests: no network, no real credentials. Run: python3 -m unittest discover -s tests"""
import base64, importlib.util, io, json, os, re, subprocess, tempfile, unittest, urllib.parse
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "plugins", "databasics-timesheet", "scripts", "databasics.py")
spec = importlib.util.spec_from_file_location("databasics", SCRIPT)
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)


class Env:
    """Isolate the config/state from the real home and from DATABASICS_* variables."""
    def __enter__(self):
        self.saved = dict(os.environ)
        for k in list(os.environ):
            if k.startswith("DATABASICS_"):
                del os.environ[k]
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATABASICS_CONFIG"] = os.path.join(self.tmp.name, "cfg", "config.json")
        os.environ["DATABASICS_STATE_DIR"] = os.path.join(self.tmp.name, "state")
        return self

    def __exit__(self, *a):
        os.environ.clear()
        os.environ.update(self.saved)
        self.tmp.cleanup()


class Encoding(unittest.TestCase):
    # Regression vectors. The algorithm itself was verified against captured browser traffic
    # (the server rejects a wrong te_serial_num), so any change here is a bug.
    def test_checksum_vector(self):
        self.assertEqual(d.checksum("employeeId=123&currentDate=2026-12-16"), -504907504)

    def test_encode_body_roundtrip(self):
        body = d.encode_body([("a", "x y"), ("b", "é/+")]).decode()
        self.assertEqual(body, "te_ec_queryId=YT14JTIweSZiPSVDMyVBOSUyRiUyQiZ0ZV9zZXJpYWxfbnVtPS0zNDc1NTQ5MTI=")
        b64 = urllib.parse.parse_qs(body)["te_ec_queryId"][0].replace("*", "+").replace("-", "/")
        inner = base64.b64decode(b64).decode()
        head, _, serial = inner.rpartition("&te_serial_num=")
        self.assertEqual(head, "a=x%20y&b=%C3%A9%2F%2B")
        self.assertEqual(int(serial), d.checksum(head))


class Hours(unittest.TestCase):
    def test_distribute_even(self):
        self.assertEqual(d.distribute_hours(40, ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]),
                         {"2026-12-14": 8, "2026-12-15": 8, "2026-12-16": 8, "2026-12-17": 8, "2026-12-18": 8})

    def test_distribute_remainder_goes_to_earliest_days(self):
        out = d.distribute_hours(40, ["a", "b", "c"])
        self.assertEqual(out, {"a": 13.5, "b": 13.5, "c": 13.0})
        self.assertEqual(sum(out.values()), 40)

    def test_distribute_always_sums_to_target(self):
        for n in range(1, 8):
            for target in (37.5, 40, 42):
                self.assertAlmostEqual(sum(d.distribute_hours(target, [f"d{i}" for i in range(n)]).values()),
                                       round(target / 0.5) * 0.5)

    def test_distribute_respects_daily_max(self):
        self.assertEqual(d.distribute_hours(26, ["a", "b", "c"], max_per_day=9),
                         {"a": 9.0, "b": 8.5, "c": 8.5})
        with self.assertRaises(ValueError):
            d.distribute_hours(42, ["a", "b", "c"], max_per_day=9)

    def test_distribute_no_days(self):
        self.assertEqual(d.distribute_hours(40, []), {})

    def test_weekdays(self):  # a Saturday-to-Friday period has five weekdays
        self.assertEqual(d.weekdays("2026-12-12", "2026-12-18"),
                         ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"])


ROWS = [
    {"lineNo": 1, "payCodeId": "REG", "level1Id": "P1", "level1Name": "Proj", "level2Id": "L2",
     "level3Id": "T1", "level3Name": "Task", "level4Id": "N/A", "eventDate": "2026-12-14", "value": 8},
    {"lineNo": 1, "payCodeId": "REG", "level1Id": "P1", "level2Id": "L2", "level3Id": "T1",
     "eventDate": "2026-12-15", "value": 7.5},
    {"lineNo": 2, "payCodeId": "LV", "level1Id": "P9", "level2Id": "L2", "level3Id": "T9", "eventDate": None, "value": 0},
]


class Lines(unittest.TestCase):
    def test_line_view_groups_and_totals(self):
        lines = d.line_view(ROWS)
        self.assertEqual([l["lineNo"] for l in lines], [1, 2])
        self.assertEqual(lines[0]["total"], 15.5)
        self.assertEqual(lines[1]["hours"], {})

    def test_find_line(self):
        lines = d.line_view(ROWS)
        self.assertEqual(d.find_line(lines, {"level1Id": "P1", "level3Id": "T1", "payCodeId": "REG"}), 1)
        self.assertEqual(d.find_line(lines, {"level1Id": "P9", "level3Id": "T9", "payCodeId": "LV"}), 2)
        self.assertIsNone(d.find_line(lines, {"level1Id": "P1", "level3Id": "T1", "payCodeId": "LV"}))


class Config(unittest.TestCase):
    def test_defaults_have_no_tenant(self):
        with Env():
            s = d.settings()
            self.assertEqual((s["base_url"], s["weekly_target"], s["project"]), ("", 40.0, None))

    def test_env_beats_file(self):
        with Env():
            d.save_config({"base_url": "https://file.example/x/", "weekly_target": 42})
            self.assertEqual(d.settings()["base_url"], "https://file.example/x")
            os.environ["DATABASICS_BASE_URL"] = "https://env.example/y"
            os.environ["DATABASICS_WEEKLY_TARGET"] = "37.5"
            os.environ["DATABASICS_PROJECT"] = "P1/T1/REG"
            s = d.settings()
            self.assertEqual((s["base_url"], s["weekly_target"]), ("https://env.example/y", 37.5))
            self.assertEqual(s["project"], {"level1Id": "P1", "level3Id": "T1", "payCodeId": "REG"})

    def test_base_url_is_normalized(self):
        want = "https://h.example/t"
        for given in ("https://h.example/t", "https://h.example/t/", "https://h.example/t/databasics.ext",
                      "  https://h.example/t/databasics.ext?x=1#top ", "https://h.example/t/databasics.ext/"):
            self.assertEqual(d.normalize_base_url(given), want, given)
        self.assertEqual(d.normalize_base_url("not a url/"), "not a url")

    def test_bad_project_env_is_ignored(self):
        self.assertIsNone(d.parse_project("only/two"))

    def test_config_file_is_private(self):
        with Env():
            d.save_config({"base_url": "https://x"})
            self.assertEqual(os.stat(d.config_path()).st_mode & 0o777, 0o600)

    def test_missing_base_url_is_a_clear_error(self):
        with Env():
            buf = io.StringIO()
            with redirect_stdout(buf), self.assertRaises(SystemExit):
                d.require_base_url()
            self.assertIn("base_url is not configured", json.loads(buf.getvalue())["error"])

    def test_config_cli_sets_values(self):
        with Env():
            with redirect_stdout(io.StringIO()):
                d.main(["config", "--set", "base_url=https://h.example/t", "--set", "weekly_target=38"])
            self.assertEqual(d.settings()["weekly_target"], 38.0)

    def test_config_refuses_unknown_keys(self):
        with Env():
            with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
                d.main(["config", "--set", "password=hunter2"])


class FakeClient:
    """Stands in for Client: serves canned periods/rows and records every write."""
    emp = "1"

    def __init__(self, status="O", rows=None, week_rows=None):
        self.status, self.rows_data, self.writes = status, rows if rows is not None else [], []
        self.week_rows = week_rows or []

    def period(self, date):
        return {"startDate": "2026-12-19", "endDate": "2026-12-25", "currentStatusCode": self.status,
                "locationCode": "X"}

    def rows(self, start, end):
        return list(self.rows_data)

    def open_sheet(self, start, end):
        return 123

    def call(self, path, params):
        if path == "timesheet/findwithstatus.json":
            return {"data": [{"startDate": "2026-12-12", "endDate": "2026-12-18"}]}
        self.writes.append((path, params))
        if path == "timesheet/updatetimesheetline.json" and params["lineNo"] == 0:
            self.rows_data = list(self.week_rows)  # the line now exists
        return {"success": True}


def full_rows(week=True):
    return [{"lineNo": 1, "payCodeId": "REG", "level1Id": "P1", "level2Id": "L2", "level3Id": "T1",
             "level4Id": "N/A", "operatingUnitId": "OU", "departmentId": "DP", "locationId": "LC",
             "functionId": "FN", "eventDate": None, "value": 0}]


class Commands(unittest.TestCase):
    def run_cmd(self, argv, client):
        buf = io.StringIO()
        a = d.build_parser().parse_args(argv)
        try:
            with redirect_stdout(buf):
                a.f(client, a)
        except SystemExit:
            pass
        return json.loads(buf.getvalue())

    def test_open_status_is_editable_and_submitted_is_not(self):
        self.assertIn("O", d.EDITABLE)
        self.assertNotIn("R", d.EDITABLE)
        self.assertNotIn("A", d.EDITABLE)

    def test_select_project_stores_full_ids(self):
        with Env():
            c = FakeClient(rows=full_rows())
            out = self.run_cmd(["select-project", "--project", "P1", "--task", "T1", "--paycode", "REG"], c)
            self.assertTrue(out["ok"])
            proj = d.settings()["project"]
            self.assertEqual(proj["ids"]["departmentId"], "DP")

    def test_select_project_unknown_is_an_error(self):
        with Env():
            out = self.run_cmd(["select-project", "--project", "NOPE", "--task", "T1", "--paycode", "REG"],
                               FakeClient(rows=full_rows()))
            self.assertIn("not found", out["error"])

    def test_create_week_adds_the_line_once(self):
        with Env():
            self.run_cmd(["select-project", "--project", "P1", "--task", "T1", "--paycode", "REG"],
                         FakeClient(rows=full_rows()))
            c = FakeClient(rows=[], week_rows=full_rows())
            out = self.run_cmd(["create-week", "--date", "2026-12-21"], c)
            self.assertTrue(out["created"])
            writes = [w for w in c.writes if w[0] == "timesheet/updatetimesheetline.json"]
            self.assertEqual(len(writes), 1)
            self.assertEqual((writes[0][1]["lineNo"], writes[0][1]["level4Id"], writes[0][1]["wbsModified"]),
                             (0, "", "true"))
            # second run: the line exists, so nothing is written
            c.writes.clear()
            again = self.run_cmd(["create-week", "--date", "2026-12-21"], c)
            self.assertFalse(again["created"])
            self.assertEqual(c.writes, [])

    def test_create_week_refuses_a_submitted_sheet(self):
        with Env():
            self.run_cmd(["select-project", "--project", "P1", "--task", "T1", "--paycode", "REG"],
                         FakeClient(rows=full_rows()))
            c = FakeClient(status="R", rows=[], week_rows=full_rows())
            out = self.run_cmd(["create-week", "--date", "2026-12-21"], c)
            self.assertIn("Released", out["error"])
            self.assertEqual(c.writes, [])

    def test_set_hours_works_on_open_sheet_and_is_refused_when_released(self):
        with Env():
            self.run_cmd(["select-project", "--project", "P1", "--task", "T1", "--paycode", "REG"],
                         FakeClient(rows=full_rows()))
            ok = FakeClient(status="O", rows=full_rows())
            out = self.run_cmd(["set-hours", "--date", "2026-12-21", "--hours", "8"], ok)
            self.assertTrue(out["success"])
            self.assertEqual(ok.writes[0][1]["changedDays"], 3)
            bad = FakeClient(status="R", rows=full_rows())
            self.run_cmd(["set-hours", "--date", "2026-12-21", "--hours", "8"], bad)
            self.assertEqual(bad.writes, [])


def multi_rows():
    """Project line 1 (REG) and the same project/task under LV-01 on line 2."""
    base = full_rows()[0]
    return [base, {**base, "lineNo": 2, "payCodeId": "LV-01"}]


class ExtraLines(unittest.TestCase):
    run_cmd = Commands.run_cmd

    def select(self):
        self.run_cmd(["select-project", "--project", "P1", "--task", "T1", "--paycode", "REG"],
                     FakeClient(rows=full_rows()))

    def test_add_line_uses_other_paycode_ids_and_keeps_saved_project(self):
        with Env():
            self.select()
            before = d.settings()["project"]
            # this week has only REG; the history (recent_lines) has an LV-01 line to copy ids from
            c = FakeClient(rows=full_rows(), week_rows=multi_rows())
            real = d.recent_lines
            d.recent_lines = lambda client, weeks: iter(d.line_view(multi_rows()))
            try:
                out = self.run_cmd(["add-line", "--date", "2026-12-21", "--paycode", "LV-01"], c)
            finally:
                d.recent_lines = real
            self.assertTrue(out["created"])
            w = [x for x in c.writes if x[0] == "timesheet/updatetimesheetline.json"]
            self.assertEqual((len(w), w[0][1]["lineNo"], w[0][1]["payCodeId"]), (1, 0, "LV-01"))
            self.assertEqual(d.settings()["project"], before)  # saved project untouched

    def test_add_line_is_idempotent_and_refuses_unknown_paycode(self):
        with Env():
            self.select()
            c = FakeClient(rows=multi_rows())
            out = self.run_cmd(["add-line", "--date", "2026-12-21", "--paycode", "LV-01"], c)
            self.assertFalse(out["created"])
            self.assertEqual(c.writes, [])
            c2 = FakeClient(rows=full_rows())  # no LV-09 anywhere in history
            out = self.run_cmd(["add-line", "--date", "2026-12-21", "--paycode", "LV-09"], c2)
            self.assertIn("not found", out["error"])
            self.assertEqual(c2.writes, [])

    def test_set_hours_and_note_target_a_paycode_line(self):
        with Env():
            self.select()
            c = FakeClient(rows=multi_rows())
            self.run_cmd(["set-hours", "--date", "2026-12-24", "--hours", "8", "--paycode", "LV-01"], c)
            self.assertEqual(c.writes[0][1]["lineNo"], 2)
            self.assertEqual(c.writes[0][1]["payCodeId"], "LV-01")
            c.writes.clear()
            self.run_cmd(["add-note", "--date", "2026-12-24", "--text", "Holiday", "--paycode", "LV-01"], c)
            self.assertEqual(c.writes[0][1]["tlineNo"], 2)
            bad = self.run_cmd(["set-hours", "--date", "2026-12-24", "--hours", "8", "--paycode", "LV-77"], c)
            self.assertIn("LV-77", bad["error"])

    def test_plan_hours_reserves_holidays_and_caps_days(self):
        with Env():
            c = FakeClient()
            out = self.run_cmd(["plan-hours", "--target", "42", "--holidays", "2026-12-24,2026-12-25",
                                "--days", "2026-12-21,2026-12-22,2026-12-23", "--daily-max", "9"], c)
            self.assertEqual(out["holidays"], {"2026-12-24": 8.0, "2026-12-25": 8.0})
            self.assertEqual(sum(out["hours"].values()), 26)
            self.assertLessEqual(max(out["hours"].values()), 9)
            over = self.run_cmd(["plan-hours", "--target", "42", "--days", "2026-12-21,2026-12-22,2026-12-23",
                                 "--daily-max", "9"], c)
            self.assertIn("daily maximum", over["error"])

    def test_plan_hours_default_weekdays_skip_holidays(self):
        with Env():
            out = self.run_cmd(["plan-hours", "--target", "40", "--holidays", "2026-12-24"], FakeClient())
            self.assertNotIn("2026-12-24", out["hours"])
            self.assertEqual(sum(out["hours"].values()), 32)

    def test_config_daily_max_and_repos(self):
        with Env():
            buf = io.StringIO()
            with redirect_stdout(buf):
                d.main(["config", "--set", "daily_max=9", "--set", "repos=/a/x, /b/y"])
            s = d.settings()
            self.assertEqual((s["daily_max"], s["repos"]), (9.0, ["/a/x", "/b/y"]))

    def test_week_shows_note_text_when_rows_carry_it(self):
        rows = full_rows()
        rows[0].update(eventDate="2026-12-21", value=8, notes="ESM-1: thing")
        self.assertEqual(d.line_view(rows)[0]["notes"], {"2026-12-21": "ESM-1: thing"})
        self.assertNotIn("notes", d.line_view(full_rows())[0])


class Credentials(unittest.TestCase):
    def path(self, env):
        return os.path.join(env.tmp.name, "cfg", "credentials")

    def test_no_file_means_no_credentials_and_no_error(self):
        with Env():
            self.assertEqual(d.read_credentials_file(), (None, None, None))
            self.assertIsNone(d.env_creds())

    def test_file_is_read_when_private_and_parsed(self):
        with Env() as e:
            d.write_credentials_file("me", "p@ss=word", self.path(e))
            self.assertEqual(oct(os.stat(self.path(e)).st_mode & 0o777), "0o600")
            self.assertEqual(d.env_creds(), ("me", "p@ss=word"))
            with open(self.path(e), "w") as f:
                f.write("# note\nDATABASICS_USER='u2'\n\nDATABASICS_PASSWORD=\"pw 2\"\n")
            os.chmod(self.path(e), 0o600)
            self.assertEqual(d.read_credentials_file(), ("u2", "pw 2", None))

    def test_loose_permissions_are_refused_without_leaking_secrets(self):
        with Env() as e:
            d.write_credentials_file("me", "secret", self.path(e))
            os.chmod(self.path(e), 0o644)
            user, pw, problem = d.read_credentials_file()
            self.assertEqual((user, pw), (None, None))
            self.assertIn("chmod 600", problem)
            self.assertNotIn("secret", problem)
            self.assertIsNone(d.env_creds())

    def test_environment_beats_file(self):
        with Env() as e:
            d.write_credentials_file("file-user", "file-pw", self.path(e))
            os.environ["DATABASICS_USER"], os.environ["DATABASICS_PASSWORD"] = "env-user", "env-pw"
            self.assertEqual(d.env_creds(), ("env-user", "env-pw"))

    def test_rewriting_tightens_an_existing_loose_file(self):
        with Env() as e:
            path = self.path(e)
            os.makedirs(os.path.dirname(path))
            open(path, "w").close()
            os.chmod(path, 0o666)
            d.write_credentials_file("me", "pw", path)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def run_login(self, argv, client, tty=True):
        from unittest import mock
        buf = io.StringIO()
        a = d.build_parser().parse_args(argv)
        with mock.patch.object(d.sys.stdin, "isatty", return_value=tty), \
             mock.patch("builtins.input", return_value="me"), mock.patch.object(d.getpass, "getpass", return_value="pw"):
            try:
                with redirect_stdout(buf):
                    a.f(client, a)
            except SystemExit:
                pass
        return json.loads(buf.getvalue())

    class LoginClient:
        emp, state = "1", {}

        def __init__(self, ok=True):
            self.ok = ok

        def login(self, user, pw):
            if not self.ok:
                d.die("Login rejected")

    def test_login_remember_stores_only_after_success(self):
        with Env() as e:
            bad = self.run_login(["login", "--remember"], self.LoginClient(ok=False))
            self.assertIn("error", bad)
            self.assertFalse(os.path.exists(self.path(e)))
            good = self.run_login(["login", "--remember"], self.LoginClient())
            self.assertEqual(good["credentials_file"], self.path(e))
            self.assertEqual(d.env_creds(), ("me", "pw"))

    def test_plain_login_stores_nothing_and_needs_a_tty(self):
        with Env() as e:
            self.run_login(["login"], self.LoginClient())
            self.assertFalse(os.path.exists(self.path(e)))
            out = self.run_login(["login"], self.LoginClient(), tty=False)
            self.assertIn("separate terminal", out["error"])

    def test_forget_removes_the_file(self):
        with Env() as e:
            d.write_credentials_file("me", "pw", self.path(e))
            out = self.run_login(["login", "--forget"], self.LoginClient())
            self.assertEqual(out["removed"], self.path(e))
            self.assertFalse(os.path.exists(self.path(e)))
            self.assertIsNone(self.run_login(["login", "--forget"], self.LoginClient())["removed"])


class RepoHygiene(unittest.TestCase):
    """Guard against committing captures, secrets or company-specific values."""

    def tracked_files(self):
        out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout.split("\n")
        return [f for f in out if f and os.path.isfile(os.path.join(ROOT, f))]

    def test_no_captures_or_secret_files(self):
        bad = [f for f in self.tracked_files()
               if re.search(r"\.(har|pem|key|env)$|(^|/)(\.env|cookies|state\.json|config\.json)", f)]
        self.assertEqual(bad, [])

    def test_no_tenant_urls_or_credentials_in_files(self):
        host = "data-" + "basics" + r"\.net"
        tenant = re.compile(host + r"/[A-Za-z0-9_]{4,}")  # a real tenant path, not a placeholder
        secret = re.compile(r"(?i)(password|token|jsessionid)[\"']?\s*[:=]\s*[\"'][^\"'<>$\s(){}\[\]\\]{12,}")
        offenders = []
        for f in self.tracked_files():
            if f.startswith("tests/"):
                continue
            text = open(os.path.join(ROOT, f), errors="ignore").read()
            if tenant.search(text) or secret.search(text):
                offenders.append(f)
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
