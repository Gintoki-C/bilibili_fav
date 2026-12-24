"""B 站歌单批量收藏的本地网页版服务。

仅在 127.0.0.1 监听，复用 bilibili_fav 的浏览器登录态、搜索与收藏逻辑，
前端页面为 web/index.html。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import secrets
import sys
import threading
import webbrowser
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import bilibili_fav as app
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright


WEB_INDEX = app.BASE_DIR / "web" / "index.html"
CSV_NAME_PATTERN = re.compile(r"^bilibili_fav_\d{8}_\d{6}\.csv$")
MAX_BODY_BYTES = 65536


def _summary_text(rows: list[app.OutputRow], dry_run: bool) -> str:
    """生成任务汇总文本。"""
    counts = Counter(row.status for row in rows)
    if dry_run:
        return f"共处理 {len(rows)} 首歌曲，未执行收藏。"
    failed = counts.get("favorite_failed", 0) + counts.get("not_processed", 0)
    return (
        f"已加入收藏夹 {counts.get('favorited', 0)} 个，"
        f"已在收藏夹 {counts.get('already_favorited', 0)} 个，"
        f"重复命中 {counts.get('duplicate', 0)} 首，"
        f"无相关结果 {counts.get('no_relevant', 0)} 首，"
        f"收藏失败 {failed} 个，"
        f"搜索失败 {counts.get('search_failed', 0)} 首。"
    )


def _row_event(index: int, row: app.OutputRow) -> dict[str, Any]:
    """将结果行转换为前端事件。"""
    video = row.video
    return {
        "type": "result",
        "index": index,
        "status": row.status,
        "label": app.STATUS_LABELS.get(row.status, row.status),
        "songTitle": row.song_title,
        "songArtist": row.song_artist,
        "keyword": row.keyword,
        "title": video.title if video else "",
        "author": video.author if video else "",
        "favorites": video.favorites if video else None,
        "play": video.play if video else None,
        "aid": video.aid if video else None,
        "bvid": video.bvid if video else "",
        "url": video.url if video else "",
        "message": row.message,
    }


class Backend:
    """在独立事件循环线程中管理浏览器上下文与任务。"""

    def __init__(self, config: app.AppConfig) -> None:
        self.config = config
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run_loop, name="backend-loop", daemon=True)
        self.thread.start()
        self.playwright: Any = None
        self.context: Any = None
        self.job: dict[str, Any] | None = None

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def call(self, coro: Any, timeout: float = 180.0) -> Any:
        """在后台事件循环中同步执行协程。"""
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return future.result(timeout=timeout)

    def close(self) -> None:
        """关闭浏览器与事件循环。"""
        try:
            self.call(self._reset_context(), timeout=20.0)
        except Exception:
            pass
        try:
            self.loop.call_soon_threadsafe(self.loop.stop)
        except Exception:
            pass

    async def _ensure_context(self) -> Any:
        """确保浏览器已启动，并打开 B 站首页供登录。"""
        if self.context is not None:
            return self.context
        if self.playwright is None:
            self.playwright = await async_playwright().start()
        self.context = await app._launch_browser(
            self.playwright,
            self.config.browser_profile_dir,
            self.config.browser_channel,
        )
        page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        try:
            await page.goto(app.HOME_URL, wait_until="domcontentloaded", timeout=60000)
        except PlaywrightError:
            pass
        return self.context

    async def _reset_context(self) -> None:
        """关闭当前浏览器上下文并释放 Playwright。"""
        context = self.context
        self.context = None
        if context is not None:
            try:
                await context.close()
            except Exception:
                pass
        playwright = self.playwright
        self.playwright = None
        if playwright is not None:
            try:
                await playwright.stop()
            except Exception:
                pass

    async def _get_nav(self) -> tuple[Any, dict[str, Any]]:
        """获取浏览器上下文与登录信息，浏览器异常断开时自动重启一次。"""
        for attempt in range(2):
            try:
                context = await self._ensure_context()
                nav = await app._fetch_nav(context)
                return context, nav
            except (app.ApiError, PlaywrightError):
                if self.job is not None and self.job["status"] == "running":
                    raise
                await self._reset_context()
                if attempt == 1:
                    raise
        raise app.ApiError("无法连接浏览器")

    async def netease_status(self) -> dict[str, Any]:
        """返回网易云音乐登录状态与昵称。"""
        try:
            context = await self._ensure_context()
            profile = await app._fetch_netease_account(context)
        except Exception:
            profile = None
        return {
            "isLogin": profile is not None,
            "nickname": str(profile.get("nickname") or "") if profile else "",
        }

    async def netease_login(self) -> dict[str, Any]:
        """在浏览器中打开网易云音乐登录页，等待用户扫码。"""
        context = await self._ensure_context()
        await app._open_netease_login_page(context)
        return {"ok": True}

    async def status(self) -> dict[str, Any]:
        """返回登录状态、优先词配置与运行中的任务 ID。"""
        context, nav = await self._get_nav()
        is_login = bool(nav.get("isLogin"))
        netease = await self.netease_status()
        running_id = ""
        if self.job is not None and self.job["status"] == "running":
            running_id = self.job["id"]
        return {
            "isLogin": is_login,
            "uname": str(nav.get("uname") or "") if is_login else "",
            "neteaseLogin": bool(netease.get("isLogin")),
            "neteaseNickname": str(netease.get("nickname") or ""),
            "priorityKeywords": self.config.priority_keywords,
            "pagesPerKeyword": self.config.pages_per_keyword,
            "concurrency": self.config.concurrency,
            "runningJobId": running_id,
        }

    async def folders(self) -> dict[str, Any]:
        """返回当前用户的收藏夹列表。"""
        context, nav = await self._get_nav()
        if not nav.get("isLogin"):
            return {"needLogin": True, "folders": []}
        mid = nav.get("mid")
        if not isinstance(mid, int) or mid <= 0:
            raise app.AuthError("无法获取当前用户 UID")
        folders = await app._list_folders(context, mid)
        return {
            "needLogin": False,
            "folders": [
                {
                    "id": int(folder["id"]),
                    "title": str(folder.get("title") or ""),
                    "mediaCount": folder.get("media_count") if isinstance(folder.get("media_count"), int) else None,
                }
                for folder in folders
            ],
        }

    async def _validate_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """校验前端提交的任务参数。"""
        context, nav = await self._get_nav()
        if not nav.get("isLogin"):
            raise app.AuthError("未检测到登录状态，请先在浏览器窗口中登录 B 站")
        mid = nav.get("mid")
        if not isinstance(mid, int) or mid <= 0:
            raise app.AuthError("无法获取当前用户 UID")

        params: dict[str, Any] = {"mid": mid}
        source_type = payload.get("sourceType")
        if source_type == "playlist":
            url = payload.get("playlistUrl")
            if not isinstance(url, str) or not app._is_playlist_url(url.strip()):
                raise app.ConfigError(
                    "请输入有效的歌单链接（Apple Music：https://music.apple.com/...，"
                    "网易云音乐：https://music.163.com/... 或 https://163cn.tv/...）"
                )
            params["sourceType"] = "playlist"
            params["playlistUrl"] = url.strip()
        elif source_type == "keywords":
            raw_keywords = payload.get("keywords")
            if isinstance(raw_keywords, str):
                items = [part.strip() for part in re.split(r"[;\n]+", raw_keywords)]
            elif isinstance(raw_keywords, list):
                items = [item for item in raw_keywords if isinstance(item, str)]
            else:
                items = []
            try:
                keywords = app._clean_manual_keywords(items)
            except app.ConfigError as exc:
                raise app.ConfigError(str(exc)) from exc
            if not keywords:
                raise app.ConfigError("请输入至少一个歌名")
            params["sourceType"] = "keywords"
            params["keywords"] = keywords
        else:
            raise app.ConfigError("来源类型无效")

        pages = payload.get("pages")
        if isinstance(pages, bool) or not isinstance(pages, int) or not 1 <= pages <= 10:
            raise app.ConfigError("每首抓取页数必须是 1-10 的整数")
        params["pages"] = pages

        limit = payload.get("limit")
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= app.MAX_SONGS:
                raise app.ConfigError(f"前 N 首必须是 1-{app.MAX_SONGS} 的整数")
        params["limit"] = limit

        dry_run = payload.get("dryRun")
        if not isinstance(dry_run, bool):
            dry_run = False
        params["dryRun"] = dry_run

        if not dry_run:
            folders = await app._list_folders(context, mid)
            mode = payload.get("folderMode")
            if mode == "existing":
                folder_id = payload.get("folderId")
                if isinstance(folder_id, bool) or not isinstance(folder_id, int):
                    raise app.ConfigError("请选择目标收藏夹")
                match = next((folder for folder in folders if folder.get("id") == folder_id), None)
                if match is None:
                    raise app.ApiError("所选收藏夹不存在，请刷新收藏夹列表后重试")
                params["folderMode"] = "existing"
                params["folderId"] = folder_id
                params["folderTitle"] = str(match.get("title") or "")
            elif mode == "new":
                raw_name = payload.get("newFolderName")
                if not isinstance(raw_name, str):
                    raw_name = ""
                params["folderMode"] = "new"
                params["newFolderName"] = app._validate_folder_name(raw_name)
            else:
                raise app.ConfigError("请选择已有收藏夹或新建收藏夹")
        return params

    async def start_job(self, payload: dict[str, Any]) -> dict[str, Any]:
        """校验参数并启动后台任务。"""
        if self.job is not None and self.job["status"] == "running":
            raise app.ApiError("已有任务正在运行，请等待完成")
        params = await self._validate_payload(payload)
        job: dict[str, Any] = {
            "id": secrets.token_hex(8),
            "status": "running",
            "events": [],
            "total": 0,
            "error": "",
            "summary": "",
            "csv": "",
        }
        self.job = job
        asyncio.create_task(self._execute(job, params))
        return {"jobId": job["id"]}

    def job_snapshot(self, job_id: str, since: int) -> dict[str, Any] | None:
        """返回任务状态与增量事件，供前端轮询。"""
        job = self.job
        if job is None or job["id"] != job_id:
            return None
        events = job["events"]
        start = max(0, min(since, len(events)))
        return {
            "id": job["id"],
            "status": job["status"],
            "total": job["total"],
            "error": job["error"],
            "summary": job["summary"],
            "csv": job["csv"],
            "events": events[start:],
            "nextSince": len(events),
        }

    @staticmethod
    def _emit(job: dict[str, Any], event: dict[str, Any]) -> None:
        """向任务事件列表追加一条事件。"""
        job["events"].append(event)

    async def _execute(self, job: dict[str, Any], params: dict[str, Any]) -> None:
        """执行完整任务：解析歌曲 → 搜索 → 收藏 → 写 CSV。"""
        config = self.config
        try:
            context, nav = await self._get_nav()
            wbi_keys = app._extract_wbi_keys(nav)
            if wbi_keys is None:
                nav = await app._fetch_nav(context)
                wbi_keys = app._extract_wbi_keys(nav)

            if params["sourceType"] == "playlist":
                playlist_name, songs = await app._load_playlist(context, params["playlistUrl"])
                self._emit(job, {"type": "log", "message": f"已解析歌单《{playlist_name}》，共 {len(songs)} 首歌曲"})
                if len(songs) > app.MAX_SONGS:
                    songs = songs[:app.MAX_SONGS]
                    self._emit(job, {"type": "log", "message": f"歌单超过上限，仅保留前 {app.MAX_SONGS} 首"})
            else:
                songs = [app.SongQuery(title=keyword) for keyword in params["keywords"]]
            if params.get("limit"):
                songs = songs[: params["limit"]]
            if not songs:
                raise app.ApiError("没有可搜索的歌曲")
            job["total"] = len(songs)
            pages = params["pages"]
            self._emit(
                job,
                {
                    "type": "log",
                    "message": f"开始搜索 {len(songs)} 首歌曲：每首抓取 {pages} 页，并发 {config.concurrency}",
                },
            )

            csrf = ""
            folder_id = 0
            folder_title = ""
            existing_ids: set[int] = set()
            if not params["dryRun"]:
                csrf = await app._get_csrf(context)
                if params["folderMode"] == "existing":
                    folder_id = int(params["folderId"])
                    folder_title = str(params["folderTitle"])
                else:
                    title = str(params["newFolderName"])
                    folders = await app._list_folders(context, params["mid"])
                    existing = next((folder for folder in folders if str(folder.get("title")) == title), None)
                    if existing is not None:
                        folder_id = int(existing["id"])
                        folder_title = title
                        self._emit(job, {"type": "log", "message": f"已存在同名收藏夹「{title}」，将直接使用"})
                    else:
                        folder_id = await app._create_folder(context, csrf, title)
                        folder_title = title
                existing_ids = await app._fetch_existing_ids(context, folder_id)
                self._emit(job, {"type": "log", "message": f"目标收藏夹：「{folder_title}」"})

            semaphore = asyncio.Semaphore(config.concurrency)
            total = len(songs)
            completed = 0
            progress_lock = asyncio.Lock()

            async def search_one(query: app.SongQuery) -> app.OutputRow:
                nonlocal completed
                row = await app._search_keyword(
                    context,
                    query,
                    pages,
                    config.search_page_delay_seconds,
                    semaphore,
                    wbi_keys,
                    config.priority_keywords,
                )
                async with progress_lock:
                    completed += 1
                    self._emit(
                        job,
                        {
                            "type": "search",
                            "index": completed,
                            "total": total,
                            "songTitle": row.song_title,
                            "songArtist": row.song_artist,
                            "status": row.status,
                            "label": app.STATUS_LABELS.get(row.status, row.status),
                            "title": row.video.title if row.video else "",
                            "favorites": row.video.favorites if row.video else None,
                            "candidateCount": row.candidate_count,
                            "message": row.message,
                        },
                    )
                return row

            rows = list(await asyncio.gather(*[search_one(query) for query in songs]))
            app._mark_duplicate_rows(rows)

            if params["dryRun"]:
                for row in rows:
                    if row.status == "selected":
                        row.status = "dry_run"
                        row.message = "dry-run 模式，未执行收藏"
                for index, row in enumerate(rows, start=1):
                    self._emit(job, _row_event(index, row))
            else:
                for index, row in enumerate(rows, start=1):
                    if row.video is None or row.status != "selected":
                        self._emit(job, _row_event(index, row))
                        continue
                    if row.video.aid in existing_ids:
                        row.status = "already_favorited"
                        row.message = "已在收藏夹中，已跳过"
                        self._emit(job, _row_event(index, row))
                        continue
                    try:
                        status, message = await app._favorite_one(context, csrf, folder_id, row.video)
                        row.status = status
                        row.message = message
                        if status == "favorited":
                            existing_ids.add(row.video.aid)
                    except app.RiskControlError as exc:
                        row.status = "favorite_failed"
                        row.message = str(exc)
                        self._emit(job, _row_event(index, row))
                        for rest_index in range(index + 1, len(rows) + 1):
                            rest = rows[rest_index - 1]
                            if rest.status == "selected":
                                rest.status = "not_processed"
                                rest.message = "因风控中止，未执行收藏"
                            self._emit(job, _row_event(rest_index, rest))
                        break
                    self._emit(job, _row_event(index, row))
                    await asyncio.sleep(config.favorite_delay_seconds)

            output_path = app._write_results(rows, app.RESULTS_DIR)
            summary = _summary_text(rows, params["dryRun"])
            job["summary"] = summary
            job["csv"] = output_path.name
            self._emit(job, {"type": "done", "summary": summary, "csv": output_path.name})
            job["status"] = "done"
        except app.NeteaseAuthError:
            message = (
                "该网易云歌单为隐私歌单，需要登录网易云音乐后才能读取。"
                "请点击页面右上角的「登录网易云」扫码登录后重试。"
            )
            job["status"] = "error"
            job["error"] = message
            self._emit(job, {"type": "error", "message": message})
        except app.AppError as exc:
            job["status"] = "error"
            job["error"] = str(exc)
            self._emit(job, {"type": "error", "message": str(exc)})
        except PlaywrightError:
            job["status"] = "error"
            job["error"] = "浏览器操作失败，请刷新页面后重试"
            self._emit(job, {"type": "error", "message": job["error"]})
        except Exception as exc:
            job["status"] = "error"
            job["error"] = f"任务执行失败：{exc.__class__.__name__}"
            self._emit(job, {"type": "error", "message": job["error"]})


class Handler(BaseHTTPRequestHandler):
    """本地网页版 HTTP 处理器。"""

    server_version = "BilibiliFavWeb/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        """保持控制台简洁，不输出逐条访问日志。"""

    def _backend(self) -> Backend:
        return self.server.backend  # type: ignore[attr-defined]

    def _host_allowed(self) -> bool:
        """限制 Host 必须是本机地址，防止 DNS 重绑定。"""
        host = (self.headers.get("Host") or "").strip().lower()
        port = self.server.server_address[1]
        return host in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _send_bytes(self, status: int, body: bytes, content_type: str, extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _serve_index(self) -> None:
        try:
            body = WEB_INDEX.read_bytes()
        except OSError:
            self._send_json(500, {"error": "未找到页面文件 web/index.html"})
            return
        csp = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'"
        )
        self._send_bytes(
            200,
            body,
            "text/html; charset=utf-8",
            {
                "Content-Security-Policy": csp,
                "X-Frame-Options": "DENY",
            },
        )

    def _serve_download(self, name: str) -> None:
        if not CSV_NAME_PATTERN.match(name):
            self._send_json(400, {"error": "文件名无效"})
            return
        results_dir = app.RESULTS_DIR.resolve()
        path = (results_dir / name).resolve()
        if path.parent != results_dir or not path.is_file():
            self._send_json(404, {"error": "结果文件不存在"})
            return
        try:
            body = path.read_bytes()
        except OSError:
            self._send_json(500, {"error": "读取结果文件失败"})
            return
        self._send_bytes(
            200,
            body,
            "text/csv; charset=utf-8",
            {"Content-Disposition": f'attachment; filename="{name}"'},
        )

    def do_GET(self) -> None:
        if not self._host_allowed():
            self._send_json(403, {"error": "forbidden"})
            return
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        backend = self._backend()
        if path in ("/", "/index.html"):
            self._serve_index()
            return
        if path == "/api/status":
            self._handle_json(lambda: backend.call(backend.status(), timeout=150.0))
            return
        if path == "/api/folders":
            self._handle_json(lambda: backend.call(backend.folders(), timeout=150.0))
            return
        if path == "/api/netease":
            self._handle_json(lambda: backend.call(backend.netease_status(), timeout=60.0))
            return
        if path == "/api/job":
            job_id = (query.get("id") or [""])[0]
            since_text = (query.get("since") or ["0"])[0]
            try:
                since = max(0, int(since_text))
            except ValueError:
                since = 0
            snapshot = backend.job_snapshot(job_id, since)
            if snapshot is None:
                self._send_json(404, {"error": "任务不存在"})
                return
            self._send_json(200, snapshot)
            return
        if path == "/api/download":
            self._serve_download((query.get("name") or [""])[0])
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:
        if not self._host_allowed():
            self._send_json(403, {"error": "forbidden"})
            return
        if self.headers.get("X-Requested-With") != "bilibili-fav":
            self._send_json(403, {"error": "forbidden"})
            return
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            host = (self.headers.get("Host") or "").strip()
            if origin.rstrip("/") != f"http://{host}":
                self._send_json(403, {"error": "forbidden"})
                return
        parsed = urlparse(self.path)
        if parsed.path not in {"/api/start", "/api/netease-login"}:
            self._send_json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json(413, {"error": "请求内容过大或为空"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "请求内容不是有效 JSON"})
            return
        if not isinstance(payload, dict):
            self._send_json(400, {"error": "请求内容格式错误"})
            return

        backend = self._backend()
        if parsed.path == "/api/netease-login":
            self._handle_json(lambda: backend.call(backend.netease_login(), timeout=60.0))
            return
        if backend.job is not None and backend.job["status"] == "running":
            self._send_json(409, {"error": "已有任务正在运行，请等待完成"})
            return
        self._handle_json(lambda: backend.call(backend.start_job(payload), timeout=150.0))

    def _handle_json(self, producer: Any) -> None:
        try:
            result = producer()
        except app.RiskControlError as exc:
            self._send_json(429, {"error": str(exc)})
            return
        except app.ConfigError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        except app.AuthError as exc:
            self._send_json(401, {"error": str(exc)})
            return
        except app.ApiError as exc:
            message = str(exc)
            status = 409 if "正在运行" in message else 400
            self._send_json(status, {"error": message})
            return
        except (app.AppError, PlaywrightError) as exc:
            self._send_json(500, {"error": str(exc) if isinstance(exc, app.AppError) else "浏览器操作失败，请重试"})
            return
        except Exception:
            self._send_json(500, {"error": "服务器内部错误"})
            return
        self._send_json(200, result)


class WebServer(ThreadingHTTPServer):
    """支持并发请求并挂载后端的本地服务器。"""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], handler: type[BaseHTTPRequestHandler]) -> None:
        super().__init__(server_address, handler)
        self.backend: Backend | None = None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析网页版启动参数。"""
    parser = argparse.ArgumentParser(description="B 站歌单批量收藏 - 本地网页版")
    parser.add_argument("--port", type=int, default=8765, help="监听端口，默认 8765")
    parser.add_argument("--config", default=None, help="配置文件路径，默认程序同目录的 config.json")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """启动本地网页服务。"""
    args = parse_args(argv)
    if not 1024 <= args.port <= 65535:
        print("端口必须在 1024..65535 之间", file=sys.stderr)
        return 1
    app_args = app.parse_args(["--config", args.config]) if args.config else app.parse_args([])
    try:
        config = app._build_config(app_args)
    except app.ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 1

    httpd: WebServer | None = None
    for offset in range(10):
        try:
            httpd = WebServer(("127.0.0.1", args.port + offset), Handler)
            break
        except OSError:
            continue
    if httpd is None:
        print("端口被占用，请关闭占用端口的程序或使用 --port 指定其他端口", file=sys.stderr)
        return 1

    port = httpd.server_address[1]
    backend = Backend(config)
    httpd.backend = backend
    url = f"http://127.0.0.1:{port}/"
    print(f"网页版已启动：{url}")
    print("使用期间请勿关闭此窗口；按 Ctrl+C 结束服务。")
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()
        backend.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
