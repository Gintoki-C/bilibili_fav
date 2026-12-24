"""按歌单或歌名批量搜索 B 站视频，并将每首歌下收藏量最高的视频加入指定收藏夹。

支持 Apple Music 与网易云音乐歌单（公开歌单直接解析，隐私歌单需先登录网易云音乐）。
运行时会交互式询问歌单链接、处理范围、抓取页数和目标收藏夹；
首次运行需在弹出的浏览器中手动登录 B 站一次，登录态保存在本地浏览器目录。
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import html
import json
import math
import re
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from playwright.async_api import (
    BrowserContext,
    Page,
    Playwright,
    async_playwright,
)
from playwright.async_api import Error as PlaywrightError


if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent
RESULTS_DIR = BASE_DIR / "results"
DEFAULT_CONFIG_NAME = "config.json"

HOME_URL = "https://www.bilibili.com/"
SEARCH_API_PLAIN = "https://api.bilibili.com/x/web-interface/search/type"
SEARCH_API_WBI = "https://api.bilibili.com/x/web-interface/wbi/search/type"
SEARCH_PAGE_SIZE = 42
SEARCH_REFERER = "https://search.bilibili.com/video"
SEARCH_HEADERS = {
    "Referer": SEARCH_REFERER,
    "Origin": "https://search.bilibili.com",
}
NAV_API = "https://api.bilibili.com/x/web-interface/nav"
FOLDER_LIST_API = "https://api.bilibili.com/x/v3/fav/folder/created/list-all?up_mid={mid}"
FOLDER_ADD_API = "https://api.bilibili.com/x/v3/fav/folder/add"
FAV_IDS_API = "https://api.bilibili.com/x/v3/fav/resource/ids?media_id={media_id}&platform=web"
FAV_DEAL_API = "https://api.bilibili.com/x/v3/fav/resource/deal"

APPLE_PLAYLIST_HOSTS = {"music.apple.com", "geo.music.apple.com"}
APPLE_HEADERS = {
    "Accept-Language": "zh-CN,zh;q=0.9",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}
SERIALIZED_DATA_PATTERN = re.compile(
    r'<script[^>]*\bid="serialized-server-data"[^>]*>(.*?)</script>',
    re.S | re.I,
)
HTML_TITLE_PATTERN = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)

NETEASE_PLAYLIST_HOSTS = {
    "163cn.tv",
    "www.163cn.tv",
    "music.163.com",
    "y.music.163.com",
    "m.music.163.com",
}
NETEASE_HOME_URL = "https://music.163.com/"
NETEASE_PLAYLIST_API = "https://music.163.com/api/v6/playlist/detail"
NETEASE_ACCOUNT_API = "https://music.163.com/api/nuser/account/get"
NETEASE_HEADERS = {
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://music.163.com/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}
NETEASE_ANON_COOKIES = {"os": "pc", "appver": "2.9.7"}
NETEASE_TIMEOUT_MS = 30000
NETEASE_PLAYLIST_ID_PATTERNS = (
    re.compile(r"playlist[?][^\"'\s<>]*\bid=(\d{5,})"),
    re.compile(r"playlist/(\d{5,})"),
)

API_HEADERS = {
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
}
API_TIMEOUT_MS = 20000
NAV_TIMEOUT_MS = 20000
SEARCH_TIMEOUT_MS = 30000
APPLE_TIMEOUT_MS = 40000

MAX_MANUAL_KEYWORDS = 50
MAX_SONGS = 500
MAX_FOLDER_NAME_LENGTH = 50
MAX_KEYWORD_LENGTH = 100
MAX_PRIORITY_KEYWORDS = 20
MAX_PRIORITY_KEYWORD_LENGTH = 30
DEFAULT_PRIORITY_KEYWORDS = ["百万级录音棚", "4K60FPS", "Hi-Res", "官方"]
BROWSER_CHANNELS = ("auto", "chromium", "msedge", "chrome")
HTML_TAG_PATTERN = re.compile(r"<[^>]+>")
WHITESPACE_PATTERN = re.compile(r"\s+")
BRACKET_PATTERN = re.compile(r"[\(（\[\【].*?[\)）\]\】]")
CJK_PATTERN = re.compile(r"[\u3400-\u9fff]")
ARTIST_SPLIT_PATTERN = re.compile(r"[,，、/&]|\bfeat\.?\b|\bft\.?\b", re.I)
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

STATUS_LABELS = {
    "selected": "已选中",
    "dry_run": "未收藏(dry-run)",
    "favorited": "已加入收藏夹",
    "already_favorited": "已在收藏夹",
    "duplicate": "重复命中",
    "favorite_failed": "收藏失败",
    "not_processed": "未处理",
    "search_failed": "搜索失败",
    "no_result": "无结果",
    "no_relevant": "无相关结果",
}


class AppError(Exception):
    """应用运行期错误的基类。"""


class ConfigError(AppError):
    """配置或命令行参数不合法。"""


class AuthError(AppError):
    """登录态失效或缺少必要 Cookie。"""


class NeteaseAuthError(AuthError):
    """需要登录网易云音乐才能读取歌单。"""


class ApiError(AppError):
    """上游接口调用或页面解析失败。"""


class RiskControlError(AppError):
    """触发 B 站风控。"""


@dataclass(slots=True)
class AppConfig:
    """运行所需的全部配置，命令行参数优先于配置文件。"""

    playlist_url: str | None
    keyword_list: list[str]
    folder_name: str | None
    song_limit: int | None
    pages_per_keyword: int
    pages_explicit: bool
    concurrency: int
    search_page_delay_seconds: float
    favorite_delay_seconds: float
    priority_keywords: list[str]
    auto_create_folder: bool
    browser_profile_dir: Path
    browser_channel: str
    dry_run: bool


@dataclass(slots=True)
class SongQuery:
    """一首待搜索的歌曲或一条手写关键词。"""

    title: str
    artist: str = ""

    @property
    def keyword(self) -> str:
        """拼出用于 B 站搜索的关键词并限制长度。"""
        return f"{self.title} {self.artist}".strip()[:MAX_KEYWORD_LENGTH]


@dataclass(slots=True)
class Video:
    """搜索接口返回的视频条目。"""

    keyword: str
    aid: int
    bvid: str
    title: str
    author: str
    favorites: int
    play: int
    url: str


@dataclass(slots=True)
class OutputRow:
    """单首歌曲的最终处理结果。"""

    keyword: str
    song_title: str
    song_artist: str
    video: Video | None
    candidate_count: int
    status: str
    message: str = ""


def _normalize_text(value: str) -> str:
    """去除方向控制字符并压缩空白。"""
    cleaned = value.replace("\u200e", "").replace("\u200f", "").replace("\ufeff", "")
    return WHITESPACE_PATTERN.sub(" ", cleaned).strip()


def _contains_control_chars(text: str) -> bool:
    """判断字符串是否包含控制字符。"""
    return any(ord(char) < 32 or ord(char) == 127 for char in text)


def _is_apple_music_url(value: str) -> bool:
    """仅允许 https 协议的 Apple Music 域名链接。"""
    try:
        parsed = urlparse(value)
    except ValueError:
        return False
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in APPLE_PLAYLIST_HOSTS


def _is_netease_url(value: str) -> bool:
    """仅允许 https 协议的网易云音乐域名链接。"""
    try:
        parsed = urlparse(value)
    except ValueError:
        return False
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in NETEASE_PLAYLIST_HOSTS


def _is_playlist_url(value: str) -> bool:
    """判断是否为受支持的歌单链接。"""
    return _is_apple_music_url(value) or _is_netease_url(value)


def _extract_netease_playlist_id(value: str) -> str | None:
    """从网易云链接（含 hash 路由与查询参数）中提取歌单 ID。"""
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"}:
        return None
    if (parsed.hostname or "").lower() not in NETEASE_PLAYLIST_HOSTS:
        return None
    candidates: list[str] = list(parse_qs(parsed.query).get("id") or [])
    if parsed.fragment and "?" in parsed.fragment:
        candidates.extend(parse_qs(parsed.fragment.split("?", 1)[1]).get("id") or [])
    for candidate in candidates:
        cleaned = candidate.strip()
        if cleaned.isdigit() and len(cleaned) >= 5:
            return cleaned
    return None


def _read_int(raw: dict[str, Any], key: str, default: int, minimum: int, maximum: int) -> int:
    """读取整数配置项，并做布尔值与范围校验。"""
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"配置项 {key} 必须是整数")
    if not minimum <= value <= maximum:
        raise ConfigError(f"配置项 {key} 必须在 {minimum}..{maximum} 之间")
    return value


def _read_number(raw: dict[str, Any], key: str, default: float, minimum: float, maximum: float) -> float:
    """读取浮点配置项，校验有限性与范围。"""
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"配置项 {key} 必须是数字")
    number = float(value)
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise ConfigError(f"配置项 {key} 必须在 {minimum}..{maximum} 之间")
    return number


def _read_bool(raw: dict[str, Any], key: str, default: bool) -> bool:
    """读取布尔配置项。"""
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"配置项 {key} 必须是 true 或 false")
    return value


def _validate_folder_name(name: str) -> str:
    """校验收藏夹名称。"""
    cleaned = name.strip()
    if not cleaned:
        raise ConfigError("收藏夹名称不能为空")
    if len(cleaned) > MAX_FOLDER_NAME_LENGTH:
        raise ConfigError(f"收藏夹名称过长（最多 {MAX_FOLDER_NAME_LENGTH} 个字符）")
    if _contains_control_chars(cleaned):
        raise ConfigError("收藏夹名称不能包含控制字符")
    return cleaned


def _clean_manual_keywords(items: list[str]) -> list[str]:
    """校验并去重手写关键词。"""
    keywords: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ConfigError("关键词必须是字符串")
        keyword = item.strip()
        if not keyword:
            continue
        if len(keyword) > MAX_KEYWORD_LENGTH:
            raise ConfigError(f"关键词过长（最多 {MAX_KEYWORD_LENGTH} 个字符）")
        if _contains_control_chars(keyword):
            raise ConfigError("关键词不能包含控制字符")
        if keyword not in keywords:
            keywords.append(keyword)
    if len(keywords) > MAX_MANUAL_KEYWORDS:
        raise ConfigError(f"关键词数量过多（最多 {MAX_MANUAL_KEYWORDS} 个）")
    return keywords


def _clean_priority_keywords(items: list[Any]) -> list[str]:
    """校验并去重标题优先词，保留用户给定的先后顺序。"""
    priority_keywords: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ConfigError("优先词必须是字符串")
        term = item.strip()
        if not term:
            continue
        if len(term) > MAX_PRIORITY_KEYWORD_LENGTH:
            raise ConfigError(f"优先词过长（最多 {MAX_PRIORITY_KEYWORD_LENGTH} 个字符）")
        if _contains_control_chars(term):
            raise ConfigError("优先词不能包含控制字符")
        if term not in priority_keywords:
            priority_keywords.append(term)
    if len(priority_keywords) > MAX_PRIORITY_KEYWORDS:
        raise ConfigError(f"优先词数量过多（最多 {MAX_PRIORITY_KEYWORDS} 个）")
    return priority_keywords


def _build_config(args: argparse.Namespace) -> AppConfig:
    """合并配置文件与命令行参数并完成校验；歌单和收藏夹留空时改由运行时交互输入。"""
    config_value = args.config or DEFAULT_CONFIG_NAME
    config_path = Path(config_value).expanduser()
    if not config_path.is_absolute():
        config_path = BASE_DIR / config_path
    raw: dict[str, Any] = {}
    if config_path.is_file():
        try:
            loaded = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"读取配置文件失败：{config_path}（{exc.__class__.__name__}）") from exc
        if not isinstance(loaded, dict):
            raise ConfigError("配置文件内容必须是 JSON 对象")
        raw = loaded
    elif args.config is not None:
        raise ConfigError(f"配置文件不存在：{config_path}")

    if args.keywords is not None and args.playlist is not None:
        raise ConfigError("--keywords 与 --playlist 不能同时使用")
    if args.pages is not None:
        raw["pages_per_keyword"] = args.pages
    if args.concurrency is not None:
        raw["concurrency"] = args.concurrency
    if args.search_delay is not None:
        raw["search_page_delay_seconds"] = args.search_delay
    if args.fav_delay is not None:
        raw["favorite_delay_seconds"] = args.fav_delay
    if args.profile_dir is not None:
        raw["browser_profile_dir"] = args.profile_dir
    if args.channel is not None:
        raw["browser_channel"] = args.channel
    if args.auto_create_folder:
        raw["auto_create_folder"] = True

    playlist_url: str | None = None
    if args.playlist is not None:
        playlist_url = args.playlist.strip()
        if not playlist_url:
            raise ConfigError("--playlist 不能为空")
    else:
        default_playlist = raw.get("default_playlist_url", "")
        if not isinstance(default_playlist, str):
            raise ConfigError("default_playlist_url 必须是字符串")
        playlist_url = default_playlist.strip() or None
    if playlist_url is not None and not _is_playlist_url(playlist_url):
        raise ConfigError(
            "歌单链接必须是 Apple Music（https://music.apple.com/...）"
            "或网易云音乐（https://music.163.com/...、https://163cn.tv/...）的歌单链接"
        )

    keyword_list = _clean_manual_keywords(list(args.keywords)) if args.keywords is not None else []
    if args.keywords is not None and not keyword_list:
        raise ConfigError("--keywords 至少需要一个有效关键词")

    folder_name: str | None = None
    if args.folder is not None:
        folder_name = _validate_folder_name(args.folder)

    song_limit: int | None = None
    if args.limit is not None:
        if isinstance(args.limit, bool) or not 1 <= args.limit <= MAX_SONGS:
            raise ConfigError(f"--limit 必须在 1..{MAX_SONGS} 之间")
        song_limit = args.limit

    pages_per_keyword = _read_int(raw, "pages_per_keyword", 2, 1, 10)
    concurrency = _read_int(raw, "concurrency", 2, 1, 5)
    search_page_delay_seconds = _read_number(raw, "search_page_delay_seconds", 2.5, 0.5, 30.0)
    favorite_delay_seconds = _read_number(raw, "favorite_delay_seconds", 1.5, 0.5, 30.0)
    priority_raw = (
        list(args.priority)
        if args.priority is not None
        else raw.get("preferred_title_keywords", DEFAULT_PRIORITY_KEYWORDS)
    )
    if not isinstance(priority_raw, list):
        raise ConfigError("preferred_title_keywords 必须是字符串数组")
    priority_keywords = _clean_priority_keywords(priority_raw)
    auto_create_folder = _read_bool(raw, "auto_create_folder", False)

    profile_value = raw.get("browser_profile_dir", ".browser_profile")
    if not isinstance(profile_value, str) or not profile_value.strip():
        raise ConfigError("browser_profile_dir 必须是非空字符串")
    profile_path = Path(profile_value.strip()).expanduser()
    if not profile_path.is_absolute():
        profile_path = BASE_DIR / profile_path
    browser_profile_dir = profile_path.resolve()
    if browser_profile_dir.exists() and not browser_profile_dir.is_dir():
        raise ConfigError("browser_profile_dir 指向的不是目录")

    browser_channel = raw.get("browser_channel", "auto")
    if browser_channel not in BROWSER_CHANNELS:
        raise ConfigError(f"browser_channel 只能是 {' / '.join(BROWSER_CHANNELS)}")

    return AppConfig(
        playlist_url=playlist_url,
        keyword_list=keyword_list,
        folder_name=folder_name,
        song_limit=song_limit,
        pages_per_keyword=pages_per_keyword,
        pages_explicit=args.pages is not None,
        concurrency=concurrency,
        search_page_delay_seconds=search_page_delay_seconds,
        favorite_delay_seconds=favorite_delay_seconds,
        priority_keywords=priority_keywords,
        auto_create_folder=auto_create_folder,
        browser_profile_dir=browser_profile_dir,
        browser_channel=browser_channel,
        dry_run=bool(args.dry_run),
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(
        description="按 Apple Music / 网易云音乐歌单或歌名批量搜索 B 站视频，将每首歌下收藏量最高的视频加入指定收藏夹。",
    )
    parser.add_argument("--config", default=None, help="配置文件路径，默认程序同目录的 config.json")
    parser.add_argument("--playlist", help="Apple Music 或网易云音乐歌单链接；不传则在运行时交互输入")
    parser.add_argument("--keywords", nargs="+", help="直接指定搜索关键词列表；不传则在运行时交互输入")
    parser.add_argument("--folder", help="目标收藏夹名称；不传则在运行时从收藏夹列表中选择")
    parser.add_argument("--limit", type=int, help="只处理歌单前 N 首（1-500）")
    parser.add_argument("--pages", type=int, help="每首歌曲抓取的搜索页数（1-10）")
    parser.add_argument("--concurrency", type=int, help="并行搜索的歌曲数量（1-5）")
    parser.add_argument("--search-delay", type=float, help="同首歌曲翻页间隔秒数（0.5-30）")
    parser.add_argument("--fav-delay", type=float, help="收藏操作间隔秒数（0.5-30）")
    parser.add_argument("--priority", nargs="+", help="标题优先词列表，按顺序优先匹配（覆盖配置文件）")
    parser.add_argument("--profile-dir", help="浏览器持久化用户目录，默认 .browser_profile")
    parser.add_argument("--channel", choices=BROWSER_CHANNELS, help="浏览器通道，auto 会依次尝试内置 Chromium、Edge、Chrome")
    parser.add_argument("--auto-create-folder", action="store_true", help="--folder 指定的收藏夹不存在时自动新建")
    parser.add_argument("--dry-run", action="store_true", help="只搜索并输出结果，不执行收藏")
    parser.add_argument("--check-env", action="store_true", help="检查浏览器与 B 站接口连通性后退出")
    parser.add_argument("--netease-login", action="store_true", help="打开浏览器完成网易云音乐扫码登录后退出")
    return parser.parse_args(argv)


async def _prompt(message: str) -> str:
    """在终端等待用户输入一行内容。"""
    try:
        return str(await asyncio.to_thread(input, message)).strip()
    except EOFError as exc:
        raise AppError("输入已结束，已取消操作") from exc


async def _parse_api_response(response: Any, action: str) -> dict[str, Any]:
    """校验 B 站 API 响应状态与业务码。"""
    if response.status == 412:
        raise RiskControlError(f"{action}触发风控（HTTP 412），请稍后再试或增大间隔")
    if response.status != 200:
        raise ApiError(f"{action}失败：HTTP {response.status}")
    try:
        payload = await response.json()
    except Exception as exc:
        raise ApiError(f"{action}失败：接口返回非 JSON") from exc
    if not isinstance(payload, dict):
        raise ApiError(f"{action}失败：接口返回格式异常")
    if payload.get("code") != 0:
        code = payload.get("code")
        message = str(payload.get("message") or "").strip()
        raise ApiError(f"{action}失败：code={code} {message}".strip())
    return payload


async def _fetch_nav(context: BrowserContext) -> dict[str, Any]:
    """获取当前登录信息，未登录时返回 isLogin=False，同时保留 wbi_img 签名密钥。"""
    try:
        response = await context.request.get(NAV_API, headers=API_HEADERS, timeout=NAV_TIMEOUT_MS)
    except PlaywrightError as exc:
        raise ApiError("获取登录状态失败：无法连接 B 站接口") from exc
    if response.status == 412:
        raise RiskControlError("获取登录状态触发风控（HTTP 412）")
    if response.status != 200:
        raise ApiError(f"获取登录状态失败：HTTP {response.status}")
    try:
        payload = await response.json()
    except Exception as exc:
        raise ApiError("获取登录状态失败：接口返回非 JSON") from exc
    if not isinstance(payload, dict):
        raise ApiError("获取登录状态失败：接口返回格式异常")
    code = payload.get("code")
    data = payload.get("data")
    if code == -101:
        result = dict(data) if isinstance(data, dict) else {}
        result["isLogin"] = False
        return result
    if code != 0:
        raise ApiError(f"获取登录状态失败：code={code} {payload.get('message', '')}".strip())
    return data if isinstance(data, dict) else {"isLogin": False}


async def _ensure_logged_in(context: BrowserContext) -> dict[str, Any]:
    """确认登录态；未登录时等待用户在浏览器中手动登录。"""
    home_page: Page = context.pages[0] if context.pages else await context.new_page()
    try:
        await home_page.goto(HOME_URL, wait_until="domcontentloaded", timeout=60000)
    except PlaywrightError as exc:
        raise ApiError("打开 B 站首页失败，请检查网络连接") from exc

    nav = await _fetch_nav(context)
    if not nav.get("isLogin"):
        print("检测到未登录，请在已打开的浏览器窗口中扫码或密码登录。")
        await _prompt("登录完成后回到本窗口按回车键继续...")
        nav = await _fetch_nav(context)
        if not nav.get("isLogin"):
            raise AuthError("仍未检测到登录状态，请确认登录成功后重试")
    print(f"已登录账号：{nav.get('uname', '未知用户')}")
    return nav


async def _get_csrf(context: BrowserContext) -> str:
    """从浏览器 Cookie 中读取 bili_jct，作为收藏接口的 csrf 参数。"""
    cookies = await context.cookies("https://www.bilibili.com")
    for cookie in cookies:
        if cookie.get("name") == "bili_jct":
            value = str(cookie.get("value") or "")
            if value:
                return value
    raise AuthError("缺少 bili_jct Cookie，请确认已登录 B 站")


def _parse_apple_playlist_html(page_html: str) -> tuple[str, list[SongQuery]]:
    """从 Apple Music 歌单页面的 serialized-server-data 中解析歌名与歌手。"""
    match = SERIALIZED_DATA_PATTERN.search(page_html)
    if not match:
        raise ApiError("未能从 Apple Music 页面解析歌单数据，请确认链接是公开歌单")
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise ApiError("Apple Music 歌单数据格式异常") from exc
    entries = data.get("data") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ApiError("Apple Music 歌单数据结构异常")

    page_title = ""
    title_match = HTML_TITLE_PATTERN.search(page_html)
    if title_match:
        page_title = _normalize_text(html.unescape(HTML_TAG_PATTERN.sub("", title_match.group(1))))

    playlist_name = ""
    songs: list[SongQuery] = []
    for entry in entries:
        page_data = entry.get("data") if isinstance(entry, dict) else None
        sections = page_data.get("sections") if isinstance(page_data, dict) else None
        if not isinstance(sections, list):
            continue
        for section in sections:
            items = section.get("items") if isinstance(section, dict) else None
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                item_id = str(item.get("id") or "")
                if item_id.startswith("playlist-detail-header"):
                    header_title = item.get("title")
                    if not playlist_name and isinstance(header_title, str) and header_title.strip():
                        playlist_name = _normalize_text(html.unescape(header_title))
                    continue
                descriptor = item.get("contentDescriptor")
                kind = descriptor.get("kind") if isinstance(descriptor, dict) else None
                if kind != "song" and not item_id.startswith("track-lockup"):
                    continue
                raw_title = item.get("title")
                if not isinstance(raw_title, str):
                    continue
                title = _normalize_text(html.unescape(raw_title))
                if not title:
                    continue
                artist = ""
                raw_artist = item.get("artistName")
                if isinstance(raw_artist, str) and raw_artist.strip():
                    artist = _normalize_text(html.unescape(raw_artist))
                else:
                    subtitle_links = item.get("subtitleLinks")
                    if isinstance(subtitle_links, list):
                        names: list[str] = []
                        for link in subtitle_links:
                            if isinstance(link, dict) and isinstance(link.get("title"), str):
                                name = _normalize_text(html.unescape(link["title"]))
                                if name and name not in names:
                                    names.append(name)
                        artist = ", ".join(names)
                songs.append(SongQuery(title=title[:MAX_KEYWORD_LENGTH], artist=artist[:MAX_KEYWORD_LENGTH]))

    playlist_name = playlist_name or page_title or "Apple Music 歌单"
    return playlist_name, _dedupe_queries(songs)


async def _load_apple_playlist(
    context: BrowserContext,
    url: str,
) -> tuple[str, list[SongQuery]]:
    """请求 Apple Music 歌单页面并解析歌曲列表。"""
    if not _is_apple_music_url(url):
        raise ApiError("仅支持 https://music.apple.com 的 Apple Music 歌单链接")
    try:
        response = await context.request.get(url, headers=APPLE_HEADERS, timeout=APPLE_TIMEOUT_MS)
    except PlaywrightError as exc:
        raise ApiError("打开 Apple Music 歌单失败：无法连接") from exc
    if response.status != 200:
        raise ApiError(f"打开 Apple Music 歌单失败：HTTP {response.status}")
    try:
        page_html = await response.text()
    except Exception as exc:
        raise ApiError("读取 Apple Music 歌单页面失败") from exc
    playlist_name, songs = _parse_apple_playlist_html(page_html)
    if not songs:
        raise ApiError("该歌单中未解析到歌曲，请确认歌单为公开歌单")
    return playlist_name, songs


async def _netease_cookie_header(context: BrowserContext) -> str:
    """拼接网易云请求所需的 Cookie：匿名标识 + 浏览器中已登录的 Cookie。"""
    pairs: dict[str, str] = dict(NETEASE_ANON_COOKIES)
    try:
        cookies = await context.cookies("https://music.163.com")
    except PlaywrightError:
        cookies = []
    for cookie in cookies:
        name = str(cookie.get("name") or "").strip()
        value = str(cookie.get("value") or "").replace("\r", "").replace("\n", "")
        if name and value:
            pairs[name] = value
    return "; ".join(f"{name}={value}" for name, value in pairs.items())


async def _fetch_netease_account(context: BrowserContext) -> dict[str, Any] | None:
    """读取网易云当前登录账号信息，未登录或失败时返回 None。"""
    headers = dict(NETEASE_HEADERS)
    headers["Cookie"] = await _netease_cookie_header(context)
    try:
        response = await context.request.get(NETEASE_ACCOUNT_API, headers=headers, timeout=NETEASE_TIMEOUT_MS)
    except PlaywrightError:
        return None
    if response.status != 200:
        return None
    try:
        payload = await response.json()
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("code") != 200:
        return None
    profile = payload.get("profile")
    return profile if isinstance(profile, dict) else None


async def _open_netease_login_page(context: BrowserContext) -> Page:
    """打开（或复用）网易云音乐登录页面，并自动点开扫码登录弹层。"""
    for page in context.pages:
        current = page.url or ""
        if "music.163.com" in current:
            try:
                await page.bring_to_front()
            except PlaywrightError:
                pass
            try:
                await page.locator("a.link.s-fc3").first.click(timeout=1500)
            except PlaywrightError:
                pass
            return page
    page = await context.new_page()
    try:
        await page.goto(NETEASE_HOME_URL, wait_until="domcontentloaded", timeout=60000)
    except PlaywrightError as exc:
        raise ApiError("打开网易云音乐登录页失败，请检查网络连接") from exc
    try:
        await page.locator("a.link.s-fc3").first.click(timeout=3000)
    except PlaywrightError:
        pass
    try:
        await page.bring_to_front()
    except PlaywrightError:
        pass
    return page


async def _ensure_netease_login(context: BrowserContext) -> dict[str, Any]:
    """命令行流程：打开网易云登录页，等待用户扫码登录并确认登录态。"""
    profile = await _fetch_netease_account(context)
    if profile is not None:
        print(f"网易云音乐已登录：{profile.get('nickname', '未知用户')}")
        return profile
    print("正在打开网易云音乐登录页，请在弹出的浏览器窗口中扫码登录。")
    await _open_netease_login_page(context)
    await _prompt("扫码登录完成后回到本窗口按回车键继续...")
    for _ in range(6):
        profile = await _fetch_netease_account(context)
        if profile is not None:
            break
        await asyncio.sleep(1.5)
    if profile is None:
        raise AuthError("仍未检测到网易云音乐登录状态，请确认扫码登录成功后重试")
    print(f"已登录网易云音乐：{profile.get('nickname', '未知用户')}")
    return profile


async def _load_netease_playlist(context: BrowserContext, url: str) -> tuple[str, list[SongQuery]]:
    """请求网易云音乐歌单接口并解析歌曲列表（含隐私歌单的登录态检测）。"""
    if not _is_netease_url(url):
        raise ApiError("仅支持网易云音乐的歌单链接（music.163.com 或 163cn.tv）")
    playlist_id = _extract_netease_playlist_id(url)
    if playlist_id is None:
        try:
            response = await context.request.get(
                url, headers=NETEASE_HEADERS, timeout=NETEASE_TIMEOUT_MS, max_redirects=10
            )
        except PlaywrightError as exc:
            raise ApiError("解析网易云短链失败：无法连接") from exc
        if response.status != 200:
            raise ApiError(f"解析网易云短链失败：HTTP {response.status}")
        final_url = response.url or ""
        playlist_id = _extract_netease_playlist_id(final_url)
        if playlist_id is None:
            try:
                page_html = await response.text()
            except Exception:
                page_html = ""
            for pattern in NETEASE_PLAYLIST_ID_PATTERNS:
                match = pattern.search(page_html) or pattern.search(final_url)
                if match:
                    playlist_id = match.group(1)
                    break
        if playlist_id is None:
            raise ApiError("无法从网易云链接中解析歌单 ID，请确认是歌单分享链接")

    headers = dict(NETEASE_HEADERS)
    headers["Cookie"] = await _netease_cookie_header(context)
    playlist_name = ""
    track_count: int | None = None
    tracks: list[dict[str, Any]] = []
    seen_ids: set[Any] = set()
    for _ in range(5):
        api_url = f"{NETEASE_PLAYLIST_API}?id={playlist_id}&n=1000&s={len(tracks)}"
        try:
            response = await context.request.get(api_url, headers=headers, timeout=NETEASE_TIMEOUT_MS)
        except PlaywrightError as exc:
            raise ApiError("读取网易云歌单失败：无法连接") from exc
        if response.status != 200:
            raise ApiError(f"读取网易云歌单失败：HTTP {response.status}")
        try:
            payload = await response.json()
        except Exception as exc:
            raise ApiError("读取网易云歌单失败：接口返回非 JSON") from exc
        if not isinstance(payload, dict):
            raise ApiError("读取网易云歌单失败：接口返回格式异常")
        code = payload.get("code")
        if code != 200:
            message = str(payload.get("message") or payload.get("msg") or "").strip()
            if code in {401, 20001, 301}:
                raise NeteaseAuthError(
                    f"该网易云歌单需要登录网易云音乐后才能读取（{message or '未登录'}）"
                )
            raise ApiError(f"读取网易云歌单失败：code={code} {message}".strip())
        playlist = payload.get("playlist")
        if not isinstance(playlist, dict):
            raise ApiError("网易云歌单数据结构异常")
        if not playlist_name:
            raw_name = playlist.get("name")
            if isinstance(raw_name, str) and raw_name.strip():
                playlist_name = _normalize_text(raw_name)
            raw_count = playlist.get("trackCount")
            if isinstance(raw_count, int) and raw_count >= 0:
                track_count = raw_count
        raw_tracks = playlist.get("tracks")
        if not isinstance(raw_tracks, list) or not raw_tracks:
            break
        added = 0
        for track in raw_tracks:
            if not isinstance(track, dict):
                continue
            track_id = track.get("id")
            if track_id is not None:
                if track_id in seen_ids:
                    continue
                seen_ids.add(track_id)
            tracks.append(track)
            added += 1
        if added == 0:
            break
        if track_count is not None and len(tracks) >= track_count:
            break
        if len(tracks) >= MAX_SONGS:
            break

    songs: list[SongQuery] = []
    for track in tracks[:MAX_SONGS]:
        raw_title = track.get("name")
        if not isinstance(raw_title, str):
            continue
        title = _normalize_text(html.unescape(raw_title))
        if not title:
            continue
        artist = ""
        raw_artists = track.get("ar")
        if isinstance(raw_artists, list):
            names: list[str] = []
            for item in raw_artists:
                if isinstance(item, dict) and isinstance(item.get("name"), str):
                    name = _normalize_text(html.unescape(item["name"]))
                    if name and name not in names:
                        names.append(name)
            artist = ", ".join(names)
        songs.append(SongQuery(title=title[:MAX_KEYWORD_LENGTH], artist=artist[:MAX_KEYWORD_LENGTH]))
    if not songs:
        raise ApiError("该网易云歌单中未解析到歌曲，请确认歌单内容")
    return playlist_name or "网易云歌单", _dedupe_queries(songs)


async def _load_playlist(context: BrowserContext, url: str) -> tuple[str, list[SongQuery]]:
    """按链接类型解析 Apple Music 或网易云音乐歌单。"""
    if _is_apple_music_url(url):
        return await _load_apple_playlist(context, url)
    if _is_netease_url(url):
        return await _load_netease_playlist(context, url)
    raise ApiError(
        "仅支持 Apple Music（https://music.apple.com/...）"
        "或网易云音乐（https://music.163.com/...、https://163cn.tv/...）的歌单链接"
    )


def _dedupe_queries(queries: list[SongQuery]) -> list[SongQuery]:
    """按搜索关键词去重，保留首次出现的顺序。"""
    seen: set[str] = set()
    result: list[SongQuery] = []
    for query in queries:
        key = query.keyword.casefold()
        if key and key not in seen:
            seen.add(key)
            result.append(query)
    return result


def _split_manual_keywords(raw: str) -> list[str]:
    """将用户手动输入的多个歌名按分号或换行拆分。"""
    parts = [part.strip() for part in re.split(r"[;\n]+", raw)]
    return _clean_manual_keywords(parts)


async def _prompt_song_source() -> tuple[str, str]:
    """交互询问歌单链接或手动歌名。"""
    print("请输入 Apple Music 或网易云音乐歌单链接，或直接输入歌名（多个用分号 ; 分隔）：")
    while True:
        raw = await _prompt("> ")
        if not raw:
            print("输入不能为空，请重新输入。")
            continue
        if raw.startswith("http://") or raw.startswith("https://"):
            if not _is_playlist_url(raw):
                print("仅支持 Apple Music（music.apple.com）或网易云音乐（music.163.com、163cn.tv）的歌单链接，请重新输入。")
                continue
            return "playlist", raw
        try:
            keywords = _split_manual_keywords(raw)
        except ConfigError as exc:
            print(f"{exc}，请重新输入。")
            continue
        if not keywords:
            print("未识别到有效歌名，请重新输入。")
            continue
        return "manual", raw


async def _select_songs(songs: list[SongQuery], limit: int | None, ask_range: bool) -> list[SongQuery]:
    """根据 --limit 或交互输入选择要处理的歌曲范围。"""
    if limit is not None:
        if limit > len(songs):
            raise ApiError(f"歌单只有 {len(songs)} 首歌曲，无法取前 {limit} 首")
        return songs[:limit]
    if not ask_range or len(songs) <= 1:
        return songs
    while True:
        raw = await _prompt(
            f"处理范围：回车=全部 {len(songs)} 首，输入 N=前 N 首，或起止序号（如 1-20）："
        )
        if not raw:
            return songs
        if raw.isdigit():
            count = int(raw)
            if 1 <= count <= len(songs):
                return songs[:count]
        elif "-" in raw:
            start_text, end_text = raw.split("-", maxsplit=1)
            start_text, end_text = start_text.strip(), end_text.strip()
            if start_text.isdigit() and end_text.isdigit():
                start, end = int(start_text), int(end_text)
                if 1 <= start <= end <= len(songs):
                    return songs[start - 1:end]
        print("输入无效，请重新输入。")


async def _choose_pages(default_pages: int, ask: bool) -> int:
    """交互询问每首歌曲抓取页数。"""
    if not ask:
        return default_pages
    while True:
        raw = await _prompt(
            f"每首歌曲抓取搜索页数（1-10，每页约 {SEARCH_PAGE_SIZE} 条，默认 {default_pages}，回车使用默认）："
        )
        if not raw:
            return default_pages
        if raw.isdigit():
            pages = int(raw)
            if 1 <= pages <= 10:
                return pages
        print("输入无效，请输入 1-10 之间的整数。")


def _extract_wbi_keys(nav: dict[str, Any]) -> tuple[str, str] | None:
    """从 nav 接口返回的 wbi_img 中提取 img_key 与 sub_key。"""
    wbi = nav.get("wbi_img")
    if not isinstance(wbi, dict):
        return None
    img_url = str(wbi.get("img_url") or "")
    sub_url = str(wbi.get("sub_url") or "")
    img_key = img_url.rsplit("/", 1)[-1].split(".")[0]
    sub_key = sub_url.rsplit("/", 1)[-1].split(".")[0]
    if not img_key or not sub_key:
        return None
    return img_key, sub_key


def _wbi_query(params: dict[str, Any], wbi_keys: tuple[str, str]) -> str:
    """按 B 站 WBI 规则对查询参数签名并生成查询串。"""
    img_key, sub_key = wbi_keys
    origin = img_key + sub_key
    mixin_key = "".join(origin[index] for index in MIXIN_KEY_ENC_TAB)[:32]
    signed = {key: str(value) for key, value in params.items()}
    signed["wts"] = str(int(time.time()))
    filtered = {
        key: "".join(char for char in value if char not in "!'()*")
        for key, value in sorted(signed.items())
    }
    query = urlencode(filtered)
    filtered["w_rid"] = hashlib.md5(f"{query}{mixin_key}".encode("utf-8")).hexdigest()
    return urlencode(filtered)


async def _request_search_json(
    context: BrowserContext,
    url: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """请求搜索接口并返回响应 JSON，网络或 HTTP 异常时返回错误说明。"""
    try:
        response = await context.request.get(url, headers=SEARCH_HEADERS, timeout=SEARCH_TIMEOUT_MS)
    except PlaywrightError:
        return None, "搜索请求失败：无法连接 B 站接口"
    if response.status == 412:
        raise RiskControlError("搜索接口返回 HTTP 412，触发风控，请稍后再试或增大间隔")
    if response.status == 403:
        raise RiskControlError("搜索接口返回 HTTP 403，可能触发风控")
    if response.status != 200:
        return None, f"搜索接口返回 HTTP {response.status}"
    try:
        payload = await response.json()
    except Exception:
        return None, "搜索接口返回非 JSON"
    if not isinstance(payload, dict):
        return None, "搜索接口返回格式异常"
    return payload, None


def _parse_search_payload(payload: dict[str, Any]) -> tuple[list[dict[str, Any]] | None, str | None]:
    """解析搜索接口返回；成功时返回原始条目列表，风控或业务错误时返回说明。"""
    code = payload.get("code")
    if code in (-412, -352):
        raise RiskControlError(f"搜索接口触发风控（code={code}），请稍后再试或增大间隔")
    if code != 0:
        message = str(payload.get("message") or "").strip()
        return None, f"搜索接口错误：code={code} {message}".strip()
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("result"), list):
        return [item for item in data["result"] if isinstance(item, dict)], None
    if isinstance(data, dict) and data.get("v_voucher"):
        return None, "搜索接口要求风控校验（v_voucher）"
    return [], None


async def _fetch_search_page(
    context: BrowserContext,
    keyword: str,
    page_no: int,
    wbi_keys: tuple[str, str] | None,
) -> tuple[list[dict[str, Any]], str | None]:
    """先走普通搜索接口，被风控时再用 WBI 签名接口兜底，返回单页原始条目。"""
    params = {
        "search_type": "video",
        "keyword": keyword,
        "page": page_no,
        "page_size": SEARCH_PAGE_SIZE,
        "order": "totalrank",
        "platform": "pc",
        "web_location": "1430654",
    }
    errors: list[str] = []

    plain_url = f"{SEARCH_API_PLAIN}?{urlencode(params)}"
    payload, error = await _request_search_json(context, plain_url)
    if error is not None:
        errors.append(error)
    elif payload is not None:
        items, parse_error = _parse_search_payload(payload)
        if items is not None:
            return items, None
        if parse_error:
            errors.append(parse_error)

    if wbi_keys is not None:
        wbi_url = f"{SEARCH_API_WBI}?{_wbi_query(params, wbi_keys)}"
        payload, error = await _request_search_json(context, wbi_url)
        if error is not None:
            errors.append(error)
        elif payload is not None:
            items, parse_error = _parse_search_payload(payload)
            if items is not None:
                return items, None
            if parse_error:
                errors.append(parse_error)

    unique_errors = list(dict.fromkeys(errors))
    return [], "；".join(unique_errors) if unique_errors else "搜索接口无有效响应"


def _to_int(value: Any) -> int:
    """将接口返回的数值字段安全转换为非负整数。"""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(value, 0)
    if isinstance(value, str):
        digits = value.strip()
        if digits.isdigit():
            return int(digits)
    return 0


def _parse_video(raw: dict[str, Any], keyword: str) -> Video | None:
    """将搜索接口条目解析为 Video，非视频条目返回 None。"""
    if raw.get("type") != "video":
        return None
    aid = _to_int(raw.get("aid")) or _to_int(raw.get("id"))
    if aid <= 0:
        return None
    title = html.unescape(HTML_TAG_PATTERN.sub("", str(raw.get("title") or ""))).strip()
    if not title:
        return None
    bvid = str(raw.get("bvid") or "").strip()
    url = f"https://www.bilibili.com/video/{bvid}" if bvid else f"https://www.bilibili.com/video/av{aid}"
    return Video(
        keyword=keyword,
        aid=aid,
        bvid=bvid,
        title=title,
        author=str(raw.get("author") or "").strip(),
        favorites=_to_int(raw.get("favorites")),
        play=_to_int(raw.get("play")),
        url=url,
    )


def _normalize_match_text(text: str) -> str:
    """为标题匹配做归一化：NFKC、小写，非字母数字统一转为空格。"""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    pieces: list[str] = []
    for char in normalized:
        category = unicodedata.category(char)
        if category[0] in ("L", "N"):
            pieces.append(char)
        else:
            pieces.append(" ")
    return WHITESPACE_PATTERN.sub(" ", "".join(pieces)).strip()


def _song_core_title(title: str) -> str:
    """去掉歌名中的括注（如影视插曲说明）后得到用于匹配的核心歌名。"""
    stripped = BRACKET_PATTERN.sub(" ", title)
    core = _normalize_match_text(stripped)
    return core or _normalize_match_text(title)


def _artist_tokens(artist: str) -> list[str]:
    """将歌手字段拆分为可逐个匹配的归一化名称。"""
    tokens: list[str] = []
    for part in ARTIST_SPLIT_PATTERN.split(artist):
        norm = _normalize_match_text(part)
        if not norm or len(norm.replace(" ", "")) < 2:
            continue
        if norm not in tokens:
            tokens.append(norm)
    return tokens


def _phrase_in_title(phrase_norm: str, title_norm: str) -> bool:
    """判断归一化短语是否出现在标题中；中文按词包含，英文按词边界连续匹配。"""
    if not phrase_norm or not title_norm:
        return False
    if CJK_PATTERN.search(phrase_norm):
        title_compact = title_norm.replace(" ", "")
        tokens = [token for token in phrase_norm.split(" ") if token]
        if len(tokens) <= 1:
            return phrase_norm.replace(" ", "") in title_compact
        return all(token in title_compact for token in tokens)
    pattern = rf"(?<![0-9a-z]){re.escape(phrase_norm)}(?![0-9a-z])"
    return re.search(pattern, title_norm) is not None


def _relevance_level(video_title: str, core_title: str, artist_tokens: list[str]) -> int:
    """计算候选视频标题与歌曲的相关性：2=歌名+歌手，1=仅歌名，0=不相关。"""
    title_norm = _normalize_match_text(video_title)
    if not title_norm:
        return 0
    core_compact = core_title.replace(" ", "")
    artist_matched = any(_phrase_in_title(token, title_norm) for token in artist_tokens)
    if len(core_compact) < 2:
        return 2 if artist_matched else 0
    if not _phrase_in_title(core_title, title_norm):
        return 0
    return 2 if artist_matched else 1


def _select_best_video(
    candidates: list[Video],
    query: SongQuery,
    priority_keywords: list[str],
) -> tuple[Video | None, int, str]:
    """过滤标题不相关视频，并按优先词顺序、歌手匹配、收藏量选出最佳视频。"""
    core_title = _song_core_title(query.title)
    artist_tokens = _artist_tokens(query.artist)
    scored = [
        (video, _relevance_level(video.title, core_title, artist_tokens))
        for video in candidates
    ]
    matched = [(video, level) for video, level in scored if level >= 1]
    if not matched:
        return None, 0, f"共 {len(candidates)} 条候选，标题均未匹配歌名《{query.title}》，已跳过"

    priority_pairs: list[tuple[str, str]] = []
    for term in priority_keywords:
        compact = _normalize_match_text(term).replace(" ", "")
        if compact:
            priority_pairs.append((term, compact))
    sentinel = len(priority_pairs)

    def priority_rank(video: Video) -> int:
        title_compact = _normalize_match_text(video.title).replace(" ", "")
        for index, (_, compact) in enumerate(priority_pairs):
            if compact in title_compact:
                return index
        return sentinel

    ranked = [(priority_rank(video), video, level) for video, level in matched]
    best_rank = min(rank for rank, _, _ in ranked)
    pool = [(video, level) for rank, video, level in ranked if rank == best_rank]
    best_video, best_level = max(
        pool, key=lambda pair: (pair[1], pair[0].favorites, pair[0].play, pair[0].aid)
    )

    notes: list[str] = []
    if priority_pairs:
        if best_rank < sentinel:
            notes.append(f"优先词命中「{priority_pairs[best_rank][0]}」")
        else:
            notes.append("未命中优先词，按歌手匹配与收藏量选择")
    if best_level < 2 and query.artist:
        notes.append("标题未匹配到歌手")
    if len(matched) < len(candidates):
        notes.append(f"共 {len(candidates)} 条候选，标题匹配 {len(matched)} 条")
    if best_rank < sentinel and len(pool) < len(matched):
        notes.append(f"同优先词候选 {len(pool)} 条")
    return best_video, len(pool), "；".join(notes)


async def _search_keyword(
    context: BrowserContext,
    query: SongQuery,
    pages_per_keyword: int,
    search_delay: float,
    semaphore: asyncio.Semaphore,
    wbi_keys: tuple[str, str] | None,
    priority_keywords: list[str],
) -> OutputRow:
    """抓取单首歌曲多页搜索结果，按相关性过滤后按优先词与收藏量选出最高的一条。"""
    keyword = query.keyword
    async with semaphore:
        try:
            videos: dict[int, Video] = {}
            last_error: str | None = None
            for page_no in range(1, pages_per_keyword + 1):
                items, error = await _fetch_search_page(context, keyword, page_no, wbi_keys)
                if error and not items:
                    await asyncio.sleep(search_delay)
                    items, error = await _fetch_search_page(context, keyword, page_no, wbi_keys)
                if error and not items:
                    last_error = error
                    break
                added = 0
                for raw in items:
                    video = _parse_video(raw, keyword)
                    if video and video.aid not in videos:
                        videos[video.aid] = video
                        added += 1
                if not items or (page_no > 1 and added == 0):
                    break
                if page_no < pages_per_keyword:
                    await asyncio.sleep(search_delay)

            if not videos:
                if last_error:
                    return OutputRow(keyword, query.title, query.artist, None, 0, "search_failed", last_error)
                return OutputRow(keyword, query.title, query.artist, None, 0, "no_result", "未找到视频")

            best, candidate_count, note = _select_best_video(list(videos.values()), query, priority_keywords)
            if best is None:
                return OutputRow(keyword, query.title, query.artist, None, 0, "no_relevant", note)
            if last_error:
                note = f"{note}；{last_error}" if note else last_error
            return OutputRow(keyword, query.title, query.artist, best, candidate_count, "selected", note)
        except RiskControlError as exc:
            return OutputRow(keyword, query.title, query.artist, None, 0, "search_failed", str(exc))
        except PlaywrightError as exc:
            return OutputRow(
                keyword,
                query.title,
                query.artist,
                None,
                0,
                "search_failed",
                f"浏览器异常：{exc.__class__.__name__}",
            )


async def _search_all(
    context: BrowserContext,
    config: AppConfig,
    wbi_keys: tuple[str, str] | None,
    songs: list[SongQuery],
    pages_per_keyword: int,
) -> list[OutputRow]:
    """并发抓取所有歌曲，并在每首完成时实时输出搜索进度。"""
    semaphore = asyncio.Semaphore(config.concurrency)
    total = len(songs)
    completed = 0
    progress_lock = asyncio.Lock()

    async def search_one(query: SongQuery) -> OutputRow:
        nonlocal completed
        row = await _search_keyword(
            context,
            query,
            pages_per_keyword,
            config.search_page_delay_seconds,
            semaphore,
            wbi_keys,
            config.priority_keywords,
        )
        async with progress_lock:
            completed += 1
            if row.video is not None:
                print(
                    f"[搜索 {completed}/{total}] 《{row.song_title}》 "
                    f"候选 {row.candidate_count} 条 → 选中：{row.video.title}"
                    f"（收藏 {row.video.favorites}）{(' | ' + row.message) if row.message else ''}"
                )
            else:
                label = STATUS_LABELS.get(row.status, row.status)
                print(f"[搜索 {completed}/{total}] 《{row.song_title}》 {label}：{row.message}")
        return row

    tasks = [search_one(query) for query in songs]
    return list(await asyncio.gather(*tasks))


def _mark_duplicate_rows(rows: list[OutputRow]) -> None:
    """标记多首歌曲命中同一视频的重复行，仅保留首个。"""
    seen: set[int] = set()
    for row in rows:
        video = row.video
        if video is None:
            continue
        if video.aid in seen:
            row.status = "duplicate"
            row.message = "与前面歌曲选中的视频相同，仅首个执行收藏"
        else:
            seen.add(video.aid)


async def _api_post_form(
    context: BrowserContext,
    url: str,
    form: dict[str, str],
    action: str,
    referer: str = "https://www.bilibili.com/",
) -> dict[str, Any]:
    """以表单方式 POST B 站写接口。"""
    headers = {**API_HEADERS, "Content-Type": "application/x-www-form-urlencoded", "Referer": referer}
    try:
        response = await context.request.post(
            url,
            data=urlencode(form),
            headers=headers,
            timeout=API_TIMEOUT_MS,
        )
    except PlaywrightError as exc:
        raise ApiError(f"{action}请求失败：无法连接 B 站接口") from exc
    return await _parse_api_response(response, action)


async def _api_get_json(context: BrowserContext, url: str, action: str) -> dict[str, Any]:
    """调用 B 站 GET 接口并校验响应。"""
    try:
        response = await context.request.get(url, headers=API_HEADERS, timeout=API_TIMEOUT_MS)
    except PlaywrightError as exc:
        raise ApiError(f"{action}请求失败：无法连接 B 站接口") from exc
    return await _parse_api_response(response, action)


async def _list_folders(context: BrowserContext, mid: int) -> list[dict[str, Any]]:
    """获取当前用户的收藏夹列表。"""
    payload = await _api_get_json(context, FOLDER_LIST_API.format(mid=mid), "获取收藏夹列表")
    data = payload.get("data")
    folders = data.get("list") if isinstance(data, dict) else None
    if not isinstance(folders, list):
        return []
    result: list[dict[str, Any]] = []
    for folder in folders:
        if not isinstance(folder, dict):
            continue
        folder_id = folder.get("id")
        title = folder.get("title")
        if isinstance(folder_id, int) and folder_id > 0 and isinstance(title, str) and title:
            result.append(folder)
    return result


async def _create_folder(context: BrowserContext, csrf: str, name: str) -> int:
    """新建收藏夹并返回收藏夹 ID。"""
    payload = await _api_post_form(
        context,
        FOLDER_ADD_API,
        {"title": name, "privacy": "0", "csrf": csrf},
        "新建收藏夹",
    )
    data = payload.get("data")
    folder_id = data.get("id") if isinstance(data, dict) else None
    if not isinstance(folder_id, int) or folder_id <= 0:
        raise ApiError("新建收藏夹失败：接口未返回有效收藏夹 ID")
    print(f"已新建收藏夹「{name}」")
    return folder_id


async def _choose_folder(
    context: BrowserContext,
    config: AppConfig,
    csrf: str,
    mid: int,
) -> tuple[int, str]:
    """按 --folder 名称查找收藏夹；未指定时列出收藏夹并让用户选择或新建。"""
    folders = await _list_folders(context, mid)
    if config.folder_name is not None:
        for folder in folders:
            if str(folder.get("title")) == config.folder_name:
                return int(folder["id"]), str(folder.get("title"))
        if config.auto_create_folder:
            folder_id = await _create_folder(context, csrf, config.folder_name)
            return folder_id, config.folder_name
        raise ApiError(
            f"未找到收藏夹「{config.folder_name}」，请检查名称，或在交互模式下选择新建"
        )

    print("请选择目标收藏夹：")
    print("  0. 新建收藏夹")
    for index, folder in enumerate(folders, start=1):
        media_count = folder.get("media_count")
        count_text = f"（{media_count} 个内容）" if isinstance(media_count, int) else ""
        print(f"  {index}. {folder.get('title')}{count_text}")
    print("（输入序号选择已有收藏夹，或直接输入新收藏夹名称创建）")
    while True:
        raw = await _prompt("请输入序号或新收藏夹名称：")
        if not raw:
            print("输入不能为空，请重新输入。")
            continue
        if raw == "0":
            name = ""
            while not name:
                try:
                    name = _validate_folder_name(await _prompt("请输入新收藏夹名称："))
                except ConfigError as exc:
                    print(f"{exc}，请重新输入。")
            folder_id = await _create_folder(context, csrf, name)
            return folder_id, name
        if raw.isdigit():
            index = int(raw)
            if 1 <= index <= len(folders):
                folder = folders[index - 1]
                return int(folder["id"]), str(folder.get("title"))
            print("序号无效，请重新输入。")
            continue
        try:
            name = _validate_folder_name(raw)
        except ConfigError as exc:
            print(f"{exc}，请重新输入。")
            continue
        for folder in folders:
            if str(folder.get("title")) == name:
                print(f"已找到同名收藏夹「{name}」，直接使用。")
                return int(folder["id"]), name
        folder_id = await _create_folder(context, csrf, name)
        return folder_id, name


async def _fetch_existing_ids(context: BrowserContext, media_id: int) -> set[int]:
    """获取目标收藏夹中已有的视频 aid 集合，读取失败时返回空集合。"""
    try:
        payload = await _api_get_json(context, FAV_IDS_API.format(media_id=media_id), "获取收藏夹内容")
    except (ApiError, RiskControlError) as exc:
        print(f"警告：无法读取收藏夹已有内容，将无法跳过已收藏视频（{exc}）")
        return set()
    data = payload.get("data")
    ids: set[int] = set()
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                item_type = item.get("type", 2)
                item_id = item.get("id")
                if item_type == 2 and isinstance(item_id, int) and item_id > 0:
                    ids.add(item_id)
            elif isinstance(item, int) and item > 0:
                ids.add(item)
    return ids


async def _favorite_one(
    context: BrowserContext,
    csrf: str,
    folder_id: int,
    video: Video,
) -> tuple[str, str]:
    """收藏单个视频，返回状态与说明。"""
    form = {
        "rid": str(video.aid),
        "type": "2",
        "add_media_ids": str(folder_id),
        "del_media_ids": "",
        "csrf": csrf,
    }
    try:
        response = await context.request.post(
            FAV_DEAL_API,
            data=urlencode(form),
            headers={
                **API_HEADERS,
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": video.url,
            },
            timeout=API_TIMEOUT_MS,
        )
    except PlaywrightError:
        return "favorite_failed", "收藏请求失败：无法连接 B 站接口"
    if response.status == 412:
        raise RiskControlError("收藏接口返回 HTTP 412，触发风控")
    if response.status != 200:
        return "favorite_failed", f"收藏失败：HTTP {response.status}"
    try:
        payload = await response.json()
    except Exception:
        return "favorite_failed", "收藏失败：接口返回非 JSON"
    if not isinstance(payload, dict):
        return "favorite_failed", "收藏失败：接口返回格式异常"
    code = payload.get("code")
    message = str(payload.get("message") or "").strip()
    if code == 0:
        return "favorited", ""
    if code == 11010:
        return "already_favorited", "B 站提示该视频已收藏，已跳过"
    return "favorite_failed", f"收藏失败：code={code} {message}".strip()


async def _apply_favorites(
    context: BrowserContext,
    config: AppConfig,
    rows: list[OutputRow],
    csrf: str,
    folder_id: int,
    existing_ids: set[int],
) -> None:
    """串行将选中的视频加入目标收藏夹，并逐条实时输出最终结果。"""
    for index, row in enumerate(rows, start=1):
        video = row.video
        if video is None or row.status != "selected":
            _print_row(index, row)
            continue
        if video.aid in existing_ids:
            row.status = "already_favorited"
            row.message = "已在收藏夹中，已跳过"
            _print_row(index, row)
            continue

        try:
            status, message = await _favorite_one(context, csrf, folder_id, video)
            row.status = status
            row.message = message
            if status == "favorited":
                existing_ids.add(video.aid)
        except RiskControlError as exc:
            row.status = "favorite_failed"
            row.message = str(exc)
            _print_row(index, row)
            _mark_remaining_unprocessed(rows, row)
            for rest_index in range(index + 1, len(rows) + 1):
                _print_row(rest_index, rows[rest_index - 1])
            break

        _print_row(index, row)
        await asyncio.sleep(config.favorite_delay_seconds)


def _mark_remaining_unprocessed(rows: list[OutputRow], current: OutputRow) -> None:
    """风控中止后，将尚未处理的选中行标记为未处理。"""
    passed = False
    for row in rows:
        if row is current:
            passed = True
            continue
        if passed and row.status == "selected":
            row.status = "not_processed"
            row.message = "因风控中止，未执行收藏"


def _print_row(index: int, row: OutputRow) -> None:
    """输出单首歌曲的最终结果行。"""
    label = STATUS_LABELS.get(row.status, row.status)
    song = row.song_title + (f" - {row.song_artist}" if row.song_artist else "")
    if row.video is None:
        print(f"{index}. [{label}] 《{song}》 {row.message or '未找到视频'}")
        return
    video = row.video
    suffix = f" | {row.message}" if row.message else ""
    print(
        f"{index}. [{label}] 《{song}》 → {video.title} "
        f"| 收藏 {video.favorites} | 播放 {video.play} | {video.url}{suffix}"
    )


def _print_rows(rows: list[OutputRow]) -> None:
    """按顺序输出全部结果行，用于 dry-run。"""
    for index, row in enumerate(rows, start=1):
        _print_row(index, row)


def _csv_safe(value: object) -> str:
    """防止 CSV 公式注入：对以危险字符开头的文本加前导单引号。"""
    text = str(value)
    if text and text[0] in "=+-@\t\r":
        return "'" + text
    return text


def _write_results(rows: list[OutputRow], results_dir: Path) -> Path:
    """将结果写入带时间戳的 UTF-8 CSV 文件。"""
    results_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = results_dir / f"bilibili_fav_{timestamp}.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(
            ["歌曲", "歌手", "搜索关键词", "状态", "视频标题", "UP主", "收藏量", "播放量", "aid", "BV号", "链接", "说明"]
        )
        for row in rows:
            video = row.video
            writer.writerow(
                [
                    _csv_safe(row.song_title),
                    _csv_safe(row.song_artist),
                    _csv_safe(row.keyword),
                    _csv_safe(STATUS_LABELS.get(row.status, row.status)),
                    _csv_safe(video.title if video else ""),
                    _csv_safe(video.author if video else ""),
                    video.favorites if video else "",
                    video.play if video else "",
                    video.aid if video else "",
                    _csv_safe(video.bvid if video else ""),
                    video.url if video else "",
                    _csv_safe(row.message),
                ]
            )
    return path


def _print_summary(rows: list[OutputRow], config: AppConfig, output_path: Path) -> None:
    """输出最终统计与结果文件路径。"""
    counts = Counter(row.status for row in rows)
    if config.dry_run:
        print(f"\ndry-run 完成：共处理 {len(rows)} 首歌曲，未执行收藏。")
    else:
        failed = counts.get("favorite_failed", 0) + counts.get("not_processed", 0)
        print(
            f"\n完成：已加入收藏夹 {counts.get('favorited', 0)} 个，"
            f"已在收藏夹 {counts.get('already_favorited', 0)} 个，"
            f"重复命中 {counts.get('duplicate', 0)} 首，"
            f"无相关结果 {counts.get('no_relevant', 0)} 首，"
            f"收藏失败 {failed} 个，"
            f"搜索失败 {counts.get('search_failed', 0)} 首。"
        )
    print(f"结果文件：{output_path}")


async def _launch_browser(playwright: Playwright, profile_dir: Path, browser_channel: str) -> BrowserContext:
    """启动带持久化登录态的非无头 Chromium 内核浏览器，auto 时按顺序回退。"""
    if browser_channel == "auto":
        candidates: list[str | None] = [None, "msedge", "chrome"]
    elif browser_channel == "chromium":
        candidates = [None]
    else:
        candidates = [browser_channel]

    last_error: Exception | None = None
    for channel in candidates:
        kwargs: dict[str, Any] = {
            "user_data_dir": str(profile_dir),
            "headless": False,
            "viewport": {"width": 1366, "height": 900},
            "locale": "zh-CN",
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        if channel is not None:
            kwargs["channel"] = channel
        try:
            return await playwright.chromium.launch_persistent_context(**kwargs)
        except PlaywrightError as exc:
            last_error = exc
    raise AppError(
        "启动浏览器失败：未找到可用的 Chromium/Edge/Chrome，"
        "可执行 python -m playwright install chromium，或用 --channel 指定 msedge/chrome"
    ) from last_error


async def _resolve_songs(
    context: BrowserContext,
    config: AppConfig,
    source_interactive: bool,
) -> tuple[list[SongQuery], bool]:
    """确定待处理歌曲列表，返回歌曲与是否询问过处理范围。"""
    if config.playlist_url:
        try:
            playlist_name, songs = await _load_playlist(context, config.playlist_url)
        except NeteaseAuthError:
            print("该网易云歌单需要登录后才能读取。")
            await _ensure_netease_login(context)
            playlist_name, songs = await _load_playlist(context, config.playlist_url)
        if len(songs) > MAX_SONGS:
            print(f"歌单「{playlist_name}」共 {len(songs)} 首，超过上限 {MAX_SONGS} 首，仅保留前 {MAX_SONGS} 首。")
            songs = songs[:MAX_SONGS]
        else:
            print(f"已解析歌单「{playlist_name}」，共 {len(songs)} 首歌曲：")
        for index, song in enumerate(songs[:5], start=1):
            print(f"  {index}. {song.title}" + (f" - {song.artist}" if song.artist else ""))
        if len(songs) > 5:
            print(f"  ... 其余 {len(songs) - 5} 首")
        ranged = config.song_limit is None and source_interactive and len(songs) > 1
        songs = await _select_songs(songs, config.song_limit, ask_range=ranged)
        return songs, ranged

    songs = [SongQuery(title=keyword) for keyword in config.keyword_list]
    if config.song_limit is not None:
        if config.song_limit > len(songs):
            raise ApiError(f"只提供了 {len(songs)} 个关键词，无法取前 {config.song_limit} 个")
        songs = songs[:config.song_limit]
    return songs, False


async def _run(config: AppConfig) -> None:
    """执行完整流程：登录 → 选择歌单/歌曲范围/页数/收藏夹 → 并行搜索 → 串行收藏 → 输出结果。"""
    async with async_playwright() as playwright:
        context = await _launch_browser(playwright, config.browser_profile_dir, config.browser_channel)
        try:
            nav = await _ensure_logged_in(context)
            wbi_keys = _extract_wbi_keys(nav)
            if wbi_keys is None:
                nav = await _fetch_nav(context)
                wbi_keys = _extract_wbi_keys(nav)
            if wbi_keys is None:
                print("提示：未获取到 WBI 签名密钥，仅使用普通搜索接口。")

            source_interactive = config.playlist_url is None and not config.keyword_list
            if source_interactive:
                source_kind, source_value = await _prompt_song_source()
                if source_kind == "playlist":
                    config.playlist_url = source_value
                else:
                    config.keyword_list = _split_manual_keywords(source_value)

            songs, range_asked = await _resolve_songs(context, config, source_interactive)
            if not songs:
                raise ApiError("没有可搜索的歌曲")

            pages_asked = source_interactive and not config.pages_explicit
            pages_per_keyword = await _choose_pages(config.pages_per_keyword, ask=pages_asked)

            csrf = ""
            folder_id = 0
            folder_title = ""
            folder_asked = False
            existing_ids: set[int] = set()
            if not config.dry_run:
                csrf = await _get_csrf(context)
                mid = nav.get("mid")
                if not isinstance(mid, int) or mid <= 0:
                    raise AuthError("无法获取当前用户 UID")
                folder_asked = config.folder_name is None
                folder_id, folder_title = await _choose_folder(context, config, csrf, mid)
                existing_ids = await _fetch_existing_ids(context, folder_id)

            target_text = folder_title if folder_title else "（dry-run 未选择）"
            priority_text = " → ".join(config.priority_keywords) if config.priority_keywords else "无"
            print(
                f"\n计划：处理 {len(songs)} 首歌曲，每首抓取 {pages_per_keyword} 页"
                f"（每页约 {SEARCH_PAGE_SIZE} 条），按标题相关性与优先词（{priority_text}）取第 1 条；"
                f"目标收藏夹：{target_text}；并发：{config.concurrency}。"
            )
            if source_interactive or range_asked or pages_asked or folder_asked:
                answer = await _prompt("回车开始，输入 n 取消：")
                if answer.lower() in {"n", "no", "q", "quit"}:
                    print("已取消。")
                    return

            rows = await _search_all(context, config, wbi_keys, songs, pages_per_keyword)
            _mark_duplicate_rows(rows)

            if config.dry_run:
                for row in rows:
                    if row.status == "selected":
                        row.status = "dry_run"
                        row.message = "dry-run 模式，未执行收藏"
                print("\n==== 各歌曲结果 ====")
                _print_rows(rows)
            else:
                print("\n==== 收藏进度 ====")
                await _apply_favorites(context, config, rows, csrf, folder_id, existing_ids)

            output_path = _write_results(rows, RESULTS_DIR)
            _print_summary(rows, config, output_path)
        finally:
            await context.close()


async def _run_netease_login(config: AppConfig) -> None:
    """打开浏览器完成网易云音乐扫码登录并保存登录态。"""
    async with async_playwright() as playwright:
        context = await _launch_browser(playwright, config.browser_profile_dir, config.browser_channel)
        try:
            await _ensure_netease_login(context)
        finally:
            await context.close()


async def _check_env(config: AppConfig) -> None:
    """启动浏览器并检测 B 站接口连通性与登录状态。"""
    async with async_playwright() as playwright:
        context = await _launch_browser(playwright, config.browser_profile_dir, config.browser_channel)
        try:
            nav = await _fetch_nav(context)
            wbi_keys = _extract_wbi_keys(nav)
            print("浏览器启动：正常")
            print(f"B 站接口连通：正常（isLogin={bool(nav.get('isLogin'))}）")
            if nav.get("isLogin"):
                print(f"已登录账号：{nav.get('uname', '未知用户')}")
            else:
                print("当前未登录，首次正式运行时会提示扫码登录。")
            print(f"WBI 签名密钥：{'正常' if wbi_keys is not None else '缺失'}")
            netease_profile = await _fetch_netease_account(context)
            if netease_profile is not None:
                print(f"网易云音乐登录：已登录（{netease_profile.get('nickname', '未知用户')}）")
            else:
                print("网易云音乐登录：未登录（读取隐私歌单前可执行 --netease-login 扫码登录）")
            print(f"程序目录：{BASE_DIR}")
        finally:
            await context.close()


def main(argv: list[str] | None = None) -> int:
    """命令行入口：解析配置并运行。"""
    try:
        args = parse_args(argv)
        config = _build_config(args)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 1

    try:
        if args.netease_login:
            asyncio.run(_run_netease_login(config))
            return 0
        if args.check_env:
            asyncio.run(_check_env(config))
            return 0
        asyncio.run(_run(config))
    except (AppError, PlaywrightError) as exc:
        print(f"运行失败：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已取消。", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
