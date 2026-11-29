"""刮削期按 ``download_resources`` 下载 / 裁剪 / 就地超分, 返回应写入 metadata 的 URL.

与整理到媒体库路径无关. 任一步失败不抛, 仅降级.
"""

import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from ..config import DownloadableResource
from ..enums import PosterPrefer, UncensoredPosterMode
from ..parsing import ContentType
from ..sr import get_preset_meta, run_SR
from .images import (
    CropRotation,
    allows_blur_poster,
    allows_poster_crop,
    blur_poster,
    crop_box,
    crop_poster,
    format_crop_box_args,
    needs_upscale,
    probe_oriented_size,
    probe_size,
    rotated_size,
    should_blur_poster,
    should_crop_poster,
    validate_crop_box,
    vr_poster_too_small,
)
from .resource_store import RESOURCE_URL_PREFIX

if TYPE_CHECKING:
    from ..config import HotSettings, SrConfig
    from ..db.models import Resource
    from ..net.http import WebClient
    from .resource_store import ResourceStore

logger = structlog.get_logger()


@dataclass
class MaterializedImages:
    # fanart 不是 metadata 字段 (整理时按 JAV 约定取 thumb), 不在此返回.

    poster_urls: list[str]
    thumb_urls: list[str]
    trailer_urls: list[str]


def _internal_url(store: ResourceStore, locator_url: str) -> str:
    return f"{RESOURCE_URL_PREFIX}/{store.url_hash(locator_url)}"


def _winner_first(urls: list[str], winner: str | None) -> list[str]:
    """成功者前置, 其余候选 (下载失败与未尝试的) 保序留在尾部, 供来源恢复后重试."""
    return ([winner] if winner else []) + [u for u in urls if u != winner]


def _first_still(extrafanart_urls: dict[str, list[str]]) -> str | None:
    """剧照首图: 按站点顺序取第一个有图的站的第一张.

    日本 VR 片的剧照首图通常就是成品海报 —— 官方海报反而只给缩略图.
    """
    for urls in extrafanart_urls.values():
        if urls:
            return urls[0]
    return None


async def _acquire_first(urls: list[str], store: ResourceStore, client: WebClient) -> tuple[str | None, Path | None]:
    """按序尝试候选, 命中即停. 候选是同一张图的回退链, 逐个下载只会把它在 Resource 里存成多份."""
    for url in urls:
        local = await store.acquire(url, client)
        if local:
            return url, local
    return None, None


async def _acquire_best(
    urls: list[str], store: ResourceStore, client: WebClient, *, prefer_largest: bool
) -> tuple[str | None, Path | None]:
    """取海报: 默认按序命中即停; 要求最大图时全部下载后比最长边.

    不同来源的图尺寸差很多 (同片可能 147x200 与 1032x1472 并存), 顺序取会拿到小的那张.
    """
    if not prefer_largest:
        return await _acquire_first(urls, store, client)
    best_url: str | None = None
    best_local: Path | None = None
    best_edge = -1
    for url in urls:
        local = await store.acquire(url, client)
        if not local:
            continue
        size = probe_size(local)
        edge = max(size) if size else 0
        if edge > best_edge:
            best_url, best_local, best_edge = url, local, edge
    return best_url, best_local


def sr_args_dict(cfg: SrConfig) -> dict:
    pm = get_preset_meta(cfg.preset)
    return {"preset": cfg.preset, "tool": pm.tool, "model": pm.model, "scale": pm.scale}


async def _maybe_upscale(
    store: ResourceStore,
    resource: Resource,
    config: HotSettings,
    data_dir: Path,
) -> None:
    if not config.sr.enabled:
        return
    full = store.full_path(resource)
    size = probe_size(full)
    file_bytes = full.stat().st_size if full.exists() else 0
    if not needs_upscale(
        size,
        file_bytes,
        max_dim_threshold=config.sr.max_dim_threshold,
        max_bytes_threshold=config.sr.max_bytes_threshold,
    ):
        return

    async def producer(src: Path, out: Path) -> bool:
        result = await run_SR(src, out, config.sr, data_dir)
        return result.success

    await store.upscale_in_place(resource, sr_args_dict(config.sr), producer)


async def materialize_images(
    poster_urls: list[str],
    thumb_urls: list[str],
    trailer_urls: list[str],
    store: ResourceStore,
    client: WebClient,
    config: HotSettings,
    data_dir: Path,
    *,
    content_type: ContentType,
    extrafanart_urls: dict[str, list[str]] | None = None,
    is_vr: bool = False,
) -> MaterializedImages:
    """仅下载集合内的类型; 未选中的保留聚合 URL.

    候选按序尝试, 命中即停; 未命中的候选保序留在尾部, 供来源恢复后重试.
    extrafanart 仅下载到 Resource, 站点分组结构不重排.
    海报裁切只对 ``allows_poster_crop`` 放行的类型执行.
    """
    kinds = set(config.scraping.download_resources)
    # VR 的两种处理都只针对日本片: 欧美 VR 的官方海报是正常竖版图, 有别的来源可补,
    # 而「剧照首图即海报」这个巧合只在日系 VR 上成立.
    japanese_vr = is_vr and content_type is not ContentType.WESTERN

    # 无码片按站点配置三选一; 其余类型沿用各自固定的策略.
    uncensored_mode = config.scraping.poster.uncensored_mode
    is_uncensored = content_type is ContentType.UNCENSORED
    uncensored_blurs = is_uncensored and uncensored_mode is not UncensoredPosterMode.CROP_WHEN_POOR
    force_blur = is_uncensored and uncensored_mode is UncensoredPosterMode.ALWAYS_BLUR

    crop_enabled = (
        config.scraping.poster.crop and allows_poster_crop(content_type, is_vr=japanese_vr) and not uncensored_blurs
    )
    # 只有横版场景图的类型: 不裁切, 改用模糊底 + 居中叠图合成海报.
    blur_enabled = config.scraping.poster.blur and (uncensored_blurs or allows_blur_poster(content_type))

    # 下载 thumb.
    thumb_winner: str | None = None
    thumb_src: str | None = None
    thumb_local: Path | None = None
    if DownloadableResource.thumb in kinds:
        thumb_src, thumb_local = await _acquire_first(thumb_urls, store, client)
        thumb_winner = thumb_src  # 下面的兜底裁剪会改写 thumb_src, 排序只认本步下载到的那个
        if thumb_src:
            res = await store.get_by_url(thumb_src)
            if res:
                await _maybe_upscale(store, res, config, data_dir)

    # 下载 poster; 候选偏矮则从 thumb 裁剪.
    poster_winner: str | None = None
    poster_candidate_local: Path | None = None
    result_poster_urls = list(poster_urls)
    poster_prefer_largest = config.scraping.poster.prefer is PosterPrefer.LARGEST
    if DownloadableResource.poster in kinds:
        poster_winner, poster_candidate_local = await _acquire_best(
            poster_urls,
            store,
            client,
            prefer_largest=poster_prefer_largest,
        )
        # 下游按顺序取第一个可用, 所以把选中的那张提到首位, 否则「取最大」不会生效.
        if poster_prefer_largest and poster_winner and result_poster_urls[:1] != [poster_winner]:
            with contextlib.suppress(ValueError):
                result_poster_urls.remove(poster_winner)
            result_poster_urls.insert(0, poster_winner)

        # 裁剪与合成都需要 thumb 本地文件; 若未选 thumb 下载, 为这一步临时 acquire 首个 thumb.
        if thumb_local is None and thumb_urls and (crop_enabled or blur_enabled):
            thumb_src, thumb_local = await _acquire_first(thumb_urls, store, client)

        thumb_size = probe_size(thumb_local) if thumb_local else None
        cand_size = probe_size(poster_candidate_local) if poster_candidate_local else None

        # VR: 官方海报常是缩略图 (实测 147x200), 而剧照首图基本就是成品海报 (588x800).
        # 封面是 VR 专用布局裁不出可用海报, 所以这里直接换源, 不裁切也不合成.
        poster_switched = False
        if japanese_vr and extrafanart_urls and vr_poster_too_small(cand_size):
            first_still = _first_still(extrafanart_urls)
            if first_still is not None:
                still_src, still_local = await _acquire_first([first_still], store, client)
                if still_local is not None:
                    result_poster_urls = [still_src or first_still]
                    poster_candidate_local = still_local
                    cand_size = probe_size(still_local)
                    poster_switched = True
                    still_res = await store.get_by_url(still_src or first_still)
                    if still_res:
                        await _maybe_upscale(store, still_res, config, data_dir)

        if poster_switched:
            # 已经换成剧照首图: 不裁也不合成, 保持这张完整画面.
            pass
        elif (
            crop_enabled
            and should_crop_poster(
                thumb_size,
                cand_size,
                skip_ratio=config.scraping.poster.crop_skip_ratio,
                min_edge=config.scraping.poster.crop_min_edge,
            )
            and thumb_local
        ):
            ratio = config.scraping.poster.crop_ratio
            args = f"{ratio:.4f}"
            local_thumb = thumb_local

            async def crop_producer(dest: Path) -> bool:
                return crop_poster(
                    local_thumb, dest, poster_ratio=ratio, jpeg_quality=config.scraping.poster.jpeg_quality
                )

            crop_res = await store.acquire_derived(thumb_src or "", "crop", args, crop_producer)
            if crop_res:
                await _maybe_upscale(store, crop_res, config, data_dir)
                result_poster_urls = [_internal_url(store, crop_res.url)]
            else:
                result_poster_urls = _winner_first(poster_urls, poster_winner)
        elif blur_enabled and (force_blur or should_blur_poster(cand_size)) and thumb_local:
            # 没有可用的竖版海报: 用封面合成 (完整画面 + 模糊背景).
            # 底图固定取封面而非剧照: 封面是编辑过的宣传图 (标题与演员排版都在上面), 剧照只是
            # 场景截图; 换剧照分辨率更高, 但合成出来的东西已经不是海报了.
            ratio = config.scraping.poster.crop_ratio
            args = f"blur:{ratio:.4f}"
            local_thumb = thumb_local

            async def blur_producer(dest: Path) -> bool:
                return blur_poster(
                    local_thumb,
                    dest,
                    poster_ratio=ratio,
                    jpeg_quality=config.scraping.poster.jpeg_quality,
                    poster_height=config.scraping.poster.blur_height,
                )

            blur_res = await store.acquire_derived(thumb_src or "", "blur", args, blur_producer)
            if blur_res:
                await _maybe_upscale(store, blur_res, config, data_dir)
                result_poster_urls = [_internal_url(store, blur_res.url)]
            else:
                result_poster_urls = _winner_first(poster_urls, poster_winner)
        else:
            result_poster_urls = _winner_first(poster_urls, poster_winner)
            if poster_winner:
                res = await store.get_by_url(poster_winner)
                if res:
                    await _maybe_upscale(store, res, config, data_dir)

    # 下载预告片.
    trailer_winner: str | None = None
    if DownloadableResource.trailer in kinds:
        trailer_winner, _ = await _acquire_first(trailer_urls, store, client)

    # 下载剧照: 按站点优先级, 有结果即停.
    if DownloadableResource.extrafanart in kinds and extrafanart_urls:
        priority = list(extrafanart_urls.keys())
        await store.acquire_extrafanart(extrafanart_urls, priority, client)

    out = MaterializedImages(
        poster_urls=result_poster_urls,
        thumb_urls=_winner_first(thumb_urls, thumb_winner),
        trailer_urls=_winner_first(trailer_urls, trailer_winner),
    )
    logger.debug(
        "images materialized",
        kinds=sorted(kinds),
        poster=out.poster_urls[:1],
        thumb=out.thumb_urls[:1],
        trailer=out.trailer_urls[:1],
    )
    return out


async def manual_crop_image(
    source_url: str,
    box: tuple[int, int, int, int],
    store: ResourceStore,
    client: WebClient,
    config: HotSettings,
    data_dir: Path,
    *,
    subject: str,
    rotation: CropRotation = 0,
) -> str:
    """手动裁切源图, 返回内部 URL. 源可为外部 http(s) 或 ``/api/resources/{hash}``.

    先按 EXIF 转正、再顺时针旋转 ``rotation``, 之后按 ``box`` 裁切; 失败抛 ``ValueError``
    (消息可直接作 API detail); ``subject`` 组装提示文案 (如「封面图」「头像」).
    """
    source = await store.resolve_source(source_url, client)
    if source is None:
        raise ValueError(f"无法获取{subject}")

    size = probe_oriented_size(source.path)
    if size is None:
        raise ValueError(f"{subject}无法读取")
    if not validate_crop_box(box, rotated_size(size, rotation)):
        raise ValueError("裁切区域无效")

    args = format_crop_box_args(*box, rotation=rotation)
    jpeg_quality = config.scraping.poster.jpeg_quality

    async def producer(dest: Path) -> bool:
        return crop_box(source.path, dest, box, rotation=rotation, jpeg_quality=jpeg_quality)

    crop_res = await store.acquire_derived(source.locator, "crop", args, producer)
    if crop_res is None:
        raise ValueError("裁切失败")

    await _maybe_upscale(store, crop_res, config, data_dir)
    return _internal_url(store, crop_res.url)
