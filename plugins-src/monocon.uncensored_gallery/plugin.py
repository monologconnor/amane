"""整组剧照: 三个厂商 affiliate 站.

同一套模板按厂牌分站, 页面结构一致, 只是番号形态与序号写法不同:

    show-channel.net   カリビアンコム   /{MMDDYY-NNN}/   序号三位补零
    guide-channel.net  HEYZO          /{NNNN}/          序号三位补零
    show-channel.com   一本道          /{MMDDYY_NNN}/    序号不补零

三个站的番号形态互不重叠, 因此合成一个来源: 按形态选中对应站, 命中即返回.

同一组图有两种地址: ``NNN.jpg`` 是原图, ``zzz_NNN.jpg`` 是 100x66 缩略图, 只取前者;
``movie_title.jpg`` 与 ``zzz_movie_title.jpg`` 是封面, 不属于剧照.

只提供 ``extrafanart``: 标题、发行日等仍由官方与索引站提供, 站上只有图. 厂商官网自己的剧照
往往只列少数公开样本 (カリビアンコム 只给 5 张), 这里是整组.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import override

from amane.plugin import (
    FetchOptions,
    FilmSourcePlugin,
    FilmSourceProvider,
    FailureReason,
    MediaMetadata,
    PluginContext,
    RequestError,
    SearchQuery,
    SourceCapability,
    SourceDescriptor,
)

#: 页面里的剧照写成相对地址 ``../{略号}/{序号}.jpg``; 缩略图带 ``zzz_`` 前缀, 不同号.
_IMAGE = re.compile(r"\.\./(?P<slug>[^/]+)/(?P<index>\d+)\.jpg")


@dataclass(frozen=True, slots=True)
class ChannelSite:
    name: str
    base_url: str
    number: re.Pattern[str]
    index_width: int
    #: 番号里哪一段是站内路径 (0 = 整段; 1 = 第一个捕获组).
    path_group: int = 0

    def detail_url(self, number: str) -> str | None:
        found = self.number.fullmatch(number.strip())
        if found is None:
            return None
        slug = found[self.path_group] if self.path_group else found[0]
        return f"{self.base_url}/{slug}/"


SITES: tuple[ChannelSite, ...] = (
    ChannelSite(
        name="showchannel",
        base_url="https://www.show-channel.net",
        number=re.compile(r"\d{6}-\d{3}"),
        index_width=3,
    ),
    ChannelSite(
        name="guidechannel",
        base_url="https://www.guide-channel.net",
        number=re.compile(r"[Hh][Ee][Yy][Zz][Oo]-(\d{4})"),
        index_width=3,
        path_group=1,
    ),
    ChannelSite(
        name="onepondochannel",
        base_url="https://www.show-channel.com",
        number=re.compile(r"\d{6}_\d{3}"),
        index_width=0,
    ),
)


class GalleryProvider(FilmSourceProvider):
    """按番号形态选中对应站, 取整组剧照."""

    def __init__(self, context: PluginContext) -> None:
        self._http = context.http_client

    @override
    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        for site in SITES:
            url = site.detail_url(query.number)
            if url is None:
                continue
            got = await self._fetch_site(site, url)
            if got is not None:
                return got
            return None
        return None

    async def _fetch_site(self, site: ChannelSite, url: str) -> MediaMetadata | None:
        try:
            text = await self._http.get_html(url)
        except RequestError as exc:
            # 该站不收录的番号是未命中, 其余失败照旧上报.
            if exc.reason is FailureReason.NOT_FOUND:
                return None
            raise
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        images = _gallery(text, site, slug)
        if not images:
            return None
        return MediaMetadata(number=slug, extrafanart=images, source_url=url)


def _gallery(text: str, site: ChannelSite, slug: str) -> list[str]:
    """原图按序号升序; 缩略图与封面不匹配该形态, 自然排除."""
    indexes = sorted({int(found["index"]) for found in _IMAGE.finditer(text) if found["slug"] == slug})
    return [f"{site.base_url}/{slug}/{_format_index(site, index)}.jpg" for index in indexes]


def _format_index(site: ChannelSite, index: int) -> str:
    return str(index).zfill(site.index_width) if site.index_width else str(index)


class Plugin(FilmSourcePlugin):
    @classmethod
    @override
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="monocon.uncensored_gallery",
            name="uncensored_gallery",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"uncensored"}),
            metadata_fields=frozenset({"extrafanart"}),
            urls=tuple(site.base_url for site in SITES),
        )

    @override
    def build(self, context: PluginContext, config: object) -> FilmSourceProvider:
        return GalleryProvider(context)
