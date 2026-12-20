"""Decide whether a stable release should move Docker Hub's latest tag."""

import argparse

from tools.release_tag import CalVerTag


def should_promote(version: str, current: str) -> bool:
    candidate = CalVerTag.parse(f"v{version}")
    if candidate is None or candidate.label is not None:
        raise ValueError(f"Expected a stable CalVer version, got {version!r}")

    published = CalVerTag.parse(f"v{current.strip().removeprefix('v')}")
    return published is None or candidate.base >= published.base


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("current")
    args = parser.parse_args(argv)
    try:
        promote = should_promote(args.version, args.current)
    except ValueError as error:
        parser.error(str(error))
    print("promote" if promote else "keep")


if __name__ == "__main__":
    main()
