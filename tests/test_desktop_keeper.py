from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import plistlib
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(
    os.environ.get(
        "DESKTOP_KEEPER_SCRIPT",
        Path(__file__).resolve().parents[1] / "Desktop-Keeper.py",
    )
)
SPEC = importlib.util.spec_from_file_location("desktop_keeper", SCRIPT_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"Could not load Desktop Keeper from {SCRIPT_PATH}")
desktop_keeper = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(desktop_keeper)


def missing_test_path(test_case: unittest.TestCase) -> Path:
    temporary = tempfile.TemporaryDirectory()
    test_case.addCleanup(temporary.cleanup)
    return Path(temporary.name) / "missing"


SAVED_ICONS = [
    {"name": "One", "x": 100, "y": 100},
    {"name": "Two", "x": 200, "y": 200},
]


class IsolatedTestCase(unittest.TestCase):
    """Give every test private, default-off state before any setUp override runs."""

    def run(self, result=None):
        if (
            type(self).__name__ == "InitialReleaseTests"
            and self._testMethodName == "test_initial_release_identity_and_store"
        ):
            # This test only inspects the real constant definitions.
            return super().run(result)
        with tempfile.TemporaryDirectory(
            prefix="desktop-keeper-unit-state-"
        ) as temporary:
            root = Path(temporary).resolve()
            app_dir = root / "Application Support" / "Desktop-Keeper"
            with mock.patch.multiple(
                desktop_keeper,
                APP_DIR=app_dir,
                STORE_PATH=app_dir / "layouts.json",
                SETTINGS_PATH=app_dir / "settings.json",
                INSTALLED_SCRIPT_PATH=app_dir / "Desktop-Keeper.py",
                LAUNCH_AGENT_PATH=root / "LaunchAgents" / "Desktop-Keeper.plist",
                NOTIFICATION_APP_PATH=root / "Applications" / "Desktop-Keeper.app",
            ):
                # Test-specific contexts remain nested and may override these defaults.
                return super().run(result)


class InitialReleaseTests(IsolatedTestCase):
    def test_initial_release_identity_and_store(self) -> None:
        self.assertEqual(desktop_keeper.APP_VERSION, "1.0.0")
        self.assertEqual(desktop_keeper.LAUNCH_AGENT_LABEL, "Desktop-Keeper")
        self.assertEqual(
            desktop_keeper.APP_DIR,
            Path.home() / "Library/Application Support/Desktop-Keeper",
        )
        self.assertEqual(
            desktop_keeper.NOTIFICATION_APP_PATH,
            Path.home() / "Applications/Desktop-Keeper.app",
        )
        self.assertEqual(
            desktop_keeper.NOTIFICATION_BUNDLE_ID,
            "io.github.macsteini.desktopkeeper.notifications",
        )
        info = desktop_keeper.notification_bundle_info()
        self.assertEqual(info["CFBundleName"], "Desktop-Keeper")
        self.assertEqual(info["CFBundleDisplayName"], "Desktop-Keeper")
        self.assertEqual(
            desktop_keeper.empty_store(),
            {"version": 1, "profiles": {}, "deleted_fingerprints": []},
        )

    def test_invalid_utf8_state_is_reported_without_replacing_it(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            for path_name, load_name in (
                ("STORE_PATH", "load_store"),
                ("SETTINGS_PATH", "load_notification_level"),
            ):
                with self.subTest(path=path_name):
                    path = Path(temporary) / path_name
                    path.write_bytes(b"\xff")
                    with mock.patch.object(desktop_keeper, path_name, path):
                        with self.assertRaisesRegex(
                            desktop_keeper.KeeperError, "Invalid UTF-8"
                        ):
                            getattr(desktop_keeper, load_name)()
                    self.assertEqual(path.read_bytes(), b"\xff")

    def test_failed_process_start_is_reported_without_argument_contents(self) -> None:
        error = OSError(7, "Argument list too long")
        with mock.patch.object(desktop_keeper.subprocess, "run", side_effect=error):
            with self.assertRaises(desktop_keeper.KeeperError) as caught:
                desktop_keeper.run_command(["/usr/bin/osascript", "private filename"])
        self.assertIn("Argument list too long", str(caught.exception))
        self.assertNotIn("private filename", str(caught.exception))

    def test_process_timeout_does_not_report_argument_contents(self) -> None:
        error = subprocess.TimeoutExpired(["/usr/bin/osascript", "private filename"], 1)
        with mock.patch.object(desktop_keeper.subprocess, "run", side_effect=error):
            with self.assertRaises(desktop_keeper.KeeperError) as caught:
                desktop_keeper.run_command(["/usr/bin/osascript", "private filename"])
        self.assertIn("Command timed out", str(caught.exception))
        self.assertNotIn("private filename", str(caught.exception))


class StateSafetyTests(IsolatedTestCase):
    def test_linked_state_files_are_refused_before_read_or_truncate(self):
        root = desktop_keeper.APP_DIR
        root.mkdir(parents=True)
        target = root.parent / "fixture"
        target.write_bytes(b"fixture data")
        target.chmod(0o644)
        for linked in (os.symlink, os.link):
            for path, operation in (
                (desktop_keeper.STORE_PATH, desktop_keeper.load_store),
                (desktop_keeper.SETTINGS_PATH, desktop_keeper.load_settings),
                (
                    root / "watch.log",
                    lambda: desktop_keeper.clear_log_file(root / "watch.log"),
                ),
                (
                    root / "watch.log",
                    lambda: desktop_keeper.rotate_log_file(root / "watch.log", "test"),
                ),
            ):
                with self.subTest(kind=linked.__name__, operation=operation):
                    linked(target, path)
                    with self.assertRaises(desktop_keeper.KeeperError):
                        operation()
                    path.unlink()
                    self.assertEqual(target.read_bytes(), b"fixture data")
                    self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
                    self.assertFalse((root / "watch-test.log").exists())

    def test_redirected_state_root_is_refused(self):
        root = desktop_keeper.APP_DIR
        root.parent.mkdir(parents=True)
        other = root.parent / "fixture"
        other.mkdir(mode=0o755)
        before = other.stat().st_mode
        root.symlink_to(other, target_is_directory=True)
        with self.assertRaises(desktop_keeper.KeeperError):
            desktop_keeper.ensure_private_app_dir()
        self.assertEqual(other.stat().st_mode, before)
        self.assertEqual(list(other.iterdir()), [])

    def test_invalid_stored_icon_coordinates_are_reported(self):
        with self.assertRaisesRegex(desktop_keeper.KeeperError, "bad position"):
            desktop_keeper.validate_icon(
                {"name": "Fixture", "x": 10**400, "y": 0}, "fixture", 1
            )

    def test_interrupted_delete_restores_previous_store(self) -> None:
        old_store = profile_store()
        with tempfile.TemporaryDirectory() as temporary:
            with (
                mock.patch.object(
                    desktop_keeper, "LAUNCH_AGENT_PATH", Path(temporary) / "missing"
                ),
                mock.patch.object(
                    desktop_keeper, "store_write_lock", return_value=nullcontext()
                ),
                mock.patch.object(desktop_keeper, "agent_loaded", return_value=False),
                mock.patch.object(desktop_keeper, "load_store", return_value=old_store),
                mock.patch.object(
                    desktop_keeper,
                    "save_store",
                    side_effect=[KeyboardInterrupt(), None],
                ) as save,
            ):
                with self.assertRaisesRegex(
                    desktop_keeper.KeeperError, "no layout was deleted"
                ):
                    desktop_keeper.delete_saved_profile(
                        "known", old_store["profiles"]["known"]
                    )
        self.assertEqual(save.call_count, 2)
        self.assertEqual(save.call_args_list[1].args[0], old_store)

    def test_interrupted_delete_rollback_reports_incomplete_recovery(self) -> None:
        old_store = profile_store()
        with tempfile.TemporaryDirectory() as temporary:
            with (
                mock.patch.object(
                    desktop_keeper, "LAUNCH_AGENT_PATH", Path(temporary) / "missing"
                ),
                mock.patch.object(
                    desktop_keeper, "store_write_lock", return_value=nullcontext()
                ),
                mock.patch.object(desktop_keeper, "agent_loaded", return_value=False),
                mock.patch.object(desktop_keeper, "load_store", return_value=old_store),
                mock.patch.object(
                    desktop_keeper,
                    "save_store",
                    side_effect=[
                        desktop_keeper.KeeperError("write failed"),
                        KeyboardInterrupt(),
                    ],
                ),
            ):
                with self.assertRaisesRegex(
                    desktop_keeper.KeeperError, "Rollback was incomplete"
                ):
                    desktop_keeper.delete_saved_profile(
                        "known", old_store["profiles"]["known"]
                    )

    def test_interrupted_delete_restores_real_store_after_write(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            app_dir = Path(temporary) / "Desktop-Keeper"
            store_path = app_dir / "layouts.json"
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "STORE_PATH", store_path),
                mock.patch.object(
                    desktop_keeper, "LAUNCH_AGENT_PATH", Path(temporary) / "missing"
                ),
                mock.patch.object(desktop_keeper, "agent_loaded", return_value=False),
            ):
                desktop_keeper.save_profile("known", "Display", [], SAVED_ICONS)
                original = desktop_keeper.load_store()
                save_store = desktop_keeper.save_store
                calls = 0

                def save_then_interrupt(store: dict[str, object]) -> None:
                    nonlocal calls
                    calls += 1
                    save_store(store)
                    if calls == 1:
                        raise KeyboardInterrupt

                with mock.patch.object(
                    desktop_keeper, "save_store", side_effect=save_then_interrupt
                ):
                    with self.assertRaisesRegex(
                        desktop_keeper.KeeperError, "no layout was deleted"
                    ):
                        desktop_keeper.delete_saved_profile(
                            "known", original["profiles"]["known"]
                        )
                self.assertEqual(desktop_keeper.load_store(), original)
                self.assertEqual(calls, 2)

    def test_interrupted_helper_stop_does_not_claim_helper_recovery(self) -> None:
        original = profile_store()
        with tempfile.TemporaryDirectory() as temporary:
            plist = Path(temporary) / "agent.plist"
            plist.write_bytes(
                plistlib.dumps(
                    {"ProgramArguments": [sys.executable, "-u", str(SCRIPT_PATH)]}
                )
            )
            with (
                mock.patch.object(desktop_keeper, "LAUNCH_AGENT_PATH", plist),
                mock.patch.object(
                    desktop_keeper, "store_write_lock", return_value=nullcontext()
                ),
                mock.patch.object(
                    desktop_keeper, "agent_loaded", side_effect=[True, True]
                ),
                mock.patch.object(
                    desktop_keeper,
                    "current_display_profile",
                    return_value=("known", "Display", []),
                ),
                mock.patch.object(desktop_keeper, "load_store", return_value=original),
                mock.patch.object(
                    desktop_keeper, "stop_agent", side_effect=KeyboardInterrupt
                ),
                mock.patch.object(desktop_keeper, "save_store") as save,
                mock.patch.object(desktop_keeper, "bootstrap_agent") as bootstrap,
            ):
                with self.assertRaisesRegex(
                    desktop_keeper.KeeperError, "Check helper status"
                ):
                    desktop_keeper.delete_saved_profile(
                        "known", original["profiles"]["known"]
                    )
                save.assert_not_called()
                bootstrap.assert_not_called()

    def test_store_lock_excludes_another_process(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            app_dir = Path(temporary) / "Desktop-Keeper"
            program = (
                "import fcntl, os, sys\n"
                "fd = os.open(sys.argv[1], os.O_RDONLY)\n"
                "try:\n"
                "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                "except BlockingIOError:\n"
                "    sys.exit(0)\n"
                "sys.exit(1)\n"
            )
            with mock.patch.object(desktop_keeper, "APP_DIR", app_dir):
                with desktop_keeper.store_write_lock():
                    result = subprocess.run(
                        [sys.executable, "-B", "-c", program, temporary],
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_interrupt_during_lock_setup_releases_lock(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            app_dir = Path(temporary) / "Desktop-Keeper"
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "STORE_LOCK_TIMEOUT", 0.1),
            ):
                with mock.patch.object(
                    desktop_keeper,
                    "ensure_private_app_dir",
                    side_effect=KeyboardInterrupt,
                ):
                    with self.assertRaises(KeyboardInterrupt):
                        with desktop_keeper.store_write_lock():
                            self.fail("lock setup should have been interrupted")
                with desktop_keeper.store_write_lock():
                    self.assertTrue(app_dir.exists())

    def test_store_lock_wait_is_bounded_without_mutating_state(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            app_dir = Path(temporary) / "Desktop-Keeper"
            held = threading.Event()
            release = threading.Event()

            def hold_lock() -> None:
                with desktop_keeper.store_write_lock():
                    held.set()
                    release.wait(3)

            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "STORE_LOCK_TIMEOUT", 0.1),
            ):
                worker = threading.Thread(target=hold_lock)
                worker.start()
                try:
                    self.assertTrue(held.wait(2))
                    with self.assertRaisesRegex(
                        desktop_keeper.KeeperError, "state is busy"
                    ):
                        with desktop_keeper.store_write_lock():
                            self.fail("acquired a lock held by another operation")
                finally:
                    release.set()
                    worker.join(3)
                self.assertFalse(worker.is_alive())

    def test_uninstall_preserves_files_if_service_still_loaded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            app_dir = Path(temporary) / "Desktop-Keeper"
            app_dir.mkdir()
            saved = app_dir / "layouts.json"
            saved.write_text("saved data")
            plist = Path(temporary) / "agent.plist"
            plist.write_text("existing agent")
            results = [
                subprocess.CompletedProcess([], 1, "", "No such file or directory"),
                subprocess.CompletedProcess([], 1, "", "Permission denied"),
                subprocess.CompletedProcess([], 0, "state = running", ""),
            ]
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "LAUNCH_AGENT_PATH", plist),
                mock.patch.object(desktop_keeper, "run_command", side_effect=results),
            ):
                with self.assertRaisesRegex(desktop_keeper.KeeperError, "still loaded"):
                    desktop_keeper.command_uninstall(argparse.Namespace())
            self.assertEqual(saved.read_text(), "saved data")
            self.assertTrue(plist.exists())

    def test_launch_agent_status_rejects_unknown_error(self) -> None:
        result = subprocess.CompletedProcess([], 3, "", "Permission denied")
        with mock.patch.object(desktop_keeper, "run_command", return_value=result):
            with self.assertRaisesRegex(desktop_keeper.KeeperError, "Cannot determine"):
                desktop_keeper.launch_agent_status()

    def test_doctor_reports_unhealthy_service_as_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "missing"
            output = io.StringIO()
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", path),
                mock.patch.object(desktop_keeper, "STORE_PATH", path / "layouts.json"),
                mock.patch.object(
                    desktop_keeper, "LAUNCH_AGENT_PATH", path / "agent.plist"
                ),
                mock.patch.object(
                    desktop_keeper,
                    "log_paths",
                    return_value=(path / "out", path / "err"),
                ),
                mock.patch.object(
                    desktop_keeper,
                    "launch_agent_python_executable",
                    return_value=Path("/usr/bin/python3"),
                ),
                mock.patch.object(
                    desktop_keeper,
                    "current_display_profile",
                    return_value=("known", "Display", []),
                ),
                mock.patch.object(
                    desktop_keeper, "fetch_desktop_layout", return_value=[]
                ),
                mock.patch.object(
                    desktop_keeper,
                    "launch_agent_status",
                    return_value=(True, "loaded but unhealthy"),
                ),
                redirect_stdout(output),
            ):
                self.assertEqual(desktop_keeper.command_doctor(argparse.Namespace()), 1)
            self.assertIn(
                "[FAIL] LaunchAgent state: loaded but unhealthy", output.getvalue()
            )

    def test_stop_verifies_absence_even_after_success(self) -> None:
        cases = [
            (0, True),
            (112, True),
            (113, False),
        ]
        for status_code, fails in cases:
            with self.subTest(status_code=status_code):
                outputs = [
                    subprocess.CompletedProcess([], 0, "", ""),
                    subprocess.CompletedProcess([], status_code, "", ""),
                ]
                with mock.patch.object(
                    desktop_keeper, "run_command", side_effect=outputs
                ):
                    if fails:
                        with self.assertRaises(desktop_keeper.KeeperError):
                            desktop_keeper.stop_agent()
                    else:
                        desktop_keeper.stop_agent()

    def test_delete_rejects_profile_changed_after_confirmation(self) -> None:
        old_store = profile_store()
        new_store = profile_store(icons=MOVED_ICONS)
        args = argparse.Namespace(current=True, fingerprint=None, yes=True)
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Display", []),
            ),
            mock.patch.object(
                desktop_keeper, "load_store", side_effect=[old_store, new_store]
            ),
            mock.patch.object(
                desktop_keeper, "store_write_lock", return_value=nullcontext()
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=False),
            mock.patch.object(desktop_keeper, "save_store") as save,
            redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(
                desktop_keeper.KeeperError, "changed or was deleted"
            ):
                desktop_keeper.command_delete(args)
        save.assert_not_called()

    def test_delete_confirmation_does_not_delete_newer_layout(self) -> None:
        old_store = profile_store()
        new_store = profile_store(icons=MOVED_ICONS)
        args = argparse.Namespace(current=True, fingerprint=None, yes=False)
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Display", []),
            ),
            mock.patch.object(
                desktop_keeper, "load_store", side_effect=[old_store, new_store]
            ),
            mock.patch.object(
                desktop_keeper, "store_write_lock", return_value=nullcontext()
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=False),
            mock.patch.object(desktop_keeper.sys.stdin, "isatty", return_value=True),
            mock.patch.object(desktop_keeper, "confirm", return_value=True),
            mock.patch.object(desktop_keeper, "save_store") as save,
            redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(
                desktop_keeper.KeeperError, "changed or was deleted"
            ):
                desktop_keeper.command_delete(args)
        save.assert_not_called()

    def test_manual_restore_rejects_profile_changed_before_finder(self) -> None:
        args = argparse.Namespace(fingerprint=None, dry_run=False)
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Display", []),
            ),
            mock.patch.object(
                desktop_keeper,
                "load_store",
                side_effect=[profile_store(), profile_store(icons=MOVED_ICONS)],
            ),
            mock.patch.object(
                desktop_keeper, "store_write_lock", return_value=nullcontext()
            ),
            mock.patch.object(desktop_keeper, "restore_desktop_layout") as restore,
        ):
            with self.assertRaisesRegex(
                desktop_keeper.KeeperError, "changed or was deleted"
            ):
                desktop_keeper.command_restore(args)
        restore.assert_not_called()

    def test_manual_restore_stops_retry_when_profile_changes(self) -> None:
        old_store = profile_store()
        changed_store = profile_store(icons=MOVED_ICONS)
        args = argparse.Namespace(fingerprint=None, dry_run=False)
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Display", []),
            ),
            mock.patch.object(
                desktop_keeper,
                "load_store",
                side_effect=[old_store, old_store, changed_store],
            ),
            mock.patch.object(
                desktop_keeper, "store_write_lock", side_effect=lambda: nullcontext()
            ),
            mock.patch.object(desktop_keeper, "require_display_profile"),
            mock.patch.object(desktop_keeper.time, "sleep"),
            mock.patch.object(
                desktop_keeper,
                "restore_desktop_layout",
                side_effect=desktop_keeper.TransientKeeperError("busy"),
            ) as restore,
        ):
            with self.assertRaisesRegex(
                desktop_keeper.KeeperError, "Some items may already have moved"
            ):
                desktop_keeper.command_restore(args)
        restore.assert_called_once_with(SAVED_ICONS, retry=False)

    def test_manual_restore_checks_current_display_for_explicit_other_profile(
        self,
    ) -> None:
        args = argparse.Namespace(fingerprint="other", dry_run=False)
        store = profile_store("other")
        with (
            mock.patch.object(
                desktop_keeper, "canonical_fingerprint", return_value="other"
            ),
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("current", "Display", []),
            ),
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(
                desktop_keeper, "store_write_lock", return_value=nullcontext()
            ),
            mock.patch.object(desktop_keeper, "require_display_profile") as verify,
            mock.patch.object(
                desktop_keeper, "restore_desktop_layout", return_value=(2, 0)
            ) as restore,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(desktop_keeper.command_restore(args), 0)
        verify.assert_called_once_with("current")
        restore.assert_called_once_with(SAVED_ICONS, retry=False)

    def test_delete_reports_actual_helper_status_after_success(self) -> None:
        outcomes = [
            ((True, "running"), True),
            ((True, "loaded but unhealthy"), False),
            ((False, "not loaded"), False),
            (desktop_keeper.KeeperError("status unavailable"), False),
        ]
        for outcome, healthy in outcomes:
            with self.subTest(outcome=outcome):
                output = io.StringIO()
                args = argparse.Namespace(current=True, fingerprint=None, yes=True)
                status = (
                    {"side_effect": outcome}
                    if isinstance(outcome, BaseException)
                    else {"return_value": outcome}
                )
                with (
                    mock.patch.object(
                        desktop_keeper,
                        "current_display_profile",
                        return_value=("known", "Display", []),
                    ),
                    mock.patch.object(
                        desktop_keeper, "load_store", return_value=profile_store()
                    ),
                    mock.patch.object(
                        desktop_keeper, "agent_loaded", return_value=True
                    ),
                    mock.patch.object(
                        desktop_keeper, "delete_saved_profile", return_value=True
                    ),
                    mock.patch.object(desktop_keeper, "launch_agent_status", **status),
                    redirect_stdout(output),
                ):
                    self.assertEqual(desktop_keeper.command_delete(args), 0)
                text = output.getvalue()
                self.assertIn("Deleted saved layout:", text)
                self.assertEqual("No action is required now." in text, healthy)
                if not healthy:
                    self.assertIn("doctor", text)
                    self.assertNotIn("Background helper: running.", text)

    def test_delete_commits_when_post_delete_status_is_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            app_dir = Path(temporary) / "Desktop-Keeper"
            output = io.StringIO()
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(
                    desktop_keeper, "STORE_PATH", app_dir / "layouts.json"
                ),
                mock.patch.object(
                    desktop_keeper, "LAUNCH_AGENT_PATH", Path(temporary) / "missing"
                ),
                mock.patch.object(desktop_keeper, "agent_loaded", return_value=True),
                mock.patch.object(
                    desktop_keeper,
                    "current_display_profile",
                    return_value=("current", "Display", []),
                ),
                mock.patch.object(
                    desktop_keeper,
                    "launch_agent_status",
                    side_effect=desktop_keeper.KeeperError("unavailable"),
                ),
                redirect_stdout(output),
            ):
                desktop_keeper.save_profile("old", "Old", [], SAVED_ICONS)
                args = argparse.Namespace(current=False, fingerprint="old", yes=True)
                self.assertEqual(desktop_keeper.command_delete(args), 0)
                result = desktop_keeper.load_store()
            self.assertNotIn("old", result["profiles"])
            self.assertIn("old", result["deleted_fingerprints"])
            self.assertIn("Deleted saved layout:", output.getvalue())
            self.assertIn("state could not be verified", output.getvalue())
            self.assertNotIn("No action is required", output.getvalue())

    def test_manual_dry_run_does_not_lock_or_change_finder(self) -> None:
        args = argparse.Namespace(fingerprint=None, dry_run=True)
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Display", []),
            ),
            mock.patch.object(
                desktop_keeper, "load_store", return_value=profile_store()
            ),
            mock.patch.object(desktop_keeper, "store_write_lock") as lock,
            mock.patch.object(desktop_keeper, "restore_desktop_layout") as restore,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(desktop_keeper.command_restore(args), 0)
        lock.assert_not_called()
        restore.assert_not_called()

    def test_manual_restore_checks_display_before_retry(self) -> None:
        store = profile_store()
        args = argparse.Namespace(fingerprint=None, dry_run=False)
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Display", []),
            ),
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(
                desktop_keeper, "store_write_lock", side_effect=lambda: nullcontext()
            ),
            mock.patch.object(
                desktop_keeper,
                "require_display_profile",
                side_effect=[
                    None,
                    desktop_keeper.DisplayChangedError("display changed"),
                ],
            ),
            mock.patch.object(desktop_keeper.time, "sleep"),
            mock.patch.object(
                desktop_keeper,
                "restore_desktop_layout",
                side_effect=desktop_keeper.TransientKeeperError("busy"),
            ) as restore,
        ):
            with self.assertRaisesRegex(
                desktop_keeper.KeeperError,
                "display changed.*Some items may already have moved",
            ):
                desktop_keeper.command_restore(args)
        restore.assert_called_once_with(SAVED_ICONS, retry=False)

    def test_manual_restore_reports_possible_partial_change_on_timeout(self) -> None:
        args = argparse.Namespace(fingerprint=None, dry_run=False)
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Display", []),
            ),
            mock.patch.object(
                desktop_keeper, "load_store", return_value=profile_store()
            ),
            mock.patch.object(
                desktop_keeper, "store_write_lock", return_value=nullcontext()
            ),
            mock.patch.object(desktop_keeper, "require_display_profile"),
            mock.patch.object(
                desktop_keeper,
                "restore_desktop_layout",
                side_effect=desktop_keeper.KeeperError("Finder timed out"),
            ),
        ):
            with self.assertRaisesRegex(
                desktop_keeper.KeeperError,
                "timed out.*Some items may already have moved",
            ):
                desktop_keeper.command_restore(args)

    def test_manual_restore_interrupt_warns_only_after_finder_starts(self) -> None:
        for phase in ("before", "finder", "retry_wait"):
            with self.subTest(phase=phase):
                args = argparse.Namespace(fingerprint=None, dry_run=False)
                error_output = io.StringIO()
                verify_error = KeyboardInterrupt if phase == "before" else None
                finder_error = (
                    desktop_keeper.TransientKeeperError("busy")
                    if phase == "retry_wait"
                    else KeyboardInterrupt
                )
                with (
                    mock.patch.object(
                        desktop_keeper,
                        "current_display_profile",
                        return_value=("known", "Display", []),
                    ),
                    mock.patch.object(
                        desktop_keeper, "load_store", return_value=profile_store()
                    ),
                    mock.patch.object(
                        desktop_keeper, "store_write_lock", return_value=nullcontext()
                    ),
                    mock.patch.object(
                        desktop_keeper,
                        "require_display_profile",
                        side_effect=verify_error,
                    ),
                    mock.patch.object(
                        desktop_keeper,
                        "restore_desktop_layout",
                        side_effect=finder_error,
                    ),
                    mock.patch.object(
                        desktop_keeper.time, "sleep", side_effect=KeyboardInterrupt
                    ),
                    redirect_stderr(error_output),
                ):
                    with self.assertRaises(KeyboardInterrupt):
                        desktop_keeper.command_restore(args)
                self.assertEqual(
                    "Some items may already have moved" in error_output.getvalue(),
                    phase != "before",
                )

    def test_explicit_restore_requires_current_display_but_preview_does_not(
        self,
    ) -> None:
        args = argparse.Namespace(fingerprint="other", dry_run=True)
        with (
            mock.patch.object(
                desktop_keeper, "canonical_fingerprint", return_value="other"
            ),
            mock.patch.object(
                desktop_keeper, "load_store", return_value=profile_store("other")
            ),
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                side_effect=desktop_keeper.KeeperError("display unavailable"),
            ) as display,
            mock.patch.object(desktop_keeper, "restore_desktop_layout") as restore,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(desktop_keeper.command_restore(args), 0)
            display.assert_not_called()
            args.dry_run = False
            with self.assertRaisesRegex(
                desktop_keeper.KeeperError, "display unavailable"
            ):
                desktop_keeper.command_restore(args)
        restore.assert_not_called()


RIGHT_ALIGNED_ICONS = [
    {"name": "One", "x": 900, "y": 100},
    {"name": "Two", "x": 900, "y": 200},
]
MOVED_ICONS = [
    {"name": "One", "x": 120, "y": 100},
    {"name": "Two", "x": 200, "y": 200},
]


class FakeClock:
    def __init__(self, interval: float, poll_limit: int) -> None:
        self.interval = interval
        self.poll_limit = poll_limit
        self.now = 0.0
        self.polls = 0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if seconds == self.interval:
            self.polls += 1
            if self.polls >= self.poll_limit:
                raise KeyboardInterrupt


def watch_args(save_delay: float = 2.0) -> argparse.Namespace:
    return argparse.Namespace(interval=1.0, restore_delay=0.0, save_delay=save_delay)


def profile_store(
    fingerprint: str = "known",
    icons: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "version": 1,
        "profiles": {
            fingerprint: {
                "display_fingerprint": fingerprint,
                "icons": icons if icons is not None else SAVED_ICONS,
            }
        },
        "deleted_fingerprints": [],
    }


class LogTailTests(IsolatedTestCase):
    def test_unreadable_log_returns_failure_and_doctor_tail_remains_diagnostic(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "watch.log"
            path.write_text("activity")
            args = argparse.Namespace(
                clear=False,
                rotate=False,
                paths=False,
                errors=False,
                activity=True,
                lines=5,
            )
            stdout, stderr = io.StringIO(), io.StringIO()
            with (
                mock.patch.object(
                    desktop_keeper, "log_paths", return_value=(path, path)
                ),
                mock.patch.object(os, "open", side_effect=PermissionError("denied")),
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                self.assertEqual(desktop_keeper.command_log(args), 1)
                self.assertIn("Could not read", desktop_keeper.tail_text(path))
            self.assertIn("Could not read", stderr.getvalue())

    def test_log_actions_are_mutually_exclusive(self):
        for flags in (
            ["--paths", "--clear"],
            ["--paths", "--rotate"],
            ["--rotate", "--clear"],
        ):
            with (
                self.subTest(flags=flags),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                desktop_keeper.build_parser().parse_args(["log", *flags])

    def test_rotate_refuses_running_agent_and_preserves_open_stream(self):
        desktop_keeper.ensure_private_app_dir()
        path = desktop_keeper.log_paths()[0]
        desktop_keeper.write_private_bytes(path, b"before\n")
        args = desktop_keeper.build_parser().parse_args(
            ["log", "--rotate", "--activity"]
        )
        with (
            path.open("ab") as writer,
            mock.patch.object(
                desktop_keeper, "agent_loaded", side_effect=[True, False]
            ),
        ):
            with self.assertRaisesRegex(desktop_keeper.KeeperError, "Stop"):
                args.func(args)
            self.assertEqual(path.read_bytes(), b"before\n")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(args.func(args), 0)
            writer.write(b"late line\n")
        archives = list(path.parent.glob("watch-*.log"))
        self.assertEqual(len(archives), 1)
        self.assertEqual(archives[0].read_bytes(), b"before\nlate line\n")
        self.assertEqual(path.read_bytes(), b"")

    def test_tail_preserves_line_splitting_and_invalid_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "watch.log"
            path.write_bytes(b"first\r\nsecond\rthird\xe2\x80\xa8fourth\xff")
            self.assertEqual(
                desktop_keeper.tail_text(path, 3), "second\nthird\nfourth\ufffd"
            )


class DisplaySummaryTests(IsolatedTestCase):
    @staticmethod
    def display_item(*, pixels: str = "2940 x 1912") -> dict[str, str]:
        return {
            "_name": "Color LCD",
            "_spdisplays_display-vendor-id": "610",
            "_spdisplays_display-product-id": "a046",
            "_spdisplays_displayID": "1",
            "_spdisplays_pixels": pixels,
            "spdisplays_resolution": "1470 x 956 @ 60.00Hz",
            "spdisplays_main": "spdisplays_yes",
        }

    def test_visible_summary_omits_resolution_without_weakening_fingerprint(
        self,
    ) -> None:
        first_fingerprint, first_summary, first_details = (
            desktop_keeper.display_fingerprint_from_items([self.display_item()])
        )
        second_fingerprint, second_summary, _ = (
            desktop_keeper.display_fingerprint_from_items(
                [self.display_item(pixels="2560 x 1664")]
            )
        )

        self.assertEqual(first_summary, "Color LCD")
        self.assertEqual(second_summary, "Color LCD")
        self.assertNotIn("2940 x 1912", first_summary)
        self.assertNotEqual(first_fingerprint, second_fingerprint)
        self.assertEqual(first_details[0]["pixels"], "2940 x 1912")

    def test_resolution_round_trip_returns_original_fingerprint(self) -> None:
        original = self.display_item()
        changed = self.display_item(pixels="2560 x 1664")
        first = desktop_keeper.display_fingerprint_from_items([original])[0]
        middle = desktop_keeper.display_fingerprint_from_items([changed])[0]
        returned = desktop_keeper.display_fingerprint_from_items([dict(original)])[0]
        self.assertNotEqual(first, middle)
        self.assertEqual(first, returned)

    def test_unreadable_or_invalid_finder_settings_fail_closed(self) -> None:
        invalid = [True, 0, -1, float("inf"), "64"]
        for value in invalid:
            with self.subTest(value=value):
                xml = plistlib.dumps(
                    {
                        "DesktopViewSettings": {
                            "IconViewSettings": {"iconSize": value, "gridSpacing": 54}
                        }
                    },
                    fmt=plistlib.FMT_XML,
                ).decode()
                with mock.patch.object(
                    desktop_keeper,
                    "run_command",
                    return_value=subprocess.CompletedProcess([], 0, xml, ""),
                ):
                    with self.assertRaises(desktop_keeper.TransientKeeperError):
                        desktop_keeper.desktop_view_settings()

        for output in ("<plist><dict>", "<plist><dict/></plist>"):
            with (
                self.subTest(output=output),
                mock.patch.object(
                    desktop_keeper,
                    "run_command",
                    return_value=subprocess.CompletedProcess([], 0, output, ""),
                ),
            ):
                with self.assertRaises(desktop_keeper.TransientKeeperError):
                    desktop_keeper.desktop_view_settings()

    def test_setting_change_during_display_sample_fails_closed(self) -> None:
        item = self.display_item()
        payload = {"SPDisplaysDataType": [{"spdisplays_ndrvs": [item]}]}
        with (
            mock.patch.object(
                desktop_keeper,
                "desktop_view_settings",
                side_effect=[
                    {"icon_size": 64.0, "grid_spacing": 54.0},
                    {"icon_size": 80.0, "grid_spacing": 54.0},
                ],
            ),
            mock.patch.object(
                desktop_keeper,
                "run_command",
                return_value=subprocess.CompletedProcess(
                    [], 0, json.dumps(payload), ""
                ),
            ),
            self.assertRaises(desktop_keeper.DisplayChangedError),
        ):
            desktop_keeper.current_display_profile()

    def test_deleted_setup_blocks_new_automatic_profile(self) -> None:
        snapshot = desktop_keeper.DisplaySnapshot(
            [], "base", {"icon_size": 64.0, "grid_spacing": 54.0}
        )
        fingerprint = desktop_keeper.desktop_profile_fingerprint(
            "base", snapshot.view_settings
        )
        store = {"version": 1, "profiles": {}, "deleted_fingerprints": [fingerprint]}
        with (
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(desktop_keeper, "save_store") as save,
        ):
            self.assertFalse(
                desktop_keeper.save_profile_locked(
                    fingerprint, "Display", snapshot, SAVED_ICONS, require_absent=True
                )
            )
        save.assert_not_called()
        self.assertEqual(store["deleted_fingerprints"], [fingerprint])
        self.assertTrue(desktop_keeper.profile_is_deleted(fingerprint, store))

    def test_failed_final_check_does_not_write_or_replace_existing_profile(
        self,
    ) -> None:
        view = {"icon_size": 64.0, "grid_spacing": 54.0}
        snapshot = desktop_keeper.DisplaySnapshot([], "base", view)
        fingerprint = desktop_keeper.desktop_profile_fingerprint("base", view)
        store = profile_store("existing", MOVED_ICONS)
        original = json.loads(json.dumps(store))
        with (
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(desktop_keeper, "save_store") as save,
            mock.patch.object(
                desktop_keeper,
                "require_display_profile",
                side_effect=desktop_keeper.DisplayChangedError("view changed"),
            ),
            self.assertRaises(desktop_keeper.DisplayChangedError),
        ):
            desktop_keeper.save_profile_locked(
                fingerprint, "Display", snapshot, SAVED_ICONS, require_absent=True
            )
        self.assertEqual(store, original)
        save.assert_not_called()

    def test_explicit_save_keeps_other_profile_and_deleted_marker(self) -> None:
        view = {"icon_size": 64.0, "grid_spacing": 54.0}
        snapshot = desktop_keeper.DisplaySnapshot([], "base", view)
        fingerprint = desktop_keeper.desktop_profile_fingerprint("base", view)
        existing = {"icons": MOVED_ICONS, "label": "Existing"}
        store = {
            "version": 1,
            "profiles": {"other": existing},
            "deleted_fingerprints": ["other-deleted"],
        }
        with (
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(desktop_keeper, "save_store") as save,
            mock.patch.object(desktop_keeper, "require_display_profile"),
        ):
            self.assertTrue(
                desktop_keeper.save_profile_locked(
                    fingerprint,
                    "Display",
                    snapshot,
                    SAVED_ICONS,
                    reactivate_deleted=True,
                )
            )
        saved = save.call_args.args[0]
        self.assertEqual(saved["profiles"]["other"], existing)
        self.assertEqual(saved["deleted_fingerprints"], ["other-deleted"])
        self.assertEqual(saved["profiles"][fingerprint]["desktop_view_settings"], view)
        self.assertFalse(desktop_keeper.profile_is_deleted(fingerprint, saved))

    def test_new_combinations_preserve_existing_store_on_disk(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            app = Path(temporary) / "app"
            path = app / "layouts.json"
            existing = {
                "display_fingerprint": "existing",
                "icons": MOVED_ICONS,
                "label": "Existing",
            }
            original = {
                "version": 1,
                "profiles": {"existing": existing},
                "deleted_fingerprints": ["other-deleted"],
            }
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app),
                mock.patch.object(desktop_keeper, "STORE_PATH", path),
                mock.patch.object(desktop_keeper, "require_display_profile"),
            ):
                desktop_keeper.save_store(original)
                fingerprints = []
                for icon, grid in ((64.0, 54.0), (80.0, 54.0), (80.0, 70.0)):
                    view = {"icon_size": icon, "grid_spacing": grid}
                    snapshot = desktop_keeper.DisplaySnapshot([], "base", view)
                    fp = desktop_keeper.desktop_profile_fingerprint("base", view)
                    self.assertTrue(
                        desktop_keeper.save_profile_locked(
                            fp, "Display", snapshot, SAVED_ICONS, require_absent=True
                        )
                    )
                    fingerprints.append(fp)
                stored = desktop_keeper.load_store()
            self.assertEqual(len(set(fingerprints)), 3)
            self.assertEqual(stored["profiles"]["existing"]["icons"], MOVED_ICONS)
            self.assertEqual(stored["profiles"]["existing"]["label"], "Existing")
            self.assertEqual(stored["deleted_fingerprints"], ["other-deleted"])
            for fp in fingerprints:
                self.assertEqual(stored["profiles"][fp]["icons"], SAVED_ICONS)
                self.assertIn("desktop_view_settings", stored["profiles"][fp])

    def test_list_description_identifies_settings_with_custom_label(self) -> None:
        profile = {
            "label": "Office",
            "label_is_custom": True,
            "desktop_view_settings": {"icon_size": 64.0, "grid_spacing": 54.0},
        }
        self.assertEqual(
            desktop_keeper.profile_list_description(profile, "fallback"),
            "Office [icon 64, grid 54]",
        )

    def test_finder_view_changes_produce_distinct_profiles_and_round_trip(self) -> None:
        for count in (1, 2, 3):
            displays = [
                dict(
                    self.display_item(),
                    _name=f"Display {i}",
                    _spdisplays_displayID=str(i),
                )
                for i in range(count)
            ]
            payload = {"SPDisplaysDataType": [{"spdisplays_ndrvs": displays}]}
            finder_settings = {"iconSize": 64, "gridSpacing": 54}

            def run_command(
                argv, timeout=30, payload=payload, settings=finder_settings
            ):
                if argv[0] == desktop_keeper.SYSTEM_PROFILER:
                    return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")
                if argv[0] == "/usr/bin/defaults":
                    return subprocess.CompletedProcess(
                        argv,
                        0,
                        plistlib.dumps(
                            {"DesktopViewSettings": {"IconViewSettings": settings}},
                            fmt=plistlib.FMT_XML,
                        ).decode(),
                        "",
                    )
                self.fail(f"Unexpected settings read: {argv}")

            with mock.patch.object(
                desktop_keeper, "run_command", side_effect=run_command
            ):
                original = desktop_keeper.current_display_profile()[0]
                fingerprints = {original}
                for icon_size, grid_spacing in ((80, 54), (64, 70), (80, 70)):
                    with self.subTest(
                        displays=count, icon=icon_size, grid=grid_spacing
                    ):
                        finder_settings.update(
                            iconSize=icon_size, gridSpacing=grid_spacing
                        )
                        fingerprint, _, snapshot = (
                            desktop_keeper.current_display_profile()
                        )
                        self.assertNotIn(fingerprint, fingerprints)
                        fingerprints.add(fingerprint)
                        self.assertEqual(
                            snapshot.view_settings,
                            {
                                "icon_size": float(icon_size),
                                "grid_spacing": float(grid_spacing),
                            },
                        )
                finder_settings.update(iconSize=64, gridSpacing=54)
                self.assertEqual(desktop_keeper.current_display_profile()[0], original)

    def test_display_guard_rejects_changed_fingerprint(self) -> None:
        with mock.patch.object(
            desktop_keeper, "current_display_profile", return_value=("new", "", [])
        ):
            with self.assertRaises(desktop_keeper.DisplayChangedError):
                desktop_keeper.require_display_profile("old")

    def test_each_display_resolution_and_main_display_affect_fingerprint(self) -> None:
        internal = self.display_item()
        external = dict(
            self.display_item(pixels="3440 x 1440"),
            _name="External",
            _spdisplays_displayID="2",
            spdisplays_main="spdisplays_no",
            spdisplays_resolution="3440 x 1440 @ 100.00Hz",
        )
        original = desktop_keeper.display_fingerprint_from_items([internal, external])[
            0
        ]
        changed_internal = dict(internal, _spdisplays_pixels="2560 x 1664")
        changed_external = dict(external, _spdisplays_pixels="2560 x 1080")
        other_main_internal = dict(internal, spdisplays_main="spdisplays_no")
        other_main_external = dict(external, spdisplays_main="spdisplays_yes")
        for pair in (
            [changed_internal, external],
            [internal, changed_external],
            [changed_internal, changed_external],
            [other_main_internal, other_main_external],
        ):
            with self.subTest(pair=pair):
                self.assertNotEqual(
                    desktop_keeper.display_fingerprint_from_items(pair)[0], original
                )
        self.assertEqual(
            desktop_keeper.display_fingerprint_from_items([external, internal])[0],
            original,
        )

    def test_refresh_rate_is_ignored_but_logical_resolution_is_not(self) -> None:
        item = self.display_item()
        old_fp = desktop_keeper.display_fingerprint_from_items([item])[0]
        refresh_changed = dict(item, spdisplays_resolution="1470 x 956 @ 100.00Hz")
        logical_changed = dict(item, spdisplays_resolution="1280 x 832 @ 60.00Hz")
        self.assertEqual(
            old_fp, desktop_keeper.display_fingerprint_from_items([refresh_changed])[0]
        )
        self.assertNotEqual(
            old_fp, desktop_keeper.display_fingerprint_from_items([logical_changed])[0]
        )

    def test_refresh_rate_changes_on_both_displays_keep_the_same_fingerprint(
        self,
    ) -> None:
        internal = self.display_item()
        external = dict(
            self.display_item(pixels="3440 x 1440"),
            _name="External",
            _spdisplays_displayID="2",
            spdisplays_main="spdisplays_no",
            spdisplays_resolution="3440 x 1440 @ 100.00Hz",
        )
        first = desktop_keeper.display_fingerprint_from_items([internal, external])[0]
        changed_internal = dict(internal, spdisplays_resolution="1470 x 956 @ 120.00Hz")
        changed_external = dict(external, spdisplays_resolution="3440 x 1440 @ 60.00Hz")
        self.assertEqual(
            first,
            desktop_keeper.display_fingerprint_from_items(
                [changed_internal, changed_external]
            )[0],
        )

    def test_automatic_label_uses_saved_name(self) -> None:
        profile = {
            "label": "Color LCD",
            "display_summary": "Color LCD",
            "display_details": [{"name": "Color LCD", "pixels": "2940 x 1912"}],
        }

        self.assertEqual(desktop_keeper.profile_label(profile, "fallback"), "Color LCD")

    def test_custom_label_is_preserved(self) -> None:
        profile = {
            "label": "Studio layout",
            "label_is_custom": True,
            "display_summary": "Color LCD (2940 x 1912)",
            "display_details": [{"name": "Color LCD", "pixels": "2940 x 1912"}],
        }

        self.assertEqual(
            desktop_keeper.profile_label(profile, "fallback"), "Studio layout"
        )

    def test_resaving_automatic_label_uses_new_summary(self) -> None:
        old_summary = "External display"
        record = desktop_keeper.profile_record(
            "known",
            "Color LCD",
            [{"name": "Color LCD", "pixels": "2940 x 1912"}],
            SAVED_ICONS,
            previous={"label": old_summary, "display_summary": old_summary},
        )

        self.assertEqual(record["label"], "Color LCD")

    def test_resaving_preserves_custom_label(self) -> None:
        record = desktop_keeper.profile_record(
            "known",
            "Color LCD",
            [{"name": "Color LCD", "pixels": "2940 x 1912"}],
            SAVED_ICONS,
            previous={
                "label": "Studio layout",
                "display_summary": "Color LCD (2940 x 1912)",
                "label_is_custom": True,
            },
        )

        self.assertEqual(record["label"], "Studio layout")

    def test_saved_layout_list_shows_resolution_for_automatic_label(
        self,
    ) -> None:
        old_summary = "Color LCD (2940 x 1912)"
        store = {
            "version": 1,
            "profiles": {
                "known": {
                    "label": old_summary,
                    "display_summary": old_summary,
                    "display_details": [{"name": "Color LCD", "pixels": "2940 x 1912"}],
                    "saved_at": "2026-08-06T12:00:00+00:00",
                    "icons": SAVED_ICONS,
                }
            },
            "deleted_fingerprints": [],
        }
        stdout = io.StringIO()
        with (
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            redirect_stdout(stdout),
        ):
            result = desktop_keeper.command_list(argparse.Namespace())

        self.assertEqual(result, 0)
        self.assertEqual(
            stdout.getvalue(),
            "1. Color LCD (2940 x 1912) (2 items, saved 2026-08-06T12:00:00+00:00)\n   Fingerprint: known\n",
        )

    def test_list_shows_displays_and_custom_name_on_one_line(self) -> None:
        automatic = {
            "label": "Displays",
            "display_summary": "Displays",
            "display_details": [
                {"name": "Built-in", "pixels": "2000 x 1000", "main": "yes"},
                {"name": "External", "resolution": "3000 x 2000", "main": "no"},
            ],
            "icons": [],
            "saved_at": "timestamp",
        }
        custom = dict(automatic, label="Office", label_is_custom=True)
        stdout = io.StringIO()
        with (
            mock.patch.object(
                desktop_keeper,
                "load_store",
                return_value={"profiles": {"a": automatic, "b": custom}},
            ),
            redirect_stdout(stdout),
        ):
            desktop_keeper.command_list(argparse.Namespace())
        self.assertEqual(
            stdout.getvalue().splitlines(),
            [
                "1. Built-in (2000 x 1000, main display) + External (3000 x 2000) (0 items, saved timestamp)",
                "   Fingerprint: a",
                "2. Office — Built-in (2000 x 1000, main display) + External (3000 x 2000) (0 items, saved timestamp)",
                "   Fingerprint: b",
            ],
        )


class SetupRollbackTests(IsolatedTestCase):
    def setUp(self):
        # Setup transaction tests isolate optional native preparation.
        patcher = mock.patch.object(
            desktop_keeper,
            "prepare_notification_authorization",
            return_value={"ok": True},
        )
        self.prepare_notifications = patcher.start()
        self.addCleanup(patcher.stop)

    def test_interrupted_install_runs_agent_rollback(self) -> None:
        args = desktop_keeper.timing_args()
        with (
            mock.patch.object(
                desktop_keeper, "resolve_agent_timings", return_value=args
            ),
            mock.patch.object(
                desktop_keeper, "read_private_file_if_exists", return_value=None
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=False),
            mock.patch.object(desktop_keeper, "write_launch_agent"),
            mock.patch.object(
                desktop_keeper, "bootstrap_agent", side_effect=KeyboardInterrupt
            ),
            mock.patch.object(
                desktop_keeper, "rollback_agent_install_state", return_value="restored"
            ) as rollback,
            self.assertRaisesRegex(desktop_keeper.KeeperError, "restored"),
        ):
            desktop_keeper.install_and_start_agent_locked(args)
        rollback.assert_called_once_with(None, None, False, stop_current=True)

    def test_interrupted_setup_restores_store_and_settings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            app_dir = Path(directory) / "app"
            app_dir.mkdir()
            store = app_dir / "layouts.json"
            settings = app_dir / "settings.json"
            original = b'{"version": 1, "profiles": {}, "deleted_fingerprints": []}'
            store.write_bytes(original)
            settings.write_bytes(b'{"version": 1, "notifications": "errors"}')
            args = desktop_keeper.setup_args("Desk")
            args.notification_level = "all"

            def change_store(_label):
                store.write_bytes(b"changed")
                return "key", "display", 1

            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "STORE_PATH", store),
                mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings),
                mock.patch.object(
                    desktop_keeper,
                    "save_current_profile_locked",
                    side_effect=change_store,
                ),
                mock.patch.object(
                    desktop_keeper,
                    "install_and_start_agent_locked",
                    side_effect=KeyboardInterrupt,
                ),
                self.assertRaisesRegex(
                    desktop_keeper.KeeperError, "previous layout Store"
                ),
            ):
                desktop_keeper.command_setup(args)
            self.assertEqual(store.read_bytes(), original)
            self.assertEqual(
                json.loads(settings.read_text())["notifications"], "errors"
            )


class StoreTombstoneTests(IsolatedTestCase):
    def setUp(self) -> None:
        self.store_write_lock_patcher = mock.patch.object(
            desktop_keeper,
            "store_write_lock",
            side_effect=lambda **_kwargs: nullcontext(),
        )
        self.store_write_lock = self.store_write_lock_patcher.start()
        self.addCleanup(self.store_write_lock_patcher.stop)

    def test_incompatible_stores_are_left_in_place(self) -> None:
        cases = [
            b'{"version": 999, "profiles": {}, "deleted_fingerprints": []}',
            b'{"profiles": {}, "deleted_fingerprints": []}',
            b'{"version": "1", "profiles": {}, "deleted_fingerprints": []}',
            b'{"version": 0, "profiles": {}, "deleted_fingerprints": []}',
            b'{"version": 1, "profiles": ',
        ]
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            store_path = directory / "layouts.json"
            backup_path = directory / "private-backup.json"
            backup_path.write_bytes(b"private backup")
            with mock.patch.object(desktop_keeper, "STORE_PATH", store_path):
                for content in cases:
                    with self.subTest(content=content):
                        store_path.write_bytes(content)
                        error = None
                        try:
                            desktop_keeper.load_store()
                        except desktop_keeper.KeeperError as exc:
                            error = exc
                        self.assertEqual(
                            store_path.read_bytes() if store_path.exists() else None,
                            content,
                        )
                        self.assertEqual(backup_path.read_bytes(), b"private backup")
                        self.assertEqual(
                            {path.name for path in directory.iterdir()},
                            {"layouts.json", "private-backup.json"},
                        )
                        self.assertIsInstance(error, desktop_keeper.KeeperError)

    def test_setup_does_not_rewrite_incompatible_store_or_settings(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            store_path = directory / "layouts.json"
            settings_path = directory / "settings.json"
            store_path.write_bytes(b'{"version": 999, "profiles": {}}')
            settings_path.write_bytes(b"private settings")
            original_stat = store_path.stat()
            args = argparse.Namespace(notification_level="all", label=None)
            with (
                mock.patch.object(desktop_keeper, "STORE_PATH", store_path),
                mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings_path),
                mock.patch.object(
                    desktop_keeper, "install_and_start_agent_locked"
                ) as install,
                self.assertRaises(desktop_keeper.UnsupportedStoreVersionError),
            ):
                desktop_keeper.command_setup(args)
            self.assertEqual(
                store_path.read_bytes(), b'{"version": 999, "profiles": {}}'
            )
            self.assertEqual(store_path.stat().st_ino, original_stat.st_ino)
            self.assertEqual(settings_path.read_bytes(), b"private settings")
            install.assert_not_called()

    def test_current_store_requires_deleted_fingerprints(self) -> None:
        with self.assertRaises(desktop_keeper.KeeperError):
            desktop_keeper.validate_store({"version": 1, "profiles": {}})

    def test_deleted_fingerprints_are_validated_deduplicated_and_sorted(self) -> None:
        validated = desktop_keeper.validate_store(
            {
                "version": 1,
                "profiles": {
                    "saved": {
                        "display_fingerprint": "saved",
                        "icons": SAVED_ICONS,
                    }
                },
                "deleted_fingerprints": ["z", "saved", "a", "z"],
            }
        )
        self.assertEqual(validated["deleted_fingerprints"], ["a", "z"])

        for invalid in ("deleted", [""], [3]):
            with self.subTest(invalid=invalid):
                with self.assertRaises(desktop_keeper.KeeperError):
                    desktop_keeper.validate_store(
                        {
                            "version": 1,
                            "profiles": {},
                            "deleted_fingerprints": invalid,
                        }
                    )

    def test_background_save_cannot_recreate_deleted_profile(self) -> None:
        store = {
            "version": 1,
            "profiles": {},
            "deleted_fingerprints": ["known"],
        }
        with (
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(desktop_keeper, "save_store") as save_store,
        ):
            saved = desktop_keeper.save_profile("known", "Main", [], SAVED_ICONS)

        self.assertFalse(saved)
        save_store.assert_not_called()

    def test_explicit_save_reactivates_only_matching_deleted_profile(self) -> None:
        store = {
            "version": 1,
            "profiles": {},
            "deleted_fingerprints": ["known", "other"],
        }
        with (
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(desktop_keeper, "save_store") as save_store,
        ):
            saved = desktop_keeper.save_profile(
                "known",
                "Main",
                [],
                SAVED_ICONS,
                reactivate_deleted=True,
            )

        self.assertTrue(saved)
        written = save_store.call_args.args[0]
        self.assertIn("known", written["profiles"])
        self.assertEqual(written["deleted_fingerprints"], ["other"])

    def test_background_save_does_not_write_after_store_read_error(self) -> None:
        with (
            mock.patch.object(
                desktop_keeper,
                "load_store",
                side_effect=desktop_keeper.KeeperError("invalid store"),
            ),
            mock.patch.object(desktop_keeper, "save_store") as save_store,
            self.assertRaises(desktop_keeper.KeeperError),
        ):
            desktop_keeper.save_profile("known", "Main", [], SAVED_ICONS)
        save_store.assert_not_called()


class RenameProfileTests(IsolatedTestCase):
    def test_explicit_label_equal_to_summary_survives_resave(self) -> None:
        first = desktop_keeper.profile_record("a", "Display", [], [], label="Display")
        later = desktop_keeper.profile_record(
            "a", "New display", [], [], previous=first
        )
        self.assertEqual(later["label"], "Display")

    def test_ambiguous_name_is_rejected_without_writing(self) -> None:
        store = {
            "profiles": {
                "a": {"label": "Display", "display_summary": "Display", "icons": []}
            }
        }
        with (
            mock.patch.object(
                desktop_keeper, "store_write_lock", return_value=nullcontext()
            ),
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(desktop_keeper, "save_store") as save,
            mock.patch.object(desktop_keeper, "prompt_choice", return_value="1"),
            mock.patch("builtins.input", return_value="Display"),
            redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(desktop_keeper.KeeperError, "different"):
                desktop_keeper.menu_rename()
        save.assert_not_called()

    def test_rename_rereads_under_lock_and_preserves_concurrent_changes(self) -> None:
        original = {
            "version": 1,
            "profiles": {
                "a": {
                    "label": "Display",
                    "display_summary": "Display",
                    "icons": SAVED_ICONS,
                },
                "b": {"label": "Other", "icons": []},
            },
        }
        concurrent = json.loads(json.dumps(original))
        concurrent["profiles"]["a"]["icons"] = MOVED_ICONS
        concurrent["profiles"]["b"]["label"] = "Changed elsewhere"
        saved = []
        locked = False

        @contextmanager
        def lock():
            nonlocal locked
            locked = True
            try:
                yield
            finally:
                locked = False

        def load():
            return concurrent if locked else original

        def save(store):
            self.assertTrue(locked)
            saved.append(json.loads(json.dumps(store)))

        with (
            mock.patch.object(desktop_keeper, "store_write_lock", side_effect=lock),
            mock.patch.object(desktop_keeper, "load_store", side_effect=load),
            mock.patch.object(desktop_keeper, "save_store", side_effect=save),
            mock.patch.object(desktop_keeper, "prompt_choice", return_value="1"),
            mock.patch("builtins.input", return_value="Office"),
            mock.patch.object(
                desktop_keeper,
                "fetch_desktop_layout",
                side_effect=AssertionError("unexpected Finder access"),
            ),
            mock.patch.object(
                desktop_keeper,
                "restore_desktop_layout",
                side_effect=AssertionError("unexpected restore"),
            ),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(desktop_keeper.menu_rename(), 0)
        self.assertEqual(saved[0]["profiles"]["a"]["icons"], MOVED_ICONS)
        self.assertEqual(saved[0]["profiles"]["a"]["label"], "Office")
        self.assertEqual(saved[0]["profiles"]["b"], concurrent["profiles"]["b"])
        self.assertEqual(
            desktop_keeper.profile_record(
                "a", "Display", [], [], previous=saved[0]["profiles"]["a"]
            )["label"],
            "Office",
        )

    def test_missing_profile_during_rename_is_not_recreated(self) -> None:
        with (
            mock.patch.object(
                desktop_keeper, "store_write_lock", return_value=nullcontext()
            ),
            mock.patch.object(
                desktop_keeper,
                "load_store",
                side_effect=[profile_store(), {"profiles": {}}],
            ),
            mock.patch.object(desktop_keeper, "save_store") as save,
            mock.patch.object(desktop_keeper, "prompt_choice", return_value="1"),
            mock.patch("builtins.input", return_value="Office"),
            redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(desktop_keeper.KeeperError, "no longer exists"):
                desktop_keeper.menu_rename()
        save.assert_not_called()


class SavedPositionsMatchTests(IsolatedTestCase):
    def test_empty_saved_layout_requires_current_desktop_to_be_empty(self) -> None:
        self.assertTrue(desktop_keeper.saved_positions_match([], []))
        self.assertFalse(desktop_keeper.saved_positions_match([], SAVED_ICONS))

    def test_matching_shared_positions_are_verified(self) -> None:
        self.assertTrue(desktop_keeper.saved_positions_match(SAVED_ICONS, SAVED_ICONS))

    def test_different_shared_position_is_not_verified(self) -> None:
        self.assertFalse(desktop_keeper.saved_positions_match(SAVED_ICONS, MOVED_ICONS))

    def test_additional_current_icons_do_not_block_verification(self) -> None:
        current = [*SAVED_ICONS, {"name": "New", "x": 300, "y": 300}]
        self.assertTrue(desktop_keeper.saved_positions_match(SAVED_ICONS, current))

    def test_no_shared_anchor_is_not_verified(self) -> None:
        current = [{"name": "New", "x": 300, "y": 300}]
        self.assertFalse(desktop_keeper.saved_positions_match(SAVED_ICONS, current))


class NotificationSettingsTests(IsolatedTestCase):
    def setUp(self):
        # Settings tests never launch the installed helper.
        patcher = mock.patch.object(
            desktop_keeper,
            "prepare_notification_authorization",
            return_value={"ok": True},
        )
        self.helper = patcher.start()
        self.addCleanup(patcher.stop)

    def test_individual_overrides_preserve_other_occasions_and_layout_files(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            mock.patch.object(desktop_keeper, "APP_DIR", Path(temporary)),
            mock.patch.object(
                desktop_keeper, "SETTINGS_PATH", Path(temporary) / "settings.json"
            ),
            redirect_stdout(io.StringIO()),
        ):
            settings_path = desktop_keeper.SETTINGS_PATH
            settings_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "notifications": "important",
                        "indicators": {"startup": True},
                        "future-field": "preserve",
                    }
                )
            )
            profiles = Path(temporary) / "layouts.json"
            backup = Path(temporary) / "layouts.backup.json"
            profiles.write_bytes(b"fixture profiles")
            backup.write_bytes(b"fixture backup")
            parser = desktop_keeper.build_parser()
            for event in desktop_keeper.NOTIFICATION_EVENTS:
                desktop_keeper.command_notifications(
                    parser.parse_args(
                        ["notifications", "--event", event, "--mode", "off"]
                    )
                )
            before = desktop_keeper.load_settings()
            self.assertEqual(
                before["notification_events"],
                {event: False for event in desktop_keeper.NOTIFICATION_EVENTS},
            )
            desktop_keeper.command_notifications(
                parser.parse_args(
                    ["notifications", "--event", "restored", "--mode", "default"]
                )
            )
            after = desktop_keeper.load_settings()
            self.assertNotIn("restored", after["notification_events"])
            self.assertEqual(
                {key: value for key, value in after["notification_events"].items()},
                {
                    key: False
                    for key in desktop_keeper.NOTIFICATION_EVENTS
                    if key != "restored"
                },
            )
            self.assertEqual(after["notifications"], "important")
            self.assertNotIn("indicators", after)
            desktop_keeper.command_notifications(
                parser.parse_args(["notifications", "all"])
            )
            final = desktop_keeper.load_settings()
            self.assertNotIn("notification_events", final)
            self.assertNotIn("indicators", final)
            self.assertEqual(final["future-field"], "preserve")
            self.assertEqual(profiles.read_bytes(), b"fixture profiles")
            self.assertEqual(backup.read_bytes(), b"fixture backup")

    def test_invalid_individual_preferences_are_rejected_without_replacing_file(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            mock.patch.object(
                desktop_keeper, "SETTINGS_PATH", Path(temporary) / "settings.json"
            ),
        ):
            for events in (
                True,
                [],
                {"unknown": True},
                {"errors": "off"},
                {"restored": 0},
            ):
                content = json.dumps(
                    {
                        "version": 1,
                        "notifications": "off",
                        "notification_events": events,
                    }
                )
                desktop_keeper.SETTINGS_PATH.write_text(content)
                with (
                    self.subTest(events=events),
                    self.assertRaises(desktop_keeper.KeeperError),
                ):
                    desktop_keeper.load_settings()
                self.assertEqual(desktop_keeper.SETTINGS_PATH.read_text(), content)

    def test_ambiguous_notification_commands_do_not_change_settings(self):
        parser = desktop_keeper.build_parser()
        for argv in (
            ["notifications", "--mode", "off"],
            ["notifications", "all", "--event", "autosave", "--mode", "off"],
        ):
            with (
                self.subTest(argv=argv),
                mock.patch.object(desktop_keeper, "save_notification_level") as preset,
                mock.patch.object(desktop_keeper, "save_settings_locked") as write,
            ):
                with self.assertRaises(desktop_keeper.KeeperError):
                    desktop_keeper.command_notifications(parser.parse_args(argv))
                preset.assert_not_called()
                write.assert_not_called()

    def test_individual_menu_changes_only_selected_occasion_or_cancels(self):
        for choices, expected in (
            (["0"], None),
            (["4", "0"], None),
            (["4", "2"], ("autosave", "off")),
            (["1", "3"], ("errors", "default")),
        ):
            with (
                self.subTest(choices=choices),
                mock.patch.object(
                    desktop_keeper,
                    "choose_notification_level",
                    return_value="individual",
                ),
                mock.patch.object(desktop_keeper, "prompt_choice", side_effect=choices),
                mock.patch.object(
                    desktop_keeper, "command_notifications", return_value=0
                ) as command,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(desktop_keeper.menu_notifications(), 0)
                if expected is None:
                    command.assert_called_once()
                    self.assertIsNone(command.call_args.args[0].level)
                else:
                    args = command.call_args.args[0]
                    self.assertEqual((args.event, args.mode), expected)

    def test_missing_settings_default_to_off(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            settings_path = Path(td) / "missing.json"
            with mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings_path):
                self.assertEqual(desktop_keeper.load_notification_level(), "off")

    def test_notification_level_round_trip_is_private(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td) / "app"
            settings_path = app_dir / "settings.json"
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings_path),
            ):
                desktop_keeper.save_notification_level("important")
                self.assertEqual(desktop_keeper.load_notification_level(), "important")

            self.assertEqual(stat.S_IMODE(app_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(settings_path.stat().st_mode), 0o600)
            self.assertEqual(
                settings_path.read_text(encoding="utf-8"),
                '{\n  "version": 1,\n  "notifications": "important"\n}\n',
            )

    def test_invalid_notification_settings_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            settings_path = Path(td) / "settings.json"
            settings_path.write_text(
                '{"version": 1, "notifications": "loud"}\n',
                encoding="utf-8",
            )
            with (
                mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings_path),
                self.assertRaisesRegex(
                    desktop_keeper.KeeperError,
                    "Invalid notification level",
                ),
            ):
                desktop_keeper.load_notification_level()

    def test_malformed_notification_settings_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            settings_path = Path(td) / "settings.json"
            settings_path.write_text("{not-json}\n", encoding="utf-8")
            with (
                mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings_path),
                self.assertRaisesRegex(
                    desktop_keeper.KeeperError,
                    "Invalid JSON",
                ),
            ):
                desktop_keeper.load_notification_level()

    def test_unsupported_notification_settings_version_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            settings_path = Path(td) / "settings.json"
            for version in (True, 2):
                with self.subTest(version=version):
                    settings_path.write_text(
                        json.dumps({"version": version, "notifications": "off"}),
                        encoding="utf-8",
                    )
                    with (
                        mock.patch.object(
                            desktop_keeper,
                            "SETTINGS_PATH",
                            settings_path,
                        ),
                        self.assertRaisesRegex(
                            desktop_keeper.KeeperError,
                            "Unsupported notification settings",
                        ),
                    ):
                        desktop_keeper.load_notification_level()

    def test_notifications_command_shows_and_changes_level(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app_dir = Path(td) / "app"
            settings_path = app_dir / "settings.json"
            stdout = io.StringIO()
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings_path),
                redirect_stdout(stdout),
            ):
                result = desktop_keeper.command_notifications(
                    argparse.Namespace(level="all")
                )

            self.assertEqual(result, 0)
            self.assertEqual(
                stdout.getvalue().splitlines(),
                [
                    "Notifications: all",
                    "  errors: on (preset)",
                    "  restored: on (preset)",
                    "  initial-save: on (preset)",
                    "  autosave: on (preset)",
                    "  startup: on (preset)",
                    "  display-change: on (preset)",
                    "macOS notification permission is allowed. Appearance and sound are controlled in System Settings.",
                ],
            )

    def test_notifications_parser_accepts_show_and_set_forms(self) -> None:
        parser = desktop_keeper.build_parser()
        self.assertIsNone(parser.parse_args(["notifications"]).level)
        self.assertEqual(
            parser.parse_args(["notifications", "errors"]).level,
            "errors",
        )
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            parser.parse_args(["notifications", "loud"])


class FinderReadTests(IsolatedTestCase):
    @staticmethod
    def payload(icons=None):
        icons = SAVED_ICONS if icons is None else icons
        names = [icon["name"] for icon in icons]
        return {
            "icons": icons,
            "total": len(icons),
            "skipped": 0,
            "names_before": names,
            "names_after": names,
        }

    def test_complete_and_empty_reads(self):
        for icons in (SAVED_ICONS, []):
            with (
                self.subTest(icons=icons),
                mock.patch.object(
                    desktop_keeper,
                    "run_osascript",
                    return_value=subprocess.CompletedProcess(
                        [], 0, json.dumps(self.payload(icons)), ""
                    ),
                ),
            ):
                self.assertEqual(desktop_keeper.fetch_desktop_layout(), icons)

    def test_incomplete_or_ambiguous_reads_are_never_returned(self):
        invalid = [
            None,
            [],
            {},
            {**self.payload(), "total": True},
            {**self.payload(), "total": 1},
            {**self.payload(), "skipped": 1},
            {**self.payload(), "names_before": ["Two", "One"]},
            {**self.payload(), "names_after": ["One", "two"]},
            {**self.payload(), "names_after": ["One"]},
            self.payload([SAVED_ICONS[0], SAVED_ICONS[0]]),
            {**self.payload(), "icons": [None, SAVED_ICONS[1]]},
        ]
        for name in ("", None, 3):
            invalid.append(self.payload([{**SAVED_ICONS[0], "name": name}]))
        for value in (None, True, "100", float("nan"), float("inf"), 10**400):
            for key in ("x", "y"):
                invalid.append(self.payload([{**SAVED_ICONS[0], key: value}]))
        for payload in invalid:
            with (
                self.subTest(payload=payload),
                mock.patch.object(
                    desktop_keeper,
                    "run_osascript",
                    return_value=subprocess.CompletedProcess(
                        [], 0, json.dumps(payload), ""
                    ),
                ) as run,
                mock.patch.object(desktop_keeper.time, "sleep") as sleep,
            ):
                with self.assertRaises(desktop_keeper.TransientKeeperError):
                    desktop_keeper.fetch_desktop_layout()
                self.assertEqual(run.call_count, 4)
                self.assertEqual(
                    sleep.call_args_list,
                    [mock.call(1.5), mock.call(3.0), mock.call(4.5)],
                )

    def test_partial_read_recovers_without_reusing_partial_icons(self):
        procs = [
            subprocess.CompletedProcess([], 0, json.dumps(value), "")
            for value in ({**self.payload(), "skipped": 1}, self.payload([]))
        ]
        with (
            mock.patch.object(desktop_keeper, "run_osascript", side_effect=procs),
            mock.patch.object(desktop_keeper.time, "sleep"),
        ):
            self.assertEqual(desktop_keeper.fetch_desktop_layout(), [])

    def test_malformed_json_and_permission_errors_remain_explicit(self):
        for proc in (
            subprocess.CompletedProcess([], 0, "not json", ""),
            subprocess.CompletedProcess([], 1, "", "Not authorised (-1743)"),
        ):
            with (
                self.subTest(returncode=proc.returncode),
                mock.patch.object(desktop_keeper, "run_osascript", return_value=proc),
            ):
                with self.assertRaises(desktop_keeper.KeeperError):
                    desktop_keeper.fetch_desktop_layout()

    def test_rejected_native_sample_cannot_create_a_baseline(self):
        clock = FakeClock(1.0, 1)
        with (
            mock.patch.object(desktop_keeper, "NotificationManager"),
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("new", "Fixture", []),
            ),
            mock.patch.object(
                desktop_keeper, "load_store", return_value=desktop_keeper.empty_store()
            ),
            mock.patch.object(
                desktop_keeper,
                "run_osascript",
                return_value=subprocess.CompletedProcess(
                    [], 0, '{"icons":[],"skipped":1,"total":0}', ""
                ),
            ),
            mock.patch.object(desktop_keeper, "save_profile") as save,
            mock.patch.object(desktop_keeper, "restore_desktop_layout") as restore,
            mock.patch.object(desktop_keeper.time, "monotonic", side_effect=clock.time),
            mock.patch.object(desktop_keeper.time, "sleep", side_effect=clock.sleep),
            redirect_stdout(io.StringIO()),
        ):
            with self.assertRaises(KeyboardInterrupt):
                desktop_keeper.command_watch(watch_args())
        save.assert_not_called()
        restore.assert_not_called()

    def test_native_bulk_serialisation_preserves_names_and_pairing(self):
        # Replace only the Finder reads with explicit fixtures. The actual
        # AppleScript pairing/escaping and Python validation still execute.
        names = ["-e", 'Quote"\\\n\t', "Grün 東京 🧭", "é", "e\u0301"]
        expected = [
            {"name": name, "x": i * 10, "y": -i} for i, name in enumerate(names)
        ]
        actual_run = desktop_keeper.run_osascript

        def fixture_run(script, **kwargs):
            first = script.index('        tell application "Finder"')
            last = script.index("        end tell", first) + len("        end tell")
            fixture = r"""
                on run argv
                    set namesBefore to argv
                    set namesAfter to argv
                    set positionsList to {}
                    repeat with i from 1 to count of argv
                        set end of positionsList to {(i - 1) * 10, -(i - 1)}
                    end repeat
                    set bothLists to {argv, positionsList}
            """
            script = script[:first] + fixture + script[last:] + "\nend run"
            return actual_run(script, args=names, attempts=1, **kwargs)

        with mock.patch.object(
            desktop_keeper, "run_osascript", side_effect=fixture_run
        ):
            self.assertEqual(desktop_keeper.fetch_desktop_layout(), expected)

    def test_native_empty_and_partial_property_lists(self):
        actual_run = desktop_keeper.run_osascript
        with mock.patch.object(
            desktop_keeper,
            "run_osascript",
            return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(self.payload([])), ""
            ),
        ) as run:
            desktop_keeper.fetch_desktop_layout()
        script = run.call_args.args[0]
        first = script.index('        tell application "Finder"')
        last = script.index("        end tell", first) + len("        end tell")
        cases = [
            ("{}", "{{}, {}}", True),
            ('{"One"}', '{"One", {{1, 2}}}', False),
            ('{"One"}', '{{"One"}, "12"}', False),
            ("{1}", "{{1}, {{1, 2}}}", False),
            ("{missing value}", "{{missing value}, {{1, 2}}}", False),
            ('{"One"}', '{{"One"}, {}}', False),
            ('{"One"}', '{{"One"}, {missing value}}', False),
            ('{"One"}', '{{"One"}, {{1}}}', False),
            ('{"One"}', '{{"One"}, {{1, 2, 3}}}', False),
            ('{"One"}', '{{"One"}, {{true, 2}}}', False),
            ('{"One"}', '{{"One"}, {{"1", 2}}}', False),
        ]
        for names, pairs, complete in cases:
            with self.subTest(pairs=pairs):
                fixture = f"set namesBefore to {names}\nset namesAfter to {names}\nset bothLists to {pairs}\n"
                proc = actual_run(script[:first] + fixture + script[last:], attempts=1)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(
                    desktop_keeper.complete_finder_layout(json.loads(proc.stdout)),
                    complete,
                )


class NotificationDeliveryTests(IsolatedTestCase):
    def test_each_occasion_override_is_independent_of_every_preset(self):
        expected = {
            "off": set(),
            "errors": {"errors"},
            "important": {"errors", "restored"},
            "all": set(desktop_keeper.NOTIFICATION_EVENTS),
        }
        for preset, inherited in expected.items():
            for selected in desktop_keeper.NOTIFICATION_EVENTS:
                for enabled in (False, True):
                    settings = {
                        "notifications": preset,
                        "notification_events": {selected: enabled},
                    }
                    wanted = (
                        inherited | {selected} if enabled else inherited - {selected}
                    )
                    manager = desktop_keeper.NotificationManager(synchronous=True)
                    with (
                        self.subTest(preset=preset, selected=selected, enabled=enabled),
                        mock.patch.object(
                            desktop_keeper, "load_settings", return_value=settings
                        ),
                        mock.patch.object(
                            desktop_keeper, "send_macos_notification", return_value=None
                        ) as sender,
                    ):
                        manager.notify_error("fixture", "errors")
                        for event in tuple(desktop_keeper.NOTIFICATION_EVENTS)[1:]:
                            manager.notify_event(event, event)
                    self.assertEqual(
                        [call.args[0] for call in sender.call_args_list],
                        [
                            event
                            for event in desktop_keeper.NOTIFICATION_EVENTS
                            if event in wanted
                        ],
                    )

    def test_delivery_error_is_returned_instead_of_raised(self) -> None:
        with mock.patch.object(
            desktop_keeper,
            "notification_helper_request",
            side_effect=desktop_keeper.KeeperError("timed out"),
        ):
            self.assertEqual(
                desktop_keeper.send_macos_notification("Message"), "timed out"
            )

    def test_levels_enable_only_the_expected_events(self) -> None:
        expected = {
            "off": 0,
            "errors": 1,
            "important": 2,
            "all": len(desktop_keeper.NOTIFICATION_EVENTS),
        }
        for level, call_count in expected.items():
            with self.subTest(level=level):
                sender = mock.Mock(return_value=None)
                manager = desktop_keeper.NotificationManager(
                    clock=lambda: 0.0,
                    synchronous=True,
                )
                with (
                    mock.patch.object(
                        desktop_keeper,
                        "load_settings",
                        return_value={"notifications": level},
                    ),
                    mock.patch.object(
                        desktop_keeper,
                        "send_macos_notification",
                        sender,
                    ),
                ):
                    manager.notify_error("error", "Error")
                    manager.notify_event("restored", "Important")
                    manager.notify_event("autosave", "All")
                    manager.notify_event("initial-save", "Initial")
                    manager.notify_event("startup", "Checking startup")
                    manager.notify_event("display-change", "Checking display")
                self.assertEqual(sender.call_count, call_count)

    def test_same_error_waits_for_recovery_and_cooldown(self) -> None:
        now = [0.0]
        sender = mock.Mock(return_value=None)
        manager = desktop_keeper.NotificationManager(
            clock=lambda: now[0],
            synchronous=True,
        )
        with (
            mock.patch.object(
                desktop_keeper,
                "load_settings",
                return_value={"notifications": "errors"},
            ),
            mock.patch.object(
                desktop_keeper,
                "send_macos_notification",
                sender,
            ),
        ):
            manager.notify_error("same", "Error")
            manager.notify_error("same", "Error")
            manager.recover_error("same")
            now[0] = desktop_keeper.NOTIFICATION_ERROR_COOLDOWN - 1
            manager.notify_error("same", "Error")
            manager.recover_error("same")
            now[0] = desktop_keeper.NOTIFICATION_ERROR_COOLDOWN
            manager.notify_error("same", "Error")

        self.assertEqual(sender.call_count, 2)

    def test_disabled_error_does_not_start_the_recovery_cooldown(self) -> None:
        now = [0.0]
        sender = mock.Mock(return_value=None)
        manager = desktop_keeper.NotificationManager(
            clock=lambda: now[0],
            synchronous=True,
        )
        with (
            mock.patch.object(
                desktop_keeper,
                "load_settings",
                side_effect=[{"notifications": "off"}, {"notifications": "errors"}],
            ),
            mock.patch.object(
                desktop_keeper,
                "send_macos_notification",
                sender,
            ),
        ):
            manager.notify_error("same", "Error")
            manager.recover_error("same")
            now[0] = 1.0
            manager.notify_error("same", "Error")

        sender.assert_called_once_with("Error")

    def test_delivery_failures_are_logged_once_without_propagating(self) -> None:
        sender = mock.Mock(return_value="notifications denied")
        stderr = io.StringIO()
        manager = desktop_keeper.NotificationManager(
            clock=lambda: 0.0,
            synchronous=True,
        )
        with (
            mock.patch.object(
                desktop_keeper,
                "load_settings",
                return_value={"notifications": "all"},
            ),
            mock.patch.object(
                desktop_keeper,
                "send_macos_notification",
                sender,
            ),
            redirect_stderr(stderr),
        ):
            manager.notify_event("restored", "First")
            manager.notify_event("restored", "Second")

        self.assertEqual(sender.call_count, 2)
        self.assertEqual(stderr.getvalue().count("notification skipped"), 1)

    def test_invalid_settings_disable_notifications_without_propagating(self) -> None:
        sender = mock.Mock(return_value=None)
        stderr = io.StringIO()
        manager = desktop_keeper.NotificationManager(
            clock=lambda: 0.0,
            synchronous=True,
        )
        with (
            mock.patch.object(
                desktop_keeper,
                "load_settings",
                side_effect=desktop_keeper.KeeperError("invalid settings"),
            ),
            mock.patch.object(
                desktop_keeper,
                "send_macos_notification",
                sender,
            ),
            redirect_stderr(stderr),
        ):
            manager.notify_event("restored", "Message")

        sender.assert_not_called()
        self.assertIn("notification skipped: invalid settings", stderr.getvalue())

    def test_delivery_runs_off_the_watcher_thread(self) -> None:
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        returned = threading.Event()

        def blocked_sender(_: str) -> None:
            started.set()
            release.wait(timeout=5.0)
            finished.set()

        with (
            mock.patch.object(
                desktop_keeper,
                "load_settings",
                return_value={"notifications": "important"},
            ),
            mock.patch.object(
                desktop_keeper,
                "send_macos_notification",
                side_effect=blocked_sender,
            ),
        ):
            manager = desktop_keeper.NotificationManager()
            caller = threading.Thread(
                target=lambda: (
                    manager.notify_event("restored", "Message"),
                    returned.set(),
                )
            )
            caller.start()
            self.assertTrue(started.wait(timeout=1.0))
            try:
                self.assertTrue(returned.wait(timeout=1.0))
            finally:
                release.set()
                caller.join(timeout=1.0)
            self.assertTrue(finished.wait(timeout=1.0))

    def test_async_error_queue_preserves_recovery_and_cooldown(self) -> None:
        now = [0.0]
        messages: list[str] = []
        first_error = threading.Event()
        barrier = threading.Event()
        second_error = threading.Event()

        def sender(message: str) -> None:
            messages.append(message)
            if message == "Error" and messages.count("Error") == 1:
                first_error.set()
            elif message == "Error":
                second_error.set()
            elif message == "Barrier":
                barrier.set()

        with (
            mock.patch.object(
                desktop_keeper,
                "load_settings",
                return_value={"notifications": "errors"},
            ),
            mock.patch.object(
                desktop_keeper,
                "send_macos_notification",
                side_effect=sender,
            ),
        ):
            manager = desktop_keeper.NotificationManager(clock=lambda: now[0])
            manager.notify_error("same", "Error")
            self.assertTrue(first_error.wait(timeout=1.0))
            manager.notify_error("same", "Error")
            manager.recover_error("same")
            now[0] = desktop_keeper.NOTIFICATION_ERROR_COOLDOWN - 1
            manager.notify_error("same", "Error")
            manager.notify_event("errors", "Barrier")
            self.assertTrue(barrier.wait(timeout=1.0))
            self.assertEqual(messages, ["Error", "Barrier"])
            manager.recover_error("same")
            now[0] = desktop_keeper.NOTIFICATION_ERROR_COOLDOWN
            manager.notify_error("same", "Error")
            self.assertTrue(second_error.wait(timeout=1.0))

        self.assertEqual(messages, ["Error", "Barrier", "Error"])

    def test_async_worker_continues_after_delivery_exception(self) -> None:
        delivered = threading.Event()
        messages: list[str] = []

        def sender(message: str) -> None:
            messages.append(message)
            if message == "First":
                raise RuntimeError("delivery failed")
            delivered.set()

        with (
            mock.patch.object(
                desktop_keeper,
                "load_settings",
                return_value={"notifications": "all"},
            ),
            mock.patch.object(
                desktop_keeper,
                "send_macos_notification",
                side_effect=sender,
            ),
            redirect_stderr(io.StringIO()),
        ):
            manager = desktop_keeper.NotificationManager()
            manager.notify_event("restored", "First")
            manager.notify_event("restored", "Second")
            self.assertTrue(delivered.wait(timeout=1.0))

        self.assertEqual(messages, ["First", "Second"])

    def test_failure_reporting_cannot_escape_notification_boundary(self) -> None:
        class BrokenStream:
            def write(self, _: str) -> None:
                raise OSError("stderr unavailable")

            def flush(self) -> None:
                raise OSError("stderr unavailable")

        manager = desktop_keeper.NotificationManager(
            clock=mock.Mock(side_effect=RuntimeError("clock unavailable")),
            synchronous=True,
        )
        with (
            mock.patch.object(
                desktop_keeper,
                "load_settings",
                side_effect=desktop_keeper.KeeperError("invalid settings"),
            ),
            mock.patch.object(desktop_keeper.sys, "stderr", BrokenStream()),
        ):
            manager.notify_event("restored", "Message")
            manager.notify_error("watcher-error", "Error")
            manager.recover_error("watcher-error")


class WatchGuardTests(IsolatedTestCase):
    def test_restore_delay_overlaps_display_stabilisation(self) -> None:
        for delay, expected_time in ((2.0, 10.0), (14.0, 14.0)):
            with self.subTest(restore_delay=delay):
                clock = FakeClock(5.0, 20)
                restored_at = []

                def restore(*args, clock=clock, restored_at=restored_at, **kwargs):
                    restored_at.append(clock.time())
                    raise KeyboardInterrupt

                snapshot = desktop_keeper.DisplaySnapshot([], "base", {})
                with (
                    mock.patch.object(desktop_keeper, "NotificationManager"),
                    mock.patch.object(
                        desktop_keeper,
                        "current_display_profile",
                        return_value=("known", "Display", snapshot),
                    ),
                    mock.patch.object(
                        desktop_keeper, "load_store", return_value=profile_store()
                    ),
                    mock.patch.object(
                        desktop_keeper, "store_write_lock", return_value=nullcontext()
                    ),
                    mock.patch.object(
                        desktop_keeper, "require_display_profile"
                    ) as check,
                    mock.patch.object(
                        desktop_keeper, "restore_desktop_layout", side_effect=restore
                    ),
                    mock.patch.object(
                        desktop_keeper.time, "monotonic", side_effect=clock.time
                    ),
                    mock.patch.object(
                        desktop_keeper.time, "sleep", side_effect=clock.sleep
                    ),
                    redirect_stdout(io.StringIO()),
                ):
                    args = argparse.Namespace(
                        interval=5.0, restore_delay=delay, save_delay=8.0
                    )
                    self.assertEqual(desktop_keeper.command_watch(args), 0)
                self.assertEqual(restored_at, [expected_time])
                check.assert_called_once_with("known")

    def test_restore_requires_complete_consistent_counts(self):
        for payload in (
            {},
            [],
            {"failed": True, "transient": 0},
            {"failed": 1, "transient": 2},
            {"failed": -1, "transient": 0},
        ):
            result = subprocess.CompletedProcess([], 0, json.dumps(payload), "")
            with (
                self.subTest(payload=payload),
                mock.patch.object(desktop_keeper, "run_osascript", return_value=result),
            ):
                with self.assertRaisesRegex(
                    desktop_keeper.KeeperError, "Invalid Finder restore"
                ):
                    desktop_keeper.restore_desktop_layout(SAVED_ICONS)

    def test_watcher_restore_attempt_does_not_retry_while_holding_lock(self) -> None:
        result = subprocess.CompletedProcess([], 0, '{"failed": 0, "transient": 1}', "")
        with mock.patch.object(
            desktop_keeper, "run_osascript", return_value=result
        ) as run:
            with self.assertRaises(desktop_keeper.TransientKeeperError):
                desktop_keeper.restore_desktop_layout(SAVED_ICONS, retry=False)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.kwargs["attempts"], 1)

    def run_watch(
        self,
        layouts: list[list[dict[str, object]] | BaseException],
        *,
        store: dict[str, object] | None = None,
        stores: list[dict[str, object]] | None = None,
        save_side_effects: list[BaseException | bool | None] | None = None,
        fingerprints: list[str | BaseException] | None = None,
        poll_limit: int,
        save_delay: float = 2.0,
        notification_level: str = "off",
        notification_events: dict[str, bool] | None = None,
        notification_failure: str | None = None,
        fail_store_once: bool = False,
        display_checks: list[BaseException | None] | None = None,
        snapshots: bool = False,
    ) -> tuple[mock.Mock, mock.Mock]:
        args = watch_args(save_delay)
        clock = FakeClock(args.interval, poll_limit)
        layouts_iter = iter(layouts)
        fingerprints_iter = iter(fingerprints or ["known"] * (poll_limit + 2))
        save_profile = mock.Mock(side_effect=save_side_effects)
        restore_layout = mock.Mock(return_value=(2, 0))
        send_notification = mock.Mock(return_value=notification_failure)
        stdout = io.StringIO()
        stderr = io.StringIO()
        failure_pending = fail_store_once
        notification_manager = desktop_keeper.NotificationManager(
            clock=clock.time,
            synchronous=True,
        )

        def current_display_profile() -> tuple[str, str, list[dict[str, str]]]:
            fingerprint = next(fingerprints_iter)
            if isinstance(fingerprint, BaseException):
                raise fingerprint
            displays = (
                desktop_keeper.DisplaySnapshot(
                    [], "base", {"icon_size": 64.0, "grid_spacing": 54.0}
                )
                if snapshots
                else []
            )
            return fingerprint, f"Display {fingerprint}", displays

        def fetch_desktop_layout() -> list[dict[str, object]]:
            result = next(layouts_iter)
            if isinstance(result, BaseException):
                raise result
            return result

        def load_store() -> dict[str, object]:
            nonlocal failure_pending
            if failure_pending:
                failure_pending = False
                raise desktop_keeper.KeeperError("invalid store")
            if stores is not None:
                result = stores.pop(0)
            else:
                result = store if store is not None else profile_store()
            return {"deleted_fingerprints": [], **result}

        with (
            mock.patch.object(
                desktop_keeper, "store_write_lock", return_value=nullcontext()
            ),
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                side_effect=current_display_profile,
            ),
            mock.patch.object(
                desktop_keeper,
                "load_store",
                side_effect=load_store,
            ),
            mock.patch.object(
                desktop_keeper,
                "fetch_desktop_layout",
                side_effect=fetch_desktop_layout,
            ),
            mock.patch.object(desktop_keeper, "restore_desktop_layout", restore_layout),
            mock.patch.object(
                desktop_keeper, "require_display_profile", side_effect=display_checks
            ),
            mock.patch.object(desktop_keeper, "save_profile", save_profile),
            mock.patch.object(
                desktop_keeper,
                "load_settings",
                return_value={
                    "notifications": notification_level,
                    "notification_events": {
                        "startup": False,
                        "display-change": False,
                        **(notification_events or {}),
                    },
                },
            ),
            mock.patch.object(
                desktop_keeper,
                "send_macos_notification",
                send_notification,
            ),
            mock.patch.object(
                desktop_keeper,
                "NotificationManager",
                return_value=notification_manager,
            ),
            mock.patch.object(desktop_keeper.time, "monotonic", side_effect=clock.time),
            mock.patch.object(desktop_keeper.time, "sleep", side_effect=clock.sleep),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            try:
                self.assertEqual(desktop_keeper.command_watch(args), 0)
            except KeyboardInterrupt:
                # FakeClock can stop a sleep inside an exception handler.
                self.assertGreaterEqual(clock.polls, poll_limit)

        self.watch_output = stdout.getvalue()
        self.watch_error_output = stderr.getvalue()
        self.send_notification = send_notification
        self.notification_manager = notification_manager
        return save_profile, restore_layout

    def test_startup_notice_does_not_claim_restore_or_enable_autosave(self):
        save, restore = self.run_watch(
            [SAVED_ICONS, SAVED_ICONS],
            poll_limit=4,
            snapshots=True,
            notification_events={"startup": True},
        )
        self.send_notification.assert_called_once_with(
            "Checking desktop layout for “Display known” after startup."
        )
        self.assertNotIn("autosave enabled", self.watch_output)
        restore.assert_called_once()
        save.assert_not_called()

    def test_watcher_suppresses_only_restore_notice_and_still_saves_and_notifies_autosave(
        self,
    ):
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3 + [MOVED_ICONS] * 3,
            poll_limit=6,
            notification_level="all",
            notification_events={"restored": False},
        )
        restore.assert_called_once_with(SAVED_ICONS, retry=False)
        save.assert_called_once()
        self.send_notification.assert_called_once()
        self.assertIn("Autosaved", self.send_notification.call_args.args[0])

    def test_unified_notices_distinguish_startup_from_display_changes(self):
        store = {
            "version": 1,
            "profiles": {
                "known": {"icons": SAVED_ICONS},
                "other": {"icons": SAVED_ICONS},
            },
        }
        self.run_watch(
            [SAVED_ICONS, SAVED_ICONS],
            store=store,
            fingerprints=["known"] * 3 + ["other"] * 3,
            poll_limit=6,
            snapshots=True,
            notification_events={"startup": True, "display-change": True},
        )
        self.assertEqual(
            self.send_notification.call_args_list,
            [
                mock.call("Checking desktop layout for “Display known” after startup."),
                mock.call(
                    "Checking desktop layout for “Display other” after a display or Finder grid change."
                ),
            ],
        )

    def test_transient_retry_does_not_repeat_startup_notice(self):
        self.run_watch(
            [desktop_keeper.TransientKeeperError("busy"), SAVED_ICONS, SAVED_ICONS],
            poll_limit=7,
            snapshots=True,
            notification_events={"startup": True},
        )
        self.send_notification.assert_called_once_with(
            "Checking desktop layout for “Display known” after startup."
        )

    def test_restore_retry_continues_without_second_ui_channel(self):
        save, restore = self.run_watch(
            [
                RIGHT_ALIGNED_ICONS,
                RIGHT_ALIGNED_ICONS,
                desktop_keeper.TransientKeeperError("busy"),
            ],
            poll_limit=5,
            snapshots=True,
        )
        self.assertEqual(restore.call_count, 2)
        save.assert_not_called()
        self.send_notification.assert_not_called()

    def test_manual_save_during_restore_delay_skips_stale_restore(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            app_dir = Path(temporary) / "Desktop-Keeper"
            store_path = app_dir / "layouts.json"
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "STORE_PATH", store_path),
                mock.patch.object(
                    desktop_keeper,
                    "current_display_profile",
                    return_value=("known", "Display", []),
                ),
                mock.patch.object(desktop_keeper, "require_display_profile"),
                mock.patch.object(
                    desktop_keeper, "fetch_desktop_layout", return_value=MOVED_ICONS
                ),
                mock.patch.object(desktop_keeper, "restore_desktop_layout") as restore,
                redirect_stdout(io.StringIO()),
            ):
                desktop_keeper.save_profile("known", "Display", [], SAVED_ICONS)

                def sleep(seconds: float) -> None:
                    if seconds == 2.0:
                        desktop_keeper.save_current_profile()
                    else:
                        raise KeyboardInterrupt

                args = watch_args()
                args.restore_delay = 2.0
                with mock.patch.object(desktop_keeper.time, "sleep", side_effect=sleep):
                    self.assertEqual(desktop_keeper.command_watch(args), 0)
                self.assertEqual(
                    desktop_keeper.load_store()["profiles"]["known"]["icons"],
                    MOVED_ICONS,
                )
                restore.assert_not_called()

    def test_retry_skips_profile_changed_after_sampling(self) -> None:
        old_store = profile_store()
        new_store = profile_store(icons=MOVED_ICONS)
        save, restore = self.run_watch(
            [RIGHT_ALIGNED_ICONS, RIGHT_ALIGNED_ICONS],
            stores=[old_store, old_store, old_store, new_store],
            poll_limit=2,
        )
        restore.assert_called_once_with(SAVED_ICONS, retry=False)
        save.assert_not_called()

    def test_other_previously_seen_profile_missing_on_display_switch_is_not_recreated(
        self,
    ) -> None:
        first = {"display_fingerprint": "first", "icons": SAVED_ICONS}
        second = {"display_fingerprint": "second", "icons": MOVED_ICONS}
        both = {"profiles": {"first": first, "second": second}}
        first_only = {"profiles": {"first": first}}
        save, restore = self.run_watch(
            [SAVED_ICONS],
            stores=[both, both, first_only],
            fingerprints=["first", "second"],
            poll_limit=2,
        )
        restore.assert_called_once_with(SAVED_ICONS, retry=False)
        save.assert_not_called()
        self.assertIn(
            "saved layout for Display second is unavailable", self.watch_output
        )

    def test_missing_profile_during_restore_delay_is_not_recreated(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            app_dir = Path(temporary) / "Desktop-Keeper"
            store_path = app_dir / "layouts.json"
            output = io.StringIO()
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "STORE_PATH", store_path),
                mock.patch.object(
                    desktop_keeper,
                    "current_display_profile",
                    return_value=("known", "Display", []),
                ),
                mock.patch.object(desktop_keeper, "require_display_profile"),
                mock.patch.object(desktop_keeper, "fetch_desktop_layout") as fetch,
                mock.patch.object(desktop_keeper, "restore_desktop_layout") as restore,
                redirect_stdout(output),
            ):
                desktop_keeper.save_profile("known", "Display", [], SAVED_ICONS)
                polls = 0

                def sleep(seconds: float) -> None:
                    nonlocal polls
                    if seconds == 2.0:
                        with desktop_keeper.store_write_lock():
                            desktop_keeper.save_store(desktop_keeper.empty_store())
                    else:
                        polls += 1
                        if polls == 2:
                            raise KeyboardInterrupt

                args = watch_args()
                args.restore_delay = 2.0
                with mock.patch.object(desktop_keeper.time, "sleep", side_effect=sleep):
                    self.assertEqual(desktop_keeper.command_watch(args), 0)
                self.assertEqual(desktop_keeper.load_store()["profiles"], {})
                self.assertIn(
                    "saved layout for Display is unavailable", output.getvalue()
                )
                restore.assert_not_called()
                fetch.assert_not_called()

    def test_transient_restore_then_missing_profile_is_not_recreated(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            app_dir = Path(temporary) / "Desktop-Keeper"
            store_path = app_dir / "layouts.json"
            output = io.StringIO()
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "STORE_PATH", store_path),
                mock.patch.object(
                    desktop_keeper,
                    "current_display_profile",
                    return_value=("known", "Display", []),
                ),
                mock.patch.object(desktop_keeper, "require_display_profile"),
                mock.patch.object(desktop_keeper, "fetch_desktop_layout") as fetch,
                mock.patch.object(
                    desktop_keeper,
                    "restore_desktop_layout",
                    side_effect=desktop_keeper.TransientKeeperError("Finder busy"),
                ),
                redirect_stdout(output),
            ):
                desktop_keeper.save_profile("known", "Display", [], SAVED_ICONS)
                polls = 0

                def sleep(seconds: float) -> None:
                    nonlocal polls
                    if seconds == 0:
                        return
                    polls += 1
                    if polls == 1:
                        with desktop_keeper.store_write_lock():
                            desktop_keeper.save_store(desktop_keeper.empty_store())
                    else:
                        raise KeyboardInterrupt

                with mock.patch.object(desktop_keeper.time, "sleep", side_effect=sleep):
                    self.assertEqual(desktop_keeper.command_watch(watch_args()), 0)
                self.assertEqual(desktop_keeper.load_store()["profiles"], {})
                self.assertIn(
                    "saved layout for Display is unavailable", output.getvalue()
                )
                fetch.assert_not_called()

    def test_save_waits_until_in_progress_restore_releases_store_lock(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            app_dir = Path(temporary) / "Desktop-Keeper"
            store_path = app_dir / "layouts.json"
            writer_started = threading.Event()
            writer_finished = threading.Event()
            errors: list[BaseException] = []
            threads: list[threading.Thread] = []
            real_sleep = desktop_keeper.time.sleep
            main_thread = threading.current_thread()
            main_sleeps = 0

            def sleep(seconds: float) -> None:
                nonlocal main_sleeps
                if threading.current_thread() is not main_thread:
                    real_sleep(seconds)
                    return
                main_sleeps += 1
                if main_sleeps > 1:
                    raise KeyboardInterrupt

            def save() -> None:
                writer_started.set()
                try:
                    desktop_keeper.save_current_profile()
                except BaseException as exc:  # noqa: BLE001 - report thread interruption
                    errors.append(exc)
                finally:
                    writer_finished.set()

            def restore(
                icons: list[dict[str, object]], *, retry: bool
            ) -> tuple[int, int]:
                self.assertFalse(retry)
                thread = threading.Thread(target=save)
                threads.append(thread)
                thread.start()
                self.assertTrue(writer_started.wait(2))
                self.assertFalse(writer_finished.wait(0.1))
                return len(icons), 0

            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "STORE_PATH", store_path),
                mock.patch.object(
                    desktop_keeper,
                    "current_display_profile",
                    return_value=("known", "Display", []),
                ),
                mock.patch.object(desktop_keeper, "require_display_profile"),
                mock.patch.object(
                    desktop_keeper, "fetch_desktop_layout", return_value=MOVED_ICONS
                ),
                mock.patch.object(
                    desktop_keeper, "restore_desktop_layout", side_effect=restore
                ),
                mock.patch.object(desktop_keeper.time, "sleep", side_effect=sleep),
                redirect_stdout(io.StringIO()),
            ):
                desktop_keeper.save_profile("known", "Display", [], SAVED_ICONS)
                self.assertEqual(desktop_keeper.command_watch(watch_args()), 0)
                self.assertTrue(writer_finished.wait(2))
                for thread in threads:
                    thread.join(2)
                self.assertFalse(errors)
                self.assertEqual(
                    desktop_keeper.load_store()["profiles"]["known"]["icons"],
                    MOVED_ICONS,
                )

    def test_unstable_view_samples_never_restore_or_create_intermediate_profiles(
        self,
    ) -> None:
        store = profile_store("original")
        save, restore = self.run_watch(
            [SAVED_ICONS] * 8,
            store=store,
            fingerprints=["original"] * 3
            + ["intermediate1", "intermediate2"]
            + ["new"] * 3,
            poll_limit=8,
            snapshots=True,
        )
        restore.assert_called_once_with(SAVED_ICONS, retry=False)
        save.assert_called_once()
        self.assertEqual(save.call_args.args[0], "new")
        self.assertTrue(save.call_args.kwargs["require_absent"])

    def test_stable_view_round_trip_restores_existing_profiles(self) -> None:
        store = {
            "version": 1,
            "profiles": {
                "original": {"icons": SAVED_ICONS},
                "changed": {"icons": RIGHT_ALIGNED_ICONS},
            },
            "deleted_fingerprints": [],
        }
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3 + [RIGHT_ALIGNED_ICONS] * 3 + [SAVED_ICONS] * 3,
            store=store,
            fingerprints=["original"] * 3 + ["changed"] * 3 + ["original"] * 3,
            poll_limit=9,
            snapshots=True,
        )
        self.assertEqual(
            restore.call_args_list,
            [
                mock.call(SAVED_ICONS, retry=False),
                mock.call(RIGHT_ALIGNED_ICONS, retry=False),
                mock.call(SAVED_ICONS, retry=False),
            ],
        )
        save.assert_not_called()

    def test_failed_sample_restarts_view_stability_timer(self) -> None:
        save, restore = self.run_watch(
            [SAVED_ICONS],
            store=profile_store("original"),
            fingerprints=[
                "original",
                "original",
                desktop_keeper.TransientKeeperError("unavailable"),
                "original",
                "original",
                "original",
            ],
            poll_limit=6,
            snapshots=True,
        )
        restore.assert_called_once_with(SAVED_ICONS, retry=False)
        save.assert_not_called()

    def test_refresh_rate_change_reuses_existing_layout(self) -> None:
        item = DisplaySummaryTests.display_item()
        item["spdisplays_resolution"] = "1470 x 956 @ 100.00Hz"
        old_fp, _, old_details = desktop_keeper.display_fingerprint_from_items([item])
        view = {"icon_size": 64.0, "grid_spacing": 54.0}
        old_fp = desktop_keeper.desktop_profile_fingerprint(old_fp, view)
        changed = dict(item, spdisplays_resolution="1470 x 956 @ 60.00Hz")
        payload = {"SPDisplaysDataType": [{"spdisplays_ndrvs": [changed]}]}
        store = {
            "version": 1,
            "profiles": {
                old_fp: {
                    "display_fingerprint": old_fp,
                    "display_details": old_details,
                    "icons": SAVED_ICONS,
                }
            },
            "deleted_fingerprints": [],
        }
        clock = FakeClock(1.0, 3)
        restore = mock.Mock(return_value=(2, 0))
        save = mock.Mock()
        with (
            mock.patch.object(
                desktop_keeper,
                "run_command",
                return_value=subprocess.CompletedProcess(
                    [], 0, json.dumps(payload), ""
                ),
            ),
            mock.patch.object(
                desktop_keeper, "desktop_view_settings", return_value=view
            ),
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(desktop_keeper, "restore_desktop_layout", restore),
            mock.patch.object(
                desktop_keeper, "fetch_desktop_layout", return_value=SAVED_ICONS
            ),
            mock.patch.object(desktop_keeper, "save_profile", save),
            mock.patch.object(
                desktop_keeper, "NotificationManager", return_value=mock.Mock()
            ),
            mock.patch.object(desktop_keeper.time, "monotonic", side_effect=clock.time),
            mock.patch.object(desktop_keeper.time, "sleep", side_effect=clock.sleep),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(desktop_keeper.command_watch(watch_args()), 0)
        restore.assert_called_once_with(SAVED_ICONS, retry=False)
        save.assert_not_called()

    def test_transition_during_restore_delay_does_not_restore_stale_profile(
        self,
    ) -> None:
        save, restore = self.run_watch(
            [],
            fingerprints=["known"],
            poll_limit=1,
            display_checks=[desktop_keeper.DisplayChangedError("changed")],
        )
        save.assert_not_called()
        restore.assert_not_called()

    def test_transition_during_initial_fetch_does_not_save_wrong_profile(self) -> None:
        save, restore = self.run_watch(
            [MOVED_ICONS],
            store={"version": 1, "profiles": {}},
            fingerprints=["new"],
            poll_limit=1,
            display_checks=[desktop_keeper.DisplayChangedError("changed")],
        )
        save.assert_not_called()
        restore.assert_not_called()

    def test_transition_during_autosave_sample_preserves_saved_profile(self) -> None:
        save, _ = self.run_watch(
            [
                SAVED_ICONS,
                SAVED_ICONS,
                SAVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
            ],
            poll_limit=6,
            display_checks=[
                None,
                None,
                None,
                None,
                None,
                None,
                desktop_keeper.DisplayChangedError("changed"),
            ],
        )
        save.assert_not_called()

    def test_known_resolution_round_trip_restores_each_saved_layout(self) -> None:
        store = {
            "version": 1,
            "profiles": {
                "original": {"icons": SAVED_ICONS},
                "changed": {"icons": RIGHT_ALIGNED_ICONS},
            },
        }
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3 + [RIGHT_ALIGNED_ICONS] * 3 + [SAVED_ICONS] * 3,
            store=store,
            fingerprints=["original"] * 3 + ["changed"] * 3 + ["original"] * 3,
            poll_limit=9,
        )
        self.assertEqual(
            restore.call_args_list,
            [
                mock.call(SAVED_ICONS, retry=False),
                mock.call(RIGHT_ALIGNED_ICONS, retry=False),
                mock.call(SAVED_ICONS, retry=False),
            ],
        )
        save.assert_not_called()

    def test_deleted_unknown_and_known_setups_have_distinct_behaviour(self) -> None:
        store = {
            "version": 1,
            "profiles": {"known": {"icons": SAVED_ICONS}},
            "deleted_fingerprints": ["deleted"],
        }
        save, restore = self.run_watch(
            [RIGHT_ALIGNED_ICONS, SAVED_ICONS],
            store=store,
            fingerprints=["deleted", "new", "known"],
            poll_limit=3,
        )
        self.assertEqual(save.call_count, 1)
        self.assertEqual(save.call_args.args[0], "new")
        self.assertEqual(save.call_args.args[3], RIGHT_ALIGNED_ICONS)
        restore.assert_called_once_with(SAVED_ICONS, retry=False)

    def test_unavailable_display_then_same_fingerprint_restarts_restore_guard(
        self,
    ) -> None:
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3 + [RIGHT_ALIGNED_ICONS] * 3,
            fingerprints=["known"] * 3
            + [
                desktop_keeper.TransientKeeperError("No active displays"),
            ]
            + ["known"] * 3,
            poll_limit=7,
        )
        self.assertGreaterEqual(restore.call_count, 2)
        save.assert_not_called()

    def test_unavailable_display_does_not_discard_pending_icon_move(self) -> None:
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3 + [MOVED_ICONS] * 4,
            fingerprints=["known"] * 4
            + [
                desktop_keeper.TransientKeeperError("No active displays"),
            ]
            + ["known"] * 3,
            poll_limit=8,
        )
        restore.assert_called_once_with(SAVED_ICONS, retry=False)
        save.assert_called_once()
        self.assertEqual(save.call_args.args[3], MOVED_ICONS)
        self.assertEqual(
            save.call_args.kwargs["expected_profile"],
            profile_store()["profiles"]["known"],
        )

    def test_pending_recovery_requires_a_fresh_stability_interval(self) -> None:
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3 + [MOVED_ICONS] * 3,
            fingerprints=["known"] * 4
            + [
                desktop_keeper.TransientKeeperError("No active displays"),
            ]
            + ["known"] * 2,
            poll_limit=7,
        )
        restore.assert_called_once_with(SAVED_ICONS, retry=False)
        save.assert_not_called()

    def test_pending_recovery_resets_stability_after_finder_error(self) -> None:
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3
            + [
                MOVED_ICONS,
                MOVED_ICONS,
                desktop_keeper.TransientKeeperError("Finder is busy"),
                MOVED_ICONS,
                MOVED_ICONS,
            ],
            fingerprints=["known"] * 4
            + [
                desktop_keeper.TransientKeeperError("No active displays"),
            ]
            + ["known"] * 4,
            poll_limit=9,
        )
        restore.assert_called_once_with(SAVED_ICONS, retry=False)
        save.assert_not_called()

    def test_pending_move_and_failed_recheck_pause_same_setup(self) -> None:
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3 + [MOVED_ICONS] * 2 + [RIGHT_ALIGNED_ICONS] * 2,
            poll_limit=7,
            display_checks=[None] * 5
            + [
                desktop_keeper.TransientKeeperError("No active displays"),
            ]
            + [None] * 2,
        )
        restore.assert_called_once_with(SAVED_ICONS, retry=False)
        save.assert_not_called()
        self.assertIn("monitoring paused", self.watch_output)

    def test_pending_pause_does_not_block_another_known_setup(self) -> None:
        store = {
            "profiles": {
                "first": {"icons": SAVED_ICONS},
                "second": {"icons": RIGHT_ALIGNED_ICONS},
            }
        }
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3 + [MOVED_ICONS, RIGHT_ALIGNED_ICONS, RIGHT_ALIGNED_ICONS],
            store=store,
            fingerprints=["first"] * 4
            + [
                desktop_keeper.TransientKeeperError("No active displays"),
                "first",
                "second",
                "first",
            ],
            poll_limit=8,
        )
        self.assertEqual(
            restore.call_args_list,
            [
                mock.call(SAVED_ICONS, retry=False),
                mock.call(RIGHT_ALIGNED_ICONS, retry=False),
            ],
        )
        self.assertIn("monitoring paused", self.watch_output)
        save.assert_not_called()

    def test_unreadable_sample_restarts_pending_autosave_interval(self):
        save, _ = self.run_watch(
            [SAVED_ICONS] * 3
            + [MOVED_ICONS, desktop_keeper.KeeperError("unreadable"), MOVED_ICONS],
            poll_limit=6,
        )
        save.assert_not_called()

    def test_manual_save_during_unreadable_sample_is_preserved(self):
        updated = profile_store(icons=RIGHT_ALIGNED_ICONS)
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3 + [MOVED_ICONS, desktop_keeper.KeeperError("unreadable")],
            stores=[profile_store()] * 6 + [updated] * 4,
            poll_limit=9,
        )
        self.assertIn("monitoring paused", self.watch_output)
        restore.assert_called_once()
        save.assert_not_called()

    def test_missing_profile_after_verification_reports_once(self):
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3,
            stores=[profile_store()] * 4 + [desktop_keeper.empty_store()] * 3,
            poll_limit=6,
        )
        self.assertIn("autosave enabled", self.watch_output)
        self.assertEqual(
            self.watch_output.count("saved layout for Display known is unavailable"), 1
        )
        restore.assert_called_once()
        save.assert_not_called()

    def test_pending_recovery_pauses_if_saved_profile_changed(self) -> None:
        changed_store = profile_store(icons=RIGHT_ALIGNED_ICONS)
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3 + [MOVED_ICONS],
            stores=[profile_store()] * 5 + [changed_store] * 3,
            fingerprints=["known"] * 4
            + [
                desktop_keeper.TransientKeeperError("No active displays"),
            ]
            + ["known"] * 3,
            poll_limit=8,
        )
        restore.assert_called_once_with(SAVED_ICONS, retry=False)
        save.assert_not_called()
        self.assertIn("monitoring paused", self.watch_output)

    def test_conditional_save_rechecks_profile_under_lock(self) -> None:
        with (
            mock.patch.object(
                desktop_keeper, "store_write_lock", return_value=nullcontext()
            ),
            mock.patch.object(
                desktop_keeper,
                "load_store",
                return_value=profile_store(icons=RIGHT_ALIGNED_ICONS),
            ),
            mock.patch.object(desktop_keeper, "save_store") as save_store,
        ):
            saved = desktop_keeper.save_profile(
                "known",
                "Display",
                [],
                MOVED_ICONS,
                expected_profile=profile_store()["profiles"]["known"],
            )
        self.assertFalse(saved)
        save_store.assert_not_called()

    def test_pending_recovery_writes_only_matching_temporary_profile(self) -> None:
        clock = FakeClock(1.0, 8)
        store = profile_store()
        store["profiles"]["other"] = {"icons": RIGHT_ALIGNED_ICONS}

        def display() -> tuple[str, str, list[dict[str, str]]]:
            if clock.polls == 4:
                raise desktop_keeper.TransientKeeperError("No active displays")
            return "known", "Display", []

        with tempfile.TemporaryDirectory() as temporary:
            app_dir = Path(temporary) / "state"
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(
                    desktop_keeper, "STORE_PATH", app_dir / "layouts.json"
                ),
                mock.patch.object(
                    desktop_keeper, "current_display_profile", side_effect=display
                ),
                mock.patch.object(
                    desktop_keeper,
                    "fetch_desktop_layout",
                    side_effect=lambda: SAVED_ICONS if clock.polls < 3 else MOVED_ICONS,
                ),
                mock.patch.object(
                    desktop_keeper, "restore_desktop_layout", return_value=(2, 0)
                ),
                mock.patch.object(
                    desktop_keeper, "load_notification_level", return_value="off"
                ),
                mock.patch.object(
                    desktop_keeper.time, "monotonic", side_effect=clock.time
                ),
                mock.patch.object(
                    desktop_keeper.time, "sleep", side_effect=clock.sleep
                ),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                desktop_keeper.save_store(store)
                self.assertEqual(desktop_keeper.command_watch(watch_args()), 0)
                result = desktop_keeper.load_store()
            self.assertEqual(result["profiles"]["known"]["icons"], MOVED_ICONS)
            self.assertEqual(result["profiles"]["other"]["icons"], RIGHT_ALIGNED_ICONS)

    def test_manual_save_during_pending_autosave_is_not_overwritten(self) -> None:
        clock = FakeClock(1.0, 8)
        manual_saved = False
        restore = mock.Mock(return_value=(2, 0))
        output = io.StringIO()

        with tempfile.TemporaryDirectory() as temporary:
            app_dir = Path(temporary) / "state"

            def fetch() -> list[dict[str, object]]:
                nonlocal manual_saved
                if clock.polls == 5 and not manual_saved:
                    manual_saved = True
                    desktop_keeper.save_profile(
                        "known", "Display", [], RIGHT_ALIGNED_ICONS
                    )
                return SAVED_ICONS if clock.polls < 3 else MOVED_ICONS

            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(
                    desktop_keeper, "STORE_PATH", app_dir / "layouts.json"
                ),
                mock.patch.object(
                    desktop_keeper,
                    "current_display_profile",
                    return_value=("known", "Display", []),
                ),
                mock.patch.object(
                    desktop_keeper, "fetch_desktop_layout", side_effect=fetch
                ),
                mock.patch.object(desktop_keeper, "restore_desktop_layout", restore),
                mock.patch.object(
                    desktop_keeper, "load_notification_level", return_value="off"
                ),
                mock.patch.object(
                    desktop_keeper.time, "monotonic", side_effect=clock.time
                ),
                mock.patch.object(
                    desktop_keeper.time, "sleep", side_effect=clock.sleep
                ),
                redirect_stdout(output),
                redirect_stderr(io.StringIO()),
            ):
                desktop_keeper.save_store(profile_store())
                self.assertEqual(desktop_keeper.command_watch(watch_args()), 0)
                result = desktop_keeper.load_store()
            self.assertTrue(manual_saved)
            self.assertEqual(result["profiles"]["known"]["icons"], RIGHT_ALIGNED_ICONS)
            restore.assert_called_once_with(SAVED_ICONS, retry=False)
            self.assertIn("monitoring paused", output.getvalue())

    def test_manual_save_during_initial_capture_is_not_overwritten(self) -> None:
        clock = FakeClock(1.0, 1)
        with tempfile.TemporaryDirectory() as temporary:
            app_dir = Path(temporary) / "state"

            def fetch() -> list[dict[str, object]]:
                desktop_keeper.save_profile("known", "Display", [], RIGHT_ALIGNED_ICONS)
                return MOVED_ICONS

            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(
                    desktop_keeper, "STORE_PATH", app_dir / "layouts.json"
                ),
                mock.patch.object(
                    desktop_keeper,
                    "current_display_profile",
                    return_value=("known", "Display", []),
                ),
                mock.patch.object(
                    desktop_keeper, "fetch_desktop_layout", side_effect=fetch
                ),
                mock.patch.object(
                    desktop_keeper, "load_notification_level", return_value="off"
                ),
                mock.patch.object(
                    desktop_keeper.time, "monotonic", side_effect=clock.time
                ),
                mock.patch.object(
                    desktop_keeper.time, "sleep", side_effect=clock.sleep
                ),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                desktop_keeper.save_store(desktop_keeper.empty_store())
                try:
                    desktop_keeper.command_watch(watch_args())
                except KeyboardInterrupt:
                    self.assertEqual(clock.polls, 1)
                result = desktop_keeper.load_store()
            self.assertEqual(result["profiles"]["known"]["icons"], RIGHT_ALIGNED_ICONS)

    def test_pending_recovery_pauses_if_conditional_save_loses_race(self) -> None:
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3 + [MOVED_ICONS] * 4,
            fingerprints=["known"] * 4
            + [
                desktop_keeper.TransientKeeperError("No active displays"),
            ]
            + ["known"] * 3,
            poll_limit=8,
            save_side_effects=[False],
        )
        restore.assert_called_once_with(SAVED_ICONS, retry=False)
        save.assert_called_once()
        self.assertIn("monitoring paused", self.watch_output)

    def test_failed_display_recheck_restarts_restore_guard(self) -> None:
        save, restore = self.run_watch(
            [SAVED_ICONS] * 3 + [RIGHT_ALIGNED_ICONS] * 4,
            poll_limit=7,
            display_checks=[None] * 4
            + [
                desktop_keeper.TransientKeeperError("No active displays"),
            ]
            + [None] * 6,
        )
        self.assertGreaterEqual(restore.call_count, 2)
        save.assert_not_called()

    def test_profiler_finder_and_watcher_round_trip(self) -> None:
        original = DisplaySummaryTests.display_item()
        changed = DisplaySummaryTests.display_item(pixels="2560 x 1664")
        first_fp = desktop_keeper.display_fingerprint_from_items([original])[0]
        second_fp = desktop_keeper.display_fingerprint_from_items([changed])[0]
        view = {"icon_size": 64.0, "grid_spacing": 54.0}
        first_fp = desktop_keeper.desktop_profile_fingerprint(first_fp, view)
        second_fp = desktop_keeper.desktop_profile_fingerprint(second_fp, view)
        store = {
            "version": 1,
            "deleted_fingerprints": [],
            "profiles": {
                first_fp: {"icons": SAVED_ICONS},
                second_fp: {"icons": RIGHT_ALIGNED_ICONS},
            },
        }
        clock = FakeClock(1.0, 18)
        desktop = list(MOVED_ICONS)

        def profiler(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
            display = changed if 6 <= clock.polls < 12 else original
            payload = {"SPDisplaysDataType": [{"spdisplays_ndrvs": [display]}]}
            return subprocess.CompletedProcess(args, 0, json.dumps(payload), "")

        def restore(
            icons: list[dict[str, object]], *, retry: bool = True
        ) -> tuple[int, int]:
            desktop[:] = icons
            return len(icons), 0

        save = mock.Mock()
        restore_mock = mock.Mock(side_effect=restore)
        notifications = desktop_keeper.NotificationManager(
            clock=clock.time, synchronous=True
        )
        with (
            mock.patch.object(desktop_keeper, "run_command", side_effect=profiler),
            mock.patch.object(
                desktop_keeper, "desktop_view_settings", return_value=view
            ),
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(
                desktop_keeper,
                "fetch_desktop_layout",
                side_effect=lambda: list(desktop),
            ),
            mock.patch.object(desktop_keeper, "restore_desktop_layout", restore_mock),
            mock.patch.object(desktop_keeper, "save_profile", save),
            mock.patch.object(
                desktop_keeper, "NotificationManager", return_value=notifications
            ),
            mock.patch.object(
                desktop_keeper, "load_notification_level", return_value="off"
            ),
            mock.patch.object(desktop_keeper.time, "monotonic", side_effect=clock.time),
            mock.patch.object(desktop_keeper.time, "sleep", side_effect=clock.sleep),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(desktop_keeper.command_watch(watch_args()), 0)
        self.assertEqual(
            restore_mock.call_args_list,
            [
                mock.call(SAVED_ICONS, retry=False),
                mock.call(RIGHT_ALIGNED_ICONS, retry=False),
                mock.call(SAVED_ICONS, retry=False),
            ],
        )
        self.assertEqual(desktop, SAVED_ICONS)
        save.assert_not_called()

    def test_wrong_layout_and_single_move_never_autosave(self) -> None:
        changed_wrong = [
            {"name": "One", "x": 880, "y": 100},
            {"name": "Two", "x": 900, "y": 200},
        ]
        save_profile, restore_layout = self.run_watch(
            [RIGHT_ALIGNED_ICONS, changed_wrong, changed_wrong, changed_wrong],
            poll_limit=4,
        )
        save_profile.assert_not_called()
        self.assertGreaterEqual(restore_layout.call_count, 2)

    def test_verified_layout_then_stable_move_autosaves_once(self) -> None:
        save_profile, _ = self.run_watch(
            [
                SAVED_ICONS,
                SAVED_ICONS,
                SAVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
            ],
            poll_limit=6,
        )
        save_profile.assert_called_once()
        self.assertEqual(save_profile.call_args.args[3], MOVED_ICONS)

    def test_empty_layout_then_new_icon_autosaves_after_verification(self) -> None:
        new_icons = [{"name": "New", "x": 300, "y": 300}]
        save, _ = self.run_watch(
            [[], [], [], new_icons, new_icons, new_icons],
            store=profile_store(icons=[]),
            poll_limit=6,
        )
        save.assert_called_once()
        self.assertEqual(save.call_args.args[3], new_icons)

    def test_empty_layout_with_preexisting_unrelated_icon_is_not_verified(self) -> None:
        new_icons = [{"name": "New", "x": 300, "y": 300}]
        save, _ = self.run_watch(
            [new_icons] * 5, store=profile_store(icons=[]), poll_limit=5
        )
        save.assert_not_called()

    def test_move_before_verification_resets_guard(self) -> None:
        save_profile, restore_layout = self.run_watch(
            [SAVED_ICONS, MOVED_ICONS, MOVED_ICONS, MOVED_ICONS],
            poll_limit=4,
        )
        save_profile.assert_not_called()
        self.assertGreaterEqual(restore_layout.call_count, 2)

    def test_transient_fetch_error_delays_but_does_not_disable_guard(self) -> None:
        save_profile, _ = self.run_watch(
            [
                desktop_keeper.TransientKeeperError("Finder is busy"),
                SAVED_ICONS,
                SAVED_ICONS,
                SAVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
            ],
            poll_limit=7,
        )
        save_profile.assert_called_once()
        self.assertEqual(save_profile.call_args.args[3], MOVED_ICONS)

    def test_keeper_error_restarts_restore_verification(self) -> None:
        save_profile, _ = self.run_watch(
            [
                SAVED_ICONS,
                desktop_keeper.KeeperError("Finder read failed"),
                SAVED_ICONS,
                SAVED_ICONS,
            ],
            poll_limit=4,
        )
        save_profile.assert_not_called()
        self.assertNotIn("autosave enabled", self.watch_output)

    def test_fingerprint_change_discards_pending_state(self) -> None:
        store = {
            "version": 1,
            "profiles": {
                "first": {"display_fingerprint": "first", "icons": SAVED_ICONS},
                "second": {"display_fingerprint": "second", "icons": SAVED_ICONS},
            },
        }
        save_profile, _ = self.run_watch(
            [
                SAVED_ICONS,
                SAVED_ICONS,
                SAVED_ICONS,
                MOVED_ICONS,
                RIGHT_ALIGNED_ICONS,
                RIGHT_ALIGNED_ICONS,
            ],
            store=store,
            fingerprints=["first", "first", "first", "first", "second", "second"],
            poll_limit=6,
        )
        save_profile.assert_not_called()

    def test_unknown_fingerprint_still_saves_initial_baseline(self) -> None:
        store = {"version": 1, "profiles": {}}
        save_profile, restore_layout = self.run_watch(
            [SAVED_ICONS],
            store=store,
            fingerprints=["unknown"],
            poll_limit=1,
        )
        save_profile.assert_called_once()
        restore_layout.assert_not_called()

    def test_deleted_fingerprint_is_not_restored_fetched_or_saved(self) -> None:
        store = {
            "version": 1,
            "profiles": {},
            "deleted_fingerprints": ["deleted"],
        }
        save_profile, restore_layout = self.run_watch(
            [],
            store=store,
            fingerprints=["deleted", "deleted"],
            poll_limit=2,
        )

        save_profile.assert_not_called()
        restore_layout.assert_not_called()
        self.assertEqual(
            self.watch_output.count(
                "display setup remains unmanaged until it is saved again"
            ),
            1,
        )

    def test_watcher_continues_with_other_saved_setup_after_deleted_one(self) -> None:
        store = {
            "version": 1,
            "profiles": {
                "known": {
                    "display_fingerprint": "known",
                    "icons": SAVED_ICONS,
                }
            },
            "deleted_fingerprints": ["deleted"],
        }
        save_profile, restore_layout = self.run_watch(
            [SAVED_ICONS],
            store=store,
            fingerprints=["deleted", "known"],
            poll_limit=2,
        )

        save_profile.assert_not_called()
        restore_layout.assert_called_once_with(SAVED_ICONS, retry=False)

    def test_delete_race_blocks_initial_baseline_write(self) -> None:
        store = {"version": 1, "profiles": {}}
        save_profile, restore_layout = self.run_watch(
            [SAVED_ICONS],
            store=store,
            save_side_effects=[False],
            fingerprints=["deleted"],
            poll_limit=1,
            notification_level="all",
        )

        save_profile.assert_called_once()
        restore_layout.assert_not_called()
        self.assertIn(
            "initial baseline skipped because the saved layout",
            self.watch_output,
        )
        self.send_notification.assert_not_called()

    def test_delete_race_blocks_pending_autosave_write(self) -> None:
        save_profile, _ = self.run_watch(
            [
                SAVED_ICONS,
                SAVED_ICONS,
                SAVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
            ],
            save_side_effects=[False],
            poll_limit=6,
            notification_level="all",
        )

        save_profile.assert_called_once()
        self.assertIn(
            "autosave skipped because the saved layout",
            self.watch_output,
        )
        self.assertNotIn("autosaved layout for", self.watch_output)
        self.send_notification.assert_called_once_with(
            "Restored and verified “Display known”."
        )

    def test_unknown_fingerprint_retries_initial_baseline(self) -> None:
        empty_store = {"version": 1, "profiles": {}}
        save_profile, restore_layout = self.run_watch(
            [SAVED_ICONS, SAVED_ICONS],
            stores=[empty_store, empty_store],
            save_side_effects=[desktop_keeper.KeeperError("write failed"), True],
            fingerprints=["unknown", "unknown"],
            poll_limit=2,
            notification_level="all",
        )
        self.assertEqual(save_profile.call_count, 2)
        restore_layout.assert_not_called()
        self.assertEqual(
            self.send_notification.call_args_list,
            [
                mock.call(
                    "Layout monitoring needs attention. Run doctor and check the error log."
                ),
                mock.call("Saved an initial layout for “Display unknown” (2 items)."),
            ],
        )

    def test_missing_known_profile_pauses_with_diagnostic(self) -> None:
        empty_store = {"version": 1, "profiles": {}}
        save_profile, restore_layout = self.run_watch(
            [RIGHT_ALIGNED_ICONS],
            stores=[
                profile_store(),
                profile_store(),
                empty_store,
                empty_store,
                empty_store,
            ],
            poll_limit=4,
        )
        save_profile.assert_not_called()
        restore_layout.assert_called_once()
        self.assertEqual(
            self.watch_output.count(
                "autosave paused because the saved layout for Display known is unavailable"
            ),
            1,
        )

    def test_returning_known_profile_restarts_verification(self) -> None:
        save_profile, _ = self.run_watch(
            [SAVED_ICONS, SAVED_ICONS],
            stores=[
                profile_store(),
                profile_store(),
                {"version": 1, "profiles": {}},
                profile_store(),
                profile_store(),
            ],
            poll_limit=3,
        )
        save_profile.assert_not_called()
        self.assertNotIn("autosave enabled", self.watch_output)

    def test_initial_layout_notification_is_complete(self) -> None:
        save_profile, _ = self.run_watch(
            [SAVED_ICONS],
            store={"version": 1, "profiles": {}},
            fingerprints=["new"],
            poll_limit=1,
            notification_level="all",
        )
        self.send_notification.assert_called_once_with(
            "Saved an initial layout for “Display new” (2 items)."
        )
        save_profile.assert_called_once()

    def test_verified_restore_and_autosave_notifications_are_complete(self) -> None:
        save_profile, _ = self.run_watch(
            [
                SAVED_ICONS,
                SAVED_ICONS,
                SAVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
            ],
            poll_limit=6,
            notification_level="all",
        )
        self.assertEqual(
            self.send_notification.call_args_list,
            [
                mock.call("Restored and verified “Display known”."),
                mock.call("Autosaved “Display known” (2 items)."),
            ],
        )
        save_profile.assert_called_once()

    def test_routine_event_level_boundaries_match_contract(self) -> None:
        self.run_watch(
            [SAVED_ICONS],
            store={"version": 1, "profiles": {}},
            fingerprints=["new"],
            poll_limit=1,
            notification_level="important",
        )
        self.send_notification.assert_not_called()

        self.run_watch(
            [
                SAVED_ICONS,
                SAVED_ICONS,
                SAVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
            ],
            poll_limit=6,
            notification_level="important",
        )
        self.send_notification.assert_called_once_with(
            "Restored and verified “Display known”."
        )

        self.run_watch(
            [SAVED_ICONS, SAVED_ICONS, SAVED_ICONS],
            poll_limit=3,
            notification_level="errors",
        )
        self.send_notification.assert_not_called()

    def test_notification_failure_does_not_interrupt_restore_or_autosave(self) -> None:
        save_profile, restore_layout = self.run_watch(
            [
                SAVED_ICONS,
                SAVED_ICONS,
                SAVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
                MOVED_ICONS,
            ],
            poll_limit=6,
            notification_level="all",
            notification_failure="notifications denied",
        )
        restore_layout.assert_called_once_with(SAVED_ICONS, retry=False)
        save_profile.assert_called_once()
        self.assertIn("autosave enabled", self.watch_output)
        self.assertIn("autosaved layout", self.watch_output)
        self.assertEqual(self.watch_error_output.count("notification skipped"), 1)

    def test_store_failure_notifies_without_saving_or_restoring(self) -> None:
        save, restore = self.run_watch(
            [SAVED_ICONS],
            store={"version": 1, "profiles": {}},
            fingerprints=["new"],
            poll_limit=1,
            notification_level="errors",
            fail_store_once=True,
        )
        self.send_notification.assert_called_once_with(
            "Layout monitoring needs attention. Run doctor and check the error log."
        )
        save.assert_not_called()
        restore.assert_not_called()

    def test_missing_profile_notification_is_complete(self) -> None:
        empty_store = {"version": 1, "profiles": {}}
        self.run_watch(
            [RIGHT_ALIGNED_ICONS],
            stores=[
                profile_store(),
                profile_store(),
                empty_store,
                empty_store,
                empty_store,
            ],
            poll_limit=4,
            notification_level="errors",
        )
        self.send_notification.assert_called_once_with(
            "Saved layout for “Display known” is unavailable. Run status and doctor."
        )

    def test_non_transient_watcher_error_notification_is_complete(self) -> None:
        self.run_watch(
            [
                desktop_keeper.KeeperError("Finder read failed"),
                SAVED_ICONS,
                SAVED_ICONS,
                SAVED_ICONS,
            ],
            poll_limit=4,
            notification_level="errors",
        )
        self.send_notification.assert_called_once_with(
            "Layout monitoring needs attention. Run doctor and check the error log."
        )

    def test_watcher_error_details_do_not_bypass_recovery_cooldown(self) -> None:
        self.run_watch(
            [
                desktop_keeper.KeeperError("Finder read failed once"),
                SAVED_ICONS,
                SAVED_ICONS,
                SAVED_ICONS,
                desktop_keeper.KeeperError("Finder read failed differently"),
                SAVED_ICONS,
            ],
            poll_limit=6,
            notification_level="errors",
        )
        self.send_notification.assert_called_once_with(
            "Layout monitoring needs attention. Run doctor and check the error log."
        )
        self.assertNotIn("watcher-error", self.notification_manager.active_errors)

    def test_transient_and_intentional_states_remain_log_only(self) -> None:
        self.run_watch(
            [
                desktop_keeper.TransientKeeperError("Finder is busy"),
                SAVED_ICONS,
                SAVED_ICONS,
                SAVED_ICONS,
            ],
            poll_limit=4,
            notification_level="errors",
        )
        self.send_notification.assert_not_called()

        self.run_watch(
            [],
            store={
                "version": 1,
                "profiles": {},
                "deleted_fingerprints": ["deleted"],
            },
            fingerprints=["deleted"],
            poll_limit=1,
            notification_level="all",
        )
        self.send_notification.assert_not_called()


class ManualSaveAndParserTests(IsolatedTestCase):
    def test_manual_save_remains_immediate(self) -> None:
        with (
            mock.patch.object(
                desktop_keeper,
                "save_current_profile",
                return_value=("known", "Display known", 2),
            ) as save_current_profile,
            redirect_stdout(io.StringIO()),
        ):
            result = desktop_keeper.command_save(argparse.Namespace(label="Desk"))
        self.assertEqual(result, 0)
        save_current_profile.assert_called_once_with("Desk")

    def test_manual_save_reactivates_deleted_display_setup(self) -> None:
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Display known", []),
            ),
            mock.patch.object(
                desktop_keeper,
                "fetch_desktop_layout",
                return_value=SAVED_ICONS,
            ),
            mock.patch.object(
                desktop_keeper, "store_write_lock", return_value=nullcontext()
            ),
            mock.patch.object(desktop_keeper, "save_profile_locked") as save_profile,
        ):
            result = desktop_keeper.save_current_profile("Desk")

        self.assertEqual(result, ("known", "Display known", 2))
        save_profile.assert_called_once_with(
            "known",
            "Display known",
            [],
            SAVED_ICONS,
            "Desk",
            reactivate_deleted=True,
        )

    def test_timing_arguments_remain_compatible(self) -> None:
        parser = desktop_keeper.build_parser()
        args = parser.parse_args(
            [
                "watch",
                "--interval",
                "1.5",
                "--restore-delay",
                "0",
                "--save-delay",
                "3",
            ]
        )
        self.assertEqual(args.interval, 1.5)
        self.assertEqual(args.restore_delay, 0.0)
        self.assertEqual(args.save_delay, 3.0)

    def test_invalid_interval_is_rejected(self) -> None:
        parser = desktop_keeper.build_parser()
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            parser.parse_args(["watch", "--interval", "0"])


class DeletedProfileStatusTests(IsolatedTestCase):
    def test_deleted_current_setup_requires_no_immediate_action(self) -> None:
        stdout = io.StringIO()
        missing_log = missing_test_path(self)
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("deleted", "Deleted display", []),
            ),
            mock.patch.object(
                desktop_keeper,
                "load_store",
                return_value={
                    "version": 1,
                    "profiles": {
                        "other": {
                            "display_fingerprint": "other",
                            "icons": SAVED_ICONS,
                        }
                    },
                    "deleted_fingerprints": ["deleted"],
                },
            ),
            mock.patch.object(
                desktop_keeper,
                "launch_agent_status",
                return_value=(True, "running"),
            ),
            mock.patch.object(
                desktop_keeper,
                "load_notification_level",
                return_value="important",
            ),
            mock.patch.object(
                desktop_keeper,
                "private_runtime_state",
                return_value="current",
            ),
            mock.patch.object(
                desktop_keeper,
                "configured_launch_agent_timings",
                return_value=(5.0, 2.0, 8.0),
            ),
            mock.patch.object(
                desktop_keeper,
                "log_paths",
                return_value=(missing_log, missing_log),
            ),
            redirect_stdout(stdout),
        ):
            result = desktop_keeper.command_status(argparse.Namespace())

        self.assertEqual(result, 0)
        self.assertIn(
            "Matching layout: no (deleted; this display setup is not managed)",
            stdout.getvalue(),
        )
        self.assertIn("No action is required.", stdout.getvalue())
        self.assertIn(
            "helper continues managing other display setups", stdout.getvalue()
        )


class StatusOutputTests(IsolatedTestCase):
    def test_status_includes_version_settings_and_installed_state(self) -> None:
        stdout = io.StringIO()
        missing_path = missing_test_path(self)
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Main display", []),
            ),
            mock.patch.object(
                desktop_keeper,
                "load_store",
                return_value=profile_store(),
            ),
            mock.patch.object(
                desktop_keeper,
                "launch_agent_status",
                return_value=(True, "running"),
            ),
            mock.patch.object(
                desktop_keeper,
                "load_notification_level",
                return_value="important",
            ) as load_notification_level,
            mock.patch.object(
                desktop_keeper,
                "private_runtime_state",
                return_value="update required",
            ),
            mock.patch.object(
                desktop_keeper,
                "configured_launch_agent_timings",
                return_value=(5.0, 2.0, 8.0),
            ),
            mock.patch.object(desktop_keeper, "STORE_PATH", missing_path),
            mock.patch.object(
                desktop_keeper,
                "log_paths",
                return_value=(missing_path, missing_path),
            ),
            redirect_stdout(stdout),
        ):
            result = desktop_keeper.command_status(argparse.Namespace())

        self.assertEqual(result, 0)
        self.assertIn(
            f"{desktop_keeper.APP_NAME} v{desktop_keeper.APP_VERSION} status",
            stdout.getvalue(),
        )
        self.assertIn("Agent: running", stdout.getvalue())
        self.assertIn("Notifications: important", stdout.getvalue())
        self.assertIn("Installed helper: update required", stdout.getvalue())
        self.assertIn(
            "Run `./Desktop-Keeper.py restart` to configure the background helper",
            stdout.getvalue(),
        )
        self.assertIn(
            "LaunchAgent timing: check 5s; restore delay 2s; autosave delay 8s",
            stdout.getvalue(),
        )
        load_notification_level.assert_called_once_with()

    def test_status_flags_an_unhealthy_agent_with_recovery_guidance(self) -> None:
        stdout = io.StringIO()
        missing_path = missing_test_path(self)
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Main display", []),
            ),
            mock.patch.object(
                desktop_keeper,
                "load_store",
                return_value=profile_store(),
            ),
            mock.patch.object(
                desktop_keeper,
                "launch_agent_status",
                return_value=(True, "loaded but unhealthy"),
            ),
            mock.patch.object(
                desktop_keeper,
                "load_notification_level",
                return_value="off",
            ),
            mock.patch.object(
                desktop_keeper,
                "private_runtime_state",
                return_value="current",
            ),
            mock.patch.object(
                desktop_keeper,
                "configured_launch_agent_timings",
                return_value=(5.0, 2.0, 8.0),
            ),
            mock.patch.object(desktop_keeper, "STORE_PATH", missing_path),
            mock.patch.object(
                desktop_keeper,
                "log_paths",
                return_value=(missing_path, missing_path),
            ),
            redirect_stdout(stdout),
        ):
            result = desktop_keeper.command_status(argparse.Namespace())

        self.assertEqual(result, 0)
        self.assertIn("Agent: loaded but unhealthy", stdout.getvalue())
        self.assertIn(
            "Run `./Desktop-Keeper.py doctor` and inspect watch.err.log.",
            stdout.getvalue(),
        )

    def test_launch_agent_status_distinguishes_running_unhealthy_and_missing(
        self,
    ) -> None:
        cases = [
            (0, "state = running\nactive count = 1\n", (True, "running")),
            (
                0,
                "state = waiting\nactive count = 0\nlast exit code = 1\n",
                (True, "loaded but unhealthy"),
            ),
            (113, "", (False, "not loaded")),
        ]
        for returncode, output, expected in cases:
            with (
                self.subTest(expected=expected),
                mock.patch.object(
                    desktop_keeper,
                    "run_command",
                    return_value=desktop_keeper.subprocess.CompletedProcess(
                        args=[], returncode=returncode, stdout=output, stderr=""
                    ),
                ),
            ):
                self.assertEqual(desktop_keeper.launch_agent_status(), expected)

    def test_configured_launch_agent_timings_read_installed_values(self) -> None:
        with tempfile.TemporaryDirectory(
            prefix="desktop-keeper-status-timing-",
        ) as temporary_directory:
            plist_path = Path(temporary_directory) / "Desktop-Keeper.plist"
            plist_path.write_bytes(
                plistlib.dumps(
                    {
                        "ProgramArguments": [
                            "/usr/bin/python3",
                            "-u",
                            "/private/tmp/Desktop-Keeper.py",
                            "watch",
                            "--interval",
                            "11.0",
                            "--restore-delay",
                            "3.0",
                            "--save-delay",
                            "12.5",
                        ]
                    }
                )
            )
            with mock.patch.object(
                desktop_keeper,
                "LAUNCH_AGENT_PATH",
                plist_path,
            ):
                self.assertEqual(
                    desktop_keeper.configured_launch_agent_timings(),
                    (11.0, 3.0, 12.5),
                )

    def test_runtime_state_distinguishes_missing_current_and_other(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            plist = Path(directory) / "agent.plist"
            other = Path(directory) / "other.py"
            other.write_text("old")
            with (
                mock.patch.object(desktop_keeper, "LAUNCH_AGENT_PATH", plist),
                mock.patch.object(
                    desktop_keeper, "insecure_script_path_reason", return_value=None
                ),
            ):
                self.assertEqual(
                    desktop_keeper.private_runtime_state(), "not installed"
                )
                plist.write_bytes(
                    plistlib.dumps(
                        {"ProgramArguments": ["python", "-u", str(SCRIPT_PATH)]}
                    )
                )
                self.assertEqual(desktop_keeper.private_runtime_state(), "current")
                plist.write_bytes(
                    plistlib.dumps({"ProgramArguments": ["python", "-u", str(other)]})
                )
                self.assertEqual(
                    desktop_keeper.private_runtime_state(), "update required"
                )

    def test_runtime_state_reports_invalid_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            plist = Path(directory) / "agent.plist"
            plist.write_bytes(b"invalid plist")
            with mock.patch.object(desktop_keeper, "LAUNCH_AGENT_PATH", plist):
                self.assertEqual(
                    desktop_keeper.private_runtime_state(),
                    "unavailable; run `./Desktop-Keeper.py doctor`",
                )


class SingleRuntimeTests(IsolatedTestCase):
    def test_launch_agent_uses_trusted_source_without_creating_a_copy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            plist = Path(directory) / "agent.plist"
            legacy = Path(directory) / "app" / "Desktop-Keeper.py"
            with (
                mock.patch.object(desktop_keeper, "LAUNCH_AGENT_PATH", plist),
                mock.patch.object(desktop_keeper, "INSTALLED_SCRIPT_PATH", legacy),
                mock.patch.object(
                    desktop_keeper,
                    "trusted_runtime_source",
                    return_value=(SCRIPT_PATH, b"source"),
                ),
                mock.patch.object(
                    desktop_keeper,
                    "launch_agent_python_executable",
                    return_value=Path("/usr/bin/python3"),
                ),
            ):
                desktop_keeper.write_launch_agent(5, 2, 8)
            data = plistlib.loads(plist.read_bytes())
            self.assertEqual(data["ProgramArguments"][2], str(SCRIPT_PATH))
            self.assertFalse(legacy.exists())

    def test_delete_refuses_legacy_helper_until_migrated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "Desktop-Keeper.py"
            plist = Path(directory) / "agent.plist"
            plist.write_bytes(
                plistlib.dumps({"ProgramArguments": ["python", "-u", str(legacy)]})
            )
            with (
                mock.patch.object(desktop_keeper, "LAUNCH_AGENT_PATH", plist),
                mock.patch.object(desktop_keeper, "INSTALLED_SCRIPT_PATH", legacy),
                mock.patch.object(desktop_keeper, "agent_loaded", return_value=True),
                mock.patch.object(desktop_keeper, "save_store") as save,
            ):
                with self.assertRaisesRegex(
                    desktop_keeper.KeeperError, "migrate the helper"
                ):
                    desktop_keeper.delete_saved_profile_locked("example")
                save.assert_not_called()


class UninstallTests(IsolatedTestCase):
    def setUp(self):
        patcher = mock.patch.object(desktop_keeper, "remove_notification_helper")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_uninstall_removes_notification_settings_with_private_state(self) -> None:
        with tempfile.TemporaryDirectory(
            prefix="desktop-keeper-uninstall-unit-",
        ) as temporary_directory:
            temporary_root = Path(temporary_directory)
            app_dir = temporary_root / "Application Support" / "Desktop-Keeper"
            launch_agent = temporary_root / "LaunchAgents" / "Desktop-Keeper.plist"
            app_dir.mkdir(parents=True)
            launch_agent.parent.mkdir(parents=True)
            for name in (
                "settings.json",
                "layouts.json",
                "watch.log",
                "watch.err.log",
                "Desktop-Keeper.py",
            ):
                (app_dir / name).write_text("test\n", encoding="utf-8")
            launch_agent.write_text("test\n", encoding="utf-8")

            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(
                    desktop_keeper,
                    "LAUNCH_AGENT_PATH",
                    launch_agent,
                ),
                mock.patch.object(desktop_keeper, "stop_agent") as stop_agent,
                redirect_stdout(io.StringIO()),
            ):
                result = desktop_keeper.command_uninstall(argparse.Namespace())

            self.assertEqual(result, 0)
            stop_agent.assert_called_once_with()
            self.assertFalse(app_dir.exists())
            self.assertFalse(launch_agent.exists())

    def test_failed_uninstall_does_not_create_missing_private_state(self) -> None:
        with tempfile.TemporaryDirectory(
            prefix="desktop-keeper-failed-uninstall-unit-",
        ) as temporary_directory:
            app_dir = (
                Path(temporary_directory) / "Application Support" / "Desktop-Keeper"
            )
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(
                    desktop_keeper,
                    "stop_agent",
                    side_effect=desktop_keeper.KeeperError("stop failed"),
                ),
                self.assertRaisesRegex(desktop_keeper.KeeperError, "stop failed"),
            ):
                desktop_keeper.command_uninstall(argparse.Namespace())

            self.assertFalse(app_dir.exists())


class LifecycleLockTests(IsolatedTestCase):
    def test_state_lock_serializes_concurrent_writers(self) -> None:
        with tempfile.TemporaryDirectory(
            prefix="desktop-keeper-state-lock-unit-",
        ) as temporary_directory:
            app_dir = Path(temporary_directory) / "app"
            app_dir.mkdir()
            child_code = """
import fcntl
import os
import sys

fd = os.open(sys.argv[1], os.O_RDONLY)
fcntl.flock(fd, fcntl.LOCK_EX)
print("locked", flush=True)
sys.stdin.readline()
os.close(fd)
"""
            child = subprocess.Popen(
                [sys.executable, "-c", child_code, str(app_dir.parent)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )

            def cleanup_child() -> None:
                if child.poll() is None:
                    child.kill()
                    child.wait()
                if child.stdin is not None and not child.stdin.closed:
                    child.stdin.close()
                if child.stdout is not None and not child.stdout.closed:
                    child.stdout.close()

            self.addCleanup(cleanup_child)
            assert child.stdout is not None
            assert child.stdin is not None
            self.assertEqual(child.stdout.readline(), "locked\n")

            attempted_lock = threading.Event()
            acquired_lock = threading.Event()
            real_flock = desktop_keeper.fcntl.flock

            def observed_flock(fd: int, operation: int) -> None:
                attempted_lock.set()
                real_flock(fd, operation)

            def acquire_current_lock() -> None:
                with desktop_keeper.store_write_lock():
                    acquired_lock.set()

            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(
                    desktop_keeper.fcntl,
                    "flock",
                    side_effect=observed_flock,
                ),
            ):
                thread = threading.Thread(target=acquire_current_lock)
                thread.start()
                try:
                    self.assertTrue(attempted_lock.wait(timeout=2))
                    self.assertFalse(acquired_lock.is_set())
                finally:
                    child.stdin.write("\n")
                    child.stdin.flush()
                    child.wait(timeout=2)
                    child.stdin.close()
                    child.stdout.close()
                    thread.join(timeout=2)

            self.assertFalse(thread.is_alive())
            self.assertTrue(acquired_lock.is_set())

    def test_agent_install_and_restart_holds_shared_state_lock(self) -> None:
        state = {"locked": False}

        @contextmanager
        def state_lock():
            self.assertFalse(state["locked"])
            state["locked"] = True
            try:
                yield
            finally:
                state["locked"] = False

        def assert_locked(*_: object, **__: object) -> None:
            self.assertTrue(state["locked"])

        args = argparse.Namespace(
            interval=5.0,
            restore_delay=2.0,
            save_delay=8.0,
        )
        with (
            mock.patch.object(
                desktop_keeper,
                "store_write_lock",
                side_effect=state_lock,
            ) as store_write_lock,
            mock.patch.object(
                desktop_keeper,
                "write_launch_agent",
                side_effect=assert_locked,
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=False),
            mock.patch.object(
                desktop_keeper,
                "bootstrap_agent",
                side_effect=assert_locked,
            ),
            mock.patch.object(
                desktop_keeper,
                "INSTALLED_SCRIPT_PATH",
                missing_test_path(self),
            ),
            mock.patch.object(
                desktop_keeper,
                "LAUNCH_AGENT_PATH",
                missing_test_path(self),
            ),
        ):
            desktop_keeper.install_and_start_agent(args)

        store_write_lock.assert_called_once_with()
        self.assertFalse(state["locked"])

    def test_incomplete_restore_keeps_service_stopped(self):
        with (
            mock.patch.object(desktop_keeper, "stop_agent"),
            mock.patch.object(
                desktop_keeper, "agent_service_state", return_value=(False, None)
            ),
            mock.patch.object(
                desktop_keeper,
                "restore_private_file",
                side_effect=[OSError("write failed"), "restored"],
            ) as restore,
            mock.patch.object(desktop_keeper, "bootstrap_agent") as bootstrap,
        ):
            summary = desktop_keeper.rollback_agent_install_state(
                b"plist", b"runtime", True, stop_current=True
            )
        self.assertIn("Rollback was incomplete", summary)
        self.assertEqual(restore.call_count, 2)
        bootstrap.assert_not_called()

    def test_unconfirmed_stop_preserves_plist_after_unhealthy_start(self):
        plist = desktop_keeper.LAUNCH_AGENT_PATH
        plist.parent.mkdir(parents=True)
        plist.write_bytes(b"fixture")
        with (
            mock.patch.object(
                desktop_keeper,
                "run_command",
                return_value=subprocess.CompletedProcess(
                    [], 0, "state = waiting\nactive count = 0\n", ""
                ),
            ),
            mock.patch.object(desktop_keeper.time, "sleep"),
            mock.patch.object(
                desktop_keeper,
                "stop_agent",
                side_effect=desktop_keeper.KeeperError("still loaded"),
            ) as stop,
            self.assertRaisesRegex(desktop_keeper.KeeperError, "still loaded"),
        ):
            desktop_keeper.bootstrap_agent()
        stop.assert_called_once_with()
        self.assertEqual(plist.read_bytes(), b"fixture")

    def test_interpreter_version_check_uses_only_known_trusted_candidates(self):
        path = desktop_keeper.APP_DIR / "python3"
        path.parent.mkdir(parents=True)
        path.touch(mode=0o700)
        with (
            mock.patch.object(
                desktop_keeper, "insecure_file_path_reason", return_value=None
            ),
            mock.patch.object(os, "access", return_value=True),
            mock.patch.object(
                desktop_keeper,
                "python_candidates",
                return_value=(str(path), None, "/usr/bin/python3"),
            ),
            mock.patch.object(
                desktop_keeper,
                "run_command",
                return_value=subprocess.CompletedProcess([], 0, "0", ""),
            ) as probe,
        ):
            self.assertIn("3.9", desktop_keeper.python_interpreter_reason(path))
            probe.assert_called_once()
            self.assertIn(
                "unverified",
                desktop_keeper.python_interpreter_reason(Path("/fixture/unrecognised")),
            )
            probe.assert_called_once()

    def test_selected_interpreter_is_the_checked_canonical_path(self):
        with tempfile.TemporaryDirectory() as directory:
            alias = Path(directory) / "python"
            executable = Path(sys.executable).resolve()
            alias.symlink_to(executable)
            with (
                mock.patch.object(sys, "executable", str(alias)),
                mock.patch.object(
                    desktop_keeper, "python_interpreter_reason", return_value=None
                ) as checked,
            ):
                result = desktop_keeper.launch_agent_python_executable()
            self.assertEqual(result, executable)
            checked.assert_called_once_with(result)

    def test_agent_write_failure_attempts_every_state_restore(self) -> None:
        args = argparse.Namespace(interval=5.0, restore_delay=2.0, save_delay=8.0)
        with (
            mock.patch.object(
                desktop_keeper,
                "read_private_file_if_exists",
                side_effect=[b"old plist", b"old runtime"],
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=True),
            mock.patch.object(
                desktop_keeper,
                "write_launch_agent",
                side_effect=desktop_keeper.KeeperError("write failed"),
            ),
            mock.patch.object(
                desktop_keeper,
                "restore_private_file",
                side_effect=[
                    desktop_keeper.KeeperError("plist restore failed"),
                    "restored the previous private runtime",
                ],
            ) as restore_private_file,
            mock.patch.object(
                desktop_keeper,
                "stop_agent",
                return_value=None,
            ) as stop_agent,
            mock.patch.object(desktop_keeper, "bootstrap_agent") as bootstrap_agent,
            self.assertRaisesRegex(
                desktop_keeper.KeeperError,
                "Rollback was incomplete: restore LaunchAgent plist: plist restore failed",
            ),
        ):
            desktop_keeper.install_and_start_agent_locked(args)

        self.assertEqual(restore_private_file.call_count, 2)
        stop_agent.assert_not_called()
        bootstrap_agent.assert_not_called()

    def test_agent_start_failure_does_not_restore_files_if_stop_fails(self) -> None:
        args = argparse.Namespace(interval=5.0, restore_delay=2.0, save_delay=8.0)

        stop_calls = iter([None, desktop_keeper.KeeperError("stop failed")])

        def stop_agent() -> None:
            result = next(stop_calls)
            if result:
                raise result

        with (
            mock.patch.object(
                desktop_keeper,
                "read_private_file_if_exists",
                side_effect=[b"old plist", b"old runtime"],
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", side_effect=[True, True]),
            mock.patch.object(desktop_keeper, "write_launch_agent"),
            mock.patch.object(
                desktop_keeper,
                "stop_agent",
                side_effect=stop_agent,
            ) as stop_agent,
            mock.patch.object(
                desktop_keeper,
                "restore_private_file",
                side_effect=[
                    desktop_keeper.KeeperError("plist restore failed"),
                    "restored the previous private runtime",
                ],
            ) as restore_private_file,
            mock.patch.object(
                desktop_keeper,
                "bootstrap_agent",
                side_effect=[
                    desktop_keeper.KeeperError("start failed"),
                    desktop_keeper.KeeperError("previous restart failed"),
                ],
            ) as bootstrap_agent,
            self.assertRaisesRegex(
                desktop_keeper.KeeperError,
                "cannot confirm the helper is stopped: stop failed",
            ),
        ):
            desktop_keeper.install_and_start_agent_locked(args)

        self.assertEqual(
            stop_agent.call_args_list,
            [mock.call(), mock.call()],
        )
        restore_private_file.assert_not_called()
        bootstrap_agent.assert_called_once_with()

    def test_loaded_agent_without_plist_is_preserved(self) -> None:
        args = argparse.Namespace(interval=5.0, restore_delay=2.0, save_delay=8.0)
        with (
            mock.patch.object(
                desktop_keeper, "read_private_file_if_exists", return_value=None
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=True),
            mock.patch.object(desktop_keeper, "write_launch_agent") as write,
            mock.patch.object(desktop_keeper, "stop_agent") as stop,
            mock.patch.object(desktop_keeper, "bootstrap_agent") as start,
            self.assertRaisesRegex(desktop_keeper.KeeperError, "no plist to restore"),
        ):
            desktop_keeper.install_and_start_agent_locked(args)
        write.assert_not_called()
        stop.assert_not_called()
        start.assert_not_called()

    def test_delete_takes_state_snapshots_and_writes_inside_shared_lock(self) -> None:
        state = {"locked": False}

        @contextmanager
        def state_lock():
            state["locked"] = True
            try:
                yield
            finally:
                state["locked"] = False

        def assert_locked_result(result):
            def checked(*_: object, **__: object):
                self.assertTrue(state["locked"])
                return result

            return checked

        runtime_path = mock.Mock()
        runtime_path.exists.side_effect = assert_locked_result(False)
        plist_path = mock.Mock()
        plist_path.exists.side_effect = assert_locked_result(False)
        store = {
            "version": 1,
            "profiles": {
                "current": {"display_fingerprint": "current", "icons": SAVED_ICONS},
                "old": {"display_fingerprint": "old", "icons": MOVED_ICONS},
            },
            "deleted_fingerprints": [],
        }
        with (
            mock.patch.object(
                desktop_keeper,
                "store_write_lock",
                side_effect=state_lock,
            ) as store_write_lock,
            mock.patch.object(
                desktop_keeper,
                "agent_loaded",
                side_effect=assert_locked_result(True),
            ),
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                side_effect=assert_locked_result(("current", "Main", [])),
            ),
            mock.patch.object(
                desktop_keeper,
                "load_store",
                side_effect=assert_locked_result(store),
            ),
            mock.patch.object(
                desktop_keeper,
                "save_store",
                side_effect=assert_locked_result(None),
            ),
            mock.patch.object(desktop_keeper, "INSTALLED_SCRIPT_PATH", runtime_path),
            mock.patch.object(desktop_keeper, "LAUNCH_AGENT_PATH", plist_path),
            mock.patch.object(desktop_keeper, "stop_agent") as stop_agent,
            mock.patch.object(desktop_keeper, "bootstrap_agent") as bootstrap_agent,
        ):
            was_loaded = desktop_keeper.delete_saved_profile("old")

        self.assertTrue(was_loaded)
        store_write_lock.assert_called_once_with()
        stop_agent.assert_not_called()
        bootstrap_agent.assert_not_called()
        self.assertFalse(state["locked"])

    def test_stop_holds_shared_state_lock(self) -> None:
        state = {"locked": False}

        @contextmanager
        def state_lock():
            state["locked"] = True
            try:
                yield
            finally:
                state["locked"] = False

        def stop_agent() -> None:
            self.assertTrue(state["locked"])

        with (
            mock.patch.object(
                desktop_keeper,
                "store_write_lock",
                side_effect=state_lock,
            ) as store_write_lock,
            mock.patch.object(
                desktop_keeper,
                "stop_agent",
                side_effect=stop_agent,
            ),
            redirect_stdout(io.StringIO()),
        ):
            result = desktop_keeper.command_stop(argparse.Namespace())

        self.assertEqual(result, 0)
        store_write_lock.assert_called_once_with()
        self.assertFalse(state["locked"])


class DeleteProfileTests(IsolatedTestCase):
    def setUp(self) -> None:
        source_patcher = mock.patch.object(
            desktop_keeper,
            "trusted_runtime_source",
            return_value=(SCRIPT_PATH, SCRIPT_PATH.read_bytes()),
        )
        source_patcher.start()
        self.addCleanup(source_patcher.stop)
        self.temporary_directory = tempfile.TemporaryDirectory(
            prefix="desktop-keeper-delete-unit-"
        )
        self.addCleanup(self.temporary_directory.cleanup)
        temporary_root = Path(self.temporary_directory.name)
        self.runtime_path = temporary_root / "app" / "Desktop-Keeper.py"
        self.plist_path = temporary_root / "LaunchAgents" / "Desktop-Keeper.plist"
        app_dir_patcher = mock.patch.object(
            desktop_keeper, "APP_DIR", self.runtime_path.parent
        )
        app_dir_patcher.start()
        self.addCleanup(app_dir_patcher.stop)
        self.runtime_path_patcher = mock.patch.object(
            desktop_keeper, "INSTALLED_SCRIPT_PATH", self.runtime_path
        )
        self.plist_path_patcher = mock.patch.object(
            desktop_keeper, "LAUNCH_AGENT_PATH", self.plist_path
        )
        self.runtime_path_patcher.start()
        self.plist_path_patcher.start()
        self.addCleanup(self.runtime_path_patcher.stop)
        self.addCleanup(self.plist_path_patcher.stop)
        self.store_write_lock_patcher = mock.patch.object(
            desktop_keeper,
            "store_write_lock",
            side_effect=lambda: nullcontext(),
        )
        self.store_write_lock = self.store_write_lock_patcher.start()
        self.addCleanup(self.store_write_lock_patcher.stop)

    def install_current_runtime(self) -> None:
        self.plist_path.parent.mkdir(parents=True, exist_ok=True)
        self.plist_path.write_bytes(
            plistlib.dumps(
                {"ProgramArguments": [sys.executable, "-u", str(SCRIPT_PATH)]}
            )
        )
        self.runtime_path.parent.mkdir(parents=True, exist_ok=True)
        self.runtime_path.write_bytes(SCRIPT_PATH.read_bytes())

    @staticmethod
    def delete_args(
        *,
        fingerprint: str | None = None,
        current: bool = False,
        yes: bool = True,
    ) -> argparse.Namespace:
        return argparse.Namespace(fingerprint=fingerprint, current=current, yes=yes)

    def test_parser_requires_exactly_one_delete_selector(self) -> None:
        parser = desktop_keeper.build_parser()
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            parser.parse_args(["delete"])
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            parser.parse_args(
                ["delete", "--fingerprint", "known", "--current", "--yes"]
            )

        fingerprint_args = parser.parse_args(
            ["delete", "--fingerprint", "known", "--yes"]
        )
        self.assertEqual(fingerprint_args.fingerprint, "known")
        self.assertFalse(fingerprint_args.current)
        self.assertTrue(fingerprint_args.yes)

        current_args = parser.parse_args(["delete", "--current", "--yes"])
        self.assertIsNone(current_args.fingerprint)
        self.assertTrue(current_args.current)

    def test_delete_cannot_stop_loaded_agent_without_plist(self):
        for result in (
            ("known", "Display", []),
            desktop_keeper.KeeperError("display unavailable"),
        ):
            with (
                self.subTest(result=result),
                mock.patch.object(
                    desktop_keeper, "load_store", return_value=profile_store()
                ),
                mock.patch.object(desktop_keeper, "agent_loaded", return_value=True),
                mock.patch.object(
                    desktop_keeper, "current_display_profile", side_effect=[result]
                ),
                mock.patch.object(desktop_keeper, "stop_agent") as stop,
                mock.patch.object(desktop_keeper, "save_store") as save,
                self.assertRaisesRegex(
                    desktop_keeper.KeeperError, "no plist to restore"
                ),
            ):
                desktop_keeper.delete_saved_profile("known")
            stop.assert_not_called()
            save.assert_not_called()

    def test_unknown_fingerprint_fails_without_agent_or_store_mutation(self) -> None:
        with (
            mock.patch.object(
                desktop_keeper, "load_store", return_value=profile_store()
            ),
            mock.patch.object(desktop_keeper, "agent_loaded") as agent_loaded,
            mock.patch.object(desktop_keeper, "save_store") as save_store,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()) as stderr,
        ):
            result = desktop_keeper.command_delete(
                self.delete_args(fingerprint="missing")
            )

        self.assertEqual(result, 2)
        self.assertIn("No saved layout for fingerprint missing.", stderr.getvalue())
        agent_loaded.assert_not_called()
        save_store.assert_not_called()

    def test_non_interactive_delete_requires_yes(self) -> None:
        fake_stdin = mock.Mock()
        fake_stdin.isatty.return_value = False
        with (
            mock.patch.object(
                desktop_keeper, "load_store", return_value=profile_store()
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=False),
            mock.patch.object(desktop_keeper.sys, "stdin", fake_stdin),
            mock.patch.object(desktop_keeper, "save_store") as save_store,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()) as stderr,
        ):
            result = desktop_keeper.command_delete(
                self.delete_args(fingerprint="known", yes=False)
            )

        self.assertEqual(result, 2)
        self.assertIn("requires --yes", stderr.getvalue())
        save_store.assert_not_called()

    def test_cancelled_current_delete_warns_before_confirmation(self) -> None:
        fake_stdin = mock.Mock()
        fake_stdin.isatty.return_value = True
        stdout = io.StringIO()

        def reject_delete(_: str) -> bool:
            self.assertIn(
                "restart the loaded background helper if required",
                stdout.getvalue(),
            )
            self.assertIn(
                "remain unmanaged until you save it again",
                stdout.getvalue(),
            )
            return False

        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Main", []),
            ),
            mock.patch.object(
                desktop_keeper, "load_store", return_value=profile_store()
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=True),
            mock.patch.object(desktop_keeper.sys, "stdin", fake_stdin),
            mock.patch.object(desktop_keeper, "confirm", side_effect=reject_delete),
            mock.patch.object(desktop_keeper, "stop_agent") as stop_agent,
            mock.patch.object(desktop_keeper, "save_store") as save_store,
            redirect_stdout(stdout),
        ):
            result = desktop_keeper.command_delete(
                self.delete_args(current=True, yes=False)
            )

        self.assertEqual(result, 0)
        self.assertIn("Saved layout:", stdout.getvalue())
        self.assertIn("Fingerprint: known", stdout.getvalue())
        self.assertIn("Cancelled.", stdout.getvalue())
        self.assertNotIn("Automatic saving is now off", stdout.getvalue())
        stop_agent.assert_not_called()
        save_store.assert_not_called()

    def test_fingerprint_delete_removes_only_selected_profile(self) -> None:
        store = {
            "version": 1,
            "profiles": {
                "first": {
                    "label": "First",
                    "display_fingerprint": "first",
                    "saved_at": "2026-07-27T10:00:00+00:00",
                    "icons": SAVED_ICONS,
                },
                "second": {
                    "label": "Second",
                    "display_fingerprint": "second",
                    "saved_at": "2026-07-28T10:00:00+00:00",
                    "icons": MOVED_ICONS,
                },
            },
            "deleted_fingerprints": [],
        }
        original = {
            "version": store["version"],
            "profiles": dict(store["profiles"]),
            "deleted_fingerprints": [],
        }
        with (
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=False),
            mock.patch.object(desktop_keeper, "save_store") as save_store,
            redirect_stdout(io.StringIO()) as stdout,
        ):
            result = desktop_keeper.command_delete(
                self.delete_args(fingerprint="first")
            )

        self.assertEqual(result, 0)
        self.assertIn(
            "Deleted saved layout: First (first)\n"
            "Automatic saving is now off for this display setup.",
            stdout.getvalue(),
        )
        self.assertIn("Save current layout", stdout.getvalue())
        self.assertIn("./Desktop-Keeper.py save", stdout.getvalue())
        save_store.assert_called_once_with(
            {
                "version": 1,
                "profiles": {"second": store["profiles"]["second"]},
                "deleted_fingerprints": ["first"],
            }
        )
        self.assertEqual(store, original)

    def test_current_selector_deletes_current_profile(self) -> None:
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Main", []),
            ) as current_display_profile,
            mock.patch.object(
                desktop_keeper, "load_store", return_value=profile_store()
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=False),
            mock.patch.object(desktop_keeper, "save_store") as save_store,
            redirect_stdout(io.StringIO()),
        ):
            result = desktop_keeper.command_delete(self.delete_args(current=True))

        self.assertEqual(result, 0)
        current_display_profile.assert_called_once_with()
        save_store.assert_called_once_with(
            {
                "version": 1,
                "profiles": {},
                "deleted_fingerprints": ["known"],
            }
        )

    def test_running_agent_is_restarted_after_current_profile_write(self) -> None:
        self.install_current_runtime()
        calls = mock.Mock()
        stdout = io.StringIO()
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Main", []),
            ),
            mock.patch.object(
                desktop_keeper, "load_store", return_value=profile_store()
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=True),
            mock.patch.object(
                desktop_keeper, "launch_agent_status", return_value=(True, "running")
            ),
            mock.patch.object(desktop_keeper, "stop_agent") as stop_agent,
            mock.patch.object(desktop_keeper, "save_store") as save_store,
            mock.patch.object(desktop_keeper, "bootstrap_agent") as bootstrap_agent,
            redirect_stdout(stdout),
        ):
            calls.attach_mock(stop_agent, "stop")
            calls.attach_mock(save_store, "save")
            calls.attach_mock(bootstrap_agent, "bootstrap")
            result = desktop_keeper.command_delete(self.delete_args(current=True))

        self.assertEqual(result, 0)
        self.assertEqual(
            calls.mock_calls,
            [
                mock.call.stop(),
                mock.call.save(
                    {
                        "version": 1,
                        "profiles": {},
                        "deleted_fingerprints": ["known"],
                    }
                ),
                mock.call.bootstrap(delete_plist_on_failure=False),
            ],
        )
        self.assertIn("Background helper: running.", stdout.getvalue())
        self.assertIn("No action is required now.", stdout.getvalue())

    def test_non_current_profile_does_not_stop_running_agent(self) -> None:
        self.install_current_runtime()
        initial_store = {
            "version": 1,
            "profiles": {
                "current": {"display_fingerprint": "current", "icons": SAVED_ICONS},
                "old": {"display_fingerprint": "old", "icons": MOVED_ICONS},
            },
            "deleted_fingerprints": [],
        }
        latest_store = {
            "version": 1,
            "profiles": {
                "current": {"display_fingerprint": "current", "icons": MOVED_ICONS},
                "old": {"display_fingerprint": "old", "icons": MOVED_ICONS},
            },
            "deleted_fingerprints": [],
        }
        with (
            mock.patch.object(
                desktop_keeper,
                "load_store",
                side_effect=[initial_store, latest_store],
            ) as load_store,
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=True),
            mock.patch.object(
                desktop_keeper, "launch_agent_status", return_value=(True, "running")
            ),
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("current", "Main", []),
            ),
            mock.patch.object(desktop_keeper, "stop_agent") as stop_agent,
            mock.patch.object(desktop_keeper, "save_store") as save_store,
            mock.patch.object(desktop_keeper, "bootstrap_agent") as bootstrap_agent,
            redirect_stdout(io.StringIO()),
        ):
            result = desktop_keeper.command_delete(self.delete_args(fingerprint="old"))

        self.assertEqual(result, 0)
        self.assertEqual(load_store.call_count, 2)
        stop_agent.assert_not_called()
        save_store.assert_called_once_with(
            {
                "version": 1,
                "profiles": {
                    "current": latest_store["profiles"]["current"],
                },
                "deleted_fingerprints": ["old"],
            }
        )
        bootstrap_agent.assert_not_called()

    def test_failed_current_profile_write_restarts_previously_running_agent(
        self,
    ) -> None:
        self.install_current_runtime()
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Main", []),
            ),
            mock.patch.object(
                desktop_keeper, "load_store", return_value=profile_store()
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=True),
            mock.patch.object(desktop_keeper, "stop_agent") as stop_agent,
            mock.patch.object(
                desktop_keeper,
                "save_store",
                side_effect=[
                    desktop_keeper.KeeperError("write failed"),
                    None,
                ],
            ) as save_store,
            mock.patch.object(desktop_keeper, "bootstrap_agent") as bootstrap_agent,
            redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(desktop_keeper.KeeperError, "write failed"):
                desktop_keeper.command_delete(self.delete_args(current=True))

        self.assertEqual(
            stop_agent.call_args_list,
            [mock.call(), mock.call(ignore_errors=True)],
        )
        self.assertEqual(save_store.call_count, 2)
        bootstrap_agent.assert_called_once_with(delete_plist_on_failure=False)

    def test_unexpected_write_error_restarts_previously_running_agent(self) -> None:
        self.install_current_runtime()
        with (
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Main", []),
            ),
            mock.patch.object(
                desktop_keeper, "load_store", return_value=profile_store()
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=True),
            mock.patch.object(desktop_keeper, "stop_agent") as stop_agent,
            mock.patch.object(
                desktop_keeper,
                "save_store",
                side_effect=[OSError("filesystem unavailable"), None],
            ) as save_store,
            mock.patch.object(desktop_keeper, "bootstrap_agent") as bootstrap_agent,
            redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(
                desktop_keeper.KeeperError, "filesystem unavailable"
            ):
                desktop_keeper.command_delete(self.delete_args(current=True))

        self.assertEqual(
            stop_agent.call_args_list,
            [mock.call(), mock.call(ignore_errors=True)],
        )
        self.assertEqual(save_store.call_count, 2)
        bootstrap_agent.assert_called_once_with(delete_plist_on_failure=False)

    def test_restart_health_failure_restores_store_runtime_and_helper(self) -> None:
        self.install_current_runtime()
        old_runtime = b"old runtime"
        self.runtime_path.parent.mkdir(parents=True, exist_ok=True)
        self.runtime_path.write_bytes(old_runtime)
        store = profile_store()
        with (
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=True),
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Main", []),
            ),
            mock.patch.object(desktop_keeper, "stop_agent") as stop_agent,
            mock.patch.object(desktop_keeper, "save_store") as save_store,
            mock.patch.object(
                desktop_keeper,
                "bootstrap_agent",
                side_effect=[
                    desktop_keeper.KeeperError("health check failed"),
                    None,
                ],
            ) as bootstrap_agent,
            redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(
                desktop_keeper.KeeperError,
                "no layout was deleted",
            ):
                desktop_keeper.command_delete(self.delete_args(current=True))

        self.assertEqual(
            stop_agent.call_args_list,
            [mock.call(), mock.call(ignore_errors=True)],
        )
        self.assertEqual(bootstrap_agent.call_count, 2)
        self.assertEqual(save_store.call_count, 2)
        self.assertEqual(save_store.call_args_list[1], mock.call(store))
        self.assertEqual(self.runtime_path.read_bytes(), old_runtime)

    def test_incomplete_store_rollback_never_reports_success(self) -> None:
        self.install_current_runtime()
        stdout = io.StringIO()
        with (
            mock.patch.object(
                desktop_keeper, "load_store", return_value=profile_store()
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=True),
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Main", []),
            ),
            mock.patch.object(desktop_keeper, "stop_agent"),
            mock.patch.object(
                desktop_keeper,
                "save_store",
                side_effect=[
                    None,
                    desktop_keeper.KeeperError("rollback store failed"),
                ],
            ),
            mock.patch.object(
                desktop_keeper,
                "bootstrap_agent",
                side_effect=[
                    desktop_keeper.KeeperError("health check failed"),
                    None,
                ],
            ),
            redirect_stdout(stdout),
        ):
            with self.assertRaisesRegex(
                desktop_keeper.KeeperError,
                "Rollback was incomplete: Store restore failed",
            ):
                desktop_keeper.command_delete(self.delete_args(current=True))

        self.assertNotIn("Deleted saved layout:", stdout.getvalue())

    def test_save_profile_serialises_store_update(self) -> None:
        store = {"version": 1, "profiles": {}}
        with (
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(desktop_keeper, "save_store") as save_store,
        ):
            desktop_keeper.save_profile(
                "known",
                "Main",
                [],
                SAVED_ICONS,
                "Desk",
            )

        self.store_write_lock.assert_called_once_with()
        saved_store = save_store.call_args.args[0]
        self.assertIn("known", saved_store["profiles"])

    def test_deleting_last_profile_saves_valid_empty_version_one_store(self) -> None:
        with (
            mock.patch.object(
                desktop_keeper, "load_store", return_value=profile_store()
            ),
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=False),
            mock.patch.object(desktop_keeper, "save_store") as save_store,
            redirect_stdout(io.StringIO()),
        ):
            result = desktop_keeper.command_delete(
                self.delete_args(fingerprint="known")
            )

        self.assertEqual(result, 0)
        saved_store = save_store.call_args.args[0]
        self.assertEqual(
            saved_store,
            {
                "version": 1,
                "profiles": {},
                "deleted_fingerprints": ["known"],
            },
        )
        self.assertEqual(desktop_keeper.validate_store(saved_store), saved_store)

    def test_menu_lists_profiles_and_routes_selected_fingerprint(self) -> None:
        store = {
            "version": 1,
            "profiles": {
                "z-fingerprint": {"label": "Zulu", "icons": SAVED_ICONS},
                "a-fingerprint": {"label": "Alpha", "icons": MOVED_ICONS},
            },
        }
        stdout = io.StringIO()
        with (
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(desktop_keeper, "prompt_choice", return_value="2"),
            mock.patch.object(
                desktop_keeper, "command_delete", return_value=0
            ) as command_delete,
            redirect_stdout(stdout),
        ):
            result = desktop_keeper.menu_delete()

        self.assertEqual(result, 0)
        self.assertIn("1. Alpha", stdout.getvalue())
        self.assertIn("Fingerprint: a-fingerprint", stdout.getvalue())
        self.assertIn("2. Zulu", stdout.getvalue())
        self.assertIn("Fingerprint: z-fingerprint", stdout.getvalue())
        args = command_delete.call_args.args[0]
        self.assertEqual(args.fingerprint, "z-fingerprint")
        self.assertFalse(args.current)
        self.assertFalse(args.yes)

    def test_main_menu_routes_delete_choice(self) -> None:
        with (
            mock.patch.object(
                desktop_keeper, "prompt_choice", side_effect=["3", "3", "0", "0"]
            ),
            mock.patch.object(
                desktop_keeper, "menu_delete", return_value=0
            ) as menu_delete,
            redirect_stdout(io.StringIO()),
        ):
            result = desktop_keeper.command_menu()

        self.assertEqual(result, 0)
        menu_delete.assert_called_once_with()


class FingerprintTransitionTests(IsolatedTestCase):
    def test_legacy_profiles_and_deleted_markers_normalize_without_losing_data(
        self,
    ) -> None:
        fp = "a" * 16 + "-" + "b" * 16
        deleted = "c" * 16 + "-" + "d" * 16
        data = {
            "version": 1,
            "profiles": {
                "v1-" + fp: {"display_fingerprint": "v1-" + fp, "icons": SAVED_ICONS}
            },
            "deleted_fingerprints": ["v1-" + deleted],
        }
        clean = desktop_keeper.validate_store(data)
        self.assertEqual(list(clean["profiles"]), [fp])
        self.assertEqual(clean["profiles"][fp]["display_fingerprint"], fp)
        self.assertEqual(clean["profiles"][fp]["icons"], SAVED_ICONS)
        self.assertEqual(clean["deleted_fingerprints"], [deleted])
        self.assertEqual(
            data["profiles"]["v1-" + fp]["display_fingerprint"], "v1-" + fp
        )

    def test_legacy_store_round_trip_and_marker_conflict(self) -> None:
        fp = "a" * 16 + "-" + "b" * 16
        old = "v1-" + fp
        data = {
            "version": 1,
            "profiles": {old: {"display_fingerprint": old, "icons": SAVED_ICONS}},
            "deleted_fingerprints": [],
        }
        with tempfile.TemporaryDirectory() as directory:
            app_dir = Path(directory) / "app"
            app_dir.mkdir()
            store_path = app_dir / "layouts.json"
            store_path.write_text(json.dumps(data))
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "STORE_PATH", store_path),
            ):
                loaded = desktop_keeper.load_store()
                self.assertIn(old, json.loads(store_path.read_text())["profiles"])
                desktop_keeper.save_store(loaded)
                persisted = json.loads(store_path.read_text())
                self.assertEqual(list(persisted["profiles"]), [fp])
                self.assertEqual(persisted["profiles"][fp]["icons"], SAVED_ICONS)
        data["deleted_fingerprints"] = [fp]
        with self.assertRaises(desktop_keeper.KeeperError):
            desktop_keeper.validate_store(data)

    def test_conflicting_old_and_new_keys_fail_closed(self) -> None:
        fp = "a" * 16 + "-" + "b" * 16
        data = {
            "version": 1,
            "profiles": {fp: {}, "v1-" + fp: {}},
            "deleted_fingerprints": [],
        }
        with self.assertRaises(desktop_keeper.KeeperError):
            desktop_keeper.validate_store(data)

    def test_fingerprint_has_no_version_prefix(self) -> None:
        fp = desktop_keeper.desktop_profile_fingerprint(
            "a" * 16, {"icon_size": 64, "grid_spacing": 54}
        )
        self.assertRegex(fp, r"^[0-9a-f]{16}-[0-9a-f]{16}$")

    def test_current_restore_shows_matching_layout_and_rechecks_display(self) -> None:
        profile = {"label": "Desk", "icons": SAVED_ICONS, "saved_at": "today"}
        display = desktop_keeper.DisplaySnapshot(
            [{"name": "Monitor", "pixels": "3440 x 1440", "main": "yes"}],
            "base",
            {"icon_size": 64, "grid_spacing": 54},
        )
        output = io.StringIO()
        with (
            mock.patch.object(
                desktop_keeper, "load_store", return_value={"profiles": {"fp": profile}}
            ),
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("fp", "Monitor", display),
            ),
            mock.patch.object(
                desktop_keeper,
                "require_display_profile",
                side_effect=desktop_keeper.DisplayChangedError("changed"),
            ),
            mock.patch.object(desktop_keeper, "prompt_choice", side_effect=["1", "2"]),
            mock.patch.object(desktop_keeper, "confirm", return_value=True),
            mock.patch.object(desktop_keeper, "restore_desktop_layout") as restore,
            redirect_stdout(output),
        ):
            with self.assertRaises(desktop_keeper.DisplayChangedError):
                desktop_keeper.menu_restore()
        self.assertIn(
            "Displays: Monitor (3440 x 1440, main display)", output.getvalue()
        )
        self.assertIn("icon 64, grid 54", output.getvalue())
        self.assertIn(
            "Matching saved layout: Desk (2 items, saved today)", output.getvalue()
        )
        restore.assert_not_called()

    def test_current_restore_without_match_does_not_move_icons(self) -> None:
        display = desktop_keeper.DisplaySnapshot(
            [], "base", {"icon_size": 64, "grid_spacing": 54}
        )
        with (
            mock.patch.object(
                desktop_keeper, "load_store", return_value={"profiles": {}}
            ),
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("fp", "Monitor", display),
            ),
            mock.patch.object(desktop_keeper, "prompt_choice", return_value="1"),
            mock.patch.object(desktop_keeper, "command_restore") as restore,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(desktop_keeper.menu_restore(), 2)
        restore.assert_not_called()

    def test_enter_declines_confirmation(self) -> None:
        with mock.patch("builtins.input", return_value=""):
            self.assertFalse(desktop_keeper.confirm("Continue?"))


class SetupNotificationTests(IsolatedTestCase):
    def setUp(self):
        # Setup transaction tests isolate optional native preparation.
        patcher = mock.patch.object(
            desktop_keeper,
            "prepare_notification_authorization",
            return_value={"ok": True},
        )
        self.prepare_notifications = patcher.start()
        self.addCleanup(patcher.stop)

    def test_unsafe_agent_rollback_leaves_setup_state_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            app_dir = Path(temporary_directory) / "app"
            app_dir.mkdir()
            store = app_dir / "layouts.json"
            settings = app_dir / "settings.json"
            store.write_text(
                '{"version": 1, "profiles": {}, "deleted_fingerprints": []}'
            )
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "STORE_PATH", store),
                mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings),
                mock.patch.object(
                    desktop_keeper,
                    "save_current_profile_locked",
                    return_value=("fp", "Main", 1),
                ),
                mock.patch.object(
                    desktop_keeper,
                    "install_and_start_agent_locked",
                    side_effect=desktop_keeper.UnsafeRollbackError("still loaded"),
                ),
                mock.patch.object(desktop_keeper, "restore_private_file") as restore,
                self.assertRaisesRegex(
                    desktop_keeper.UnsafeRollbackError, "still loaded"
                ),
            ):
                desktop_keeper.command_setup(desktop_keeper.setup_args(None))
            restore.assert_not_called()
            self.assertTrue(app_dir.exists())

    def test_setup_preserves_existing_profile_and_deletion_marker(self) -> None:
        for store in (
            {"profiles": {"fingerprint": {"icons": []}}, "deleted_fingerprints": []},
            {"profiles": {}, "deleted_fingerprints": ["fingerprint"]},
        ):
            with (
                self.subTest(store=store),
                mock.patch.object(
                    desktop_keeper,
                    "current_display_profile",
                    return_value=("fingerprint", "Main", []),
                ),
                mock.patch.object(desktop_keeper, "load_store", return_value=store),
                mock.patch.object(desktop_keeper, "fetch_desktop_layout") as fetch,
                mock.patch.object(desktop_keeper, "save_profile_locked") as save,
                self.assertRaisesRegex(desktop_keeper.KeeperError, "already exists"),
            ):
                desktop_keeper.save_current_profile_locked(preserve_existing=True)
            fetch.assert_not_called()
            save.assert_not_called()

    def test_interactive_setup_persists_selected_notification_level(self) -> None:
        with tempfile.TemporaryDirectory(
            prefix="desktop-keeper-setup-notifications-"
        ) as temporary_directory:
            app_dir = Path(temporary_directory) / "app"
            settings_path = app_dir / "settings.json"
            store_path = app_dir / "layouts.json"
            args = desktop_keeper.setup_args("Desk")
            args.notification_level = "important"
            stdout = io.StringIO()
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings_path),
                mock.patch.object(desktop_keeper, "STORE_PATH", store_path),
                mock.patch.object(
                    desktop_keeper,
                    "save_current_profile_locked",
                    return_value=("fingerprint", "Main", 2),
                ),
                mock.patch.object(desktop_keeper, "install_and_start_agent_locked"),
                mock.patch.object(
                    desktop_keeper, "send_macos_notification"
                ) as send_macos_notification,
                redirect_stdout(stdout),
            ):
                result = desktop_keeper.command_setup(args)

            self.assertEqual(result, 0)
            self.assertEqual(
                json.loads(settings_path.read_text(encoding="utf-8")),
                {"version": 1, "notifications": "important"},
            )
            self.assertIn("Notifications: important", stdout.getvalue())
            send_macos_notification.assert_not_called()

    def test_direct_setup_preserves_existing_notification_level(self) -> None:
        with tempfile.TemporaryDirectory(
            prefix="desktop-keeper-direct-setup-"
        ) as temporary_directory:
            app_dir = Path(temporary_directory) / "app"
            app_dir.mkdir()
            settings_path = app_dir / "settings.json"
            store_path = app_dir / "layouts.json"
            settings_path.write_text(
                '{"version": 1, "notifications": "errors"}\n',
                encoding="utf-8",
            )
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings_path),
                mock.patch.object(desktop_keeper, "STORE_PATH", store_path),
                mock.patch.object(
                    desktop_keeper,
                    "save_current_profile_locked",
                    return_value=("fingerprint", "Main", 2),
                ),
                mock.patch.object(desktop_keeper, "install_and_start_agent_locked"),
                mock.patch.object(
                    desktop_keeper, "save_notification_level_locked"
                ) as save_notification_level,
                redirect_stdout(io.StringIO()),
            ):
                result = desktop_keeper.command_setup(desktop_keeper.setup_args("Desk"))

            self.assertEqual(result, 0)
            save_notification_level.assert_not_called()
            self.assertEqual(
                json.loads(settings_path.read_text(encoding="utf-8"))["notifications"],
                "errors",
            )

    def test_setup_failure_restores_notification_and_layout_state(self) -> None:
        with tempfile.TemporaryDirectory(
            prefix="desktop-keeper-setup-rollback-"
        ) as temporary_directory:
            app_dir = Path(temporary_directory) / "app"
            app_dir.mkdir()
            settings_path = app_dir / "settings.json"
            store_path = app_dir / "layouts.json"
            settings_path.write_text(
                '{"version": 1, "notifications": "errors"}\n',
                encoding="utf-8",
            )
            original_store = (
                '{"version": 1, "profiles": {}, "deleted_fingerprints": []}\n'
            )
            store_path.write_text(original_store, encoding="utf-8")
            args = desktop_keeper.setup_args("Desk")
            args.notification_level = "all"

            def change_layout_state(
                _: str | None, **_kwargs: object
            ) -> tuple[str, str, int]:
                store_path.write_text("changed layout state\n", encoding="utf-8")
                return "fingerprint", "Main", 2

            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings_path),
                mock.patch.object(desktop_keeper, "STORE_PATH", store_path),
                mock.patch.object(
                    desktop_keeper,
                    "save_current_profile_locked",
                    side_effect=change_layout_state,
                ),
                mock.patch.object(
                    desktop_keeper,
                    "install_and_start_agent_locked",
                    side_effect=OSError("helper failed"),
                ),
                self.assertRaisesRegex(desktop_keeper.KeeperError, "helper failed"),
            ):
                desktop_keeper.command_setup(args)

            self.assertEqual(
                json.loads(settings_path.read_text(encoding="utf-8"))["notifications"],
                "errors",
            )
            self.assertEqual(store_path.read_text(encoding="utf-8"), original_store)

    def test_setup_failure_removes_state_created_by_new_setup(self) -> None:
        with tempfile.TemporaryDirectory(
            prefix="desktop-keeper-new-setup-rollback-"
        ) as temporary_directory:
            app_dir = Path(temporary_directory) / "app"
            settings_path = app_dir / "settings.json"
            store_path = app_dir / "layouts.json"
            args = desktop_keeper.setup_args("Desk")
            args.notification_level = "all"
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings_path),
                mock.patch.object(desktop_keeper, "STORE_PATH", store_path),
                mock.patch.object(
                    desktop_keeper,
                    "save_current_profile_locked",
                    side_effect=desktop_keeper.KeeperError("layout failed"),
                ),
                self.assertRaisesRegex(desktop_keeper.KeeperError, "layout failed"),
            ):
                desktop_keeper.command_setup(args)

            self.assertFalse(app_dir.exists())

    def test_invalid_setup_notification_level_fails_before_snapshot(self) -> None:
        args = desktop_keeper.setup_args("Desk")
        args.notification_level = "loud"
        with (
            mock.patch.object(desktop_keeper, "store_write_lock") as state_lock,
            self.assertRaisesRegex(
                desktop_keeper.KeeperError, "Invalid notification level"
            ),
        ):
            desktop_keeper.command_setup(args)

        state_lock.assert_not_called()

    def test_setup_uses_one_state_lock_for_every_mutation(self) -> None:
        lock_active = False

        @contextmanager
        def state_lock(*, create_app_dir=True):
            nonlocal lock_active
            self.assertFalse(create_app_dir)
            self.assertFalse(lock_active)
            lock_active = True
            try:
                yield True
            finally:
                lock_active = False

        def assert_locked(*_: object) -> None:
            self.assertTrue(lock_active)

        args = desktop_keeper.setup_args("Desk")
        args.notification_level = "all"
        with (
            mock.patch.object(
                desktop_keeper, "store_write_lock", side_effect=state_lock
            ) as store_write_lock,
            mock.patch.object(
                desktop_keeper,
                "read_private_file_if_exists",
                side_effect=lambda *_: None,
            ),
            mock.patch.object(
                desktop_keeper, "ensure_private_app_dir", side_effect=assert_locked
            ),
            mock.patch.object(
                desktop_keeper,
                "save_notification_level_locked",
                side_effect=assert_locked,
            ),
            mock.patch.object(
                desktop_keeper,
                "save_current_profile_locked",
                side_effect=lambda *_, **_kwargs: (
                    assert_locked(),
                    ("fingerprint", "Main", 2),
                )[1],
            ),
            mock.patch.object(
                desktop_keeper,
                "install_and_start_agent_locked",
                side_effect=assert_locked,
            ),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(desktop_keeper.command_setup(args), 0)

        store_write_lock.assert_called_once_with(create_app_dir=False)


class InteractiveMenuTests(IsolatedTestCase):
    def test_restore_preview_does_not_move_items(self) -> None:
        output = io.StringIO()
        store = {"profiles": {"fp": {"label": "Office", "icons": SAVED_ICONS}}}
        with (
            mock.patch.object(desktop_keeper, "load_store", return_value=store),
            mock.patch.object(desktop_keeper, "restore_desktop_layout") as restore,
            redirect_stdout(output),
        ):
            result = desktop_keeper.command_restore(
                argparse.Namespace(fingerprint="fp", dry_run=True)
            )
        self.assertEqual(result, 0)
        self.assertIn(
            "Preview does not check whether individual items can be moved.",
            output.getvalue(),
        )
        restore.assert_not_called()

    def test_profile_details_are_shared_across_list_and_menus(self) -> None:
        profile = {
            "label": "Office",
            "label_is_custom": True,
            "display_details": [
                {"name": "Monitor", "pixels": "1920 x 1080", "main": "yes"}
            ],
            "icons": SAVED_ICONS,
            "saved_at": "2026-01-01",
        }
        store = {"profiles": {"fp": profile}}
        for operation in (
            lambda: desktop_keeper.command_list(argparse.Namespace()),
            desktop_keeper.menu_delete,
            desktop_keeper.menu_rename,
            desktop_keeper.menu_restore,
        ):
            output = io.StringIO()
            with (
                self.subTest(operation=operation),
                mock.patch.object(desktop_keeper, "load_store", return_value=store),
                mock.patch.object(desktop_keeper, "prompt_choice", return_value="0"),
                mock.patch.object(
                    desktop_keeper,
                    "current_display_profile",
                    return_value=(
                        "fp",
                        "Monitor",
                        desktop_keeper.DisplaySnapshot(
                            [], "base", {"icon_size": 64, "grid_spacing": 54}
                        ),
                    ),
                ),
                redirect_stdout(output),
            ):
                self.assertEqual(operation(), 0)
                self.assertIn(
                    "Office — Monitor (1920 x 1080, main display) (2 items, saved 2026-01-01)",
                    output.getvalue(),
                )

    def test_restore_menu_routes_selection_and_preserves_confirmation(self) -> None:
        store = {"profiles": {"fp": {"label": "Office", "icons": SAVED_ICONS}}}
        for choices, expected_fp, dry_run, confirmation in [
            (["1", "1"], "fp", True, False),
            (["2", "1"], "fp", True, False),
            (["2", "2"], "fp", False, True),
        ]:
            with (
                self.subTest(choices=choices),
                mock.patch.object(desktop_keeper, "load_store", return_value=store),
                mock.patch.object(
                    desktop_keeper,
                    "current_display_profile",
                    return_value=(
                        "fp",
                        "Monitor",
                        desktop_keeper.DisplaySnapshot(
                            [], "base", {"icon_size": 64, "grid_spacing": 54}
                        ),
                    ),
                ),
                mock.patch.object(desktop_keeper, "require_display_profile"),
                mock.patch.object(desktop_keeper, "prompt_choice", side_effect=choices),
                mock.patch.object(
                    desktop_keeper, "confirm", return_value=True
                ) as confirm,
                mock.patch.object(
                    desktop_keeper, "command_restore", return_value=0
                ) as restore,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(desktop_keeper.menu_restore(), 0)
                self.assertEqual(restore.call_args.args[0].fingerprint, expected_fp)
                self.assertEqual(restore.call_args.args[0].dry_run, dry_run)
                self.assertEqual(confirm.called, confirmation)

    def test_menu_rejects_profile_changed_during_confirmation(self):
        display = desktop_keeper.DisplaySnapshot(
            [], "base", {"icon_size": 64, "grid_spacing": 54}
        )
        with (
            mock.patch.object(
                desktop_keeper,
                "load_store",
                side_effect=[profile_store(), profile_store(icons=MOVED_ICONS)],
            ),
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=("known", "Desk", display),
            ),
            mock.patch.object(desktop_keeper, "prompt_choice", side_effect=["1", "2"]),
            mock.patch.object(desktop_keeper, "confirm", return_value=True),
            mock.patch.object(desktop_keeper, "restore_desktop_layout") as move,
            redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(desktop_keeper.KeeperError, "changed"),
        ):
            desktop_keeper.menu_restore()
        move.assert_not_called()

    def test_restore_menu_cancel_does_not_restore(self) -> None:
        with (
            mock.patch.object(
                desktop_keeper,
                "load_store",
                return_value={"profiles": {"fp": {"icons": []}}},
            ),
            mock.patch.object(
                desktop_keeper,
                "current_display_profile",
                return_value=(
                    "fp",
                    "Monitor",
                    desktop_keeper.DisplaySnapshot(
                        [], "base", {"icon_size": 64, "grid_spacing": 54}
                    ),
                ),
            ),
            mock.patch.object(desktop_keeper, "prompt_choice", side_effect=["1", "2"]),
            mock.patch.object(desktop_keeper, "confirm", return_value=False),
            mock.patch.object(desktop_keeper, "command_restore") as restore,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(desktop_keeper.menu_restore(), 0)
            restore.assert_not_called()

    def test_notification_choice_maps_every_supported_level(self) -> None:
        for choice, expected_level in {
            "1": "off",
            "2": "errors",
            "3": "important",
            "4": "all",
        }.items():
            with (
                self.subTest(choice=choice),
                mock.patch.object(
                    desktop_keeper,
                    "load_notification_level",
                    return_value="off",
                ),
                mock.patch.object(desktop_keeper, "prompt_choice", return_value=choice),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    desktop_keeper.choose_notification_level("Back"), expected_level
                )

    def test_every_cli_command_has_a_visible_menu_route(self) -> None:
        parser = desktop_keeper.build_parser()
        subparsers = next(
            action
            for action in parser._actions
            if isinstance(action, argparse._SubParsersAction)
        )
        menu_routes = {
            "setup": "2. Setup",
            "status": "1. Status",
            "doctor": "5. Doctor",
            "log": "4. Logs",
            "notifications": "9. Notifications",
            "list": "3. Layouts",
            "save": "3. Layouts",
            "delete": "3. Layouts",
            "restore": "3. Layouts",
            "watch": "7. Foreground watch",
            "start": "6. Background helper",
            "stop": "6. Background helper",
            "restart": "6. Background helper",
            "uninstall": "8. Uninstall",
        }
        self.assertEqual(set(subparsers.choices), set(menu_routes))

        stdout = io.StringIO()
        with (
            mock.patch.object(desktop_keeper, "prompt_choice", return_value="0"),
            redirect_stdout(stdout),
        ):
            self.assertEqual(desktop_keeper.command_menu(), 0)

        self.assertEqual(
            stdout.getvalue().splitlines()[1],
            f"{desktop_keeper.APP_NAME} v{desktop_keeper.APP_VERSION}",
        )
        for label in set(menu_routes.values()):
            with self.subTest(label=label):
                self.assertIn(label, stdout.getvalue())

    def test_notifications_menu_shows_current_level_and_sets_selection(self) -> None:
        stdout = io.StringIO()
        with (
            mock.patch.object(
                desktop_keeper,
                "load_notification_level",
                return_value="important",
            ),
            mock.patch.object(desktop_keeper, "prompt_choice", return_value="4"),
            mock.patch.object(
                desktop_keeper,
                "command_notifications",
                return_value=0,
            ) as command_notifications,
            redirect_stdout(stdout),
        ):
            result = desktop_keeper.menu_notifications()

        self.assertEqual(result, 0)
        self.assertIn("Current level: important", stdout.getvalue())
        self.assertIn("1. Off — do not use notifications", stdout.getvalue())
        self.assertIn(
            "2. Errors — watcher problems that need attention", stdout.getvalue()
        )
        self.assertIn(
            "3. Important — errors and verified layout restores", stdout.getvalue()
        )
        self.assertIn(
            "4. All — errors, verified restores, saves, and layout checks",
            stdout.getvalue(),
        )
        self.assertEqual(command_notifications.call_args.args[0].level, "all")

    def test_setup_menu_shows_current_level_and_confirms_selection(self) -> None:
        stdout = io.StringIO()
        with (
            mock.patch.object(
                desktop_keeper, "prompt_optional_label", return_value="Desk"
            ),
            mock.patch.object(
                desktop_keeper,
                "load_notification_level",
                return_value="errors",
            ),
            mock.patch.object(desktop_keeper, "prompt_choice", return_value="3"),
            mock.patch.object(desktop_keeper, "confirm", return_value=True) as confirm,
            mock.patch.object(
                desktop_keeper, "command_setup", return_value=0
            ) as command_setup,
            redirect_stdout(stdout),
        ):
            result = desktop_keeper.menu_setup()

        self.assertEqual(result, 0)
        self.assertIn("Current level: errors", stdout.getvalue())
        self.assertIn(
            "Choose whether Desktop Keeper should use watcher notifications:",
            stdout.getvalue(),
        )
        confirm.assert_called_once_with(
            "This will save the current layout and start the background helper. "
            "Notification level: important. Continue?"
        )
        setup_args = command_setup.call_args.args[0]
        self.assertEqual(setup_args.label, "Desk")
        self.assertEqual(setup_args.notification_level, "important")

    def test_setup_menu_invalid_choice_then_cancel_makes_no_change(self) -> None:
        with tempfile.TemporaryDirectory(
            prefix="desktop-keeper-setup-menu-cancel-"
        ) as temporary_directory:
            app_dir = Path(temporary_directory) / "app"
            app_dir.mkdir()
            settings_path = app_dir / "settings.json"
            original_settings = b'{"version": 1, "notifications": "all"}\n'
            settings_path.write_bytes(original_settings)
            stdout = io.StringIO()
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings_path),
                mock.patch("builtins.input", side_effect=["Desk", "invalid", "0"]),
                mock.patch.object(desktop_keeper, "command_setup") as command_setup,
                mock.patch.object(
                    desktop_keeper, "save_notification_level"
                ) as save_notification_level,
                redirect_stdout(stdout),
            ):
                result = desktop_keeper.menu_setup()

            self.assertEqual(result, 0)
            self.assertIn("Please choose one of: 0, 1, 2, 3, 4", stdout.getvalue())
            self.assertIn("Cancelled.", stdout.getvalue())
            command_setup.assert_not_called()
            save_notification_level.assert_not_called()
            self.assertEqual(settings_path.read_bytes(), original_settings)

    def test_setup_menu_final_confirmation_can_cancel_without_writing(self) -> None:
        with tempfile.TemporaryDirectory(
            prefix="desktop-keeper-setup-confirm-cancel-"
        ) as temporary_directory:
            app_dir = Path(temporary_directory) / "app"
            app_dir.mkdir()
            settings_path = app_dir / "settings.json"
            original_settings = b'{"version": 1, "notifications": "off"}\n'
            settings_path.write_bytes(original_settings)
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "SETTINGS_PATH", settings_path),
                mock.patch.object(
                    desktop_keeper, "prompt_optional_label", return_value=None
                ),
                mock.patch.object(desktop_keeper, "prompt_choice", return_value="2"),
                mock.patch.object(desktop_keeper, "confirm", return_value=False),
                mock.patch.object(desktop_keeper, "command_setup") as command_setup,
                mock.patch.object(
                    desktop_keeper, "save_notification_level"
                ) as save_notification_level,
                redirect_stdout(io.StringIO()),
            ):
                result = desktop_keeper.menu_setup()

            self.assertEqual(result, 0)
            command_setup.assert_not_called()
            save_notification_level.assert_not_called()
            self.assertEqual(settings_path.read_bytes(), original_settings)

    def test_main_menu_routes_notifications_without_renumbering_existing_items(
        self,
    ) -> None:
        stdout = io.StringIO()
        with (
            mock.patch.object(
                desktop_keeper,
                "prompt_choice",
                side_effect=["9", "0"],
            ),
            mock.patch.object(
                desktop_keeper,
                "menu_notifications",
                return_value=0,
            ) as menu_notifications,
            redirect_stdout(stdout),
        ):
            result = desktop_keeper.command_menu()

        self.assertEqual(result, 0)
        self.assertIn("7. Foreground watch", stdout.getvalue())
        self.assertIn("8. Uninstall", stdout.getvalue())
        self.assertIn("9. Notifications", stdout.getvalue())
        menu_notifications.assert_called_once_with()


class DeleteStorePersistenceTests(IsolatedTestCase):
    def test_real_store_round_trip_preserves_other_profile_and_empty_store(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(
            prefix="desktop-keeper-delete-"
        ) as temporary_directory:
            app_dir = Path(temporary_directory) / "app"
            store_path = app_dir / "layouts.json"
            runtime_path = app_dir / "Desktop-Keeper.py"
            plist_path = Path(temporary_directory) / "Desktop-Keeper.plist"
            initial_store = {
                "version": 1,
                "profiles": {
                    "first": {
                        "label": "First",
                        "display_fingerprint": "first",
                        "icons": SAVED_ICONS,
                    },
                    "second": {
                        "label": "Second",
                        "display_fingerprint": "second",
                        "icons": MOVED_ICONS,
                    },
                },
                "deleted_fingerprints": [],
            }
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "STORE_PATH", store_path),
                mock.patch.object(
                    desktop_keeper, "INSTALLED_SCRIPT_PATH", runtime_path
                ),
                mock.patch.object(desktop_keeper, "LAUNCH_AGENT_PATH", plist_path),
                mock.patch.object(desktop_keeper, "agent_loaded", return_value=False),
                redirect_stdout(io.StringIO()),
            ):
                desktop_keeper.save_store(initial_store)
                first_result = desktop_keeper.command_delete(
                    argparse.Namespace(
                        fingerprint="first",
                        current=False,
                        yes=True,
                    )
                )
                remaining_store = desktop_keeper.load_store()
                second_result = desktop_keeper.command_delete(
                    argparse.Namespace(
                        fingerprint="second",
                        current=False,
                        yes=True,
                    )
                )
                empty_store = desktop_keeper.load_store()
                store_mode = stat.S_IMODE(store_path.stat().st_mode)
                directory_mode = stat.S_IMODE(app_dir.stat().st_mode)

        self.assertEqual(first_result, 0)
        self.assertEqual(second_result, 0)
        self.assertEqual(set(remaining_store["profiles"]), {"second"})
        self.assertEqual(remaining_store["deleted_fingerprints"], ["first"])
        self.assertEqual(
            remaining_store["profiles"]["second"]["icons"],
            [
                {"name": "One", "x": 120.0, "y": 100.0},
                {"name": "Two", "x": 200.0, "y": 200.0},
            ],
        )
        self.assertEqual(
            empty_store,
            {
                "version": 1,
                "profiles": {},
                "deleted_fingerprints": ["first", "second"],
            },
        )
        self.assertEqual(store_mode, 0o600)
        self.assertEqual(directory_mode, 0o700)


class AgentTimingPreservationTests(IsolatedTestCase):
    def test_real_plist_is_inherited_by_commands_and_menu(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            plist = Path(directory) / "agent.plist"
            plist.write_bytes(
                plistlib.dumps(
                    {
                        "ProgramArguments": [
                            "python3",
                            "watch",
                            "--interval",
                            "11",
                            "--restore-delay",
                            "13",
                            "--save-delay",
                            "17",
                        ]
                    }
                )
            )
            with mock.patch.object(desktop_keeper, "LAUNCH_AGENT_PATH", plist):
                for command in ("setup", "start", "restart"):
                    args = desktop_keeper.build_parser().parse_args(
                        [command, "--save-delay", "4"]
                    )
                    resolved = desktop_keeper.resolve_agent_timings(args)
                    self.assertEqual(
                        (
                            resolved.interval,
                            resolved.restore_delay,
                            resolved.save_delay,
                        ),
                        (11.0, 13.0, 4.0),
                    )
                for choice in ("1", "3"):
                    with (
                        mock.patch.object(
                            desktop_keeper, "prompt_choice", return_value=choice
                        ),
                        mock.patch.object(desktop_keeper, "confirm", return_value=True),
                        mock.patch.object(
                            desktop_keeper, "install_and_start_agent"
                        ) as install,
                        redirect_stdout(io.StringIO()),
                    ):
                        desktop_keeper.menu_background_agent()
                        resolved = desktop_keeper.resolve_agent_timings(
                            install.call_args.args[0]
                        )
                        self.assertEqual(
                            (
                                resolved.interval,
                                resolved.restore_delay,
                                resolved.save_delay,
                            ),
                            (11.0, 13.0, 17.0),
                        )
                with (
                    mock.patch.object(
                        desktop_keeper, "prompt_optional_label", return_value=None
                    ),
                    mock.patch.object(
                        desktop_keeper, "choose_notification_level", return_value="off"
                    ),
                    mock.patch.object(desktop_keeper, "confirm", return_value=True),
                    mock.patch.object(
                        desktop_keeper, "command_setup", return_value=0
                    ) as setup,
                ):
                    desktop_keeper.menu_setup()
                    resolved = desktop_keeper.resolve_agent_timings(
                        setup.call_args.args[0]
                    )
                    self.assertEqual(
                        (
                            resolved.interval,
                            resolved.restore_delay,
                            resolved.save_delay,
                        ),
                        (11.0, 13.0, 17.0),
                    )

    def test_setup_passes_resolved_timings_to_install(self) -> None:
        args = desktop_keeper.build_parser().parse_args(["setup", "--interval", "9"])
        with (
            mock.patch.object(
                desktop_keeper, "store_write_lock", return_value=nullcontext(True)
            ),
            mock.patch.object(
                desktop_keeper,
                "configured_launch_agent_timings",
                return_value=(11.0, 13.0, 17.0),
            ),
            mock.patch.object(
                desktop_keeper, "read_private_file_if_exists", return_value=None
            ),
            mock.patch.object(
                desktop_keeper,
                "save_current_profile_locked",
                return_value=("id", "display", 2),
            ),
            mock.patch.object(
                desktop_keeper, "install_and_start_agent_locked"
            ) as install,
            redirect_stdout(io.StringIO()),
        ):
            desktop_keeper.command_setup(args)
        resolved = install.call_args.args[0]
        self.assertEqual(
            (resolved.interval, resolved.restore_delay, resolved.save_delay),
            (9.0, 13.0, 17.0),
        )

    def test_start_and_restart_preserve_omitted_values_and_apply_each_override(
        self,
    ) -> None:
        parser = desktop_keeper.build_parser()
        for command in ("start", "restart"):
            for options, expected in (
                ([], (11.0, 13.0, 17.0)),
                (["--interval", "4"], (4.0, 13.0, 17.0)),
                (["--restore-delay", "0"], (11.0, 0.0, 17.0)),
                (["--save-delay", "6"], (11.0, 13.0, 6.0)),
            ):
                with (
                    self.subTest(command=command, options=options),
                    mock.patch.object(
                        desktop_keeper, "store_write_lock", return_value=nullcontext()
                    ),
                    mock.patch.object(
                        desktop_keeper,
                        "configured_launch_agent_timings",
                        return_value=(11.0, 13.0, 17.0),
                    ),
                    mock.patch.object(
                        desktop_keeper, "read_private_file_if_exists", return_value=None
                    ),
                    mock.patch.object(
                        desktop_keeper, "agent_loaded", return_value=False
                    ),
                    mock.patch.object(desktop_keeper, "write_launch_agent") as write,
                    mock.patch.object(desktop_keeper, "bootstrap_agent"),
                    redirect_stdout(io.StringIO()),
                ):
                    args = parser.parse_args([command, *options])
                    args.func(args)
                    write.assert_called_once_with(*expected)

    def test_first_install_and_foreground_defaults(self) -> None:
        parser = desktop_keeper.build_parser()
        with mock.patch.object(
            desktop_keeper, "configured_launch_agent_timings", return_value=None
        ):
            args = desktop_keeper.resolve_agent_timings(
                parser.parse_args(["setup", "--save-delay", "3"])
            )
        self.assertEqual(
            (args.interval, args.restore_delay, args.save_delay), (5.0, 2.0, 3.0)
        )
        watch = parser.parse_args(["watch"])
        self.assertEqual(
            (watch.interval, watch.restore_delay, watch.save_delay), (5.0, 2.0, 8.0)
        )

    def test_setup_inherits_timings_changed_during_authorisation(self):
        args = desktop_keeper.setup_args(None)
        args.notification_level = "important"
        with (
            mock.patch.object(desktop_keeper, "load_store"),
            mock.patch.object(
                desktop_keeper,
                "configured_launch_agent_timings",
                side_effect=[(5, 2, 8), (11, 3, 13)],
            ),
            mock.patch.object(desktop_keeper, "prepare_notification_authorization"),
            mock.patch.object(
                desktop_keeper, "command_setup_locked", return_value=0
            ) as setup,
        ):
            self.assertEqual(desktop_keeper.command_setup(args), 0)
        latest = setup.call_args.args[0]
        self.assertEqual(
            (latest.interval, latest.restore_delay, latest.save_delay), (11, 3, 13)
        )

    def test_menu_actions_leave_timing_unspecified(self) -> None:
        args = desktop_keeper.timing_args()
        setup = desktop_keeper.setup_args("Desk")
        for item in (args, setup):
            self.assertEqual(
                (item.interval, item.restore_delay, item.save_delay), (None, None, None)
            )

    def test_truncated_xml_reaches_each_plist_diagnostic(self):
        plist = desktop_keeper.LAUNCH_AGENT_PATH
        plist.parent.mkdir(parents=True)
        plist.write_bytes(b'<?xml version="1.0"?><plist><dict>')
        self.assertIn("unavailable", desktop_keeper.private_runtime_state())
        with self.assertRaisesRegex(
            desktop_keeper.KeeperError, "configured LaunchAgent timing"
        ):
            desktop_keeper.configured_launch_agent_timings()
        with (
            mock.patch.object(desktop_keeper, "agent_loaded", return_value=False),
            mock.patch.object(
                desktop_keeper, "load_store", return_value=profile_store()
            ),
            mock.patch.object(desktop_keeper, "save_store") as save,
            self.assertRaisesRegex(desktop_keeper.KeeperError, "Cannot inspect"),
        ):
            desktop_keeper.delete_saved_profile("known")
        save.assert_not_called()

    def test_unreadable_settings_abort_before_setup_changes_and_full_override_works(
        self,
    ) -> None:
        parser = desktop_keeper.build_parser()
        with tempfile.TemporaryDirectory() as directory:
            plist = Path(directory) / "agent.plist"
            plist.write_bytes(b"not a plist")
            with (
                mock.patch.object(desktop_keeper, "LAUNCH_AGENT_PATH", plist),
                mock.patch.object(
                    desktop_keeper, "store_write_lock", return_value=nullcontext(True)
                ),
                mock.patch.object(
                    desktop_keeper, "save_current_profile_locked"
                ) as save,
            ):
                for command in ("start", "restart", "setup"):
                    with (
                        self.subTest(command=command),
                        self.assertRaises(desktop_keeper.KeeperError),
                    ):
                        parser.parse_args([command, "--interval", "9"]).func(
                            parser.parse_args([command, "--interval", "9"])
                        )
                save.assert_not_called()
                args = parser.parse_args(
                    [
                        "start",
                        "--interval",
                        "9",
                        "--restore-delay",
                        "0",
                        "--save-delay",
                        "7",
                    ]
                )
                resolved = desktop_keeper.resolve_agent_timings(args)
                self.assertEqual(
                    (resolved.interval, resolved.restore_delay, resolved.save_delay),
                    (9.0, 0.0, 7.0),
                )


class NativeNotificationTransportTests(IsolatedTestCase):
    @contextmanager
    def transport(self, responder=None):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app = root / "Notification Fixture.app"
            app.mkdir()
            app_dir = root / "app"
            seen = []

            def owned_helper():
                if not app.is_dir():
                    raise desktop_keeper.KeeperError(
                        "Native notification helper is missing"
                    )
                return {}

            def run(argv, **kwargs):
                self.assertEqual(
                    argv[:5], [desktop_keeper.OPEN, "-n", "-g", "-a", str(app)]
                )
                self.assertEqual(argv[5:7], ["--args", "--request"])
                self.assertEqual(len(argv), 8)
                path = Path(argv[7])
                request = json.loads(path.read_bytes())
                seen.append(request)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
                self.assertEqual(path.stem, request["id"])
                reply = {
                    "version": 1,
                    "id": request["id"],
                    "ok": True,
                    "scheduled": "desktop-keeper-" + request["id"],
                }
                if responder is not None:
                    reply = responder(request, path)
                if reply is not None:
                    raw = (
                        reply
                        if isinstance(reply, bytes)
                        else json.dumps(reply).encode()
                    )
                    reply_path = path.with_name(path.stem + ".reply.json")
                    reply_path.write_bytes(raw)
                    reply_path.chmod(0o600)
                return subprocess.CompletedProcess(argv, 0, "", "")

            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(
                    desktop_keeper,
                    "require_owned_notification_helper",
                    side_effect=owned_helper,
                ),
                mock.patch.object(desktop_keeper, "NOTIFICATION_APP_PATH", app),
                mock.patch.object(
                    desktop_keeper, "run_command", side_effect=run
                ) as command,
            ):
                yield app_dir, app, seen, command

    def test_json_preserves_option_control_unicode_and_quoted_text_without_executable_text(
        self,
    ):
        body = '-e --help "quoted" \\ 東京\n' + "".join(chr(i) for i in range(32))
        with self.transport() as (app_dir, _, seen, command):
            unrelated = app_dir / "notifications/requests/unrelated.json"
            unrelated.parent.mkdir(parents=True)
            unrelated.write_text("preserve")
            self.assertIsNone(desktop_keeper.send_macos_notification(body))
            self.assertEqual(seen[0]["body"], body)
            self.assertEqual(seen[0]["action"], "send")
            self.assertNotIn(body, command.call_args.args[0])
            self.assertEqual(list(unrelated.parent.iterdir()), [unrelated])
            # The sole process launch targets only the dedicated helper, never Python/watch.
            command.assert_called_once()

    def test_success_reply_requires_evidence_for_the_requested_action(self):
        def reply(request, _):
            return {"version": 1, "id": request["id"], "ok": True}

        for action in ("send", "authorize", "status", "clear"):
            with self.subTest(action=action), self.transport(reply):
                with self.assertRaisesRegex(
                    desktop_keeper.KeeperError, "did not confirm"
                ):
                    desktop_keeper.notification_helper_request(action)

    def test_missing_app_does_not_launch(self):
        with self.transport() as (_, app, _, command):
            app.rmdir()
            with self.assertRaisesRegex(desktop_keeper.KeeperError, "missing"):
                desktop_keeper.notification_helper_request("send", body="message")
            command.assert_not_called()

    def test_denial_and_malformed_or_mismatched_replies_are_meaningful_and_cleaned(
        self,
    ):
        cases = [
            (
                lambda request, path: {
                    "version": 1,
                    "id": request["id"],
                    "ok": False,
                    "error": "Notifications are denied",
                },
                "denied",
            ),
            (lambda request, path: b"{broken", "Malformed"),
            (lambda request, path: b"[" * 2000 + b"]" * 2000, "(?i)malformed"),
            (
                lambda request, path: {"version": 1, "id": "wrong", "ok": True},
                "Mismatched",
            ),
            (
                lambda request, path: {
                    "version": True,
                    "id": request["id"],
                    "ok": True,
                },
                "malformed",
            ),
            (
                lambda request, path: (
                    b"x" * (desktop_keeper.NOTIFICATION_MAX_BYTES + 1)
                ),
                "Unsafe",
            ),
        ]
        for responder, message in cases:
            with (
                self.subTest(message=message),
                self.transport(responder) as (app_dir, _, _, _),
            ):
                with self.assertRaisesRegex(desktop_keeper.KeeperError, message):
                    desktop_keeper.notification_helper_request("send", body="message")
                self.assertEqual(
                    list((app_dir / "notifications/requests").iterdir()), []
                )

    def test_timeout_and_launch_failure_do_not_report_scheduling_success(self):
        with self.transport(lambda request, path: None) as (app_dir, _, _, _):
            with mock.patch.object(desktop_keeper, "NOTIFICATION_TIMEOUT", 0.001):
                with self.assertRaisesRegex(desktop_keeper.KeeperError, "timed out"):
                    desktop_keeper.notification_helper_request("status")
            self.assertEqual(list((app_dir / "notifications/requests").iterdir()), [])
        with self.transport() as (_, _, _, _):
            with mock.patch.object(
                desktop_keeper,
                "run_command",
                return_value=subprocess.CompletedProcess([], 1, "", ""),
            ):
                with self.assertRaisesRegex(
                    desktop_keeper.KeeperError, "Could not launch"
                ):
                    desktop_keeper.notification_helper_request("send")

    def test_symlink_request_directory_is_rejected_without_launch(self):
        with self.transport() as (app_dir, app, _, command):
            app_dir.mkdir()
            (app_dir / "notifications").symlink_to(app, target_is_directory=True)
            with self.assertRaisesRegex(desktop_keeper.KeeperError, "symbolic"):
                desktop_keeper.notification_helper_request("send", body="message")
            command.assert_not_called()

    def test_symlink_reply_is_rejected_and_target_untouched(self):
        def reply_link(request, path):
            target = path.parent.parent / "untouched"
            target.write_bytes(b"private fixture")
            path.with_name(path.stem + ".reply.json").symlink_to(target)

        with self.transport(reply_link) as (app_dir, _, _, _):
            with self.assertRaises(desktop_keeper.KeeperError):
                desktop_keeper.notification_helper_request("send")
            self.assertEqual(
                (app_dir / "notifications/untouched").read_bytes(), b"private fixture"
            )

    def test_fifo_reply_is_rejected_without_blocking(self):
        def reply_fifo(request, path):
            os.mkfifo(path.with_name(path.stem + ".reply.json"), 0o600)

        with self.transport(reply_fifo) as (_, _, _, _):
            with self.assertRaisesRegex(desktop_keeper.KeeperError, "Unsafe"):
                desktop_keeper.notification_helper_request("send")

    def test_oversize_text_is_rejected_before_launch(self):
        with self.transport() as (_, _, _, command):
            with self.assertRaisesRegex(desktop_keeper.KeeperError, "size"):
                desktop_keeper.notification_helper_request("send", body="x" * 4097)
            command.assert_not_called()

    def test_explicit_enable_authorizes_disable_and_show_do_not(self):
        with tempfile.TemporaryDirectory() as temporary:
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", Path(temporary)),
                mock.patch.object(
                    desktop_keeper, "SETTINGS_PATH", Path(temporary) / "settings.json"
                ),
                mock.patch.object(
                    desktop_keeper,
                    "prepare_notification_authorization",
                    return_value={"ok": True},
                ) as helper,
                redirect_stdout(io.StringIO()),
            ):
                parser = desktop_keeper.build_parser()
                for argv in (
                    ["notifications"],
                    ["notifications", "off"],
                    ["notifications", "--event", "startup", "--mode", "off"],
                ):
                    self.assertEqual(
                        desktop_keeper.command_notifications(parser.parse_args(argv)), 0
                    )
                helper.assert_not_called()
                self.assertEqual(
                    desktop_keeper.command_notifications(
                        parser.parse_args(
                            ["notifications", "--event", "startup", "--mode", "on"]
                        )
                    ),
                    0,
                )
                helper.assert_called_once_with()
                self.assertTrue(
                    desktop_keeper.notification_event_enabled(
                        desktop_keeper.load_settings(), "startup"
                    )
                )
                self.assertFalse(
                    desktop_keeper.notification_event_enabled(
                        desktop_keeper.load_settings(), "restored"
                    )
                )

    def test_denied_authorization_keeps_event_settings_and_explains_os_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", Path(temporary)),
                mock.patch.object(
                    desktop_keeper, "SETTINGS_PATH", Path(temporary) / "settings.json"
                ),
                mock.patch.object(
                    desktop_keeper,
                    "prepare_notification_authorization",
                    side_effect=desktop_keeper.KeeperError("Notifications are denied"),
                ),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()) as stderr,
            ):
                args = desktop_keeper.build_parser().parse_args(
                    ["notifications", "errors"]
                )
                self.assertEqual(desktop_keeper.command_notifications(args), 1)
                self.assertEqual(desktop_keeper.load_notification_level(), "errors")
                self.assertIn(
                    "Event settings saved. macOS permission unavailable",
                    stderr.getvalue(),
                )

    def test_default_off_does_not_call_helper_and_live_update_needs_no_watcher_restart(
        self,
    ):
        settings = {"notifications": "off"}
        manager = desktop_keeper.NotificationManager(synchronous=True)
        with (
            mock.patch.object(
                desktop_keeper, "load_settings", side_effect=lambda: settings
            ),
            mock.patch.object(
                desktop_keeper, "notification_helper_request", return_value={"ok": True}
            ) as helper,
        ):
            manager.notify_event("startup", "checking")
            helper.assert_not_called()
            settings["notification_events"] = {"startup": True}
            manager.notify_event("startup", "checking")
            helper.assert_called_once_with(
                "send", title=desktop_keeper.APP_NAME, body="checking"
            )

    def test_retired_indicator_cli_and_menu_route_are_removed(self):
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            desktop_keeper.build_parser().parse_args(["indicator", "startup", "on"])
        self.assertFalse(hasattr(desktop_keeper, "StatusIndicator"))
        self.assertFalse(hasattr(desktop_keeper, "menu_indicator"))
        with (
            mock.patch.object(desktop_keeper, "prompt_choice", return_value="0"),
            redirect_stdout(io.StringIO()) as output,
        ):
            desktop_keeper.command_menu()
        self.assertNotIn("Status indicator", output.getvalue())


class NativeNotificationInstallationTests(IsolatedTestCase):
    @contextmanager
    def installation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            app_dir = root / "Library/Application Support/Desktop-Keeper"
            app = root / "Applications/Desktop-Keeper.app"

            def command(argv, **kwargs):
                if argv[:3] == ["/usr/bin/codesign", "--verify", "--strict"]:
                    return subprocess.CompletedProcess(argv, 0, "", "")
                raise AssertionError(f"Unexpected native process in unit test: {argv}")

            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(
                    desktop_keeper, "STORE_PATH", app_dir / "layouts.json"
                ),
                mock.patch.object(
                    desktop_keeper, "SETTINGS_PATH", app_dir / "settings.json"
                ),
                mock.patch.object(desktop_keeper, "NOTIFICATION_APP_PATH", app),
                mock.patch.object(
                    desktop_keeper, "run_command", side_effect=command
                ) as run,
            ):
                yield root, app_dir, app, run

    def bundle(self, path, marker=b"executable-one"):
        executable = path / "Contents/MacOS/Notify"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(marker)
        executable.chmod(0o755)
        (path / "Contents/Info.plist").write_bytes(
            plistlib.dumps(desktop_keeper.notification_bundle_info())
        )
        return path

    def build(self, directory, source):
        return self.bundle(directory / "Desktop-Keeper.app")

    def write_owned_receipt(self, app, digest=None):
        if digest is None:
            _, digest = desktop_keeper.notification_source_and_digest()
        hashes = desktop_keeper.verify_notification_bundle(app)
        receipt = {
            "version": 1,
            "owner": "desktop-keeper-native-notifications",
            "owner_uid": os.getuid(),
            "app_path": str(app),
            "bundle_id": desktop_keeper.NOTIFICATION_BUNDLE_ID,
            "app_root": str(desktop_keeper.APP_DIR.resolve()),
            "request_root": str(desktop_keeper.notification_request_directory()),
            "source_digest": digest,
            **hashes,
        }
        desktop_keeper.write_notification_receipt(receipt)
        return receipt

    def test_helper_rejects_shared_writable_parent_or_bundle_entry(self):
        with self.installation() as (_, _, app, run):
            self.bundle(app)
            self.write_owned_receipt(app)
            for path in (app.parent, app / "Contents/MacOS/Notify"):
                with self.subTest(path=path):
                    mode = path.stat().st_mode
                    path.chmod(mode | stat.S_IWGRP)
                    run.reset_mock()
                    try:
                        with self.assertRaises(desktop_keeper.KeeperError):
                            desktop_keeper.notification_helper_request("status")
                        run.assert_not_called()
                    finally:
                        path.chmod(mode)

    def test_notification_install_waits_for_the_uninstall_state_lock(self):
        with self.installation() as (_, app_dir, app, run):
            with desktop_keeper.store_write_lock(create_app_dir=False):
                with mock.patch.object(desktop_keeper, "STORE_LOCK_TIMEOUT", 0):
                    with self.assertRaisesRegex(desktop_keeper.KeeperError, "busy"):
                        desktop_keeper.ensure_notification_helper()
            self.assertFalse(app_dir.exists())
            self.assertFalse(app.exists())
            run.assert_not_called()

    def test_first_install_is_standalone_and_same_digest_reuses_without_toolchain(self):
        with self.installation() as (_root, app_dir, app, run):
            with (
                mock.patch.object(
                    desktop_keeper, "build_notification_bundle", side_effect=self.build
                ) as build,
                mock.patch.object(
                    desktop_keeper,
                    "notification_helper_request",
                    return_value={"ok": True, "authorization": 0},
                ) as health,
            ):
                desktop_keeper.ensure_notification_helper()
                receipt = desktop_keeper.read_notification_receipt()
                self.assertTrue(app.is_dir())
                self.assertEqual(receipt["app_root"], str(app_dir.resolve()))
                self.assertEqual(
                    receipt["app_path"], str(_root / "Applications/Desktop-Keeper.app")
                )
                self.assertEqual(
                    stat.S_IMODE(
                        desktop_keeper.notification_receipt_path().stat().st_mode
                    ),
                    0o600,
                )
                health.assert_called_once_with("status")
                desktop_keeper.ensure_notification_helper()
                build.assert_called_once()
                health.assert_called_once()
                source = build.call_args.args[1]
                encoded_root = desktop_keeper.base64.b64encode(
                    os.fsencode(app_dir.resolve())
                ).decode("ascii")
                self.assertIn(encoded_root, source)
                self.assertNotIn("__APP_ROOT_BASE64__", source)
                self.assertNotIn("__REQUEST_ROOT_BASE64__", source)
                self.assertNotIn("notification-helper/", Path(SCRIPT_PATH).read_text())
                self.assertFalse((SCRIPT_PATH.parent / "notification-helper").exists())
                self.assertTrue(
                    all(
                        call.args[0][0] == "/usr/bin/codesign"
                        for call in run.call_args_list
                    )
                )
                self.assertEqual(
                    list(app.parent.glob(".desktop-keeper-notifications-*")), []
                )

    def test_update_retains_verified_old_app_until_health_then_removes_backup(self):
        with self.installation() as (_, _, app, _):
            self.bundle(app, b"old executable")
            old = self.write_owned_receipt(app, "1" * 64)

            def health(action):
                self.assertEqual(action, "status")
                backups = list(
                    app.parent.glob(
                        ".desktop-keeper-notifications-*/previous.app/Contents/MacOS/Notify"
                    )
                )
                self.assertEqual(
                    [path.read_bytes() for path in backups], [b"old executable"]
                )
                return {"ok": True}

            with (
                mock.patch.object(
                    desktop_keeper, "build_notification_bundle", side_effect=self.build
                ),
                mock.patch.object(
                    desktop_keeper, "notification_helper_request", side_effect=health
                ),
            ):
                desktop_keeper.ensure_notification_helper()
            self.assertEqual(
                (app / "Contents/MacOS/Notify").read_bytes(), b"executable-one"
            )
            self.assertNotEqual(
                desktop_keeper.read_notification_receipt()["source_digest"],
                old["source_digest"],
            )
            self.assertEqual(
                list(app.parent.glob(".desktop-keeper-notifications-*")), []
            )

    def test_health_failure_restores_previous_app_and_exact_receipt_bytes(self):
        with self.installation() as (_, _, app, _):
            self.bundle(app, b"old executable")
            self.write_owned_receipt(app, "1" * 64)
            receipt_bytes = desktop_keeper.notification_receipt_path().read_bytes()
            with (
                mock.patch.object(
                    desktop_keeper, "build_notification_bundle", side_effect=self.build
                ),
                mock.patch.object(
                    desktop_keeper,
                    "notification_helper_request",
                    side_effect=desktop_keeper.KeeperError("health failed"),
                ),
                self.assertRaisesRegex(desktop_keeper.KeeperError, "health failed"),
            ):
                desktop_keeper.ensure_notification_helper()
            self.assertEqual(
                (app / "Contents/MacOS/Notify").read_bytes(), b"old executable"
            )
            self.assertEqual(
                desktop_keeper.notification_receipt_path().read_bytes(), receipt_bytes
            )
            self.assertEqual(
                list(app.parent.glob(".desktop-keeper-notifications-*")), []
            )

    def test_partial_old_copy_cleanup_never_rolls_back_the_healthy_committed_app(self):
        for failure in (OSError("partial cleanup"), KeyboardInterrupt()):
            with (
                self.subTest(failure=type(failure).__name__),
                self.installation() as (_, _, app, _),
            ):
                self.bundle(app, b"old executable")
                self.write_owned_receipt(app, "1" * 64)
                actual_rmtree = desktop_keeper.shutil.rmtree

                def partial_cleanup(
                    path, *args, failure=failure, actual_rmtree=actual_rmtree, **kwargs
                ):
                    if Path(path).name == "previous.app":
                        (Path(path) / "Contents/MacOS/Notify").unlink()
                        raise failure
                    return actual_rmtree(path, *args, **kwargs)

                with (
                    mock.patch.object(
                        desktop_keeper,
                        "build_notification_bundle",
                        side_effect=self.build,
                    ),
                    mock.patch.object(
                        desktop_keeper,
                        "notification_helper_request",
                        return_value={"ok": True},
                    ),
                    mock.patch.object(
                        desktop_keeper.shutil, "rmtree", side_effect=partial_cleanup
                    ),
                    self.assertRaisesRegex(
                        desktop_keeper.KeeperError,
                        "healthy new app and receipt were kept",
                    ),
                ):
                    desktop_keeper.ensure_notification_helper()
                self.assertEqual(
                    (app / "Contents/MacOS/Notify").read_bytes(), b"executable-one"
                )
                receipt = desktop_keeper.require_owned_notification_helper()
                self.assertNotEqual(receipt["source_digest"], "1" * 64)
                self.assertEqual(
                    len(list(app.parent.glob(".desktop-keeper-notifications-*"))), 1
                )

    def test_receipt_precedes_publication_and_survives_retry(self):
        with self.installation() as (_, _, app, _):
            rename = Path.rename

            def publish(source, target):
                if target == app:
                    receipt = desktop_keeper.read_notification_receipt()
                    self.assertIsNotNone(receipt)
                    desktop_keeper.verify_notification_bundle(source, receipt)
                return rename(source, target)

            with (
                mock.patch.object(Path, "rename", publish),
                mock.patch.object(
                    desktop_keeper, "build_notification_bundle", side_effect=self.build
                ),
                mock.patch.object(
                    desktop_keeper,
                    "notification_helper_request",
                    return_value={"ok": True},
                ),
            ):
                desktop_keeper.ensure_notification_helper()
                desktop_keeper.shutil.rmtree(app)
                desktop_keeper.ensure_notification_helper()
                desktop_keeper.require_owned_notification_helper()

    def test_first_install_health_failure_leaves_no_app_or_receipt(self):
        with self.installation() as (_, _, app, _):
            with (
                mock.patch.object(
                    desktop_keeper, "build_notification_bundle", side_effect=self.build
                ),
                mock.patch.object(
                    desktop_keeper,
                    "notification_helper_request",
                    side_effect=desktop_keeper.KeeperError("health failed"),
                ),
                self.assertRaisesRegex(desktop_keeper.KeeperError, "health failed"),
            ):
                desktop_keeper.ensure_notification_helper()
            self.assertFalse(app.exists())
            self.assertFalse(desktop_keeper.notification_receipt_path().exists())

    def test_staging_failure_preserves_previous_app_and_receipt(self):
        with self.installation() as (_, _, app, _):
            self.bundle(app, b"old executable")
            self.write_owned_receipt(app, "1" * 64)
            receipt_bytes = desktop_keeper.notification_receipt_path().read_bytes()
            with (
                mock.patch.object(
                    desktop_keeper, "build_notification_bundle", side_effect=self.build
                ),
                mock.patch.object(
                    desktop_keeper.shutil,
                    "copytree",
                    side_effect=OSError("copy failed"),
                ),
                self.assertRaisesRegex(
                    desktop_keeper.KeeperError, "previous app and receipt were restored"
                ),
            ):
                desktop_keeper.ensure_notification_helper()
            self.assertEqual(
                (app / "Contents/MacOS/Notify").read_bytes(), b"old executable"
            )
            self.assertEqual(
                desktop_keeper.notification_receipt_path().read_bytes(), receipt_bytes
            )

    def test_unrelated_same_name_app_is_never_adopted_overwritten_cleared_or_removed(
        self,
    ):
        with self.installation() as (_, _, app, run):
            self.bundle(app, b"unrelated app")
            with mock.patch.object(
                desktop_keeper, "build_notification_bundle"
            ) as build:
                with self.assertRaisesRegex(desktop_keeper.KeeperError, "unrelated"):
                    desktop_keeper.ensure_notification_helper()
                build.assert_not_called()
            with mock.patch.object(
                desktop_keeper, "notification_helper_request"
            ) as clear:
                with self.assertRaisesRegex(desktop_keeper.KeeperError, "Unrelated"):
                    desktop_keeper.remove_notification_helper()
                clear.assert_not_called()
            self.assertEqual(
                (app / "Contents/MacOS/Notify").read_bytes(), b"unrelated app"
            )
            run.assert_not_called()

    def test_signature_and_receipt_hash_failures_block_update_and_removal(self):
        for mismatch in ("signature", "hash", "owner"):
            with self.subTest(mismatch=mismatch), self.installation() as (_, _, app, _):
                self.bundle(app)
                receipt = self.write_owned_receipt(app)
                if mismatch == "hash":
                    (app / "Contents/MacOS/Notify").write_bytes(b"changed")
                elif mismatch == "owner":
                    receipt["owner_uid"] += 1
                    desktop_keeper.write_notification_receipt(receipt)
                with (
                    mock.patch.object(
                        desktop_keeper, "build_notification_bundle"
                    ) as build,
                    mock.patch.object(
                        desktop_keeper, "notification_helper_request"
                    ) as helper,
                    mock.patch.object(
                        desktop_keeper,
                        "run_command",
                        return_value=subprocess.CompletedProcess(
                            [], 1 if mismatch == "signature" else 0, "", ""
                        ),
                    ),
                ):
                    with self.assertRaises(desktop_keeper.KeeperError):
                        desktop_keeper.ensure_notification_helper()
                    with self.assertRaises(desktop_keeper.KeeperError):
                        desktop_keeper.remove_notification_helper()
                    build.assert_not_called()
                    helper.assert_not_called()
                self.assertTrue(app.exists())
                self.assertTrue(desktop_keeper.notification_receipt_path().exists())

    def test_linked_bundle_file_is_rejected_even_with_matching_receipt(self):
        with self.installation() as (root, _, app, _):
            self.bundle(app)
            self.write_owned_receipt(app)
            os.link(app / "Contents/MacOS/Notify", root / "linked executable")
            with self.assertRaisesRegex(desktop_keeper.KeeperError, "linked"):
                desktop_keeper.ensure_notification_helper()
            self.assertTrue(app.exists())

    def test_missing_toolchain_is_actionable_and_never_invokes_download_or_swift(self):
        with self.installation() as (root, _, _, _):
            build_directory = root / "build"
            build_directory.mkdir()
            with mock.patch.object(
                desktop_keeper,
                "run_command",
                return_value=subprocess.CompletedProcess([], 1, "", "missing"),
            ) as run:
                with self.assertRaisesRegex(
                    desktop_keeper.KeeperError, "installed Apple Command Line Tools"
                ):
                    desktop_keeper.build_notification_bundle(build_directory, "source")
                run.assert_called_once_with(["/usr/bin/xcode-select", "-p"], timeout=10)

    def test_selected_but_incomplete_toolchain_never_invokes_the_system_shim(self):
        with self.installation() as (root, _, _, _):
            build_directory = root / "build"
            build_directory.mkdir()
            with mock.patch.object(
                desktop_keeper,
                "run_command",
                return_value=subprocess.CompletedProcess(
                    [], 0, str(root / "missing-developer"), ""
                ),
            ) as run:
                with self.assertRaisesRegex(
                    desktop_keeper.KeeperError, "installed Apple Command Line Tools"
                ):
                    desktop_keeper.build_notification_bundle(build_directory, "source")
                run.assert_called_once_with(["/usr/bin/xcode-select", "-p"], timeout=10)

    def test_selected_compiler_requires_and_receives_its_macos_sdk(self):
        for has_sdk in (False, True):
            with self.subTest(has_sdk=has_sdk), self.installation() as (root, _, _, _):
                developer = root / "developer"
                compiler = developer / "usr/bin/swiftc"
                compiler.parent.mkdir(parents=True)
                compiler.write_bytes(b"fixture compiler; never executed")
                compiler.chmod(0o700)
                sdk = developer / "SDKs/MacOSX.sdk"
                if has_sdk:
                    sdk.mkdir(parents=True)
                directory = root / "build"
                directory.mkdir()

                def command(argv, timeout=30, selected=developer, **kwargs):
                    if argv[0] in ("/usr/bin/env", "/usr/bin/codesign"):
                        self.assertEqual(kwargs["umask"], 0o077)
                    return subprocess.CompletedProcess(
                        argv,
                        0,
                        str(selected) if argv[0] == "/usr/bin/xcode-select" else "",
                        "",
                    )

                with (
                    mock.patch.object(
                        desktop_keeper, "run_command", side_effect=command
                    ) as run,
                    mock.patch.object(
                        desktop_keeper, "verify_notification_bundle", return_value={}
                    ),
                ):
                    if not has_sdk:
                        with self.assertRaisesRegex(
                            desktop_keeper.KeeperError,
                            "installed Apple Command Line Tools",
                        ):
                            desktop_keeper.build_notification_bundle(
                                directory, "source"
                            )
                        run.assert_called_once_with(
                            ["/usr/bin/xcode-select", "-p"], timeout=10
                        )
                    else:
                        desktop_keeper.build_notification_bundle(directory, "source")
                        compile_argv = next(
                            call.args[0]
                            for call in run.call_args_list
                            if call.args[0][0] == "/usr/bin/env"
                        )
                        self.assertIn(str(compiler), compile_argv)
                        self.assertEqual(
                            compile_argv[compile_argv.index("-sdk") + 1], str(sdk)
                        )
                        self.assertNotIn("/usr/bin/swiftc", compile_argv)

    def test_owned_uninstall_clears_only_dedicated_identity_then_removes_app_and_receipt(
        self,
    ):
        with self.installation() as (_, app_dir, app, _):
            self.bundle(app)
            self.write_owned_receipt(app)
            marker = app_dir / "layouts.json"
            marker.write_bytes(b"saved layouts")
            with mock.patch.object(
                desktop_keeper, "notification_helper_request", return_value={"ok": True}
            ) as helper:
                desktop_keeper.remove_notification_helper()
                helper.assert_called_once_with("clear")
            self.assertFalse(app.exists())
            self.assertFalse(desktop_keeper.notification_receipt_path().exists())
            self.assertEqual(marker.read_bytes(), b"saved layouts")

    def test_missing_helper_uninstall_does_not_create_state_or_applications(self):
        with self.installation() as (_, app_dir, app, _):
            desktop_keeper.remove_notification_helper()
            self.assertFalse(app_dir.exists())
            self.assertFalse(app.parent.exists())

    def test_parent_directory_modes_are_preserved(self):
        with self.installation() as (root, app_dir, app, _):
            app_dir.parent.mkdir(parents=True, mode=0o755)
            app_dir.parent.chmod(0o755)
            app.parent.mkdir(mode=0o755)
            app.parent.chmod(0o755)
            before = {
                path: stat.S_IMODE(path.stat().st_mode)
                for path in (root, app_dir.parent, app.parent)
            }
            with (
                mock.patch.object(
                    desktop_keeper, "build_notification_bundle", side_effect=self.build
                ),
                mock.patch.object(
                    desktop_keeper,
                    "notification_helper_request",
                    return_value={"ok": True},
                ),
            ):
                desktop_keeper.ensure_notification_helper()
            self.assertEqual(
                {path: stat.S_IMODE(path.stat().st_mode) for path in before}, before
            )


class NativeNotificationWorkflowTests(IsolatedTestCase):
    def test_setup_only_explicit_nonoff_choice_prepares_before_layout_transaction(self):
        for level in (None, "off", "important"):
            with self.subTest(level=level):
                args = desktop_keeper.setup_args(None)
                args.notification_level = level
                calls = []
                with (
                    mock.patch.object(desktop_keeper, "load_store"),
                    mock.patch.object(
                        desktop_keeper,
                        "resolve_agent_timings",
                        side_effect=lambda value: value,
                    ),
                    mock.patch.object(
                        desktop_keeper,
                        "store_write_lock",
                        return_value=nullcontext(True),
                    ),
                    mock.patch.object(
                        desktop_keeper,
                        "prepare_notification_authorization",
                        side_effect=lambda calls=calls: calls.append("prepare"),
                    ) as prepare,
                    mock.patch.object(
                        desktop_keeper,
                        "command_setup_locked",
                        side_effect=lambda *_, calls=calls: calls.append("layout") or 0,
                    ),
                ):
                    self.assertEqual(desktop_keeper.command_setup(args), 0)
                self.assertEqual(
                    calls, ["prepare", "layout"] if level == "important" else ["layout"]
                )
                self.assertEqual(prepare.call_count, int(level == "important"))

    def test_setup_permission_failure_preserves_previous_settings_and_skips_layout_work(
        self,
    ):
        args = desktop_keeper.setup_args(None)
        args.notification_level = "all"
        with (
            mock.patch.object(desktop_keeper, "load_store"),
            mock.patch.object(
                desktop_keeper, "resolve_agent_timings", side_effect=lambda value: value
            ),
            mock.patch.object(
                desktop_keeper,
                "prepare_notification_authorization",
                side_effect=desktop_keeper.KeeperError("denied"),
            ),
            mock.patch.object(desktop_keeper, "command_setup_locked") as transaction,
            mock.patch.object(desktop_keeper, "save_notification_level") as save,
            self.assertRaisesRegex(
                desktop_keeper.KeeperError,
                "Setup was not started.*Existing layout and event settings were not changed",
            ),
        ):
            desktop_keeper.command_setup(args)
        transaction.assert_not_called()
        save.assert_not_called()

    def test_os_actions_share_preparation_and_status_never_builds(self):
        parser = desktop_keeper.build_parser()
        for action in ("authorize", "status", "test"):
            with (
                self.subTest(action=action),
                mock.patch.object(
                    desktop_keeper,
                    "prepare_notification_authorization",
                    return_value={"ok": True},
                ) as prepare,
                mock.patch.object(
                    desktop_keeper,
                    "notification_helper_request",
                    return_value={"ok": True},
                ) as helper,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    desktop_keeper.command_notifications(
                        parser.parse_args(["notifications", "--os", action])
                    ),
                    0,
                )
                self.assertEqual(prepare.call_count, int(action != "status"))
                self.assertEqual(helper.call_count, int(action != "authorize"))
                if action == "status":
                    helper.assert_called_once_with("status")
                elif action == "test":
                    self.assertEqual(helper.call_args.args[0], "send")

    def test_notifications_menu_exposes_os_controls_in_existing_entry(self):
        for choice, action in (("6", "status"), ("7", "authorize"), ("8", "test")):
            with (
                self.subTest(action=action),
                mock.patch.object(
                    desktop_keeper, "load_notification_level", return_value="off"
                ),
                mock.patch.object(desktop_keeper, "prompt_choice", return_value=choice),
                mock.patch.object(
                    desktop_keeper, "command_notifications", return_value=0
                ) as command,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(desktop_keeper.menu_notifications(), 0)
                self.assertEqual(command.call_args.args[0].helper_action, action)

    def test_legacy_startup_and_display_preferences_migrate_without_rewriting_layouts(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "settings.json"
            path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "notifications": "errors",
                        "indicators": {"startup": True, "display-change": False},
                    }
                )
            )
            before = path.read_bytes()
            with mock.patch.object(desktop_keeper, "SETTINGS_PATH", path):
                settings = desktop_keeper.load_settings()
            self.assertTrue(
                desktop_keeper.notification_event_enabled(settings, "startup")
            )
            self.assertFalse(
                desktop_keeper.notification_event_enabled(settings, "display-change")
            )
            self.assertNotIn("indicators", settings)
            self.assertEqual(path.read_bytes(), before)

    def test_uninstall_ownership_failure_stops_watcher_but_retains_layouts_and_launchagent(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app_dir = root / "app"
            app_dir.mkdir()
            layout = app_dir / "layouts.json"
            layout.write_bytes(b"saved layouts")
            plist = root / "Desktop-Keeper.plist"
            plist.write_bytes(b"agent")
            with (
                mock.patch.object(desktop_keeper, "APP_DIR", app_dir),
                mock.patch.object(desktop_keeper, "LAUNCH_AGENT_PATH", plist),
                mock.patch.object(desktop_keeper, "stop_agent") as stop,
                mock.patch.object(
                    desktop_keeper,
                    "remove_notification_helper",
                    side_effect=desktop_keeper.KeeperError("unrelated app"),
                ),
                self.assertRaisesRegex(
                    desktop_keeper.KeeperError, "watcher was stopped.*retained"
                ),
            ):
                desktop_keeper.command_uninstall(argparse.Namespace())
            stop.assert_called_once()
            self.assertEqual(layout.read_bytes(), b"saved layouts")
            self.assertTrue(plist.exists())


if __name__ == "__main__":
    unittest.main()
