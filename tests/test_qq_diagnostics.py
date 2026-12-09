"""使用替身验证单机 QQ 诊断只保留固定特征，不操作真实桌面。"""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from inquiry import qq_diagnostics as diagnostic, runtime


class PrivateControl:
    def __init__(self, cls, kind, automation_id=""):
        self.ClassName = cls
        self.ControlType = kind
        self.AutomationId = automation_id

    @property
    def Name(self):
        raise AssertionError("诊断不得读取窗口或控件名称")


class QQDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.windows = self.enterContext(patch.object(diagnostic.qq, "_main_window_handles",
                                                      return_value=[(620, False), (710, True)]))
        self.foreground = self.enterContext(patch.object(diagnostic.qq.win32gui, "GetForegroundWindow",
                                                         return_value=620))
        self.real_probe = diagnostic.qq._probe_window_handles
        self.probe = self.enterContext(patch.object(diagnostic.qq, "_probe_window_handles",
                                                    return_value=(None, "controls_unavailable", 620)))
        self.enterContext(patch.object(diagnostic.qq, "_uia_control", side_effect=lambda hwnd: hwnd))
        self.enterContext(patch.object(diagnostic.qq, "exe_of", return_value=r"D:\私人路径\QQ.exe"))
        self.enterContext(patch.object(diagnostic, "_process_of", side_effect=lambda hwnd: 85200630 if hwnd else None))
        self.elevation = self.enterContext(patch.object(diagnostic, "_is_elevated",
                                                        side_effect=lambda pid: pid == 85200630 if pid else None))
        self.enterContext(patch.object(diagnostic.incidents, "_version", return_value="9.9.36.53644"))
        self.enterContext(patch.object(diagnostic.incidents, "_qq_version", return_value=None))
        self.renderer_handles = self.enterContext(patch.object(diagnostic.qq_accessibility, "renderer_handles",
                                                               return_value=(774,)))
        self.walk = self.enterContext(patch.object(diagnostic.qq.auto, "WalkControl", side_effect=self.walk_controls))
        self.enterContext(patch.object(diagnostic.qq.auto.Logger, "SetLogFile"))
        self.no_focus = self.enterContext(patch.object(diagnostic.qq.win32gui, "SetForegroundWindow"))
        self.no_click = self.enterContext(patch.object(diagnostic.qq.auto, "Click"))

    def walk_controls(self, root, **kwargs):
        controls = diagnostic.qq.auto.ControlType
        if root == 774:
            return iter([
                (PrivateControl("", controls.DocumentControl, "RootWebArea"), 0),
                (PrivateControl("recent-contact-list 私人界面值", controls.PaneControl), 1),
                (PrivateControl("ExEditor-qq-msg-editor", controls.EditControl, "私人标识值"), 1),
            ])
        return iter([(PrivateControl("私人窗口值", controls.WindowControl), 0)])

    def test_reports_qq_and_renderer_shape_without_transmitting_values(self):
        report = diagnostic.collect_report()
        self.assertEqual(report["readiness"], "controls_unavailable")
        self.assertEqual(report["qq_version"], "9.9.36.53644")
        self.assertEqual(report["windows"], {
            "main_count": 2, "minimized_count": 1, "renderer_count": 1,
            "main_in_foreground": True, "same_qq_process_in_foreground": True,
        })
        self.assertEqual(report["elevation"], {"qq": True, "diagnostic": False, "mismatch": True})
        self.assertFalse(report["main_window_controls"]["controls"]["root_web_area"])
        self.assertTrue(report["renderer_controls"]["controls"]["root_web_area"])
        self.assertTrue(report["renderer_controls"]["controls"]["conversation_list"])
        self.assertTrue(report["renderer_controls"]["controls"]["message_editor"])
        self.assertNotIn("私人", json.dumps(report, ensure_ascii=False))
        self.assertNotIn("85200630", json.dumps(report))
        self.probe.assert_called_once_with(self.windows.return_value, allow_recovery=True)
        self.foreground.assert_not_called()
        self.no_focus.assert_not_called()
        self.no_click.assert_not_called()

    def test_minimized_qq_does_not_walk_controls(self):
        self.windows.return_value = [(710, True)]
        self.probe.return_value = (None, "minimized", None)
        report = diagnostic.collect_report()
        self.assertIsNone(report["main_window_controls"])
        self.assertIsNone(report["renderer_controls"])
        self.assertEqual(report["windows"]["minimized_count"], 1)
        self.walk.assert_not_called()
        self.renderer_handles.assert_not_called()

    def test_probe_error_preserves_native_window_observations(self):
        self.probe.side_effect = OSError("私人窗口信息")
        report = diagnostic.collect_report()
        self.assertEqual(report["readiness"], "probe_error")
        self.assertTrue(report["windows"]["main_in_foreground"])
        self.assertEqual(report["windows"]["renderer_count"], 1)
        self.assertNotIn("私人窗口信息", json.dumps(report, ensure_ascii=False))

    def test_foreground_documents_with_no_known_markers_remain_blocked(self):
        # 客户报告里的层级数量和文档特征。发送前仍须读取到真实会话列表。
        def document_tree(root, **_kwargs):
            kinds = diagnostic.qq.auto.ControlType
            yield PrivateControl("", kinds.DocumentControl), 0
            for _ in range(275 if root == 774 else 284):
                yield PrivateControl("", kinds.PaneControl), 1

        self.windows.return_value = [(620, False)]
        self.elevation.side_effect = None
        self.elevation.return_value = False
        self.walk.side_effect = document_tree
        self.probe.side_effect = self.real_probe
        self.enterContext(patch.object(diagnostic.qq, "find", return_value=None))
        self.enterContext(patch.object(diagnostic.qq, "warm_up", return_value=False))
        self.enterContext(patch.object(diagnostic.qq_accessibility, "request_accessibility", return_value=False))
        report = diagnostic.collect_report()
        self.assertEqual(report["readiness"], "controls_unavailable")
        self.assertEqual(report["finding"], "conversation_controls_unrecognized")
        self.assertEqual(report["main_window_controls"]["nodes_checked"], 285)
        self.assertEqual(report["renderer_controls"]["nodes_checked"], 276)
        self.assertTrue(report["windows"]["main_in_foreground"])
        self.assertFalse(report["main_window_controls"]["controls"]["root_web_area"])

        self.foreground.side_effect = [620, 910]  # 控件检查结束时用户切走。
        report = diagnostic.collect_report()
        self.assertEqual(report["readiness"], "needs_foreground")
        self.assertFalse(report["windows"]["main_in_foreground"])
        self.assertNotIn("finding", report)

        self.foreground.side_effect = None
        with patch.object(diagnostic, "UIA_NODE_LIMIT", 10):
            self.assertNotIn("finding", diagnostic.collect_report())
        self.elevation.side_effect = lambda pid: pid == 85200630
        self.assertNotIn("finding", diagnostic.collect_report())
        self.no_focus.assert_not_called()
        self.no_click.assert_not_called()

    def test_control_walk_has_a_limit_and_redacts_errors(self):
        with patch.object(diagnostic, "UIA_NODE_LIMIT", 1):
            sample = diagnostic._control_signatures(774)
        self.assertEqual((sample["nodes_checked"], sample["outcome"]), (1, "limited"))
        self.walk.side_effect = OSError("私人界面值")
        sample = diagnostic._control_signatures(774)
        self.assertEqual(sample["outcome"], "read_error")
        self.assertNotIn("私人", json.dumps(sample, ensure_ascii=False))

    def test_cli_reports_failure_and_success_with_same_output_file(self):
        with tempfile.TemporaryDirectory(dir=runtime.TEMP_DIR, prefix="qq-diagnostics-") as folder:
            report_path = Path(folder) / "qq-readiness-report.json"
            out = io.StringIO()
            with patch.object(diagnostic, "REPORT_PATH", report_path), redirect_stdout(out):
                self.assertEqual(diagnostic.main(["--wait-seconds", "0"]), 2)
                self.assertEqual(json.loads(report_path.read_text(encoding="utf-8"))["readiness"],
                                 "controls_unavailable")
                self.probe.return_value = (Mock(NativeWindowHandle=620, content=774), "ready", None)
                self.assertEqual(diagnostic.main(["--wait-seconds", "0"]), 0)
                self.assertEqual(json.loads(report_path.read_text(encoding="utf-8"))["readiness"], "ready")
            self.assertIn("QQ 自检通过", out.getvalue())
            self.assertIn("data\\qq-readiness-report.json", out.getvalue())
            self.assertNotIn(folder, out.getvalue())
