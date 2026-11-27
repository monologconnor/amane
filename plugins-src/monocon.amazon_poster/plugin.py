"""amazon.co.jp: 补足老片的竖版海报.

DMM 早期作品的 ``ps`` 只有 147x200, 而 ``pl`` 是包装展开图 (含背面与条码), 裁不出海报.
amazon 的商品主图往往是同款设计的清晰版, 因此作为补充来源.

定位分两步, 优先用包装图上的条码:

1. 从 ``pl`` 图读 EAN-13. 近年作品的 ``pl`` 有 2184x1468, 条码密度足够; 早期作品只有
   800x539, 条码仅 1.2 像素/模块, 低于解码器要求的 2, 这一步会失败.
2. 条码读不出来时退回按「演员名 + 标题」检索. 这条路径在同名商品之间容易混淆, 因此只
   接受直方图显著领先的候选.

无论走哪条, 候选都要用颜色直方图与已有封面比对确认. 用直方图而不是感知哈希: amazon 给
的是包装图, DMM 的是竖版海报, 构图完全不同, 像素级指纹对不上; 而同一部片的配色分布一致.
"""

from __future__ import annotations

import io
import re
from typing import override
from urllib.parse import quote

import zxingcpp
from PIL import Image

from amane.plugin import (
    FetchOptions,
    FilmSourcePlugin,
    FilmSourceProvider,
    MediaMetadata,
    PluginContext,
    SearchQuery,
    SourceCapability,
    SourceDescriptor,
)
from amane.plugins.models import SourceTrait

#: 手机版返回静态 HTML, 桌面版要靠脚本渲染, 抓不到商品列表.
_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
_SEARCH = "https://www.amazon.co.jp/s?k={query}&i=dvd&language=ja_JP"
#: 成人商品页有年龄确认; 先访问这个地址让服务端记下资格, 否则搜索结果里的成人影碟会被滤掉.
_AGE_GATE = "https://www.amazon.co.jp/black-curtain/save-eligibility/black-curtain?returnUrl=%2F"
_ASIN = re.compile(r'data-asin="([A-Z0-9]{10})"')
_IMAGE = re.compile(r'src="(https://m\.media-amazon\.com/images/I/[^"]+\.jpg)"')
_SCALE_SUFFIX = re.compile(r"\._[A-Z0-9_,]+_\.jpg$")

#: 直方图距离上限. 命中的正确答案实测 0.07-0.11, 无关候选 0.28 起.
_MAX_DISTANCE = 0.15
#: 候选必须显著领先次优, 否则视为同名商品之间的混淆, 宁可不用.
_LEAD_RATIO = 0.7
#: 距离差在此以内视为同一张图的不同版本.
_TIE_MARGIN = 0.01
_TITLE_WORDS = 3
#: 没有词边界的标题取前几个字符. 实测 5 字在多个番号上都命中; 更短会失去区分度,
#: 更长则整串匹配不上 (amazon 的标题与厂牌站的措辞有出入).
_TITLE_CHARS = 5


def _histogram(image: Image.Image) -> list[int]:
    return image.convert("RGB").resize((64, 64), Image.LANCZOS).histogram()


def _histogram_distance(a: list[int], b: list[int]) -> float:
    """归一化后的 L1 距离; 只看色彩分布, 不受构图差异影响."""
    sa, sb = sum(a) or 1, sum(b) or 1
    return sum(abs(x / sa - y / sb) for x, y in zip(a, b, strict=False)) / 3


def _read_jan(image: Image.Image) -> str | None:
    """读包装图上的 EAN-13; 图片是包装展开图时才有条码."""
    for result in zxingcpp.read_barcodes(image, formats=[zxingcpp.BarcodeFormat.EAN13]):
        if result.text:
            return result.text
    return None


def _actor_name(name: str) -> str:
    """去掉括号里的曾用名; 带着括号检索 amazon 会一个都搜不到."""
    return re.split(r"[（(]", name)[0].strip()


def _search_terms(partial: MediaMetadata) -> str | None:
    """演员名 + 标题片段.

    日文标题大多没有空格, 按词切只会得到整条标题, 那样 amazon 搜不到; 这种情况改取固定
    字数的片段, 并先去掉与演员名重复的前缀. 片段过短会失去区分度, 过长则整串匹配不上.
    """
    actor = _actor_name(partial.actors[0].name) if partial.actors else ""
    title = (partial.title or "").strip()
    parts = [actor] if actor else []
    words = [w for w in re.split(r"[\s　]+", title) if w]
    if len(words) > 1:
        parts.extend(words[:_TITLE_WORDS])
    elif title:
        fragment = title[len(actor) :].strip() if actor and title.startswith(actor) else title
        parts.append(fragment[:_TITLE_CHARS])
    return " ".join(p for p in parts if p) or None


def _large_image(url: str) -> str:
    return _SCALE_SUFFIX.sub(".jpg", url)


class AmazonPosterProvider(FilmSourceProvider):
    def __init__(self, context: PluginContext) -> None:
        self._http = context.http_client
        self._web = context.web_client
        self._cookies: dict[str, str] | None = None

    @override
    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        partial = query.partial_result
        if partial is None:
            return None
        # 比对基准必须用竖版海报: 封面 (thumb) 是正反两面的展开图, 直方图与海报差得远.
        reference_url = (partial.poster_urls or partial.thumb_urls or [None])[0]
        if reference_url is None:
            return None
        reference = await self._histogram_of(reference_url)
        if reference is None:
            return None

        keywords = await self._query_from_barcode(partial.thumb_urls)
        if keywords is None:
            keywords = _search_terms(partial)
        if keywords is None:
            return None

        best = await self._best_candidate(keywords, reference)
        if best is None:
            return None
        return MediaMetadata(number=query.number, poster_urls=[best])

    async def _query_from_barcode(self, cover_urls: list[str]) -> str | None:
        """从包装图 (thumb) 读条码; 读得到就直接拿它当检索词.

        poster 是竖版海报, 上面没有条码; 条码印在封面包装展开图的角落里.
        """
        for url in cover_urls:
            try:
                image = Image.open(io.BytesIO(await self._http.get_bytes(url)))
            except Exception:
                continue
            jan = _read_jan(image)
            if jan:
                return jan
        return None

    async def _histogram_of(self, url: str) -> list[int] | None:
        try:
            return _histogram(Image.open(io.BytesIO(await self._http.get_bytes(url))))
        except Exception:
            return None

    async def _session_cookies(self) -> dict[str, str]:
        """过一次年龄门拿到会话标识; 资格记在服务端, 只带 cookie 就够."""
        if self._cookies is not None:
            return self._cookies
        cookies: dict[str, str] = {}
        try:
            response = await self._web.request("GET", _AGE_GATE, headers={"User-Agent": _MOBILE_UA})
            cookies = dict(response.cookies.items())
        except Exception:
            cookies = {}
        self._cookies = cookies
        return cookies

    async def _search(self, keywords: str) -> dict[str, str]:
        try:
            html = await self._http.get_text(
                _SEARCH.format(query=quote(keywords)),
                headers={"User-Agent": _MOBILE_UA, "Accept-Language": "ja-JP,ja;q=0.9"},
                cookies=await self._session_cookies(),
            )
        except Exception:
            return {}
        if not html:
            return {}
        found: dict[str, str] = {}
        for match in _ASIN.finditer(html):
            chunk = html[match.end() : match.end() + 20000]
            image = _IMAGE.search(chunk)
            if image and match.group(1) not in found:
                found[match.group(1)] = _large_image(image.group(1))
        return found

    async def _best_candidate(self, keywords: str, reference: list[int]) -> str | None:
        """取直方图最接近的候选; 必须低于阈值且显著领先次优."""
        scored: list[tuple[float, str]] = []
        for url in list((await self._search(keywords)).values())[:10]:
            distance = await self._histogram_of(url)
            if distance is not None:
                scored.append((_histogram_distance(reference, distance), url))
        if not scored:
            return None
        scored.sort()
        best_distance, best_url = scored[0]
        if best_distance >= _MAX_DISTANCE:
            return None
        # 同一商品常有多个版本, 图片一模一样因此距离并列; 并列不算混淆, 只有出现明显不同的
        # 次优候选时才要求领先.
        rivals = [d for d in (item[0] for item in scored) if d > best_distance + _TIE_MARGIN]
        if rivals and best_distance > rivals[0] * _LEAD_RATIO:
            return None
        return best_url


class Plugin(FilmSourcePlugin):
    @classmethod
    @override
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="monocon.amazon_poster",
            name="amazon_poster",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"censored"}),
            metadata_fields=frozenset({"poster_urls"}),
            traits=frozenset({SourceTrait.NEEDS_PARTIAL}),
            urls=("https://www.amazon.co.jp",),
        )

    @override
    def build(self, context: PluginContext, config: object) -> FilmSourceProvider:
        return AmazonPosterProvider(context)
