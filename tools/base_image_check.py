"""Check whether the pinned Python Alpine image tag is stale."""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_DOCKERFILE = Path(__file__).resolve().parent.parent / "docker" / "podcastify" / "Dockerfile"
TAG_URL = "https://hub.docker.com/v2/repositories/library/python/tags/{}"
LIST_URL = "https://hub.docker.com/v2/repositories/library/python/tags/"
USER_AGENT = "podcastify-base-image-check"
TIMEOUT = 20


def request_json(url):
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=TIMEOUT) as response:
        return json.load(response)


def pinned_tag(text):
    first_from = next((line.strip() for line in text.splitlines() if line.strip().startswith("FROM ")), None)
    pattern = r"FROM\s+python:(\d+)\.(\d+)-alpine(\d+)\.(\d+)(?:@sha256:[0-9a-fA-F]+)?(?:\s|$)"
    match = re.fullmatch(pattern, first_from or "")
    if match is None:
        raise ValueError("first FROM must pin python:<major>.<minor>-alpine<major>.<minor>")
    major, minor, alpine_major, alpine_minor = map(int, match.groups())
    return (
        "{}.{}-alpine{}.{}".format(major, minor, alpine_major, alpine_minor),
        (major, minor),
        (
            alpine_major,
            alpine_minor,
        ),
    )


def newer_tags(python_version, alpine_version):
    prefix = "{}.{}-alpine".format(*python_version)
    url = LIST_URL + "?" + urlencode({"name": prefix, "page_size": 100})
    exact = re.compile(re.escape(prefix) + r"(\d+)\.(\d+)$")
    newer = []
    while url:
        data = request_json(url)
        for item in data.get("results", []):
            match = exact.fullmatch(item.get("name", ""))
            if match and tuple(map(int, match.groups())) > alpine_version:
                newer.append(item["name"])
        url = data.get("next")
    return sorted(newer, key=lambda tag: tuple(map(int, exact.fullmatch(tag).groups())))


def check(max_age_days=30, now=None, dockerfile=DEFAULT_DOCKERFILE):
    tag, python_version, alpine_version = pinned_tag(dockerfile.read_text(encoding="utf-8"))
    metadata = request_json(TAG_URL.format(tag))
    last_updated = datetime.fromisoformat(metadata["last_updated"].replace("Z", "+00:00"))
    if last_updated.tzinfo is None:
        raise ValueError("Docker Hub last_updated has no timezone")
    current = now or datetime.now(timezone.utc)
    age = (current - last_updated.astimezone(timezone.utc)).total_seconds() / 86400
    lines = []
    if age > max_age_days:
        lines.append(
            "STALE: {} last_updated {} ({:.1f} days ago; threshold {} days)".format(
                tag, metadata["last_updated"], age, max_age_days
            )
        )
    newer = newer_tags(python_version, alpine_version)
    if newer:
        lines.append("STALE: {} has newer Alpine suffix {}".format(tag, newer[-1]))
    if not lines:
        lines.append(
            "OK: {} updated {} ({:.1f} days ago), no newer Alpine suffix".format(tag, metadata["last_updated"], age)
        )
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-age-days", type=int, default=30)
    parser.add_argument("--dockerfile", type=Path, default=DEFAULT_DOCKERFILE)
    args = parser.parse_args(argv)
    if args.max_age_days < 0:
        print("max-age-days must be non-negative", file=sys.stderr)
        return 2
    try:
        lines = check(args.max_age_days, dockerfile=args.dockerfile)
    except (OSError, ValueError, KeyError, json.JSONDecodeError, HTTPError, URLError) as error:
        print("Base image check failed: {}".format(error), file=sys.stderr)
        return 2
    for line in lines:
        print(line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as file:
            file.write("\n".join(lines) + "\n")
    return 1 if any(line.startswith("STALE:") for line in lines) else 0


if __name__ == "__main__":
    sys.exit(main())
