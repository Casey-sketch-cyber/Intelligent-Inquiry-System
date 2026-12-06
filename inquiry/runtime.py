"""在加载第三方库之前，把本程序的运行数据固定到项目目录内。

开发环境和双机部署要求项目位于 D 盘；单机便携版（根目录存在 portable.json）
可以解压到任意盘符，运行数据仍全部留在程序目录下的 data/ 与 .cache/。
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
CACHE_DIR = ROOT / ".cache"
TEMP_DIR = CACHE_DIR / "tmp"
DOWNLOAD_DIR = DATA_DIR / "downloads"
PORTABLE_MARKER = ROOT / "portable.json"


def is_portable() -> bool:
    """单机便携版由打包脚本写入 portable.json，客户电脑不要求 D 盘。"""
    return PORTABLE_MARKER.is_file()


def require_d_path(path: Path) -> Path:
    resolved = path.resolve()
    if is_portable():
        return resolved
    if resolved.drive.upper() != "D:":
        raise RuntimeError(f"项目数据必须保存在 D 盘：{resolved}")
    return resolved


def configure_runtime() -> None:
    require_d_path(ROOT)
    paths = {
        "TEMP": TEMP_DIR, "TMP": TEMP_DIR, "TMPDIR": TEMP_DIR,
        "SQLITE_TMPDIR": TEMP_DIR,
        "PIP_CACHE_DIR": CACHE_DIR / "pip", "XDG_CACHE_HOME": CACHE_DIR,
        "PLAYWRIGHT_BROWSERS_PATH": CACHE_DIR / "playwright",
        "PYTHONPYCACHEPREFIX": CACHE_DIR / "pycache",
    }
    for path in {DATA_DIR, DOWNLOAD_DIR, *paths.values()}:
        try:
            require_d_path(path).mkdir(parents=True, exist_ok=True)
        except PermissionError as exc:
            raise RuntimeError(f"程序目录不可写入：{ROOT}。请把程序解压到 D 盘或桌面等可写位置后再打开") from exc
    for key, path in paths.items():
        os.environ[key] = str(path)
    tempfile.tempdir = str(TEMP_DIR)
    sys.pycache_prefix = str(paths["PYTHONPYCACHEPREFIX"])


configure_runtime()
