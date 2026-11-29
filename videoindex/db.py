"""SQLite storage: videos, code-name catalog, transcript segments, full-text index."""
import json
import os
import re
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS codenames (
    code_name   TEXT PRIMARY KEY COLLATE NOCASE,
    description TEXT NOT NULL DEFAULT '',
    metadata    TEXT NOT NULL DEFAULT '{}'      -- extra CSV columns as JSON
);

CREATE TABLE IF NOT EXISTS videos (
    id              INTEGER PRIMARY KEY,
    path            TEXT NOT NULL UNIQUE,       -- absolute path on the server
    filename        TEXT NOT NULL,
    code_name       TEXT NOT NULL COLLATE NOCASE,
    size_bytes      INTEGER,
    mtime           REAL,
    creation_date   TEXT,                       -- ISO 8601
    creation_source TEXT,                       -- where the date came from
    duration_sec    REAL,
    width           INTEGER,
    height          INTEGER,
    video_codec     TEXT,
    has_audio       INTEGER NOT NULL DEFAULT 0,
    probe_json      TEXT,                       -- raw ffprobe output
    transcript      TEXT,
    transcript_lang TEXT,
    transcribed_at  TEXT,
    scanned_at      TEXT,
    missing         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_videos_code ON videos(code_name);
CREATE INDEX IF NOT EXISTS idx_videos_date ON videos(creation_date);

CREATE TABLE IF NOT EXISTS segments (
    id       INTEGER PRIMARY KEY,
    video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
    start    REAL NOT NULL,
    end      REAL NOT NULL,
    text     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_segments_video ON segments(video_id);

CREATE VIRTUAL TABLE IF NOT EXISTS videos_fts USING fts5(
    code_name, filename, description, metadata, transcript,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""


def default_db_path():
    return os.environ.get("VIDEO_INDEX_DB", os.path.join(os.getcwd(), "data", "videos.db"))


def connect(path=None):
    path = path or default_db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


# --------------------------------------------------------------------------- FTS

def reindex(conn, video_id):
    """Rebuild the full-text row for one video (rowid == videos.id)."""
    row = conn.execute(
        """SELECT v.id, v.code_name, v.filename, v.transcript,
                  COALESCE(c.description, '') AS description,
                  COALESCE(c.metadata, '{}') AS metadata
           FROM videos v LEFT JOIN codenames c ON c.code_name = v.code_name
           WHERE v.id = ?""",
        (video_id,),
    ).fetchone()
    conn.execute("DELETE FROM videos_fts WHERE rowid = ?", (video_id,))
    if row is None:
        return
    meta_text = " ".join(f"{k} {v}" for k, v in json.loads(row["metadata"] or "{}").items())
    conn.execute(
        "INSERT INTO videos_fts(rowid, code_name, filename, description, metadata, transcript) "
        "VALUES (?,?,?,?,?,?)",
        (row["id"], row["code_name"], row["filename"], row["description"],
         meta_text, row["transcript"] or ""),
    )


def reindex_code_name(conn, code_name):
    for (vid,) in conn.execute("SELECT id FROM videos WHERE code_name = ?", (code_name,)):
        reindex(conn, vid)


def reindex_all(conn):
    conn.execute("DELETE FROM videos_fts")
    for (vid,) in conn.execute("SELECT id FROM videos").fetchall():
        reindex(conn, vid)


_TOKEN = re.compile(r'"([^"]+)"|(\S+)')


def to_fts_query(user_query):
    """Turn free text into a safe FTS5 query.

    Words are AND-ed and prefix-matched; "quoted phrases" match exactly.
    """
    parts = []
    for phrase, word in _TOKEN.findall(user_query or ""):
        if phrase:
            parts.append('"%s"' % phrase.replace('"', ""))
        else:
            word = re.sub(r"[^\w\-.]", "", word, flags=re.UNICODE).strip("-.")
            if word:
                parts.append('"%s"*' % word)
    return " ".join(parts)


# ----------------------------------------------------------------- code names

def upsert_codename(conn, code_name, description=None, metadata=None):
    existing = conn.execute(
        "SELECT description, metadata FROM codenames WHERE code_name = ?", (code_name,)
    ).fetchone()
    if existing:
        desc = existing["description"] if description is None else description
        meta = json.loads(existing["metadata"] or "{}")
        if metadata:
            meta.update(metadata)
        meta = {k: v for k, v in meta.items() if v != ""}
        conn.execute(
            "UPDATE codenames SET description = ?, metadata = ? WHERE code_name = ?",
            (desc, json.dumps(meta), code_name),
        )
    else:
        conn.execute(
            "INSERT INTO codenames(code_name, description, metadata) VALUES (?,?,?)",
            (code_name, description or "", json.dumps({k: v for k, v in (metadata or {}).items() if v != ""})),
        )
    reindex_code_name(conn, code_name)


def import_codenames_csv(conn, fileobj, ignore=()):
    """Import a CSV with a `code_name` column, optional `description`,
    and any other columns (kept as searchable metadata). Returns row count."""
    import csv

    reader = csv.DictReader(fileobj)
    if not reader.fieldnames:
        raise ValueError("CSV has no header row")
    lower = {f.strip().lower().replace(" ", "_"): f for f in reader.fieldnames}
    key = lower.get("code_name") or lower.get("codename") or lower.get("code")
    if not key:
        raise ValueError("CSV needs a 'code_name' column (found: %s)" % ", ".join(reader.fieldnames))
    desc_key = lower.get("description")
    n = 0
    for row in reader:
        code = (row.get(key) or "").strip()
        if not code:
            continue
        # Empty cells are kept as "" so they clear that field (see upsert_codename).
        meta = {k.strip(): (v or "").strip() for k, v in row.items()
                if k not in (key, desc_key) and k and k.strip() not in ignore}
        upsert_codename(conn, code, (row.get(desc_key) or "").strip() if desc_key else None, meta)
        n += 1
    conn.commit()
    return n
