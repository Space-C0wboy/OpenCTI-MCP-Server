# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2026-12-25

### Changed
- Python 3.11 or later is now required, because the `dnspython` release that fixes two security alerts
  (GHSA-vvf4-9x63-8xvv and GHSA-45c3-73f7-pv4m) does not support Python 3.10. If you are on 3.10, move to 3.11 or later.
  Without it, an installer can only pick an older opencti-mcp release.

### Security
- `stix_import_bundle` obeyed an `opencti_operation` in the bundle, so a hostile bundle could delete, merge or share data
  or send email with the token's rights. A bundle in which any object carries that field, at top level or in an
  extension, is now refused before anything is imported.
- A `.env` in the working directory, such as one in an untrusted clone, could turn on writes or turn off certificate
  checks for a server whose URL and token come from the environment. In that setup `OPENCTI_READ_ONLY` and
  `OPENCTI_SSL_VERIFY` in the file are now ignored with a warning: set them in the environment too.
- A `_delete` or `_update` tool acted on any domain object, so `malware_delete` with a report's id deleted the report.
  Each tool now reads the object first and refuses another type or an unknown id. `threat_actors_*` covers threat actor
  groups only and `cases_*` incident response cases only.

### Fixed
- The README's `claude mcp add` command passed no `OPENCTI_URL` or `OPENCTI_TOKEN`, so the server it added could not start.
- A bad `OPENCTI_TIMEOUT` or `MCP_HTTP_PORT`, such as `30s`, ended in a traceback, and an unknown `LOG_LEVEL`, such as
  `verbose`, started a server whose every tool call failed. Each now stops the server at start with a configuration
  error, as does a timeout outside 1 to 86400 or a port outside 0 to 65535.
- `stix_export_entity` returned an empty bundle, as if it had succeeded, for an id that does not exist or a wrong entity
  type, such as `malware` for `Malware`. It is now an error.
- `identities_create` turned an unknown `identity_class`, such as `person` or `class`, into an Organization and reported
  success. It is now an error that lists the accepted values: `organization`, `individual`, `system` and `sector`.
- The `order_by` help on the `*_list` tools suggested `modified`, which OpenCTI refuses for observables and groups. It
  now suggests `updated_at`.
- `markings_list` ignored `search` and returned unrelated markings as if they matched. It now returns only markings whose
  `definition` contains the text, so `TLP:AMBER` also matches `TLP:AMBER+STRICT`.
- With pycti 7.260309.0.8 to 7.260309.0.10, requests went to `//graphql`, so every tool could report the OpenCTI API as
  unreachable. The server no longer adds a slash to the end of `OPENCTI_URL`.
- `observables_by_value` never found a file by its hash, so a known hash looked unknown. It now also matches MD5, SHA-1,
  SHA-256 and SHA-512 hashes.
- When a list was cut for size, its `endCursor` pointed past the omitted rows, so paging skipped them, and the note
  undercounted them. A cut list now has no `endCursor`, reports `hasNextPage` as true, and its note says how to get the
  rest. `search_all`, `relationships_for_entity` and `observables_by_value` now accept `after`.
- Relationship lists showed a linked observable, such as an IP address, domain or file, with `name: null` and no value.
  The `from` and `to` of a relationship now include `observable_value` for observables.
- `observables_create` dropped the description when `additional_hashes` was given, and ignored the extra hashes when the
  key was not `File.hashes.<ALGO>`. The description is now kept, and any other key with `additional_hashes` is an error.
- One slow OpenCTI reply, or a bundle import waiting to retry, froze the server for every client. Tools now run in worker
  threads, so other calls carry on. Bundle imports still run one at a time.
- The README command for pinning `pycti` named no opencti-mcp version, so for many pins `uvx` silently installed 0.1.1,
  without the security fixes, until the releases before 0.2.1 were yanked from PyPI. It now asks for `opencti-mcp>=0.3.0`.
- The `update` parameter of `stix_import_bundle` suggested that false left existing entities alone. OpenCTI always
  upserts them; true also allows force-merging ambiguous matches. The description and README now say so.

### Tests
- Every tool now runs in a test against the installed `pycti`, so a helper or method it lacks fails CI. Wrong argument
  names are caught only where `pycti` declares its arguments; most of its methods take `**kwargs`.

## [0.2.2] - 2026-12-24

### Fixed
- `stix_import_bundle` counted objects that OpenCTI had rejected as imported, and left out the ones pycti drops, such as
  an unsupported type. The result now has `complete`, which is true only if every object is confirmed stored, and names
  each `rejected` object with the reason. Objects whose outcome pycti does not report, such as a top-level label or one
  with an `opencti_operation`, are listed as `unknown`. `imported_count` and `failed_count` keep their names but count
  distinct objects that are confirmed stored and not imported, so they can differ from before for the same bundle.

## [0.2.1] - 2026-12-24

### Fixed
- A fresh install on Python 3.11 or later picked pycti 6.1.4, because the newest fastmcp conflicts with every newer pycti
  and `pycti>=6.0` let the installer go back that far. That client sends its requests to `//graphql`, so every tool could
  report the OpenCTI API as unreachable. The requirement is now `pycti>=6.8.16`, the first version with a request timeout,
  and a fresh install gets pycti 7. With a pin on an older pycti,
  `uvx` silently falls back to an older opencti-mcp; see the README.

### Changed
- The lockfile moves from pycti 6.1.4 to 7.261223.0 and requests 2.31.0 to 2.34.2. pycti 7 needs opentelemetry-api 1.35,
  so that moves back from 1.45.2.

## [0.2.0] - 2026-12-24

### Security
- Read-only mode (the default) could be bypassed through `graphql_query`: a mutation behind a comment, a comma, a BOM or
  a fragment was not recognised and was sent. The document is now tokenised, and one that cannot be parsed is refused.
  The same goes for a comment containing U+2028 or U+2029, which some older GraphQL servers treat as a line end,
  and for a string with an invalid escape, a `\u{...}` escape or a raw control character. Read-only mode also refuses
  block strings (`"""`), because servers disagree about where one ends: use a variable or an ordinary string.
- The HTTP transport, bound to loopback, now answers `421` to a foreign `Host` and `403` to a foreign `Origin`, so a web
  page can no longer reach it by DNS rebinding. Behind a proxy, set `FASTMCP_HTTP_ALLOWED_HOSTS` (see the README).
- `graphql_query` replaces the values of secret-named fields (`pass`, `password`, `*token`, `*secret*`, `api_key`, ...)
  with `[redacted]`. The typed tools already dropped connector queue passwords and tokens; the raw query returned them.
  Name/value pairs such as `{name: "Authorization", value: ...}` are covered; secrets inside URLs or text are not.
- Whitespace around `OPENCTI_TOKEN` is stripped. A trailing newline made the full token appear in the server's log.
  A token with a line break, control or non-ASCII character inside it is refused without being shown.
- If OpenCTI, or a proxy in front of it, repeats the token in a response, it is replaced with `[redacted]` before it can
  reach a tool result or the log. That covers escaped and UTF-16 replies and the text of a network error.
- Tools now carry `readOnlyHint` / `destructiveHint`, so a client can ask before a write, and the server instructions
  say that text inside results is untrusted.
- `OPENCTI_READ_ONLY` and `OPENCTI_SSL_VERIFY` failed open: an empty or unrecognised value such as `enabled` turned writes
  on, or certificate checks off. An empty value now means the default (`true`), and an unrecognised one is an error.

### Fixed
- With pycti 6.1.4, the version the lockfile installs, every call failed with `unexpected keyword argument 'requests_timeout'`.
  The argument is now passed only when the installed pycti accepts it, so `OPENCTI_TIMEOUT` has no effect there.
  `users_list`, `users_get`, `groups_list`, `groups_get` and `connectors_get` still fail on 6.1.4, which lacks those
  methods; they need a newer pycti.

## [0.1.2] - 2026-11-05

### Changed

- Moved to **fastmcp 4** (mcp SDK 2.3). Tool input schemas now carry `additionalProperties: false`, so calls
  with unexpected arguments are rejected.
- Dependency updates, including security fixes: authlib 1.9.4, joserfc, opentelemetry-api 1.45.1, requests 2.33.0.

### Documentation

- New README section, "Match `pycti` to your OpenCTI version": a `pycti` newer than the platform causes
  `GRAPHQL_VALIDATION_FAILED` errors (`customFieldValues`, `x_opencti_score`) on most `*_list` tools; launch with
  `--with pycti==<platform version>`. Verified against a production OpenCTI 7.260701.0 with all 17 `*_list` tools.

### CI

- Workflows run with a read-only token by default; the publish job keeps only `id-token: write`.
- ruff pinned at 0.17.3 with a `ruff format --check` step; the house lint rules apply.
- The publish workflow refuses to run unless the release tag matches the `pyproject.toml` version.

## [0.1.1] - 2026-07-14

### Changed

- Documentation only — no code or behavior changes: PyPI-first install instructions
  (`uv tool install` / `pip install` / `uvx`), a PyPI version badge, and editor-integration
  configs pointing at the published package. (Refreshes the README shown on PyPI.)

## [0.1.0] - 2026-07-14

Initial release.

### Added

- FastMCP + Python MCP server exposing **OpenCTI** to AI assistants via the official
  `pycti` client, plus a raw `graphql_query` escape-hatch for anything the typed tools
  don't cover.
- **15 entity domains** — indicators, observables, reports, malware, threat actors,
  intrusion sets, campaigns, attack patterns, tools, vulnerabilities, incidents, cases,
  relationships, identities, and labels/markings — with list/get/search reads and
  create/update/delete writes. **45 tools in read-only mode, 91 when writes are enabled.**
- **Read-only by default** (`OPENCTI_READ_ONLY`, default `true`): write tools are not
  registered and `graphql_query` rejects mutations until explicitly enabled.
- **Cross-cutting tools:** `search_all` (search across all STIX types),
  `relationships_for_entity` ("what is related to X"), `observables_by_value` (exact IOC
  lookup), and `order_by`/`descending` on every `*_list` for most-recent-first results.
- **Platform & operations:** `connectors_list`/`connectors_get` (ingestion health),
  `users_*`, `groups_*`, `files_for_entity`, and `entity_ask_enrichment`.
- **STIX bundles:** `stix_import_bundle` (bulk write) and `stix_export_entity` /
  `stix_export_list` (capped, with an oversize-note fallback).
- Marking/label support (`marking_ids`/`label_ids`) on create tools; `observables_create`
  accepts `StixFile.*` keys, coerces `Autonomous-System.number` to an integer, and supports
  multi-hash files via `additional_hashes`.
- Slimmed list outputs for readable results (full detail via `*_get` / `stix_export_entity`).
- **stdio and HTTP** transports; configuration via environment variables or a JSON-style /
  standard `.env` file.
- Bundled **`opencti-usage` Claude Skill** (`skills/opencti-usage/`) teaching an agent the
  OpenCTI model and mapping each concept to the right MCP tool.

[0.1.1]: https://github.com/Space-C0wboy/OpenCTI-MCP-Server/releases/tag/v0.1.1
[0.1.0]: https://github.com/Space-C0wboy/OpenCTI-MCP-Server/releases/tag/v0.1.0
