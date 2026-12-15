"""客户通用包、首次安装与本地配置测试，不操作真实设备。"""
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values

from inquiry.runtime import TEMP_DIR
from lanhost import package, setup


class CustomerPackageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=TEMP_DIR)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(package, "DATA_DIR", self.root / "data"))
        self.enterContext(patch.object(package, "copy_materials"))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))

    def test_office_bundle_has_no_pairing_or_private_materials(self):
        with patch.object(package.config, "controller") as controller, patch.object(package, "copy_seed") as seed:
            result = package.build("office")
            controller.assert_not_called()
            seed.assert_not_called()
        with zipfile.ZipFile(result["path"]) as archive:
            self.assertEqual({p.split("/")[0] for p in archive.namelist()},
                             {"0_部署说明.txt", "1_安装办公电脑.cmd", "2_打开工作机安装包目录.cmd", "setup"})
            self.assertIn(b"setup\\install.ps1", archive.read("1_安装办公电脑.cmd"))
            self.assertNotIn("setup/bootstrap.json", archive.namelist())
            self.assertEqual(json.loads(archive.read("setup/role.json")), {"role": "office", "private_migration": False})
            with zipfile.ZipFile(io.BytesIO(archive.read("setup/application.zip"))) as app:
                self.assertIn("lanhost/executor.py", app.namelist())
                self.assertIn("inquiry/clipboard.py", app.namelist())
                self.assertEqual(app.read(".env.example").splitlines()[0], b"DEEPSEEK_API_KEY=")
                self.assertTrue(set(app.namelist()).isdisjoint({".env", "settings.toml", "bootstrap.json"}))
        with self.assertRaises(ValueError):
            package.build("office", with_data=True)

    def test_worker_bound_to_customer_only_on_first_office_install(self):
        office = {"controller_id": "a" * 32, "office_device": "b" * 64}
        with patch.object(package.config, "controller", return_value=office), \
             patch.object(setup, "check_runtime") as check, patch.object(package, "copy_seed") as seed:
            with patch.object(sys, "argv", ["setup", "office", "--first-install"]):
                setup.main()
            with patch.object(sys, "argv", ["setup", "office"]):
                setup.main()
            check.assert_called_once_with("office")
            seed.assert_not_called()
        [bundle] = (self.root / "data/lan/packages").glob("*.zip")
        with zipfile.ZipFile(bundle) as archive:
            self.assertEqual(json.loads(archive.read("bootstrap.json")), office)
            self.assertIn("2_允许办公电脑连接.cmd", archive.namelist())
            self.assertFalse(any(p.startswith("seed/") for p in archive.namelist()))

    def test_failed_dependency_check_prevents_worker_enrollment(self):
        with patch.object(sys, "argv", ["setup", "worker", "--first-install", "--bootstrap", "test.json"]), \
             patch.object(setup, "check_runtime", side_effect=ImportError("依赖加载失败")), \
             patch.object(setup.config, "prepare_worker") as prepare, self.assertRaises(ImportError):
            setup.main()
        prepare.assert_not_called()

    def test_key_is_optional_local_and_preserved_when_already_set(self):
        example = "DEEPSEEK_API_KEY=\nDEEPSEEK_BASE_URL=https://api.deepseek.com\n"
        target = self.root / ".env"
        (self.root / ".env.example").write_text(example, encoding="utf-8")
        target.write_text(example, encoding="utf-8")
        with patch.dict(os.environ, DEEPSEEK_API_KEY=""), patch.object(setup.sys, "stdin") as stdin, \
             patch.object(setup.getpass, "getpass", side_effect=["", "model-key-fixture"]) as prompt:
            stdin.isatty.return_value = False
            setup.offer_model_key(self.root)
            prompt.assert_not_called()
            stdin.isatty.return_value = True
            setup.offer_model_key(self.root)
            self.assertEqual(target.read_text(encoding="utf-8"), example)
            setup.offer_model_key(self.root)
            setup.offer_model_key(self.root)
            self.assertEqual(prompt.call_count, 2)
        self.assertEqual(dotenv_values(target)["DEEPSEEK_API_KEY"], "model-key-fixture")
        self.assertEqual(dotenv_values(target)["DEEPSEEK_BASE_URL"], "https://api.deepseek.com")
        self.assertNotIn("model-key-fixture", self.output.getvalue())
