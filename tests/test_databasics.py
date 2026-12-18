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

    def test_select_project_and_config_cli(self):
        with Env():
            buf = io.StringIO()
            with redirect_stdout(buf):
                d.main(["config", "--set", "base_url=https://h.example/t", "--set", "weekly_target=38"])
                d.main(["select-project", "--project", "P1", "--task", "T1", "--paycode", "REG"])
            self.assertEqual(d.settings()["project"], {"level1Id": "P1", "level3Id": "T1", "payCodeId": "REG"})
            self.assertEqual(d.settings()["weekly_target"], 38.0)

    def test_config_refuses_unknown_keys(self):
        with Env():
            with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
                d.main(["config", "--set", "password=hunter2"])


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
