import struct
from datetime import datetime, timezone

import pytest

from podcastify.apple_readiness import AppleReadiness
from podcastify.parser import Episode, EpisodeModel, PodcastChannelModel

PUBLISHED = datetime(2024, 1, 1, tzinfo=timezone.utc)


def _channel(**fields):
    return PodcastChannelModel.model_validate({"title": "T", "description": "D", **fields})


def _episode(path):
    return Episode(EpisodeModel(file=path.name), path, PUBLISHED, path.stat().st_size)


@pytest.fixture
def roots(tmp_path, monkeypatch):
    monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
    monkeypatch.setattr("podcastify.config.Config.BASE_URL", "http://localhost:8080")
    monkeypatch.setattr("podcastify.config.Config.NON_APPLE_MEDIA_TYPES", frozenset({".ogg", ".opus"}))
    directory = tmp_path / "show"
    directory.mkdir()
    return directory


class TestAppleReadinessWarnings:
    def test_warns_for_missing_artwork_category_and_formats(self, roots, caplog):
        episodes = []
        for name in ("one.ogg", "two.opus", "three.ogg", "four.opus"):
            path = roots / name
            path.write_bytes(b"")
            episodes.append(_episode(path))

        AppleReadiness.warn("show", _channel(), episodes)

        assert [record.message for record in caplog.records if record.levelname == "WARNING"] == [
            "show: not ready for Apple Podcasts: no show artwork (itunes:image)",
            "show: not ready for Apple Podcasts: no category (itunes:category)",
            "show: not ready for Apple Podcasts: 4 episode(s) use formats Apple Podcasts does not accept "
            "(.ogg, .opus): one.ogg, two.opus, three.ogg and 1 more",
        ]

    @pytest.mark.parametrize("size", [1399, 3001])
    def test_warns_for_out_of_range_png(self, roots, size, caplog):
        path = roots / "cover.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", size, size) + b"\x00" * 4)

        AppleReadiness.warn("show", _channel(image="cover.png", categories="Arts"), [])

        assert (
            "show: not ready for Apple Podcasts: show artwork must be square JPEG or PNG between 1400 and 3000 px"
            in caplog.text
        )

    def test_checks_png_dimensions_and_jpeg_sof(self, roots, caplog):
        png = roots / "cover.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 1400, 1400) + b"\x00" * 4)
        jpeg = roots / "cover.jpg"
        jpeg.write_bytes(
            b"\xff\xd8\xff\xc0\x00\x11\x08" + struct.pack(">HH", 1500, 1500) + b"\x03" + b"\x01\x11\x00" * 3
        )

        assert AppleReadiness._valid_local_image(png)
        assert AppleReadiness._valid_local_image(jpeg)

        AppleReadiness.warn("show", _channel(image="cover.jpg", categories="Arts"), [])

        assert not [record for record in caplog.records if record.levelname == "WARNING"]

    @pytest.mark.parametrize("data", [b"", b"not an image", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff\xc0\x00"])
    def test_rejects_unreadable_or_truncated_local_image(self, roots, data):
        path = roots / "bad.png"
        path.write_bytes(data)

        assert not AppleReadiness._valid_local_image(path)

    def test_accepts_category_values_rendered_by_rss(self):
        for categories in ("Arts", ["Arts"], [["Arts", "Books"]], {"name": "Arts"}, [{"name": "Arts"}]):
            assert AppleReadiness._has_category(categories)
        for categories in (None, " ", [], [[" ", "Books"]], [{"sub": "Books"}], [5]):
            assert not AppleReadiness._has_category(categories)
