# First-Run Setup

Use this only when `doctor`, `status`, `show`, or `search` says setup is needed. Normal manual lookups should use `show` and `search` without loading this page.

Default first-run flow for Codex:

1. Confirm Python 3 is installed.
2. Run `doctor`.
3. If the database is missing or empty, tell the user to open the GameMaker IDE, open any normal manual page from inside the IDE, and leave GameMaker open.
4. When the user confirms that the manual page is open, run the `crawl --all` command printed by `doctor`.
5. After the crawl finishes, answer with `show` and `search` from the local cache.

If Python is missing, stop setup and tell the user to install Python 3 before opening/crawling the GameMaker manual.

## Windows Setup

1. Confirm Python 3 is installed:

```powershell
python --version
py -3 --version
```

One of those commands should print Python 3.x. If neither works, install Python 3, open a new terminal, and rerun the check before continuing.

2. Open GameMaker.
3. Open any normal manual page from the IDE.
4. Leave GameMaker open.
5. From this skill directory, run:

```powershell
python scripts/gm_manual.py doctor
```

If `doctor` finds the manual index and a reachable manual server, build the offline cache. `doctor` prints a runnable next-step command and preserves explicit `--db` and `--robohelp` options when you used them:

```powershell
python scripts/gm_manual.py crawl --all
```

For a quick fetch test before the full crawl, run:

```powershell
python scripts/gm_manual.py crawl --limit 5
```

`crawl --limit 5` only fetches the first five indexed pages. It proves the local Windows manual server and cache writes work, but most symbols will still need `crawl --all` or a deliberate targeted refresh such as `python scripts/gm_manual.py show --refresh ds_list_add`.

After `crawl --all` finishes, use `show` and `search` normally. The IDE does not need to stay open for cached pages.

If Python was just installed and the current terminal does not know the `python` command yet, open a new terminal or run Python by its full path, for example:

```powershell
$env:LOCALAPPDATA\Programs\Python\Python313\python.exe scripts\gm_manual.py doctor
```

## Mac Setup

1. Confirm Python 3 is installed:

```bash
python3 --version
```

If this does not print Python 3.x, install Python 3 before continuing.

2. Open GameMaker.
3. Open any normal manual page from the IDE.
4. Leave GameMaker open.
5. From this skill directory, run:

```bash
python3 scripts/gm_manual.py doctor
```

If `doctor` finds the manual index and a reachable manual server, build the offline cache. `doctor` prints a runnable next-step command and preserves explicit `--db` and `--robohelp` options when you used them:

```bash
python3 scripts/gm_manual.py crawl --all
```

After the crawl finishes, use `show` and `search` normally. The IDE does not need to stay open for cached pages.

## Troubleshooting

- If no GameMaker app is found on Windows, install GameMaker in `C:\Program Files` or pass a RoboHelp path with `--robohelp C:\path\to\RoboHelp`.
- If no GameMaker app is found on macOS, install GameMaker in `/Applications` or pass a RoboHelp path with `--robohelp /path/to/RoboHelp`.
- If the Python command is missing, install Python 3, open a new terminal, and rerun the Python version check before running `doctor`.
- If the app is installed somewhere custom, set `GAMEMAKER_ROBOHELP=/path/to/RoboHelp`.
- If the manual server is unreachable, open a manual page inside GameMaker and rerun `doctor`.
- If a port is listed as unusable, ignore it; GameMaker can expose listeners that close manual page requests.
- If the cache is missing but the server is reachable, run `python scripts/gm_manual.py crawl --all` on Windows or `python3 scripts/gm_manual.py crawl --all` on macOS.
- If `show <symbol>` says the page is unavailable after `crawl --limit 5`, the limited crawl did not fetch that page; run `crawl --all` or use `show --refresh <symbol>` deliberately.
- If restricted console/platform pages fail, that can be expected. Use `audit --restricted` to list expected restricted misses separately from unexpected failures.

## Cache Location

Windows and macOS use the same default SQLite cache path. On Windows, `~` expands to your user profile directory. The default SQLite cache is:

```text
~/.codex/cache/gamemaker-manual/gamemaker-lts-2026.sqlite
```

Use `--db /path/to/cache.sqlite` to build or read a different cache.
