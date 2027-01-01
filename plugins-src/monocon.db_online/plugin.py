"""DB Online (javdb 代理): 剧照兜底来源.

只在其它启用的来源拿不到全套高清剧照时才会真正发请求:
- 宿主按 ``SourceTrait.STILLS_FALLBACK`` 把它排在普通、依赖与最后手段来源之后,
  并把前面所有来源的剧照分组放进 ``query.partial_result.extrafanart_urls``;
- ``fetch`` 先检查前序来源是否已有全套高清剧照, 有就返回 None, 一个请求都不发;
- 真正请求时由插件自己限制 DB Online API 的访问间隔 (默认 10 秒一次),
  并缓存登录 token (24h); 上游 javdb 账号被临时停用时记录冷却期, 冷却期内不再请求.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, override
from urllib.parse import quote

from pydantic import BaseModel, Field

from amane.plugin import (
    FailureReason,
    FetchOptions,
    FilmSourcePlugin,
    FilmSourceProvider,
    MediaMetadata,
    PluginContext,
    RequestError,
    SearchQuery,
    SourceCapability,
    SourceDescriptor,
    SourceError,
    SourceTrait,
)

_log = logging.getLogger(__name__)

_BASE = "http://172.16.1.129:9090"
_DEFAULT_TOKEN_TTL = 86400.0
#: 上游 javdb 登录失效 / 账号异常时的默认冷却, 避免每次刮削都去碰它的风控.
_UPSTREAM_COOLDOWN = 3600.0
_DEFAULT_BAN_SECONDS = 6 * 3600.0
#: javbus 的剧照是 DMM 旧 jp 直链, 对下架片已失效, 不能算"已拿到全套高清".
_IGNORED_STILL_SOURCES = frozenset({"javbus"})
#: DMM ``-N.jpg`` 是 120x90 缩略图; ``jp-N.jpg`` 是大图.
_DMM_SMALL = re.compile(r"pics\.dmm\.c(?:o\.jp|om)/.*(?<!jp)-\d+\.jpe?g$", re.IGNORECASE)
#: mgstage ``cap_t1`` 是缩略图; ``cap_e`` 是大图.
_MGSTAGE_THUMB = re.compile(r"/cap_t1_\d+_", re.IGNORECASE)
#: 账号停用提示里的恢复时间: "將於 2026-12-19 00:34（UTC+08:00）自動恢復".
_BAN_TIME = re.compile(r"(\d{4})-(\d{2})-(\d{2})\s+(\d{1,2}):(\d{2})")
_BAN_HINTS = ("停用", "暫停", "停權", "登录", "登錄", "登录帐号")


def _is_hd_still(url: str) -> bool:
    """按 URL 形态判断是否高清剧照; 未知来源默认算高清 (保守地避免多调接口)."""
    return not (_DMM_SMALL.search(url) or _MGSTAGE_THUMB.search(url))


def _has_complete_hd_stills(groups: dict[str, list[str]]) -> bool:
    """前序来源里是否已有一个来源拿到全套高清剧照.

    ``全套`` 取可信来源里最长的组: 最长组的每张图都不是缩略图才算齐; 混合组
    (部分小图) 不算. 这样 wayback 的 "10 大 + 10 小" 会触发兜底, 而全 jp 的组不会.
    """
    if not isinstance(groups, dict):
        return False
    trusted = {site: urls for site, urls in groups.items() if site not in _IGNORED_STILL_SOURCES and urls}
    if not trusted:
        return False
    longest = max(len(urls) for urls in trusted.values())
    return any(len(urls) == longest and all(_is_hd_still(u) for u in urls) for urls in trusted.values())


def _ban_until(message: str) -> float | None:
    match = _BAN_TIME.search(message)
    if match is None:
        return None
    year, month, day, hour, minute = (int(part) for part in match.groups())
    return datetime(year, month, day, hour, minute, tzinfo=timezone(timedelta(hours=8))).timestamp()


class DBOnlineConfig(BaseModel):
    """插件配置."""

    password: str = ""
    min_interval_seconds: float = Field(default=10.0, ge=1.0, le=600.0)
    """DB Online 搜索/详情/登录请求之间的最小间隔."""


class _DBOnlineProvider(FilmSourceProvider):
    def __init__(self, context: PluginContext, password: str, min_interval: float) -> None:
        self._http = context.http_client
        self._data_dir = context.data_dir
        self._password = password
        self._min_interval = min_interval
        self._token: str | None = None
        self._token_exp = 0.0
        self._cooldown_until = 0.0
        self._loaded = False
        self._last_api_at = 0.0
        self._pace_lock = asyncio.Lock()
        self._token_lock = asyncio.Lock()

    def _state_path(self) -> Path:
        return self._data_dir / "state.json"

    async def _load_state(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        self._data_dir.mkdir(parents=True, exist_ok=True)
        try:
            data = json.loads(self._state_path().read_text("utf-8"))
        except OSError, ValueError:
            return
        if not isinstance(data, dict):
            return
        token = data.get("token")
        if isinstance(token, str) and token:
            self._token = token
        exp = data.get("token_expires_at")
        if isinstance(exp, (int, float)):
            self._token_exp = float(exp)
        cooldown = data.get("cooldown_until")
        if isinstance(cooldown, (int, float)):
            self._cooldown_until = float(cooldown)
        last_api = data.get("last_api_at")
        if isinstance(last_api, (int, float)):
            self._last_api_at = float(last_api)

    def _save_state(self) -> None:
        payload = {
            "token": self._token,
            "token_expires_at": self._token_exp,
            "cooldown_until": self._cooldown_until,
            "last_api_at": self._last_api_at,
        }
        try:
            self._state_path().write_text(json.dumps(payload), "utf-8")
        except OSError:
            _log.warning("db_online state write failed")

    async def _pace(self) -> None:
        """串行化 API 请求: 相邻两次至少间隔 ``min_interval_seconds``."""
        async with self._pace_lock:
            wait = self._last_api_at + self._min_interval - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_api_at = time.time()
            self._save_state()

    async def _get_token(self) -> str:
        if self._token and self._token_exp > time.time() + 60:
            return self._token
        async with self._token_lock:
            if self._token and self._token_exp > time.time() + 60:
                return self._token
            await self._pace()
            try:
                body = await self._http.post_json(
                    f"{_BASE}/api/auth/login",
                    json={"password": self._password},
                )
            except RequestError as exc:
                raise SourceError(FailureReason.LOGIN_REQUIRED, detail="DB Online 登录失败") from exc
            data = body.get("data") if isinstance(body, dict) else None
            token = data.get("token") if isinstance(data, dict) else None
            if not isinstance(token, str) or not token:
                raise SourceError(FailureReason.LOGIN_REQUIRED, detail="DB Online 登录应答缺少 token")
            try:
                ttl = float(data.get("expires_in") or _DEFAULT_TOKEN_TTL)
            except TypeError, ValueError:
                ttl = _DEFAULT_TOKEN_TTL
            self._token = token
            self._token_exp = time.time() + ttl
            self._save_state()
            return token

    def _api_data(self, body: Any, what: str) -> dict[str, Any]:
        if not isinstance(body, dict) or not body.get("success"):
            message = str(body.get("error") or f"{what}失败") if isinstance(body, dict) else f"{what}应答无法解析"
            until = _ban_until(message)
            if until is not None:
                self._cooldown_until = until
                self._save_state()
                raise SourceError(FailureReason.RATE_LIMITED, detail=message)
            if any(hint in message for hint in _BAN_HINTS):
                self._cooldown_until = time.time() + _UPSTREAM_COOLDOWN
                self._save_state()
                raise SourceError(FailureReason.API_ERROR, detail=message)
            raise SourceError(FailureReason.API_ERROR, detail=message)
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    async def _api_get(self, path: str, token: str) -> dict[str, Any]:
        await self._pace()
        body = await self._http.get_json(
            f"{_BASE}{path}",
            headers={"Authorization": f"Bearer {token}"},
        )
        return self._api_data(body, "DB Online 请求")

    async def _lookup(self, number: str, token: str) -> MediaMetadata | None:
        search = await self._api_get(f"/api/search?q={quote(number)}", token)
        movies = search.get("movies")
        if not isinstance(movies, list):
            return None
        hit = next(
            (
                item
                for item in movies
                if isinstance(item, dict) and str(item.get("number", "")).upper() == number.upper()
            ),
            None,
        )
        if hit is None:
            return None
        video_id = hit.get("id")
        if not isinstance(video_id, str) or not video_id:
            return None
        detail = await self._api_get(f"/api/video/{quote(video_id)}?code={quote(number)}", token)
        previews = detail.get("previews")
        if not isinstance(previews, list):
            return None
        urls: list[str] = []
        for path in previews:
            if not isinstance(path, str) or not path:
                continue
            urls.append(
                path if path.startswith("http") else f"{_BASE}{path}" if path.startswith("/") else f"{_BASE}/{path}"
            )
        if not urls:
            return None
        return MediaMetadata(
            number=number,
            extrafanart=urls,
            source_url=f"{_BASE}/video/{quote(video_id)}?code={quote(number)}",
        )

    @override
    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        partial = query.partial_result
        if partial is not None and _has_complete_hd_stills(partial.extrafanart_urls):
            return None
        await self._load_state()
        if self._cooldown_until > time.time():
            return None
        if not self._password:
            raise SourceError(FailureReason.LOGIN_REQUIRED, detail="DB Online password 未配置")
        number = str(query.number)
        for attempt in range(2):
            token = await self._get_token()
            try:
                return await self._lookup(number, token)
            except RequestError as exc:
                if attempt == 0 and getattr(exc, "http_status", None) == 401:
                    self._token = None
                    self._token_exp = 0.0
                    self._save_state()
                    continue
                raise
        return None


class Plugin(FilmSourcePlugin):
    config_model = DBOnlineConfig

    @classmethod
    @override
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="monocon.db_online",
            name="db_online",
            version="0.1.1",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"censored"}),
            metadata_fields=frozenset({"extrafanart"}),
            traits=frozenset({SourceTrait.STILLS_FALLBACK}),
            urls=(_BASE,),
            # 图片也走同一 host 的代理: 2 req/s 让 20 张剧照约 10s 下完;
            # DB Online API 的 10s 间隔由插件自己保证.
            rate_limit=2.0,
        )

    @override
    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        password = str(getattr(config, "password", ""))
        min_interval = float(getattr(config, "min_interval_seconds", 10.0))
        return _DBOnlineProvider(context, password, max(min_interval, 1.0))
