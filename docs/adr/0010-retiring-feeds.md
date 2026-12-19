# Retire feeds with HTTP 410 Gone

## Status

Accepted on 2026-12-19. Tracked by issue #155.

## Context

Orphaned feeds must stay online because a missing config can mean a mount failure, which is indistinguishable from deliberate removal. The image's nginx config is built in, so operators cannot add their own 410 rule without a custom image or proxy.

## Decision

Keep orphaned generated feeds unchanged and log one warning per run when a discovered config set leaves a generated feed without a config. Never delete or move feeds automatically.

Add `retired: true` to a validated podcast config to delete its podcastify-generated feed and write a retirement marker. nginx checks the marker for top-level feed URLs and answers 410 Gone. A later active config removes the marker and restores normal feed service. Dry runs and disabled XML publishing do not change files.

## Consequences

- Operators can withdraw a feed with an explicit, reversible config change.
- Missing configs and missing mounts do not remove or hide existing feeds.
- Retired feeds do not need a media directory and do not appear in the generated index.
- nginx serves a retirement marker as 410 while retaining normal RSS content type and charset for active feeds.
- Automatic deletion, automatic move aside, and warn-only withdrawal delegated to a reverse proxy are rejected.

## References

- Issue #155
- `podcastify/cli.py`
- `docker/podcastify/nginx.conf`
