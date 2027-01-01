"""DMM Wayback: 用 archive.org 快照补全已下架 DMM 作品的元数据.

DMM 下架片拿不到详情页; Wayback 上有旧版详情页快照 (digital/videoa、mono/dvd).
按番号推导 cid 候选, 查 CDX 的 200 快照, 抓取并解析旧版页面字段.

只在第二轮 (NEEDS_PARTIAL) 执行, 且已有剧情时直接跳过, 避免常规刮削多查 Wayback.
"""

from __future__ import annotations

import asyncio
import html as html_lib
import json
import re
from typing import override
from urllib.parse import quote

from pydantic import BaseModel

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

_CDX = "https://web.archive.org/cdx/search/cdx"
_SNAPSHOT = "https://web.archive.org/web/{ts}id_/{url}"
_CDX_LIMIT = 50

#: 厂牌 -> ((cid 前缀, 番号数字位数, 后缀), ...). 来自本地已知 DMM 页面的 cid 规律.
_KNOWN: dict[str, tuple[tuple[str, int, str], ...]] = {
    "ABF": (("118", 3, ""), ("118", 3, "bod")),
    "ABP": (("118", 3, ""), ("118", 3, "bod"), ("118", 3, "dod")),
    "ABW": (("118", 3, ""), ("118", 3, "dod"), ("118", 5, "bodr")),
    "ACC": (("h_1293", 5, ""),),
    "ACHJ": (("", 5, ""),),
    "ADN": (("", 5, ""),),
    "AVSA": (("", 5, ""),),
    "BBAD": (("", 5, ""),),
    "BBAN": (("", 5, ""),),
    "BF": (("", 5, ""),),
    "BID": (("", 5, ""),),
    "BLK": (("", 5, ""),),
    "CAWD": (("", 5, ""),),
    "CHN": (("118", 3, "dod"),),
    "CJOD": (("", 5, ""),),
    "CLUB": (("", 5, ""),),
    "DGCEMD": (("", 5, ""),),
    "DPMI": (("", 5, ""),),
    "DVAJ": (("", 5, ""),),
    "DVDMS": (("", 5, ""),),
    "EBOD": (("", 5, ""),),
    "FINH": (("", 5, ""),),
    "FLAV": (("", 5, ""),),
    "FNS": (("1", 5, ""),),
    "FPRE": (("", 5, ""),),
    "FSDSS": (("1", 5, ""),),
    "GVG": (("13", 5, ""),),
    "GVH": (("", 5, ""),),
    "HMN": (("", 5, ""),),
    "HMRK": (("h_1711", 5, ""),),
    "HND": (("", 5, ""),),
    "HNDS": (("", 5, ""),),
    "HOWS": (("", 5, ""),),
    "HUNTB": (("", 5, ""),),
    "HZGD": (("h_1100", 5, ""),),
    "IPTD": (("", 5, ""),),
    "IPX": (("", 5, ""),),
    "IPZ": (("", 5, ""),),
    "IPZZ": (("", 5, ""),),
    "JUFE": (("", 5, ""),),
    "JUL": (("", 5, ""),),
    "JUQ": (("", 5, ""),),
    "JUR": (("", 5, ""),),
    "JYMA": (("", 5, ""),),
    "KAMEF": (("h_1350", 5, ""),),
    "KAWD": (("", 5, ""),),
    "LULU": (("", 5, ""),),
    "MEYD": (("", 5, ""),),
    "MGOLD": (("1", 5, ""),),
    "MIAA": (("", 5, ""),),
    "MIAD": (("", 5, ""),),
    "MIDE": (("", 5, ""),),
    "MIDV": (("", 5, ""),),
    "MIKR": (("", 5, ""),),
    "MIMK": (("", 5, ""),),
    "MKMP": (("", 5, ""),),
    "MVSD": (("", 5, ""),),
    "MXGS": (("h_068", 3, ""), ("h_068", 5, "")),
    "ECQR": (("h_1186", 5, ""),),
    "SOE": (("", 3, ""),),
    "NACR": (("h_237", 5, ""),),
    "NGOD": (("", 5, ""),),
    "NITR": (("", 5, ""),),
    "NNPJ": (("", 5, ""),),
    "NPL": (("", 5, ""),),
    "OAE": (("", 5, ""),),
    "PFES": (("", 5, ""),),
    "PGD": (("", 5, ""),),
    "PPPD": (("", 5, ""),),
    "PRED": (("", 5, ""),),
    "PXH": (("118", 3, ""),),
    "RBD": (("", 5, ""),),
    "RCTD": (("1", 5, ""),),
    "REBD": (("h_346", 5, ""),),
    "RKI": (("", 5, ""),),
    "ROYD": (("", 5, ""),),
    "SCOP": (("h_565", 5, ""),),
    "SDDE": (("1", 5, ""),),
    "SDMUA": (("1", 5, ""),),
    "SGKI": (("1", 5, ""), ("1", 5, "c")),
    "SHKD": (("", 5, ""),),
    "SNIS": (("", 5, ""),),
    "SSIS": (("", 5, ""),),
    "SSNI": (("", 5, ""),),
    "STAR": (("1", 5, ""),),
    "STARS": (("1", 5, ""),),
    "START": (("1", 5, ""), ("1", 5, "v")),
    "TSDS": (("", 5, ""),),
    "TYSF": (("", 5, ""),),
    "URE": (("", 5, ""),),
    "WANZ": (("", 5, ""), ("3", 5, "")),
    "WO": (("1", 5, ""),),
    "XMOM": (("h_086", 5, ""),),
    "YRLL": (("", 5, ""),),
}

#: 未知厂牌时的兜底候选.
_FALLBACK: tuple[tuple[str, int, str], ...] = (
    ("", 5, ""),
    ("", 0, ""),
    ("1", 5, ""),
    ("3", 5, ""),
    ("13", 5, ""),
    ("118", 3, ""),
    ("1", 0, ""),
    ("3", 0, ""),
    ("13", 0, ""),
    ("118", 0, ""),
)


def _cid_candidates(number: str) -> list[str]:
    m = re.match(r"([A-Za-z]+)-?(\d+)", number.strip())
    if not m:
        return []
    brand, digits = m.group(1).upper(), m.group(2)
    out: list[str] = []
    for prefix, width, suffix in (*_KNOWN.get(brand, ()), *_FALLBACK):
        cid = f"{prefix}{brand.lower()}{digits.zfill(width)}{suffix}"
        if cid not in out:
            out.append(cid)
    return out


def _detail_urls(cid: str) -> list[str]:
    mono = f"www.dmm.co.jp/mono/dvd/-/detail/=/cid={cid}/"
    digital = f"www.dmm.co.jp/digital/videoa/-/detail/=/cid={cid}/"
    return [mono, digital] if cid.startswith("118") else [digital, mono]


def _text(s: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def _row(html: str, name: str) -> str:
    m = re.search(r"<td[^>]*>\s*" + name + r"：\s*</td>\s*<td[^>]*>(.*?)</td>", html, re.DOTALL)
    return m.group(1) if m else ""


def _links(block: str) -> list[str]:
    out = []
    for a in re.findall(r"<a[^>]*>(.*?)</a>", block, re.DOTALL):
        text = _text(a)
        if text and text != "----" and text not in out:
            out.append(text)
    return out


def _sample_images(html: str) -> list[str]:
    """旧版详情页「サンプル画像」区的图片地址."""
    m = re.search(r'<div[^>]*id="sample-image-block"[^>]*>(.*?)</div>', html, re.DOTALL)
    if not m:
        return []
    imgs = re.findall(r'<img[^>]+src="([^"]+)"', m.group(1))
    return [u for u in dict.fromkeys(imgs) if u and not u.startswith("data:")]


def parse(html: str) -> dict:
    """解析旧版 DMM 详情页; 字段缺失时给空值, 由调用方决定是否采用."""
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.DOTALL)
    title = _text(h1.group(1)) if h1 else ""
    if not title:
        t = re.search(r"<title>(.*?)</title>", html, re.DOTALL)
        if t:
            title = re.sub(
                r"\s*-\s*(アダルトビデオ動画|エロ動画・アダルトビデオ|DMM\.R18|FANZA.*)$",
                "",
                _text(t.group(1)),
            ).strip()
            # 2009 年左右的旧版 <title> 形如 "DMMアダルト [作品名] ビデオ動画".
            if title.startswith("DMMアダルト [") and "]" in title:
                title = title[len("DMMアダルト [") : title.index("]")]
    plot_m = re.search(r'<div[^>]*class="(?=[^"]*mg-b20)(?=[^"]*lh4)[^"]*"[^>]*>(.*?)</div>', html, re.DOTALL)
    plot = _text(plot_m.group(1)) if plot_m else ""
    rt = _text(_row(html, "収録時間"))
    rm = re.search(r"(\d+)\s*分", rt)
    rel = _text(_row(html, "配信開始日")) or _text(_row(html, "発売日"))
    rel = rel.split(" ")[0].replace("/", "-") if rel else None
    if rel and not re.match(r"\d{4}-\d{2}-\d{2}", rel):
        rel = None
    imgs = list(dict.fromkeys(re.findall(r'https?://pics\.dmm\.co\.jp/[^"\']+?\.(?:jpe?g|webp)', html)))
    poster = [u for u in imgs if u.endswith("ps.jpg")][:1]
    thumb = [u for u in imgs if u.endswith("pl.jpg")][:1]
    # 2009 年左右的旧页只有 ps、没有 pl 引用; 同目录 pl 一般存在.
    if not thumb and poster and poster[0].endswith("ps.jpg"):
        thumb = [poster[0][:-6] + "pl.jpg"]
    return {
        "title": title or None,
        "actors": _links(_row(html, "出演者")),
        "studio": (_links(_row(html, "メーカー")) or [None])[0],
        "publisher": (_links(_row(html, "レーベル")) or [None])[0],
        "series": (_links(_row(html, "シリーズ")) or [None])[0],
        "directors": _links(_row(html, "監督")),
        "runtime": int(rm.group(1)) if rm else None,
        "release": rel,
        "tags": _links(_row(html, "ジャンル")),
        "plot": plot or None,
        "poster_urls": poster,
        "thumb_urls": thumb,
        "extrafanart": _sample_images(html),
    }


def _mg_row(html: str, name: str) -> str:
    m = re.search(r"<th[^>]*>\s*" + name + r"[^<]*</th>\s*<td[^>]*>(.*?)</td>", html, re.DOTALL)
    return m.group(1) if m else ""


def _mg_links(html: str, name: str) -> list[str]:
    return _links(_mg_row(html, name))


def parse_mgstage(html: str) -> dict:
    """解析旧版 mgstage 详情页 (出演/メーカー/レーベル/シリーズ/ジャンル/収録時間/配信開始日/商品紹介)."""
    title = ""
    for x in re.findall(r"<h1[^>]*>(.*?)</h1>", html, re.DOTALL):
        t = _text(x)
        if t:
            title = t
            break
    if not title:
        tm = re.search(r"<title>(.*?)</title>", html, re.DOTALL)
        if tm:
            t = _text(tm.group(1))
            t = re.sub(r"[：:]\s*MGS動画\s*$", "", t).strip().strip("「」").strip()
            title = t
    plot_m = re.search(r'<dl[^>]*id="introduction"[^>]*>(.*?)</dl>', html, re.DOTALL)
    plot = ""
    if plot_m:
        plot = _text(re.sub(r"<dt>.*?</dt>", " ", plot_m.group(1), flags=re.DOTALL))
    rt = _text(_mg_row(html, "収録時間"))
    rm = re.search(r"(\d+)", rt)
    rel = _text(_mg_row(html, "配信開始日"))
    rel = rel.split(" ")[0].replace("/", "-") if rel else None
    if rel and not re.match(r"\d{4}-\d{2}-\d{2}", rel):
        rel = None
    cover_m = re.search(r'id="EnlargeImage"[^>]*href="([^"]+)"', html) or re.search(
        r'href="([^"]*pb_e_[^"]+\.jpg)"', html
    )
    cover = cover_m.group(1) if cover_m else ""
    poster = cover.replace("pb_e_", "pf_e_") if "pb_e_" in cover else ""
    caps = list(dict.fromkeys(re.findall(r'<a[^>]*class="sample_image"[^>]*href="([^"]+)"', html)))
    if not caps:
        caps = list(dict.fromkeys(re.findall(r'https?://[^"\']*cap_e_\d+_[^"\']+\.jpg', html)))
    return {
        "title": title or None,
        "actors": _mg_links(html, "出演"),
        "studio": (_mg_links(html, "メーカー") or [None])[0],
        "publisher": (_mg_links(html, "レーベル") or [None])[0],
        "series": (_mg_links(html, "シリーズ") or [None])[0],
        "tags": _mg_links(html, "ジャンル"),
        "runtime": int(rm.group(1)) if rm else None,
        "release": rel,
        "plot": plot or None,
        "poster_urls": [poster] if poster else [],
        "thumb_urls": [cover] if cover else [],
        "extrafanart": caps,
    }


def parse_adult_wiki(html: str) -> dict:
    """解析 adult-wiki 作品页 (pno-only 404, 必须带 actress 参数)."""
    title = ""
    m = re.search(r'<h1[^>]*class="[^"]*article-title[^"]*"[^>]*>(.*?)</h1>', html, re.DOTALL)
    if m:
        title = _text(m.group(1))
        title = re.sub(r"^【女優名】\s*", "", title)
        title = re.sub(r"\s*の出演女優は誰？\s*$", "", title).strip()

    def cell(ident: str) -> str:
        mm = re.search(r'<td[^>]*id="' + re.escape(ident) + r'"[^>]*>(.*?)</td>', html, re.DOTALL)
        return _text(mm.group(1)) if mm else ""

    actors: list[str] = []
    for x in re.findall(r'<div[^>]*id="actress"[^>]*>(.*?)</div>', html, re.DOTALL):
        name = _text(x)
        if name and name not in actors:
            actors.append(name)
    plot_m = re.search(r'<div[^>]*class="[^"]*discription-text[^"]*"[^>]*>(.*?)</div>', html, re.DOTALL)
    plot = _text(plot_m.group(1)) if plot_m else ""
    release = cell("td_start_date") or None
    if release and not re.match(r"\d{4}-\d{2}-\d{2}", release):
        release = None
    runtime_text = cell("td_duration")
    rm = re.search(r"(\d+)", runtime_text)
    director = cell("td_director")
    og_image = re.search(r'<meta property="og:image" content="([^"]+)"', html, re.DOTALL)
    return {
        "title": title or None,
        "actors": actors,
        "series": cell("td_series") or None,
        "directors": [] if director in ("", "----") else [director],
        "runtime": int(rm.group(1)) if rm else None,
        "release": release,
        "plot": plot or None,
        "pno": cell("td_pno").lower(),
        "og_image": html_lib.unescape(og_image.group(1)) if og_image else "",
    }


class _WaybackProvider(FilmSourceProvider):
    def __init__(self, context: PluginContext):
        self._http = context.http_client
        self._cdx_cache: dict[str, list[str]] = {}
        self._prefix_cache: dict[str, dict[int, str]] = {}
        self._dir_cache: dict[str, dict[str, tuple[str, str]]] = {}

    async def _cdx_prefix(self, prefix: str) -> dict[int, str]:
        """一次取回某作品全部 jp-N 大图的 200 捕获时间戳 ({N: ts}, 取最新)."""
        if prefix in self._prefix_cache:
            return self._prefix_cache[prefix]
        query = f"{_CDX}?url={quote(prefix, safe='')}&matchType=prefix&output=json&filter=statuscode:200&limit=200"
        out: dict[int, str] = {}
        for attempt in range(5):
            try:
                text = await self._http.get_text(query)
            except Exception:
                text = ""
            if text.strip().startswith("["):
                try:
                    out = {}
                    for row in json.loads(text)[1:]:
                        m = re.search(r"jp-(\d+)\.jpe?g$", row[2])
                        if m:
                            n = int(m.group(1))
                            if n not in out or row[1] > out[n]:
                                out[n] = row[1]
                    break
                except Exception:
                    pass
            # 429/503 等限流: 不能当成"没有 jp 大图"直接回退小图.
            await asyncio.sleep(3 * (attempt + 1))
        self._prefix_cache[prefix] = out
        return out

    async def _extrafanart_wayback(self, small: list[str], page_ts: str) -> list[str]:
        """小图(-N, 120x90)尽量换成 Wayback 的大图(jp-N); 找不到大图时回退小图."""
        if not small:
            return []
        first = small[0]
        jp_map: dict[int, str] = {}
        if "-" in first.rsplit("/", 1)[1]:
            jp_map = await self._cdx_prefix(first.rsplit("-", 1)[0] + "jp-")
        out: list[str] = []
        for u in small:
            m = re.search(r"-(\d+)\.jpe?g$", u)
            n = int(m.group(1)) if m else None
            ts_jp = jp_map.get(n) if n is not None else None
            if ts_jp:
                jp_url = re.sub(r"-(\d+\.jpe?g)$", r"jp-\1", u)
                out.append(f"https://web.archive.org/web/{ts_jp}id_/{jp_url}")
            else:
                out.append(f"https://web.archive.org/web/{page_ts}id_/{u}")
        # 保留全部图片: 有 jp 大图的用大图, 没有的用 -N 小图, 不丢张数.
        return out

    async def _cdx(self, url: str) -> list[str]:
        if url in self._cdx_cache:
            return self._cdx_cache[url]
        query = f"{_CDX}?url={quote(url, safe='')}&output=json&filter=statuscode:200&limit={_CDX_LIMIT}"
        tss: list[str] = []
        for attempt in range(5):
            try:
                text = await self._http.get_text(query)
            except Exception:
                text = ""
            if text.strip().startswith("["):
                try:
                    rows = json.loads(text)
                    tss = [str(row[1]) for row in rows[1:] if len(row) > 1]
                    break
                except Exception:
                    pass
            # 429/503 等限流响应不是 JSON, 退避重试后再放弃.
            await asyncio.sleep(3 * (attempt + 1))
        self._cdx_cache[url] = tss
        return tss

    async def _snapshot(self, ts: str, url: str) -> str:
        try:
            raw = await self._http.get_bytes(_SNAPSHOT.format(ts=ts, url=f"http://{url}"))
        except Exception:
            return ""
        for encoding in ("utf-8", "euc_jp", "cp932"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")

    async def _mgstage(self, number: str) -> MediaMetadata | None:
        url = f"www.mgstage.com/product/product_detail/{number}/"
        for ts in await self._cdx(url):
            html = await self._snapshot(ts, url)
            if not html or ("商品紹介" not in html and "出演" not in html):
                continue
            fields = parse_mgstage(html)
            if not fields["title"]:
                continue
            return MediaMetadata(
                number=number,
                title=fields["title"],
                actors=[FilmActor(name=a) for a in fields["actors"]],
                studio=fields["studio"],
                publisher=fields["publisher"],
                series=fields["series"],
                runtime=fields["runtime"],
                release=fields["release"],
                tags=fields["tags"],
                plot=fields["plot"],
                poster_urls=fields["poster_urls"],
                thumb_urls=fields["thumb_urls"],
                extrafanart=fields["extrafanart"],
                source_url=f"https://web.archive.org/web/{ts}/{url}",
                external_id=number,
            )
        return None

    async def _cdx_dir(self, prefix: str) -> dict[str, tuple[str, str]]:
        """CDX 前缀查询: 文件名 -> (最新 200 时间戳, 原始 URL)."""
        if prefix in self._dir_cache:
            return self._dir_cache[prefix]
        query = f"{_CDX}?url={quote(prefix, safe='')}&matchType=prefix&output=json&filter=statuscode:200&limit=200"
        out: dict[str, tuple[str, str]] = {}
        for attempt in range(5):
            try:
                text = await self._http.get_text(query)
            except Exception:
                text = ""
            if text.strip().startswith("["):
                try:
                    for row in json.loads(text)[1:]:
                        if len(row) < 3:
                            continue
                        name = row[2].rsplit("/", 1)[-1]
                        if name not in out or row[1] > out[name][0]:
                            out[name] = (str(row[1]), str(row[2]))
                    break
                except Exception:
                    pass
            await asyncio.sleep(3 * (attempt + 1))
        self._dir_cache[prefix] = out
        return out

    async def _adult_wiki(self, number: str) -> MediaMetadata | None:
        """无 Wayback 详情页时的兜底: adult-wiki 搜索 → 作品页 → 字段 + 存档图片."""
        try:
            search_html = await self._http.get_text("https://adult-wiki.net/search/?keyword=" + quote(number))
        except Exception:
            return None
        wanted = {cid.lower() for cid in _cid_candidates(number)}
        chosen: tuple[str, str, str] | None = None
        for raw in re.findall(r'href="([^"]*details/\?[^"]*pno=[^"]+)"', search_html):
            href = html_lib.unescape(raw)
            a = re.search(r'[?&]actress=([^&"]+)', href)
            p = re.search(r'[?&]pno=([^&"]+)', href)
            if not a or not p:
                continue
            pno = p.group(1).strip()
            chosen = (href, a.group(1), pno)
            if pno.lower() in wanted:
                break
        if chosen is None:
            return None
        _, actress, pno = chosen
        page_url = "https://adult-wiki.net/details/?actress=" + quote(html_lib.unescape(actress)) + "&pno=" + quote(pno)
        try:
            page_html = await self._http.get_text(page_url)
        except Exception:
            return None
        fields = parse_adult_wiki(page_html)
        if not fields["title"]:
            return None
        image = fields["og_image"]
        dir_prefix = image.rsplit("/", 1)[0] + "/" if image else ""
        if not dir_prefix and fields["pno"]:
            dir_prefix = f"https://pics.dmm.co.jp/digital/video/{fields['pno']}/"
        files = await self._cdx_dir(re.sub(r"^https?://", "", dir_prefix)) if dir_prefix else {}
        stem = fields["pno"]
        if image:
            image_name = image.rsplit("/", 1)[-1]
            if image_name.endswith("pl.jpg"):
                stem = image_name[:-6]

        def wb(name: str) -> str | None:
            item = files.get(name)
            return f"https://web.archive.org/web/{item[0]}id_/{item[1]}" if item else None

        poster = wb(stem + "ps.jpg")
        thumb = wb(stem + "pl.jpg")
        samples = sorted({int(n) for n in re.findall(re.escape(stem) + r"-(\d+)\.jpg", page_html)})
        extra: list[str] = []
        for n in samples:
            url = wb(f"{stem}jp-{n}.jpg") or wb(f"{stem}-{n}.jpg")
            if url:
                extra.append(url)
        return MediaMetadata(
            number=number,
            title=fields["title"],
            actors=[FilmActor(name=a) for a in fields["actors"]],
            series=fields["series"],
            directors=fields["directors"],
            runtime=fields["runtime"],
            release=fields["release"],
            plot=fields["plot"],
            poster_urls=[poster] if poster else [],
            thumb_urls=[thumb] if thumb else [],
            extrafanart=extra,
            source_url=page_url,
            external_id=fields["pno"] or pno,
        )

    @override
    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        partial = query.partial_result
        # 已有剧情说明常规来源已覆盖, 不再查 Wayback.
        if partial is not None and partial.plot:
            return None
        # 先试 mgstage (プレステージ 系带特典, 字段与剧照更全/更大), 失败再走 DMM 旧页.
        mg = await self._mgstage(str(query.number))
        if mg is not None:
            return mg
        for cid in _cid_candidates(str(query.number)):
            for url in _detail_urls(cid):
                for ts in await self._cdx(url):
                    html = await self._snapshot(ts, url)
                    if not html or ("出演者" not in html and "品番" not in html):
                        continue
                    fields = parse(html)
                    if not fields["title"]:
                        continue
                    return MediaMetadata(
                        number=query.number,
                        title=fields["title"],
                        actors=[FilmActor(name=a) for a in fields["actors"]],
                        studio=fields["studio"],
                        publisher=fields["publisher"],
                        series=fields["series"],
                        directors=fields["directors"],
                        runtime=fields["runtime"],
                        release=fields["release"],
                        tags=fields["tags"],
                        plot=fields["plot"],
                        poster_urls=fields["poster_urls"],
                        thumb_urls=fields["thumb_urls"],
                        extrafanart=await self._extrafanart_wayback(fields["extrafanart"], ts),
                        source_url=f"https://web.archive.org/web/{ts}/{url}",
                        external_id=cid,
                    )
        aw = await self._adult_wiki(str(query.number))
        if aw is not None:
            return aw
        return None


class Plugin(FilmSourcePlugin):
    config_model = EmptyPluginConfig

    @classmethod
    @override
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="monocon.dmm_wayback",
            name="dmm_wayback",
            version="0.1.13",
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
                    "poster_urls",
                    "thumb_urls",
                    "extrafanart",
                }
            ),
            traits=frozenset({SourceTrait.NEEDS_PARTIAL}),
            urls=("https://web.archive.org",),
            rate_limit=2.0,
        )

    @override
    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        return _WaybackProvider(context)
