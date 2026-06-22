---
name: gamemaker-manual
description: Search and read the local/offline GameMaker LTS manual. Use when answering GameMaker/GML questions about function signatures, return values, runtime behavior, event order, data structures, collision APIs, platform quirks, manual/API lookup, or LTS-version-specific documentation.
---

# GameMaker Manual

Use this skill to verify GameMaker/GML facts against the local manual before relying on memory or internet search.

## Quick Start

Run the helper script from this skill directory:

```bash
python scripts/gm_manual.py doctor
python scripts/gm_manual.py status
python scripts/gm_manual.py audit
python scripts/gm_manual.py pitfalls
python scripts/gm_manual.py search ds_map_find_value
python scripts/gm_manual.py show ds_map_find_value
python scripts/gm_manual.py show --format raw ds_map_find_value
```

Use `python3` instead of `python` on systems where that is the installed command name.
Before first-run setup, confirm Python 3 is installed: use `python --version` or `py -3 --version` on Windows, and `python3 --version` on macOS. If Python is missing, stop and tell the user to install Python 3 before opening/crawling the GameMaker manual.

Normal lookups are database-first and do not require the GameMaker IDE after first-run setup. Windows and macOS use the same durable database by default:

```text
~/.codex/cache/gamemaker-manual/gamemaker-lts-2026.sqlite
```

On first use, confirm Python 3 is available, then run `doctor`. If the database is missing or empty, do not answer from memory and do not stop at a failed lookup. Instruct the user to open the GameMaker IDE, open any normal manual page from inside the IDE, and leave GameMaker open. Once the user confirms that the manual page is open, run the `crawl --all` command printed by `doctor` so the local cache is built before answering manual-backed questions.

Prefer `show` and `search`; they read SQLite first. Use `refresh <symbol-or-path>` only when deliberately updating one page from the IDE.

`show <symbol-or-path>` defaults to a compact API card with summary, syntax, arguments, return type, notes, and example. Use `show --format raw <symbol-or-path>` only when exact stripped manual text is needed, and `show --format json <symbol-or-path>` when structured fields are easier to consume.

If `doctor`, `status`, `show`, or `search` says setup is needed, read `references/setup.md`. For normal lookups, do not read setup docs.

## Agent Pitfalls

Before changing or reviewing GML that involves runtime errors, truthiness, arrays, data structures, handles, instance scope, `with`, event order, alarms, Draw logic, random behavior, or math/angle behavior, read `references/agent-pitfalls.md` or run:

```bash
python scripts/gm_manual.py pitfalls
```

This page lists GameMaker behaviors that commonly fool agents trained on C/JS/Python assumptions.

## Source Priority

1. Use `--robohelp <path>` first when provided.
2. Use `GAMEMAKER_ROBOHELP` when set.
3. On macOS, use GameMaker LTS 2026 first: `/Applications/GameMaker LTS 2026.app`, then `/Applications/GameMaker.app`.
4. On macOS, use `Contents/MacOS/arm64/RoboHelp` before `x86_64/RoboHelp`.
5. On Windows, use `C:\Program Files\GameMaker-LTS2026\RoboHelp`, then `C:\Program Files\GameMaker\RoboHelp`, then matching `C:\Program Files (x86)` paths.
6. Use local manual pages only. Do not browse the web unless the user explicitly asks.

## Offline Mirror Workflow

- `status` reports app, index, database, and IDE availability. It must not fetch pages.
- `audit` reports offline cache coverage, expected restricted misses, unexpected misses, stale crawl errors, and overview-listed functions missing from keyword lookup.
- `crawl --limit 5` performs a small IDE fetch test and creates/syncs the cache, but it does not make arbitrary `show <symbol>` calls available unless that page is among the first fetched pages.
- `crawl --all` fetches all indexed RoboHelp pages sequentially and stores HTML, stripped text, keywords, tags, errors, and FTS search data.
- `show <symbol-or-path>` reads from SQLite first and should work with the IDE closed for crawled pages. It accepts bare symbols, parenthesized symbols like `ds_list_add()`, and RoboHelp paths.
- `show --format raw <symbol-or-path>` prints the full stripped manual text for verbatim checks.
- `show --format json <symbol-or-path>` prints the parsed API card as JSON.
- `show --refresh <symbol-or-path>` and `refresh <symbol-or-path>` fetch from the IDE.

## Known Local Manual Behavior

- The bundled `RoboHelp/helpdocs_keywords.json` maps symbols like `ds_map_find_value` to manual page paths.
- Full article bodies are served by the running IDE, usually on `http://127.0.0.1:51290/`.
- The IDE server may return `404` to `HEAD` even when `GET` works. Always use GET for probes and page reads.
- Some IDE listeners accept TCP connections but close manual page requests; `doctor` reports only GET-probed ports as usable.
- Sandbox/network policy may block localhost fetches. If a fetch fails but the index/database is available, report that IDE access was unavailable instead of implying the page was read.

## Answering Pattern

When answering from the manual:

- Cite the local symbol/path consulted, for example `GameMaker_Language/GML_Reference/Data_Structures/DS_Maps/ds_map_find_value.htm`.
- Prefer the default `show` API card or `show --format json` for normal answers, then summarize the relevant manual facts in your own words.
- Use `show --format raw` only for verbatim manual wording checks.
- If the user asks about crash behavior, runtime errors, or edge cases not stated in the page, clearly separate manual facts from inference.
- If the database does not contain the page and the IDE is closed/unreachable, use `search` to identify likely pages and state that the page body is not available offline yet.

For implementation details and discovered URL behavior, see `references/local-manual.md`.

