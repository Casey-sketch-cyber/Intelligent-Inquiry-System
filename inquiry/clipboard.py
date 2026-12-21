"""工作机临时粘贴。只在内存里保留原剪贴板，期间有外部写入就让出所有权。"""
import time
from contextlib import contextmanager

import win32clipboard as win


class ClipboardConflict(RuntimeError):
    """无法安全地借用或还原剪贴板。"""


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


def _snapshot():
    formats = []
    fmt = win.EnumClipboardFormats(0)
    while fmt:
        formats.append(fmt)
        fmt = win.EnumClipboardFormats(fmt)
    saved = []
    for fmt in formats:
        # 文本和位图常有 Windows 自动生成的等价格式。不能把 GDI 句柄当作内存块复制。
        if fmt in (win.CF_OEMTEXT, win.CF_TEXT) and win.CF_UNICODETEXT in formats:
            continue
        if fmt == win.CF_BITMAP and (win.CF_DIB in formats or win.CF_DIBV5 in formats):
            continue
        if fmt == win.CF_UNICODETEXT:
            data = win.GetClipboardData(fmt)
        elif fmt in (win.CF_TEXT, win.CF_OEMTEXT, win.CF_LOCALE, win.CF_DIB, win.CF_DIBV5, win.CF_HDROP) or (
                fmt >= 0xC000 and win.GetClipboardFormatName(fmt) in
                {"HTML Format", "Rich Text Format", "PNG", "Preferred DropEffect", "UniformResourceLocatorW"}):
            data = win.GetGlobalMemory(win.GetClipboardDataHandle(fmt))
        else:
            raise ClipboardConflict("剪贴板含无法安全还原的格式，已保留原内容，请处理后继续")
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
            _sequence()
            saved = _snapshot()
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
