"""生成单机便携版：客户解压到任意位置，双击「启动询价系统.bat」即可使用，无需安装 Python 或依赖。

用法（在开发电脑的项目目录执行，需要联网下载一次 Python 运行包和依赖）：
  .\\.venv\\Scripts\\python.exe -B tools\\build_portable.py
  .\\.venv\\Scripts\\python.exe -B tools\\build_portable.py --wheels D:\\offline\\wheels   # 使用已下载的离线依赖

输出在 dist\\ 下：一个可直接运行的文件夹和同名 zip。包内只含单机所需源码，
不含双机/虚拟机部署工具、测试、文档、.env、settings.toml、数据库或任何登录数据。
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON_VERSION = "3.12.10"
# Python 官方 NuGet 运行包（可整体搬动、不写注册表），与 lanhost/package.py 校验值一致。
PYTHON_URL = f"https://www.nuget.org/api/v2/package/python/{PYTHON_VERSION}"
PYTHON_SHA256 = "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8"
APP_FILES = ("main.py", "settings.example.toml", ".env.example", "requirements.lock.txt")
APP_DIRS = ("inquiry", "ui")
# 单机流程只用到配置读写工具；support、升级、试运行等双机维护模块不进入客户包。
LAN_FILES = ("lanhost/__init__.py", "lanhost/config.py")
SOURCE_SUFFIXES = {".py", ".js", ".css", ".html"}
LAUNCHER = "启动询价系统.bat"
# 打包后逐个导入，确认依赖和源码齐全。
SMOKE_IMPORTS = ("flask", "openai", "playwright.sync_api", "uiautomation", "win32gui", "win32process",
                 "openpyxl", "PIL", "cryptography", "pysqlite3", "dotenv")

LAUNCHER_TEXT = r"""@echo off
setlocal
cd /d "%~dp0"
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONNOUSERSITE=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHONPYCACHEPREFIX=%~dp0.cache\pycache"
if not exist "%~dp0runtime\python.exe" (
  echo Runtime is missing. Please extract the whole zip file first.
  pause
  exit /b 1
)
"%~dp0runtime\python.exe" "%~dp0ui\server.py" %*
if errorlevel 1 pause
"""

README_TEXT = """{app} · 单机便携版

一、使用前准备（只需一次）
1. 电脑上已安装并登录桌面 QQ，打开 QQ 主窗口。
2. Windows 10/11 自带的 Microsoft Edge 浏览器。
3. 一个 IC交易网账号和一个 DeepSeek API 密钥。

二、打开程序
1. 把整个压缩包解压到一个可写的位置，例如 D:\\询价系统 或桌面。不要直接在压缩包里双击运行，也不要放进 C:\\Program Files。
2. 双击「{launcher}」。会出现一个黑色的后台服务窗口（请勿关闭），并自动打开工作台页面。
3. 第一次使用：在「设置」页填写 DeepSeek 密钥并点「保存密钥」；在工作台点「打开 IC交易网登录」，在弹出的专用浏览器里登录。
4. 正式询价前，开启「QQ 前台协助」。确认开始后，将 QQ 主窗口切到前台并打开「消息」页。专用 Edge 如弹出「打开 QQ」，确认打开即可。

三、数据位置
所有数据都在本文件夹内：data\\（数据库、日志、报告、浏览器登录状态）、settings.toml（设置）、.env（密钥）、名片图片。
备份或换电脑时，关闭程序后复制整个文件夹即可。升级新版本时，把旧文件夹中的 data、settings.toml、.env 和名片图片复制到新文件夹。

四、常见问题
- 双击后窗口一闪而过或提示错误：请截图黑色窗口里的文字联系技术支持。
- 提示「程序目录不可写入」：换到 D 盘或桌面等位置重新解压。
- 日志显示「等待 QQ 协助」：按日志上方的提示恢复 QQ 窗口或打开「消息」页。本轮会自动继续，也可点「安全停止」。
- Windows 提示「已保护你的电脑」：点「更多信息」→「仍要运行」。

版本：{version}
"""


def log(text):
    print(text, flush=True)


def git_version():
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                                text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True,
                               text=True, check=True).stdout.strip()
        return commit + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def app_name():
    match = re.search(r'^APP_NAME\s*=\s*"([^"]+)"', (ROOT / "ui/server.py").read_text(encoding="utf-8"), re.M)
    return match.group(1) if match else "智能询价系统"


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def python_package(cache):
    """下载并校验 Python 官方 NuGet 运行包；已缓存且校验通过时直接复用。"""
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / f"python.{PYTHON_VERSION}.nupkg"
    for folder in (ROOT / "offline", ROOT / "data/lan/installers"):
        local = folder / target.name
        if not target.exists() and local.is_file():
            shutil.copy2(local, target)
    if not target.exists():
        log(f"下载 Python {PYTHON_VERSION} 运行包…")
        partial = target.with_suffix(".part")
        with urllib.request.urlopen(PYTHON_URL, timeout=120) as response, open(partial, "wb") as out:
            shutil.copyfileobj(response, out)
        partial.replace(target)
    if sha256(target) != PYTHON_SHA256:
        target.unlink()
        raise SystemExit("Python 运行包校验失败，已删除，请重新运行")
    return target


def extract_python(package, runtime):
    with zipfile.ZipFile(package) as archive:
        for item in archive.infolist():
            if not item.filename.startswith("tools/") or item.is_dir():
                continue
            relative = Path(item.filename[len("tools/"):])
            if relative.is_absolute() or ".." in relative.parts:
                raise SystemExit("Python 运行包内路径异常：" + item.filename)
            destination = runtime / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as source, open(destination, "wb") as out:
                shutil.copyfileobj(source, out)
    if not (runtime / "python.exe").is_file():
        raise SystemExit("Python 运行包结构不符合预期")


def clean_env():
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV")}
    temp = ROOT / ".cache/tmp"
    temp.mkdir(parents=True, exist_ok=True)
    env.update(PYTHONNOUSERSITE="1", PIP_CACHE_DIR=str(ROOT / ".cache/pip"), TEMP=str(temp), TMP=str(temp),
               PYTHONIOENCODING="utf-8", PIP_DISABLE_PIP_VERSION_CHECK="1")
    return env


def run(python, *args, env):
    subprocess.run([str(python), *args], check=True, env=env, cwd=ROOT)


def install_dependencies(runtime, wheels, env):
    python = runtime / "python.exe"
    if subprocess.run([str(python), "-m", "pip", "--version"], env=env, capture_output=True).returncode:
        log("初始化 pip…")
        run(python, "-m", "ensurepip", "--default-pip", env=env)
    command = ["-m", "pip", "install", "--no-warn-script-location", "--no-compile",
               "-r", str(ROOT / "requirements.lock.txt")]
    if wheels:
        command[3:3] = ["--no-index", "--find-links", str(wheels)]
    log("安装锁定版本的依赖…")
    run(python, *command, env=env)
    # Scripts 下的 exe 写死了打包电脑的路径，搬到客户电脑后不可用，单机版也用不到。
    shutil.rmtree(runtime / "Scripts", ignore_errors=True)


def copy_application(target):
    files = [ROOT / name for name in APP_FILES] + [ROOT / name for name in LAN_FILES]
    for folder in APP_DIRS:
        files += [p for p in sorted((ROOT / folder).rglob("*")) if p.is_file()
                  and p.suffix.lower() in SOURCE_SUFFIXES and "__pycache__" not in p.parts]
    for source in files:
        destination = target / source.relative_to(ROOT)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    return len(files)


def remove_pycache(folder):
    for cache in list(folder.rglob("__pycache__")):
        shutil.rmtree(cache, ignore_errors=True)


def smoke_test(target, env):
    """在打包目录内用包内解释器导入全部依赖和单机模块，不启动界面、不连接 QQ。"""
    code = ("import importlib,sys,pathlib;"
            "root=pathlib.Path(sys.argv[1]);sys.path.insert(0,str(root));"
            f"[importlib.import_module(m) for m in {SMOKE_IMPORTS!r}];"
            "import inquiry.runtime as r;assert r.is_portable() and r.ROOT==root.resolve();"
            "mods=[p.stem for p in (root/'inquiry').glob('*.py') if p.stem!='__init__'];"
            "[importlib.import_module('inquiry.'+m) for m in mods];"
            "import ui.server;"
            "from playwright.sync_api import sync_playwright;"
            "p=sync_playwright().start();p.stop();"
            "print('smoke-ok',sys.version.split()[0],len(mods))")
    env = dict(env, PYTHONPYCACHEPREFIX=str(ROOT / ".cache/pycache-smoke"))
    result = subprocess.run([str(target / "runtime/python.exe"), "-B", "-c", code, str(target)], env=env,
                            cwd=target, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode or "smoke-ok" not in result.stdout:
        raise SystemExit("便携包自检失败：\n" + result.stdout + result.stderr)
    log("自检通过：" + result.stdout.strip())
    # 自检会生成 data/ 与 .cache/，客户包应从空数据开始。
    for name in ("data", ".cache"):
        shutil.rmtree(target / name, ignore_errors=True)


def make_zip(folder, archive):
    partial = archive.with_suffix(".part")
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                z.write(path, (Path(folder.name) / path.relative_to(folder)).as_posix())
    partial.replace(archive)


def build(output, wheels=None, force=False, skip_zip=False):
    version = git_version()
    stamp = datetime.datetime.now().strftime("%Y%m%d")
    name = f"{app_name()}-单机版-{stamp}-{version}"
    output.mkdir(parents=True, exist_ok=True)
    target = output / name
    if target.exists():
        if not force:
            raise SystemExit(f"输出目录已存在：{target}（加 --force 覆盖）")
        shutil.rmtree(target)
    env = clean_env()
    package = python_package(ROOT / ".cache/portable")
    log(f"生成 {target}")
    extract_python(package, target / "runtime")
    install_dependencies(target / "runtime", wheels, env)
    count = copy_application(target)
    remove_pycache(target)
    (target / "portable.json").write_text(json.dumps({
        "app": app_name(), "edition": "single", "version": version, "python": PYTHON_VERSION,
        "built_at": datetime.datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    (target / LAUNCHER).write_bytes(LAUNCHER_TEXT.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii"))
    (target / "使用说明.txt").write_text(README_TEXT.format(app=app_name(), launcher=LAUNCHER, version=version),
                                     encoding="utf-8-sig")
    smoke_test(target, env)
    remove_pycache(target)
    result = {"folder": str(target), "files": count, "version": version}
    if not skip_zip:
        archive = output / (name + ".zip")
        log("压缩…")
        make_zip(target, archive)
        result.update(zip=str(archive), bytes=archive.stat().st_size)
    return result


def main():
    parser = argparse.ArgumentParser(description="生成单机便携版")
    parser.add_argument("--output", type=Path, default=ROOT / "dist", help="输出目录，默认项目下的 dist")
    parser.add_argument("--wheels", type=Path, help="离线依赖目录；不指定时联网安装锁定版本")
    parser.add_argument("--force", action="store_true", help="覆盖同名输出目录")
    parser.add_argument("--no-zip", action="store_true", help="只生成文件夹")
    args = parser.parse_args()
    print(json.dumps(build(args.output.resolve(), args.wheels, args.force, args.no_zip), ensure_ascii=False))


if __name__ == "__main__":
    sys.exit(main())
