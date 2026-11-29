"""海报裁剪与封面角标. 裁切判定分为尺寸与内容类型两层."""

from collections.abc import Mapping
from pathlib import Path
from typing import Literal

import structlog
from PIL import Image, ImageFilter, ImageOps

from ..enums import WatermarkCorner, WatermarkKind
from ..parsing import ContentType, FileInfo, Mosaic, shows_uncensored
from .watermarks import load_stamp

logger = structlog.get_logger()

# 标准 DVD 封面约 800x538, 海报为右侧约 379x538 (≈0.704); 默认取 0.7.
_DEFAULT_POSTER_RATIO = 0.7
_DEFAULT_JPEG_QUALITY = 95

# 自动裁切假定封面是横版夹页: 右侧 height × poster_ratio 为竖版海报. 仅传统 JAV 类型符合;
# 欧美与 FC2 的来源只给横版场景图, 国产 / 动漫 / 素人的封面不保证是夹页.
_AUTO_CROP_CONTENT_TYPES: frozenset[ContentType] = frozenset({ContentType.CENSORED, ContentType.UNCENSORED})
# 用横版图合成海报的类型: 欧美只有横版场景图; 无码片的官方海报常常很小 (HEYZO 实测 136x194),
# 与其把它放大或裁一条, 不如用清晰封面合成一张.
_AUTO_BLUR_CONTENT_TYPES: frozenset[ContentType] = frozenset({ContentType.WESTERN, ContentType.UNCENSORED})

#: 背景模糊半径 (相对画布短边的比例, 渲染时换算成像素).
_DEFAULT_BLUR_RADIUS_RATIO = 0.04
#: 合成海报的固定高度: 由我们生成, 统一尺寸让片库外观整齐.
_DEFAULT_BLUR_HEIGHT = 800

# 与自动右侧比 `0.7000` 共存于 op=crop.
CROP_BOX_ARGS_PREFIX = "box:"
# 派生键中附加的变换: 顺时针旋转.
_CROP_ROTATION_TOKEN = "r"

_EXIF_ORIENTATION_TAG = 0x0112
# EXIF 方向 5-8 是转置类变换, 宽高互换.
_SWAPPED_ORIENTATIONS = frozenset((5, 6, 7, 8))
# 顺时针角度 → Pillow 的逆时针转置.
_TRANSPOSE_BY_ROTATION: dict[int, Image.Transpose] = {
    90: Image.Transpose.ROTATE_270,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}

# 裁切前施加的顺时针旋转, 仅 90° 整数倍: 走像素矩阵转置, 不重采样.
CropRotation = Literal[0, 90, 180, 270]


def _save_jpeg(img: Image.Image, path: Path, quality: int) -> None:
    """落盘为 JPEG, 格式由本函数决定而非路径后缀.

    带 alpha 的源图不能直接存 JPEG: Pillow 按 ``.jpg`` 后缀选中 JPEG 编码器后拒绝
    RGBA. 源图是下载来的, 调用方无法预判它是否为 RGBA, 故转码不交给调用方.
    """
    img.convert("RGB").save(path, format="JPEG", quality=quality)


def format_crop_box_args(left: int, top: int, right: int, bottom: int, *, rotation: CropRotation = 0) -> str:
    """派生键: 像素框 + 非 0 的旋转, 否则换角度会命中同一结果."""
    args = f"{CROP_BOX_ARGS_PREFIX}{left},{top},{right},{bottom}"
    if rotation:
        args += f":{_CROP_ROTATION_TOKEN}{rotation}"
    return args


def rotated_size(size: tuple[int, int], rotation: CropRotation) -> tuple[int, int]:
    """90° / 270° 旋转后的尺寸: 宽高互换."""
    return (size[1], size[0]) if rotation in (90, 270) else size


def _read_orientation(img: Image.Image) -> int:
    """EXIF 方向标记; 缺失 / 非法按 1 (正常) 处理, 不因坏 EXIF 拒绝整张图."""
    try:
        value = img.getexif().get(_EXIF_ORIENTATION_TAG)
    except Exception as e:
        logger.debug("read exif orientation failed", error=str(e))
        return 1
    return value if isinstance(value, int) and 1 <= value <= 8 else 1


def probe_oriented_size(path: Path) -> tuple[int, int] | None:
    """EXIF 转正后的像素尺寸. 损坏 / 非图像返回 None."""
    try:
        with Image.open(path) as img:
            orientation = _read_orientation(img)
            width, height = img.size
    except Exception as e:
        logger.debug("probe_oriented_size failed", path=str(path), error=str(e))
        return None
    if orientation in _SWAPPED_ORIENTATIONS:
        return (height, width)
    return (width, height)


def _apply_rotation(img: Image.Image, rotation: CropRotation) -> Image.Image:
    method = _TRANSPOSE_BY_ROTATION.get(rotation)
    return img.transpose(method) if method is not None else img


def validate_crop_box(box: tuple[int, int, int, int], image_size: tuple[int, int]) -> bool:
    left, top, right, bottom = box
    w, h = image_size
    if w <= 0 or h <= 0:
        return False
    return left >= 0 and top >= 0 and right <= w and bottom <= h and left < right and top < bottom


def probe_size(path: Path) -> tuple[int, int] | None:
    # 损坏 / 非图像返回 None, 不抛异常.
    try:
        with Image.open(path) as img:
            return img.size
    except Exception as e:
        logger.debug("probe_size failed", path=str(path), error=str(e))
        return None


#: 官方海报的最长边低于此值就认为不够清晰, 改用封面合成.
_BLUR_MIN_EDGE = 400


def should_crop_poster(
    thumb_size: tuple[int, int] | None,
    candidate_size: tuple[int, int] | None,
    *,
    skip_ratio: float = 0.9,
    min_edge: int = _BLUR_MIN_EDGE,
) -> bool:
    """只依据尺寸与阈值判定. 无 thumb 尺寸则 False. 无 poster 候选则 True.

    候选本身已是竖版 (宽/高 ≤ 0.8) 就当作原生海报, 不裁剪 —— 它是设计好的海报, 从封面裁一条
    只会切掉构图与文字. 高比阈值只用于判断"候选是不是被缩小过的横版图": 候选够高 (b/h ≥
    skip_ratio) 时不裁, 裁剪有错位风险.
    """
    if thumb_size is None:
        return False
    if candidate_size is None:
        return True
    width, height = candidate_size
    if width <= 0 or height <= 0:
        return False
    # 原生竖版海报: 裁它反而更差 (实测 DMM 的 ps 是 612x833 的成品海报, 从 1771x1250 的封面
    # 右侧裁出来会把左侧标题切掉一半).
    if (width / height) <= 0.8:
        # 原生竖版海报不裁. 但几百像素的缩略图例外: 它和封面是同一版面的等比缩小,
        # 从封面裁出来反而清晰一倍以上 (实测 DMM 早期作品的 147x200 对 800x539 的封面).
        return max(width, height) < min_edge
    h = thumb_size[1]
    if h <= 0:
        return False
    return (height / h) < skip_ratio


def allows_poster_crop(content_type: ContentType, *, is_vr: bool = False) -> bool:
    """自动裁切只对封面为横版夹页的类型启用. VR 封面是专用布局, 裁切得不到可用海报."""
    return content_type in _AUTO_CROP_CONTENT_TYPES and not is_vr


#: VR 官方海报常见尺寸上限: 实测 DMM 的 VR 条目只给 147x200 的缩略图, 剧照首图才是成品海报.
_VR_POSTER_MIN_EDGE = 400


def vr_poster_too_small(candidate_size: tuple[int, int] | None) -> bool:
    """VR 的官方海报够不够清晰; 没有候选取而代之的是剧照首图."""
    if candidate_size is None:
        return True
    width, height = candidate_size
    if width <= 0 or height <= 0:
        return True
    return max(width, height) < _VR_POSTER_MIN_EDGE


def allows_blur_poster(content_type: ContentType) -> bool:
    """没有竖版海报的类型: 用横版图合成海报, 不裁切."""
    return content_type in _AUTO_BLUR_CONTENT_TYPES


def should_blur_poster(
    candidate_size: tuple[int, int] | None, *, vertical_max_ratio: float = 0.8, min_edge: int = _BLUR_MIN_EDGE
) -> bool:
    """按候选的形态与清晰度决定要不要合成.

    低清候选直接合成: 几百像素的竖版图放大后糊得没法看 (实测 HEYZO 只给 136x194).
    清晰的竖版候选则沿用 —— 合成会把完整横版画面缩进竖版, 不如原生海报.
    横版候选说明它本来不是海报, 合成才是正解.
    """
    if candidate_size is None:
        return True
    width, height = candidate_size
    if width <= 0 or height <= 0:
        return True
    if max(width, height) < min_edge:
        return True
    return (width / height) > vertical_max_ratio


def needs_upscale(
    size: tuple[int, int] | None,
    file_bytes: int,
    *,
    max_dim_threshold: int,
    max_bytes_threshold: int,
) -> bool:
    """最长边 < max_dim_threshold 且 文件大小 ≤ max_bytes_threshold. 无法读取尺寸时不超分."""
    if size is None:
        return False
    if file_bytes > max_bytes_threshold:
        return False
    return max(size) < max_dim_threshold


def crop_poster(
    thumb_path: Path,
    poster_path: Path,
    *,
    poster_ratio: float = _DEFAULT_POSTER_RATIO,
    jpeg_quality: int = _DEFAULT_JPEG_QUALITY,
) -> bool:
    """海报取封面右侧, 宽度 = height × poster_ratio."""
    try:
        img = Image.open(thumb_path)
        w, h = img.size

        target_w = int(h * poster_ratio)
        if target_w >= w:
            # 已足够窄, 整图作为海报.
            _save_jpeg(img, poster_path, jpeg_quality)
            return True

        # 从右侧裁剪.
        left = w - target_w
        cropped = img.crop((left, 0, w, h))
        poster_path.parent.mkdir(parents=True, exist_ok=True)
        _save_jpeg(cropped, poster_path, jpeg_quality)
        return True
    except Exception as e:
        logger.warning("poster crop failed", path=str(thumb_path), error=str(e))
        return False


def blur_poster(
    thumb_path: Path,
    poster_path: Path,
    *,
    poster_ratio: float = _DEFAULT_POSTER_RATIO,
    jpeg_quality: int = _DEFAULT_JPEG_QUALITY,
    blur_radius_ratio: float = _DEFAULT_BLUR_RADIUS_RATIO,
    poster_height: int = _DEFAULT_BLUR_HEIGHT,
) -> bool:
    """横版图 → 竖版海报: 等比放大模糊作底, 中间叠等比缩放的整张图.

    裁切会把多演员的画面切掉一部分 (只留一个人), 这里保留完整画面: 背景填满画布并模糊,
    前景等比缩放后居中, 上下留出的模糊区不丢信息.

    输出尺寸固定为 ``poster_height × poster_height * poster_ratio`` —— 合成海报是我们生成的,
    统一高度能让片库看起来整齐; 源图多小就放大到该高度, 大到该高度就缩下来.
    """
    try:
        with Image.open(thumb_path) as img:
            img = img.convert("RGB")
            w, h = img.size
            if w <= 0 or h <= 0 or poster_height <= 0:
                return False
            target_h = poster_height
            target_w = int(target_h * poster_ratio)
            if target_w <= 0:
                return False
            # 背景: cover 填满画布 (居中裁剪), 再按画布短边比例模糊.
            scale = max(target_w / w, target_h / h)
            bg_w, bg_h = int(w * scale), int(h * scale)
            background = img.resize((bg_w, bg_h), Image.Resampling.LANCZOS)
            left = (bg_w - target_w) // 2
            top = (bg_h - target_h) // 2
            background = background.crop((left, top, left + target_w, top + target_h))
            radius = max(1, int(min(target_w, target_h) * blur_radius_ratio))
            background = background.filter(ImageFilter.GaussianBlur(radius))
            # 前景: 先按画布宽度铺满; 竖版源会超出画布高度, 那就改为按高度铺满、水平居中.
            fg_h = int(h * target_w / w)
            if fg_h <= target_h:
                foreground = img.resize((target_w, fg_h), Image.Resampling.LANCZOS)
                background.paste(foreground, (0, (target_h - fg_h) // 2))
            else:
                fg_w = int(w * target_h / h)
                foreground = img.resize((fg_w, target_h), Image.Resampling.LANCZOS)
                background.paste(foreground, ((target_w - fg_w) // 2, 0))
            poster_path.parent.mkdir(parents=True, exist_ok=True)
            _save_jpeg(background, poster_path, jpeg_quality)
            return True
    except Exception as e:
        logger.warning("poster blur failed", path=str(thumb_path), error=str(e))
        return False


def crop_box(
    src_path: Path,
    dest_path: Path,
    box: tuple[int, int, int, int],
    *,
    rotation: CropRotation = 0,
    jpeg_quality: int = _DEFAULT_JPEG_QUALITY,
) -> bool:
    """先按 EXIF 转正、再顺时针旋转, 最后裁切; 框相对旋转后的图像 (见 ``validate_crop_box``)."""
    try:
        with Image.open(src_path) as src:
            orientation = _read_orientation(src)
            img = ImageOps.exif_transpose(src) if orientation != 1 else src
            img = _apply_rotation(img, rotation)
            if not validate_crop_box(box, img.size):
                logger.warning(
                    "crop box invalid",
                    path=str(src_path),
                    box=box,
                    rotation=rotation,
                    size=img.size,
                )
                return False
            cropped = img.crop(box)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            _save_jpeg(cropped, dest_path, jpeg_quality)
        return True
    except Exception as e:
        logger.warning("box crop failed", path=str(src_path), error=str(e))
        return False


# 按图高缩放, 海报与封面同高时一样大.
_DEFAULT_SCALE = 0.08
_SCALE_MIN = 0.03
_SCALE_MAX = 0.25
_STAMP_MIN_HEIGHT = 16

_FIXED_KINDS: frozenset[str] = frozenset(
    (WatermarkKind.SUBTITLE, WatermarkKind.UNCENSORED, WatermarkKind.CRACKED, WatermarkKind.LEAKED)
)
_RIGHT_CORNERS = frozenset((WatermarkCorner.TOP_RIGHT, WatermarkCorner.BOTTOM_RIGHT))
_BOTTOM_CORNERS = frozenset((WatermarkCorner.BOTTOM_LEFT, WatermarkCorner.BOTTOM_RIGHT))


def _stamp_stems(
    *,
    has_subtitle: bool,
    uncensored: bool,
    mosaic: Mosaic | None,
    definition: str | None,
) -> list[str]:
    """相位 → PNG 主干, 顺序: 中字 / 无码 / 破解 / 流出 / 分辨率."""
    stems: list[str] = []
    if has_subtitle:
        stems.append("subtitle")
    if uncensored:
        stems.append("uncensored")
    if mosaic is Mosaic.CRACKED:
        stems.append("cracked")
    elif mosaic is Mosaic.LEAKED:
        stems.append("leaked")
    if definition:
        stems.append(definition.casefold())
    return stems


def _stamp_kind(stem: str) -> WatermarkKind:
    if stem in _FIXED_KINDS:
        return WatermarkKind(stem)
    return WatermarkKind.DEFINITION


def _corner_for(stem: str, corners: Mapping[WatermarkKind, WatermarkCorner] | None) -> WatermarkCorner:
    kind = _stamp_kind(stem)
    if corners is None:
        return WatermarkCorner.TOP_LEFT
    return corners.get(kind, WatermarkCorner.TOP_LEFT)


def _fit_stamp(stamp: Image.Image, target_h: int) -> Image.Image | None:
    """裁掉透明边再按高度缩放. 无可见像素则跳过."""
    rgba = stamp.convert("RGBA")
    bbox = rgba.getbbox()
    if bbox is None:
        return None
    cropped = rgba.crop(bbox)
    width, height = cropped.size
    if height <= 0 or width <= 0:
        return None
    new_h = target_h
    new_w = max(1, round(width * new_h / height))
    return cropped.resize((new_w, new_h), Image.Resampling.LANCZOS)


def _paste_stamps(
    img: Image.Image,
    stamps_by_corner: dict[WatermarkCorner, list[Image.Image]],
    *,
    pad: int,
    gap: int,
) -> None:
    """同角按列表顺序向内叠: 上角往下, 下角往上; 右角右对齐."""
    width, height = img.size
    for corner, stamps in stamps_by_corner.items():
        if not stamps:
            continue
        right = corner in _RIGHT_CORNERS
        if corner in _BOTTOM_CORNERS:
            y = height - pad
            for stamp in stamps:
                stamp_w, stamp_h = stamp.size
                y -= stamp_h
                x = width - pad - stamp_w if right else pad
                img.paste(stamp, (x, y), stamp)
                y -= gap
        else:
            y = pad
            for stamp in stamps:
                stamp_w, stamp_h = stamp.size
                x = width - pad - stamp_w if right else pad
                img.paste(stamp, (x, y), stamp)
                y += stamp_h + gap


def apply_cover_watermarks(
    path: Path,
    *,
    has_subtitle: bool,
    uncensored: bool,
    mosaic: Mosaic | None,
    definition: str | None,
    jpeg_quality: int = _DEFAULT_JPEG_QUALITY,
    watermark_dir: Path | None = None,
    scale: float = _DEFAULT_SCALE,
    corners: Mapping[WatermarkKind, WatermarkCorner] | None = None,
) -> bool:
    """叠到库路径封面/海报. 无标记或无图则不动. 不修改 Resource 原图."""
    stems = _stamp_stems(has_subtitle=has_subtitle, uncensored=uncensored, mosaic=mosaic, definition=definition)
    if not stems:
        return False
    try:
        with Image.open(path) as src:
            img = src.convert("RGBA")
        width, height = img.size
        if width <= 0 or height <= 0:
            return False
        ratio = min(_SCALE_MAX, max(_SCALE_MIN, scale))
        target_h = max(_STAMP_MIN_HEIGHT, round(height * ratio))
        pad = max(4, target_h // 8)
        gap = max(4, target_h // 10)
        grouped: dict[WatermarkCorner, list[Image.Image]] = {corner: [] for corner in WatermarkCorner}
        for stem in stems:
            raw = load_stamp(stem, watermark_dir)
            if raw is None:
                continue
            fitted = _fit_stamp(raw, target_h)
            if fitted is None:
                continue
            grouped[_corner_for(stem, corners)].append(fitted)
        if not any(grouped.values()):
            return False
        _paste_stamps(img, grouped, pad=pad, gap=gap)
        _save_jpeg(img, path, jpeg_quality)
        return True
    except Exception as e:
        logger.warning("cover watermark failed", path=str(path), error=str(e))
        return False


def apply_cover_watermarks_from_info(
    path: Path,
    info: FileInfo,
    content_type: ContentType,
    *,
    jpeg_quality: int = _DEFAULT_JPEG_QUALITY,
    watermark_dir: Path | None = None,
    scale: float = _DEFAULT_SCALE,
    corners: Mapping[WatermarkKind, WatermarkCorner] | None = None,
) -> bool:
    """``content_type`` 是条目类型: 无码章与列表角标同用 ``parsing/file_info.py::shows_uncensored`` 的口径."""
    return apply_cover_watermarks(
        path,
        has_subtitle=info.has_subtitle,
        uncensored=shows_uncensored(info.mosaic, content_type),
        mosaic=info.mosaic,
        definition=info.definition,
        jpeg_quality=jpeg_quality,
        watermark_dir=watermark_dir,
        scale=scale,
        corners=corners,
    )
