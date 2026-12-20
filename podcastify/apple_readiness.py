import logging
import struct
from pathlib import Path
from typing import Any, List, Optional, Union

from podcastify.config import Config
from podcastify.parser import Episode, EpisodeManager, PodcastChannelModel

logger = logging.getLogger(__name__)

_MAX_IMAGE_HEADER_BYTES = 1024 * 1024
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_SOF_MARKERS = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


class AppleReadiness:
    @classmethod
    def warn(cls, podcast_name: str, channel: PodcastChannelModel, episodes: List[Episode]) -> None:
        image_url = EpisodeManager.resolve_image_url(podcast_name, channel.image)
        if not image_url:
            cls._warn(podcast_name, "no show artwork (itunes:image)")
        elif channel.image and not channel.image.startswith(("http://", "https://")):
            image_path = Config.PUBLIC_ROOT / podcast_name / Path(channel.image).name
            if not cls._valid_local_image(image_path):
                cls._warn(podcast_name, "show artwork must be square JPEG or PNG between 1400 and 3000 px")

        if not cls._has_category(channel.categories):
            cls._warn(podcast_name, "no category (itunes:category)")

        unsupported = [
            episode.path.name for episode in episodes if episode.path.suffix.lower() in Config.NON_APPLE_MEDIA_TYPES
        ]
        if unsupported:
            names = ", ".join(unsupported[:3])
            remainder = len(unsupported) - min(len(unsupported), 3)
            suffix = f" and {remainder} more" if remainder else ""
            formats = ", ".join(sorted(Config.NON_APPLE_MEDIA_TYPES))
            cls._warn(
                podcast_name,
                f"{len(unsupported)} episode(s) use formats Apple Podcasts does not accept ({formats}): {names}{suffix}",
            )

    @staticmethod
    def _warn(podcast_name: str, reason: str) -> None:
        logger.warning(f"{podcast_name}: not ready for Apple Podcasts: {reason}")

    @staticmethod
    def _has_category(categories: Union[str, List[Any], dict, None]) -> bool:
        entries = categories if isinstance(categories, list) else [categories]
        for item in entries:
            if isinstance(item, str):
                name = item
            elif isinstance(item, (list, tuple)):
                name = item[0] if item else None
            elif isinstance(item, dict):
                name = item.get("name")
            else:
                name = None
            if isinstance(name, str) and name.strip():
                return True
        return False

    @classmethod
    def _valid_local_image(cls, path: Path) -> bool:
        try:
            with path.open("rb") as image:
                signature = image.read(2)
                if signature == _PNG_SIGNATURE[:2] and signature + image.read(6) == _PNG_SIGNATURE:
                    dimensions = cls._png_dimensions(image)
                elif signature == b"\xff\xd8":
                    dimensions = cls._jpeg_dimensions(image)
                else:
                    dimensions = None
        except OSError, ValueError, struct.error:
            return False
        return bool(dimensions and dimensions[0] == dimensions[1] and 1400 <= dimensions[0] <= 3000)

    @staticmethod
    def _png_dimensions(image) -> Optional[tuple[int, int]]:
        header = image.read(16)
        if len(header) != 16 or header[:4] != b"\x00\x00\x00\r" or header[4:8] != b"IHDR":
            return None
        return struct.unpack(">II", header[8:16])

    @staticmethod
    def _jpeg_dimensions(image) -> Optional[tuple[int, int]]:
        consumed = 2
        while consumed < _MAX_IMAGE_HEADER_BYTES:
            byte = image.read(1)
            if len(byte) != 1:
                return None
            consumed += 1
            if byte != b"\xff":
                return None
            marker_byte = image.read(1)
            consumed += len(marker_byte)
            while marker_byte == b"\xff":
                marker_byte = image.read(1)
                consumed += len(marker_byte)
            if len(marker_byte) != 1 or marker_byte in (b"\x00", b"\xd8", b"\xd9"):
                return None
            marker = marker_byte[0]
            if marker in {0x01, *range(0xD0, 0xD8)}:
                continue
            length_bytes = image.read(2)
            if len(length_bytes) != 2:
                return None
            segment_length = struct.unpack(">H", length_bytes)[0]
            if segment_length < 2 or consumed + segment_length > _MAX_IMAGE_HEADER_BYTES:
                return None
            if marker in _JPEG_SOF_MARKERS:
                if segment_length < 7:
                    return None
                frame = image.read(5)
                if len(frame) != 5:
                    return None
                height, width = struct.unpack(">HH", frame[1:5])
                return width, height
            image.seek(segment_length - 2, 1)
            consumed += segment_length
        return None
