import argparse
import contextlib
import fcntl
import logging
import os
import re
import stat
import tempfile
import time
from dataclasses import replace
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from podcastify.apple_readiness import AppleReadiness
from podcastify.config import Config
from podcastify.index import IndexEntry, IndexPage
from podcastify.logging_config import configure_logging
from podcastify.media import MediaProcessor
from podcastify.parser import (
    ConfigurationManager,
    Episode,
    EpisodeManager,
    normalize_xml_text,
    validate_podcast_config,
)
from podcastify.rss import RSSGenerator, emitted_guid

logger = logging.getLogger(__name__)


def _base_url_error(base_url: str) -> Optional[str]:
    try:
        parts = urlsplit(base_url)
    except ValueError:
        return "must have a valid host"
    if parts.scheme not in ("http", "https"):
        return "scheme must be http or https"
    if not parts.hostname or any(char.isspace() for char in parts.hostname):
        return "must have a valid host"
    if "?" in base_url.partition("#")[0]:
        return "must not contain a query"
    if "#" in base_url:
        return "must not contain a fragment"
    return None


class PodcastProcessor:
    TEMP_SUFFIX = ".xml.tmp"
    STALE_TEMP_AGE_SECONDS = 600
    BUILD_DATE = re.compile(r"<lastBuildDate>([^<]*)</lastBuildDate>")
    GENERATED_FEED_MARKER = "<generator>podcastify</generator>"

    def __init__(self, dry_run: bool = False):
        self.dry_run = dry_run
        self.config_manager = ConfigurationManager()
        self.episode_manager = EpisodeManager()
        self.rss_generator = RSSGenerator()
        self.index_page = IndexPage()
        self.index_entries: List[IndexEntry] = []

    @classmethod
    def _unchanged(cls, out: Path, content: str) -> bool:
        try:
            current = out.read_text(encoding="utf-8")
        except OSError, UnicodeDecodeError:
            return False
        return cls.BUILD_DATE.sub("", current) == cls.BUILD_DATE.sub("", content)

    @classmethod
    def _write_if_changed(cls, out: Path, content: str, prefix: str) -> bool:
        if cls._unchanged(out, content):
            return False
        logger.debug(f"Write path: {out}, bytes: {len(content)}")
        fd, tmp = tempfile.mkstemp(dir=str(Config.PUBLIC_ROOT), prefix=prefix, suffix=cls.TEMP_SUFFIX)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            # mkstemp creates 0600; feeds and the index are public static files
            # served by nginx, so make them world-readable.
            os.chmod(tmp, 0o644)
            os.replace(tmp, str(out))
        except Exception:
            os.unlink(tmp)
            raise
        return True

    @classmethod
    def _feed_build_date(cls, feed: Path) -> Optional[datetime]:
        # The date of the real feed publish: a kept feed still carries its old one.
        try:
            match = cls.BUILD_DATE.search(feed.read_text(encoding="utf-8"))
            return parsedate_to_datetime(match.group(1)) if match else None
        except OSError, UnicodeDecodeError, TypeError, ValueError:
            return None

    @classmethod
    def _is_generated_feed(cls, feed: Path) -> bool:
        try:
            return cls.GENERATED_FEED_MARKER in feed.read_text(encoding="utf-8")
        except OSError, UnicodeDecodeError:
            return False

    def _retire_podcast(self, podcast_name: str) -> bool:
        feed = Config.PUBLIC_ROOT / f"{podcast_name}.xml"
        marker_dir = Config.PUBLIC_ROOT / ".retired"
        marker = marker_dir / podcast_name
        url = f"{Config.BASE_URL}/{podcast_name}.xml"
        if self.dry_run or not Config.PUBLISH_XML:
            action = "would delete generated feed and write retirement marker"
            if not self._is_generated_feed(feed):
                action = "would keep unmarked feed and write retirement marker"
            logger.info(f"Would retire {podcast_name}: {action}; {url} answers 410 Gone")
            return True
        try:
            if self._is_generated_feed(feed):
                feed.unlink()
            marker_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
            os.chmod(marker_dir, 0o755)
            marker.touch()
            os.chmod(marker, 0o644)
        except OSError as e:
            logger.error(f"Failed to retire {podcast_name}: {e}")
            return False
        logger.info(f"Retired {podcast_name}: {url} answers 410 Gone")
        return True

    def process_podcast(self, podcast_name: str, config_path: Path) -> bool:
        try:
            logger.debug(f"Processing podcast: {podcast_name}")
            base_url = Config.BASE_URL
            if base_url_error := _base_url_error(base_url):
                logger.error(f"Invalid PUBLIC_BASE_URL '{base_url}' for {podcast_name}: {base_url_error}")
                return False
            cfg = self.config_manager.load_yaml(config_path)
            if not cfg:
                logger.error(f"Empty or invalid config for {podcast_name}")
                return False

            logger.debug(f"Config parsed: {config_path}")
            validated, err = validate_podcast_config(cfg)
            if err or validated is None:
                logger.error(f"Config validation failed for {podcast_name}: {err or 'missing podcast configuration'}")
                return False

            cfg_name = validated.name
            if cfg_name and cfg_name != podcast_name:
                logger.warning(
                    f"Config name '{cfg_name}' differs from filename-derived "
                    f"name '{podcast_name}'; using '{podcast_name}'"
                )

            marker = Config.PUBLIC_ROOT / ".retired" / podcast_name
            if validated.retired:
                return self._retire_podcast(podcast_name)
            if marker.exists():
                if self.dry_run or not Config.PUBLISH_XML:
                    logger.info(f"Would restore {podcast_name}: remove retirement marker {marker}")
                else:
                    marker.unlink()
                    logger.info(f"Feed back for {podcast_name}: removed retirement marker")

            pub_dir = Config.PUBLIC_ROOT / podcast_name
            if not pub_dir.exists():
                logger.warning(f"Public directory missing for {podcast_name}: {pub_dir}")
                logger.info("Create directory and place MP3 files there")
                return False

            discovered = self.episode_manager.discover_episodes(podcast_name, validated)
            episodes: List[Episode] = []
            for episode in discovered:
                if episode.path.name.startswith("."):
                    reason = "hidden file, nginx does not serve it"
                else:
                    try:
                        file_stat = episode.path.stat()
                    except OSError:
                        reason = "file not found"
                    else:
                        if stat.S_ISREG(file_stat.st_mode):
                            episodes.append(replace(episode, size=file_stat.st_size))
                            continue
                        reason = "not a regular file"
                logger.warning(f"Skipping episode for {podcast_name}: {reason}: {episode.model.file}")
            skipped = len(discovered) - len(episodes)
            if not episodes:
                logger.warning(f"No episodes found for {podcast_name} in {pub_dir}")
                return False

            guid_files: dict[str, str] = {}
            for episode in episodes:
                guid = normalize_xml_text(emitted_guid(podcast_name, episode))
                filename = episode.path.name
                if not guid:
                    logger.error(f"Config validation failed for {podcast_name}: empty episode guid for {filename!r}")
                    return False
                if guid in guid_files:
                    logger.error(
                        f"Config validation failed for {podcast_name}: duplicate episode guid {guid!r} "
                        f"for {guid_files[guid]!r} and {filename!r}"
                    )
                    return False
                guid_files[guid] = filename

            MediaProcessor.warm_durations([episode.path for episode in episodes])

            episodes.sort(key=lambda episode: episode.published, reverse=True)

            AppleReadiness.warn(podcast_name, validated, episodes)

            logger.debug(f"Episode count: {podcast_name} -> {len(episodes)} episodes")
            logger.debug(f"Sort order: {podcast_name} by pub_date desc")

            if Config.PUBLISH_XML and not self.dry_run:
                xml = self.rss_generator.generate_feed_xml(podcast_name, validated, episodes)
                out = Config.PUBLIC_ROOT / f"{podcast_name}.xml"
                if self._write_if_changed(out, xml, f".{podcast_name}."):
                    skipped_note = f" ({skipped} skipped)" if skipped else ""
                    logger.info(f"Published {podcast_name}: {len(episodes)} episodes{skipped_note} -> {out}")
                else:
                    logger.info(f"Unchanged {podcast_name}: {len(episodes)} episodes, kept {out}")
                if validated.listed:
                    self.index_entries.append(
                        IndexEntry(
                            name=podcast_name,
                            title=validated.title or podcast_name,
                            episode_count=len(episodes),
                            built=self._feed_build_date(out),
                            image=self.episode_manager.resolve_image_url(podcast_name, validated.image),
                        )
                    )
            else:
                logger.info(f"Validated {podcast_name}: {len(episodes)} episodes (XML publishing disabled)")

            return True

        except Exception as e:
            logger.exception(f"Failed to process {podcast_name}: {e}")
            return False

    def remove_stale_temp_files(self) -> None:
        if self.dry_run or not Config.PUBLISH_XML or not Config.PUBLIC_ROOT.is_dir():
            return
        cutoff = time.time() - self.STALE_TEMP_AGE_SECONDS
        for tmp in Config.PUBLIC_ROOT.glob(f".*{self.TEMP_SUFFIX}"):
            try:
                if tmp.is_file() and tmp.stat().st_mtime < cutoff:
                    tmp.unlink()
                    logger.info(f"Removed stale temp file {tmp.name}")
            except OSError as e:
                logger.warning(f"Could not remove stale temp file {tmp.name}: {e}")

    def sync_index(self) -> bool:
        if self.dry_run or not Config.PUBLISH_XML or not Config.PUBLIC_ROOT.is_dir():
            return True
        out = Config.PUBLIC_ROOT / IndexPage.FILENAME
        if not Config.PUBLISH_INDEX:
            if IndexPage.remove_generated(out):
                logger.info(f"Removed {out} (PUBLISH_INDEX is off)")
            return True
        # A page without our marker is the operator's own; never replace it.
        if out.exists() and not IndexPage.is_generated(out):
            logger.warning(f"Not writing the index: {out} exists and was not generated by podcastify")
            return True
        try:
            written = self._write_if_changed(out, self.index_page.render(self.index_entries), f".{out.stem}.")
        except OSError as e:
            logger.error(f"Failed to write the index {out}: {e}")
            return False
        if written:
            logger.info(f"Published index: {len(self.index_entries)} feed(s) -> {out}")
        else:
            logger.info(f"Unchanged index: {len(self.index_entries)} feed(s), kept {out}")
        return True

    @staticmethod
    @contextlib.contextmanager
    def _run_lock():
        lock_path = Config.CACHE_ROOT / ".podcastify.lock"
        lock_file = None
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
            lock_file = os.fdopen(fd, "r+")
        except OSError as e:
            logger.warning(f"Could not acquire generator run lock at {lock_path}: {e}; continuing without lock")
            yield
            return
        try:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                logger.info("Waiting for another generator run to finish")
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            lock_file.close()

    def process_all_podcasts(self) -> int:
        with self._run_lock():
            return self._process_all_podcasts_locked()

    def _process_all_podcasts_locked(self) -> int:
        self.remove_stale_temp_files()
        self.index_entries = []
        configs = self.config_manager.discover_podcast_configs()
        if not configs:
            logger.info("No podcast configurations found")
            logger.info(f"Place config files like '<name>-podcast.yaml' in {Config.PODCASTS_ROOT}")
            logger.info(f"Place media files in {Config.PUBLIC_ROOT}/<name>/")
            return 0 if self.sync_index() else 1

        logger.info(f"Found {len(configs)} podcast configuration(s)")
        ok = 0
        for name, cfg_path in configs:
            if self.process_podcast(name, cfg_path):
                ok += 1
        failed = len(configs) - ok
        if not self.sync_index():
            failed += 1
        if Config.PODCASTS_ROOT.exists() and Config.PUBLIC_ROOT.is_dir():
            configured_names = {name for name, _ in configs}
            for feed in Config.PUBLIC_ROOT.glob("*.xml"):
                if feed.stem not in configured_names and self._is_generated_feed(feed):
                    logger.warning(
                        f"Feed {feed.name} has no config in {Config.PODCASTS_ROOT}; it is still served unchanged"
                    )
        logger.info(f"Processing complete: {ok}/{len(configs)} successful")
        return failed


class FeedWatcher:
    CONFIG_SUFFIXES = ("-podcast.yaml", "-podcast.yml")

    def __init__(self, processor: PodcastProcessor, interval: int, initial_run: bool = False):
        self.processor = processor
        self.interval = interval
        self.last: Optional[Tuple[Tuple[str, int, int], ...]] = None
        if not initial_run:
            try:
                self.last = self.fingerprint()
            except OSError as error:
                logger.warning(f"Could not scan for changes: {error}; keeping the last state")

    @classmethod
    def fingerprint(cls) -> Tuple[Tuple[str, int, int], ...]:
        candidates: List[Path] = []
        if Config.PODCASTS_ROOT.is_dir():
            candidates += [
                p
                for p in Config.PODCASTS_ROOT.iterdir()
                if not p.name.startswith(".") and p.name.endswith(cls.CONFIG_SUFFIXES)
            ]
        if Config.PUBLIC_ROOT.is_dir():
            for pub_dir in Config.PUBLIC_ROOT.iterdir():
                if pub_dir.name.startswith(".") or not pub_dir.is_dir():
                    continue
                candidates += [p for p in pub_dir.iterdir() if not p.name.startswith(".")]
        entries = []
        for path in candidates:
            try:
                st = path.stat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            entries.append((str(path), st.st_size, st.st_mtime_ns))
        return tuple(sorted(entries))

    def check(self) -> Optional[int]:
        try:
            current = self.fingerprint()
        except OSError as error:
            logger.warning(f"Could not scan for changes: {error}; keeping the last state")
            return None
        if current == self.last:
            return None
        self.last = current
        logger.info("Change detected; regenerating feeds")
        failed = self.processor.process_all_podcasts()
        if failed:
            logger.error(f"Regeneration finished: {failed} podcast(s) failed; retrying on the next change")
        else:
            logger.info("Regeneration finished: all podcasts processed")
        return failed

    def run(self) -> None:
        logger.info(f"Watching configs and media for changes every {self.interval}s")
        while True:
            time.sleep(self.interval)
            try:
                self.check()
            except Exception:
                logger.exception("Watcher check failed; continuing to poll")


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{value}' is not a whole number of seconds")
    if number < 1:
        raise argparse.ArgumentTypeError(f"interval must be at least 1 second, got {number}")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="app.py", description="Podcastify RSS generator")
    subparsers = parser.add_subparsers(dest="command")
    generate = subparsers.add_parser("generate", help="generate feeds for every podcast config")
    generate.add_argument(
        "--dry-run",
        action="store_true",
        help="validate configs and episodes without writing feeds",
    )
    watch = subparsers.add_parser("watch", help="regenerate feeds when configs or media change")
    watch.add_argument(
        "--interval",
        type=_positive_int,
        required=True,
        help="seconds between change checks",
    )
    watch.add_argument(
        "--initial-run",
        action="store_true",
        help="regenerate on the first check even if nothing changed",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging()
    logger.info("Starting podcast RSS generator")
    if args.command == "watch":
        FeedWatcher(PodcastProcessor(), interval=args.interval, initial_run=args.initial_run).run()
        return 0
    if args.command == "generate" or Config.RUN_ON_START:
        processor = PodcastProcessor(dry_run=getattr(args, "dry_run", False))
        failed = processor.process_all_podcasts()
        logger.info(f"Generator finished: {failed} podcast(s) failed")
        return 1 if failed else 0
    logger.info("Generator ready (set RUN_ON_START=true or use 'generate' argument to run)")
    return 0
