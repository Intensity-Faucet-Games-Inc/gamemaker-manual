# Local Manual Implementation Notes

GameMaker installs include RoboHelp indexes that map manual symbols and tags to article paths. Explicit recovery paths are checked first: pass `--robohelp /path/to/RoboHelp` or set `GAMEMAKER_ROBOHELP`.

On macOS, the expected default app bundle locations are:

- `/Applications/GameMaker LTS 2026.app`
- `/Applications/GameMaker.app`

Within each macOS app bundle, the helper checks:

- `Contents/MacOS/arm64/RoboHelp`
- `Contents/MacOS/x86_64/RoboHelp`

On Windows, the helper checks these install roots for a direct `RoboHelp` child:

- `C:\Program Files\GameMaker-LTS2026`
- `C:\Program Files\GameMaker`
- `C:\Program Files (x86)\GameMaker-LTS2026`
- `C:\Program Files (x86)\GameMaker`

A typical Windows GameMaker LTS 2026 install uses:

- `C:\Program Files\GameMaker-LTS2026\RoboHelp`
- `C:\ProgramData\GameMakerStudio2-LTS2026\Manual\GMS2-Robohelp-en.zip`
- `C:\ProgramData\GameMakerStudio2-LTS2026\Manual\manual_info.json`

Each RoboHelp directory is expected to contain:

- `helpdocs_keywords.json`
- `helpdocs_tags.json`

If GameMaker is installed elsewhere, pass `--robohelp /path/to/RoboHelp` before the command name, or set `GAMEMAKER_ROBOHELP=/path/to/RoboHelp`.

The running IDE serves article HTML on localhost. Use GET requests; HEAD can produce false failures. The helper probes known candidate ports and treats only ports that return a public manual page as usable.

The SQLite mirror stores:

- Manual pages with original HTML, stripped text, title, source URL, fetch time, and content hash.
- Keyword and tag index data copied from RoboHelp.
- Crawl errors for pages that could not be fetched.
- FTS5 search rows for fast offline lookup.

If the IDE is closed, localhost is blocked, or the server port changes, the index and database can still answer any page already crawled. Use `doctor` for setup guidance, and use `refresh` or `crawl --all` only when the IDE is deliberately open.

