"""工作机临时粘贴。只在内存里保留原剪贴板，期间有外部写入就让出所有权。"""
import time
from contextlib import contextmanager

import win32clipboard as win


class ClipboardConflict(RuntimeError):
    """无法安全地借用或还原剪贴板。"""


class UnsupportedFormat(ClipboardConflict):
    """仅在枚举格式阶段抛出。尚未读原件、清空剪贴板或调用粘贴。"""

    hint = "已保留工作机剪贴板。请先保存其中的重要内容，再在工作机记事本复制一个普通数字后继续"

    def __init__(self, sequence):
        self.sequence = sequence
        super().__init__(self.hint)


@contextmanager
def _opened():
    for _ in range(10):
        try:
            win.OpenClipboard()
            break
        except win.error:
            time.sleep(.05)
    else:
        raise ClipboardConflict("剪贴板被占用，请检查后再继续")
    try:
        yield
    finally:
        win.CloseClipboard()


def _formats_to_save():
    """持锁检查全部格式，遇到私有格式时不读取任何一种格式的内容。"""
    formats = []
    fmt = win.EnumClipboardFormats(0)
    while fmt:
        formats.append(fmt)
        fmt = win.EnumClipboardFormats(fmt)
    supported = []
    for fmt in formats:
        # 文本和位图常有 Windows 自动生成的等价格式。不能把 GDI 句柄当作内存块复制。
        if fmt in (win.CF_OEMTEXT, win.CF_TEXT) and win.CF_UNICODETEXT in formats:
            continue
        if fmt == win.CF_BITMAP and (win.CF_DIB in formats or win.CF_DIBV5 in formats):
            continue
        if fmt in (win.CF_UNICODETEXT, win.CF_TEXT, win.CF_OEMTEXT, win.CF_LOCALE,
                   win.CF_DIB, win.CF_DIBV5, win.CF_HDROP) or (
                fmt >= 0xC000 and win.GetClipboardFormatName(fmt) in
                {"HTML Format", "Rich Text Format", "PNG", "Preferred DropEffect", "UniformResourceLocatorW"}):
            supported.append(fmt)
        else:
            return None
    return supported


def formats_supported():
    """工作机只读检查只枚举格式，不打开剪贴板数据。"""
    try:
        with _opened():
            return _formats_to_save() is not None
    except (win.error, OSError, TypeError, ValueError) as exc:
        raise ClipboardConflict("无法检查工作机剪贴板格式，请关闭占用剪贴板的程序再试") from exc


def _snapshot(sequence):
    formats = _formats_to_save()
    if formats is None:
        raise UnsupportedFormat(sequence)
    saved = []
    for fmt in formats:
        if fmt == win.CF_UNICODETEXT:
            data = win.GetClipboardData(fmt)
        else:
            data = win.GetGlobalMemory(win.GetClipboardDataHandle(fmt))
        if data is None:
            raise ClipboardConflict("无法保存剪贴板原内容，已暂停粘贴")
        saved.append((fmt, data))
    return saved


def _put(fmt, data):
    if fmt == win.CF_UNICODETEXT:
        win.SetClipboardText(data, fmt)
    else:
        win.SetClipboardData(fmt, data)


def _restore(saved):
    """仅在仍持有剪贴板锁时重试还原。某个格式写入失败也要抢救其他格式。"""
    def attempt(operation, *args):
        for n in range(3):
            try:
                operation(*args)
                return True
            except (win.error, OSError):
                if n < 2:
                    time.sleep(.02)
            except (TypeError, ValueError):
                break
        return False

    if not attempt(win.EmptyClipboard):
        raise ClipboardConflict("无法还原工作机剪贴板，可能仍有临时内容，请检查后继续")
    complete = True
    for fmt, data in saved:
        if not attempt(_put, fmt, data):
            complete = False
    if not complete:
        raise ClipboardConflict("工作机剪贴板未能完整还原，已暂停发送，请检查剪贴板和 QQ 草稿")


def _sequence():
    number = win.GetClipboardSequenceNumber()
    if not number:
        raise ClipboardConflict("无法核验剪贴板版本，已暂停粘贴")
    return number


def check(sequence):
    if _sequence() != sequence:
        raise ClipboardConflict("工作机剪贴板已变化，已保留新内容，未发送")


def paste(data, send_keys):
    """只在按 Ctrl+V 的短时间借用剪贴板。开锁后再次核对版本，禁止覆盖新复制的内容。"""
    fmt = win.CF_UNICODETEXT if isinstance(data, str) else win.CF_DIB
    if fmt == win.CF_UNICODETEXT and "\0" in data:
        raise ClipboardConflict("正文含剪贴板无法保留的字符，请检查后继续")
    try:
        with _opened():
            saved = _snapshot(_sequence())
            win.EmptyClipboard()
            try:
                _put(fmt, data)
                if fmt == win.CF_UNICODETEXT and win.GetClipboardData(fmt) != data:
                    raise ClipboardConflict("剪贴板中的正文不完整，未粘贴")
                version = _sequence()
            except BaseException:
                _restore(saved)
                raise
        try:
            check(version)
            send_keys(version)
        finally:
            with _opened():
                check(version)
                _restore(saved)
                restored = _sequence()
        return restored
    except ClipboardConflict:
        raise
    except (win.error, OSError, TypeError, ValueError) as exc:
        raise ClipboardConflict("剪贴板操作未能确认，请检查工作机剪贴板和 QQ 草稿") from exc
