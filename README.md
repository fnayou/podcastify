![podcastify: tiny self-hosted podcast RSS generator](https://raw.githubusercontent.com/fnayou/podcastify/main/website/assets/images/podcastify-readme-banner.svg)

# Podcastify — tiny self-hosted podcast RSS generator

[![Docker Pulls](https://img.shields.io/docker/pulls/fnayou/podcastify)](https://hub.docker.com/r/fnayou/podcastify)
[![Image Size](https://img.shields.io/docker/image-size/fnayou/podcastify/latest)](https://hub.docker.com/r/fnayou/podcastify/tags)
[![GitHub Stars](https://img.shields.io/github/stars/fnayou/podcastify)](https://github.com/fnayou/podcastify)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/fnayou/podcastify/blob/main/LICENSE)

Create private podcast feeds from your own audio files with minimal setup. Drop files into a folder, add a simple YAML file, and Podcastify builds an iTunes-compatible RSS feed. Serve everything (XML and media) from one container (nginx and Python).

## Quick start

```bash
docker run -d --name podcastify \
  -p 8080:8080 \
  -e PUBLIC_BASE_URL=http://localhost:8080 \
  -v "$(pwd)/podcasts:/app/podcasts" \
  -v "$(pwd)/public:/app/public" \
  -v "$(pwd)/cache:/app/.cache" \
  fnayou/podcastify:latest
```

Then add a podcast: [Getting Started](https://fnayou.github.io/podcastify/getting-started/).

## Features

- Episodes discovered from a folder, or listed explicitly; durations for MP3, M4A, MP4, OGG and Opus.
- iTunes fields, stable GUIDs, clean XML, and a feed file rewritten only when its content changes.
- Optional index page at `/` and automatic regeneration when configs or media change.
- One image, no database, no account.

## Versions

Since `v2026.12.0`, releases use calendar versions: `vYYYY.M.PATCH`, with `PATCH` starting at 0 each month. Docker Hub carries `YYYY.M.PATCH` and `latest`; pin a version tag, such as `fnayou/podcastify:2026.12.0`, to choose when you upgrade.

The 1.x versions are retired: their git tags, GitHub Releases and Docker Hub images were removed on 2026-12-20, and [`CHANGELOG.md`](https://github.com/fnayou/podcastify/blob/main/CHANGELOG.md) keeps their history. Coming from 1.x? Read the [v2026.12.0 release notes](https://github.com/fnayou/podcastify/releases/tag/v2026.12.0) first: nginx replaces Caddy, the container path variables are no longer settings, and configs that would produce an invalid feed are now rejected.

## Documentation

The documentation site tracks `main` and the `latest` image.

- [Getting Started](https://fnayou.github.io/podcastify/getting-started/): install, run, first feed
- [Deployment](https://fnayou.github.io/podcastify/deployment/): Compose, environment variables, reverse proxy, hardening
- [Configuration](https://fnayou.github.io/podcastify/configuration/): the YAML reference
- [How it works](https://fnayou.github.io/podcastify/how-it-works/): the pipeline, the image, permissions
- [Troubleshooting](https://fnayou.github.io/podcastify/troubleshooting/): common issues and fixes
- [Contributing](https://github.com/fnayou/podcastify/blob/main/docs/contributing.md): development setup, style, pull requests
- [Releases](https://github.com/fnayou/podcastify/releases): release notes for each version

## Links

- GitHub: https://github.com/fnayou/podcastify
- Docker Hub: https://hub.docker.com/r/fnayou/podcastify

## License

MIT, see [`LICENSE`](https://github.com/fnayou/podcastify/blob/main/LICENSE).
