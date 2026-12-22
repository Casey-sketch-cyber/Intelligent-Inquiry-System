"""双端更新隔离检查。仅使用临时目录和模拟状态，无真实设备、服务或外发。"""
import ast
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from inquiry import runtime
from tools import auto_reply_patch as repair
from ui import service


class AutoReplyPatchTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(dir=runtime.TEMP_DIR))
        self.base = Path(tmp)
        self.worker = self.base / "TianxinWorker"
        self.office = self.base / "TianxinOffice"
        self.folder = self.base / "解压 文件" / "update"
        self.names = ("inquiry/analysis.py", "ui/static/workbench.js", "ui/static/index.html")
        self.original = b"version = 1"
        self.updated = b"version = 2"
        versions = {name: (repair.digest(self.original), repair.digest(self.updated)) for name in self.names}
        self.enterContext(patch.multiple(repair, WORKER=self.worker, OFFICE=self.office, VERSIONS=versions))
        for root in (self.office, self.worker, self.folder / "files"):
            (root / "data/lan").mkdir(parents=True)
            for name in self.names:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(self.original if root != self.folder / "files" else self.updated)
        self.ready = dict(manual_ready=True, manual=True, service_pid=123, stopping=False, committing=False,
                          running=False, trial_running=False)
        self.busy = self.ready | {"running": True, "manual_ready": False}

    def test_build_contains_only_expected_code_and_embedded_hashes(self):
        with zipfile.ZipFile(repair.build(self.base)) as z:
            self.assertIsNone(z.testzip())
            source = z.read("update/repair.py")
            table = next(node for node in ast.parse(source).body if isinstance(node, ast.Assign)
                         and node.targets[0].id == "VERSIONS")
            versions = ast.literal_eval(table.value)
            self.assertTrue(set(self.names + ("ui/server.py", "inquiry/runner.py")) <= versions.keys())
            self.assertEqual(set(z.namelist()), {"0_请先阅读.txt", "1_更新自动回复建议.cmd", "update/repair.py"}
                             | {"update/files/" + name for name in versions})
            for name, hashes in versions.items():
                self.assertTrue(name.startswith(("ui/", "inquiry/")))
                self.assertEqual(repair.digest(z.read("update/files/" + name)), hashes[-1])
                self.assertGreaterEqual(len(hashes), 2)

    def test_detects_unique_role_only(self):
        with self.assertRaises(RuntimeError):
            repair.device_root()
        worker = self.worker / "data/worker.json"
        worker.touch()
        self.assertEqual(repair.device_root(), self.worker)
        (self.office / "data/lan/controller.json").touch()
        with self.assertRaises(RuntimeError):
            repair.device_root()
        worker.unlink()
        self.assertEqual(repair.device_root(), self.office)
        (self.office / "data/vm_guest.json").touch()
        with self.assertRaises(RuntimeError):
            repair.device_root()

    def test_worker_requires_paused_status_idle_lock_and_same_service(self):
        with self.assertRaises(RuntimeError):
            repair.install(self.worker, self.folder)
        for state in (self.busy, self.ready | {"manual": False}, self.ready | {"trial_running": True}):
            with self.assertRaises(RuntimeError):
                repair.install(self.worker, self.folder, Mock(return_value=state))
        with service.acquire_lock(self.worker / "data/runner.lock"), self.assertRaises(RuntimeError):
            repair.install(self.worker, self.folder, Mock(return_value=self.ready))
        for state in (self.busy | {"service_pid": 456}, self.busy | {"manual": False}, self.busy | {"stopping": True}):
            with self.assertRaises(RuntimeError):
                repair.install(self.worker, self.folder, Mock(side_effect=[self.ready, state]))
        self.assertFalse((self.worker / "data/T38-backups").exists())

    def test_both_roles_keep_settings_history_and_restore_points(self):
        for root in (self.office, self.worker):
            with self.subTest(role=root.name):
                private = (".env", "settings.toml", "data/inquiry.db", "data/lan/connection.json")
                for name in private:
                    (root / name).write_bytes(b"private")
                call = Mock(side_effect=[self.ready, self.busy] * 2)
                backup = repair.install(root, self.folder, call)
                for name in self.names:
                    self.assertEqual((root / name).read_bytes(), self.updated)
                    self.assertEqual((backup / name).read_bytes(), self.original)
                self.assertIsNone(repair.install(root, self.folder, call))
                self.assertEqual(len(list(backup.parent.iterdir())), 1)
                self.assertEqual(call.call_count, 4 if root == self.worker else 0)
                for name in private:
                    self.assertEqual((root / name).read_bytes(), b"private")

    def test_payload_and_installed_digests_checked_before_any_replacement(self):
        last = self.names[-1]
        for target in (self.office / last, self.folder / "files" / last):
            data = target.read_bytes()
            target.write_bytes(b"other")
            with self.assertRaises(RuntimeError):
                repair.install(self.office, self.folder)
            self.assertEqual(target.read_bytes(), b"other")
            self.assertFalse((self.office / "data/T38-backups").exists())
            self.assertEqual((self.office / self.names[0]).read_bytes(), self.original)
            target.write_bytes(data)

    def test_rolls_back_python_and_js_if_last_write_fails(self):
        replace = repair.replace_file

        def deny_last(path, data):
            if path == self.office / self.names[-1]:
                raise PermissionError()
            replace(path, data)

        with patch.object(repair, "replace_file", side_effect=deny_last), self.assertRaisesRegex(RuntimeError, "已保留"):
            repair.install(self.office, self.folder)
        for name in self.names:
            self.assertEqual((self.office / name).read_bytes(), self.original)
        self.assertEqual(list(self.office.rglob("*.tmp")), [])
