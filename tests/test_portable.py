"""离线验证单机便携版：任意盘符、内置默认配置、界面保存密钥和本机访问保护。"""
import os
import sys
from pathlib import Path
from unittest.mock import patch

import main as cli
from inquiry import analysis, browser, db, isolation, llm, qq, runtime, settings, workbench
from test_reliability import IsolatedTest
from ui import server


class PortableRuntimeTests(IsolatedTest):
    def test_portable_marker_allows_any_drive(self):
        marker = self.path / "portable.json"
        with patch.object(runtime, "PORTABLE_MARKER", marker):
            with self.assertRaises(RuntimeError):
                runtime.require_d_path(Path("C:/not-allowed/output"))
            marker.write_text("{}", encoding="utf-8")
            self.assertEqual(runtime.require_d_path(Path("C:/portable/data")), Path("C:/portable/data").resolve())

    def test_corrupted_edge_preferences_are_rewritten(self):
        profile = self.path / "profile"
        (profile / "Default").mkdir(parents=True)
        (profile / "Default" / "Preferences").write_text("{truncated", encoding="utf-8")
        browser.edge_args(profile, "edge-test")
        self.assertIn("download", (profile / "Default" / "Preferences").read_text(encoding="utf-8"))

    def test_find_edge_uses_existing_candidate(self):
        fake = self.path / "msedge.exe"
        fake.write_bytes(b"")
        with patch.object(browser, "EDGE_CANDIDATES", [fake]), patch.dict(os.environ, {}, clear=False), \
             patch("winreg.OpenKey", side_effect=OSError):
            for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
                os.environ.pop(name, None)
            self.assertEqual(browser.find_edge(), fake)


class DefaultSettingsTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.example = self.path / "settings.example.toml"
        self.example.write_text('[inquiry]\ntemplate = "料号 {part} 数量 {qty}"\nmax_suppliers = 30\n'
                                '[llm]\nmodel = "default-model"\n', encoding="utf-8")
        self.user = self.path / "settings.toml"
        self.env_example = self.path / ".env.example"
        self.env_example.write_text("DEEPSEEK_API_KEY=\nDEEPSEEK_BASE_URL=https://api.deepseek.com\n", encoding="utf-8")
        self.env = self.path / ".env"
        for name, value in (("SETTINGS_EXAMPLE_PATH", self.example), ("SETTINGS_PATH", self.user),
                            ("ENV_EXAMPLE_PATH", self.env_example), ("ENV_PATH", self.env)):
            self.enterContext(patch.object(settings, name, value))
        self.enterContext(patch.dict(os.environ, {}, clear=False))
        self.enterContext(patch.object(settings, "DEEPSEEK_API_KEY", ""))
        self.enterContext(patch.object(settings, "DEEPSEEK_BASE_URL", settings.DEFAULT_BASE_URL))

    def test_missing_file_uses_example_and_user_values_override(self):
        self.assertEqual(settings.load_settings()["inquiry"]["template"], "料号 {part} 数量 {qty}")
        self.user.write_text("[inquiry]\nmax_suppliers = 3\n", encoding="utf-8")
        merged = settings.load_settings()
        self.assertEqual(merged["inquiry"]["max_suppliers"], 3)
        self.assertEqual(merged["inquiry"]["template"], "料号 {part} 数量 {qty}")
        self.assertEqual(merged["llm"]["model"], "default-model")

    def test_first_start_creates_files_without_overwriting(self):
        settings.ensure_user_files()
        self.assertEqual(self.user.read_text(encoding="utf-8"), self.example.read_text(encoding="utf-8"))
        self.assertTrue(self.env.exists())
        self.user.write_text("[inquiry]\nmax_suppliers = 3\n", encoding="utf-8")
        self.env.write_text("DEEPSEEK_API_KEY=keep-me\n", encoding="utf-8")
        settings.ensure_user_files()
        self.assertIn("max_suppliers = 3", self.user.read_text(encoding="utf-8"))
        self.assertIn("keep-me", self.env.read_text(encoding="utf-8"))

    def test_save_key_keeps_other_lines_and_takes_effect_immediately(self):
        self.env.write_text("# 注释\nOTHER=1\nDEEPSEEK_API_KEY=old\n", encoding="utf-8")
        settings.save_deepseek("sk-new-key-123456", None)
        text = self.env.read_text(encoding="utf-8")
        self.assertIn("# 注释", text)
        self.assertIn("OTHER=1", text)
        self.assertIn("DEEPSEEK_API_KEY=sk-new-key-123456", text)
        self.assertNotIn("=old", text)
        self.assertEqual(settings.DEEPSEEK_API_KEY, "sk-new-key-123456")
        for bad in ("a\nb", "x\r"):
            with self.assertRaises(ValueError):
                settings.save_deepseek(bad, None)
        with self.assertRaises(ValueError):
            settings.save_deepseek(None, "ftp://example.test")

    def test_analysis_runs_without_settings_file(self):
        _, _, sid, _ = self.fixture()
        db.add_message(sid, "in", "现货 1.2 元")
        workbench.enqueue_analysis(sid, refresh=True)
        result = {"status": "quoted", "unit_price": 1.2, "reply_suggestions": []}
        with patch.object(llm, "parse_reply", return_value=result) as model:
            self.assertTrue(analysis.process_one())
        model.assert_called_once()
        self.assertEqual(model.call_args.kwargs["model"], "default-model")


class LocalServerTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.settings_file = self.path / "settings.toml"
        self.settings_file.write_text('[inquiry]\ntemplate = "请报价 {part}，数量 {qty}"\n', encoding="utf-8")
        self.enterContext(patch.object(server, "SETTINGS_FILE", self.settings_file))
        self.env = self.path / ".env"
        self.enterContext(patch.object(settings, "ENV_PATH", self.env))
        self.enterContext(patch.dict(os.environ, {}, clear=False))
        self.enterContext(patch.object(settings, "DEEPSEEK_API_KEY", ""))
        self.enterContext(patch.object(settings, "DEEPSEEK_BASE_URL", settings.DEFAULT_BASE_URL))
        self.client = server.app.test_client()

    def test_single_inquiry_receives_saved_foreground_assist(self):
        self.enterContext(patch.object(isolation, "ENABLED", False))
        self.enterContext(patch.object(cli, "DATA_DIR", self.path))
        self.enterContext(patch.object(server, "STOP_FILE", self.path / "stop.flag"))
        self.enterContext(patch.object(server, "run_state", return_value={"running": False}))
        spawn = self.enterContext(patch.object(server, "spawn"))
        self.enterContext(patch.object(cli, "acquire_lock"))
        self.enterContext(patch.object(cli, "Runner"))
        self.enterContext(patch.object(qq, "FOREGROUND_ASSIST"))
        log = self.enterContext(patch.object(cli, "log"))
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                saved = self.client.put("/api/settings", json={"desktop": {"foreground_assist": enabled}})
                self.assertEqual(saved.status_code, 200)
                response = self.client.post("/api/run", json={"parts": [{"part": "TEST", "qty": 5000}]})
                self.assertEqual(response.status_code, 200)
                args = spawn.call_args.args[0]
                with patch.object(sys, "argv", ["main.py", *args]):
                    cli.main()
                self.assertIs(qq.FOREGROUND_ASSIST, enabled)
                log.assert_called_with("本次询价的 QQ 前台协助已" + ("开启" if enabled else "关闭"))

    def test_key_is_saved_from_ui_and_never_returned(self):
        self.assertFalse(self.client.get("/api/deepseek/settings").get_json()["configured"])
        secret = "sk-abcdefghijklmnop1234"
        response = self.client.put("/api/deepseek/settings", json={"api_key": secret, "base_url": ""})
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["configured"])
        self.assertEqual(body["tail"], "1234")
        self.assertNotIn(secret, response.get_data(as_text=True))
        self.assertIn(f"DEEPSEEK_API_KEY={secret}", self.env.read_text(encoding="utf-8"))
        self.assertEqual(settings.DEEPSEEK_API_KEY, secret)
        self.assertEqual(self.client.put("/api/deepseek/settings", json={"api_key": 5}).status_code, 400)
        cross = self.client.put("/api/deepseek/settings", json={"api_key": "x"}, headers={"Origin": "https://evil.test"})
        self.assertEqual(cross.status_code, 403)

    def test_foreign_host_header_is_rejected(self):
        self.assertEqual(self.client.get("/api/settings", headers={"Host": "evil.test:8765"}).status_code, 403)
        self.assertEqual(self.client.get("/api/settings", headers={"Host": "127.0.0.1:8765"}).status_code, 200)

    def test_card_setting_cannot_point_outside_program(self):
        for value in ("C:/Windows/win.ini", "../.env", "data/worker.json"):
            with self.subTest(value=value):
                response = self.client.put("/api/settings", json={"inquiry": {"card_image": value}})
                self.assertEqual(response.status_code, 400)
        self.settings_file.write_text('[inquiry]\ntemplate = "请报价 {part}，数量 {qty}"\ncard_image = ".env"\n',
                                      encoding="utf-8")
        self.assertEqual(self.client.get("/api/card").status_code, 404)
        self.assertEqual(self.client.put("/api/settings", json={"inquiry": {"card_image": ""}}).status_code, 200)
