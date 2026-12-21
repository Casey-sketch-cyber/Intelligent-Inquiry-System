"""操作桌面版 QQ（QQNT，Electron）：通过 Windows UI Automation 读取界面、发送消息。

QQNT 的网页内容默认不对外暴露控件树；第一次有 UIA 客户端访问时会自动打开，所以先 warm_up() 再读。
控件靠网页里的 class 名定位（UIA 的 ClassName 就是 HTML class）。
"""
import ctypes
import random
import time

import uiautomation as auto
import win32api
import win32con
import win32gui
import win32process

from . import clipboard, incidents
from .history import HistoryReadError, read_history
from .identity import SendUncertainError, SupplierIdentityError, identity_error
from .runtime import DATA_DIR

auto.SetGlobalSearchTimeout(2)
auto.Logger.SetLogFile(str(DATA_DIR / "uiautomation.log"))
FOREGROUND_ASSIST = False


class DesktopDeferred(HistoryReadError):
    """后台能力不足或用户切走；保留进度，绝不夺取焦点。"""


class EditorUnavailable(DesktopDeferred):
    """编辑器控件暂时不可读，等待 QQ 就绪后可重试。"""


class DraftChanged(DesktopDeferred):
    """草稿或剪贴板有冲突，需要人工核对后继续。"""


def require_assisted_foreground(win):
    from . import isolation
    if isolation.ENABLED:
        if not isolation.ensure_qq_foreground(win):
            raise DesktopDeferred("执行电脑中的 QQ 暂未就绪")
        return
    if not FOREGROUND_ASSIST or win32gui.IsIconic(win.NativeWindowHandle) or not activate(win):
        raise DesktopDeferred("此步骤需要 QQ 前台协助；已暂停，未移动鼠标。请开启前台协助并手动打开 QQ")


def exe_of(pid: int) -> str:
    try:
        h = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        return win32process.GetModuleFileNameEx(h, 0)
    except Exception:
        return ""


def qq_windows() -> list:
    return [w for w in auto.GetRootControl().GetChildren() if exe_of(w.ProcessId).lower().endswith("\\qq.exe")]


def _main_window_handles():
    """只枚举可见且尺寸符合 QQ 主窗口的候选句柄。"""
    found = []

    def cb(hwnd, _):
        if (win32gui.GetClassName(hwnd) == "Chrome_WidgetWin_1" and win32gui.GetWindowText(hwnd) == "QQ"
                and win32gui.IsWindowVisible(hwnd)):
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if exe_of(pid).lower().endswith("\\qq.exe"):
                rect = win32gui.GetWindowPlacement(hwnd)[4] if win32gui.IsIconic(hwnd) else win32gui.GetWindowRect(hwnd)
                l, t, r, b = rect
                if r - l >= 400 and b - t >= 300:
                    found.append(hwnd)
        return True

    win32gui.EnumWindows(cb, None)
    return found


def passive_main_window():
    """读取未最小化的 QQ 主窗口，保留没有暴露会话列表的候选供自检。"""
    fallback = None
    for hwnd in _main_window_handles():
        if win32gui.IsIconic(hwnd):
            continue
        try:
            win = auto.ControlFromHandle(hwnd)
            if fallback is None:
                fallback = win
            if find(win, "recent-contact-list") is not None:
                return win
            if warm_up(win, 1) and find(win, "recent-contact-list") is not None:
                return win
        except Exception:
            continue
    return fallback


def main_window():
    """读取具备会话列表的 QQ 主窗口。独立环境可恢复窗口。"""
    for hwnd in _main_window_handles():
        if win32gui.IsIconic(hwnd):
            from . import isolation
            if not isolation.ENABLED or isolation.MANUAL.is_set() or isolation.DRAINING.is_set():
                continue
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win = auto.ControlFromHandle(hwnd)
        if warm_up(win, 3) and find(win, "recent-contact-list") is not None:
            return win
    return None


def find(parent, cls_part: str, control_type=None, depth: int = 40):
    """在 parent 下找 class 名包含 cls_part 的第一个控件，找不到返回 None。"""
    def cmp(c, d):
        return cls_part in c.ClassName and (control_type is None or c.ControlType == control_type)
    ctrl = parent.Control(searchDepth=depth, Compare=cmp)
    return ctrl if ctrl.Exists(0, 0) else None


def find_all(parent, cls_part: str, depth: int = 40) -> list:
    return [c for c, _ in auto.WalkControl(parent, maxDepth=depth) if cls_part in c.ClassName]


def warm_up(win, timeout: float = 6.0) -> bool:
    """触发 Chromium 打开无障碍树，等到网页内容可读为止。"""
    end = time.time() + timeout
    while time.time() < end:
        root = win.DocumentControl(AutomationId="RootWebArea", searchDepth=12)
        if root.Exists(0.5, 0.1) and root.GetFirstChildControl() is not None:
            return True
        time.sleep(0.3)
    return False


def ready_main_window():
    win = main_window()
    if win is None:
        raise DesktopDeferred("请登录 QQ 并打开主窗口（可被其他窗口遮挡，请勿最小化或只留托盘）")
    return win


def activate(win) -> bool:
    """仅检测；即使协助模式也不恢复窗口、不抢前台。"""
    return win32gui.GetForegroundWindow() == win.NativeWindowHandle


def ensure_foreground(win):
    """按键前确认 QQ 在前台，否则按键会打到别的程序里。"""
    require_assisted_foreground(win)


# ---------- 当前会话 ----------

def current_chat_name(win) -> str | None:
    btn = find(win, "chat-header__contact-name")
    return btn.Name.strip() if btn else None


def wait_chat_change(win, before: str | None, timeout: float = 20, cancelled=lambda: False,
                     launch_error=lambda: None, *, same_company=None) -> str | None:
    """等当前会话切到一个新会话，并等名字稳定下来再返回；超时返回 None。

    新会话刚打开时标题先显示对方 QQ 号，过一会儿才变成昵称，所以要等名字连续 1.5 秒不变、
    且不是纯数字（一直是号码的，等 6 秒后也接受）。
    """
    end = time.time() + timeout
    last, since = None, 0.0
    while time.time() < end:
        if cancelled():
            raise DesktopDeferred("已暂停，停止等待 QQ 会话；未发送")
        error = launch_error()
        if error: raise RuntimeError(error)
        name = current_chat_name(win)
        if name and (name != before or same_company):
            if name != last:
                last, since = name, time.time()
            elif time.time() - since >= (6 if name.isdigit() else 1.5):
                if name != before:
                    return name
                # 继续暂停的任务时可能已停在原会话。只凭昵称不能提前认定跳转成功。
                if activate(win):
                    profile = profile_company(win)
                    if (profile and profile.strip() and not identity_error(same_company, name, profile)
                            and current_chat_name(win) == name and activate(win)):
                        return name
        else:
            last, since = None, 0.0
        time.sleep(0.3)
    return None


def profile_company(win) -> str | None:
    """右侧资料卡里的"公司"一栏（企点账号才有）。"""
    card = win.DocumentControl(Name="AIO资料卡", searchDepth=30)
    if not card.Exists(0, 0):
        card = win.DocumentControl(Name="资料卡", searchDepth=30)
        if not card.Exists(0, 0): return None
    controls = [c for c, _ in auto.WalkControl(card, maxDepth=30)]
    texts = [c.Name.strip() for c in controls if c.ControlType == auto.ControlType.TextControl and c.Name.strip()]
    for i, t in enumerate(texts):
        if t == "公司" and i + 1 < len(texts):
            return texts[i + 1]
    if any("company-verify" in c.ClassName for c in controls):
        company = next((text[1:].strip() for text in texts if text.startswith("@") and len(text)>2),None)
        if company: return company
    return None


def verify_supplier(win, company: str, expect_chat: str, *, timeout=4.0, cancelled=lambda: False) -> None:
    """资料卡可能晚于标题加载；只等待缺失资料，不容忍矛盾或会话变化。"""
    deadline = time.monotonic() + timeout
    while True:
        if cancelled():
            raise DesktopDeferred("已暂停身份核对，未发送")
        if current_chat_name(win) != expect_chat:
            raise SupplierIdentityError("会话已变化，已取消发送")
        profile = profile_company(win)
        error = identity_error(company, expect_chat, profile)
        if current_chat_name(win) != expect_chat:
            raise SupplierIdentityError("核对期间会话已变化，已取消发送")
        if not error:
            return
        if profile and profile.strip() or time.monotonic() >= deadline:
            raise SupplierIdentityError(error + "；未发送，请人工核对")
        time.sleep(0.2)


def verify_bound_history(win, name, inquiry_text, anchor_id, sent_at, *, cancelled=lambda: False):
    """回复前验证原询价的消息锚点，避免仅凭同名会话发错收件人。"""
    verify = [m for m in read_messages(win) if m.get("id") == anchor_id and m.get("self")
              and _norm(m.get("text", "")) == _norm(inquiry_text)] if anchor_id else []
    if not verify:
        try:
            read_inquiry_history(win, name, inquiry_text, anchor_id, sent_at, cancelled=cancelled)
        except Exception as e:
            raise DesktopDeferred("暂未确认绑定会话的原询价，请在 QQ 打开对应会话并补收后继续") from e
    if current_chat_name(win) != name:
        raise SupplierIdentityError("核对绑定期间会话变化，未发送")


# ---------- 发送 ----------

def editor_of(win):
    return find(win, "ExEditor-qq-msg-editor")


def _check_stop(cancelled):
    if cancelled():
        raise DesktopDeferred("已停止，未点击发送")


def pause(lo: float, hi: float, cancelled=lambda: False):
    """提交前的等待可随时停止。"""
    remaining = random.uniform(lo, hi)
    while remaining > 0:
        _check_stop(cancelled)
        step = min(remaining, .2)
        time.sleep(step)
        remaining -= step
    _check_stop(cancelled)


def _root_at(x: int, y: int) -> int:
    hwnd = win32gui.WindowFromPoint((x, y))
    return win32gui.GetAncestor(hwnd, win32con.GA_ROOT) if hwnd else 0


def _inside(r, x: int, y: int) -> bool:
    return r.left < x < r.right and r.top < y < r.bottom


def human_click(win, ctrl, before_click=None, cancelled=lambda: False) -> bool:
    """真实移动鼠标到控件上（中心附近随机一点）再点击。

    点击前确认这个位置最上层是 QQ 窗口、控件还在原位（界面刚加载时按钮会挪位置）；
    被别的窗口挡住或一直对不准就不点，返回 False。
    """
    for _ in range(3):
        _check_stop(cancelled)
        require_assisted_foreground(win)
        r = ctrl.BoundingRectangle
        if r.width() <= 0 or r.height() <= 0:
            return False
        x = random.randint(r.left + r.width() // 3, r.right - r.width() // 3)
        y = random.randint(r.top + r.height() // 3, r.bottom - r.height() // 3)
        if _root_at(x, y) != win.NativeWindowHandle:
            return False
        auto.MoveTo(x, y, moveSpeed=random.uniform(1.5, 2.5))
        pause(0.15, 0.35, cancelled)
        require_assisted_foreground(win)
        if _root_at(x, y) == win.NativeWindowHandle and _inside(ctrl.BoundingRectangle, x, y):
            if before_click:
                before_click()
                if not activate(win) or _root_at(x, y) != win.NativeWindowHandle or not _inside(ctrl.BoundingRectangle, x, y):
                    raise DraftChanged("发送按钮或前台窗口发生变化，未点击，请核对 QQ 草稿")
            _check_stop(cancelled)
            auto.Click(x, y)
            return True
    return False


def wait_layout_stable(win, timeout: float = 6, *, cancelled=lambda: False) -> None:
    """会话刚打开时右侧资料栏是后加载的，会把输入框和发送按钮挤到别处；等发送按钮位置连续 1 秒不变。"""
    end = time.time() + timeout
    last, since = None, time.time()
    while time.time() < end:
        _check_stop(cancelled)
        btn = find(win, "send-msg", auto.ControlType.ButtonControl)
        r = btn.BoundingRectangle if btn else None
        cur = (r.left, r.top, r.right, r.bottom) if r else None
        if cur != last:
            last, since = cur, time.time()
        elif cur and time.time() - since >= 1.0:
            return
        time.sleep(0.25)


def _empty_reading(text):
    # QQ 的语音提示可作为伪元素出现在 Chromium 无障碍树，空段落还可附带一个换行。
    # 仅限带空框标记的编辑器，不能对实际正文做 strip 或删掉任意前后缀。
    if not isinstance(text, str):
        return False
    text = _line_endings(text)
    return text in ("", "\n", "按住 Win + Alt，使用语音输入文字", "按住 Win + Alt，使用语音输入文字\n")


def editor_readings(editor, *, diagnostic=False):
    """优先读取完整文本范围。诊断可另取控件值对照，不能据片段放行不一致的正文。"""
    parts = []
    for control, _ in auto.WalkControl(editor, maxDepth=10):
        if control.ControlType == auto.ControlType.ImageControl:
            raise DraftChanged("文字草稿中含图片，已保留，请核对后继续")
        if control.ControlType == auto.ControlType.TextControl and control.Name:
            parts.append(control.Name)
    nodes = "".join(parts)
    marked_empty = "is-empty" in editor.ClassName.split()
    readings = {}
    pattern = editor.GetPattern(auto.PatternId.TextPattern)
    if pattern is not None:
        readings["全文"] = pattern.DocumentRange.GetText(-1)
    if diagnostic or marked_empty or not readings:
        value = editor.GetPattern(auto.PatternId.ValuePattern)
        if value is not None:
            readings["控件值"] = value.Value
    readings["文字节点"] = nodes
    if marked_empty and not all(_empty_reading(text) for text in readings.values()):
        raise DraftChanged("QQ 输入框标记为空，但仍读到内容，请核对草稿")
    return readings


def editor_text(editor) -> str:
    """仅使用首选读数核验，保留数量、型号中的空白。"""
    return next(iter(editor_readings(editor).values()))


def _editor_empty(editor):
    return (editor is not None and "is-empty" in editor.ClassName.split()
            and _empty_reading(editor_text(editor)) and "is-empty" in editor.ClassName.split())


def _line_endings(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def draft_difference(expected, actual):
    """只报告差异类别与长度，不记录正文、会话名或剪贴板内容。"""
    if not isinstance(actual, str):
        return "无法读取"
    expected, actual = _line_endings(expected), _line_endings(actual)
    if actual == expected:
        return "一致"
    if not actual:
        kind = "未读到正文"
    elif actual == expected + "\n":
        kind = "末尾多一个换行"
    elif actual == expected * 2:
        kind = "正文重复"
    elif actual.startswith(expected):
        kind = "末尾多出内容"
    elif actual.endswith(expected):
        kind = "开头多出内容"
    elif expected.startswith(actual):
        kind = "只读到开头"
    elif actual.replace("\n", "") == expected.replace("\n", ""):
        kind = "换行位置不同"
    elif actual.split() == expected.split():
        kind = "空白字符不同"
    else:
        kind = "内容不同"
    return f"{kind}，应有{len(expected)}字，读到{len(actual)}字"


def _draft_mismatch(stage, expected, actual):
    return DraftChanged(f"【T37·{stage}】QQ 输入框与确认的正文不一致（{draft_difference(expected, actual)}）。"
                        "未发送，已保留草稿。请在工作机运行补丁中的第 3 项核对")


def _verify_draft(win, expect_chat, text, *, clipboard_version=None, require_focus=False, stage="提交前"):
    """提交前重新定位输入框。text 为 None 时只允许一张名片且没有任何文字。"""
    try:
        editor = editor_of(win)
        if editor is None or "is-empty" in editor.ClassName:
            raise DraftChanged("QQ 输入框已变化或无法读取，请检查草稿后继续")
        if text is None:
            controls = [c for c, _ in auto.WalkControl(editor, maxDepth=10)]
            images = sum(c.ControlType == auto.ControlType.ImageControl for c in controls)
            if images != 1 or any(c.ControlType == auto.ControlType.TextControl and c.Name for c in controls):
                raise DraftChanged("无法确认输入框中只有名片，请检查 QQ 草稿")
        else:
            actual = editor_text(editor)
            if not text or _line_endings(actual) != _line_endings(text):
                raise _draft_mismatch(stage, text, actual)
        if current_chat_name(win) != expect_chat:
            raise DraftChanged("核对草稿期间会话已切换，请检查 QQ 后继续")
        if require_focus and (not _editor_focused(editor) or not activate(win)):
            raise DraftChanged("文字输入后焦点已变化，未点击发送，请检查 QQ 草稿")
        if clipboard_version is not None:
            clipboard.check(clipboard_version)
    except clipboard.ClipboardConflict as exc:
        raise DraftChanged(str(exc)) from exc
    except DraftChanged:
        raise
    except Exception as exc:
        raise DraftChanged("未能读取完整的 QQ 草稿，请核对后继续") from exc


def _editor_focused(editor):
    if editor.HasKeyboardFocus:
        return True
    focused = auto.GetFocusedControl()
    for _ in range(10):
        if focused is None:
            break
        if auto.ControlsAreSame(focused, editor):
            return True
        focused = focused.GetParentControl()
    return False


def _norm(s: str) -> str:
    return "".join(s.split())


def _ready_editor(win, expect_chat: str):
    ensure_foreground(win)
    name = current_chat_name(win)
    if name != expect_chat:
        raise DraftChanged("QQ 会话已切换，已取消发送，请核对后继续")
    editor = editor_of(win)
    if editor is None:
        incidents.record("uia_control_missing", "qq_controls", severity="warning", extra={"control": "editor"})
        raise EditorUnavailable("找不到 QQ 输入框")
    return editor


def _focus_editor(win, editor, cancelled=lambda: False):
    if not human_click(win, editor, cancelled=cancelled):
        raise DesktopDeferred("QQ 输入框被遮挡，等待前台协助")
    pause(0.4, 1.0, cancelled)


def _require_paste_target(win, expect_chat, *, wait_focus=False, cancelled=lambda: False):
    """刚点击后允许 UIA 稍晚报告焦点，借用剪贴板后不等待、不抢回焦点。"""
    try:
        for attempt in range(5 if wait_focus else 1):
            _check_stop(cancelled)
            if not activate(win):
                raise DraftChanged("QQ 已离开前台，未粘贴。请关闭遮挡窗口后继续")
            editor = editor_of(win)
            if editor is None:
                raise DraftChanged("未找到 QQ 输入框，未粘贴。请打开会话后继续")
            if not _editor_empty(editor):
                raise DraftChanged("QQ 输入框未确认清空，未粘贴。请核对草稿后继续")
            if current_chat_name(win) != expect_chat:
                raise DraftChanged("QQ 会话已切换，未粘贴。请核对收件人后继续")
            if _editor_focused(editor):
                if not activate(win):
                    raise DraftChanged("QQ 已离开前台，未粘贴。请关闭遮挡窗口后继续")
                return editor
            if wait_focus and attempt < 4:
                time.sleep(.15)
        raise DraftChanged("QQ 输入框未获得焦点，未粘贴。请点击输入框并检查弹窗后继续")
    except DesktopDeferred:
        raise
    except Exception as exc:
        raise DraftChanged("无法确认 QQ 输入框为空且已获得焦点，未粘贴") from exc


def _single_line(text):
    return bool(text) and not any(ord(ch) < 32 or 0x7f <= ord(ch) <= 0x9f or ch in "\u2028\u2029" for ch in text)


def _unicode_events(text):
    """整段编码为字面字符，不解析 {Enter} 等宏，也不借用回车键输入换行。"""
    if not _single_line(text):
        return None
    flags = auto.KeyboardEventFlag
    units = memoryview(text.encode("utf-16-le")).cast("H")
    events = [auto.KeyboardInput(0, unit, flags.KeyUnicode | up)
              for unit in units for up in (flags.KeyDown, flags.KeyUp)]
    return (auto.INPUT * len(events))(*events)


def _send_unicode_events(events):
    # 依赖的 SendInput 包装器会逐个调用并只返回最后一个结果。一次提交才能核对总数。
    return ctypes.windll.user32.SendInput(len(events), events, ctypes.sizeof(auto.INPUT))


def _type_without_clipboard(win, expect_chat, text, company, cancelled):
    """仅在配对工作机执行。输入一次，失败留给人工核对，不读写剪贴板或序号。"""
    from . import isolation
    if not isolation.ENABLED or isolation.MODE != "worker":
        raise DesktopDeferred("直接输入仅适用于配对的 QQ 工作机")
    try:
        events = _unicode_events(text)
        verify_supplier(win, company, expect_chat, cancelled=cancelled)
        editor = _require_paste_target(win, expect_chat, cancelled=cancelled)
        # 多行文字只能交给可写控件整段设置，禁止模拟 Enter 或修改原文。
        value = editor.GetPattern(auto.PatternId.ValuePattern) if events is None else None
        if events is None and (value is None or value.IsReadOnly or not _empty_reading(value.Value)):
            raise DraftChanged("此正文需粘贴，" + clipboard.UnsupportedFormat.hint)
        isolation.check_sending()
        if isolation.MANUAL.is_set() or isolation.DRAINING.is_set():
            raise DesktopDeferred("工作机已暂停，未输入文字")
        if (any(win32api.GetAsyncKeyState(key) & 0x8000 for key in
                (win32con.VK_SHIFT, win32con.VK_CONTROL, win32con.VK_MENU, win32con.VK_LWIN, win32con.VK_RWIN))
                or not _editor_focused(editor) or not activate(win)):
            raise DraftChanged("请松开组合键并确认 QQ 输入框仍有焦点，未输入文字")
        _check_stop(cancelled)
        if events is not None:
            if _send_unicode_events(events) != len(events):
                raise DraftChanged("文字输入不完整，未点击发送。请核对 QQ 草稿后继续")
        elif value.SetValue(text) is False:
            raise DraftChanged("QQ 未确认写入，未点击发送。请核对草稿后继续")
    except (DesktopDeferred, SupplierIdentityError):
        raise
    except clipboard.ClipboardConflict as exc:
        raise DraftChanged(str(exc)) from exc
    except Exception as exc:
        raise DraftChanged("无法确认 QQ 文字输入，未点击发送。请核对草稿后继续") from exc


def _wait_for_typed_draft(win, expect_chat, text, cancelled):
    """新输入后仅等空框或原文前缀刷新，连续两次完整一致才继续。不会补输入。"""
    expected = _line_endings(text)
    matched = False
    try:
        for attempt in range(21):
            _check_stop(cancelled)
            editor = editor_of(win)
            if (editor is None or current_chat_name(win) != expect_chat or
                    not _editor_focused(editor) or not activate(win)):
                raise DraftChanged("直接输入后会话或焦点变化，未点击发送。请检查 QQ 草稿")
            # QQ 刚接收按键时，旧空框标记可能和新正文短暂共存。只等标记消失，绝不再次写入。
            if "is-empty" in editor.ClassName.split():
                if matched:
                    raise DraftChanged("直接输入后 QQ 草稿被清空，未点击发送")
                if attempt == 20:
                    raise DraftChanged("【T37·直接输入后】QQ 输入框仍标记为空，未发送。请检查工作机输入法和草稿")
                time.sleep(.1)
                continue
            actual = _line_endings(editor_text(editor))
            if actual == expected:
                if matched:
                    return
                matched = True
            elif matched or not expected.startswith(actual):
                raise _draft_mismatch("直接输入后", expected, actual)
            if attempt < 20:
                time.sleep(.1)
        if matched:
            raise DraftChanged("【T37·直接输入后】QQ 正文尚未稳定，未发送，请核对草稿")
        raise _draft_mismatch("直接输入后", expected, actual)
    except DesktopDeferred:
        raise
    except Exception as exc:
        raise DraftChanged("直接输入后无法核对 QQ 草稿，未点击发送") from exc


def _paste_and_send(win, expect_chat: str, data, what: str, company: str, *,
                    cancelled=lambda: False, before_send=lambda: None):
    """工作机单行文字直接输入。确实使用粘贴的路径全程保留剪贴板版本检查。"""
    from . import isolation
    isolation.check_sending()
    ensure_foreground(win)
    verify_supplier(win, company, expect_chat, cancelled=cancelled)
    _check_stop(cancelled)
    _require_paste_target(win, expect_chat, wait_focus=True, cancelled=cancelled)

    def paste_keys(version):
        # 读取原剪贴板可能等待其他程序。按键前重新核对当前焦点和版本。
        _require_paste_target(win, expect_chat, cancelled=cancelled)
        _check_stop(cancelled)
        clipboard.check(version)
        auto.SendKeys("{Ctrl}v", waitTime=0.2)

    worker_text = isolation.ENABLED and isolation.MODE == "worker" and isinstance(data, str)
    typed = worker_text and _single_line(data)
    version = None
    if not typed:
        try:
            version = clipboard.paste(data, paste_keys)
        except clipboard.UnsupportedFormat as exc:
            if not worker_text:
                raise DraftChanged(str(exc)) from exc
            # 枚举格式阶段即中止，尚未修改剪贴板。多行只可交给可写控件。
            typed = True
        except clipboard.ClipboardConflict as exc:
            raise DraftChanged(str(exc)) from exc
    if typed:
        _type_without_clipboard(win, expect_chat, data, company, cancelled)
        _wait_for_typed_draft(win, expect_chat, data, cancelled)
    else:
        end = time.time() + 5
        while True:
            _check_stop(cancelled)
            try:
                editor = editor_of(win)
                if editor is not None and "is-empty" not in editor.ClassName:
                    break
            except Exception as exc:
                raise DraftChanged("输入后无法核对 QQ 草稿，未点击发送，请检查后继续") from exc
            if time.time() > end:
                raise DraftChanged(f"输入{what}后输入框仍为空，未发送，请检查 QQ 草稿")
            time.sleep(0.3)
        pause(1.0, 2.5, cancelled)
    _click_send(win, expect_chat, what, company, expected_text=data if isinstance(data, str) else None,
                clipboard_version=version, require_focus=typed, cancelled=cancelled, before_send=before_send)


def _commit_draft(win, company, expect_chat, text, clipboard_version, cancelled, before_send, *, require_focus=False):
    """前台点击和后台调用都在最后一次身份核对、在途登记后复读正文。"""
    from . import isolation
    verify_supplier(win, company, expect_chat, cancelled=cancelled)
    isolation.check_sending()
    _verify_draft(win, expect_chat, text, clipboard_version=clipboard_version, require_focus=require_focus)
    _check_stop(cancelled)
    before_send()
    # 在途记录落盘可能等待写锁，提交前再次检查这段时间内的编辑。
    _verify_draft(win, expect_chat, text, clipboard_version=clipboard_version, require_focus=require_focus)
    _check_stop(cancelled)


def _click_send(win, expect_chat: str, what: str, company: str, *,
                expected_text=None, clipboard_version=None, require_focus=False,
                cancelled=lambda: False, before_send=lambda: None):
    """只点一次并确认结果；不确定时不重发。"""
    from . import isolation
    isolation.check_sending()
    if current_chat_name(win) != expect_chat:
        raise DraftChanged(f"发送{what}前会话被切换，请检查 QQ 草稿")
    wait_layout_stable(win, timeout=3, cancelled=cancelled)
    verify_supplier(win, company, expect_chat, cancelled=cancelled)
    if expected_text is None and what != "图片":
        raise DraftChanged("缺少待核对的原文，已停止发送")
    btn = find(win, "send-msg", auto.ControlType.ButtonControl)
    if btn is None:
        incidents.record("uia_control_missing", "qq_controls", severity="warning", extra={"control": "send_button"})
        raise DraftChanged("找不到 QQ 发送按钮，未发送，请核对草稿后继续")

    def verify():
        _commit_draft(win, company, expect_chat, expected_text, clipboard_version, cancelled, before_send,
                      require_focus=require_focus)

    try:
        if not human_click(win, btn, before_click=verify, cancelled=cancelled):
            # find 返回通用 Control，不提供 ButtonControl.GetInvokePattern。
            try:
                btn = find(win, "send-msg", auto.ControlType.ButtonControl)
                invoke = btn.GetPattern(auto.PatternId.InvokePattern) if btn else None
            except Exception as exc:
                raise DraftChanged("无法读取 QQ 发送按钮，未发送，请核对草稿后继续") from exc
            if invoke is None:
                raise DraftChanged("QQ 发送按钮被遮挡且不支持控件调用，未发送，请检查弹窗后继续")
            verify()
            if invoke.Invoke() is False:
                raise SendUncertainError("QQ 未确认按钮调用，请核对发送结果")
    except (SupplierIdentityError, DesktopDeferred):
        raise
    except Exception as e:
        raise SendUncertainError("点击发送时发生异常，结果待核实，不能自动重发") from e
    _confirm_submit(win, expect_chat, what)


def _confirm_submit(win, expect_chat, what):
    """提交后只读核验。控件重绘、空标记与正文不同步均不能触发第二次发送。"""
    for _ in range(10):
        time.sleep(.25)
        try:
            if current_chat_name(win) != expect_chat:
                raise SendUncertainError("提交后会话发生变化，请人工核对发送结果，不自动重发")
            empty = _editor_empty(editor_of(win))
            if current_chat_name(win) != expect_chat:
                raise SendUncertainError("读取输入框期间会话发生变化，请人工核对发送结果，不自动重发")
            if empty:
                return
        except SendUncertainError:
            raise
        except Exception:
            # 重绘期间旧控件可能失效，下轮重新查找。
            continue
    raise SendUncertainError(f"已提交但未确认输入框清空，请核实 QQ 中的{what}，不自动重发")


def _prepare_background(win, expect_chat, text, cancelled):
    """只填写确认过的空输入框。QQ 重绘后使用当前会话中的发送按钮。"""
    try:
        editor = editor_of(win)
        if editor is None or current_chat_name(win) != expect_chat:
            raise DraftChanged("QQ 输入框或会话已变化，暂不发送")
        if "is-empty" in editor.ClassName:
            value = editor.GetPattern(auto.PatternId.ValuePattern)
            if value is None or value.IsReadOnly or not _empty_reading(value.Value) or not _editor_empty(editor):
                raise DraftChanged("QQ 输入框已有内容或无法写入，已保留草稿，请核对后继续")
            _check_stop(cancelled)
            if value.SetValue(text) is False:
                raise DraftChanged("QQ 未确认写入，请检查草稿后手动继续")
        btn = find(win, "send-msg", auto.ControlType.ButtonControl)
        invoke = btn.GetPattern(auto.PatternId.InvokePattern) if btn else None
        if invoke is None:
            raise DraftChanged("QQ 发送按钮已变化，未发送，请核对草稿后继续")
        return invoke
    except DesktopDeferred:
        raise
    except Exception as exc:
        raise DraftChanged("无法确认 QQ 输入框状态，未发送，请核对草稿后继续") from exc


def send_text(win, text: str, expect_chat: str, *, company: str,
              cancelled=lambda: False, before_send=lambda: None) -> None:
    """优先通过控件发送。只允许填写空输入框或提交与原文一致的草稿。"""
    from . import isolation
    isolation.check_sending()
    verify_supplier(win, company, expect_chat, cancelled=cancelled)
    editor = editor_of(win)
    if editor is None:
        raise EditorUnavailable("QQ 输入框暂不可读")
    # QQ 网页编辑器可能提供 ValuePattern 但设置后未触发编辑事件。单行在专用工作机走实际输入。
    direct = isolation.ENABLED and isolation.MODE == "worker" and _single_line(text)
    value, invoke = None, None
    if not direct:
        try:
            value = editor.GetPattern(auto.PatternId.ValuePattern)
            btn = find(win, "send-msg", auto.ControlType.ButtonControl)
            invoke = btn.GetPattern(auto.PatternId.InvokePattern) if btn else None
        except Exception:
            value, invoke = None, None
    if value is not None and invoke is not None and not value.IsReadOnly:
        verify_supplier(win, company, expect_chat, cancelled=cancelled)
        _check_stop(cancelled)
        invoke = _prepare_background(win, expect_chat, text, cancelled)
        _commit_draft(win, company, expect_chat, text, None, cancelled, before_send)
        try:
            if invoke.Invoke() is False:
                raise SendUncertainError("QQ 未确认按钮调用，请核对发送结果")
        except Exception as e:
            raise SendUncertainError("后台发送结果待核实，不能自动重发") from e
        return _confirm_submit(win, expect_chat, "文字")
    require_assisted_foreground(win)
    editor = _ready_editor(win, expect_chat)
    pause(0.8, 2.0, cancelled)
    wait_layout_stable(win, cancelled=cancelled)
    editor = _ready_editor(win, expect_chat)
    if "is-empty" not in editor.ClassName:
        _verify_draft(win, expect_chat, text, stage="已有草稿")
        _click_send(win, expect_chat, "文字", company, expected_text=text,
                    cancelled=cancelled, before_send=before_send)
        return
    _focus_editor(win, editor, cancelled)
    _paste_and_send(win, expect_chat, text, "文字", company,
                    cancelled=cancelled, before_send=before_send)


def _image_dib(path: str) -> bytes:
    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    with Image.open(path) as image:
        image.convert("RGB").save(buf, "BMP")
    return buf.getvalue()[14:]  # 去掉 BMP 文件头就是 CF_DIB


def send_image(win, path: str, expect_chat: str, *, company: str,
               cancelled=lambda: False, before_send=lambda: None) -> None:
    """在当前会话里发送一张图片（粘贴图片再点发送）。"""
    from . import isolation
    isolation.check_sending()
    verify_supplier(win, company, expect_chat, cancelled=cancelled)
    editor = _ready_editor(win, expect_chat)
    if "is-empty" not in editor.ClassName:
        raise DraftChanged("输入框已有内容，未发送名片，请核对后继续")
    pause(1.0, 2.5, cancelled)
    wait_layout_stable(win, cancelled=cancelled)
    editor = _ready_editor(win, expect_chat)
    if not _editor_empty(editor):
        raise DraftChanged("输入框已有内容，未发送名片，请核对后继续")
    _focus_editor(win, editor, cancelled)
    _paste_and_send(win, expect_chat, _image_dib(path), "图片", company,
                    cancelled=cancelled, before_send=before_send)


# ---------- 消息列表 ----------

def read_messages(win) -> list[dict]:
    """当前会话里可见的消息，从上到下：[{"id", "self", "sender", "text"}]。系统灰字提示不算。读不到返回 []。

    结构：ml-item(aid=消息ID) > message > message-container[--self] > avatar-span(name=发送人)
          + message-content__wrapper > ... > message-content > TextControl/ImageControl
    """
    try:
        lst = find(win, "chat-msg-area__vlist")
        if lst is None:
            return []
        out = []
        stamp = ""  # QQ 只在每组消息上方显示一次时间，往下沿用
        for item in find_all(lst, "ml-item", depth=4):
            ts = find(item, "message__timestamp", depth=3)
            if ts is not None:
                stamp = " ".join(c.Name for c, _ in auto.WalkControl(ts, maxDepth=3)
                                 if c.ControlType == auto.ControlType.TextControl and c.Name.strip())
            container = find(item, "message-container", depth=6)
            if container is None:
                continue
            avatar = find(container, "avatar-span", depth=2)
            content = find(container, "message-content", depth=8)
            parts = []
            for c, _ in auto.WalkControl(content or container, maxDepth=20):
                if c.ControlType == auto.ControlType.TextControl and c.Name.strip():
                    parts.append(c.Name.strip())
                elif c.ControlType == auto.ControlType.ImageControl and content is not None:
                    parts.append(f"[{c.Name.strip()}]" if c.Name.strip() else "[图片]")
            out.append({
                "id": item.AutomationId,
                "self": "message-container--self" in container.ClassName,
                "sender": avatar.Name if avatar else "",
                "text": "".join(parts),
                "time": stamp,
            })
        return out
    except Exception:
        return []


def parse_qq_time(s: str) -> float | None:
    try:
        return _parse_qq_time(s)
    except (ValueError, OverflowError, OSError):
        return None


def _parse_qq_time(s: str) -> float | None:
    """把 QQ 聊天里的时间标签（"17:12"、"昨天 17:12"、"10-05 17:12"、"2026-10-05 17:12"）转成时间戳。"""
    import datetime
    import re

    m = re.search(r"(\d{1,2}):(\d{2})", s or "")
    if not m:
        return None
    today = datetime.date.today()
    if "昨天" in s:
        day = today - datetime.timedelta(days=1)
    elif "前天" in s:
        day = today - datetime.timedelta(days=2)
    elif d := re.search(r"(?:(\d{4})[-/年])?(\d{1,2})[-/月](\d{1,2})", s):
        day = datetime.date(int(d.group(1) or today.year), int(d.group(2)), int(d.group(3)))
        if not d.group(1) and day > today:
            day = day.replace(year=day.year - 1)
    elif w := re.search(r"(?:星期|周)([一二三四五六日天])", s):
        target = "一二三四五六日".index(w.group(1).replace("天", "日"))
        day = today - datetime.timedelta(days=(today.weekday() - target) % 7 or 7)
    else:
        day = today
    return datetime.datetime.combine(day, datetime.time(int(m.group(1)), int(m.group(2)))).timestamp()


# ---------- 会话列表 ----------

def recent_contacts(win) -> list[dict]:
    """左侧会话列表里当前可见的会话：名字、时间、摘要、未读数、控件。"""
    if win32gui.IsIconic(win.NativeWindowHandle):
        return []
    lst = find(win, "recent-contact-list")
    if lst is None:
        return []
    bounds=lst.BoundingRectangle
    left,top,right,bottom=win32gui.GetWindowRect(win.NativeWindowHandle)
    out = []
    for item in lst.GetChildren():
        if "recent-contact-item" not in item.ClassName:
            continue
        rect=item.BoundingRectangle
        cx,cy=(rect.left+rect.right)/2,(rect.top+rect.bottom)/2
        # QQ exposes virtual rows beyond the clipped list. They must not be clicked or used as a scroll signature.
        if not (bounds.left<cx<bounds.right and bounds.top<cy<bounds.bottom and left<cx<right and top<cy<bottom):
            continue
        info = find(item, "item__info", depth=6)
        if info is None:
            continue
        texts = info.GetChildren()
        name = texts[0].Name.strip() if texts else ""
        time_ctrl = find(info, "secondary-info", depth=3)
        summary_ctrl = find(info, "summary-main", depth=3)
        badge = find(item, "q-badge-num", depth=8)
        unread = 0
        if badge is not None:
            digits = "".join(c.Name for c, _ in auto.WalkControl(badge, maxDepth=3) if c.Name)
            unread = int("".join(ch for ch in digits if ch.isdigit()) or 1)
        out.append({
            "name": name,
            "time": " ".join(c.Name for c in time_ctrl.GetChildren()) if time_ctrl else "",
            "summary": "".join(c.Name for c in summary_ctrl.GetChildren()) if summary_ctrl else "",
            "unread": unread,
            "control": item,
        })
    return out


def scroll_region(win, class_name: str, direction: str) -> None:
    """优先用 UIA 滚动；不支持时只在已核对的 QQ 区域内滚动鼠标，不发送按键。"""
    region = find(win, class_name)
    if region is None:
        control = {"chat-msg-area__vlist": "message_list", "recent-contact-list": "conversation_list"}.get(class_name)
        incidents.record("uia_control_missing", "qq_controls", severity="warning", extra={"control": control})
        raise HistoryReadError("找不到需要滚动的 QQ 列表")
    try:
        pattern = region.GetPattern(auto.PatternId.ScrollPattern)
        if pattern and pattern.VerticallyScrollable:
            amount = auto.ScrollAmount.SmallDecrement if direction == "up" else auto.ScrollAmount.SmallIncrement
            pattern.Scroll(auto.ScrollAmount.NoAmount, amount, waitTime=0.4)
            return
    except Exception:
        pass
    require_assisted_foreground(win)
    r = region.BoundingRectangle
    x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
    if r.width() <= 0 or r.height() <= 0 or _root_at(x, y) != win.NativeWindowHandle:
        raise HistoryReadError("QQ 列表被遮挡，暂缓读取")
    auto.MoveTo(x, y)
    if _root_at(x, y) != win.NativeWindowHandle:
        raise HistoryReadError("滚动前 QQ 列表被遮挡")
    wheel = auto.WheelUp if direction == "up" else auto.WheelDown
    require_assisted_foreground(win)
    wheel(wheelTimes=2, waitTime=0.4)


def read_inquiry_history(win, name: str, inquiry_text: str, anchor_id: str | None,
                         sent_at: float | None, cancelled=lambda: False):
    def page():
        last = None
        for _ in range(8):
            if cancelled() or current_chat_name(win) != name:
                raise HistoryReadError("读取期间会话变化或收到停止请求")
            current = read_messages(win)
            if current and current == last:
                return current
            last = current
            time.sleep(0.35)
        raise HistoryReadError("QQ 消息仍在加载，稍后重试")

    def scroll(direction):
        if cancelled() or current_chat_name(win) != name:
            raise HistoryReadError("滚动期间会话变化或收到停止请求")
        scroll_region(win, "chat-msg-area__vlist", direction)

    try:
        return read_history(page, scroll, cancelled, inquiry_text, anchor_id, sent_at, parse_qq_time)
    except DesktopDeferred:
        # 不支持后台滚动时，仍保存已确认锚点之后可见的消息，不能谎称完整。
        from .history import HistorySnapshot
        visible = page()
        if anchor_id:
            for i, m in enumerate(visible):
                if m.get("id") == anchor_id and m["self"] and _norm(m["text"]) == _norm(inquiry_text):
                    return HistorySnapshot(visible[i:], anchor_id, complete=False)
        raise


def _click_recent(win, name: str, cancelled=lambda: False) -> bool:
    if current_chat_name(win) == name:
        return True
    for _ in range(3):
        _check_stop(cancelled)
        item = next((c for c in recent_contacts(win) if c["name"] == name), None)
        if item is None:
            return False
        # Invoke 的默认动作在部分 QQ 版本是关闭会话，不能用它切换。
        try:
            select = item["control"].GetPattern(auto.PatternId.SelectionItemPattern)
        except Exception:
            select = None
        if select:
            select.Select()
        else:
            require_assisted_foreground(win)
            if not human_click(win, item["control"], cancelled=cancelled):
                return False
        end = time.time() + 5
        while time.time() < end:
            _check_stop(cancelled)
            if current_chat_name(win) == name:
                return True
            time.sleep(0.3)
    return False


def open_recent(win, name: str, cancelled=lambda: False, max_pages: int = 80) -> bool:
    """在整个最近会话列表里查找，覆盖滚出可见范围的供应商。"""
    if cancelled():
        return False
    if _click_recent(win, name, cancelled):
        return True
    try:
        # 先向上找到列表顶部，再完整向下遍历。以名字序列判断翻页，忽略未读变化。
        for direction in ("up", "down"):
            previous, stable = None, 0
            for _ in range(max_pages):
                if cancelled():
                    return False
                contacts = recent_contacts(win)
                if any(c["name"] == name for c in contacts) and _click_recent(win, name, cancelled):
                    return True
                current = tuple(c["name"] for c in contacts)
                stable = stable + 1 if current == previous else 0
                if stable >= 3:
                    break
                previous = current
                scroll_region(win, "recent-contact-list", direction)
    except Exception:
        return False
    return False
