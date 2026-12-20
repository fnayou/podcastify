import subprocess
import sys
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError

import pytest

from tools import base_image_check


class TestPinnedTag:
    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            ("FROM python:3.15-alpine3.25", ("3.15-alpine3.25", (3, 15), (3, 25))),
            (
                "FROM python:3.15-alpine3.25@sha256:" + "a" * 64,
                ("3.15-alpine3.25", (3, 15), (3, 25)),
            ),
        ],
    )
    def test_parses_supported_tags(self, source, expected):
        assert base_image_check.pinned_tag(source) == expected

    @pytest.mark.parametrize("source", ["FROM python:3.15-alpine", "FROM python:latest", "FROM alpine:3.25"])
    def test_rejects_other_shapes(self, source):
        with pytest.raises(ValueError, match="first FROM"):
            base_image_check.pinned_tag(source)


class TestCheck:
    @pytest.fixture(autouse=True)
    def setup(self, tmp_path, monkeypatch):
        self.now = datetime(2026, 12, 20, tzinfo=timezone.utc)
        self.dockerfile = tmp_path / "Dockerfile"
        self.dockerfile.write_text("FROM python:3.15-alpine3.25\n", encoding="utf-8")
        monkeypatch.setattr(
            base_image_check,
            "request_json",
            lambda url: (
                {"last_updated": (self.now - timedelta(days=10)).isoformat().replace("+00:00", "Z")}
                if "/tags/3.15-alpine3.25" in url
                else {"results": [], "next": None}
            ),
        )

    def test_fresh_age_at_threshold_is_ok(self, monkeypatch):
        monkeypatch.setattr(
            base_image_check,
            "request_json",
            lambda url: (
                {"last_updated": (self.now - timedelta(days=30)).isoformat().replace("+00:00", "Z")}
                if "/tags/3.15-alpine3.25" in url
                else {"results": [], "next": None}
            ),
        )
        assert base_image_check.check(now=self.now, dockerfile=self.dockerfile) == [
            "OK: 3.15-alpine3.25 updated 2026-11-20T00:00:00Z (30.0 days ago), no newer Alpine suffix"
        ]

    def test_stale_age_over_threshold_is_reported(self, monkeypatch):
        monkeypatch.setattr(
            base_image_check,
            "request_json",
            lambda url: (
                {"last_updated": (self.now - timedelta(days=31)).isoformat().replace("+00:00", "Z")}
                if "/tags/3.15-alpine3.25" in url
                else {"results": [], "next": None}
            ),
        )
        result = base_image_check.check(now=self.now, dockerfile=self.dockerfile)
        assert result[0].startswith("STALE: 3.15-alpine3.25 last_updated ")
        assert "threshold 30 days" in result[0]

    def test_finds_newer_suffix_across_pages_and_filters_substring_results(self, monkeypatch):
        pages = [
            {"results": [{"name": "3.13.15-alpine3.24"}, {"name": "3.15-alpine3.100"}], "next": "page2"},
            {"results": [{"name": "3.15-alpine3.26"}], "next": None},
        ]
        monkeypatch.setattr(
            base_image_check,
            "request_json",
            lambda url: (
                {"last_updated": (self.now - timedelta(days=1)).isoformat().replace("+00:00", "Z")}
                if "/tags/3.15-alpine3.25" in url
                else pages.pop(0)
            ),
        )
        result = base_image_check.check(now=self.now, dockerfile=self.dockerfile)
        assert result == ["STALE: 3.15-alpine3.25 has newer Alpine suffix 3.15-alpine3.100"]


class TestMain:
    def test_http_error_exits_two(self, mocker, capsys):
        mocker.patch.object(base_image_check, "check", side_effect=HTTPError("url", 503, "offline", {}, None))
        assert base_image_check.main([]) == 2
        assert "Base image check failed" in capsys.readouterr().err

    def test_writes_summary_when_configured(self, mocker, monkeypatch, tmp_path, capsys):
        path = tmp_path / "summary.md"
        mocker.patch.object(
            base_image_check, "check", return_value=["OK: tag updated date (1 days ago), no newer Alpine suffix"]
        )
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(path))
        assert base_image_check.main([]) == 0
        assert path.read_text(encoding="utf-8") == "OK: tag updated date (1 days ago), no newer Alpine suffix\n"
        assert "OK: tag updated" in capsys.readouterr().out

    def test_main_reports_stale_exit(self, mocker, capsys):
        mocker.patch.object(base_image_check, "check", return_value=["STALE: tag is old"])
        assert base_image_check.main([]) == 1
        assert capsys.readouterr().out.strip() == "STALE: tag is old"

    def test_script_entry_point(self):
        result = subprocess.run(
            [sys.executable, base_image_check.__file__, "--help"], capture_output=True, text=True, check=False
        )
        assert result.returncode == 0
        assert "--max-age-days" in result.stdout
