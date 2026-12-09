"""系统专用 Edge 浏览器：独立配置目录（在程序的 data 目录下），开远程调试端口，Playwright 通过 CDP 连接。

浏览器作为独立进程常驻，程序退出后登录状态和窗口都保留，下次直接连上。
"""
import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from .settings import DATA_DIR
from .runtime import CACHE_DIR, DOWNLOAD_DIR, ROOT, require_d_path

CDP_PORT = 9333
CDP_URL = f"http://127.0.0.1:{CDP_PORT}"
PROFILE_DIR = DATA_DIR / "edge_profile"
EDGE_CANDIDATES = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
]


def find_edge() -> Path | None:
    """依次查找注册表 App Paths、常见安装目录和当前用户目录中的 Edge。"""
    candidates = []
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as key:
                    candidates.append(Path(os.path.expandvars(str(winreg.QueryValueEx(key, "")[0]).strip('"'))))
            except OSError:
                continue
    except ImportError:
        pass
    candidates += EDGE_CANDIDATES
    for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if os.environ.get(name):
            candidates.append(Path(os.environ[name]) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    return next((path for path in candidates if path.is_file()), None)


def _edge_arguments(pid: int) -> list[str]:
    """按当前窗口的进程号查一条记录，保留 Windows 对带空格参数的解析。"""
    import win32api
    import win32com.client

    rows = win32com.client.GetObject("winmgmts:").ExecQuery(
        f"SELECT CommandLine FROM Win32_Process WHERE ProcessId={int(pid)} AND Name='msedge.exe'")
    cmd = next((row.CommandLine for row in rows), None)
    return win32api.CommandLineToArgv(cmd) if cmd else []


def _edge_address(hwnd: int) -> str:
    """只读 Edge 原生地址栏，网页内的输入框不作为窗口身份依据。"""
    import uiautomation as auto

    window = auto.ControlFromHandle(hwnd)
    if window is None:
        return ""
    toolbar = window.ToolBarControl(ClassName="EdgeToolbarView", searchDepth=9)
    if not toolbar.Exists(0, 0):
        return ""
    container = toolbar.GetParentControl()
    if container is None or container.ClassName != "TopContainerView":
        return ""
    address = toolbar.EditControl(ClassName="OmniboxViewViews", searchDepth=4)
    if not address.Exists(0, 0) or address.IsOffscreen or address.HasKeyboardFocus:
        return ""
    pattern = address.GetValuePattern()
    return (pattern.Value or "").strip() if pattern else ""


def is_inquiry_window(hwnd: int, result_url: str) -> bool:
    """只认可本安装的工作台窗口，或其专用 Edge 当前显示的这张搜索结果页。"""
    from comtypes import COMError
    import pywintypes
    import win32gui
    import win32process
    from ui import service

    try:
        target = urlsplit(result_url)
        if (target.scheme != "https" or target.netloc not in {"www.ic.net.cn", "ic.net.cn"}
                or not target.path.startswith("/search/")):
            return False
        if (win32gui.GetClassName(hwnd) != "Chrome_WidgetWin_1" or win32gui.IsIconic(hwnd)
                or not win32gui.IsWindowVisible(hwnd)):
            return False
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        args = _edge_arguments(pid)
        profiles = [Path(arg.split("=", 1)[1]) for arg in args if arg.startswith("--user-data-dir=")]
        if profiles == [DATA_DIR / "ui_edge_profile"]:
            # 独立应用窗口没有普通标签栏，用其启动地址、应用窗口标题及本机服务共同确认。
            title = win32gui.GetWindowText(hwnd)
            if title != "天芯智能询价系统" and not title.endswith(" · 天芯智能询价系统"):
                return False
            url = service.existing_url()
            return bool(url and f"--app={url}" in args)
        if profiles != [PROFILE_DIR] or f"--remote-debugging-port={CDP_PORT}" not in args:
            return False
        address = _edge_address(hwnd)
        if "://" not in address:
            address = "https://" + address
        return urlsplit(address)._replace(fragment="") == target._replace(fragment="")
    except (OSError, COMError, pywintypes.error, pywintypes.com_error, ValueError, LookupError):
        return False


def edge_args(profile: Path, cache_name: str) -> list[str]:
    """界面和搜索浏览器均使用 D 盘专用配置、下载、缓存、崩溃目录。"""
    profile = require_d_path(profile)
    cache = require_d_path(CACHE_DIR / cache_name)
    default = profile / "Default"
    default.mkdir(parents=True, exist_ok=True)
    prefs_file = default / "Preferences"
    try:
        prefs = json.loads(prefs_file.read_text(encoding="utf-8")) if prefs_file.exists() else {}
    except ValueError:
        # Edge 异常退出可能留下不完整的配置文件，重写下载目录即可，其余由 Edge 自行恢复。
        prefs = {}
    if not isinstance(prefs, dict):
        prefs = {}
    prefs.setdefault("download", {}).update(default_directory=str(DOWNLOAD_DIR), prompt_for_download=False,
                                              directory_upgrade=True)
    prefs.setdefault("savefile", {})["default_directory"] = str(DOWNLOAD_DIR)
    tmp = prefs_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(prefs, ensure_ascii=False), encoding="utf-8")
    tmp.replace(prefs_file)
    cache.mkdir(parents=True, exist_ok=True)
    crash = require_d_path(DATA_DIR / "crashes")
    crash.mkdir(parents=True, exist_ok=True)
    return [f"--user-data-dir={profile}", f"--disk-cache-dir={cache}", f"--crash-dumps-dir={crash}",
            "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-sync"]


def cdp_alive() -> bool:
    try:
        with urllib.request.urlopen(f"{CDP_URL}/json/version", timeout=2) as r:
            return "Browser" in json.loads(r.read())
    except OSError:
        return False


def launch_edge(url: str = "about:blank") -> None:
    edge = find_edge()
    if edge is None:
        raise RuntimeError("没有找到 Edge 浏览器，请先安装或修复 Microsoft Edge")
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([
        str(edge),
        f"--remote-debugging-port={CDP_PORT}",
        *edge_args(PROFILE_DIR, "edge-search"),
        url,
    ], cwd=ROOT, env=os.environ.copy())
    for _ in range(30):
        if cdp_alive():
            return
        time.sleep(0.5)
    raise RuntimeError("Edge 启动后连不上调试端口；若公司电脑禁用了 Edge 远程调试策略，请联系网络管理员")


def close_stale_tabs() -> None:
    """关掉残留的企点/wpa 跳转页。用调试端口的 HTTP 接口关，不经过 Playwright（挂着确认框的页可能让连接卡住）。"""
    try:
        with urllib.request.urlopen(f"{CDP_URL}/json/list", timeout=3) as r:
            targets = json.loads(r.read())
    except OSError:
        return
    for t in targets:
        if t.get("type") == "page" and any(k in t.get("url", "") for k in ("qidian.qq.com", "wpa.qq.com", "wpa1.qq.com")):
            try:
                urllib.request.urlopen(f"{CDP_URL}/json/close/{t['id']}", timeout=3).close()
            except OSError:
                pass


def connect(pw, url: str = "about:blank"):
    """返回 (browser, context)。浏览器没开就先启动。同一时间只能有一个程序连接（两个 Playwright 同时连会互相卡住）。"""
    if not cdp_alive():
        launch_edge(url)
    close_stale_tabs()
    browser = pw.chromium.connect_over_cdp(CDP_URL, timeout=30000)
    context = browser.contexts[0] if browser.contexts else browser.new_context()
    session = browser.new_browser_cdp_session()
    try:
        session.send("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(DOWNLOAD_DIR)})
        # The dedicated worker must let the selected supplier site reach its local QQ launcher.
        # This applies only to the automation browser and the exact IC site origin.
        from . import isolation
        if isolation.ENABLED and isolation.MODE == "worker":
            context.grant_permissions(["local-network-access"], origin="https://www.ic.net.cn")
    finally:
        session.detach()
    return browser, context
