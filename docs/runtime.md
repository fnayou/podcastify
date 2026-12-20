# Runtime Architecture

## Container & Package Pinning

### Rationale

The base image `python:3.15-alpine3.25` pins the Alpine and Python versions. nginx comes from Alpine's package repository, so `apk upgrade` patches it with the rest of the base. An upstream Go binary such as Caddy cannot be patched that way: its bundled dependencies wait for the next upstream release (see [ADR 0009](adr/0009-nginx-replaces-caddy.md)). The Alpine packages `tini`, `su-exec`, `ca-certificates` and `nginx` are installed without version pins, after `apk upgrade --no-cache` has patched the base packages. Pinning those packages to patch revisions breaks as Alpine moves to newer revisions, so the maintenance burden outweighs the benefit.

The weekly `Scan` workflow checks the pinned Python tag's Docker Hub update time and Alpine suffix. A tag is stale when it has not been updated in 30 days or a newer Alpine suffix exists for the same Python minor. A failed weekly `Scan` run is the signal to update the Dockerfile `FROM` tag to the newest Alpine suffix for that Python minor, or to a newer Python minor. Run the check locally with `python3 tools/base_image_check.py`.

### Decision

- **nginx, tini, su-exec, ca-certificates**: Not pinned to specific patch revisions; `apk upgrade` runs at build time.
- **Rationale**: The base image `python:3.15-alpine3.25` provides sufficient reproducibility for development and deployment. In production, users should run specific image digests (via `docker pull image@sha256:...`) rather than tags to ensure exact reproducibility.
- **Alternative**: If reproducibility across releases becomes critical, maintain a separate `alpine.versions.lock` file and use a more sophisticated build process (e.g., a shell script to query apk repos and pin available versions).

### Security

- Pull requests build the image without pushing it, then smoke test it.
- When a pull request changes `docker/podcastify/Dockerfile`, `requirements.txt`, `.dockerignore`, `.trivyignore` or `.github/workflows/ci.yml`, the CI `scan` job also builds the image for `linux/amd64` and `linux/arm64` without the layer cache and scans both with the release flags. A CRITICAL or HIGH finding with a fix fails the `docker` check. Only those files change which OS packages and Python libraries the image holds, so other pull requests get a non-blocking scan of the cached amd64 build.
- A finding with no usable fix yet blocks every image pull request and every release. To accept it, add the CVE id to `.trivyignore` at the repository root, with a comment line above it giving the date, the package and the reason. Review the entry in its pull request, and remove it once the fix ships. Every scan reads the file: CI, the release and the weekly `Scan`.
- Images are pushed to Docker Hub only on tagged releases. The release workflow rejects a tag that is not CalVer (`vYYYY.M.PATCH`, month without zero padding, optional `-rc.N`).
- A release builds and pushes one untagged index for `linux/amd64` and `linux/arm64` with an SBOM. Trivy scans both platform manifests by digest. CRITICAL and HIGH findings with a fix fail the scan.
- After both scans pass, the workflow signs the index provenance and promotes that digest to the version tag, dropping the Git tag's `v` prefix. A failed scan or attestation can leave an untagged digest in Docker Hub. Check the published provenance with `gh attestation verify oci://docker.io/fnayou/podcastify:YYYY.M.PATCH --repo fnayou/podcastify`.
- Stable releases move `latest` when their version is at least as new as the current version. Prereleases publish only their exact version. The scheduled scan checks both platforms of `latest`.

## Process Management

### Tini as PID 1, nginx in the foreground

nginx runs in the foreground under `tini` — no supervisor. The generator runs
once at boot, plus the optional background watcher described below. `tini` is
PID 1 for the whole container life: the image entrypoint is
`["/sbin/tini", "--", "/entrypoint.sh"]`, and the script ends with:

```bash
exec $RUNAS nginx -c /tmp/nginx/nginx.conf
```

`tini` forwards signals, so `docker stop` ends the container promptly both
during the boot generation and once nginx serves. Without it, the shell would be
PID 1 during generation, ignore SIGTERM, and be killed after the stop timeout.
The generator starts no child processes of its own: durations are read in-process.

`RUN_ON_START` is read case-insensitively by the entrypoint, with the same
values as the generator: `true/yes/1/on` run the generator at boot.

### Automatic regeneration

With `GENERATE_INTERVAL` set to a whole number of seconds above `0`, the
entrypoint starts `app.py watch --interval <seconds> --initial-run` in the
background under the same `$RUNAS`, then `exec`s nginx. Every interval the
watcher compares a fingerprint of non-dot `*-podcast.yaml` configs and every
non-dot regular file in `PUBLIC_ROOT/<name>/`: path, size and mtime. Top-level
files in `PUBLIC_ROOT` are excluded. When it changes, the watcher regenerates
every feed. Polling needs no extra
package and works on SMB/NFS and Docker Desktop bind mounts, where inotify does
not fire. The default `0` turns it off; any other value warns and turns it off.

When `RUN_ON_START` is true, the watcher regenerates on its first check to catch
files added during boot generation, regardless of the boot run's exit code.
When `RUN_ON_START` is false, it starts from the current state and waits for a
later change. Scan errors keep the last good state and log a warning;
unexpected check errors log a traceback and polling continues. A failed
regeneration logs an error and waits for the next change. The watcher is a child of `tini`, which
reaps it; it stops with the container when nginx exits.

The generator writes `<name>.xml` only when its content differs from the file
on disk, ignoring `<lastBuildDate>`. An unchanged feed keeps its file and
mtime, so podcast clients do not refetch it.

### Non-root via PUID/PGID

The image supports two runtimes (see `entrypoint.sh` and [ADR 0005](adr/0005-puid-pgid-runtime.md)):

- **Root start (default/convenience):** the entrypoint chowns only what the app
  writes to `PUID`/`PGID` (default `1000`): `CACHE_ROOT` recursively,
  `PUBLIC_ROOT` itself and the feeds `PUBLIC_ROOT/*.xml`. Media under
  `PUBLIC_ROOT/<name>/` and the configs in `PODCASTS_ROOT` keep their host
  owner. Paths that already match are skipped, and a failed chown prints its
  error and a warning. It then drops privileges with `su-exec`. Adapts to any
  host bind-mount owner (NAS/desktop). `$RUNAS` = `su-exec <uid>:<gid>`.
- **Non-root start (hardened):** when the operator pins the container `user:`,
  the entrypoint skips chown/`su-exec` and runs directly. This is compatible
  with `cap_drop: ALL` + `read_only` because no privileged ops are performed —
  the bind-mounts must already be owned by that uid. `$RUNAS` is empty.

`entrypoint.sh generate [--dry-run]` runs the generator once under the same
`$RUNAS` and exits, after the same preparation. `task podcastify:generate` and
the documented `docker compose exec podcastify /entrypoint.sh generate` use it,
so on-demand runs write files as `PUID`/`PGID`, never root.

The entrypoint renders `/etc/nginx/podcastify.conf` (the shipped
`docker/podcastify/nginx.conf`, with `SERVICE_PORT` filled in) to
`/tmp/nginx/nginx.conf`. nginx keeps its pid file and temp directories under
`/tmp/nginx` too, so the root filesystem can be read-only as long as `/tmp` is a
tmpfs. The container's stdout pipe belongs to root, so nginx cannot open
`/dev/stdout` after `su-exec`: it logs errors to stderr and writes the access
log to a FIFO that the entrypoint copies to stdout.

## Healthcheck

A wget-based healthcheck is configured in the Dockerfile. It requests `/healthz`, a fixed `200 ok` response that nginx does not access-log, and allows a 120 second start period for the first generation on a large library:

```dockerfile
HEALTHCHECK --interval=30s --timeout=3s --start-period=120s CMD ["/bin/sh", "-c", "wget -q --spider http://127.0.0.1:${SERVICE_PORT}/healthz || exit 1"]
```

This verifies that nginx is responding on the configured port.

## Index page at `/`

The nginx config needs no rule for the index. nginx serves `index.html` for `/` when `/app/public/index.html` exists. Without it nginx answers 403 for a directory, and `error_page 403 = @not_found` turns that into 404. Directory listing is off, and a dotfile location answers 404, which keeps the generator's temp files unreachable. The generator writes the file only with `PUBLISH_INDEX=true`; see [Index Page](../website/deployment.md#index-page). The smoke test checks both states on the built image.
