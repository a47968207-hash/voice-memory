"""在临时目录模拟更新，避免碰到实际应用、权限和录音。"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import macos_install as installer


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.target = self.root / "Applications/Voice Memory.app"
        self.target.mkdir(parents=True)
        self.src = self.root / "macos/VoiceMemory"
        (self.src / "web").mkdir(parents=True)
        for name in ("main.swift", "Info.plist", "Entitlements.plist"):
            (self.src / name).write_text(name)
        for name in installer.ASSETS:
            (self.src / "web" / name).write_text(name)
        self.current = self.target / "version"
        self.current.write_text("first")
        self.receipt = self.root / "config/installed-native.txt"
        self.build = self.root / "macos/build"
        self.new = "second"
        self.running = False
        for mock in (
            patch.dict(os.environ, {"VOICE_MEMORY_PROJECT_UI": "1", "VOICE_MEMORY_SIGN_IDENTITY": "-"}),
            patch.object(installer, "inspect", side_effect=self.inspect),
            patch.object(installer, "compatible", return_value=True),
            patch.object(installer, "atomic_move", side_effect=self.swap),
            patch.object(installer.subprocess, "run", side_effect=self.run_tool),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def inspect(self, app, root):
        return (app / "version").read_text(), "requirement", True

    def swap(self, src, dst, replace):
        if replace:
            hold = src.parent / "hold"
            dst.rename(hold)
            src.rename(dst)
            hold.rename(src)
        else:
            src.rename(dst)

    def run_tool(self, args, **kwargs):
        if args[0] == "/bin/bash":
            stage = args[2] / self.target.name
            stage.mkdir()
            (stage / "version").write_text(self.new)
        elif args[0] == "/usr/bin/ditto":
            args[-1].write_bytes(b"archive")
        elif args[0] == "/usr/bin/pgrep":
            return subprocess.CompletedProcess(args, 0 if self.running else 1)
        else:
            raise AssertionError(args)
        return subprocess.CompletedProcess(args, 0)

    def assert_single(self, value="first"):
        self.assertEqual(list(self.root.rglob("*.app")), [self.target])
        self.assertEqual(self.current.read_text(), value)
        self.assertFalse(list(self.target.parent.glob("*.noindex")))

    def test_saved_signer_reused_for_native_updates_only(self):
        del os.environ["VOICE_MEMORY_SIGN_IDENTITY"]
        path = self.root / "config/macos-signing-identity.txt"
        installer.save_receipt(path, "ac" * 20)
        installer.install(self.root, self.target, replace_native=True, allow_change=True)
        self.assertEqual(installer.subprocess.run.call_args_list[0].args[0][-1], "AC" * 20)
        installer.subprocess.run.reset_mock()
        installer.install(self.root, self.target)
        installer.subprocess.run.assert_not_called()
        self.assertEqual(installer.signing_identity(self.root, build_only=True), "-")
        os.environ["VOICE_MEMORY_SIGN_IDENTITY"] = "explicit"
        self.assertEqual(installer.signing_identity(self.root), "explicit")

    def test_invalid_signer_does_not_fall_back_to_ad_hoc(self):
        del os.environ["VOICE_MEMORY_SIGN_IDENTITY"]
        path = self.root / "config/macos-signing-identity.txt"
        for value in ["", "-", "incomplete"]:
            installer.save_receipt(path, value)
            with self.assertRaisesRegex(ValueError, "指纹"):
                installer.install(self.root, self.target)
        installer.subprocess.run.assert_not_called()
        self.assert_single()

    def test_cancel_after_signing_preserves_existing_installation(self):
        def busy(stage):
            self.assertTrue(stage.is_dir())
            raise ValueError("正在录音")
        with self.assertRaisesRegex(ValueError, "正在录音"):
            installer.install(self.root, self.target, before_replace=busy)
        self.assert_single()
        self.assertFalse(self.receipt.exists())

    def test_change_after_signing_prevents_swap(self):
        def change(stage):
            (stage / "version").write_text("modified")
        with self.assertRaisesRegex(ValueError, "发生变化"):
            installer.install(self.root, self.target, before_replace=change)
        self.assert_single()

    def test_migrate_receipt_and_update_ui_while_running(self):
        self.build.mkdir()
        legacy = self.build / self.receipt.name
        legacy.write_text(f"{installer.inputs(self.root, True, '-')} first\n")
        before = self.target.stat().st_ino
        self.running = True
        installer.install(self.root, self.target)
        self.assertEqual(legacy.read_bytes(), self.receipt.read_bytes())
        legacy.unlink()
        (self.src / "web/app.js").write_text("updated UI")
        installer.install(self.root, self.target)
        installer.subprocess.run.assert_not_called()
        self.assertEqual(self.target.stat().st_ino, before)
        self.assert_single()

    def test_bundled_assets_count_towards_native_build(self):
        token = installer.inputs(self.root, False, "-")
        (self.src / "web/styles.css").write_text("updated")
        self.assertNotEqual(installer.inputs(self.root, False, "-"), token)

    def test_identity_change_stops_before_replacement(self):
        for extra in ({}, {"replace_native": True}):
            installer.compatible.side_effect = [True, False]
            with self.assertRaisesRegex(ValueError, "签名身份不同"):
                installer.install(self.root, self.target, **extra)
            self.assert_single()
            self.assertFalse(self.receipt.exists())

    def test_explicit_identity_change_requests_read_check_only(self):
        installer.compatible.return_value = False
        installer.install(self.root, self.target, replace_native=True, allow_change=True)
        self.assert_single("second")
        self.assertTrue(self.receipt.with_name("apple_verify.request").is_file())
        self.assertFalse(self.receipt.with_name("apple_read_check.request").exists())
        self.assertFalse(self.receipt.with_name("schedule_pending.json").exists())

    def test_first_install_and_compatible_upgrade(self):
        self.target.rename(self.root / "old")
        installer.install(self.root, self.target)
        self.assert_single("second")
        (self.src / "main.swift").write_text("new code")
        self.new = "third"
        installer.install(self.root, self.target)
        self.assert_single("third")
        self.assertFalse(self.receipt.with_name("apple_verify.request").exists())
        self.assertTrue(self.receipt.read_text().endswith(" third\n"))

    def test_running_process_keeps_old_version(self):
        self.running = True
        with self.assertRaisesRegex(ValueError, "退出"):
            installer.install(self.root, self.target)
        self.assert_single()

    def test_archive_only_does_not_install(self):
        installer.install(self.root, self.target, build_only=True)
        self.assertEqual((self.build / "Voice Memory.zip").read_bytes(), b"archive")
        installer.inspect.assert_called_once()
        self.assertFalse(self.receipt.exists())
        self.assert_single()

    def test_same_build_and_failure_leave_no_app_behind(self):
        self.new = "first"
        installer.install(self.root, self.target)
        self.assert_single()
        installer.atomic_move.assert_not_called()
        self.assertTrue(self.receipt.exists())
        installer.subprocess.run.side_effect = subprocess.CalledProcessError(1, "swiftc")
        with self.assertRaises(subprocess.CalledProcessError):
            installer.install(self.root, self.target, replace_native=True)
        self.assert_single()

    def test_failed_receipt_restores_original(self):
        with patch.object(installer, "save_receipt", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                installer.install(self.root, self.target)
        self.assert_single()
        self.assertFalse(self.receipt.exists())

    def test_invalid_install_never_overwritten(self):
        installer.inspect.side_effect = ValueError("invalid")
        with self.assertRaisesRegex(ValueError, "invalid"):
            installer.install(self.root, self.target)
        installer.subprocess.run.assert_not_called()
        self.assert_single()

    @unittest.skipUnless(sys.platform == "darwin", "需要 macOS")
    def test_system_swap_and_exclusive_move(self):
        other = self.root / "replacement"
        other.mkdir()
        with self.assertRaises(FileExistsError):
            real_move(other, self.target, False)
        real_move(other, self.target, True)
        self.assertEqual((other / "version").read_text(), "first")
        real_move(other, self.target, True)
        self.assert_single()


real_move = installer.atomic_move
