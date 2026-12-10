"""nhentai 的 API 封装：搜索、详情、图片地址构造。

实测结论：
- API 端点直连即可（带真实 UA），无需 Cookie；
- 图片 CDN 必须用 i1~i4 分片，裸 i.nhentai.net 不通；
- 普通 HTML 页面会被 Cloudflare 拦（403），需 WebView 过人机验证。
"""
import asyncio
import socket
from urllib.parse import urlparse

import httpx

API_BASE = "https://nhentai.net/api/v2"
IMAGE_HOSTS = ("i1.nhentai.net", "i2.nhentai.net", "i3.nhentai.net", "i4.nhentai.net")
PER_PAGE = 25
REQUEST_RETRY_LIMIT = 3

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/17.5 Safari/605.1.15"
)


class DownloadStopped(Exception):
    """当前下载任务已被用户终止。"""


def _client_log(client, message):
    logger = getattr(client, "_comic_logger", None)
    if logger:
        try:
            logger(message)
        except Exception:
            pass


def make_client(cookie_dicts=None, logger=None, stop_event=None, pause_event=None):
    """创建带默认请求头的异步客户端。

    cookie_dicts 形如 [{'name','value','domain','path'}]，来自 WebView 提取的会话。
    """
    def should_log_request(request):
        host = str(getattr(request.url, "host", "") or "")
        path = str(getattr(request.url, "path", "") or "")
        return host == "nhentai.net" or path.startswith("/api/")

    async def on_request(request):
        if logger and should_log_request(request):
            logger(f"请求开始：{request.method} {request.url}")

    async def on_response(response):
        if logger and should_log_request(response.request):
            logger(
                f"请求完成：HTTP {response.status_code} | "
                f"{response.request.method} {response.request.url}"
            )

    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://nhentai.net/",
        "Accept": "application/json",
    }
    client = httpx.AsyncClient(
        headers=headers,
        follow_redirects=True,
        timeout=30.0,
        event_hooks={"request": [on_request], "response": [on_response]},
    )
    client._comic_logger = logger
    client._comic_stop_event = stop_event
    client._comic_pause_event = pause_event
    for c in cookie_dicts or []:
        try:
            client.cookies.set(
                c["name"], c["value"], domain=c.get("domain") or "", path=c.get("path") or "/"
            )
        except Exception:
            pass
    return client


def image_url(path, index=1):
    """把详情里的相对 path 拼成图片地址，index 用于选择 i1~i4 分片。"""
    host = IMAGE_HOSTS[index % len(IMAGE_HOSTS)]
    return f"https://{host}/{path}"


def normalize_image_servers(servers):
    out = []
    for item in servers or []:
        text = str(item or "").strip().strip("`").rstrip("/")
        if not text:
            continue
        parsed = urlparse(text)
        host = parsed.netloc or parsed.path
        if host:
            _OVERRIDE_HOSTS.add(host)
            out.append(f"https://{host}")
    return out


async def request_with_retry(client, method, url, **kwargs):
    last_exc = None
    for attempt in range(REQUEST_RETRY_LIMIT + 1):
        await wait_if_paused(client)
        ensure_not_stopped(client)
        try:
            return await client.request(method, url, **kwargs)
        except (httpx.TimeoutException, httpx.NetworkError, httpx.ConnectError) as exc:
            last_exc = exc
            if attempt >= REQUEST_RETRY_LIMIT:
                _client_log(client, f"请求失败：{method} {url} | {type(exc).__name__}: {exc}")
                raise
            _client_log(
                client,
                f"请求失败，准备重试 {attempt + 1}/{REQUEST_RETRY_LIMIT}："
                f"{method} {url} | {type(exc).__name__}",
            )
            await sleep_with_control(client, 1)
    raise last_exc


def ensure_not_stopped(client):
    stop_event = getattr(client, "_comic_stop_event", None)
    if stop_event is not None and stop_event.is_set():
        raise DownloadStopped("下载任务已终止。")


async def wait_if_paused(client):
    pause_event = getattr(client, "_comic_pause_event", None)
    while pause_event is not None and pause_event.is_set():
        ensure_not_stopped(client)
        await asyncio.sleep(0.2)


async def sleep_with_control(client, seconds):
    end = asyncio.get_running_loop().time() + float(seconds)
    while True:
        ensure_not_stopped(client)
        await wait_if_paused(client)
        remaining = end - asyncio.get_running_loop().time()
        if remaining <= 0:
            return
        await asyncio.sleep(min(0.2, remaining))


async def search(client, query, page=1):
    resp = await request_with_retry(
        client,
        "GET",
        f"{API_BASE}/search",
        params={"query": query, "page": page},
    )
    resp.raise_for_status()
    return resp.json()


async def iter_search(client, query, max_pages=None, on_page=None):
    """按页遍历搜索结果，产出 (gallery_id, item)。

    max_pages 限制最多翻多少页（None 表示翻完）。
    on_page(page, total_pages, count) 用于汇报进度。
    """
    page = 1
    while True:
        data = await search(client, query, page)
        items = data.get("result", [])
        if on_page:
            on_page(page, data.get("num_pages", 1), len(items))
        for item in items:
            yield item["id"], item
        total_pages = data.get("num_pages", 1)
        if page >= total_pages or (max_pages and page >= max_pages):
            break
        page += 1


async def get_gallery_page(client, page=1):
    """获取指定页的本子列表。"""
    resp = await request_with_retry(
        client,
        "GET",
        f"{API_BASE}/galleries",
        params={"page": page},
    )
    resp.raise_for_status()
    return resp.json()


async def get_gallery(client, gallery_id):
    """获取单个 gallery 的详情（含 pages[]）。"""
    url = f"{API_BASE}/galleries/{gallery_id}"
    resp = await request_with_retry(
        client,
        "GET",
        url,
        params={"include": "related,suggestions,comments"},
    )
    resp.raise_for_status()
    return resp.json()


async def get_config(client):
    """获取站点配置（含 image_servers）。"""
    url = f"{API_BASE}/config"
    resp = await request_with_retry(client, "GET", url)
    resp.raise_for_status()
    return resp.json()


# ---------------------------------------------------------------- DNS 覆盖
# 本地 DNS 对 nhentai 主站和 i*.nhentai.net 都可能返回错误 IP，导致 API 或图片连不上。
# 用 Cloudflare DoH 查到真实 IP，再给这些域名打补丁，即可直连（无需代理）。

_DOH_SERVERS = ("https://1.1.1.1/dns-query", "https://dns.google/resolve")
# 覆盖主站 API 域名和图片域名，避免本地 DNS 解析偏到不可达 IP。
_OVERRIDE_HOSTS = set(IMAGE_HOSTS) | {"i.nhentai.net", "nhentai.net", "www.nhentai.net"}
_RESOLVED = {}
_orig_getaddrinfo = socket.getaddrinfo


def _doh_resolve(host):
    """用 DoH 解析域名的 A 记录，返回真实 IP 列表。"""
    for server in _DOH_SERVERS:
        try:
            resp = httpx.get(
                server,
                params={"name": host, "type": "A"},
                headers={"accept": "application/dns-json"},
                timeout=8.0,
            )
            resp.raise_for_status()
            ips = [a["data"] for a in resp.json().get("Answer", []) if a.get("type") == 1]
            if ips:
                return ips
        except Exception:
            continue
    return []


def _patched_getaddrinfo(host, port, *args, **kwargs):
    as_bytes = isinstance(host, bytes)
    key = host.decode() if as_bytes else host
    if key in _OVERRIDE_HOSTS and key not in _RESOLVED:
        ips = _doh_resolve(key)
        if ips:
            _RESOLVED[key] = ips
            print(f"[DNS] {key} -> {', '.join(ips)}")
    if key in _RESOLVED:
        out = []
        for ip in _RESOLVED[key]:
            ip_arg = ip.encode() if as_bytes else ip
            out.extend(_orig_getaddrinfo(ip_arg, port, *args, **kwargs))
        return out
    return _orig_getaddrinfo(host, port, *args, **kwargs)


def install_doh_resolver():
    """安装 DoH 解析补丁，绕过对 *.nhentai.net 的 DNS 污染。"""
    socket.getaddrinfo = _patched_getaddrinfo
