"""通过 Windows 无障碍接口只读定位 QQ 的网页渲染窗口。"""

import ctypes
from ctypes import wintypes
import threading
import time

from comtypes import COMError, CoInitialize, CoUninitialize, GUID, IUnknown
import win32con
import win32gui
import win32process

_QQ_WINDOW_CLASS = "Chrome_WidgetWin_1"
_RENDERER_CLASS = "Chrome_RenderWidgetHostHWND"
_OBJID_CLIENT = 0xFFFFFFFC
_IID_IACCESSIBLE = GUID("{618736E0-3C3D-11CF-810C-00AA00389B71}")
_MAX_RENDERERS = 4
_REQUEST_WAIT = 0.5
_REQUEST_INTERVAL = 15.0
_request_lock = threading.Lock()
_last_request = float("-inf")


def _qq_pid(hwnd: int) -> int | None:
    from .qq import exe_of

    try:
        if (not hwnd or win32gui.GetClassName(hwnd) != _QQ_WINDOW_CLASS
                or not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd)
                or win32gui.GetAncestor(hwnd, win32con.GA_ROOT) != hwnd):
            return None
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid and exe_of(pid).lower().endswith("\\qq.exe"):
            return pid
    except (OSError, win32gui.error):
        pass
    return None


def _is_renderer(child: int, owner: int, pid: int) -> bool:
    try:
        return (win32gui.GetClassName(child) == _RENDERER_CLASS
                and win32gui.IsWindowVisible(child)
                and win32gui.GetAncestor(child, win32con.GA_ROOT) == owner
                and win32process.GetWindowThreadProcessId(child)[1] == pid)
    except (OSError, win32gui.error):
        return False


def _renderer_handles(hwnd: int, pid: int) -> tuple[int, ...]:
    matches = []

    def check(child, _):
        if len(matches) < _MAX_RENDERERS and _is_renderer(child, hwnd, pid):
            matches.append(child)
        return True

    try:
        win32gui.EnumChildWindows(hwnd, check, None)
    except (OSError, win32gui.error):
        return ()
    return tuple(matches)


def renderer_handles(hwnd: int) -> tuple[int, ...]:
    """返回同一 QQ 顶层窗口、同一进程中可见的渲染窗口。"""
    pid = _qq_pid(hwnd)
    return _renderer_handles(hwnd, pid) if pid is not None else ()


def _request_client_accessibility(hwnd: int) -> bool:
    """请求渲染器自己的 MSAA 对象，不读取窗口文字或聊天内容。"""
    oleacc = ctypes.WinDLL("oleacc.dll")
    accessible_object = oleacc.AccessibleObjectFromWindow
    pointer = ctypes.POINTER(IUnknown)
    accessible_object.argtypes = [
        wintypes.HWND, wintypes.DWORD, ctypes.POINTER(GUID), ctypes.POINTER(pointer),
    ]
    accessible_object.restype = ctypes.c_long
    obj = pointer()
    # obj 在这个函数返回时释放，仍处在调用线程的 COM 初始化范围内。
    result = accessible_object(hwnd, _OBJID_CLIENT, ctypes.byref(_IID_IACCESSIBLE), ctypes.byref(obj))
    return result >= 0 and bool(obj)


def _wake_renderers(hwnd: int, pid: int) -> bool:
    CoInitialize()
    try:
        requested = False
        for child in _renderer_handles(hwnd, pid):
            if win32gui.GetForegroundWindow() != hwnd or _qq_pid(hwnd) != pid:
                break
            if _is_renderer(child, hwnd, pid) and _request_client_accessibility(child):
                requested = True
        return requested
    finally:
        CoUninitialize()


def request_accessibility(hwnd: int) -> bool:
    """只在 QQ 仍在前台时请求提供控件。返回值仅表示原生请求成功。"""
    global _last_request
    if win32gui.GetForegroundWindow() != hwnd or not _request_lock.acquire(blocking=False):
        return False
    pid = _qq_pid(hwnd)
    now = time.monotonic()
    if pid is None or now - _last_request < _REQUEST_INTERVAL:
        _request_lock.release()
        return False
    _last_request = now
    result = []

    def probe():
        try:
            result.append(_wake_renderers(hwnd, pid))
        except (COMError, OSError, win32gui.error):
            pass
        finally:
            _request_lock.release()

    # MSAA 请求无公开超时参数。只允许一条查询线程，调用方最多等半秒。
    thread = threading.Thread(target=probe, name="qq-accessibility-probe", daemon=True)
    try:
        thread.start()
    except RuntimeError:
        _request_lock.release()
        return False
    thread.join(_REQUEST_WAIT)
    return bool(result and result[0])
