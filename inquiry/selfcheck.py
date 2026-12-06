"""QQ 发送前的只读控件自检和版本状态。"""
import logging
import threading
import time

from . import incidents, qq


CACHE_SECONDS = 6
LABELS = {
    "qq_window": "QQ 主窗口",
    "conversation_list": "会话列表",
    "send_button": "发送按钮",
    "message_list": "聊天记录列表",
    "editor": "输入框",
}
_PANE_CONTROLS = {"send_button", "message_list", "editor"}
_lock = threading.Lock()
_cached = None
_last_open_pane_missing = ()
_logger = logging.getLogger(__name__)


class SelfcheckDeferred(RuntimeError):
    """关键控件缺失，等待工作机 QQ 就绪。"""


def _visible_empty_pane(win, pane_controls):
    try:
        # 已显示的聊天控件优先，防止旧占位控件遮盖真实缺项。
        if any(control.IsOffscreen is not True for control in pane_controls):
            return False
        marker = qq.find(win, "empty-aio")
        if marker is None or marker.IsOffscreen is not False or "empty-aio" not in marker.ClassName.split():
            return False
        bounds = marker.BoundingRectangle
        return bounds.right > bounds.left and bounds.bottom > bounds.top
    except Exception:
        return False


def _missing_controls(win, *, open_pane=False):
    with qq.auto.UIAutomationInitializerInThread():
        if win is None:
            win = qq.passive_main_window()
        if win is None:
            return ["qq_window"], False
        checks = {
            "conversation_list": lambda: qq.find(win, "recent-contact-list"),
            "send_button": lambda: qq.find(win, "send-msg", qq.auto.ControlType.ButtonControl),
            "message_list": lambda: qq.find(win, "chat-msg-area__vlist"),
            "editor": lambda: qq.editor_of(win),
        }
        missing = []
        unreadable = set()
        pane_controls = []
        for control, read in checks.items():
            try:
                found = read()
            except Exception:
                found = None
                unreadable.add(control)
            if found is None:
                missing.append(control)
            elif control in _PANE_CONTROLS:
                pane_controls.append(found)
        pane_missing = _PANE_CONTROLS.intersection(missing)
        if not open_pane and not (_PANE_CONTROLS & unreadable):
            # 优先读取实际的可见空窗格。旧版 QQ 没有占位控件时，才用三个控件均缺失判定。
            if _visible_empty_pane(win, pane_controls) or pane_missing == _PANE_CONTROLS:
                return [control for control in missing if control not in _PANE_CONTROLS], False
        return missing, True


def _probe_controls(win, *, open_pane=False):
    try:
        return _missing_controls(win, open_pane=open_pane)
    except Exception:
        return ["qq_window"], False


def _status_text(missing, pane_checked):
    if missing == ["qq_window"]:
        return "自检缺少 QQ 主窗口，请在工作机登录 QQ 并打开主窗口"
    if missing:
        labels = "、".join(LABELS[control] for control in missing)
        return f"QQ 自检缺少{labels}，请在工作机检查 QQ 界面后重试"
    return "QQ 自检通过" if pane_checked else "QQ 自检通过，会话窗格未检查"


def _probe(win):
    missing, pane_checked = _probe_controls(win)
    try:
        versions = incidents._versions()
    except Exception:
        versions = {}
    return {"ok": not missing, "missing": missing, "pane_checked": pane_checked, "qq_version": versions.get("qq_version"),
            "edge_version": versions.get("edge_version"), "text": _status_text(missing, pane_checked),
            "checked_at": time.time()}


def _record_new_missing(missing, previous):
    for control in missing:
        if control not in previous:
            try:
                incidents.record("uia_control_missing", "qq_controls", severity="warning", extra={"control": control})
            except Exception:
                _logger.warning("无法记录 QQ 自检事件")


def latest() -> dict | None:
    """复制最近结果。查询状态时不访问 QQ，也不等待正在执行的探测。"""
    cached = _cached
    if cached is None:
        return None
    state = cached[1]
    return {**state, "missing": state["missing"].copy()}


def snapshot(*, force=False, win=None) -> dict:
    """使用短缓存或在当前线程只读检查 QQ 界面。"""
    global _cached
    with _lock:
        if not force and win is None and _cached is not None and time.monotonic() < _cached[0]:
            return latest()

        previous = _cached[1]["missing"] if _cached is not None else ()
        state = _probe(win)
        _cached = (time.monotonic() + CACHE_SECONDS, state)
        _record_new_missing(state["missing"], previous)
        return latest()


def require_ready(*, win=None) -> dict:
    state = snapshot(force=True, win=win)
    if not state["ok"]:
        raise SelfcheckDeferred(state["text"])
    return state


def require_open_pane(*, win) -> None:
    """打开会话后严格检查发送所需控件，不改写启动自检状态。"""
    global _last_open_pane_missing
    with _lock:
        missing, pane_checked = _probe_controls(win, open_pane=True)
        previous = _last_open_pane_missing
        _last_open_pane_missing = tuple(missing)
        _record_new_missing(missing, previous)
    if missing:
        raise SelfcheckDeferred(_status_text(missing, pane_checked))
