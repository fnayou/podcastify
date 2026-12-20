#!/bin/sh
set -eu

IMAGE="$1"
PORT="${2:-18083}"
NAME="podcastify-smoke-$$"
WORK="$(mktemp -d)"

INDEX_NAME="${NAME}-index"

stop() {
  docker rm -f "$1" >/dev/null 2>&1 || true
}

# The runs leave files owned by uid 1000 in directories owned by the host user, and the
# reverse, so neither the host user nor the hardened container (no capabilities) can
# delete everything. A throwaway root container from the same image can.
cleanup() {
  stop "$NAME"
  stop "$INDEX_NAME"
  docker run --rm --user 0 --entrypoint sh -v "$WORK:/work" "$IMAGE" \
    -c 'rm -rf /work/public /work/cache /work/podcasts' >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

fail() {
  echo "smoke: $1" >&2
  docker logs "$NAME" >&2 || true
  docker logs "$INDEX_NAME" >&2 || true
  exit 1
}

status() {
  curl -sS --max-time 2 -o /dev/null -w '%{http_code}' "$1"
}

cache_control() {
  curl -sS --max-time 2 -o /dev/null -D - "$1" | tr -d '\r' | sed -n 's/^[Cc]ache-[Cc]ontrol: //p'
}

fetch() {
  curl -fsS --retry 30 --retry-delay 1 --retry-connrefused --retry-all-errors --max-time 2 "$@"
}

mkdir -p "$WORK/podcasts" "$WORK/public/smoke" "$WORK/cache"
cp "$(dirname "$0")/../tests/fixtures/audio/cbr.mp3" "$WORK/public/smoke/ep01.mp3"
# Not in the feed (explicit episode list); only checks how nginx serves opus.
cp "$(dirname "$0")/../tests/fixtures/audio/cbr.mp3" "$WORK/public/smoke/extra.opus"
cat > "$WORK/podcasts/smoke-podcast.yaml" <<'EOF'
name: "smoke"
title: "Smoke"
author-name: "CI"
author-email: "ci@example.com"
description: "Smoke test feed"
language: "en"
explicit: false
categories:
  - "Technology"
episodes:
  - file: "ep01.mp3"
    title: "Episode"
    description: "Episode"
    pub_date: "2025-01-01T08:00:00Z"
EOF

docker run -d --name "$NAME" \
  -p "127.0.0.1:${PORT}:8080" \
  -e PUBLIC_BASE_URL="http://localhost:${PORT}" \
  -v "$WORK/podcasts:/app/podcasts" \
  -v "$WORK/public:/app/public" \
  -v "$WORK/cache:/app/.cache" \
  "$IMAGE" >/dev/null

fetch -o /dev/null "http://127.0.0.1:${PORT}/healthz" || fail "/healthz did not return 200 within 30 s"
fetch "http://127.0.0.1:${PORT}/smoke.xml" > "$WORK/smoke.xml" || fail "/smoke.xml not served"
grep -q '<rss' "$WORK/smoke.xml" || fail "/smoke.xml is not an RSS feed"
ctype="$(curl -sS --max-time 2 -o /dev/null -w '%{content_type}' "http://127.0.0.1:${PORT}/smoke.xml")"
[ "$ctype" = "application/rss+xml; charset=utf-8" ] || fail "/smoke.xml content type is ${ctype}"
grep -q '<itunes:duration>0:01</itunes:duration>' "$WORK/smoke.xml" || fail "episode duration not read from the media file"
fetch -o /dev/null "http://127.0.0.1:${PORT}/smoke/ep01.mp3" || fail "episode media not served"
episode="http://127.0.0.1:${PORT}/smoke/ep01.mp3"
size="$(wc -c < "$WORK/public/smoke/ep01.mp3" | tr -d ' ')"
curl -sS --max-time 2 -I "$episode" | tr -d '\r' > "$WORK/head.txt"
grep -q '^HTTP/[0-9.]* 200' "$WORK/head.txt" || fail "HEAD on the episode did not return 200"
grep -qi "^content-length: ${size}\$" "$WORK/head.txt" || fail "HEAD on the episode has no Content-Length: ${size}"
code="$(curl -sS --max-time 2 -r 0-99 -o "$WORK/range.bin" -D "$WORK/range.txt" -w '%{http_code}' "$episode")"
[ "$code" = "206" ] || fail "Range request answered ${code}, expected 206"
tr -d '\r' < "$WORK/range.txt" | grep -qi "^content-range: bytes 0-99/${size}\$" || fail "Range request has no Content-Range: bytes 0-99/${size}"
[ "$(wc -c < "$WORK/range.bin" | tr -d ' ')" = "100" ] || fail "Range request did not return 100 bytes"
opus="http://127.0.0.1:${PORT}/smoke/extra.opus"
ctype="$(curl -sS --max-time 2 -o /dev/null -w '%{content_type}' "$opus")"
[ "$ctype" = "audio/opus" ] || fail "/smoke/extra.opus content type is ${ctype}, expected audio/opus"
cache="$(cache_control "$opus")"
[ "$cache" = "public, max-age=86400" ] || fail "/smoke/extra.opus Cache-Control is '${cache}'"
cache="$(cache_control "http://127.0.0.1:${PORT}/smoke/missing.mp3")"
[ "$cache" = "no-store" ] || fail "a 404 carries Cache-Control '${cache}', expected no-store"

owner="$(docker exec "$NAME" sh -c 'stat -c %u /proc/$(pidof -s nginx)')"
[ "$owner" = "1000" ] || fail "nginx runs as uid ${owner}, expected 1000"

code="$(status "http://127.0.0.1:${PORT}/")"
[ "$code" = "404" ] || fail "/ answered ${code} by default, expected 404"

# Same mounts, so the feed from the first run is already there and this start is quick.
# The first run started as root and handed public/, the feeds and the cache to uid 1000,
# which the hardened setup in website/deployment.md requires before it starts.
docker rm -f "$NAME" >/dev/null
cat > "$WORK/podcasts/retired-podcast.yaml" <<'EOF'
title: "Retired"
description: "Retired smoke test feed"
retired: true
EOF
docker run -d --name "$INDEX_NAME" \
  --user 1000:1000 \
  --read-only \
  --tmpfs /tmp \
  --security-opt no-new-privileges:true \
  --cap-drop ALL \
  -p "127.0.0.1:${PORT}:8080" \
  -e PUBLIC_BASE_URL="http://localhost:${PORT}" \
  -e PUBLISH_INDEX=true \
  -v "$WORK/podcasts:/app/podcasts" \
  -v "$WORK/public:/app/public" \
  -v "$WORK/cache:/app/.cache" \
  "$IMAGE" >/dev/null

fetch -o /dev/null "http://127.0.0.1:${PORT}/healthz" || fail "/healthz did not return 200 in hardened mode with PUBLISH_INDEX=true"
docker logs "$INDEX_NAME" 2>&1 | grep -q "hardened mode" || fail "the second run did not start in hardened mode"
code="$(status "http://127.0.0.1:${PORT}/retired.xml")"
[ "$code" = "410" ] || fail "/retired.xml answered ${code}, expected 410"
fetch "http://127.0.0.1:${PORT}/" > "$WORK/index.html" || fail "/ not served with PUBLISH_INDEX=true"
grep -q "http://localhost:${PORT}/smoke.xml" "$WORK/index.html" || fail "/ does not link the smoke feed"

echo "smoke: ok"
