# 图片输入边界：统一验证不可信图片字节和本地文件。
from __future__ import annotations

import io
import os
import stat
import warnings
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

DEFAULT_IMAGE_FORMAT_EXTENSIONS: Final[Mapping[str, str]] = {
    "BMP" : ".bmp",
    "GIF" : ".gif",
    "JPEG": ".jpg",
    "PNG" : ".png",
    "WEBP": ".webp",
}
# 插件下载网络图片时接受的 Content-Type 与格式（不含 BMP）
WEB_IMAGE_MIME_FORMATS: Final[Mapping[str, str]] = {
    "image/gif" : "GIF",
    "image/jpeg": "JPEG",
    "image/png" : "PNG",
    "image/webp": "WEBP",
}
WEB_IMAGE_FORMAT_EXTENSIONS: Final[Mapping[str, str]] = {
    image_format: DEFAULT_IMAGE_FORMAT_EXTENSIONS[image_format]
    for image_format in WEB_IMAGE_MIME_FORMATS.values()
}
DEFAULT_IMAGE_FORMAT_SUFFIXES: Final[Mapping[str, frozenset[str]]] = {
    kind: frozenset({ext, ".jpeg"}) if kind == "JPEG" else frozenset({ext})
    for kind, ext in DEFAULT_IMAGE_FORMAT_EXTENSIONS.items()
}
_MAX_PNG_CHUNKS: Final = 4096
_PNG_TRAILER   : Final = b"\x00\x00\x00\x00IEND\xaeB`\x82"


class ImageValidationError(ValueError):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ImageValidationLimits:
    max_bytes        : int
    max_pixels       : int
    max_frames       : int        = 120
    max_dimension    : int | None = None
    max_decoded_bytes: int | None = None

    def __post_init__(self) -> None:
        for name in ("max_bytes", "max_pixels", "max_frames", "max_dimension", "max_decoded_bytes"):
            value = getattr(self, name)
            if value is None and name in {"max_dimension", "max_decoded_bytes"}:
                continue
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True, slots=True)
class ValidatedImage:
    """元数据取自完整解码结果，文件名不参与判定。"""

    format   : str
    extension: str
    width    : int
    height   : int
    frames   : int
    mode     : str


def _validate_png_container(payload: bytes) -> None:
    # Pillow.verify 校验数据块的 CRC。这里限制块数，并确认首个 IEND 恰在文件末尾。
    offset = 8
    for _ in range(_MAX_PNG_CHUNKS):
        if offset + 12 > len(payload):
            break
        length = int.from_bytes(payload[offset : offset + 4], "big")
        kind   = payload[offset + 4 : offset + 8]
        offset += length + 12
        if kind == b"IEND":
            if length == 0 and offset == len(payload) and payload.endswith(_PNG_TRAILER):
                return
            break
    raise ImageValidationError("invalid_container", "invalid PNG terminator or chunk count")


def _validate_container(payload: bytes, image_format: str) -> None:
    """检查容器截断和结束标记后的附加字节。"""

    if image_format == "JPEG" and not payload.endswith(b"\xff\xd9"):
        raise ImageValidationError("invalid_container", "JPEG has trailing or truncated data")
    if image_format == "PNG":
        _validate_png_container(payload)
    if image_format == "WEBP" and (
        len(payload) < 12
        or payload[:4] != b"RIFF"
        or payload[8:12] != b"WEBP"
        or int.from_bytes(payload[4:8], "little") + 8 != len(payload)
    ):
        raise ImageValidationError("invalid_container", "WebP container length is invalid")
    if image_format == "GIF" and not payload.endswith(b";"):
        raise ImageValidationError("invalid_container", "GIF has trailing or truncated data")


def _check_frame(
    image: Any, limits: ImageValidationLimits, allowed_modes: Collection[str] | None
) -> None:
    width, height = image.size
    if min(width, height) <= 0:
        raise ImageValidationError("invalid_dimensions", "image dimensions must be positive")
    if limits.max_dimension is not None and max(width, height) > limits.max_dimension:
        raise ImageValidationError("dimension_limit", "image dimension limit exceeded")
    if width * height > limits.max_pixels:
        raise ImageValidationError("pixel_limit", "image pixel limit exceeded")
    if allowed_modes is not None and image.mode not in allowed_modes:
        raise ImageValidationError("mode_not_allowed", "image mode is not allowed")
    if limits.max_decoded_bytes is not None:
        # 16 位灰度与浮点图虽为单通道，每个像素仍占多个字节。
        bpp = len(image.getbands())
        if image.mode in {"I", "F"}:
            bpp = 4
        elif image.mode.startswith("I;16"):
            bpp = 2
        if width * height * bpp > limits.max_decoded_bytes:
            raise ImageValidationError("decoded_bytes_limit", "image decoded-size limit exceeded")


def validate_image_bytes(
    payload: object,
    *,
    limits: ImageValidationLimits,
    format_extensions: Mapping[str, str]                = DEFAULT_IMAGE_FORMAT_EXTENSIONS,
    expected_format: str | None                         = None,
    allowed_modes: Mapping[str, Collection[str]] | None = None,
    allow_animation: bool                               = True,
) -> ValidatedImage:
    """在资源预算内完整解码每一帧并核验容器结束位置，防止附加其他格式的内容。"""

    if type(payload) is not bytes:
        raise ImageValidationError("invalid_type", "image payload must be bytes")
    if not payload:
        raise ImageValidationError("empty_image", "image payload is empty")
    if len(payload) > limits.max_bytes:
        raise ImageValidationError("bytes_limit", "image byte limit exceeded")

    try:
        from PIL import Image, ImageSequence, UnidentifiedImageError
    except ImportError as exc:
        raise ImageValidationError("decoder_unavailable", "image decoder is unavailable") from exc

    normalized_expected = str(expected_format or "").upper() or None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(payload)) as candidate:
                image_format = str(candidate.format or "").upper()
                extension    = format_extensions.get(image_format)
                if extension is None:
                    raise ImageValidationError(
                        "unsupported_format", "image format is not supported"
                    )
                if normalized_expected is not None and image_format != normalized_expected:
                    raise ImageValidationError(
                        "format_mismatch", "declared image type does not match its content"
                    )
                modes = allowed_modes.get(image_format, ()) if allowed_modes is not None else None
                _validate_container(payload, image_format)
                _check_frame(candidate, limits, modes)
                candidate.verify()

            # verify 会耗尽解码器；从同一份不可变字节重开，逐帧核验解码前后的模式与尺寸。
            with Image.open(io.BytesIO(payload)) as decoded:
                width, height = decoded.size
                mode   = decoded.mode
                frames = 0
                for frames, frame in enumerate(ImageSequence.Iterator(decoded), 1):
                    if frames > 1 and not allow_animation:
                        raise ImageValidationError(
                            "animation_not_allowed", "animated images are not allowed"
                        )
                    if frames > limits.max_frames:
                        raise ImageValidationError(
                            "frame_limit", "image frame count limit exceeded"
                        )
                    _check_frame(frame, limits, modes)
                    frame.load()
                    _check_frame(frame, limits, modes)
                if not frames:
                    raise ImageValidationError("invalid_image", "image contains no frames")
    except ImageValidationError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ImageValidationError(
            "decompression_bomb",
            "image decompression-bomb limit exceeded",
        ) from exc
    # 损坏的 PNG 缺少 tile 时，Pillow 的 verify 可能引发 IndexError。
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, IndexError) as exc:
        raise ImageValidationError("invalid_image", "image is invalid or undecodable") from exc

    return ValidatedImage(image_format, extension, width, height, frames, mode)


def validate_image_fd(
    fd: int,
    *,
    limits: ImageValidationLimits,
    expected_suffix: str | None                         = None,
    format_extensions: Mapping[str, str]                = DEFAULT_IMAGE_FORMAT_EXTENSIONS,
    format_suffixes: Mapping[str, Collection[str]]      = DEFAULT_IMAGE_FORMAT_SUFFIXES,
    allowed_modes: Mapping[str, Collection[str]] | None = None,
    allow_animation: bool                               = True,
) -> ValidatedImage:
    """对已打开的描述符最多多读一个字节以识别超限。"""

    try:
        info = os.fstat(fd)
    except OSError as exc:
        raise ImageValidationError("source_unavailable", "image file is unavailable") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ImageValidationError("not_regular_file", "image source is not a regular file")
    if info.st_size > limits.max_bytes:
        raise ImageValidationError("bytes_limit", "image byte limit exceeded")

    try:
        with os.fdopen(fd, "rb", closefd=False, buffering=0) as stream:
            original_offset = stream.tell()
            try:
                stream.seek(0)
                payload = stream.read(limits.max_bytes + 1)
            finally:
                stream.seek(original_offset)
    except OSError as exc:
        raise ImageValidationError("source_read_error", "image file could not be read") from exc

    validated = validate_image_bytes(
        payload,
        limits            = limits,
        format_extensions = format_extensions,
        allowed_modes     = allowed_modes,
        allow_animation   = allow_animation,
    )
    suffix = str(expected_suffix or "").casefold()
    if suffix and suffix not in {
        item.casefold() for item in format_suffixes.get(validated.format, ())
    }:
        raise ImageValidationError("format_mismatch", "image extension does not match its content")
    return validated


def stat_identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode), info.st_size, info.st_mtime_ns


def validate_image_path(
    path: Path,
    *,
    limits: ImageValidationLimits,
    require_matching_suffix: bool                       = True,
    format_extensions: Mapping[str, str]                = DEFAULT_IMAGE_FORMAT_EXTENSIONS,
    format_suffixes: Mapping[str, Collection[str]]      = DEFAULT_IMAGE_FORMAT_SUFFIXES,
    allowed_modes: Mapping[str, Collection[str]] | None = None,
    allow_animation: bool                               = True,
) -> ValidatedImage:
    """打开文件后核验其实际身份再解码，避免路径检查与读取之间的替换。"""

    source = Path(path)
    try:
        before = os.lstat(source)
    except OSError as exc:
        raise ImageValidationError("source_unavailable", "image file is unavailable") from exc
    if stat.S_ISLNK(before.st_mode):
        raise ImageValidationError("symlink", "symbolic-link images are not allowed")
    if not stat.S_ISREG(before.st_mode):
        raise ImageValidationError("not_regular_file", "image source is not a regular file")
    if before.st_nlink != 1:
        raise ImageValidationError("hardlink", "hard-linked images are not allowed")
    if before.st_size > limits.max_bytes:
        raise ImageValidationError("bytes_limit", "image byte limit exceeded")

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(source, flags)
    except OSError as exc:
        raise ImageValidationError("source_open_error", "image file could not be opened") from exc
    try:
        expected_identity = stat_identity(before)

        def check_identity() -> None:
            for current in (os.fstat(fd), os.lstat(source)):
                if current.st_nlink != 1 or stat_identity(current) != expected_identity:
                    raise ImageValidationError(
                        "source_changed", "image source changed during validation"
                    )

        check_identity()
        validated = validate_image_fd(
            fd,
            limits            = limits,
            expected_suffix   = source.suffix if require_matching_suffix else None,
            format_extensions = format_extensions,
            format_suffixes   = format_suffixes,
            allowed_modes     = allowed_modes,
            allow_animation   = allow_animation,
        )
        check_identity()
        return validated
    finally:
        os.close(fd)


__all__ = [
    "DEFAULT_IMAGE_FORMAT_EXTENSIONS",
    "DEFAULT_IMAGE_FORMAT_SUFFIXES",
    "ImageValidationError",
    "ImageValidationLimits",
    "ValidatedImage",
    "stat_identity",
    "validate_image_bytes",
    "validate_image_fd",
    "validate_image_path",
]
