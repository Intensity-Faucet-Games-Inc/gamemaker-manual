#!/usr/bin/env python3
"""Search, crawl, and read the local/offline GameMaker manual."""

from __future__ import annotations

import argparse
import hashlib
import html
import http.client
import json
import os
import plistlib
import re
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


MAC_APP_CANDIDATES = [
    Path("/Applications/GameMaker LTS 2026.app"),
    Path("/Applications/GameMaker.app"),
]
MAC_ARCH_CANDIDATES = ["arm64", "x86_64"]
WINDOWS_APP_CANDIDATES = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "GameMaker-LTS2026",
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "GameMaker",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "GameMaker-LTS2026",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "GameMaker",
]
DEFAULT_PORTS = [51290]
MANUAL_PORTS_ENV = "GAMEMAKER_MANUAL_PORTS"
ROBOHELP_ENV = "GAMEMAKER_ROBOHELP"
KNOWN_TEST_SYMBOL = "ds_map_find_value"
KNOWN_TEST_PATH = "GameMaker_Language/GML_Reference/Data_Structures/DS_Maps/ds_map_find_value"
DEFAULT_DB = Path.home() / ".codex" / "cache" / "gamemaker-manual" / "gamemaker-lts-2026.sqlite"
SCHEMA_VERSION = 1
SCRIPT_PATH = Path(__file__).resolve()
SKILL_DIR = SCRIPT_PATH.parents[1]

RESTRICTED_PATH_PATTERNS = [
    "UWP_And_XBox_Live",
    "XBox",
    "Xbox",
    "PlayStation",
    "Playstation",
    "PSN",
    "Nintendo",
    "Switch",
]


@dataclass(frozen=True)
class ManualIndex:
    app: Path
    app_version: str
    robohelp: Path
    keywords: dict[str, str]
    tags: dict[str, str]


class FetchError(Exception):
    """Raised when a manual page cannot be fetched from the local IDE."""


class ManualHTMLParser(HTMLParser):
    block_tags = {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "caption",
        "div",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "li",
        "p",
        "pre",
        "section",
        "table",
        "tr",
    }
    skip_tags = {"script", "style", "noscript"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.skip_tags:
            self.skip_depth += 1
        if self.skip_depth == 0 and tag in self.block_tags:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.skip_tags and self.skip_depth:
            self.skip_depth -= 1
        if self.skip_depth == 0 and tag in self.block_tags:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth == 0:
            self.parts.append(data)

    def text(self) -> str:
        raw = html.unescape("".join(self.parts)).replace("\xa0", " ")
        lines = []
        for line in raw.splitlines():
            clean = re.sub(r"[ \t]+", " ", line).strip()
            if clean:
                lines.append(clean)
        return "\n".join(dedupe_adjacent(lines))


class ManualCardHTMLParser(HTMLParser):
    skip_tags = {"script", "style", "noscript"}
    block_tags = {
        "blockquote",
        "br",
        "caption",
        "dd",
        "div",
        "dt",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "li",
        "p",
        "pre",
        "section",
        "td",
        "th",
        "tr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.events: list[dict[str, Any]] = []
        self.skip_depth = 0
        self.heading_level: int | None = None
        self.heading_parts: list[str] = []
        self.paragraph_class: str | None = None
        self.paragraph_parts: list[str] = []
        self.table_depth = 0
        self.row_depth = 0
        self.cell_tag: str | None = None
        self.cell_parts: list[str] = []
        self.current_row: list[str] = []
        self.current_table: list[list[str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {key: value or "" for key, value in attrs}
        if tag in self.skip_tags:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.heading_level = int(tag[1])
            self.heading_parts = []
        elif tag == "p":
            self.paragraph_class = attr_map.get("class", "")
            self.paragraph_parts = []
        elif tag == "table":
            self.table_depth += 1
            if self.table_depth == 1:
                self.current_table = []
        elif tag == "tr" and self.table_depth:
            self.row_depth += 1
            self.current_row = []
        elif tag in {"td", "th"} and self.table_depth:
            self.cell_tag = tag
            self.cell_parts = []
        elif tag == "br":
            self._append_text("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.skip_tags:
            if self.skip_depth:
                self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and self.heading_level is not None:
            text = normalize_text(" ".join(self.heading_parts))
            if text:
                self.events.append({"kind": "heading", "level": self.heading_level, "text": text})
            self.heading_level = None
            self.heading_parts = []
        elif tag == "p" and self.paragraph_class is not None:
            is_code = "code" in self.paragraph_class.split()
            text = normalize_code("".join(self.paragraph_parts)) if is_code else normalize_text("".join(self.paragraph_parts))
            if text:
                self.events.append({"kind": "code" if is_code else "paragraph", "text": text})
            self.paragraph_class = None
            self.paragraph_parts = []
        elif tag in {"td", "th"} and self.cell_tag is not None:
            text = normalize_text("".join(self.cell_parts))
            self.current_row.append(text)
            self.cell_tag = None
            self.cell_parts = []
        elif tag == "tr" and self.row_depth:
            if any(cell for cell in self.current_row):
                self.current_table.append(self.current_row)
            self.row_depth -= 1
            self.current_row = []
        elif tag == "table" and self.table_depth:
            if self.table_depth == 1 and self.current_table:
                self.events.append({"kind": "table", "rows": self.current_table})
            self.table_depth -= 1
            if self.table_depth == 0:
                self.current_table = []

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        self._append_text(data)

    def _append_text(self, data: str) -> None:
        if self.cell_tag is not None:
            self.cell_parts.append(data)
        elif self.paragraph_class is not None:
            self.paragraph_parts.append(data)
        elif self.heading_level is not None:
            self.heading_parts.append(data)


class TitleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_title = False
        self.in_h1 = False
        self.title_parts: list[str] = []
        self.h1_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self.in_title = True
        elif tag == "h1":
            self.in_h1 = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        elif tag == "h1":
            self.in_h1 = False

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
        if self.in_h1:
            self.h1_parts.append(data)

    def title(self) -> str:
        h1 = normalize_text(" ".join(self.h1_parts))
        if h1:
            return h1
        return normalize_text(" ".join(self.title_parts))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(value).replace("\xa0", " ")).strip()


def normalize_code(value: str) -> str:
    raw = html.unescape(value).replace("\xa0", " ")
    if "\n" not in raw:
        return normalize_text(raw)
    lines = []
    for line in raw.splitlines():
        clean = re.sub(r"[ \t]+", " ", line).strip()
        if clean:
            lines.append(clean)
    return "\n".join(lines)


def dedupe_adjacent(lines: Iterable[str]) -> Iterable[str]:
    previous = None
    for line in lines:
        if line != previous:
            yield line
        previous = line


def load_json(path: Path) -> dict[str, str]:
    with path.open("r", encoding="utf-8-sig") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path} did not contain a JSON object")
    return {str(key): strip_suffix(str(value)) for key, value in data.items()}


def app_version(app: Path) -> str:
    windows_version = app / "version.txt"
    try:
        value = windows_version.read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    if value:
        return value

    info = app / "Contents" / "Info.plist"
    try:
        with info.open("rb") as handle:
            data = plistlib.load(handle)
    except Exception:
        try:
            result = subprocess.run(
                ["plutil", "-extract", "CFBundleShortVersionString", "raw", "-o", "-", str(info)],
                check=False,
                capture_output=True,
                text=True,
                timeout=2,
            )
        except (OSError, subprocess.SubprocessError):
            return "unknown"
        value = result.stdout.strip()
        return value or "unknown"
    version = data.get("CFBundleShortVersionString") or data.get("CFBundleVersion")
    return str(version or "unknown")


def robohelp_override_path(cli_path: Path | None) -> Path | None:
    if cli_path is not None:
        return cli_path.expanduser()
    value = os.environ.get(ROBOHELP_ENV)
    if value:
        return Path(value).expanduser()
    return None


def robohelp_candidates_from_override(path: Path) -> list[tuple[Path, Path]]:
    if path.name == "RoboHelp":
        return [(path, infer_app_path(path))]
    if path.suffix == ".app":
        return [
            (path / "Contents" / "MacOS" / arch / "RoboHelp", path)
            for arch in MAC_ARCH_CANDIDATES
        ]
    return [(path, infer_app_path(path)), (path / "RoboHelp", path)]


def infer_app_path(robohelp: Path) -> Path:
    for parent in robohelp.parents:
        if parent.suffix == ".app":
            return parent
    if robohelp.name == "RoboHelp":
        return robohelp.parent
    return robohelp


def manual_index_from_robohelp(robohelp: Path, app: Path) -> ManualIndex | None:
    keywords_path = robohelp / "helpdocs_keywords.json"
    tags_path = robohelp / "helpdocs_tags.json"
    if not keywords_path.exists() or not tags_path.exists():
        return None
    return ManualIndex(
        app=app,
        app_version=app_version(app),
        robohelp=robohelp,
        keywords=load_json(keywords_path),
        tags=load_json(tags_path),
    )


def discover_indexes(robohelp_path: Path | None = None) -> list[ManualIndex]:
    indexes: list[ManualIndex] = []
    override = robohelp_override_path(robohelp_path)
    if override is not None:
        for robohelp, app in robohelp_candidates_from_override(override):
            index = manual_index_from_robohelp(robohelp, app)
            if index is not None:
                indexes.append(index)
        return indexes

    for app in MAC_APP_CANDIDATES:
        for arch in MAC_ARCH_CANDIDATES:
            robohelp = app / "Contents" / "MacOS" / arch / "RoboHelp"
            index = manual_index_from_robohelp(robohelp, app)
            if index is not None:
                indexes.append(index)

    for app in WINDOWS_APP_CANDIDATES:
        robohelp = app / "RoboHelp"
        index = manual_index_from_robohelp(robohelp, app)
        if index is not None:
            indexes.append(index)
    return indexes


def app_candidate_sections() -> list[tuple[str, list[Path]]]:
    if os.name == "nt":
        return [("Windows app candidates", WINDOWS_APP_CANDIDATES)]
    if sys.platform == "darwin":
        return [("macOS app candidates", MAC_APP_CANDIDATES)]
    return [
        ("macOS app candidates", MAC_APP_CANDIDATES),
        ("Windows app candidates", WINDOWS_APP_CANDIDATES),
    ]


def best_index(robohelp_path: Path | None = None) -> ManualIndex:
    indexes = discover_indexes(robohelp_path)
    if not indexes:
        raise SystemExit(
            "No GameMaker RoboHelp indexes found. Run doctor for setup guidance, "
            f"or pass --robohelp /path/to/RoboHelp, or set {ROBOHELP_ENV}."
        )
    return indexes[0]


def python_command() -> str:
    return sys.executable or ("python" if os.name == "nt" else "python3")


def quote_command_arg(value: str) -> str:
    if not re.search(r"\s", value):
        return value
    if os.name == "nt":
        return '"' + value.replace('"', '\\"') + '"'
    return "'" + value.replace("'", "'\"'\"'") + "'"


def helper_command(args: argparse.Namespace | None = None) -> str:
    try:
        script_path = SCRIPT_PATH.relative_to(Path.cwd())
    except ValueError:
        script_path = SCRIPT_PATH
    parts = [python_command(), quote_command_arg(str(script_path))]
    if args is not None:
        db_path = getattr(args, "db", DEFAULT_DB).expanduser()
        if db_path != DEFAULT_DB.expanduser():
            parts.extend(["--db", quote_command_arg(str(db_path))])
        robohelp = getattr(args, "robohelp", None)
        if robohelp is not None:
            parts.extend(["--robohelp", quote_command_arg(str(robohelp))])
    return " ".join(parts)


def first_run_crawl_command(args: argparse.Namespace | None = None) -> str:
    return f"{helper_command(args)} crawl --all"


def print_first_run_setup(args: argparse.Namespace | None, *, manual_server_ready: bool) -> None:
    print("first-run setup:")
    print("- Python 3 is required; this helper is already running with: " + quote_command_arg(python_command()))
    print("- Open the GameMaker IDE.")
    print("- Open any normal manual page from inside the IDE.")
    print("- Leave GameMaker open while the crawl runs.")
    if manual_server_ready:
        print(f"- Manual server is reachable now; run: {first_run_crawl_command(args)}")
    else:
        print("- After the manual page is open, rerun doctor; Codex should then run the crawl command it prints.")


def candidate_ports() -> list[int]:
    ports = list(DEFAULT_PORTS)
    for value in re.split(r"[,:\s]+", os.environ.get(MANUAL_PORTS_ENV, "")):
        if not value:
            continue
        try:
            port = int(value)
        except ValueError:
            continue
        if port not in ports:
            ports.append(port)
    return ports


def strip_suffix(path: str) -> str:
    return path.strip().lstrip("/").removesuffix(".html").removesuffix(".htm")


def normalize_query(query: str) -> str:
    clean = query.strip()
    if "/" in clean or clean.endswith((".htm", ".html")):
        return strip_suffix(clean)
    clean = re.sub(r"\s+", "", clean)
    while clean.endswith("()"):
        clean = clean[:-2]
    return clean


def url_path(manual_path: str) -> str:
    return quote(strip_suffix(manual_path) + ".htm", safe="/")


def crawl_paths(index: ManualIndex) -> list[str]:
    paths = {strip_suffix(path) for path in index.keywords.values()}
    paths.update(strip_suffix(path) for path in index.tags.keys())
    return sorted(path for path in paths if path)


def is_restricted_path(manual_path: str) -> bool:
    lower_path = manual_path.lower()
    return any(pattern.lower() in lower_path for pattern in RESTRICTED_PATH_PATTERNS)


def probe_manual_port(port: int, manual_path: str = KNOWN_TEST_PATH) -> tuple[bool, str]:
    url = f"http://127.0.0.1:{port}/{url_path(manual_path)}"
    request = Request(url, headers={"User-Agent": "codex-gamemaker-manual/2.0"})
    try:
        with urlopen(request, timeout=3) as response:
            body = response.read(128)
        if body.strip():
            return True, "OK"
        return False, "empty response"
    except HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except URLError as exc:
        return False, str(exc.reason)
    except TimeoutError:
        return False, "timed out"
    except (http.client.HTTPException, OSError) as exc:
        return False, str(exc)


def usable_manual_ports(manual_path: str = KNOWN_TEST_PATH) -> list[int]:
    usable: list[int] = []
    for port in candidate_ports():
        ok, _ = probe_manual_port(port, manual_path)
        if ok:
            usable.append(port)
    return usable


def fetch_manual_path(manual_path: str, ports: Iterable[int]) -> tuple[str, str]:
    last_error = "no ports tried"
    encoded = url_path(manual_path)
    for port in ports:
        url = f"http://127.0.0.1:{port}/{encoded}"
        request = Request(url, headers={"User-Agent": "codex-gamemaker-manual/2.0"})
        try:
            with urlopen(request, timeout=4) as response:
                body = response.read().decode("utf-8", errors="replace")
            if body.strip():
                return url, body
            last_error = f"{url}: empty response"
        except HTTPError as exc:
            last_error = f"{url}: HTTP {exc.code}"
        except URLError as exc:
            last_error = f"{url}: {exc.reason}"
        except TimeoutError:
            last_error = f"{url}: timed out"
        except (http.client.HTTPException, OSError) as exc:
            last_error = f"{url}: {exc}"
    raise FetchError(last_error)


def html_to_text(source: str) -> str:
    parser = ManualHTMLParser()
    parser.feed(source)
    return parser.text()


def html_title(source: str, fallback: str) -> str:
    parser = TitleParser()
    parser.feed(source)
    return parser.title() or Path(fallback).name


def connect_db(db_path: Path, *, write: bool = False) -> sqlite3.Connection:
    db_path = db_path.expanduser()
    if write:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(db_path)
    else:
        uri = "file:" + quote(str(db_path), safe="/:") + "?mode=ro&immutable=1"
        con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    if write:
        con.execute("PRAGMA journal_mode=WAL")
    else:
        con.execute("PRAGMA query_only=ON")
    con.execute("PRAGMA foreign_keys=ON")
    return con


def ensure_schema(con: sqlite3.Connection) -> None:
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS pages (
            path TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            text TEXT NOT NULL,
            html TEXT NOT NULL,
            source_url TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            content_hash TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS keywords (
            keyword TEXT NOT NULL,
            path TEXT NOT NULL,
            PRIMARY KEY (keyword, path)
        );
        CREATE INDEX IF NOT EXISTS idx_keywords_keyword ON keywords(keyword);
        CREATE INDEX IF NOT EXISTS idx_keywords_path ON keywords(path);
        CREATE TABLE IF NOT EXISTS tags (
            path TEXT PRIMARY KEY,
            tags TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS crawl_errors (
            path TEXT PRIMARY KEY,
            error TEXT NOT NULL,
            source_url TEXT,
            occurred_at TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts
            USING fts5(path UNINDEXED, title, text);
        """
    )
    set_metadata(con, "schema_version", str(SCHEMA_VERSION))


def set_metadata(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute(
        "INSERT INTO metadata(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def get_metadata(con: sqlite3.Connection) -> dict[str, str]:
    return {row["key"]: row["value"] for row in con.execute("SELECT key, value FROM metadata")}


def sync_index(con: sqlite3.Connection, index: ManualIndex) -> None:
    ensure_schema(con)
    with con:
        con.execute("DELETE FROM keywords")
        con.execute("DELETE FROM tags")
        con.executemany(
            "INSERT OR IGNORE INTO keywords(keyword, path) VALUES (?, ?)",
            ((keyword, strip_suffix(path)) for keyword, path in index.keywords.items()),
        )
        con.executemany(
            "INSERT OR REPLACE INTO tags(path, tags) VALUES (?, ?)",
            ((strip_suffix(path), tags) for path, tags in index.tags.items()),
        )
        set_metadata(con, "app_path", str(index.app))
        set_metadata(con, "app_version", index.app_version)
        set_metadata(con, "robohelp_path", str(index.robohelp))
        set_metadata(con, "index_synced_at", now_iso())


def upsert_page(con: sqlite3.Connection, manual_path: str, source_url: str, source_html: str) -> None:
    path = strip_suffix(manual_path)
    text = html_to_text(source_html)
    title = html_title(source_html, path)
    content_hash = hashlib.sha256(source_html.encode("utf-8", errors="replace")).hexdigest()
    fetched_at = now_iso()
    with con:
        con.execute(
            "INSERT INTO pages(path, title, text, html, source_url, fetched_at, content_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(path) DO UPDATE SET "
            "title = excluded.title, text = excluded.text, html = excluded.html, "
            "source_url = excluded.source_url, fetched_at = excluded.fetched_at, "
            "content_hash = excluded.content_hash",
            (path, title, text, source_html, source_url, fetched_at, content_hash),
        )
        con.execute("DELETE FROM pages_fts WHERE path = ?", (path,))
        con.execute(
            "INSERT INTO pages_fts(path, title, text) VALUES (?, ?, ?)",
            (path, title, text),
        )
        con.execute("DELETE FROM crawl_errors WHERE path = ?", (path,))


def record_error(con: sqlite3.Connection, manual_path: str, error: str) -> None:
    with con:
        con.execute(
            "INSERT INTO crawl_errors(path, error, source_url, occurred_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(path) DO UPDATE SET "
            "error = excluded.error, source_url = excluded.source_url, occurred_at = excluded.occurred_at",
            (strip_suffix(manual_path), error, None, now_iso()),
        )


def db_counts(con: sqlite3.Connection) -> dict[str, int]:
    names = ["pages", "keywords", "tags", "crawl_errors"]
    return {
        name: int(con.execute(f"SELECT COUNT(*) AS c FROM {name}").fetchone()["c"])
        for name in names
    }


def db_page(con: sqlite3.Connection, manual_path: str) -> sqlite3.Row | None:
    return con.execute(
        "SELECT path, title, text, html, source_url, fetched_at, content_hash FROM pages WHERE path = ?",
        (strip_suffix(manual_path),),
    ).fetchone()


def resolve_path(index: ManualIndex | None, con: sqlite3.Connection | None, query: str) -> str:
    query = normalize_query(query)
    if not query:
        raise SystemExit("Expected a symbol or manual path.")

    if query.endswith((".htm", ".html")) or "/" in query:
        return strip_suffix(query)

    lower_query = query.lower()
    if index is not None:
        lower_map = {keyword.lower(): path for keyword, path in index.keywords.items()}
        if lower_query in lower_map:
            return strip_suffix(lower_map[lower_query])
        matches = search_index(index, query, limit=1)
        if matches:
            return strip_suffix(matches[0][2])

    if con is not None:
        row = con.execute(
            "SELECT path FROM keywords WHERE lower(keyword) = lower(?) ORDER BY path LIMIT 1",
            (query,),
        ).fetchone()
        if row:
            return strip_suffix(row["path"])
        row = con.execute(
            "SELECT path FROM pages WHERE lower(title) = lower(?) OR path LIKE ? ORDER BY path LIMIT 1",
            (query, f"%{query}%"),
        ).fetchone()
        if row:
            return strip_suffix(row["path"])

    raise SystemExit(f"No manual keyword or path matched: {query}")


def search_index(index: ManualIndex, query: str, limit: int) -> list[tuple[int, str, str, str]]:
    normalized = normalize_query(query)
    terms = [term for term in re.split(r"[^A-Za-z0-9_]+", normalized.lower().strip()) if term]
    if not terms:
        return []

    rows: list[tuple[int, str, str, str]] = []
    for keyword, path in index.keywords.items():
        clean_path = strip_suffix(path)
        keyword_l = keyword.lower()
        path_l = clean_path.lower()
        tag_text = index.tags.get(clean_path + ".htm", "") or index.tags.get(clean_path, "")
        tag_l = tag_text.lower()
        haystack = " ".join([keyword_l, path_l, tag_l])
        if not all(term in haystack for term in terms):
            continue

        score = 0
        if normalized.lower() == keyword_l:
            score += 100
        if normalized.lower() in keyword_l:
            score += 40
        if normalized.lower() in path_l:
            score += 20
        if normalized.lower() in tag_l:
            score += 10
        score += max(0, 30 - len(keyword))
        rows.append((score, keyword, clean_path, tag_text))

    return sorted(rows, key=lambda row: (-row[0], row[1].lower(), row[2]))[:limit]


def fts_query(query: str) -> str:
    terms = [term for term in re.split(r"[^A-Za-z0-9_]+", query) if term]
    if not terms:
        return f'"{query.replace("\"", "\"\"")}"'
    return " OR ".join(f'"{term.replace("\"", "\"\"")}"' for term in terms)


def search_db(con: sqlite3.Connection, query: str, limit: int) -> list[sqlite3.Row]:
    query = normalize_query(query)
    sql = """
        SELECT path, title, snippet(pages_fts, 2, '[', ']', ' ... ', 18) AS snippet, rank
        FROM pages_fts
        WHERE pages_fts MATCH ?
        ORDER BY rank
        LIMIT ?
    """
    try:
        return list(con.execute(sql, (fts_query(query), limit)))
    except sqlite3.OperationalError:
        return list(
            con.execute(
                "SELECT path, title, substr(text, 1, 240) AS snippet, 0 AS rank "
                "FROM pages WHERE title LIKE ? OR text LIKE ? OR path LIKE ? ORDER BY path LIMIT ?",
                (f"%{query}%", f"%{query}%", f"%{query}%", limit),
            )
        )


def print_page(row: sqlite3.Row, source_label: str = "sqlite") -> None:
    print(f"Source: {source_label}")
    print(f"Path: {row['path']}.htm")
    print(f"Title: {row['title']}")
    print(f"Fetched: {row['fetched_at']}")
    print("")
    print(row["text"])


def page_card(row: sqlite3.Row, source_label: str = "sqlite") -> dict[str, Any]:
    parsed = parse_page_html(row["html"]) if row["html"] else {}
    card = {
        "title": row["title"],
        "path": f"{row['path']}.htm",
        "source": source_label,
        "fetched": row["fetched_at"],
        "summary": parsed.get("summary", ""),
        "syntax": parsed.get("syntax", ""),
        "arguments": parsed.get("arguments", []),
        "returns": parsed.get("returns", ""),
        "notes": parsed.get("notes", []),
        "example": parsed.get("example", ""),
        "example_text": parsed.get("example_text", ""),
    }
    fill_card_from_text(card, row["text"])
    return card


def parse_page_html(source: str) -> dict[str, Any]:
    parser = ManualCardHTMLParser()
    parser.feed(source)
    events = parser.events
    card: dict[str, Any] = {"notes": [], "arguments": []}

    summary_parts: list[str] = []
    for event in events:
        if event["kind"] == "heading" and event["text"].rstrip(":").lower() == "syntax":
            break
        if event["kind"] != "paragraph":
            continue
        text = event["text"]
        if text.startswith(("Back:", "Next:", "ÃƒÆ’Ã†â€™Ãƒâ€ Ã¢â‚¬â„¢ÃƒÆ’Ã‚Â¢ÃƒÂ¢Ã¢â‚¬Å¡Ã‚Â¬Ãƒâ€¦Ã‚Â¡ÃƒÆ’Ã†â€™ÃƒÂ¢Ã¢â€šÂ¬Ã…Â¡ÃƒÆ’Ã¢â‚¬Å¡Ãƒâ€šÃ‚Â© Copyright")):
            break
        if text.startswith(("NOTE ", "WARNING ", "IMPORTANT ")):
            card["notes"].append(text)
            continue
        summary_parts.append(text)
        if len(summary_parts) >= 2:
            break
    if summary_parts:
        card["summary"] = " ".join(summary_parts)

    for i, event in enumerate(events):
        if event["kind"] != "heading":
            continue
        label = event["text"].rstrip(":").lower()
        if label == "syntax":
            card["syntax"] = first_event_text(events[i + 1 :], {"code", "paragraph"})
            table = first_table(events[i + 1 :])
            if table:
                card["arguments"] = parse_argument_table(table)
        elif label == "returns":
            card["returns"] = first_event_text(events[i + 1 :], {"code", "paragraph"})
        elif label.startswith("example") and not card.get("example"):
            card["example"] = first_event_text(events[i + 1 :], {"code", "paragraph"})
            card["example_text"] = following_paragraph_text(events[i + 1 :])

    for event in events:
        if event["kind"] == "paragraph" and event["text"].startswith(("NOTE ", "WARNING ", "IMPORTANT ")):
            if event["text"] not in card["notes"]:
                card["notes"].append(event["text"])

    return card


def first_event_text(events: list[dict[str, Any]], kinds: set[str]) -> str:
    for event in events:
        if event["kind"] == "heading":
            return ""
        if event["kind"] in kinds:
            return event["text"]
    return ""


def following_paragraph_text(events: list[dict[str, Any]]) -> str:
    seen_example = False
    parts: list[str] = []
    for event in events:
        if event["kind"] == "heading":
            break
        if event["kind"] == "code":
            seen_example = True
            continue
        if seen_example and event["kind"] == "paragraph":
            text = event["text"]
            if text.startswith(("Back:", "Next:", "ÃƒÆ’Ã†â€™Ãƒâ€ Ã¢â‚¬â„¢ÃƒÆ’Ã‚Â¢ÃƒÂ¢Ã¢â‚¬Å¡Ã‚Â¬Ãƒâ€¦Ã‚Â¡ÃƒÆ’Ã†â€™ÃƒÂ¢Ã¢â€šÂ¬Ã…Â¡ÃƒÆ’Ã¢â‚¬Å¡Ãƒâ€šÃ‚Â© Copyright")):
                break
            parts.append(text)
    return " ".join(parts)


def first_table(events: list[dict[str, Any]]) -> list[list[str]]:
    for event in events:
        if event["kind"] == "heading":
            return []
        if event["kind"] == "table":
            return event["rows"]
    return []


def parse_argument_table(rows: list[list[str]]) -> list[dict[str, str]]:
    if not rows:
        return []
    header = [cell.lower() for cell in rows[0]]
    if "argument" not in header or "type" not in header or "description" not in header:
        return []
    argument_i = header.index("argument")
    type_i = header.index("type")
    description_i = header.index("description")
    arguments = []
    for row in rows[1:]:
        if len(row) <= max(argument_i, type_i, description_i):
            continue
        name = row[argument_i]
        if not name:
            continue
        arguments.append(
            {
                "name": name,
                "type": row[type_i],
                "description": row[description_i],
            }
        )
    return arguments


def fill_card_from_text(card: dict[str, Any], text: str) -> None:
    lines = text.splitlines()
    if not card.get("summary"):
        summary = text_section(lines, None, {"Syntax:"})
        summary = [
            line
            for line in summary
            if line
            and line != card["title"]
            and line != "Click here to see this page in full context"
            and not line.startswith(("NOTE ", "WARNING ", "IMPORTANT "))
        ]
        if summary:
            card["summary"] = " ".join(summary[:2])
    if not card.get("syntax"):
        card["syntax"] = first_after_marker(lines, "Syntax:")
    if not card.get("returns"):
        card["returns"] = first_after_marker(lines, "Returns:")
    if not card.get("example"):
        card["example"] = first_after_marker(lines, "Example:")
    if not card.get("notes"):
        card["notes"] = [line for line in lines if line.startswith(("NOTE ", "WARNING ", "IMPORTANT "))]


def text_section(lines: list[str], start: str | None, end_markers: set[str]) -> list[str]:
    in_section = start is None
    section: list[str] = []
    for line in lines:
        if not in_section:
            if line == start:
                in_section = True
            continue
        elif line in end_markers:
            break
        else:
            section.append(line)
    return section


def first_after_marker(lines: list[str], marker: str) -> str:
    for i, line in enumerate(lines):
        if line == marker:
            for candidate in lines[i + 1 :]:
                if candidate:
                    return candidate
            return ""
    return ""


def print_card(card: dict[str, Any]) -> None:
    print(card["title"])
    print(f"Path: {card['path']}")
    print(f"Source: {card['source']}")
    print(f"Fetched: {card['fetched']}")
    if card.get("summary"):
        print("")
        print(card["summary"])
    if card.get("syntax"):
        print("")
        print("Syntax:")
        print(card["syntax"])
    if card.get("arguments"):
        print("")
        print("Arguments:")
        for argument in card["arguments"]:
            description = argument["description"]
            type_text = argument["type"]
            print(f"- {argument['name']} ({type_text}): {description}")
    if card.get("returns"):
        print("")
        print(f"Returns: {card['returns']}")
    if card.get("notes"):
        print("")
        print("Notes:")
        for note in card["notes"]:
            print(f"- {note}")
    if card.get("example"):
        print("")
        print("Example:")
        print(card["example"])
    if card.get("example_text"):
        print("")
        print(card["example_text"])


def print_page_format(row: sqlite3.Row, source_label: str, output_format: str) -> None:
    if output_format == "raw":
        print_page(row, source_label=source_label)
        return
    card = page_card(row, source_label=source_label)
    if output_format == "json":
        print(json.dumps(card, indent=2, ensure_ascii=False))
    else:
        print_card(card)


def cmd_status(args: argparse.Namespace) -> int:
    indexes = discover_indexes(args.robohelp)
    print("GameMaker manual status")
    print("")
    override = robohelp_override_path(args.robohelp)
    if override is not None:
        print(f"robohelp override: {override}")
        print("")
    for heading, candidates in app_candidate_sections():
        print(f"{heading}:")
        for app in candidates:
            print(f"app {'OK' if app.exists() else 'missing'}: {app}")
    print("")

    if indexes:
        for index in indexes:
            print(f"index OK: {index.robohelp}")
            print(f"  app version: {index.app_version}")
            print(f"  keywords: {len(index.keywords)}")
            print(f"  tags: {len(index.tags)}")
            print(f"  unique pages: {len(crawl_paths(index))}")
    else:
        print("No RoboHelp indexes found.")

    print("")
    print("candidate fetch ports: " + ", ".join(str(port) for port in candidate_ports()))
    print("manual server probe: not run (use doctor)")

    db_path = args.db.expanduser()
    print("")
    print(f"database: {db_path}")
    if not db_path.exists():
        print("database status: missing")
        if indexes:
            print("")
            print_first_run_setup(args, manual_server_ready=False)
        return 0 if indexes else 1

    try:
        con = connect_db(db_path)
        counts = db_counts(con)
        metadata = get_metadata(con)
    except sqlite3.Error as exc:
        print(f"database status: unreadable ({exc})")
        return 2
    print("database status: OK")
    for name in ["pages", "keywords", "tags", "crawl_errors"]:
        print(f"  {name}: {counts[name]}")
    if metadata:
        print("metadata:")
        for key in sorted(metadata):
            print(f"  {key}: {metadata[key]}")
    return 0 if indexes else 1


def cmd_doctor(args: argparse.Namespace) -> int:
    indexes = discover_indexes(args.robohelp)
    override = robohelp_override_path(args.robohelp)
    db_path = args.db.expanduser()

    print("GameMaker manual doctor")
    print("")
    if override is not None:
        print(f"RoboHelp override: {override}")
        if not override.exists():
            print("RoboHelp override status: missing")
    else:
        print(f"RoboHelp override: none (set {ROBOHELP_ENV} or pass --robohelp if needed)")

    for heading, candidates in app_candidate_sections():
        print("")
        print(f"{heading}:")
        for app in candidates:
            print(f"- {'OK' if app.exists() else 'missing'}: {app}")

    print("")
    if indexes:
        print("manual indexes:")
        for index in indexes:
            print(f"- OK: {index.robohelp}")
            print(f"  app version: {index.app_version}")
            print(f"  keywords: {len(index.keywords)}")
            print(f"  tags: {len(index.tags)}")
            print(f"  unique pages: {len(crawl_paths(index))}")
    else:
        print("manual indexes: none found")

    print("")
    print("manual server probes:")
    usable_ports: list[int] = []
    for port in candidate_ports():
        ok, detail = probe_manual_port(port)
        status = "OK" if ok else "unusable"
        print(f"- {port}: {status} ({detail})")
        if ok:
            usable_ports.append(port)

    print("")
    print(f"database: {db_path}")
    db_ready = False
    if not db_path.exists():
        print("database status: missing")
    else:
        try:
            con = connect_db(db_path)
            counts = db_counts(con)
            db_ready = counts["pages"] > 0
            print("database status: OK")
            for name in ["pages", "keywords", "tags", "crawl_errors"]:
                print(f"  {name}: {counts[name]}")
        except sqlite3.Error as exc:
            print(f"database status: unreadable ({exc})")

    print("")
    print("next steps:")
    helper_cmd = helper_command(args)
    if not indexes:
        print("- Install/open GameMaker, or pass --robohelp /path/to/RoboHelp.")
        print("- For setup details, read references/setup.md.")
        return 1
    if not db_ready and usable_ports:
        print("- Manual server is reachable and the offline cache is missing or empty.")
        print_first_run_setup(args, manual_server_ready=True)
        print("- Then use show/search normally.")
        return 2
    if not db_ready:
        print_first_run_setup(args, manual_server_ready=False)
        print("- For setup details, read references/setup.md.")
        return 2
    if usable_ports:
        print("- Offline cache is ready; use show/search normally.")
        print("- Manual server is reachable for refresh/crawl if needed.")
    else:
        print("- Offline cache is ready; use show/search normally.")
        print("- Open GameMaker and a manual page only when you need refresh/crawl.")
    return 0


def overview_identifiers_missing_from_keywords(con: sqlite3.Connection, index: ManualIndex) -> list[dict[str, str]]:
    keyword_names = {keyword.lower() for keyword in index.keywords}
    identifier = re.compile(r"^[a-z][a-z0-9_]*$")
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in con.execute("SELECT path, title, text FROM pages WHERE text LIKE '%Function Reference%'"):
        lines = row["text"].splitlines()
        try:
            start = lines.index("Function Reference") + 1
        except ValueError:
            continue
        for line in lines[start:]:
            name = line.strip()
            if name.startswith(("Back:", "Next:", "ÃƒÆ’Ã†â€™Ãƒâ€ Ã¢â‚¬â„¢ÃƒÆ’Ã‚Â¢ÃƒÂ¢Ã¢â‚¬Å¡Ã‚Â¬Ãƒâ€¦Ã‚Â¡ÃƒÆ’Ã†â€™ÃƒÂ¢Ã¢â€šÂ¬Ã…Â¡ÃƒÆ’Ã¢â‚¬Å¡Ãƒâ€šÃ‚Â© Copyright")):
                break
            if not identifier.match(name) or "_" not in name:
                continue
            if name.lower() in keyword_names or name in seen:
                continue
            seen.add(name)
            rows.append(
                {
                    "name": name,
                    "overview_path": row["path"],
                    "overview_title": row["title"],
                }
            )
    return sorted(rows, key=lambda item: item["name"].lower())


def cmd_audit(args: argparse.Namespace) -> int:
    indexes = discover_indexes(args.robohelp)
    index = indexes[0] if indexes else None
    db_path = args.db.expanduser()

    print("GameMaker manual audit")
    print("")
    if index is None:
        print("index status: missing")
        return 1
    print(f"index: {index.robohelp}")
    indexed_paths = set(crawl_paths(index))
    print(f"indexed pages: {len(indexed_paths)}")

    if not db_path.exists():
        print(f"database: {db_path}")
        print("database status: missing")
        return 2

    try:
        con = connect_db(db_path)
        page_paths = {row["path"] for row in con.execute("SELECT path FROM pages")}
        crawl_error_rows = {
            row["path"]: row["error"]
            for row in con.execute("SELECT path, error FROM crawl_errors")
        }
        overview_missing = overview_identifiers_missing_from_keywords(con, index)
    except sqlite3.Error as exc:
        print(f"database status: unreadable ({exc})")
        return 2

    missing = sorted(indexed_paths - page_paths)
    cached_not_indexed = sorted(page_paths - indexed_paths)
    restricted_missing = [path for path in missing if is_restricted_path(path)]
    unexpected_missing = [path for path in missing if not is_restricted_path(path)]
    stale_errors = sorted(set(crawl_error_rows) - indexed_paths)
    restricted_stale_errors = [path for path in stale_errors if is_restricted_path(path)]

    print(f"database: {db_path}")
    print("database status: OK")
    print(f"cached pages: {len(page_paths)}")
    print(f"cached pages not in current index: {len(cached_not_indexed)}")
    print(f"crawl errors: {len(crawl_error_rows)}")
    print(f"indexed missing pages: {len(missing)}")
    print(f"expected restricted missing: {len(restricted_missing)}")
    print(f"unexpected missing: {len(unexpected_missing)}")
    print(f"stale crawl errors: {len(stale_errors)}")
    print(f"restricted stale crawl errors: {len(restricted_stale_errors)}")
    print(f"overview identifiers missing from keywords: {len(overview_missing)}")

    def print_paths(title: str, paths: list[str]) -> None:
        if not paths:
            return
        print("")
        print(title)
        for path in paths[: args.limit]:
            print(f"- {path}")
        if len(paths) > args.limit:
            print(f"... {len(paths) - args.limit} more")

    print_paths("Unexpected missing pages:", unexpected_missing)
    if args.restricted:
        print_paths("Expected restricted missing pages:", restricted_missing)
    print_paths("Cached pages not in current index:", cached_not_indexed)
    print_paths("Stale crawl errors:", stale_errors)

    if overview_missing:
        print("")
        print("Overview identifiers missing from keyword lookup:")
        for item in overview_missing[: args.limit]:
            print(f"- {item['name']} ({item['overview_path']}.htm)")
        if len(overview_missing) > args.limit:
            print(f"... {len(overview_missing) - args.limit} more")

    return 0


def cmd_search(args: argparse.Namespace) -> int:
    indexes = discover_indexes(args.robohelp)
    index = indexes[0] if indexes else None
    db_path = args.db.expanduser()
    con = connect_db(db_path) if db_path.exists() else None

    printed = 0
    seen_paths: set[str] = set()
    if index is not None:
        for _, keyword, path, tags in search_index(index, args.query, args.limit):
            suffix = f"\ttags={tags}" if args.tags and tags else ""
            print(f"keyword\t{keyword}\t{path}{suffix}")
            seen_paths.add(path)
            printed += 1

    if con is not None and printed < args.limit:
        for row in search_db(con, args.query, args.limit):
            if row["path"] in seen_paths:
                continue
            snippet = normalize_text(row["snippet"])
            print(f"page\t{row['title']}\t{row['path']}\t{snippet}")
            seen_paths.add(row["path"])
            printed += 1
            if printed >= args.limit:
                break

    if printed == 0:
        print(f"No matches for: {args.query}")
        return 1
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    indexes = discover_indexes(args.robohelp)
    index = indexes[0] if indexes else None
    db_path = args.db.expanduser()
    con = None
    if db_path.exists():
        try:
            con = connect_db(db_path, write=args.refresh)
        except sqlite3.Error as exc:
            if not args.refresh:
                print(f"Offline database could not be opened read-only: {exc}")
                return 2
            raise
    elif args.refresh:
        con = connect_db(db_path, write=True)

    if args.refresh:
        ensure_schema(con)
        if index is not None:
            sync_index(con, index)
    manual_path = resolve_path(index, con, args.query)

    if not args.refresh:
        row = db_page(con, manual_path) if con is not None else None
        if row is not None:
            print_page_format(row, source_label="sqlite", output_format=args.format)
            return 0
        print(
            "Manual page is not available in the offline database.\n"
            f"Path: {manual_path}.htm\n"
            "If this is first run, confirm Python 3 is installed, open GameMaker, open a manual page, then run doctor so Codex can start the full crawl. "
            "Otherwise run crawl --all or use show --refresh / refresh deliberately."
        )
        return 2

    try:
        ports = usable_manual_ports() or candidate_ports()
        url, source = fetch_manual_path(manual_path, ports)
    except FetchError as exc:
        print(
            "Manual page is not available in the offline database and could not be fetched from the IDE.\n"
            f"Path: {manual_path}.htm\n"
            f"Fetch error: {exc}\n"
            "Open GameMaker LTS 2026 and run crawl/refresh, or use search to find nearby indexed pages."
        )
        return 2

    upsert_page(con, manual_path, url, source)
    row = db_page(con, manual_path)
    if row:
        print_page_format(row, source_label=url, output_format=args.format)
    return 0


def cmd_refresh(args: argparse.Namespace) -> int:
    index = best_index(args.robohelp)
    con = connect_db(args.db.expanduser(), write=True)
    sync_index(con, index)
    manual_path = resolve_path(index, con, args.query)
    try:
        ports = usable_manual_ports() or candidate_ports()
        url, source = fetch_manual_path(manual_path, ports)
    except FetchError as exc:
        record_error(con, manual_path, str(exc))
        print(f"Refresh failed for {manual_path}.htm: {exc}")
        return 2
    upsert_page(con, manual_path, url, source)
    print(f"Refreshed: {manual_path}.htm")
    print(f"Source: {url}")
    return 0


def cmd_crawl(args: argparse.Namespace) -> int:
    if not args.all and args.limit is None:
        print("Specify --all or --limit N.")
        return 1

    index = best_index(args.robohelp)
    db_path = args.db.expanduser()
    con = connect_db(db_path, write=True)
    sync_index(con, index)

    paths = crawl_paths(index)
    if args.limit is not None:
        paths = paths[: max(0, args.limit)]

    ports = usable_manual_ports() or candidate_ports()
    total = len(paths)
    ok = 0
    failed = 0
    started_at = now_iso()
    set_metadata(con, "crawl_started_at", started_at)
    set_metadata(con, "crawl_total_planned", str(total))
    print(f"Crawling {total} pages into {db_path}")
    print(f"Ports: {', '.join(str(port) for port in ports)}")

    for i, manual_path in enumerate(paths, start=1):
        if not args.refresh and db_page(con, manual_path):
            ok += 1
            if args.verbose:
                print(f"[{i}/{total}] cached {manual_path}.htm")
            continue
        try:
            url, source = fetch_manual_path(manual_path, ports)
            upsert_page(con, manual_path, url, source)
            ok += 1
            if args.verbose or i == 1 or i % args.progress_every == 0:
                print(f"[{i}/{total}] OK {manual_path}.htm")
        except FetchError as exc:
            failed += 1
            record_error(con, manual_path, str(exc))
            print(f"[{i}/{total}] ERR {manual_path}.htm: {exc}")
        if args.delay > 0:
            time.sleep(args.delay)

    set_metadata(con, "crawl_completed_at", now_iso())
    set_metadata(con, "crawl_ok", str(ok))
    set_metadata(con, "crawl_failed", str(failed))
    print(f"Done. OK={ok} failed={failed}")
    return 0 if ok or total == 0 else 2


def cmd_pitfalls(args: argparse.Namespace) -> int:
    pitfalls_path = Path(__file__).resolve().parents[1] / "references" / "agent-pitfalls.md"
    try:
        print(pitfalls_path.read_text(encoding="utf-8"), end="")
    except OSError as exc:
        print(f"Could not read pitfalls reference: {pitfalls_path} ({exc})")
        return 2
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"SQLite database path (default: {DEFAULT_DB})")
    parser.add_argument(
        "--robohelp",
        type=Path,
        help=f"Path to a GameMaker RoboHelp directory or .app bundle (or set {ROBOHELP_ENV})",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    status = subparsers.add_parser("status", help="Show local manual discovery and database status")
    status.set_defaults(func=cmd_status)

    doctor = subparsers.add_parser("doctor", help="Diagnose first-run setup and cache readiness")
    doctor.set_defaults(func=cmd_doctor)

    audit = subparsers.add_parser("audit", help="Report offline cache coverage and expected restricted misses")
    audit.add_argument("--limit", type=int, default=40, help="Maximum rows to print in each section")
    audit.add_argument("--restricted", action="store_true", help="List expected restricted missing pages")
    audit.set_defaults(func=cmd_audit)

    search = subparsers.add_parser("search", help="Search indexes and the offline SQLite mirror")
    search.add_argument("query", help="Symbol, tag, or text to search for")
    search.add_argument("--limit", type=int, default=6, help="Maximum matches to print")
    search.add_argument("--tags", action="store_true", help="Include matched tag text")
    search.set_defaults(func=cmd_search)

    show = subparsers.add_parser("show", help="Show a manual page from SQLite, optionally refreshing from IDE")
    show.add_argument("query", help="Symbol or RoboHelp manual path")
    show.add_argument("--refresh", action="store_true", help="Fetch from the IDE and update SQLite before showing")
    show.add_argument("--format", choices=("card", "raw", "json"), default="card", help="Output format")
    show.set_defaults(func=cmd_show)

    refresh = subparsers.add_parser("refresh", help="Fetch one page from the IDE and update SQLite")
    refresh.add_argument("query", help="Symbol or RoboHelp manual path")
    refresh.set_defaults(func=cmd_refresh)

    crawl = subparsers.add_parser("crawl", help="Crawl manual pages from the running IDE into SQLite")
    crawl.add_argument("--all", action="store_true", help="Crawl all indexed pages")
    crawl.add_argument("--limit", type=int, help="Crawl only the first N indexed pages")
    crawl.add_argument("--delay", type=float, default=0.05, help="Delay between page fetches in seconds")
    crawl.add_argument("--refresh", action="store_true", help="Refetch pages that already exist in SQLite")
    crawl.add_argument("--verbose", action="store_true", help="Print every cached/fetched page")
    crawl.add_argument("--progress-every", type=int, default=100, help="Print progress every N fetched pages")
    crawl.set_defaults(func=cmd_crawl)
    pitfalls = subparsers.add_parser("pitfalls", help="Print GML agent pitfalls reference")
    pitfalls.set_defaults(func=cmd_pitfalls)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

