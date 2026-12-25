"""工作机登录页补丁仅操作 D 盘临时测试副本。"""
import hashlib
import runpy
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tools import worker_login_patch as repair


class WorkerLoginPatchTests(unittest.TestCase):
    def setUp(self):
        temp = Path(tempfile.gettempdir()).resolve()
        self.assertEqual(temp.drive.upper(), "D:")
        base = Path(self.enterContext(tempfile.TemporaryDirectory(dir=temp)))
        self.root, self.office, self.folder = base / "工作机", base / "办公机", base / "解压 目录/update"
        self.target = self.root / repair.PAGE
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"old")
        self.marker = self.root / "data/worker.json"
        self.marker.parent.mkdir()
        self.marker.write_bytes(b"fixture")
        with zipfile.ZipFile(repair.build(base)) as z:
            self.assertEqual(set(z.namelist()), {"0_请先阅读.txt", "1_更新工作机登录提示.cmd",
                                                 "update/repair.py", "update/worker.html"})
            z.extractall(self.folder.parent)
        self.new = (Path(__file__).resolve().parents[1] / repair.PAGE).read_bytes()
        self.install = runpy.run_path(str(self.folder / "repair.py"))["install"]
        self.install.__globals__.update(WORKER=self.root, OFFICE=self.office,
                                        ORIGINAL=hashlib.sha256(b"old").hexdigest())

    def test_backup_and_idempotent_upgrade(self):
        saved = self.install(self.folder)
        self.assertEqual(saved.read_bytes(), b"old")
        self.assertEqual(self.target.read_bytes(), self.new)
        self.assertIsNone(self.install(self.folder))
        self.assertEqual(self.marker.read_bytes(), b"fixture")
        self.assertEqual({f for f in self.root.rglob("*") if f.is_file()}, {self.target, self.marker, saved})

    def test_wrong_role_or_missing_marker(self):
        office = self.office / "data/lan/controller.json"
        office.parent.mkdir(parents=True)
        office.touch()
        with self.assertRaises(RuntimeError):
            self.install(self.folder)
        office.unlink()
        self.marker.unlink()
        with self.assertRaises(RuntimeError):
            self.install(self.folder)
        self.assertEqual(self.target.read_bytes(), b"old")

    def test_reject_unknown_target_or_corrupt_payload(self):
        self.target.write_bytes(b"unknown")
        with self.assertRaisesRegex(RuntimeError, "版本不符"):
            self.install(self.folder)
        self.assertEqual(self.target.read_bytes(), b"unknown")
        self.target.write_bytes(b"old")
        (self.folder / "worker.html").write_bytes(b"corrupt")
        with self.assertRaisesRegex(RuntimeError, "损坏"):
            self.install(self.folder)
        self.assertEqual(self.target.read_bytes(), b"old")

    def test_failed_replace_leaves_original_and_no_temp_file(self):
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            self.install(self.folder)
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])
