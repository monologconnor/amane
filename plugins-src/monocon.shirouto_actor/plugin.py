"""出演者名补充: av-wiki.net 与 shiroutoname.com.

两站目的一致 —— 补上被隐藏或被厂牌改名前的「真正的出演者名」, 只是覆盖面互补:

- av-wiki.net   按番号揭晓艺名, 覆盖有码与素人; 无码番号不收录
- shiroutoname  只收素人系厂牌 (MGS / FANZA), 有码与无码没有条目

因此合成一个来源: 依次尝试, 命中即返回. 两者都只提供 ``actors``, 其余字段仍以 DMM 与厂牌站
为准 —— 让它们参与标题 / 发行日之类的择优只会用更弱的数据顶掉更强的.

来源的 id 是单一值, 所以聚合结果里的 ``source_url`` 记录命中的那个站, 便于回溯.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import override
from urllib.parse import quote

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
    film_actors,
)

# ===== av-wiki.net =====

#: 番号即详情页 URL 末段. 无码番号写作下划线形态, 站点不收录, 不构造地址.
_AW_NUMBER = re.compile(r"[a-z0-9-]+")
#: 概要表的「AV女優名」: 限定在紧邻的 dd 内, 排除页面下方的相关链接.
_AW_DT_DD = re.compile(r"<dt[^>]*>\s*AV女優名\s*</dt>\s*<dd[^>]*>(.*?)</dd>", re.DOTALL)
_AW_ACTRESS_LINK = re.compile(r'<a[^>]+href="[^"]*?/av-actress/[^"]*"[^>]*>(.*?)</a>', re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_AW_BASE = "https://av-wiki.net"


class AvwikiSource:
    """番号拼成详情页地址, 从概要表取出演者."""

    def __init__(self, http: object) -> None:
        self._http = http

    async def fetch(self, number: str) -> MediaMetadata | None:
        value = number.strip().lower()
        if _AW_NUMBER.fullmatch(value) is None:
            return None
        url = f"{_AW_BASE}/{value}/"
        try:
            text = await self._http.get_html(url)
        except RequestError as exc:
            if exc.reason is FailureReason.NOT_FOUND:
                return None
            raise
        actors = _aw_extract(text)
        if not actors:
            return None
        return MediaMetadata(number=value, actors=film_actors(actors), source_url=url)


def _aw_extract(text: str) -> list[str]:
    match = _AW_DT_DD.search(text)
    if match is None:
        return []
    names = [_TAG.sub("", raw).strip() for raw in _AW_ACTRESS_LINK.findall(match.group(1))]
    return [name for name in names if name]


# ===== shiroutoname.com =====

_SN_BASE = "https://shiroutoname.com"


class _SearchPageParser(HTMLParser):
    """按 product-detail 块切分搜索结果, 每块取品番与演员名."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[tuple[str, list[str]]] = []
        self._depth = 0
        self._in_block = False
        self._number: list[str] = []
        self._names: list[str] = []
        self._capture: str | None = None
        self._buffer: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        classes = (dict(attrs).get("class") or "").split()
        if tag == "div":
            if "product-detail" in classes:
                self._in_block = True
                self._depth = 1
                self._number = []
                self._names = []
            elif self._in_block:
                self._depth += 1
        elif tag == "a" and self._in_block:
            if "p-title" in classes:
                self._capture = "number"
                self._buffer = []
            elif "mlink" in classes or "flink" in classes:
                self._capture = "name"
                self._buffer = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._capture is not None:
            text = "".join(self._buffer).strip()
            if text:
                if self._capture == "number":
                    self._number.append(text)
                else:
                    self._names.append(text)
            self._capture = None
        elif tag == "div" and self._in_block:
            self._depth -= 1
            if self._depth == 0:
                self._in_block = False
                if self._number:
                    self.records.append((self._number[0], self._names))

    def handle_data(self, data: str) -> None:
        if self._capture is not None:
            self._buffer.append(data)


class ShiroutonameSource:
    """检索页直接给结论, 一次请求; 按品番精确核对, 避免模糊匹配取到别的作品."""

    def __init__(self, http: object) -> None:
        self._http = http

    async def fetch(self, number: str) -> MediaMetadata | None:
        url = f"{_SN_BASE}/?s={quote(number.strip())}"
        try:
            text = await self._http.get_html(url)
        except RequestError as exc:
            if exc.reason is FailureReason.NOT_FOUND:
                return None
            raise
        return _sn_extract(text, number, url)


def _sn_extract(text: str, number: str, url: str) -> MediaMetadata | None:
    target = number.strip().upper()
    if not target:
        return None
    parser = _SearchPageParser()
    parser.feed(text)
    for found, names in parser.records:
        if found.upper() != target:
            continue
        unique = list(dict.fromkeys(name for name in names if name.strip()))
        if not unique:
            continue
        return MediaMetadata(number=found.upper(), actors=film_actors(unique), source_url=url)
    return None


# ===== 组合 =====


class ActorsProvider(FilmSourceProvider):
    """依次尝试两个站, 命中即返回."""

    def __init__(self, context: PluginContext) -> None:
        self._sources = (AvwikiSource(context.http_client), ShiroutonameSource(context.http_client))

    @override
    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        for source in self._sources:
            got = await source.fetch(query.number)
            if got is not None:
                return got
        return None


class Plugin(FilmSourcePlugin):
    @classmethod
    @override
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="monocon.shirouto_actor",
            name="shirouto_actor",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            # av-wiki 也覆盖有码: 有的有码片同样隐藏演员名.
            content_types=frozenset({"censored", "amateur"}),
            metadata_fields=frozenset({"actors"}),
            urls=(_AW_BASE, _SN_BASE),
        )

    @override
    def build(self, context: PluginContext, config: object) -> FilmSourceProvider:
        return ActorsProvider(context)
