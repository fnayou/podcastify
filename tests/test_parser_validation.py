#!/usr/bin/env python3
"""Tests for Pydantic config validation."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from podcastify.parser import EpisodeModel, PodcastChannelModel, validate_podcast_config

UTC = timezone.utc


def _pub_date(raw):
    model, err = validate_podcast_config(
        {"title": "T", "description": "D", "episodes": [{"file": "a.mp3", "pub_date": raw}]}
    )
    assert err is None
    return model.episodes[0].pub_date


def _validate_episodes(episodes):
    return validate_podcast_config({"title": "T", "description": "D", "episodes": episodes})


class TestEpisodeFile:
    @pytest.mark.parametrize("name", ["", ".", "..", "a/..", "../", "/"])
    def test_rejects_non_filenames(self, name):
        model, err = _validate_episodes([{"file": name}])
        assert model is None
        assert "file" in err

    @pytest.mark.parametrize("name", ["ep.mp3", "/some/path/ep.mp3", "Q&A #1.mp3"])
    def test_accepts_plain_filenames(self, name):
        model, err = _validate_episodes([{"file": name}])
        assert err is None
        assert model.episodes[0].file == name


class TestEpisodeType:
    @pytest.mark.parametrize("value", ["special", "FULL", ""])
    def test_rejects_unknown_episode_type(self, value):
        model, err = _validate_episodes([{"file": "a.mp3", "episode_type": value}])
        assert model is None
        assert "episode_type must be one of: full, trailer, bonus" in err


class TestDuplicateEpisodes:
    def test_duplicate_file_names_both_entries(self):
        model, err = _validate_episodes([{"file": "a.mp3"}, {"file": "b.mp3"}, {"file": "a.mp3"}])
        assert model is None
        assert "duplicate episode file 'a.mp3'" in err
        assert "episodes 1 and 3" in err

    def test_duplicate_file_with_different_directories(self):
        model, err = _validate_episodes([{"file": "x/a.mp3"}, {"file": "y/a.mp3"}])
        assert model is None
        assert "duplicate episode file 'a.mp3'" in err

    def test_distinct_entries_pass(self):
        model, err = _validate_episodes(
            [{"file": "a.mp3", "guid": "g1"}, {"file": "b.mp3", "guid": "g2"}, {"file": "c.mp3"}]
        )
        assert err is None
        assert len(model.episodes) == 3

    def test_no_episodes_passes(self):
        model, err = validate_podcast_config({"title": "T", "description": "D"})
        assert err is None


class TestFieldDescriptions:
    @pytest.mark.parametrize("model", [PodcastChannelModel, EpisodeModel], ids=["channel", "episode"])
    def test_every_field_has_a_description(self, model):
        missing = [name for name, field in model.model_fields.items() if not (field.description or "").strip()]
        assert missing == []

    @pytest.mark.parametrize("model", [PodcastChannelModel, EpisodeModel], ids=["channel", "episode"])
    def test_descriptions_are_one_line_without_a_trailing_period(self, model):
        for name, field in model.model_fields.items():
            assert "\n" not in field.description, name
            assert not field.description.endswith("."), name


class TestListed:
    def test_defaults_to_true(self):
        model, err = validate_podcast_config({"title": "T", "description": "D"})
        assert err is None
        assert model.listed is True

    @pytest.mark.parametrize("value, expected", [(False, False), (True, True), ("no", False)])
    def test_reads_the_listed_key(self, value, expected):
        model, err = validate_podcast_config({"title": "T", "description": "D", "listed": value})
        assert err is None
        assert model.listed is expected

    def test_is_a_known_key(self, caplog):
        validate_podcast_config({"title": "T", "description": "D", "listed": False})
        assert not [r for r in caplog.records if r.levelname == "WARNING"]

    def test_has_a_field_description(self):
        assert PodcastChannelModel.model_fields["listed"].description
        assert PodcastChannelModel.model_fields["retired"].default is None
        assert PodcastChannelModel.model_fields["retired"].description

    def test_retired_accepts_an_empty_value(self):
        assert PodcastChannelModel.model_validate({"title": "T", "description": "D", "retired": None}).retired is None


class TestUnknownKeys:
    def _warnings(self, caplog):
        return [r.message for r in caplog.records if r.levelname == "WARNING"]

    def test_channel_typo_is_warned_and_ignored(self, caplog):
        model, err = validate_podcast_config({"title": "T", "description": "D", "author_nmae": "A"})
        assert err is None
        assert model.author_name is None
        assert self._warnings(caplog) == ["Unknown config key 'author_nmae' ignored; check its spelling"]

    def test_episode_typo_names_the_episode(self, caplog):
        model, err = _validate_episodes([{"file": "a.mp3"}, {"file": "b.mp3", "pubdate": "2025-01-01"}])
        assert err is None
        assert model.episodes[1].pub_date is None
        assert self._warnings(caplog) == ["Unknown config key 'episodes[2].pubdate' ignored; check its spelling"]

    def test_nested_sibling_key_is_warned(self, caplog, sample_nested_config):
        model, err = validate_podcast_config({**sample_nested_config, "titel": "X"})
        assert err is None
        assert self._warnings(caplog) == ["Unknown config key 'titel' ignored; check its spelling"]

    def test_template_keys_are_known(self, caplog):
        template = Path(__file__).parent.parent / "templates" / "podcast-config-template.yaml"
        model, err = validate_podcast_config(yaml.safe_load(template.read_text(encoding="utf-8")))
        assert err is None
        assert self._warnings(caplog) == []


class TestPubDate:
    @pytest.mark.parametrize(
        "raw, expected",
        [
            ("2025-01-01T08:00:00Z", datetime(2025, 1, 1, 8, tzinfo=UTC)),
            ("2025-01-01T08:00:00+02:00", datetime(2025, 1, 1, 8, tzinfo=timezone(timedelta(hours=2)))),
            ("2025-01-01T08:00:00", datetime(2025, 1, 1, 8, tzinfo=UTC)),
            ("2025-01-01", datetime(2025, 1, 1, tzinfo=UTC)),
            (datetime(2025, 1, 1, 8), datetime(2025, 1, 1, 8, tzinfo=UTC)),
            (datetime(2025, 1, 1, 8, tzinfo=UTC), datetime(2025, 1, 1, 8, tzinfo=UTC)),
            (datetime(2025, 1, 1).date(), datetime(2025, 1, 1, tzinfo=UTC)),
        ],
    )
    def test_accepted_forms(self, raw, expected):
        value = _pub_date(raw)
        assert value == expected
        assert value.tzinfo is not None

    def test_unquoted_yaml_values(self):
        cfg = yaml.safe_load(
            "title: T\ndescription: D\nepisodes:\n"
            "  - {file: a.mp3, pub_date: 2025-01-01}\n"
            "  - {file: b.mp3, pub_date: 2025-01-01T08:00:00Z}\n"
            "  - {file: c.mp3, pub_date: 2025-01-01T08:00:00}\n"
        )
        model, err = validate_podcast_config(cfg)
        assert err is None
        assert [e.pub_date for e in model.episodes] == [
            datetime(2025, 1, 1, tzinfo=UTC),
            datetime(2025, 1, 1, 8, tzinfo=UTC),
            datetime(2025, 1, 1, 8, tzinfo=UTC),
        ]

    def test_naive_value_ignores_host_timezone(self, monkeypatch):
        import time

        monkeypatch.setenv("TZ", "Asia/Tokyo")
        time.tzset()
        try:
            assert _pub_date("2025-01-01T08:00:00") == datetime(2025, 1, 1, 8, tzinfo=UTC)
        finally:
            monkeypatch.undo()
            time.tzset()

    @pytest.mark.parametrize("raw", [None, "", "not a date", 5])
    def test_missing_or_invalid_becomes_none(self, raw):
        assert _pub_date(raw) is None

    def test_invalid_value_is_logged(self, caplog):
        _pub_date("not a date")
        warnings = [r.message for r in caplog.records if r.levelname == "WARNING"]
        assert warnings == ["Invalid pub_date 'not a date'; using file modification time"]


class TestValidatePodcastConfig:
    def test_valid_flat_config(self, sample_flat_config):
        model, err = validate_podcast_config(sample_flat_config)
        assert err is None
        assert model is not None
        assert model.title == "My Show"

    def test_valid_nested_config(self, sample_nested_config):
        model, err = validate_podcast_config(sample_nested_config)
        assert err is None
        assert model.title == "Nested Show"
        assert model.author_name == "Nested Author"

    def test_channel_defaults(self):
        model, err = validate_podcast_config({"title": "T", "description": "D"})
        assert err is None
        assert model.language == "en"
        assert model.explicit is False

    def test_missing_description(self):
        _, err = validate_podcast_config({"title": "Only Title"})
        assert err is not None

    def test_invalid_type_value(self):
        cfg = {
            "title": "Show",
            "description": "Desc",
            "type": "invalid",
        }
        _, err = validate_podcast_config(cfg)
        assert err is not None

    @pytest.mark.parametrize("raw", [None, ""])
    def test_empty_language_defaults_to_en(self, raw):
        model, err = validate_podcast_config({"title": "T", "description": "D", "language": raw})
        assert err is None
        assert model.language == "en"

    def test_legacy_author_field(self, sample_legacy_config):
        cfg = {**sample_legacy_config, "description": "Legacy desc"}
        model, err = validate_podcast_config(cfg)
        assert err is None
        assert model is not None
        assert model.author_name == "Legacy Author"
