"""下载器：把 gallery 的正文页图下载到本地。"""
import random
import re
from pathlib import Path

import nhentai_api as api
from nhentai_api import get_config, get_gallery, image_url, normalize_image_servers

_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
DOWNLOAD_INTERVALS = (0.2, 0.5, 0.7)
DOWNLOAD_RETRY_LIMIT = 3


def safe_name(name, fallback="untitled", limit=120):
    """清理文件名中的非法字符。"""
    cleaned = _ILLEGAL.sub("_", name or "").strip(" .")
    return cleaned[:limit].strip() or fallback


def gallery_folder_name(detail):
    title = detail.get("title") or {}
    japanese = title.get("japanese") or ""
    pretty = title.get("pretty") or ""
    english = title.get("english") or ""
    return safe_name(japanese or pretty or english, fallback=str(detail.get("id", "unknown")))


def page_filename(page, width):
    path = page.get("path", "")
    ext = path.rsplit(".", 1)[-1] if "." in path else "jpg"
    index = page.get("index", page.get("number", 0))
    return f"{int(index):0{width}d}.{ext}"


def file_size_kb(file_path):
    try:
        size_bytes = int(Path(file_path).stat().st_size)
    except OSError:
        return ""
    size_kb = max(1, (size_bytes + 1023) // 1024)
    return f"{size_kb} KB"


async def _download_one(client, url, dest, on_log=None):
    temp_path = dest.with_suffix(dest.suffix + ".download")
    last_exc = None
    for attempt in range(DOWNLOAD_RETRY_LIMIT + 1):
        await api.wait_if_paused(client)
        api.ensure_not_stopped(client)
        try:
            resp = await client.get(url)
            resp.raise_for_status()
            with temp_path.open("wb") as file_obj:
                async for chunk in resp.aiter_bytes():
                    await api.wait_if_paused(client)
                    api.ensure_not_stopped(client)
                    if chunk:
                        file_obj.write(chunk)
            temp_path.replace(dest)
            return
        except Exception as exc:
            last_exc = exc
            logger = getattr(client, "_comic_logger", None)
            if logger:
                logger(f"图片请求失败：{url} | {type(exc).__name__}: {exc}")
            if temp_path.exists():
                temp_path.unlink()
            if attempt >= DOWNLOAD_RETRY_LIMIT:
                break
            _emit_log(
                on_log,
                f"{dest.name} 下载失败，准备重试 {attempt + 1}/{DOWNLOAD_RETRY_LIMIT}。",
            )
            await api.sleep_with_control(client, 1)
    raise last_exc


def _write_info_file(folder, detail, gallery_id, urls):
    title = detail.get("title") or {}
    lines = [
        "本子：",
        f"Japanese：{title.get('japanese') or ''}",
        f"English：{title.get('english') or ''}",
        f"Pretty：{title.get('pretty') or ''}",
        "",
        f"页数：{len(detail.get('pages', []))}",
        "",
        f"源地址：https://nhentai.net/g/{gallery_id}",
        "",
        "文件列表：",
        *urls,
        "",
    ]
    (Path(folder) / "info.txt").write_text("\n".join(lines), encoding="utf-8")


def _build_page_urls(detail, image_servers):
    pages = detail.get("pages", [])
    servers = list(image_servers or [])
    urls = []
    for page in pages:
        path = page.get("path", "")
        if servers:
            base = random.choice(servers).rstrip("/")
            urls.append(f"{base}/{path}")
        else:
            urls.append(image_url(path, index=page.get("number", 0)))
    return urls


def _emit_log(on_log, message):
    if on_log:
        on_log(message)


def _emit_file(on_file, status, filename, source_url, fail_url="", local_path="", file_size=""):
    if on_file:
        on_file(
            {
                "status": status,
                "file": filename,
                "file_size": file_size,
                "local_path": local_path,
                "source_url": source_url,
                "fail_url": fail_url,
            }
        )


async def download_gallery(client, gallery_id, out_root, sem, on_progress=None, on_file=None, on_log=None, on_folder=None):
    """下载单个本子的全部正文页图，返回 (保存目录, 页数)。"""
    _emit_log(on_log, f"进度 1：开始请求本子 {gallery_id} 的详情接口。")
    detail = await get_gallery(client, gallery_id)
    _emit_log(on_log, f"进度 2：详情接口返回成功，准备处理本子 {gallery_id}。")
    logger = getattr(client, "_comic_logger", None)
    try:
        _emit_log(on_log, "进度 3：开始请求站点配置，获取图片域名。")
        config = await get_config(client)
        image_servers = normalize_image_servers(config.get("image_servers"))
        if logger and image_servers:
            logger(f"已获取图片域名：{', '.join(image_servers)}")
        _emit_log(on_log, f"进度 3：已获取图片域名，共 {len(image_servers)} 个。")
    except Exception as exc:
        image_servers = []
        if logger:
            logger(f"获取图片域名失败，回退默认分片 | {type(exc).__name__}: {exc}")
        _emit_log(on_log, "进度 4：获取图片域名失败，改用默认图片分片。")
    folder = Path(out_root) / gallery_folder_name(detail)
    folder.mkdir(parents=True, exist_ok=True)
    if on_folder:
        on_folder(folder)
    _emit_log(on_log, f"进度 5：创建保存目录 -> {folder}")

    pages = detail.get("pages", [])
    width = max(len(str(detail.get("num_pages", len(pages) or 1))) + 1, 4)
    counter = {"finished": 0, "total": len(pages), "success": 0, "failed": 0, "skipped": 0}
    urls = _build_page_urls(detail, image_servers)
    _emit_log(on_log, f"进度 6：已整理出 {len(urls)} 个图片地址，开始逐张下载。")
    file_rows = []
    for page, url in zip(pages, urls):
        await api.wait_if_paused(client)
        api.ensure_not_stopped(client)
        dest = folder / page_filename(page, width)
        local_path = f"/{folder.name}/{dest.name}"
        page_index = int(page.get("index", page.get("number", 0)) or 0)
        if dest.exists():
            counter["finished"] += 1
            counter["skipped"] += 1
            status = "已存在"
            row = {
                "status": status,
                "file": dest.name,
                "file_size": file_size_kb(dest),
                "local_path": local_path,
                "source_url": url,
                "fail_url": "",
            }
            file_rows.append(row)
            _emit_file(on_file, status, dest.name, url, local_path=local_path, file_size=row["file_size"])
            _emit_log(on_log, f"已存在：{dest.name}")
            if on_progress:
                on_progress(counter["finished"], counter["total"])
            continue
        _emit_log(on_log, f"开始下载：{page_index}/{counter['total']}  {url}")
        try:
            await _download_one(client, url, dest, on_log=on_log)
        except Exception as exc:
            counter["finished"] += 1
            counter["failed"] += 1
            status = f"下载失败（{type(exc).__name__}）"
            row = {
                "status": status,
                "file": dest.name,
                "file_size": "",
                "local_path": local_path,
                "source_url": url,
                "fail_url": url,
            }
            file_rows.append(row)
            _emit_file(on_file, status, dest.name, url, url, local_path=local_path, file_size="")
            _emit_log(on_log, f"下载失败：{dest.name}")
            if on_progress:
                on_progress(counter["finished"], counter["total"])
            continue
        counter["finished"] += 1
        counter["success"] += 1
        status = "下载成功"
        row = {
            "status": status,
            "file": dest.name,
            "file_size": file_size_kb(dest),
            "local_path": local_path,
            "source_url": url,
            "fail_url": "",
        }
        file_rows.append(row)
        _emit_file(on_file, status, dest.name, url, local_path=local_path, file_size=row["file_size"])
        _emit_log(on_log, f"下载完成：{dest.name}")
        if on_progress:
            on_progress(counter["finished"], counter["total"])
        await api.sleep_with_control(client, random.choice(DOWNLOAD_INTERVALS))
    _write_info_file(folder, detail, gallery_id, urls)
    _emit_log(on_log, f"进度 7：info.txt 已写入 -> {folder / 'info.txt'}")
    _emit_log(
        on_log,
        "进度 8：本子处理完成。已下载 {success}，失败 {failed}，已存在 {skipped}。".format(
            success=counter["success"],
            failed=counter["failed"],
            skipped=counter["skipped"],
        ),
    )
    if on_progress:
        on_progress(counter["total"], counter["total"])
    summary = {
        "success": counter["success"],
        "failed": counter["failed"],
        "skipped": counter["skipped"],
    }
    return folder, len(pages), file_rows, summary
