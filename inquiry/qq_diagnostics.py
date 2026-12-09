"""生成单机版 QQ 控件自检报告，不读取控件名称、会话内容或账号。"""

import argparse
import os
import time
from contextlib import redirect_stderr, redirect_stdout

import pywintypes
import win32security
from comtypes import COMError

from lanhost.config import save_json
from . import incidents, isolation, qq, qq_accessibility
from .runtime import DATA_DIR


REPORT_PATH = DATA_DIR / "qq-readiness-report.json"
ACCESS_ERRORS = (COMError, OSError, pywintypes.error)
CONTROL_CLASSES = {
    "conversation_list": "recent-contact-list",
    "chat_header": "chat-header__contact-name",
    "message_editor": "ExEditor-qq-msg-editor",
    "message_list": "chat-msg-area__vlist",
    "send_button": "send-msg",
}
UIA_NODE_LIMIT = 600
UIA_TIME_LIMIT = 2


def _is_elevated(pid: int | None) -> bool | None:
    if not pid:
        return None
    try:
        process = qq.win32api.OpenProcess(qq.win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        try:
            token = win32security.OpenProcessToken(process, qq.win32con.TOKEN_QUERY)
            try:
                return bool(win32security.GetTokenInformation(token, win32security.TokenElevation))
            finally:
                token.Close()
        finally:
            process.Close()
    except (OSError, pywintypes.error):
        return None


def _process_of(hwnd: int | None) -> int | None:
    try:
        return qq.win32process.GetWindowThreadProcessId(hwnd)[1] if hwnd else None
    except (OSError, pywintypes.error):
        return None


def _control_signatures(root):
    """访问控件类型和固定标记，报告只保留布尔值和数量。"""
    if root is None:
        return None
    found = dict.fromkeys(CONTROL_CLASSES, False)
    found.update(document=False, root_web_area=False)
    checked = 0
    outcome = "complete"
    deadline = time.monotonic() + UIA_TIME_LIMIT
    try:
        for control, _ in qq.auto.WalkControl(root, includeTop=True, maxDepth=40):
            if checked == UIA_NODE_LIMIT or time.monotonic() >= deadline:
                outcome = "limited"
                break
            checked += 1
            cls = control.ClassName or ""
            for key, signature in CONTROL_CLASSES.items():
                if signature in cls:
                    found[key] = True
            if control.ControlType == qq.auto.ControlType.DocumentControl:
                found["document"] = True
                found["root_web_area"] |= control.AutomationId == "RootWebArea"
    except ACCESS_ERRORS:
        outcome = "read_error"
    return {"nodes_checked": checked, "outcome": outcome, "controls": found}


def _document_without_conversation_markers(sample):
    if not sample or sample["outcome"] != "complete":
        return False
    controls = sample["controls"]
    return controls["document"] and not any(controls[key] for key in CONTROL_CLASSES)


def collect_report() -> dict:
    """使用正式任务同一套 QQ 检查，额外输出固定字段用于技术支持。"""
    if isolation.ENABLED:
        raise RuntimeError("此诊断只在单机版运行")
    try:
        windows = qq._main_window_handles()
    except ACCESS_ERRORS:
        windows = []
        window, readiness, foreground = None, "probe_error", None
    else:
        try:
            window, readiness, foreground = qq._probe_window_handles(windows, allow_recovery=True)
        except ACCESS_ERRORS:
            window, readiness, foreground = None, "probe_error", None
    # 成功、最小化等结论无需判断前台。只有这些路径才补取报告用的句柄。
    if foreground is None:
        try:
            foreground = qq.win32gui.GetForegroundWindow()
        except ACCESS_ERRORS:
            foreground = None

    visible = [hwnd for hwnd, minimized in windows if not minimized]
    hwnd = foreground if foreground in visible else next(iter(visible), None)
    if window is not None:
        hwnd = window.NativeWindowHandle

    pid = _process_of(hwnd if hwnd is not None else next((candidate for candidate, _ in windows), None))
    foreground_pid = _process_of(foreground)
    qq_elevated = _is_elevated(pid)
    diagnostic_elevated = _is_elevated(os.getpid())
    version = incidents._version(qq.exe_of(pid)) if pid else None
    if not version:
        version = incidents._qq_version(int(time.monotonic() // 15))

    top = qq._uia_control(hwnd) if hwnd is not None else None
    renderer_windows = qq_accessibility.renderer_handles(hwnd) if hwnd is not None else ()
    renderer = getattr(window, "content", None) if window is not None else None
    if renderer is None and renderer_windows:
        renderer = qq._uia_control(renderer_windows[0])

    report = {
        "schema_version": 1,
        "readiness": readiness,
        "qq_version": version,
        "windows": {
            "main_count": len(windows),
            "minimized_count": len(windows) - len(visible),
            "renderer_count": len(renderer_windows),
            "main_in_foreground": hwnd is not None and foreground == hwnd,
            "same_qq_process_in_foreground": pid is not None and foreground_pid == pid,
        },
        "elevation": {
            "qq": qq_elevated,
            "diagnostic": diagnostic_elevated,
            "mismatch": qq_elevated != diagnostic_elevated
            if qq_elevated is not None and diagnostic_elevated is not None else None,
        },
        "main_window_controls": _control_signatures(top),
        "renderer_controls": _control_signatures(renderer),
    }
    if (readiness in {"controls_unavailable", "messages_unavailable"}
            and report["windows"]["main_in_foreground"] and report["elevation"]["mismatch"] is False
            and _document_without_conversation_markers(report["main_window_controls"])
            and (not renderer_windows or (len(renderer_windows) == 1
                 and _document_without_conversation_markers(report["renderer_controls"])))):
        report["finding"] = "conversation_controls_unrecognized"
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="单机版 QQ 只读检查")
    parser.add_argument("--wait-seconds", type=int, default=12, help="自检前留给用户切到 QQ 的秒数")
    args = parser.parse_args(argv)
    if not 0 <= args.wait_seconds <= 60:
        parser.error("等待时间应在 0 到 60 秒之间")
    if args.wait_seconds:
        print(f"请在 {args.wait_seconds} 秒内把 QQ 主窗口切到前台，打开「消息」页并保持前台。", flush=True)
        time.sleep(args.wait_seconds)
    try:
        qq.auto.Logger.SetLogFile("")
        with redirect_stdout(None), redirect_stderr(None):
            report = collect_report()
        save_json(REPORT_PATH, report)
    except (OSError, RuntimeError):
        print("QQ 自检未能生成报告。请确认单机版目录有写入权限，再重试。")
        return 1

    readiness = report["readiness"]
    if readiness == "ready":
        print("QQ 自检通过，已读到会话列表。")
    elif report.get("finding") == "conversation_controls_unrecognized":
        print("QQ 在前台，权限一致。已读到界面，但工作台使用的五类会话控件均未识别。"
              "如果已打开「消息」页，可通过腾讯官方渠道更新 QQ，再做一次只读检查。")
    elif readiness in qq._WINDOW_STATUS:
        print(qq._WINDOW_STATUS[readiness])
    else:
        print("QQ 自检未通过，已记录控件检查结果。")
    if (readiness != "ready" and report["elevation"]["qq"] is True
            and report["elevation"]["diagnostic"] is False):
        print("检测到 QQ 使用了管理员权限。请以普通权限重开 QQ 再自检。")
    print(r"诊断报告保存在程序目录的 data\qq-readiness-report.json。")
    return 0 if readiness == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
