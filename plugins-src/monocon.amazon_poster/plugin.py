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

import asyncio
import difflib
import io
import re
from typing import override
from urllib.parse import quote

import zxingcpp
from PIL import Image
from pydantic import BaseModel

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
#: 封面展开图里右侧竖版海报的宽度占比 (与裁切参数一致).
_COVER_POSTER_RATIO = 0.706
_MAX_DISTANCE = 0.15
#: 结构相关下限. 直方图只看配色, 撞色的无关商品也能过 (实测把动画封面配给了真人片,
#: 距离 0.128 刚好低于阈值). 缩到 64x64 灰度比结构能把这类挡掉: 正确匹配中位 0.98,
#: 误配 (合辑 / 同系列不同卷) 在 0.10-0.37. 取 0.30 是两者的分界, 再高会误伤低清参照.
_MIN_CORRELATION = 0.3
#: 候选必须显著领先次优, 否则视为同名商品之间的混淆, 宁可不用.
_LEAD_RATIO = 0.7
#: 距离差在此以内视为同一张图的不同版本.
_TIE_MARGIN = 0.01
#: 先用标题相似度筛候选, 只对前几名下载原图; 每次下载都会增加被封的概率.
_TITLE_PREFILTER = 3
#: 取最大时放宽的粗筛条数: 多下几张图, 换取不错过分辨率更高的商品.
_TITLE_PREFILTER_LARGEST = 8
#: 标题相似度下限, 低于此值不进入图片比对. 只做粗筛, 最终仍以直方图为准.
_MIN_TITLE_RATIO = 0.25
#: 5xx 与连接类错误的退避秒数.
_RETRY_BACKOFF = (0.0, 3.0, 8.0)
#: 没有词边界的标题取前几个字符. 实测 5 字在多个番号上都命中; 更短会失去区分度,
#: 更长则整串匹配不上 (amazon 的标题与厂牌站的措辞有出入).
_TITLE_CHARS = 5
#: 拉丁词整词保留: 系列名常是一个长单词 (``MOMOKAN``), 截断成 ``MOMOK`` 反而搜不到.
_LATIN_WORD_MAX = 12


def _histogram(image: Image.Image) -> list[int]:
    return image.convert("RGB").resize((64, 64), Image.LANCZOS).histogram()


def _gray(image: Image.Image) -> list[int]:
    return list(image.convert("L").resize((64, 64), Image.LANCZOS).getdata())


def _correlation(a: list[int], b: list[int]) -> float:
    """归一化互相关; 纯 Python 实现, 避免给插件引入额外依赖."""
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    ma = sum(a[:n]) / n
    mb = sum(b[:n]) / n
    num = sum((a[i] - ma) * (b[i] - mb) for i in range(n))
    da = sum((a[i] - ma) ** 2 for i in range(n))
    db = sum((b[i] - mb) ** 2 for i in range(n))
    den = (da * db) ** 0.5
    return num / den if den else 0.0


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


def _search_terms_list(partial: MediaMetadata) -> list[str]:
    """按成功率给出的检索词序列, 依次尝试直到命中.

    amazon 的相关性排名对这几种写法反应截然不同, 没有哪一种能单独覆盖. 实测:
    ABP-540 只用番号就命中; LULU-001 与 STARS-156 要完整标题; IPX-019 要标题前 8 字.

    两点必须注意:
    - 标题不要截断. 日文标题的区分度常压在尾部, 截到 30 字会一个候选都搜不到.
    - 演员名不要重复前置. DMM 的标题本身就以演员名结尾, 再前置一次会让 amazon 返回空.
    """
    actor = _actor_name(partial.actors[0].name) if partial.actors else ""
    title = (partial.title or "").strip()
    terms: list[str] = []
    number = str(partial.number or "").strip()
    if title:
        terms.append(title)
        # 演员名 + 片名片段是命中率最高的一档: 只给完整标题时 amazon 常把同系列的另一部
        # 排到前面, 只给片段又太泛. 标题本身以演员名结尾也要加 —— 重复的演员名在这里不是
        # 噪音, 而是相关性信号.
        if actor:
            terms.append(f"{actor} {title[:_TITLE_CHARS]}")
            if actor not in title:
                terms.append(f"{actor} {title}")
    if number:
        terms.append(number)
    if title:
        terms.append(title[:8])
    seen: set[str] = set()
    out: list[str] = []
    for term in terms:
        if term and term not in seen:
            seen.add(term)
            out.append(term)
    return out


def _search_terms(partial: MediaMetadata) -> str | None:
    """演员名 + 标题开头固定字数.

    一律按字数截断, 不按词: 日文标题一个「词」常常就有十几个字 (``女子マネージャーは、
    僕達の性処理ペット。``), 整串交给 amazon 会一个候选都搜不到. 实测 5 字在多个番号上都
    命中; 更短会失去区分度, 更长则整串匹配不上.
    """
    actor = _actor_name(partial.actors[0].name) if partial.actors else ""
    title = (partial.title or "").strip()
    if actor and title.startswith(actor):
        title = title[len(actor) :].strip()
    parts = [actor] if actor else []
    fragment = _title_fragment(title)
    if fragment:
        parts.append(fragment)
    return " ".join(p for p in parts if p) or None


def _title_fragment(title: str) -> str:
    """取标题开头用于检索的片段.

    开头是拉丁词时整词保留 — 系列名常是一个长单词 (``MOMOKAN``), 截到 5 字会变成
    ``MOMOK`` 而搜不到对应商品; 日文标题没有词边界, 仍按字数截断.
    """
    title = title.strip()
    if not title:
        return ""
    words = re.split(r"[\s　]+", title)
    # 连续的拉丁词整段保留, 合计不超过 _LATIN_WORD_MAX 字 (``Honey Trap`` / ``MOMOKAN``).
    latin: list[str] = []
    for word in words:
        if not (word.isascii() and word.isalnum()) or not word:
            break
        if latin and sum(len(w) for w in latin) + len(word) + len(latin) > _LATIN_WORD_MAX:
            break
        if not latin and len(word) > _LATIN_WORD_MAX:
            break
        latin.append(word)
    if latin:
        return " ".join(latin)
    return title[:_TITLE_CHARS].strip()


def _large_image(url: str) -> str:
    return _SCALE_SUFFIX.sub(".jpg", url)


def _title_of(chunk: str) -> str:
    """从商品片段里取标题; 取不到就返回空串, 由调用方退回全量比对."""
    alt = re.search(r'alt="([^"]{4,120})"', chunk)
    if alt:
        return alt.group(1)
    heading = re.search(r"<h2[^>]*>(.*?)</h2>", chunk, re.DOTALL)
    if heading:
        return re.sub(r"<[^>]+>", "", heading.group(1)).strip()
    return ""


def _rank_by_title(found: dict[str, tuple[str, str]], wanted: str) -> list[str]:
    """按标题相似度降序给出候选图片地址; 没有任何标题时退化为原始顺序."""
    if not wanted.strip():
        return [url for url, _ in found.values()]
    scored: list[tuple[float, str]] = []
    for url, title in found.values():
        ratio = difflib.SequenceMatcher(None, wanted, title).ratio() if title else 0.0
        scored.append((ratio, url))
    scored.sort(key=lambda item: item[0], reverse=True)
    # 一个都达不到下限时保留全部, 交给直方图判断 — 标题措辞与厂牌站本就有出入.
    kept = [url for ratio, url in scored if ratio >= _MIN_TITLE_RATIO]
    return kept or [url for _, url in scored]


def _worth_retry(exc: Exception) -> bool:
    """5xx 与连接类错误值得重试; 4xx 说明请求本身有问题, 重试没有意义."""
    failure = getattr(exc, "failure", None)
    status = getattr(failure, "status", None)
    if isinstance(status, int):
        return status >= 500
    return True


class AmazonPosterConfig(BaseModel):
    """插件配置."""

    prefer_largest: bool = False
    """在通过结构闸门的候选里取分辨率最大的一张.

    默认取结构最相近的一张. 打开后同一场景若有多个商品 (通常是小图旧版与大图新版),
    优先拿大图; 闸门不变, 结构对不上的候选再大也不会入选.
    """


class AmazonPosterProvider(FilmSourceProvider):
    def __init__(self, context: PluginContext, prefer_largest: bool = False) -> None:
        self._prefer_largest = prefer_largest
        self._http = context.http_client
        self._web = context.web_client
        # Amazon 的机器人检测靠会话 cookie: 每次只回传年龄门那两个, 服务端会当成新会话并
        # 弹「请点击继续购物」的挑战页. 这里累积服务端下发的 Set-Cookie 再回传, 实测连续
        # 请求稳定返回结果.
        self._cookies: dict[str, str] = {}

    @override
    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        partial = query.partial_result
        if partial is None:
            return None
        # 比对基准优先用「裁切后的封面」: 封面是正反两面的展开图, 直接比会差得远; 但取它右侧
        # 竖版那一块, 就是海报本身, 分辨率还比 ps 高一个数量级 (147x200 对 380x539).
        reference = await self._poster_reference(partial)
        if reference is None:
            return None

        keywords = await self._query_from_barcode(partial.thumb_urls)
        candidates_terms = _search_terms_list(partial) if keywords is None else [keywords]
        if not candidates_terms:
            return None

        wanted = f"{' '.join(a.name for a in partial.actors)} {partial.title or ''}"
        if self._prefer_largest:
            # 每个检索词命中的是不同商品; 只认第一个词会停在图上较小的那一版, 因此全部试完
            # 再按分辨率取最大.
            best: tuple[str, int] | None = None
            for term in candidates_terms:
                found = await self._best_candidate(term, reference, wanted)
                if found is not None and (best is None or found[1] > best[1]):
                    best = found
            return MediaMetadata(number=query.number, poster_urls=[best[0]]) if best else None
        for term in candidates_terms:
            found = await self._best_candidate(term, reference, wanted)
            if found is not None:
                return MediaMetadata(number=query.number, poster_urls=[found[0]])
        return None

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

    async def _poster_reference(self, partial: object) -> tuple[list[int], list[int]] | None:
        """海报的比对基准: 裁切后的封面优先, 退回 ps."""
        thumbs = getattr(partial, "thumb_urls", None) or []
        posters = getattr(partial, "poster_urls", None) or []

        # 封面展开图里正面在哪一侧因片而异: 多数在右, STARS 系在左. 两侧都裁一次, 与 ps 比
        # 相关性取更像的那侧; 没有 ps 可用时退回右侧.
        ps_signature = await self._signature_of(posters[0]) if posters else None
        if thumbs:
            try:
                image = Image.open(io.BytesIO(await self._http.get_bytes(thumbs[0]))).convert("RGB")
                width, height = image.size
                edge = int(height * _COVER_POSTER_RATIO)
                if 0 < edge <= width:
                    left = image.crop((0, 0, edge, height))
                    right = image.crop((width - edge, 0, width, height))
                    if ps_signature is not None:
                        ps_gray = ps_signature[1]
                        chosen = max((left, right), key=lambda tile: _correlation(ps_gray, _gray(tile)))
                    else:
                        chosen = right
                    return _histogram(chosen), _gray(chosen)
            except Exception:
                pass
        if ps_signature is None:
            return None
        return (ps_signature[0], ps_signature[1])

    async def _signature_of(self, url: str) -> tuple[list[int], list[int], int, int] | None:
        """一次下载同时取配色、灰度结构与尺寸, 供两道闸门与「取最大」使用."""
        try:
            image = Image.open(io.BytesIO(await self._http.get_bytes(url)))
            width, height = image.size
            return _histogram(image), _gray(image), width, height
        except Exception:
            return None

    async def _session_cookies(self) -> dict[str, str]:
        """过一次年龄门并累积会话 cookie; 后续请求都带上这份 jar."""
        if self._cookies:
            return self._cookies
        try:
            response = await self._web.request("GET", _AGE_GATE, headers={"User-Agent": _MOBILE_UA})
            self._cookies.update(dict(response.cookies.items()))
        except Exception:
            pass
        return self._cookies

    async def _search(self, keywords: str) -> dict[str, tuple[str, str]]:
        """返回 asin -> (图片地址, 商品标题). 标题用于在下载图片前先粗筛."""
        html = await self._fetch_search(keywords)
        if not html:
            return {}
        found: dict[str, tuple[str, str]] = {}
        for match in _ASIN.finditer(html):
            chunk = html[match.end() : match.end() + 20000]
            image = _IMAGE.search(chunk)
            if image is None or match.group(1) in found:
                continue
            found[match.group(1)] = (_large_image(image.group(1)), _title_of(chunk))
        return found

    async def _fetch_search(self, keywords: str) -> str:
        """搜索页带退避重试. amazon 对连续请求会返回 503, 一次失败就放弃会让整批刮削都拿不到."""
        cookies = await self._session_cookies()
        headers = {"User-Agent": _MOBILE_UA, "Accept-Language": "ja-JP,ja;q=0.9"}
        url = _SEARCH.format(query=quote(keywords))
        for delay in _RETRY_BACKOFF:
            if delay:
                await asyncio.sleep(delay)
            try:
                response = await self._web.request("GET", url, headers=headers, cookies=cookies)
            except Exception as exc:
                if not _worth_retry(exc):
                    return ""
                continue
            # 把服务端下发的会话 cookie 收进 jar, 下一次请求带上; 这是不被判定为机器人的关键.
            cookies.update(dict(response.cookies.items()))
            html = response.text or ""
            if html and _ASIN.search(html):
                return html
        return ""

    async def _best_candidate(
        self, keywords: str, reference: tuple[list[int], list[int]], wanted: str
    ) -> tuple[str, int] | None:
        """先按标题粗筛再比直方图; 必须低于阈值且显著领先次优."""
        found = await self._search(keywords)
        # 取最大时要多看几个候选: 分辨率更高的商品常常排得靠后, 只看前三会直接错过.
        prefilter = _TITLE_PREFILTER_LARGEST if self._prefer_largest else _TITLE_PREFILTER
        ranked = _rank_by_title(found, wanted)[:prefilter]
        ref_hist, ref_gray = reference
        scored: list[tuple[float, str, int]] = []
        for url in ranked:
            signature = await self._signature_of(url)
            if signature is None:
                continue
            cand_hist, cand_gray, width, _height = signature
            # 两道闸门都要过: 配色相近且构图对得上. 结构对不上的一律淘汰, 再大也不要.
            if _correlation(ref_gray, cand_gray) < _MIN_CORRELATION:
                continue
            scored.append((_histogram_distance(ref_hist, cand_hist), url, width))
        if not scored:
            return None
        if self._prefer_largest:
            # 闸门已经保证是同一张画面, 这里只按分辨率取最大.
            scored.sort(key=lambda item: (-item[2], item[0]))
            return scored[0][1], scored[0][2]
        scored.sort(key=lambda item: (item[0], item[1]))
        best_distance, best_url = scored[0][0], scored[0][1]
        if best_distance >= _MAX_DISTANCE:
            return None
        # 同一商品常有多个版本, 图片一模一样因此距离并列; 并列不算混淆, 只有出现明显不同的
        # 次优候选时才要求领先.
        rivals = [d for d in (item[0] for item in scored) if d > best_distance + _TIE_MARGIN]
        if rivals and best_distance > rivals[0] * _LEAD_RATIO:
            return None
        return best_url, scored[0][2]


class Plugin(FilmSourcePlugin):
    config_model = AmazonPosterConfig

    @classmethod
    @override
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="monocon.amazon_poster",
            name="amazon_poster",
            version="0.6.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"censored"}),
            metadata_fields=frozenset({"poster_urls"}),
            traits=frozenset({SourceTrait.NEEDS_PARTIAL}),
            urls=("https://www.amazon.co.jp",),
            # 连续请求会被判定为爬虫并返回 503, 实测几十次请求后整段封禁.
            rate_limit=2.0,
        )

    @override
    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        prefer_largest = bool(getattr(config, "prefer_largest", False))
        return AmazonPosterProvider(context, prefer_largest=prefer_largest)
