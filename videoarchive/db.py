"""SQLite storage: videos, code names, transcript segments, the job queue,
and a full-text index (FTS5) over everything searchable."""
import csv
import datetime as dt
import json
import os
import re
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS codenames (
    code_name   TEXT PRIMARY KEY COLLATE NOCASE,
    description TEXT NOT NULL DEFAULT '',
    metadata    TEXT NOT NULL DEFAULT '{}'      -- extra fields (project, location…) as JSON
);

CREATE TABLE IF NOT EXISTS videos (
    id              INTEGER PRIMARY KEY,
    path            TEXT NOT NULL UNIQUE,       -- absolute path on the server
    filename        TEXT NOT NULL,
    code_name       TEXT NOT NULL COLLATE NOCASE,
    size_bytes      INTEGER,
    mtime           REAL,
    creation_date   TEXT,                       -- ISO 8601, as recorded by the camera
    creation_source TEXT,                       -- where the date came from
    duration_sec    REAL,
    width           INTEGER,
    height          INTEGER,
    video_codec     TEXT,
    has_audio       INTEGER NOT NULL DEFAULT 0,
    probe_json      TEXT,
    transcript      TEXT,
    transcript_lang TEXT,
    transcribed_at  TEXT,
    added_at        TEXT,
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
CREATE INDEX IF NOT EXISTS idx_segments_video ON segments(video_id, start);

CREATE TABLE IF NOT EXISTS jobs (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL,                  -- 'file' (index one video) or 'scan' (walk a folder)
    path        TEXT NOT NULL,
    options     TEXT NOT NULL DEFAULT '{}',
    status      TEXT NOT NULL DEFAULT 'queued', -- queued, running, done, failed, cancelled
    stage       TEXT NOT NULL DEFAULT '',
    progress    REAL NOT NULL DEFAULT 0,        -- 0..1
    message     TEXT NOT NULL DEFAULT '',
    video_id    INTEGER,
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, id);

CREATE VIRTUAL TABLE IF NOT EXISTS videos_fts USING fts5(
    code_name, filename, description, metadata, transcript,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def connect(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.executescript(SCHEMA)
    return conn


# ------------------------------------------------------------------ search

def reindex(conn, video_id):
    """Rebuild the full-text row for one video (rowid == videos.id)."""
    conn.execute("DELETE FROM videos_fts WHERE rowid = ?", (video_id,))
    row = conn.execute(
        """SELECT v.id, v.code_name, v.filename, v.transcript,
                  COALESCE(c.description, '') AS description, COALESCE(c.metadata, '{}') AS metadata
           FROM videos v LEFT JOIN codenames c ON c.code_name = v.code_name WHERE v.id = ?""",
        (video_id,)).fetchone()
    if row is None:
        return
    meta = " ".join(f"{k} {v}" for k, v in json.loads(row["metadata"] or "{}").items())
    # Index the filename both whole and split on _ - . so "broll" and "silent_broll" both match.
    fname = row["filename"] + " " + re.sub(r"[_\-.]+", " ", row["filename"])
    conn.execute("INSERT INTO videos_fts(rowid, code_name, filename, description, metadata, transcript) "
                 "VALUES (?,?,?,?,?,?)",
                 (row["id"], row["code_name"], fname, row["description"], meta, row["transcript"] or ""))


def reindex_code_name(conn, code_name):
    for (vid,) in conn.execute("SELECT id FROM videos WHERE code_name = ?", (code_name,)).fetchall():
        reindex(conn, vid)


def reindex_all(conn):
    conn.execute("DELETE FROM videos_fts")
    for (vid,) in conn.execute("SELECT id FROM videos").fetchall():
        reindex(conn, vid)
    conn.commit()


_TOKEN = re.compile(r'"([^"]+)"|(\S+)')


def parse_query(user_query):
    """Return (fts_query, plain_terms). Words are AND-ed and prefix-matched;
    "quoted phrases" match exactly. Everything is quoted so user input can
    never be FTS syntax."""
    parts, terms = [], []
    for phrase, word in _TOKEN.findall(user_query or ""):
        if phrase:
            phrase = re.sub(r"[^\w\s'\-]", " ", phrase).strip()
            if phrase:
                parts.append('"%s"' % phrase)
                terms.append(phrase)
        else:
            word = re.sub(r"[^\w'\-]", "", word).strip("-'")
            if word:
                parts.append('"%s"*' % word)
                terms.append(word)
    return " ".join(parts), terms


# -------------------------------------------------------------- code names

def ensure_codename(conn, code_name):
    conn.execute("INSERT OR IGNORE INTO codenames(code_name) VALUES (?)", (code_name,))


def set_codename(conn, code_name, description=None, metadata=None, replace_metadata=False):
    """Update a code name. `metadata` values of "" delete that field.
    With replace_metadata, fields not given are removed too."""
    ensure_codename(conn, code_name)
    row = conn.execute("SELECT description, metadata FROM codenames WHERE code_name = ?",
                       (code_name,)).fetchone()
    meta = {} if replace_metadata else json.loads(row["metadata"] or "{}")
    meta.update(metadata or {})
    meta = {k: v for k, v in meta.items() if k and v != ""}
    desc = row["description"] if description is None else description
    conn.execute("UPDATE codenames SET description = ?, metadata = ? WHERE code_name = ?",
                 (desc, json.dumps(meta), code_name))
    reindex_code_name(conn, code_name)


READ_ONLY_COLUMNS = {"files", "first_date"}


def import_codenames_csv(conn, fileobj):
    """CSV with a `code_name` column, optional `description`, and any other
    columns (saved as searchable fields; an empty cell clears that field).
    Returns the number of rows imported."""
    reader = csv.DictReader(fileobj)
    if not reader.fieldnames:
        raise ValueError("The CSV file is empty.")
    lower = {f.strip().lower().replace(" ", "_"): f for f in reader.fieldnames if f}
    key = lower.get("code_name") or lower.get("codename") or lower.get("code")
    if not key:
        raise ValueError("The CSV needs a 'code_name' column (found: %s)." % ", ".join(reader.fieldnames))
    desc_key = lower.get("description")
    n = 0
    for row in reader:
        code = (row.get(key) or "").strip()
        if not code:
            continue
        meta = {k.strip(): (v or "").strip() for k, v in row.items()
                if k and k not in (key, desc_key) and k.strip().lower() not in READ_ONLY_COLUMNS}
        set_codename(conn, code, (row.get(desc_key) or "").strip() if desc_key else None, meta)
        n += 1
    conn.commit()
    return n


def export_codenames_csv(conn, fileobj):
    rows = conn.execute(
        """SELECT c.code_name, c.description, c.metadata, COUNT(v.id) AS files,
                  MIN(v.creation_date) AS first_date
           FROM codenames c LEFT JOIN videos v ON v.code_name = c.code_name
           GROUP BY c.code_name ORDER BY c.code_name""").fetchall()
    extra = []
    for r in rows:
        for k in json.loads(r["metadata"] or "{}"):
            if k not in extra:
                extra.append(k)
    w = csv.writer(fileobj)
    w.writerow(["code_name", "description", *extra, "files", "first_date"])
    for r in rows:
        meta = json.loads(r["metadata"] or "{}")
        w.writerow([r["code_name"], r["description"], *[meta.get(k, "") for k in extra],
                    r["files"], (r["first_date"] or "")[:10]])
    return len(rows)
