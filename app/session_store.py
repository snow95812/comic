"""会话（Cookie）的提取与本地持久化。"""
import json
import os
from pathlib import Path


def get_app_dir():
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return os.path.join(base, "ComicGrabber")


APP_DIR = get_app_dir()
COOKIE_FILE = os.path.join(APP_DIR, "cookies.json")
SETTINGS_FILE = os.path.join(APP_DIR, "settings.json")


def ensure_dir():
    os.makedirs(APP_DIR, exist_ok=True)


def save_cookies(cookie_dicts):
    """把 Cookie 列表（dict）写入磁盘。"""
    ensure_dir()
    with open(COOKIE_FILE, "w", encoding="utf-8") as f:
        json.dump(cookie_dicts, f, ensure_ascii=False, indent=2)
    return COOKIE_FILE


def load_cookies():
    """读取磁盘上的 Cookie；不存在则返回空列表。"""
    if not os.path.exists(COOKIE_FILE):
        return []
    try:
        with open(COOKIE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (ValueError, OSError):
        return []


def save_settings(settings):
    """保存界面设置，如下载目录和最近输入的资源 ID。"""
    ensure_dir()
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(settings, f, ensure_ascii=False, indent=2)
    return SETTINGS_FILE


def load_settings():
    """读取界面设置；不存在或损坏时返回空字典。"""
    if not os.path.exists(SETTINGS_FILE):
        return {}
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def cookies_to_header(cookie_dicts):
    """把 Cookie 列表拼成请求头用的字符串。"""
    return "; ".join(f"{c['name']}={c['value']}" for c in cookie_dicts if c.get("name"))
