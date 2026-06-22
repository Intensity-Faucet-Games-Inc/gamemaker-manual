# GameMaker Manual Codex Skill

This repository ships a Codex skill and helper script for reading a local GameMaker LTS manual.

It does not include GameMaker manual content, scraped HTML pages, exported manual ZIP files, or a prebuilt SQLite cache. Each user builds their own local cache from their installed GameMaker IDE/manual server on first run.

## Requirements

- Codex with skill support
- GameMaker LTS 2026, or a compatible GameMaker install with RoboHelp manual indexes
- Python 3

Confirm Python before setup:

```bash
python3 --version
```

On Windows, use one of:

```powershell
python --version
py -3 --version
```

If Python is missing, install Python 3 and open a new terminal before continuing.

## Install

Copy this repository folder to your Codex skills directory as `gamemaker-manual`.

Typical locations:

- macOS: `~/.codex/skills/gamemaker-manual`
- Windows: `%USERPROFILE%\.codex\skills\gamemaker-manual`

## First Run

From the skill directory:

```bash
python3 scripts/gm_manual.py doctor
```

On Windows:

```powershell
python scripts/gm_manual.py doctor
```

If the cache is missing, open GameMaker, open any normal manual page from inside the IDE, leave GameMaker open, rerun `doctor`, then run the `crawl --all` command printed by `doctor`.

After the crawl finishes, Codex can use `show` and `search` from the local SQLite cache without the IDE being open.

## Useful Commands

```bash
python3 scripts/gm_manual.py status
python3 scripts/gm_manual.py search ds_list_add
python3 scripts/gm_manual.py show ds_list_add
python3 scripts/gm_manual.py audit
python3 scripts/gm_manual.py pitfalls
```

Use `python` instead of `python3` on systems where `python` is the installed Python 3 command.

## Content Boundary

The local cache is generated on the user's machine at:

```text
~/.codex/cache/gamemaker-manual/gamemaker-lts-2026.sqlite
```

Do not commit or share that cache. It contains locally crawled manual content from the user's installed GameMaker IDE.
