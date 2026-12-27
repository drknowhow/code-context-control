"""Coverage for `c3 upgrade`, version comparison, and the VersionCheckAgent nudge.

All network (PyPI) and subprocess (pip) calls are mocked — these tests never
reach the network or mutate the environment.
"""
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from importlib.util import cache_from_source
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from cli import c3 as c3mod  # noqa: E402
from services.agents import VersionCheckAgent  # noqa: E402
from services.notifications import NotificationStore  # noqa: E402


class TestVersionTuple(unittest.TestCase):
    def test_ordering(self):
        self.assertLess(c3mod._version_tuple("2.35.0"), c3mod._version_tuple("2.36.0"))
        self.assertEqual(c3mod._version_tuple("2.36.0"), c3mod._version_tuple("2.36.0"))
        self.assertLess(c3mod._version_tuple("2.9.0"), c3mod._version_tuple("2.10.0"))
        self.assertGreater(c3mod._version_tuple("2.36.1"), c3mod._version_tuple("2.36.0"))

    def test_tolerates_garbage(self):
        # Non-numeric suffixes degrade gracefully rather than raising.
        self.assertEqual(c3mod._version_tuple("2.36.0rc1"), (2, 36, 0))
        self.assertEqual(c3mod._version_tuple(""), (0,))


class TestCmdUpgrade(unittest.TestCase):
    def _run(self, **kwargs):
        buf = io.StringIO()
        with redirect_stdout(buf):
            c3mod.cmd_upgrade(SimpleNamespace(**kwargs))
        return buf.getvalue()

    def test_check_reports_update_without_installing(self):
        with mock.patch.object(c3mod, "_latest_pypi_version", return_value="999.0.0"), \
             mock.patch("subprocess.run") as run:
            out = self._run(check=True)
        self.assertIn("Update available", out)
        run.assert_not_called()

    def test_up_to_date_returns_early(self):
        with mock.patch.object(c3mod, "_latest_pypi_version", return_value="0.0.1"), \
             mock.patch("subprocess.run") as run:
            out = self._run(check=False)
        self.assertIn("up to date", out)
        run.assert_not_called()

    def test_source_install_advises_git_pull(self):
        with mock.patch.object(c3mod, "_latest_pypi_version", return_value="999.0.0"), \
             mock.patch.object(c3mod, "_installed_distribution", return_value=None), \
             mock.patch("subprocess.run") as run:
            out = self._run(check=False)
        self.assertIn("git pull", out)
        run.assert_not_called()

    def test_pip_install_invoked_when_installed(self):
        fake = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(c3mod, "_latest_pypi_version", return_value="999.0.0"), \
             mock.patch.object(c3mod, "_installed_distribution", return_value=object()), \
             mock.patch.object(c3mod, "_is_editable_install", return_value=False), \
             mock.patch.object(c3mod, "_package_files_in_use", return_value=[]), \
             mock.patch.object(c3mod, "_temp_dir_for_pip", return_value=None), \
             mock.patch("subprocess.run", return_value=fake) as run:
            self._run(check=False)
        run.assert_called_once()
        argv = run.call_args[0][0]
        self.assertIn("-U", argv)
        self.assertIn("code-context-control[tui]", argv)
        self.assertIn("install", argv)

    def test_refuses_and_names_the_file_while_c3_is_in_use(self):
        buf = io.StringIO()
        with mock.patch.object(c3mod, "_latest_pypi_version", return_value="999.0.0"), \
             mock.patch.object(c3mod, "_installed_distribution", return_value=object()), \
             mock.patch.object(c3mod, "_is_editable_install", return_value=False), \
             mock.patch.object(c3mod, "_package_files_in_use", return_value=[Path("c3-mcp.exe")]), \
             mock.patch("subprocess.run") as run, redirect_stdout(buf), \
             self.assertRaises(SystemExit) as stop:
            c3mod.cmd_upgrade(SimpleNamespace(check=False))
        self.assertEqual(stop.exception.code, 1)
        self.assertIn("c3-mcp.exe", buf.getvalue())
        run.assert_not_called()


class TestPackageFilesInUse(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.launcher = self.root / "launcher.exe"
        self.launcher.write_bytes(b"launcher")
        self.dist = SimpleNamespace(files=["launcher.exe", "gone.py"], entry_points=[],
                                    locate_file=lambda f: self.root / f)

    def _in_use(self):
        with mock.patch.object(c3mod, "_installed_distribution", return_value=self.dist):
            return c3mod._package_files_in_use()

    @unittest.skipUnless(sys.platform == "win32", "only Windows locks open files")
    def test_finds_an_open_file_only_while_it_is_open(self):
        with self.launcher.open("rb"):
            self.assertEqual(self._in_use(), [self.launcher])
        self.assertEqual(self._in_use(), [])
        self.assertEqual(self.launcher.read_bytes(), b"launcher")

    @unittest.skipUnless(sys.platform == "win32", "only Windows locks open files")
    def test_finds_open_cache_files_of_its_own_modules_only(self):
        source = self.root / "pkg" / "mod.py"
        cached = Path(cache_from_source(source))
        cached.parent.mkdir(parents=True)
        self.dist.files.append("pkg/mod.py")
        for cache, expected in ((cached, [cached]),
                                (source.with_suffix(".pyc"), [source.with_suffix(".pyc")]),
                                (Path(cache_from_source(source.with_name("other.py"))), [])):
            cache.write_bytes(b"cache")
            with self.subTest(cache=cache.name), cache.open("rb"):
                self.assertEqual(self._in_use(), expected)

    @unittest.skipUnless(sys.platform == "win32", "only Windows locks open files")
    def test_ignores_another_copys_launcher_when_pip_lists_its_own(self):
        other = self.root / "other"
        other.mkdir()
        (other / "c3.exe").write_bytes(b"other copy")
        self.dist.entry_points = [SimpleNamespace(name="c3")]
        with mock.patch("sysconfig.get_path", return_value=str(other)), (other / "c3.exe").open("rb"):
            self.assertEqual(self._in_use(), [])
            self.dist.files = ["gone.py"]
            self.assertEqual(self._in_use(), [other / "c3.exe"])

    @unittest.skipUnless(sys.platform == "win32", "drives are a Windows matter")
    def test_pip_gets_a_temp_folder_on_the_packages_drive(self):
        site = self.root / "site-packages"
        site.mkdir()
        self.dist.locate_file = lambda f: site / f
        with mock.patch.object(c3mod, "_installed_distribution", return_value=self.dist):
            self.assertIsNone(c3mod._temp_dir_for_pip())
            with mock.patch("tempfile.gettempdir", return_value="?:\\temp"):
                self.assertEqual(Path(c3mod._temp_dir_for_pip()).parent, self.root)

    @unittest.skipIf(sys.platform == "win32", "Windows does lock open files")
    def test_open_files_do_not_matter_off_windows(self):
        with self.launcher.open("rb"):
            self.assertEqual(self._in_use(), [])


class TestVersionCheckAgent(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proj = Path(self.tmp.name)
        (self.proj / ".c3").mkdir()
        self.notifs = NotificationStore(str(self.proj))

    def tearDown(self):
        self.tmp.cleanup()

    def _agent(self, current):
        return VersionCheckAgent(self.notifs, current_version=current,
                                 project_path=str(self.proj), enabled=False)

    def test_notifies_when_newer(self):
        agent = self._agent("2.35.0")
        with mock.patch.object(agent, "_fetch_latest", return_value="2.36.0"):
            agent.check()
        self.assertIn("Update available", [n["title"] for n in self.notifs.get_history()])

    def test_no_notify_when_current(self):
        agent = self._agent("2.36.0")
        with mock.patch.object(agent, "_fetch_latest", return_value="2.36.0"):
            agent.check()
        self.assertEqual(self.notifs.get_history(), [])

    def test_throttled_second_call_skips_fetch(self):
        agent = self._agent("2.35.0")
        with mock.patch.object(agent, "_fetch_latest", return_value="2.36.0") as fetch:
            agent.check()  # first call fetches and records timestamp
            agent.check()  # within the 24h window — must not fetch again
        self.assertEqual(fetch.call_count, 1)


if __name__ == "__main__":
    unittest.main()
