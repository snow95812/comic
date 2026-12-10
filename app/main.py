"""静态资源抓取工具（nhentai 漫画下载）。"""
import asyncio
import os
import random
import threading
import traceback
from pathlib import Path

import httpx
import objc
from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyRegular,
    NSBackingStoreBuffered,
    NSButton,
    NSFont,
    NSMakeRect,
    NSModalResponseOK,
    NSOpenPanel,
    NSPasteboard,
    NSPasteboardTypeString,
    NSScrollView,
    NSSplitView,
    NSTableColumn,
    NSTableView,
    NSTextAlignmentRight,
    NSTextField,
    NSTextView,
    NSEventModifierFlagCommand,
    NSView,
    NSViewHeightSizable,
    NSViewMaxXMargin,
    NSViewMaxYMargin,
    NSViewMinXMargin,
    NSViewMinYMargin,
    NSViewWidthSizable,
    NSWindow,
    NSWindowStyleMaskClosable,
    NSWindowStyleMaskMiniaturizable,
    NSWindowStyleMaskResizable,
    NSWindowStyleMaskTitled,
)
from Foundation import NSObject, NSURL, NSURLRequest
from PyObjCTools import AppHelper
from WebKit import WKWebView, WKWebViewConfiguration, WKWebsiteDataStore

import nhentai_api as api
from downloader import download_gallery
from session_store import load_cookies, load_settings, save_cookies, save_settings

WINDOW_W = 1200
WINDOW_H = 820
LOG_SECTION_H = 170
FORM_ROW1_Y = WINDOW_H - 44
FORM_ROW2_Y = WINDOW_H - 80
FILE_SECTION_Y = LOG_SECTION_H
FILE_SECTION_H = WINDOW_H - LOG_SECTION_H - 110

DOWNLOAD_ROOT = os.path.expanduser("~/Downloads/nhentai")
CONCURRENCY = 8

SAFARI_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/17.5 Safari/605.1.15"
)
DEFAULT_URL = "https://nhentai.net"

_controller_ref = None  # 防止 Controller 被 GC
_file_data_ref = None


def _label(text, rect):
    field = NSTextField.alloc().initWithFrame_(rect)
    field.setStringValue_(text)
    field.setEditable_(False)
    field.setBezeled_(False)
    field.setDrawsBackground_(False)
    field.setFont_(NSFont.systemFontOfSize_(12))
    return field


class FileListDataSource(NSObject):
    def init(self):
        self = objc.super(FileListDataSource, self).init()
        if self is None:
            return None
        self.rows = []
        return self

    @objc.python_method
    def set_rows(self, rows):
        self.rows = list(rows or [])

    @objc.python_method
    def clear(self):
        self.rows = []

    @objc.python_method
    def add_row(self, row):
        self.rows.append(dict(row or {}))

    def numberOfRowsInTableView_(self, table_view):
        return len(self.rows)

    def tableView_objectValueForTableColumn_row_(self, table_view, column, row):
        identifier = str(column.identifier())
        return self.rows[row].get(identifier, "")


class CopyableTableView(NSTableView):
    def acceptsFirstResponder(self):
        return True

    def performKeyEquivalent_(self, event):
        chars = str(event.charactersIgnoringModifiers() or "").lower()
        if chars == "c" and (int(event.modifierFlags()) & int(NSEventModifierFlagCommand)):
            self.copy_(None)
            return True
        return objc.super(CopyableTableView, self).performKeyEquivalent_(event)

    def keyDown_(self, event):
        chars = str(event.charactersIgnoringModifiers() or "").lower()
        if chars == "c" and (int(event.modifierFlags()) & int(NSEventModifierFlagCommand)):
            self.copy_(None)
            return
        objc.super(CopyableTableView, self).keyDown_(event)

    def copy_(self, sender):
        data_source = self.dataSource()
        rows = getattr(data_source, "rows", [])
        columns = list(self.tableColumns() or [])
        selected = self.selectedRowIndexes()
        index = selected.firstIndex()
        lines = []
        while index != -1:
            row = rows[index]
            values = [str(row.get(str(column.identifier()), "") or "") for column in columns]
            lines.append("\t".join(values))
            index = selected.indexGreaterThanIndex_(index)
        if not lines:
            row = self.selectedRow()
            if row < 0:
                return
            values = [str(rows[row].get(str(column.identifier()), "") or "") for column in columns]
            lines.append("\t".join(values))
        pasteboard = NSPasteboard.generalPasteboard()
        pasteboard.clearContents()
        pasteboard.setString_forType_("\n".join(lines), NSPasteboardTypeString)


class CopyableTextView(NSTextView):
    def acceptsFirstResponder(self):
        return True

    def performKeyEquivalent_(self, event):
        chars = str(event.charactersIgnoringModifiers() or "").lower()
        if chars == "c" and (int(event.modifierFlags()) & int(NSEventModifierFlagCommand)):
            self.copy_(None)
            return True
        return objc.super(CopyableTextView, self).performKeyEquivalent_(event)

    def keyDown_(self, event):
        chars = str(event.charactersIgnoringModifiers() or "").lower()
        if chars == "c" and (int(event.modifierFlags()) & int(NSEventModifierFlagCommand)):
            self.copy_(None)
            return
        objc.super(CopyableTextView, self).keyDown_(event)

    def copy_(self, sender):
        text = str(self.string() or "")
        try:
            selected_range = self.selectedRange()
            start = int(selected_range.location)
            length = int(selected_range.length)
        except Exception:
            start = 0
            length = 0
        if length > 0:
            text = text[start:start + length]
        if not text:
            return
        pasteboard = NSPasteboard.generalPasteboard()
        pasteboard.clearContents()
        pasteboard.setString_forType_(text, NSPasteboardTypeString)


class MainController(NSObject):
    """处理表单、文件列表、日志和验证 WebView。"""

    def initWithWebView_(self, webview):
        self = objc.super(MainController, self).init()
        if self is None:
            return None
        self.webview = webview
        self.running = False
        self.paused = False
        self.stop_event = None
        self.pause_event = None
        self.current_log_lines = []
        self.current_error_lines = []
        self.current_gallery_id = None
        self.log_lock = threading.Lock()
        return self

    @objc.python_method
    def _save_preferences(self):
        save_settings({
            "download_page": self.page_field.stringValue().strip(),
            "download_root": self.download_root_field.stringValue().strip() or DOWNLOAD_ROOT,
            "gallery_id": self.gallery_id_field.stringValue().strip(),
        })

    @objc.python_method
    def _clear_current_log_state(self):
        with self.log_lock:
            self.current_log_lines = []
            self.current_error_lines = []

    @objc.python_method
    def _refresh_log_view(self):
        with self.log_lock:
            text = "\n".join(self.current_log_lines)
        self.log_view.setString_(text)
        self.log_view.scrollRangeToVisible_((len(text), 0))

    @objc.python_method
    def _reset_log_view(self):
        self._clear_current_log_state()
        AppHelper.callAfter(self._refresh_log_view)

    @objc.python_method
    def _start_gallery_log(self, gallery_id, batch_index=None, batch_total=None):
        self.current_gallery_id = gallery_id
        self._reset_log_view()
        if batch_index is not None and batch_total is not None:
            self._append_log(f"开始下载资源：{gallery_id}（{batch_index}/{batch_total}）")
        else:
            self._append_log(f"开始下载资源：{gallery_id}")

    @objc.python_method
    def _append_log(self, message, is_error=False):
        text = str(message or "").strip()
        if not text:
            return
        with self.log_lock:
            self.current_log_lines.append(text)
            if is_error or any(key in text for key in ("失败", "错误", "Traceback", "终止")):
                self.current_error_lines.append(text)
        AppHelper.callAfter(self._refresh_log_view)

    @objc.python_method
    def _append_error_log(self, message):
        self._append_log(message, is_error=True)

    @objc.python_method
    def _save_gallery_logs(self, folder):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        with self.log_lock:
            log_lines = list(self.current_log_lines)
            error_lines = list(self.current_error_lines)
        log_path = folder / "log.txt"
        log_path.write_text("\n".join(log_lines).strip() + "\n", encoding="utf-8")
        error_path = folder / "error.log"
        if error_lines:
            error_path.write_text("\n".join(error_lines).strip() + "\n", encoding="utf-8")
        elif error_path.exists():
            error_path.unlink()

    @objc.python_method
    def _set_task_ui_idle(self):
        self.running = False
        self.paused = False
        self.stop_event = None
        self.pause_event = None
        self.download_btn.setTitle_("开始下载")
        self.download_btn.setEnabled_(True)
        self.stop_btn.setEnabled_(False)
        self.batch_status_label.setStringValue_("")

    @objc.python_method
    def _set_task_ui_running(self):
        self.running = True
        self.paused = False
        self.download_btn.setTitle_("暂停下载")
        self.download_btn.setEnabled_(True)
        self.stop_btn.setEnabled_(True)

    @objc.python_method
    def _set_task_ui_paused(self):
        self.running = True
        self.paused = True
        self.download_btn.setTitle_("继续下载")
        self.download_btn.setEnabled_(True)
        self.stop_btn.setEnabled_(True)

    @objc.python_method
    def _update_file_list_label(self):
        stats = getattr(self, "file_stats", {"success": 0, "error": 0, "duplicate": 0})
        self.file_list_label.setStringValue_(
            "文件列表    已下载：{success}    错误：{error}    已存在：{duplicate}".format(
                success=stats["success"],
                error=stats["error"],
                duplicate=stats["duplicate"],
            )
        )

    @objc.python_method
    def _set_batch_status(self, text):
        AppHelper.callAfter(self.batch_status_label.setStringValue_, text or "")

    @objc.python_method
    def _clear_file_rows(self):
        self.file_data.clear()
        self.file_stats = {"success": 0, "error": 0, "duplicate": 0}
        self.file_table.reloadData()
        self._update_file_list_label()

    @objc.python_method
    def _add_file_row(self, row):
        row = dict(row or {})
        self.file_data.add_row(row)
        status = str(row.get("status", "") or "").strip()
        if status == "下载成功":
            self.file_stats["success"] += 1
        elif status == "已存在":
            self.file_stats["duplicate"] += 1
        elif status.startswith("下载失败"):
            self.file_stats["error"] += 1
        self.file_table.reloadData()
        self._update_file_list_label()
        last_row = len(self.file_data.rows) - 1
        if last_row >= 0:
            self.file_table.scrollRowToVisible_(last_row)
        fail_url = str(row.get("fail_url", "") or "").strip()
        if fail_url:
            self._append_log(f"失败地址：{fail_url}")

    @objc.python_method
    def _set_webview_visible(self, visible):
        self.webview.setHidden_(not visible)
        self.save_btn.setHidden_(not visible)

    @objc.python_method
    def _format_exception(self, exc):
        text = str(exc).strip()
        if text:
            return f"{type(exc).__name__}: {text}"
        return f"{type(exc).__name__}: {repr(exc)}"

    @objc.python_method
    def _load_url(self, url_str):
        url_str = (url_str or "").strip()
        if not url_str:
            return
        if not url_str.startswith(("http://", "https://")):
            url_str = "https://" + url_str
        url = NSURL.URLWithString_(url_str)
        if url is None:
            self._append_log("[导航] 无效地址")
            return
        self.webview.loadRequest_(NSURLRequest.requestWithURL_(url))
        self._append_log(f"[导航] 打开 {url_str}")

    def chooseDirectory_(self, sender):
        panel = NSOpenPanel.openPanel()
        panel.setCanChooseFiles_(False)
        panel.setCanChooseDirectories_(True)
        panel.setAllowsMultipleSelection_(False)
        panel.setCanCreateDirectories_(True)

        current = self.download_root_field.stringValue().strip()
        if current:
            panel.setDirectoryURL_(NSURL.fileURLWithPath_(current))

        if panel.runModal() == NSModalResponseOK and panel.URL() is not None:
            path = panel.URL().path()
            self.download_root_field.setStringValue_(path)
            self._save_preferences()
            self._append_log(f"[设置] 主目录已切换到 {path}")

    def saveSession_(self, sender):
        store = WKWebsiteDataStore.defaultDataStore().httpCookieStore()
        store.getAllCookies_(self._on_cookies)

    @objc.python_method
    def _open_verification_page(self, reason):
        AppHelper.callAfter(self._append_log, f"[验证] {reason}")
        AppHelper.callAfter(self._set_webview_visible, True)
        AppHelper.callAfter(self._load_url, DEFAULT_URL)

    @objc.python_method
    def _on_cookies(self, cookies):
        result = []
        for c in cookies or []:
            try:
                result.append({
                    "name": c.name(),
                    "value": c.value(),
                    "domain": c.domain(),
                    "path": c.path(),
                })
            except Exception:
                continue
        path = save_cookies(result)
        print(f"[会话] 已保存 {len(result)} 个 Cookie -> {path}")
        self._append_log(f"[会话] 已保存 {len(result)} 个 Cookie -> {path}")
        AppHelper.callAfter(self._set_webview_visible, False)

    def webView_didFinishNavigation_(self, webview, navigation):
        url = webview.URL().absoluteString() if webview.URL() else ""
        print(f"[导航] 加载完成 | {url}")
        self._append_log(f"[导航] 加载完成 | {url}")

    def webView_didFailProvisionalNavigation_withError_(self, webview, navigation, error):
        print(f"[导航] 加载失败: {error}")
        self._append_log(f"[导航] 加载失败: {error}")

    def startDownload_(self, sender):
        if self.running:
            self.togglePauseDownload_(sender)
            return
        page_text = self.page_field.stringValue().strip()
        gallery_id = self.gallery_id_field.stringValue().strip()
        if not page_text and not gallery_id:
            self._append_error_log("请填写下载页或资源 ID")
            return
        if page_text and not page_text.isdigit():
            self._append_error_log("下载页必须是数字")
            return
        if gallery_id and not gallery_id.isdigit():
            self._append_error_log("资源 ID 必须是数字")
            return
        download_root = self.download_root_field.stringValue().strip() or DOWNLOAD_ROOT
        self.download_root_field.setStringValue_(download_root)
        self._save_preferences()
        self._clear_file_rows()
        self._reset_log_view()
        self.batch_status_label.setStringValue_("")
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self._set_task_ui_running()
        threading.Thread(
            target=self._download_worker,
            args=(int(page_text) if page_text else None, int(gallery_id) if gallery_id else None, download_root),
            daemon=True,
        ).start()

    def togglePauseDownload_(self, sender):
        if not self.running or self.pause_event is None:
            return
        if self.paused:
            self.pause_event.clear()
            self._set_task_ui_running()
            self._append_log("已继续当前下载任务。")
            return
        self.pause_event.set()
        self._set_task_ui_paused()
        self._append_log("正在暂停当前下载任务，请稍等。")

    def stopDownload_(self, sender):
        if not self.running or self.stop_event is None:
            return
        self.stop_event.set()
        self.stop_btn.setEnabled_(False)
        self._append_log("正在终止当前下载任务，请稍等。")

    @objc.python_method
    def _download_worker(self, page_number, gallery_id, download_root):
        try:
            api.install_doh_resolver()
            asyncio.run(self._run_download_task(page_number, gallery_id, download_root))
        except api.DownloadStopped as exc:
            self._append_log(str(exc))
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code if exc.response else "?"
            if code == 403:
                self._set_download_status("请求被拦截，正在打开验证页面")
                self._open_verification_page("请求被拦截，请完成人机验证后再试")
            else:
                self._set_download_status(f"请求失败：HTTP {code}")
        except Exception as exc:
            detail = self._format_exception(exc)
            self._append_error_log(f"出错：{detail}")
            self._append_error_log(traceback.format_exc())
        finally:
            AppHelper.callAfter(self._set_task_ui_idle)

    @objc.python_method
    async def _collect_gallery_ids_from_page(self, client, page_number):
        data = await api.get_gallery_page(client, page_number)
        return [int(item.get("id")) for item in data.get("result", []) if item.get("id")]

    @objc.python_method
    async def _sleep_between_galleries(self, client):
        await api.sleep_with_control(client, random.uniform(1.0, 3.0))

    @objc.python_method
    async def _download_one_gallery(self, client, gallery_id, download_root, batch_index=None, batch_total=None, page_number=None):
        self._start_gallery_log(gallery_id, batch_index=batch_index, batch_total=batch_total)
        if batch_index is not None and batch_total is not None and page_number is not None:
            self._set_batch_status(
                f"当前 第 {page_number} 页，{batch_index}/{batch_total}，正在下载：{gallery_id}"
            )
        out_root = Path(download_root)
        out_root.mkdir(parents=True, exist_ok=True)
        fallback_folder = out_root / str(gallery_id)
        folder_holder = {"path": fallback_folder}
        try:
            self._set_download_status(f"开始处理资源 ID={gallery_id}")
            self._append_log(f"下载目录：{out_root}")
            folder, _page_count, file_rows, summary = await download_gallery(
                client,
                gallery_id,
                out_root,
                None,
                on_progress=None,
                on_file=lambda row: AppHelper.callAfter(self._add_file_row, row),
                on_log=lambda msg: AppHelper.callAfter(self._append_log, msg),
                on_folder=lambda folder: folder_holder.__setitem__("path", Path(folder)),
            )
            self._set_download_status(
                "完成：{gid} -> {folder}（已下载 {success}，失败 {failed}，已存在 {skipped}）".format(
                    gid=gallery_id,
                    folder=folder,
                    success=summary["success"],
                    failed=summary["failed"],
                    skipped=summary["skipped"],
                )
            )
            AppHelper.callAfter(self._save_gallery_logs, folder)
            return folder, file_rows, summary
        except api.DownloadStopped:
            self._append_error_log("下载已终止。")
            AppHelper.callAfter(self._save_gallery_logs, folder_holder["path"])
            raise
        except httpx.HTTPStatusError as exc:
            if exc.response is not None and exc.response.status_code == 403:
                raise
            code = exc.response.status_code if exc.response else "?"
            self._append_error_log(f"{gallery_id} 请求失败：HTTP {code}")
            AppHelper.callAfter(self._save_gallery_logs, folder_holder["path"])
        except Exception as exc:
            detail = self._format_exception(exc)
            self._append_error_log(f"{gallery_id} 下载失败：{detail}")
            self._append_error_log(traceback.format_exc())
            AppHelper.callAfter(self._save_gallery_logs, folder_holder["path"])
        return folder_holder["path"], [], {"success": 0, "failed": 1, "skipped": 0}

    @objc.python_method
    async def _run_download_task(self, page_number, gallery_id, download_root):
        client = api.make_client(
            load_cookies(),
            logger=lambda msg: AppHelper.callAfter(self._append_log, msg),
            stop_event=self.stop_event,
            pause_event=self.pause_event,
        )
        try:
            if page_number is not None:
                self._reset_log_view()
                self._append_log(f"开始获取第 {page_number} 页的本子列表。")
                gallery_ids = await self._collect_gallery_ids_from_page(client, page_number)
                if not gallery_ids:
                    self._append_error_log(f"第 {page_number} 页未获取到任何资源 ID。")
                    return
                self._append_log(f"第 {page_number} 页共获取到 {len(gallery_ids)} 个资源 ID。")
                total = len(gallery_ids)
                for index, gid in enumerate(gallery_ids, 1):
                    api.ensure_not_stopped(client)
                    await api.wait_if_paused(client)
                    await self._download_one_gallery(
                        client, gid, download_root,
                        batch_index=index, batch_total=total, page_number=page_number,
                    )
                    if index < total:
                        await self._sleep_between_galleries(client)
                self._set_download_status(f"第 {page_number} 页批量下载完成。")
                return
            await self._download_one_gallery(client, gallery_id, download_root)
        finally:
            await client.aclose()

    def controlTextDidChange_(self, notification):
        self._save_preferences()

    @objc.python_method
    def _set_download_status(self, msg):
        print(f"[下载] {msg}")
        AppHelper.callAfter(self._append_log, msg)


class AppDelegate(NSObject):
    def applicationShouldTerminateAfterLastWindowClosed_(self, sender):
        return True


def build_window():
    global _controller_ref, _file_data_ref
    settings = load_settings()

    window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0, 0, WINDOW_W, WINDOW_H),
        NSWindowStyleMaskTitled
        | NSWindowStyleMaskClosable
        | NSWindowStyleMaskMiniaturizable
        | NSWindowStyleMaskResizable,
        NSBackingStoreBuffered,
        False,
    )
    window.setTitle_("nhentai 下载器")
    window.center()
    content = window.contentView()

    page_label = _label("下载页", NSMakeRect(10, FORM_ROW1_Y, 46, 26))
    page_label.setAutoresizingMask_(NSViewMaxXMargin | NSViewMinYMargin)
    page_field = NSTextField.alloc().initWithFrame_(NSMakeRect(60, FORM_ROW1_Y, 76, 26))
    page_field.setPlaceholderString_("如 1")
    page_field.setStringValue_(settings.get("download_page") or "")
    page_field.setEditable_(True)
    page_field.setBezeled_(True)
    page_field.setAutoresizingMask_(NSViewMaxXMargin | NSViewMinYMargin)

    resource_label = _label("资源 ID", NSMakeRect(148, FORM_ROW1_Y, 56, 26))
    resource_label.setAutoresizingMask_(NSViewMaxXMargin | NSViewMinYMargin)
    gallery_id_field = NSTextField.alloc().initWithFrame_(NSMakeRect(210, FORM_ROW1_Y, 140, 26))
    gallery_id_field.setPlaceholderString_("如 704145")
    gallery_id_field.setStringValue_(settings.get("gallery_id") or "")
    gallery_id_field.setEditable_(True)
    gallery_id_field.setBezeled_(True)
    gallery_id_field.setAutoresizingMask_(NSViewMaxXMargin | NSViewMinYMargin)

    download_btn = NSButton.alloc().initWithFrame_(NSMakeRect(362, FORM_ROW1_Y, 96, 26))
    download_btn.setTitle_("开始下载")
    download_btn.setBezelStyle_(1)
    download_btn.setAutoresizingMask_(NSViewMaxXMargin | NSViewMinYMargin)

    stop_btn = NSButton.alloc().initWithFrame_(NSMakeRect(470, FORM_ROW1_Y, 96, 26))
    stop_btn.setTitle_("终止下载")
    stop_btn.setBezelStyle_(1)
    stop_btn.setEnabled_(False)
    stop_btn.setAutoresizingMask_(NSViewMaxXMargin | NSViewMinYMargin)

    root_label = _label("主目录", NSMakeRect(10, FORM_ROW2_Y, 46, 26))
    root_label.setAutoresizingMask_(NSViewMaxXMargin | NSViewMinYMargin)
    download_root_field = NSTextField.alloc().initWithFrame_(NSMakeRect(72, FORM_ROW2_Y, 860, 26))
    download_root_field.setStringValue_(settings.get("download_root") or DOWNLOAD_ROOT)
    download_root_field.setEditable_(True)
    download_root_field.setBezeled_(True)
    download_root_field.setAutoresizingMask_(NSViewWidthSizable | NSViewMinYMargin)

    choose_btn = NSButton.alloc().initWithFrame_(NSMakeRect(944, FORM_ROW2_Y, 96, 26))
    choose_btn.setTitle_("选择主目录")
    choose_btn.setBezelStyle_(1)
    choose_btn.setAutoresizingMask_(NSViewMinXMargin | NSViewMinYMargin)

    split_area_h = WINDOW_H - 110
    file_list_label = _label("文件列表    已下载：0    错误：0    已存在：0", NSMakeRect(0, split_area_h - 22, 360, 22))
    file_list_label.setAutoresizingMask_(NSViewMaxXMargin | NSViewMinYMargin)

    batch_status_label = _label("", NSMakeRect(370, split_area_h - 22, WINDOW_W - 390, 22))
    batch_status_label.setAlignment_(NSTextAlignmentRight)
    batch_status_label.setAutoresizingMask_(NSViewWidthSizable | NSViewMinYMargin)

    file_data = FileListDataSource.alloc().init()
    file_table = CopyableTableView.alloc().initWithFrame_(NSMakeRect(0, 0, WINDOW_W - 20, FILE_SECTION_H - 28))
    for identifier, title, width_value in (
        ("status", "状态", 90),
        ("file", "文件", 220),
        ("file_size", "文件大小", 90),
        ("local_path", "本地路径", 220),
        ("source_url", "源地址", 420),
        ("fail_url", "失败地址", 420),
    ):
        column = NSTableColumn.alloc().initWithIdentifier_(identifier)
        column.setWidth_(width_value)
        column.headerCell().setStringValue_(title)
        file_table.addTableColumn_(column)
    file_table.setDataSource_(file_data)
    file_table.setAllowsMultipleSelection_(True)

    file_scroll = NSScrollView.alloc().initWithFrame_(NSMakeRect(0, 0, WINDOW_W - 20, FILE_SECTION_H - 28))
    file_scroll.setBorderType_(1)
    file_scroll.setHasVerticalScroller_(True)
    file_scroll.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
    file_scroll.setDocumentView_(file_table)

    log_label = _label("运行日志", NSMakeRect(0, LOG_SECTION_H - 24, 120, 20))
    log_label.setAutoresizingMask_(NSViewWidthSizable | NSViewMinYMargin)

    log_view = CopyableTextView.alloc().initWithFrame_(NSMakeRect(0, 0, WINDOW_W - 20, LOG_SECTION_H - 40))
    log_view.setEditable_(False)
    log_view.setSelectable_(True)

    log_scroll = NSScrollView.alloc().initWithFrame_(NSMakeRect(0, 10, WINDOW_W - 20, LOG_SECTION_H - 40))
    log_scroll.setBorderType_(1)
    log_scroll.setHasVerticalScroller_(True)
    log_scroll.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
    log_scroll.setDocumentView_(log_view)

    file_section_view = NSView.alloc().initWithFrame_(NSMakeRect(0, LOG_SECTION_H + 6, WINDOW_W - 20, FILE_SECTION_H))
    file_section_view.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
    file_list_label.setFrame_(NSMakeRect(0, FILE_SECTION_H - 22, 360, 22))
    batch_status_label.setFrame_(NSMakeRect(370, FILE_SECTION_H - 22, WINDOW_W - 390, 22))
    file_scroll.setFrame_(NSMakeRect(0, 0, WINDOW_W - 20, FILE_SECTION_H - 28))
    file_section_view.addSubview_(file_list_label)
    file_section_view.addSubview_(batch_status_label)
    file_section_view.addSubview_(file_scroll)

    log_section_view = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, WINDOW_W - 20, LOG_SECTION_H))
    log_section_view.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
    log_label.setFrame_(NSMakeRect(0, LOG_SECTION_H - 24, WINDOW_W - 20, 20))
    log_scroll.setFrame_(NSMakeRect(0, 10, WINDOW_W - 20, LOG_SECTION_H - 40))
    log_section_view.addSubview_(log_label)
    log_section_view.addSubview_(log_scroll)

    split_view = NSSplitView.alloc().initWithFrame_(NSMakeRect(10, 10, WINDOW_W - 20, split_area_h - 10))
    split_view.setVertical_(False)
    split_view.setDividerStyle_(1)
    split_view.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
    split_view.addSubview_(file_section_view)
    split_view.addSubview_(log_section_view)
    split_view.adjustSubviews()
    split_view.setPosition_ofDividerAtIndex_(LOG_SECTION_H, 0)

    config = WKWebViewConfiguration.alloc().init()
    webview = WKWebView.alloc().initWithFrame_configuration_(
        NSMakeRect(0, 0, WINDOW_W - 20, FILE_SECTION_H), config
    )
    webview.setCustomUserAgent_(SAFARI_UA)
    webview.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
    webview.setHidden_(True)

    save_btn = NSButton.alloc().initWithFrame_(NSMakeRect(WINDOW_W - 160, FILE_SECTION_H - 36, 140, 28))
    save_btn.setTitle_("保存会话")
    save_btn.setBezelStyle_(1)
    save_btn.setAutoresizingMask_(NSViewMinXMargin | NSViewMinYMargin)
    save_btn.setHidden_(True)

    controller = MainController.alloc().initWithWebView_(webview)
    controller.page_field = page_field
    controller.download_root_field = download_root_field
    controller.gallery_id_field = gallery_id_field
    controller.download_btn = download_btn
    controller.stop_btn = stop_btn
    controller.file_list_label = file_list_label
    controller.batch_status_label = batch_status_label
    controller.file_table = file_table
    controller.file_data = file_data
    controller.log_view = log_view
    controller.save_btn = save_btn
    controller.split_view = split_view
    controller.file_stats = {"success": 0, "error": 0, "duplicate": 0}
    controller._set_task_ui_idle()
    _controller_ref = controller
    _file_data_ref = file_data
    webview.setNavigationDelegate_(controller)

    save_btn.setTarget_(controller)
    save_btn.setAction_("saveSession:")
    choose_btn.setTarget_(controller)
    choose_btn.setAction_("chooseDirectory:")
    download_btn.setTarget_(controller)
    download_btn.setAction_("startDownload:")
    stop_btn.setTarget_(controller)
    stop_btn.setAction_("stopDownload:")
    download_root_field.setDelegate_(controller)
    page_field.setTarget_(controller)
    page_field.setAction_("startDownload:")
    page_field.setDelegate_(controller)
    gallery_id_field.setTarget_(controller)
    gallery_id_field.setAction_("startDownload:")
    gallery_id_field.setDelegate_(controller)

    for view in (
        page_label,
        page_field,
        resource_label,
        gallery_id_field,
        download_btn,
        stop_btn,
        root_label,
        download_root_field,
        choose_btn,
        split_view,
    ):
        content.addSubview_(view)

    file_section_view.addSubview_(webview)
    file_section_view.addSubview_(save_btn)

    window.makeKeyAndOrderFront_(None)
    return window


def main():
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyRegular)

    delegate = AppDelegate.alloc().init()
    app.setDelegate_(delegate)
    build_window().makeKeyAndOrderFront_(None)

    app.activateIgnoringOtherApps_(True)
    app.run()


if __name__ == "__main__":
    main()
