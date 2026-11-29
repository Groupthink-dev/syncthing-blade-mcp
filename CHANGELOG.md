# Changelog

All notable changes to `syncthing-blade-mcp` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Security

- **#8 — instance config with no plaintext API key.** With neither
  `SYNCTHING_INSTANCES` nor `SYNCTHING_API_KEY` set, the blade reads the GUI
  address and key from the daemon's own `config.xml` (`$STCONFDIR`,
  `$STHOMEDIR`, then the macOS or Linux default paths). A
  `SYNCTHING_INSTANCES` entry may name a `config` file that holds only the
  `<gui>` element in place of `api_key`. The lookup order and the loopback
  address rules are copied from `syncthing-converge` (`starbase/syncthing-plane`
  README, "Secrets").
- The client never follows an HTTP redirect, so a key is never resent to a
  second host. httpx already defaulted to this; the setting is now explicit.

### Changed

- A `SYNCTHING_INSTANCES` entry with both `api_key` and `config`, or with
  neither, is refused at start with one line on stderr. An entry with no
  `api_key` was previously accepted with an empty key. An empty `api_key`
  now counts as not given, and a non-string `api_key` is refused.
- An empty `SYNCTHING_API_KEY` counts as unset, so the blade looks for
  `config.xml`.
- With the key from the local `config.xml`, `SYNCTHING_URL` must be a loopback
  address. The local daemon's key never goes to another host.
- With no key set, the blade refuses to start when the local `config.xml` is
  unreadable, is not valid XML, holds no key, holds a key of an unexpected
  form, or gives a non-loopback GUI address with no `SYNCTHING_URL`. Each
  of these previously started with an empty key.

### Fixed

- **#13 — folder pause and resume no longer write back a stale folder
  object.** `syncthing_pause_folder` and `syncthing_resume_folder` now send a
  PATCH with only `{"paused": ...}`. Before, each sent back the whole folder
  object from an earlier GET, which undid any change made in between, such as
  a `syncthing-converge apply`.

- **#15 — accept folder and accept device no longer replace an existing
  entry.** Syncthing treats a POST of an existing folder or device ID as a
  replace. `syncthing_accept_folder` for a folder that this node already holds
  replaced its path and devices with the defaults, and
  `syncthing_accept_device` for a configured device reset its name and
  addresses. Each tool now reads the entry first, and it refuses if the entry
  exists.

- **#17 — a folder or device ID is sent as one path segment.** Folder pause
  and resume and the accept-device check put a raw ID into the URL path.
  httpx cut the path at `#`, turned `?` into a query, and resolved `.` and
  `..` as path steps, so the request could reach another endpoint. Each ID is
  now encoded as one segment. A `/` cannot be encoded, because Syncthing
  decodes `%2F` before it routes, so a tool refuses an ID that holds one and
  sends no change. The accept-folder check now reads the folder list: for a
  folder ID with a `/`, the old per-ID read answered 404 and the tool then
  replaced the existing folder.

## [0.9.0] - 2026-06-11

### Security

- **AUD-04-02 / DD-385 Phase W — write gate + confirm discipline (class baseline).**
  All 13 mutating tools now require `SYNCTHING_WRITE_ENABLED=true` and refuse
  with a clear error when the gate is off. Previously every mutating tool
  (override, revert, restart, accept-device, replace-stignore, …) fired
  ungated.
- **`confirm=true` required for destructive/disruptive operations:**
  `syncthing_override_folder`, `syncthing_revert_folder`, `syncthing_restart`,
  `syncthing_accept_device`, `syncthing_accept_folder`, `syncthing_set_ignores`.
  The refusal message explains what the operation would do. These tools are
  now annotated `destructiveHint: true`.

### Changed

- Server-level MCP instructions now document the write gate and confirm
  requirements.

## [0.8.0] - 2026-05-24

### Changed

- **DD-338 Phase E.python — depend on `stallari-mcp-helpers>=0.1.0,<1.0.0`.**
  Local `meta_envelope` + `append_meta` helpers in `formatters.py` deleted;
  canonical implementations are now re-exported from the lib for backward
  call-site compatibility.
- **`append_meta` signature is now `(body, meta_line)`** (lib semantics) where
  it previously accepted kwargs and built the envelope internally. The 11
  call-sites in `tools/folders.py`, `tools/instances.py`, `tools/system.py`,
  and `tools/devices.py` were refactored to the two-step pattern
  `append_meta(payload, meta_envelope(...))`.

### Wire-shape change (test fixtures updated)

- `_meta.filtered_by` continues to be sorted alphabetically inside the helper
  (unchanged — was already the behaviour of the local helper).
- `_meta` field order now follows the canonical lib convention
  (`matched_total`, `returned`, `latency_ms`, `filtered_by`, `redactions`,
  `next_cursor`, `error_notes?`, `domain_hints?`). The prior local helper
  emitted `latency_ms` last.
- `_meta.next_cursor` is now always present (defaults to `null`); the prior
  local helper omitted it entirely. The semantic OQ-4 invariant ("no cursor
  surfaced to callers in v1") is unchanged.
- `_meta.redactions` continues to be emitted unconditionally as `[]` when
  empty (unchanged).
- `_meta.error_notes` and `_meta.domain_hints` remain conditionally included
  only when non-empty (unchanged).

### Notes

- Pure substrate swap — no behavioural change to any tool. Pack-spec catalog
  declarations unchanged.

