"""JavDB App API: 通过官方 App JSON API 获取影片元数据.

网页端被 Cloudflare 地区封锁; App API host 可访问. 登录需要图形验证码,
本插件使用已登记的设备凭据与已保存的 token (data/plugins/monocon.javdb_api/state.json).
只提供标量/文本字段; 当前图片 CDN (tp.mllsh.com) 返回加密字节, 暂不接图片.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from typing import Any, override
from urllib.parse import quote, urlencode

from pydantic import BaseModel

from amane.enums import ActorGender
from amane.plugin import (
    EmptyPluginConfig,
    FetchOptions,
    FilmActor,
    FilmSourcePlugin,
    FilmSourceProvider,
    MediaMetadata,
    PluginContext,
    SearchQuery,
    SourceCapability,
    SourceDescriptor,
    SourceTrait,
)

_DEFAULT_HOST = "https://apidd.spthgb.com"
_APP_VERSION = "1.9.44"
_APP_VERSION_NUMBER = "10944"
_USER_AGENT = "Dart/3.14 (dart:io)"


def _clean(value: Any) -> str:
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()


def _norm_number(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", value).upper()


class _JavdbProvider(FilmSourceProvider):
    def __init__(self, context: PluginContext) -> None:
        self._web = context.web_client
        self._state_path = context.data_dir / "state.json"
        try:
            self._state = json.loads(self._state_path.read_text(encoding="utf-8"))
        except Exception:
            self._state = {}

    def _headers(self, method: str, path: str, query: str, body: bytes = b"") -> dict[str, str] | None:
        device_id = str(self._state.get("device_id") or "")
        secret = str(self._state.get("device_secret") or "")
        token = str(self._state.get("token") or "")
        if not device_id or not secret:
            return None
        ts = int(time.time())
        nonce = secrets.token_hex(16)
        message = "\n".join(
            [
                "JD2",
                method,
                path,
                query,
                hashlib.sha256(body).hexdigest(),
                str(ts),
                nonce,
                device_id,
            ]
        )
        signature = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
        return {
            "x-jd-ts": str(ts),
            "x-jd-nonce": nonce,
            "x-jd-sign": signature,
            "x-jd-device": device_id,
            "accept-language": "zh",
            "connection": "keep-alive",
            "user-agent": _USER_AGENT,
            "authorization": "Bearer " + token,
        }

    async def _get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any] | None:
        host = str(self._state.get("host") or _DEFAULT_HOST).rstrip("/")
        common = {
            "app_channel": "official",
            "app_version": str(self._state.get("app_version") or _APP_VERSION),
            "app_version_number": str(self._state.get("app_version_number") or _APP_VERSION_NUMBER),
            "platform": "android",
            "system_version": "13",
            "device_model": "Pixel 6",
            "device_name": "Pixel",
            "device_uuid": str(self._state.get("device_uuid") or ""),
        }
        merged = {**common, **(params or {})}
        query = urlencode(sorted(merged.items()))
        headers = self._headers("GET", path, query)
        if headers is None:
            return None
        try:
            response = await self._web.request("GET", host + path + "?" + query, headers=headers)
            data = response.json()
        except Exception:
            return None
        if not isinstance(data, dict) or not data.get("success"):
            return None
        return data

    def _detail_fields(self, movie: dict[str, Any]) -> dict[str, Any]:
        actors: list[FilmActor] = []
        for actor in movie.get("actors") or []:
            if not isinstance(actor, dict):
                continue
            name = _clean(actor.get("name"))
            if not name:
                continue
            gender_raw = actor.get("gender")
            gender = (
                ActorGender.FEMALE if gender_raw == 0 else ActorGender.MALE if gender_raw == 1 else ActorGender.UNKNOWN
            )
            actors.append(FilmActor(name=name, gender=gender))
        tags = [
            _clean(tag.get("name"))
            for tag in movie.get("tags") or []
            if isinstance(tag, dict) and _clean(tag.get("name"))
        ]
        duration = movie.get("duration")
        runtime: int | None = None
        if isinstance(duration, (int, float)) and duration > 0:
            runtime = int(duration)
        release = _clean(movie.get("release_date"))
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", release):
            release = ""
        director = _clean(movie.get("director_name"))
        cover = movie.get("cover_url") or movie.get("thumb_url")
        thumbs = [cover] if isinstance(cover, str) and cover else []
        previews: list[str] = []
        for image in movie.get("preview_images") or []:
            if not isinstance(image, dict):
                continue
            url = image.get("large_url") or image.get("thumb_url")
            if isinstance(url, str) and url and url not in previews:
                previews.append(url)
        return {
            "title": _clean(movie.get("title") or movie.get("origin_title")),
            "actors": actors,
            "studio": _clean(movie.get("maker_name")) or None,
            "publisher": _clean(movie.get("publisher_name")) or None,
            "series": _clean(movie.get("series_name")) or None,
            "directors": [director] if director else [],
            "runtime": runtime,
            "release": release or None,
            "tags": tags,
            "plot": _clean(movie.get("summary")) or None,
            "thumb_urls": thumbs,
            "extrafanart": previews,
        }

    @override
    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        partial = query.partial_result
        # 已有剧情说明常规来源已覆盖, 不再多查 App API.
        if partial is not None and partial.plot:
            return None
        number = str(query.number)
        search = await self._get("/api/v2/search", {"q": number, "page": "1", "limit": "30"})
        if search is None:
            return None
        movies = (search.get("data") or {}).get("movies") or []
        want = _norm_number(number)
        hit = next(
            (m for m in movies if isinstance(m, dict) and _norm_number(str(m.get("number") or "")) == want),
            None,
        )
        if hit is None:
            return None
        movie_id = str(hit.get("id") or "")
        if not movie_id:
            return None
        detail = await self._get("/api/v4/movies/" + quote(movie_id, safe=""))
        if detail is None:
            return None
        data = detail.get("data") or {}
        movie = data.get("movie") if isinstance(data.get("movie"), dict) else data
        if not isinstance(movie, dict):
            return None
        fields = self._detail_fields(movie)
        if not fields["title"]:
            return None
        return MediaMetadata(
            number=number,
            title=fields["title"],
            actors=fields["actors"],
            studio=fields["studio"],
            publisher=fields["publisher"],
            series=fields["series"],
            directors=fields["directors"],
            runtime=fields["runtime"],
            release=fields["release"],
            tags=fields["tags"],
            plot=fields["plot"],
            thumb_urls=fields["thumb_urls"],
            extrafanart=fields["extrafanart"],
            source_url=f"https://javdb.com/v/{movie_id}",
            external_id=movie_id,
        )


class Plugin(FilmSourcePlugin):
    config_model = EmptyPluginConfig

    @classmethod
    @override
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="monocon.javdb_api",
            name="javdb_api",
            version="0.1.1",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"censored"}),
            metadata_fields=frozenset(
                {
                    "title",
                    "actors",
                    "studio",
                    "publisher",
                    "series",
                    "directors",
                    "runtime",
                    "release",
                    "tags",
                    "plot",
                    "thumb_urls",
                    "extrafanart",
                }
            ),
            traits=frozenset({SourceTrait.NEEDS_PARTIAL}),
            urls=("https://apidd.spthgb.com",),
            rate_limit=1.0,
        )

    @override
    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        return _JavdbProvider(context)
