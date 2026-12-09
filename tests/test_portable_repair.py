"""离线验证单机修复包的保留、重复安装和互斥行为。"""
import json
import msvcrt
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tools import build_portable_repair as repair


class PortableRepairTests(unittest.TestCase):
    def setUp(self):
        temp_root = repair.ROOT / ".cache" / "tmp"
        temp_root.mkdir(parents=True, exist_ok=True)
        temp = self.enterContext(tempfile.TemporaryDirectory(prefix="portable-repair-", dir=temp_root))
        self.path = Path(temp)
        self.base = self.path / "客户单机"
        self.src = self.path / "release"
        self.kit = self.path / "修复包"
        for folder in (self.base / "runtime", self.base / "data", self.base / "inquiry", self.src / "inquiry"):
            folder.mkdir(parents=True)
        (self.base / "runtime/python.exe").write_bytes(b"fixture")
        (self.base / "启动询价系统.bat").write_bytes(b"fixture")
        (self.base / "data/customer.db").write_bytes(b"fixture database")
        (self.base / "settings.toml").write_bytes(b"fixture settings")
        (self.base / "portable.json").write_text(
            json.dumps({"edition": "single", "app": "天芯智能询价系统", "version": "f81795a"}), encoding="utf-8")
        (self.base / "inquiry/qq.py").write_bytes(b"old QQ")
        (self.src / "inquiry/qq.py").write_bytes(b"new QQ")
        (self.src / "inquiry/qq_diagnostics.py").write_bytes(b"diagnostic fixture")

        self.previous_repair = self.path / "前一修复版本"
        shutil.copytree(self.base, self.previous_repair)
        marker = json.loads((self.base / "portable.json").read_bytes())
        marker.update(version="f3dad54", repaired_from="f81795a")
        (self.previous_repair / "portable.json").write_text(json.dumps(marker), encoding="utf-8")
        (self.previous_repair / "inquiry/qq.py").write_bytes(b"previous QQ")
        (self.previous_repair / "inquiry/qq_diagnostics.py").write_bytes(b"previous diagnostic")

        with patch.object(repair, "ROOT", self.src):
            zip_path = repair.build(self.path / "repair.zip", "1234abc",
                                    ["inquiry/qq.py", "inquiry/qq_diagnostics.py"],
                                    [self.base, self.previous_repair])
        with zipfile.ZipFile(zip_path) as package:
            package.extractall(self.kit)

    def run_script(self, *args, root=None):
        windows_ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        env = dict(os.environ, TEMP=str(self.path), TMP=str(self.path),
                   PSModuleAnalysisCachePath=str(self.path / "ps-module-cache"))
        return subprocess.run(
            [str(windows_ps), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
             str(self.kit / "repair_portable.ps1"), "-Root", str(root or self.base), *args],
            cwd=self.path, env=env, capture_output=True, timeout=20,
        )

    def install(self):
        return self.run_script()

    def diagnose(self, root=None):
        return self.run_script("-Diagnose", "-WaitSeconds", "0", "-NoOpenReport", root=root)

    def read(self, path):
        return (self.base / path).read_bytes()

    def version(self):
        return json.loads(self.read("portable.json"))["version"]

    def require_success(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_repair_and_repeat_preserve_data(self):
        self.require_success()
        self.assertEqual(self.read("inquiry/qq.py"), b"new QQ")
        self.assertEqual(self.read("inquiry/qq_diagnostics.py"), b"diagnostic fixture")
        self.assertEqual(self.read("data/customer.db"), b"fixture database")
        self.assertEqual(self.read("settings.toml"), b"fixture settings")
        self.assertEqual(self.version(), "1234abc")
        backups = list((self.base / "data/repair-backups").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "original/inquiry/qq.py").read_bytes(), b"old QQ")
        self.require_success()
        self.assertEqual(list((self.base / "data/repair-backups").iterdir()), backups)

    def test_can_resume_after_only_one_payload_file_was_updated(self):
        shutil.copyfile(self.src / "inquiry/qq.py", self.base / "inquiry/qq.py")
        self.require_success()
        self.assertEqual(self.version(), "1234abc")
        self.assertEqual(self.read("inquiry/qq_diagnostics.py"), b"diagnostic fixture")

    def test_previous_repair_upgrades_and_keeps_its_own_backup(self):
        self.base = self.previous_repair
        self.require_success()
        self.assertEqual(self.version(), "1234abc")
        self.assertEqual(json.loads(self.read("portable.json"))["repaired_from"], "f3dad54")
        self.assertEqual(self.read("inquiry/qq.py"), b"new QQ")
        self.assertEqual(self.read("inquiry/qq_diagnostics.py"), b"diagnostic fixture")
        self.assertEqual(self.read("data/customer.db"), b"fixture database")
        self.assertEqual(self.read("settings.toml"), b"fixture settings")
        backups = list((self.base / "data/repair-backups").iterdir())
        self.assertEqual(len(backups), 1)
        original = backups[0] / "original/inquiry"
        self.assertEqual((original / "qq.py").read_bytes(), b"previous QQ")
        self.assertEqual((original / "qq_diagnostics.py").read_bytes(), b"previous diagnostic")
        self.require_success()
        self.assertEqual(list((self.base / "data/repair-backups").iterdir()), backups)

    def test_refuses_wrong_source_or_tampered_payload(self):
        for path in (self.base / "inquiry/qq.py", self.kit / "files/inquiry/qq.py"):
            with self.subTest(path=path):
                old = path.read_bytes()
                try:
                    path.write_bytes(b"modified")
                    self.assertNotEqual(self.install().returncode, 0)
                    self.assertEqual(self.version(), "f81795a")
                    self.assertFalse((self.base / "inquiry/qq_diagnostics.py").exists())
                finally:
                    path.write_bytes(old)

    def test_refuses_running_portable_app(self):
        for name in ("ui_server.lock", "runner.lock"):
            with self.subTest(name=name), (self.base / "data" / name).open("a+b") as lock:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                self.assertNotEqual(self.install().returncode, 0)
                self.assertEqual(self.version(), "f81795a")
                self.assertEqual(self.read("inquiry/qq.py"), b"old QQ")

    def test_diagnostic_reports_unpatched_installation(self):
        self.assertEqual(self.diagnose().returncode, 2)
        report = json.loads(self.read("data/qq-readiness-report.json"))
        self.assertEqual(report["readiness"], "repair_required")
        self.assertEqual(self.version(), "f81795a")

    def test_diagnostic_reports_busy_without_reading_the_running_task(self):
        self.require_success()
        (self.base / "data/qq-startup-wait.txt").write_text("sensitive marker text", encoding="utf-8")
        with (self.base / "data/runner.lock").open("a+b") as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            result = self.diagnose()
        self.assertEqual(result.returncode, 2, result.stdout)
        raw = self.read("data/qq-readiness-report.json")
        self.assertNotIn(b"sensitive marker text", raw)
        report = json.loads(raw)
        self.assertEqual(report["readiness"], "runner_busy")
        self.assertIs(report["startup_wait_marker_present"], True)

    def test_open_workbench_does_not_block_diagnostic_from_data_subfolder(self):
        self.require_success()
        report_path = self.base / "data/qq-readiness-report.json"
        report_path.write_text('{"readiness":"stale"}', encoding="utf-8")
        with (self.base / "data/ui_server.lock").open("a+b") as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            result = self.diagnose(root=self.base / "data")
        # 夹具的 python.exe 无法启动，仍须留下本次诊断状态及文件位置。
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"qq-readiness-report.json", result.stdout)
        self.assertEqual(json.loads(report_path.read_bytes())["readiness"], "diagnostic_incomplete")

    def test_diagnostic_zip_exposes_only_the_diagnostic_launcher(self):
        with patch.object(repair, "ROOT", self.src):
            zip_path = repair.build(self.path / "diagnostic.zip", "1234abc",
                                    ["inquiry/qq.py", "inquiry/qq_diagnostics.py"], [self.base],
                                    diagnostics_only=True)
        with zipfile.ZipFile(zip_path) as package:
            launchers = [name for name in package.namelist() if name.endswith(".cmd")]
        self.assertEqual(launchers, ["QQ只读检查.cmd"])
