#!/usr/bin/env python3
"""Tests for PodcastProcessor class."""

import os
import fcntl
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import pytest
import yaml

from podcastify.cli import PodcastProcessor


class TestGeneratorRunLock:
    def test_held_lock_blocks_run_until_released(self, tmp_path, monkeypatch, caplog):
        cache_root = tmp_path / "cache"
        public_root = tmp_path / "public"
        monkeypatch.setattr("podcastify.config.Config.CACHE_ROOT", cache_root)
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path / "podcasts")
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", public_root)
        cache_root.mkdir()
        lock_path = cache_root / ".podcastify.lock"
        with lock_path.open("w") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            finished = threading.Event()
            results = []

            def run():
                results.append(PodcastProcessor().process_all_podcasts())
                finished.set()

            worker = threading.Thread(target=run)
            worker.start()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and not any(
                record.message == "Waiting for another generator run to finish" for record in caplog.records
            ):
                time.sleep(0.01)
            assert any(record.message == "Waiting for another generator run to finish" for record in caplog.records)
            assert not finished.wait(0.05)
            assert not public_root.exists()
            fcntl.flock(held.fileno(), fcntl.LOCK_UN)
            worker.join(timeout=2)

        assert not worker.is_alive()
        assert results == [0]

    def test_lock_open_failure_warns_and_run_completes(self, tmp_path, monkeypatch, mocker, caplog):
        monkeypatch.setattr("podcastify.config.Config.CACHE_ROOT", tmp_path / "cache")
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path / "podcasts")
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path / "public")
        (tmp_path / "podcasts").mkdir()
        mocker.patch("podcastify.cli.os.open", side_effect=OSError("read-only mount"))

        assert PodcastProcessor().process_all_podcasts() == 0

        warnings = [record.message for record in caplog.records if record.levelname == "WARNING"]
        assert warnings == [
            f"Could not acquire generator run lock at {tmp_path / 'cache' / '.podcastify.lock'}: "
            "read-only mount; continuing without lock"
        ]


class TestProcessPodcast:
    def test_success(self, tmp_path, monkeypatch):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", True)
        # config
        cfg = tmp_path / "myshow-podcast.yaml"
        cfg.write_text(
            yaml.safe_dump(
                {
                    "title": "My Show",
                    "author-name": "Author",
                    "description": "Desc",
                    "episodes": [{"file": "ep01.mp3", "title": "Episode 1"}],
                }
            ),
            encoding="utf-8",
        )
        # media
        pub = tmp_path / "myshow"
        pub.mkdir()
        (pub / "ep01.mp3").write_bytes(b"\x00" * 64)
        proc = PodcastProcessor()
        ok = proc.process_podcast("myshow", cfg)
        assert ok is True
        assert (tmp_path / "myshow.xml").exists()

    def test_empty_config(self, tmp_path, caplog):
        cfg = tmp_path / "empty-podcast.yaml"
        cfg.write_text("", encoding="utf-8")
        proc = PodcastProcessor()
        ok = proc.process_podcast("empty", cfg)
        assert ok is False
        errors = [r.message for r in caplog.records if r.levelname == "ERROR"]
        assert "Empty or invalid config for empty" in errors

    def test_unexpected_error_logs_traceback(self, tmp_path, monkeypatch, caplog, mocker):
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        cfg = tmp_path / "myshow-podcast.yaml"
        cfg.write_text(
            yaml.safe_dump({"title": "T", "description": "D", "episodes": [{"file": "ep01.mp3"}]}),
            encoding="utf-8",
        )
        pub = tmp_path / "myshow"
        pub.mkdir()
        (pub / "ep01.mp3").write_bytes(b"\x00" * 64)
        mocker.patch("podcastify.cli.RSSGenerator.generate_feed_xml", side_effect=TypeError("boom"))
        ok = PodcastProcessor().process_podcast("myshow", cfg)
        assert ok is False
        record = next(r for r in caplog.records if "Failed to process myshow" in r.message)
        assert record.levelname == "ERROR"
        assert record.exc_info[0] is TypeError
        assert not (tmp_path / "myshow.xml").exists()

    def test_validation_failure(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        cfg = tmp_path / "bad-podcast.yaml"
        cfg.write_text(
            yaml.safe_dump({"title": "Missing Description"}),
            encoding="utf-8",
        )
        pub = tmp_path / "bad"
        pub.mkdir()
        (pub / "ep01.mp3").write_bytes(b"\x00" * 64)
        proc = PodcastProcessor()
        ok = proc.process_podcast("bad", cfg)
        assert ok is False
        errors = [r.message for r in caplog.records if r.levelname == "ERROR"]
        assert len(errors) == 1
        assert errors[0].startswith("Config validation failed for bad:")

    def test_bad_base_url_scheme(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setenv("PUBLIC_BASE_URL", "ftp://example.com")
        cfg = tmp_path / "myshow-podcast.yaml"
        cfg.write_text(
            yaml.safe_dump(
                {
                    "title": "My Show",
                    "author-name": "Author",
                    "description": "Desc",
                    "episodes": [{"file": "ep01.mp3"}],
                }
            ),
            encoding="utf-8",
        )
        pub = tmp_path / "myshow"
        pub.mkdir()
        (pub / "ep01.mp3").write_bytes(b"\x00" * 64)
        proc = PodcastProcessor()
        ok = proc.process_podcast("myshow", cfg)
        assert ok is False
        assert not (tmp_path / "myshow.xml").exists()
        assert any(
            record.levelname == "ERROR"
            and "PUBLIC_BASE_URL" in record.message
            and "ftp://example.com" in record.message
            for record in caplog.records
        )

    def test_missing_public_dir(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        cfg = tmp_path / "myshow-podcast.yaml"
        cfg.write_text(
            yaml.safe_dump({"title": "My Show", "author-name": "Author", "description": "Desc"}),
            encoding="utf-8",
        )
        proc = PodcastProcessor()
        ok = proc.process_podcast("myshow", cfg)
        assert ok is False
        assert any(record.levelname == "WARNING" for record in caplog.records)

    def test_no_episodes(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        cfg = tmp_path / "myshow-podcast.yaml"
        cfg.write_text(
            yaml.safe_dump(
                {
                    "title": "My Show",
                    "author-name": "Author",
                    "description": "Desc",
                    "episodes": [],
                }
            ),
            encoding="utf-8",
        )
        pub = tmp_path / "myshow"
        pub.mkdir()
        proc = PodcastProcessor()
        ok = proc.process_podcast("myshow", cfg)
        assert ok is False
        assert any(record.levelname == "WARNING" for record in caplog.records)

    def test_name_mismatch(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", True)
        cfg = tmp_path / "myshow-podcast.yaml"
        cfg.write_text(
            yaml.safe_dump(
                {
                    "name": "different",
                    "title": "My Show",
                    "author-name": "Author",
                    "description": "Desc",
                    "episodes": [{"file": "ep01.mp3"}],
                }
            ),
            encoding="utf-8",
        )
        pub = tmp_path / "myshow"
        pub.mkdir()
        (pub / "ep01.mp3").write_bytes(b"\x00" * 64)
        proc = PodcastProcessor()
        ok = proc.process_podcast("myshow", cfg)
        assert ok is True
        assert any(record.levelname == "WARNING" for record in caplog.records)

    def test_publish_xml_false(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", False)
        cfg = tmp_path / "myshow-podcast.yaml"
        cfg.write_text(
            yaml.safe_dump(
                {
                    "title": "My Show",
                    "author-name": "Author",
                    "description": "Desc",
                    "episodes": [{"file": "ep01.mp3"}],
                }
            ),
            encoding="utf-8",
        )
        pub = tmp_path / "myshow"
        pub.mkdir()
        (pub / "ep01.mp3").write_bytes(b"\x00" * 64)
        proc = PodcastProcessor()
        ok = proc.process_podcast("myshow", cfg)
        assert ok is True
        assert not (tmp_path / "myshow.xml").exists()
        assert any("Validated" in record.message for record in caplog.records)


class TestRetiredPodcast:
    def _config(self, tmp_path, retired=True):
        cfg = tmp_path / "myshow-podcast.yaml"
        cfg.write_text(
            yaml.safe_dump({"title": "My Show", "description": "Desc", "retired": retired}),
            encoding="utf-8",
        )
        return cfg

    def test_retirement_removes_generated_feed_and_writes_public_marker(self, tmp_path, monkeypatch, caplog, mocker):
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", True)
        cfg = self._config(tmp_path)
        feed = tmp_path / "myshow.xml"
        feed.write_text("<generator>podcastify</generator>", encoding="utf-8")
        proc = PodcastProcessor()
        discover = mocker.spy(proc.episode_manager, "discover_episodes")

        assert proc.process_podcast("myshow", cfg) is True

        marker = tmp_path / ".retired" / "myshow"
        assert not feed.exists()
        assert marker.is_file() and marker.read_bytes() == b""
        assert marker.stat().st_mode & 0o777 == 0o644
        assert (marker.parent.stat().st_mode & 0o777) == 0o755
        discover.assert_not_called()
        assert "Retired myshow: http://localhost:8080/myshow.xml answers 410 Gone" in [
            r.message for r in caplog.records
        ]

    def test_retirement_keeps_unmarked_feed(self, tmp_path, monkeypatch):
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        feed = tmp_path / "myshow.xml"
        feed.write_text("operator feed", encoding="utf-8")
        assert PodcastProcessor().process_podcast("myshow", self._config(tmp_path)) is True
        assert feed.read_text(encoding="utf-8") == "operator feed"
        assert (tmp_path / ".retired" / "myshow").exists()

    @pytest.mark.parametrize("disabled", ["dry_run", "publish_xml"])
    def test_retirement_does_not_change_files_when_writes_disabled(self, tmp_path, monkeypatch, caplog, disabled):
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", disabled != "publish_xml")
        feed = tmp_path / "myshow.xml"
        feed.write_text("<generator>podcastify</generator>", encoding="utf-8")
        proc = PodcastProcessor(dry_run=disabled == "dry_run")

        assert proc.process_podcast("myshow", self._config(tmp_path)) is True

        assert feed.exists()
        assert not (tmp_path / ".retired").exists()
        assert any("Would retire myshow" in r.message for r in caplog.records)

    @pytest.mark.parametrize("retired", [False, None])
    def test_active_config_removes_retirement_marker_before_processing(self, tmp_path, monkeypatch, caplog, retired):
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", True)
        marker = tmp_path / ".retired" / "myshow"
        marker.parent.mkdir()
        marker.touch()
        pub_dir = tmp_path / "myshow"
        pub_dir.mkdir()
        (pub_dir / "ep.mp3").write_bytes(b"audio")
        cfg = self._config(tmp_path, retired=retired)

        assert PodcastProcessor().process_podcast("myshow", cfg) is True

        assert not marker.exists()
        assert (tmp_path / "myshow.xml").exists()
        assert any("Feed back for myshow" in r.message for r in caplog.records)

    def test_disabled_active_config_keeps_marker_and_logs_restore(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", False)
        marker = tmp_path / ".retired" / "myshow"
        marker.parent.mkdir()
        marker.touch()

        assert PodcastProcessor().process_podcast("myshow", self._config(tmp_path, retired=False)) is False

        assert marker.exists()
        assert any("Would restore myshow" in r.message for r in caplog.records)


@pytest.mark.usefixtures("fixed_duration")
class TestMissingEpisodeFiles:
    def _write_config(self, tmp_path, episodes):
        cfg = tmp_path / "myshow-podcast.yaml"
        data = {"title": "My Show", "author-name": "Author", "description": "Desc"}
        if episodes is not None:
            data["episodes"] = episodes
        cfg.write_text(yaml.safe_dump(data), encoding="utf-8")
        return cfg

    def test_skips_missing_episode_file(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", True)
        cfg = self._write_config(tmp_path, [{"file": "ep01.mp3"}, {"file": "ep02.mp3"}])
        pub = tmp_path / "myshow"
        pub.mkdir()
        (pub / "ep01.mp3").write_bytes(b"\x00" * 64)
        ok = PodcastProcessor().process_podcast("myshow", cfg)
        assert ok is True
        xml = (tmp_path / "myshow.xml").read_text(encoding="utf-8")
        assert xml.count("<item>") == 1
        assert "ep01.mp3" in xml
        assert "ep02.mp3" not in xml
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert "myshow" in warnings[0].message
        assert "ep02.mp3" in warnings[0].message
        assert any("Published myshow: 1 episodes" in r.message and "1 skipped" in r.message for r in caplog.records)

    def test_all_episode_files_missing(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", True)
        cfg = self._write_config(tmp_path, [{"file": "ep01.mp3"}, {"file": "ep02.mp3"}])
        (tmp_path / "myshow").mkdir()
        ok = PodcastProcessor().process_podcast("myshow", cfg)
        assert ok is False
        assert not (tmp_path / "myshow.xml").exists()
        assert any("No episodes found for myshow" in r.message for r in caplog.records)

    def test_all_unservable_episodes_keep_existing_feed(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", True)
        cfg = self._write_config(
            tmp_path,
            [{"file": "folder.mp3"}, {"file": ".hidden.mp3"}, {"file": "gone.mp3"}],
        )
        pub = tmp_path / "myshow"
        pub.mkdir()
        (pub / "folder.mp3").mkdir()
        (pub / ".hidden.mp3").write_bytes(b"audio")
        feed = tmp_path / "myshow.xml"
        feed.write_text("previous feed", encoding="utf-8")

        assert PodcastProcessor().process_podcast("myshow", cfg) is False

        assert feed.read_text(encoding="utf-8") == "previous feed"
        reasons = [record.message for record in caplog.records if record.levelname == "WARNING"]
        assert "Skipping episode for myshow: not a regular file: folder.mp3" in reasons
        assert "Skipping episode for myshow: hidden file, nginx does not serve it: .hidden.mp3" in reasons
        assert "Skipping episode for myshow: file not found: gone.mp3" in reasons

    def test_auto_discovered_episodes_unaffected(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", True)
        cfg = self._write_config(tmp_path, None)
        pub = tmp_path / "myshow"
        pub.mkdir()
        (pub / "ep01.mp3").write_bytes(b"\x00" * 64)
        (pub / "ep02.mp3").write_bytes(b"\x00" * 64)
        ok = PodcastProcessor().process_podcast("myshow", cfg)
        assert ok is True
        xml = (tmp_path / "myshow.xml").read_text(encoding="utf-8")
        assert xml.count("<item>") == 2
        assert not any(r.levelname == "WARNING" for r in caplog.records)
        assert not any("skipped" in r.message for r in caplog.records)


class TestProcessAllPodcasts:
    def test_empty(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        proc = PodcastProcessor()
        failed = proc.process_all_podcasts()
        assert failed == 0
        assert any(record.levelname == "INFO" for record in caplog.records)

    def test_multiple(self, tmp_path, monkeypatch):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", True)
        # first podcast
        cfg1 = tmp_path / "one-podcast.yaml"
        cfg1.write_text(
            yaml.safe_dump(
                {
                    "title": "One",
                    "author-name": "A",
                    "description": "D",
                    "episodes": [{"file": "ep.mp3"}],
                }
            ),
            encoding="utf-8",
        )
        pub1 = tmp_path / "one"
        pub1.mkdir()
        (pub1 / "ep.mp3").write_bytes(b"\x00" * 64)
        # second podcast
        cfg2 = tmp_path / "two-podcast.yaml"
        cfg2.write_text(
            yaml.safe_dump(
                {
                    "title": "Two",
                    "author-name": "B",
                    "description": "D",
                    "episodes": [{"file": "ep.mp3"}],
                }
            ),
            encoding="utf-8",
        )
        pub2 = tmp_path / "two"
        pub2.mkdir()
        (pub2 / "ep.mp3").write_bytes(b"\x00" * 64)
        proc = PodcastProcessor()
        failed = proc.process_all_podcasts()
        assert failed == 0
        assert (tmp_path / "one.xml").exists()
        assert (tmp_path / "two.xml").exists()

    def test_partial_failure(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", True)
        # good podcast
        cfg1 = tmp_path / "good-podcast.yaml"
        cfg1.write_text(
            yaml.safe_dump(
                {
                    "title": "Good",
                    "author-name": "A",
                    "description": "D",
                    "episodes": [{"file": "ep.mp3"}],
                }
            ),
            encoding="utf-8",
        )
        pub1 = tmp_path / "good"
        pub1.mkdir()
        (pub1 / "ep.mp3").write_bytes(b"\x00" * 64)
        # bad podcast (missing public dir)
        cfg2 = tmp_path / "bad-podcast.yaml"
        cfg2.write_text(
            yaml.safe_dump({"title": "Bad", "author-name": "B", "description": "D"}),
            encoding="utf-8",
        )
        proc = PodcastProcessor()
        failed = proc.process_all_podcasts()
        assert failed == 1
        assert any("1/2 successful" in record.message for record in caplog.records)

    def test_warns_once_for_generated_orphan_only(self, tmp_path, monkeypatch, caplog):
        podcasts = tmp_path / "podcasts"
        public = tmp_path / "public"
        podcasts.mkdir()
        public.mkdir()
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", podcasts)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", public)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", True)
        cfg = podcasts / "live-podcast.yaml"
        cfg.write_text(yaml.safe_dump({"title": "Live", "description": "D"}), encoding="utf-8")
        (public / "old.xml").write_text("<generator>podcastify</generator>", encoding="utf-8")
        (public / "foreign.xml").write_text("<generator>someone else</generator>", encoding="utf-8")

        PodcastProcessor().process_all_podcasts()

        warnings = [r.message for r in caplog.records if r.levelname == "WARNING"]
        assert warnings.count(f"Feed old.xml has no config in {podcasts}; it is still served unchanged") == 1
        assert not any("foreign.xml" in warning for warning in warnings)

    def test_skips_orphan_check_when_no_configs_discovered(self, tmp_path, monkeypatch, caplog):
        podcasts = tmp_path / "podcasts"
        public = tmp_path / "public"
        podcasts.mkdir()
        public.mkdir()
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", podcasts)
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", public)
        (public / "old.xml").write_text("<generator>podcastify</generator>", encoding="utf-8")

        assert PodcastProcessor().process_all_podcasts() == 0

        assert not any("old.xml" in r.message for r in caplog.records)


def _setup_show(tmp_path, monkeypatch):
    monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path)
    monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
    monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", True)
    cfg = tmp_path / "myshow-podcast.yaml"
    cfg.write_text(
        yaml.safe_dump({"title": "T", "description": "D", "episodes": [{"file": "ep.mp3"}]}),
        encoding="utf-8",
    )
    pub = tmp_path / "myshow"
    pub.mkdir()
    (pub / "ep.mp3").write_bytes(b"\x00" * 64)
    return cfg


class TestAtomicWrite:
    def test_temp_file_is_hidden_and_synced_before_replace(self, tmp_path, monkeypatch, mocker):
        cfg = _setup_show(tmp_path, monkeypatch)
        events = []
        real_replace = os.replace
        real_fsync = os.fsync

        def fake_fsync(fd):
            events.append(("fsync", None))
            real_fsync(fd)

        def fake_replace(src, dst):
            if str(dst).endswith(".xml"):
                events.append(("replace", os.path.basename(src)))
            real_replace(src, dst)

        mocker.patch("podcastify.cli.os.fsync", side_effect=fake_fsync)
        mocker.patch("podcastify.cli.os.replace", side_effect=fake_replace)
        assert PodcastProcessor().process_podcast("myshow", cfg) is True
        assert [e[0] for e in events] == ["fsync", "replace"]
        temp_name = events[1][1]
        assert temp_name.startswith(".myshow.")
        assert temp_name.endswith(".xml.tmp")
        assert (tmp_path / "myshow.xml").exists()
        assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]

    def test_temp_file_removed_when_replace_fails(self, tmp_path, monkeypatch, mocker):
        cfg = _setup_show(tmp_path, monkeypatch)
        mocker.patch("podcastify.cli.os.replace", side_effect=OSError("disk gone"))
        assert PodcastProcessor().process_podcast("myshow", cfg) is False
        assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
        assert not (tmp_path / "myshow.xml").exists()


class TestUnchangedFeed:
    def _clock(self, mocker, *moments):
        class SteppingDatetime(datetime):
            ticks = iter(moments)

            @classmethod
            def now(cls, tz=None):
                return next(cls.ticks)

        mocker.patch("podcastify.rss.datetime", SteppingDatetime)

    def test_unchanged_content_keeps_the_existing_feed(self, tmp_path, monkeypatch, mocker, caplog):
        cfg = _setup_show(tmp_path, monkeypatch)
        self._clock(mocker, datetime(2030, 1, 1, tzinfo=timezone.utc), datetime(2030, 1, 2, tzinfo=timezone.utc))
        assert PodcastProcessor().process_podcast("myshow", cfg) is True
        feed = tmp_path / "myshow.xml"
        first = feed.read_text(encoding="utf-8")
        inode = feed.stat().st_ino
        assert PodcastProcessor().process_podcast("myshow", cfg) is True
        assert feed.read_text(encoding="utf-8") == first
        assert feed.stat().st_ino == inode
        assert "01 Jan 2030" in first
        assert any("Unchanged myshow" in r.message for r in caplog.records)
        assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]

    def test_changed_content_rewrites_the_feed(self, tmp_path, monkeypatch, mocker):
        cfg = _setup_show(tmp_path, monkeypatch)
        self._clock(mocker, datetime(2030, 1, 1, tzinfo=timezone.utc), datetime(2030, 1, 2, tzinfo=timezone.utc))
        assert PodcastProcessor().process_podcast("myshow", cfg) is True
        (tmp_path / "myshow" / "ep2.mp3").write_bytes(b"\x00" * 64)
        cfg.write_text(
            yaml.safe_dump({"title": "T", "description": "D", "episodes": [{"file": "ep.mp3"}, {"file": "ep2.mp3"}]}),
            encoding="utf-8",
        )
        assert PodcastProcessor().process_podcast("myshow", cfg) is True
        xml = (tmp_path / "myshow.xml").read_text(encoding="utf-8")
        assert "ep2.mp3" in xml
        assert "02 Jan 2030" in xml

    def test_undecodable_existing_feed_is_replaced(self, tmp_path, monkeypatch):
        cfg = _setup_show(tmp_path, monkeypatch)
        feed = tmp_path / "myshow.xml"
        feed.write_bytes(b"\xff\xfe broken")
        assert PodcastProcessor().process_podcast("myshow", cfg) is True
        assert "<rss" in feed.read_text(encoding="utf-8")


class TestStaleTempFiles:
    def _age(self, path, seconds):
        old = time.time() - seconds
        os.utime(path, (old, old))

    def test_old_temp_files_are_removed_at_start(self, tmp_path, monkeypatch):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path / "none")
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        stale = tmp_path / ".myshow.abc123.xml.tmp"
        fresh = tmp_path / ".other.def456.xml.tmp"
        user_hidden = tmp_path / ".notes.xml"
        feed = tmp_path / "myshow.xml"
        for p in (stale, fresh, user_hidden, feed):
            p.write_text("x", encoding="utf-8")
        self._age(stale, 3600)
        self._age(user_hidden, 3600)
        self._age(feed, 3600)
        PodcastProcessor().process_all_podcasts()
        assert not stale.exists()
        assert fresh.exists()
        assert user_hidden.exists()
        assert feed.exists()

    def test_dry_run_keeps_old_temp_files(self, tmp_path, monkeypatch):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path / "none")
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        stale = tmp_path / ".myshow.abc123.xml.tmp"
        stale.write_text("x", encoding="utf-8")
        self._age(stale, 3600)
        PodcastProcessor(dry_run=True).process_all_podcasts()
        assert stale.exists()

    def test_publishing_disabled_keeps_old_temp_files(self, tmp_path, monkeypatch):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path / "none")
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        monkeypatch.setattr("podcastify.config.Config.PUBLISH_XML", False)
        stale = tmp_path / ".myshow.abc123.xml.tmp"
        stale.write_text("x", encoding="utf-8")
        self._age(stale, 3600)
        PodcastProcessor().process_all_podcasts()
        assert stale.exists()

    def test_missing_public_root_is_fine(self, tmp_path, monkeypatch):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path / "none")
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path / "missing")
        assert PodcastProcessor().process_all_podcasts() == 0

    def test_unremovable_temp_file_only_warns(self, tmp_path, monkeypatch, mocker, caplog):
        monkeypatch.setattr("podcastify.config.Config.PODCASTS_ROOT", tmp_path / "none")
        monkeypatch.setattr("podcastify.config.Config.PUBLIC_ROOT", tmp_path)
        stale = tmp_path / ".myshow.abc123.xml.tmp"
        stale.write_text("x", encoding="utf-8")
        self._age(stale, 3600)
        mocker.patch("pathlib.Path.unlink", side_effect=OSError("denied"))
        assert PodcastProcessor().process_all_podcasts() == 0
        warnings = [r.message for r in caplog.records if r.levelname == "WARNING" and "stale temp" in r.message]
        assert warnings == [f"Could not remove stale temp file {stale.name}: denied"]


class TestEdgeCases:
    def test_no_model_fails_the_podcast(self, tmp_path, mocker, caplog):
        cfg = tmp_path / "myshow-podcast.yaml"
        cfg.write_text(yaml.safe_dump({"title": "T", "description": "D"}), encoding="utf-8")
        mocker.patch("podcastify.cli.validate_podcast_config", return_value=(None, None))
        assert PodcastProcessor().process_podcast("myshow", cfg) is False
        errors = [r.message for r in caplog.records if r.levelname == "ERROR"]
        assert errors == ["Config validation failed for myshow: missing podcast configuration"]

    @pytest.mark.usefixtures("fixed_duration")
    def test_empty_channel_publishes_with_fallbacks(self, tmp_path, monkeypatch, caplog):
        cfg = _setup_show(tmp_path, monkeypatch)
        cfg.write_text(
            yaml.safe_dump({"title": "", "description": "", "episodes": [{"file": "ep.mp3"}]}), encoding="utf-8"
        )
        assert PodcastProcessor().process_podcast("myshow", cfg) is True
        channel = ET.fromstring((tmp_path / "myshow.xml").read_bytes()).find("channel")
        assert channel.findtext("title") == "myshow"
        assert channel.find("description") is None
        assert [r.levelname for r in caplog.records if r.levelname in ("WARNING", "ERROR")] == []
        assert [r.message for r in caplog.records if r.levelname == "INFO"] == [
            f"Published myshow: 1 episodes -> {tmp_path / 'myshow.xml'}"
        ]

    @pytest.mark.parametrize("content", ["- a\n- b\n", "just a string\n", "42\n"])
    def test_non_mapping_config_fails_validation(self, tmp_path, caplog, content):
        cfg = tmp_path / "odd-podcast.yaml"
        cfg.write_text(content, encoding="utf-8")
        assert PodcastProcessor().process_podcast("odd", cfg) is False
        errors = [r.message for r in caplog.records if r.levelname == "ERROR"]
        assert len(errors) == 1
        assert errors[0].startswith("Config validation failed for odd:")

    def test_bad_base_url_logs_the_value(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setenv("PUBLIC_BASE_URL", "ftp://example.com")
        cfg = tmp_path / "myshow-podcast.yaml"
        cfg.write_text(yaml.safe_dump({"title": "T", "description": "D"}), encoding="utf-8")
        assert PodcastProcessor().process_podcast("myshow", cfg) is False
        errors = [r.message for r in caplog.records if r.levelname == "ERROR"]
        assert errors == ["Invalid PUBLIC_BASE_URL 'ftp://example.com' for myshow: must start with http:// or https://"]
