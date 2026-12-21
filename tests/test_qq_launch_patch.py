"""离线验证工作机小补丁，使用临时安装目录和本地文件锁。"""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from inquiry import db, qq, runtime
from tools import qq_launch_patch as repair
from ui import service


class QQLaunchPatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=runtime.TEMP_DIR)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "update"
        self.source = self.root / "inquiry"
        for path in (self.folder, self.source, self.root / "ui", self.root / "data"):
            path.mkdir()
        self.old, self.new = b"version = 1", b"version = 2"
        hashes = tuple(hashlib.sha256(x).hexdigest() for x in (self.old, self.new))
        files = {name: hashes for name in repair.FILES}
        for name in files:
            repair.module_path(self.root, name).write_bytes(self.old)
            (self.folder / name).write_bytes(self.new)
        override = patch.object(repair, "FILES", files)
        override.start()
        self.addCleanup(override.stop)
        self.ready = dict(service_pid=12, manual=True, manual_ready=True, running=False,
                          trial_running=False, committing=False, stopping=False)
        self.locked = dict(self.ready, running=True, manual_ready=False)

    def apply(self, first=None, second=None):
        call = Mock(side_effect=[first or self.ready, second or self.locked])
        return repair.install(self.root, self.folder, call)

    def assert_installed(self, data):
        for name in repair.FILES:
            self.assertEqual(repair.module_path(self.root, name).read_bytes(), data)
        self.assertEqual(list(self.root.rglob("*.tmp")), [])
        self.assertFalse((self.source / "server.py").exists())

    def test_backup_preserves_original_and_rerun_is_idempotent(self):
        backup = self.apply()
        self.assert_installed(self.new)
        for name in repair.FILES:
            self.assertEqual((backup / name).read_bytes(), self.old)
        self.assertIsNone(self.apply())
        self.assertEqual(list(backup.parent.iterdir()), [backup])

    def test_busy_or_changed_service_never_updates(self):
        for key in self.ready:
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                self.apply(first=self.ready | {key: not self.ready[key]})
        for key in ("manual", "service_pid", "stopping", "trial_running", "committing"):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                self.apply(second=self.locked | {key: not self.locked[key]})
        with service.acquire_lock(self.root / "data/runner.lock"), self.assertRaises(RuntimeError):
            self.apply()
        self.assert_installed(self.old)

    def test_rejects_unknown_source_and_damaged_payload_before_writing(self):
        target = self.source / "runner.py"
        target.write_bytes(b"custom")
        with self.assertRaisesRegex(RuntimeError, "版本不符"):
            self.apply()
        self.assertEqual(target.read_bytes(), b"custom")
        self.assertEqual((self.source / "icnet.py").read_bytes(), self.old)
        target.write_bytes(self.old)
        (self.folder / "runner.py").write_bytes(b"broken")
        with self.assertRaisesRegex(RuntimeError, "校验失败"):
            self.apply()
        self.assert_installed(self.old)

    def test_intermediate_version_is_accepted_and_current_files_are_untouched(self):
        middle = b"version = 1.5"
        runner = self.source / "runner.py"
        runner.write_bytes(middle)
        other = self.source / "icnet.py"
        other.write_bytes(self.new)
        original, new = repair.FILES["runner.py"]
        repair.FILES["runner.py"] = (original, hashlib.sha256(middle).hexdigest(), new)
        backup = self.apply()
        self.assertEqual((backup / runner.name).read_bytes(), middle)
        self.assertFalse((backup / other.name).exists())
        self.assert_installed(self.new)

    def test_readonly_check_requires_installed_patch_and_never_pastes_or_logs_contact(self):
        call = Mock(return_value=self.ready)
        with self.assertRaisesRegex(RuntimeError, "先运行"):
            repair.check_editor(self.root, call)
        self.apply()
        with (patch.object(repair.time, "sleep"), patch("builtins.print") as output,
              patch.object(qq, "passive_main_window", return_value=object()),
              patch.object(qq, "current_chat_name", return_value="私有名称"),
              patch.object(qq, "_require_paste_target") as guard, patch.object(qq.clipboard, "paste") as paste,
              patch.object(qq.clipboard, "formats_supported", return_value=False) as formats,
              patch.object(qq, "send_text") as send):
            self.assertIsNone(repair.check_editor(self.root, call))
            guard.assert_called_once()
            self.assertIn("记事本", str(output.call_args_list))
            formats.side_effect = qq.clipboard.ClipboardConflict("剪贴板被占用")
            self.assertIsNone(repair.check_editor(self.root, call))
            self.assertIn("剪贴板被占用", str(output.call_args_list))
            guard.side_effect = qq.DraftChanged("焦点未就绪")
            self.assertIn("焦点未就绪", repair.check_editor(self.root, call))
            self.assertNotIn("私有名称", str(output.call_args_list))
            paste.assert_not_called()
            send.assert_not_called()

    def test_draft_snapshot_matches_only_current_paused_chat_without_displaying_private_text(self):
        self.apply()
        path = self.root / "data/inquiry.db"
        conn = db.sqlite3.connect(path)
        try:
            conn.executescript("""
                CREATE TABLE inquiry_job(id INTEGER, payload TEXT, status TEXT, finished_at INTEGER);
                CREATE TABLE task(id INTEGER, part_no TEXT, qty INTEGER, batch_id INTEGER);
                CREATE TABLE supplier(task_id INTEGER, chat_name TEXT, status TEXT, sent_at INTEGER);
            """)
            for i, status, chat, sent in ((1, "stopped", "甲", None), (2, "stopped", "甲", None),
                                          (3, "stopped", "乙", None), (4, "stopped", "甲", 77),
                                          (5, "running", "甲", None)):
                payload = json.dumps({"request": {"template": "{part} {qtyk}", "dry_run": False}})
                conn.execute("INSERT INTO inquiry_job VALUES(?,?,?,?)", (i, payload, status, i))
                conn.execute("INSERT INTO task VALUES(?,?,?,?)", (i, "私密型号", i*1000, i))
                conn.execute("INSERT INTO supplier VALUES(?,?,?,?)", (i, chat, "waiting_desktop", sent))
            conn.commit()
        finally:
            conn.close()
        before = path.read_bytes()
        self.assertEqual(repair.paused_inquiry(self.root, "甲"), (2, "私密型号 2k"))
        self.assertIsNone(repair.paused_inquiry(self.root, "丙"))
        call = Mock(return_value=self.ready)
        with (patch.object(repair.time, "sleep"), patch("builtins.print") as output,
              patch.object(qq, "passive_main_window", return_value=object()),
              patch.object(qq, "current_chat_name", return_value="甲") as chat, patch.object(qq, "editor_of"),
              patch.object(qq, "_editor_empty", return_value=False), patch.object(qq, "activate", return_value=True),
              patch.object(qq, "editor_readings", return_value={"全文": "私密型号 2k\n"}) as read,
              patch.object(qq.clipboard, "win", None), patch.object(qq, "send_text") as send,
              patch.object(qq, "_send_unicode_events") as type_text):
            self.assertIn("不符", repair.check_editor(self.root, call, draft=True))
            self.assertIn("末尾多一个换行", str(output.call_args_list))
            self.assertIn("#2", str(output.call_args_list))
            read.return_value = {"全文": "私密型号 2k"}
            self.assertIsNone(repair.check_editor(self.root, call, draft=True))
            read.side_effect = [{"全文": "前"}, {"全文": "后"}]
            self.assertIn("不稳定", repair.check_editor(self.root, call, draft=True))
            read.side_effect = None
            chat.side_effect = ["甲", "乙"]
            self.assertIn("会话", repair.check_editor(self.root, call, draft=True))
            self.assertNotIn("甲", str(output.call_args_list))
            self.assertNotIn("私密型号", str(output.call_args_list))
            send.assert_not_called()
            type_text.assert_not_called()
        self.assertEqual(before, path.read_bytes())

    def test_final_replace_failure_restores_all_earlier_files(self):
        replace = repair.replace_file

        def deny_last(path, data):
            if path.name == "server.py":
                raise PermissionError()
            replace(path, data)

        with patch.object(repair, "replace_file", side_effect=deny_last), \
                self.assertRaisesRegex(RuntimeError, "原程序已保留"):
            self.apply()
        self.assert_installed(self.old)
        self.apply()
        self.assert_installed(self.new)
