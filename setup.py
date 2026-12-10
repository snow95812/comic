"""py2app 打包配置：把 GUI 打成 macOS .app。

用法（在项目根目录）：
    ./.venv/bin/python setup.py py2app
产物：dist/ComicGrabber.app
"""
import sys
from pathlib import Path

from setuptools import setup

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT / "app"))

OPTIONS = {
    "argv_emulation": False,
    # 本地兄弟模块（在 app/ 目录下）
    "includes": ["nhentai_api", "downloader", "session_store"],
    # 纯 Python 依赖，显式声明确保 modulegraph 不遗漏
    "packages": [
        "httpx", "httpcore", "anyio", "h2", "hpack", "hyperframe",
        "certifi", "idna", "sniffio", "h11",
    ],
    "plist": {
        "CFBundleName": "ComicGrabber",
        "CFBundleDisplayName": "nhentai 下载器",
        "CFBundleIdentifier": "com.local.comicgrabber",
        "CFBundleVersion": "1.0.0",
        "CFBundleShortVersionString": "1.0.0",
        "NSHighResolutionCapable": True,
    },
}

setup(
    app=["app/main.py"],
    name="ComicGrabber",
    options={"py2app": OPTIONS},
)
