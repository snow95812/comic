# ComicGrabber · nhentai 漫画下载器

一个基于 **Python + PyObjC** 的 macOS 桌面应用，用于从 [nhentai.net](https://nhentai.net) 下载漫画正文页图片。

输入资源 ID 或列表页页码即可下载，界面提供实时文件列表与运行日志，支持暂停 / 继续 / 终止任务。

> 当前版本为 macOS 桌面应用。Windows 11 的跨平台支持正在改造中（详见文末「跨平台计划」）。

---

## 功能特性

- **按资源 ID 下载**：输入单个资源 ID，下载该本子的全部正文页图
- **按列表页批量下载**：输入列表页页码，自动提取该页所有资源 ID 并逐个下载
- **主目录选择**：所有资源统一下载到指定主目录，并自动记住上次选择
- **实时文件列表**：每完成一张图片立即追加一行，无需等待整本结束
- **清晰的运行日志**：按「开始下载 / 下载完成 / 下载失败」记录，过程可见
- **任务控制**：开始下载后按钮切换为「暂停下载」，支持暂停 / 继续 / 终止
- **会话持久化**：通过内置 WebView 完成人机验证后保存 Cookie，后续免验证
- **失败重试**：接口请求最多重试 3 次，单张图片下载失败自动重试
- **DNS 污染绕过**：内置 DoH（DNS over HTTPS）解析，绕过对主站与图片域名的污染
- **分本产出**：每本一个文件夹，附带 `info.txt`、`log.txt`、`error.log`

---

## 界面说明

| 区域 | 说明 |
| --- | --- |
| 下载页 | 列表页页码，填了则按页批量下载该页所有本子 |
| 资源 ID | 单个本子的资源 ID，填了则只下载这一本 |
| 主目录 | 下载根目录，通过「选择目录」按钮指定 |
| 文件列表 | 状态 / 文件 / 文件大小 / 本地路径 / 源地址 / 失败地址 |
| 运行日志 | 实时输出下载进度与错误信息 |

- WebView **默认隐藏**，仅在请求被拦截需要人机验证时自动显示。
- 「保存会话」按钮浮在 WebView 上，验证通过后点击即可保存 Cookie。
- 文件列表与运行日志之间的分隔线可拖动，调整两者高度。

---

## 环境要求

- macOS
- Python 3.9 及以上（已验证 3.9.6）
- 网络可访问 `nhentai.net`（若被 DNS 污染，程序会自动用 DoH 解析）

---

## 安装

```bash
# 创建虚拟环境（复用系统自带 PyObjC，加快安装）
python3 -m venv --system-site-packages .venv

# 安装依赖（网络较慢时可用国内镜像）
.venv/bin/pip install -r requirements.txt
# 或：
# .venv/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
```

依赖（见 [requirements.txt](requirements.txt)）：

- `pyobjc-framework-Cocoa`、`pyobjc-framework-WebKit`：界面与验证 WebView
- `httpx[http2]`：异步下载

---

## 运行

```bash
.venv/bin/python app/main.py
```

---

## 打包（macOS）

使用 `py2app`（配置见 [setup.py](setup.py)）：

```bash
.venv/bin/python setup.py py2app
```

产物：`dist/ComicGrabber.app`

---

## 项目结构

```
comic/
├── app/
│   ├── main.py           # 界面、任务控制、线程调度
│   ├── downloader.py     # 下载核心：命名、落盘、重试、info.txt
│   ├── nhentai_api.py    # 接口封装、重试、DoH 解析
│   └── session_store.py  # Cookie 与界面设置的持久化
├── requirements.txt
├── setup.py              # py2app 打包配置
└── .gitignore
```

---

## 下载产物

下载完成后，主目录下每本一个文件夹：

```
主目录/
└── <title.japanese>/
    ├── 0001.jpg        # 按 num_pages 推导宽度、按 index 编号
    ├── 0002.jpg
    ├── ...
    ├── info.txt        # 标题、页数、源地址、图片地址列表
    ├── log.txt         # 本子下载日志
    └── error.log       # 本子错误日志（无错误时不生成）
```

---

## 常见问题

**1. 接口请求超时 / 连不上**
本机 DNS 可能对 `nhentai.net` 或图片域名返回了不可达 IP。程序已内置 DoH 覆盖这些域名，一般可自动恢复；若仍失败，可检查网络或代理。

**2. 请求被 Cloudflare 拦截（HTTP 403）**
程序会自动弹出 WebView，完成人机验证后点击「保存会话」保存 Cookie，之后即可正常下载。

**3. Cookie / 设置保存在哪**
- macOS：`~/Library/Application Support/ComicGrabber/`（`cookies.json`、`settings.json`）
- Windows：`%APPDATA%\ComicGrabber\`

---

## 跨平台计划

目标：同一套代码在 macOS 打出 `.app`、在 Windows 11 打出 `.exe`。

- 下载核心（`downloader.py` / `nhentai_api.py`）与界面解耦，可直接复用
- 界面层计划迁移到跨平台方案，打包切换到 PyInstaller
- 会话与设置路径已按平台区分（macOS / Windows）

该部分仍在进行中。

---

## 免责声明

本项目仅供学习与技术交流使用。请遵守目标网站的服务条款及你所在地区的法律法规，不要用于任何商业或侵权用途。
