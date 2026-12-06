"""路径与配置：settings.toml 放可调参数，.env 放密钥。

settings.example.toml 同时作为内置默认值：缺少 settings.toml 或缺少某一项时按示例值运行，
首次启动时自动生成 settings.toml 和 .env，客户无需手工复制文件。
"""
import os
import shutil
import tomllib
import uuid

from dotenv import dotenv_values, load_dotenv

from .runtime import DATA_DIR, ROOT  # noqa: F401  DATA_DIR 供其他模块沿用

ENV_PATH = ROOT / ".env"
ENV_EXAMPLE_PATH = ROOT / ".env.example"
SETTINGS_PATH = ROOT / "settings.toml"
SETTINGS_EXAMPLE_PATH = ROOT / "settings.example.toml"
DEFAULT_BASE_URL = "https://api.deepseek.com"

load_dotenv(ENV_PATH)


def _read_toml(path):
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _merge(base, extra):
    result = {key: dict(value) if isinstance(value, dict) else value for key, value in base.items()}
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def default_settings():
    return _read_toml(SETTINGS_EXAMPLE_PATH)


def load_settings(path=None):
    """读取用户配置，并用示例配置补齐缺少的分组和键。"""
    return _merge(default_settings(), _read_toml(path or SETTINGS_PATH))


def ensure_user_files():
    """首次启动时由示例生成 settings.toml 和 .env；已有文件一律保留。"""
    for target, example in ((SETTINGS_PATH, SETTINGS_EXAMPLE_PATH), (ENV_PATH, ENV_EXAMPLE_PATH)):
        if not target.exists() and example.is_file():
            shutil.copyfile(example, target)


SETTINGS = load_settings()

DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL


def reload_env():
    """重新读取 .env，界面保存密钥后无需重启即可生效。"""
    global DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL
    values = dotenv_values(ENV_PATH) if ENV_PATH.exists() else {}
    for name in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"):
        value = (values.get(name) or "").strip()
        if value:
            os.environ[name] = value
        else:
            os.environ.pop(name, None)
    DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
    DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
    return DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL


def save_deepseek(api_key=None, base_url=None):
    """只改写 .env 中的 DeepSeek 两项，保留其他行；None 表示该项不变。"""
    for value in (api_key, base_url):
        if value is not None and ("\n" in value or "\r" in value):
            raise ValueError("密钥或地址不能包含换行")
    updates = {}
    if api_key is not None:
        updates["DEEPSEEK_API_KEY"] = api_key.strip()
    if base_url is not None:
        base_url = base_url.strip() or DEFAULT_BASE_URL
        if not base_url.startswith(("https://", "http://")):
            raise ValueError("接口地址需以 https:// 开头")
        updates["DEEPSEEK_BASE_URL"] = base_url
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    written = set()
    for index, line in enumerate(lines):
        name = line.split("=", 1)[0].strip()
        if name in updates and not line.lstrip().startswith("#"):
            lines[index] = f"{name}={updates[name]}"
            written.add(name)
    lines += [f"{name}={value}" for name, value in updates.items() if name not in written]
    temporary = ENV_PATH.with_name(f".env.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
        temporary.replace(ENV_PATH)
    finally:
        temporary.unlink(missing_ok=True)
    return reload_env()
