"""The work queue. Uploads and folder scans add jobs; one background worker
reads each video once (metadata, recording date, thumbnail, transcript) and
stores the result. Jobs live in the database, so a restart picks up where it
left off."""
import json
import logging
import os
import threading
import time

from . import db, media

log = logging.getLogger("videoarchive.jobs")


# ------------------------------------------------------------------- queue

def enqueue(conn, kind, path, **options):
    """Queue a job unless the same one is already waiting or running."""
    path = os.path.abspath(path)
    row = conn.execute("SELECT id FROM jobs WHERE kind = ? AND path = ? AND status IN ('queued','running')",
                       (kind, path)).fetchone()
    if row:
        return row["id"]
    jid = conn.execute("INSERT INTO jobs(kind, path, options, created_at) VALUES (?,?,?,?)",
                       (kind, path, json.dumps(options), db.now())).lastrowid
    conn.commit()
    return jid


def cancel(conn, job_id):
    conn.execute("UPDATE jobs SET status = 'cancelled', finished_at = ?, message = 'Cancelled' "
                 "WHERE id = ? AND status IN ('queued','running')", (db.now(), job_id))
    conn.commit()


def clear_finished(conn):
    conn.execute("DELETE FROM jobs WHERE status IN ('done','failed','cancelled')")
    conn.commit()


def queue_counts(conn):
    rows = conn.execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status").fetchall()
    return {r["status"]: r["n"] for r in rows}


# ------------------------------------------------------------------ worker

class Worker(threading.Thread):
    def __init__(self, cfg, transcriber=None, poll=1.0):
        super().__init__(name="video-worker", daemon=True)
        self.cfg, self.transcriber, self.poll = cfg, transcriber, poll
        self.conn = db.connect(cfg.db_path)
        self._stop = threading.Event()
        self.wake = threading.Event()
        # Jobs that were running when the server stopped go back in the queue.
        self.conn.execute("UPDATE jobs SET status = 'queued', stage = '', progress = 0 WHERE status = 'running'")
        self.conn.commit()

    def stop(self):
        self._stop.set()
        self.wake.set()

    def run(self):
        while not self._stop.is_set():
            job = self._claim()
            if job is None:
                self.wake.wait(self.poll)
                self.wake.clear()
                continue
            self.run_job(job)

    def run_until_idle(self):
        """Process every queued job, then return (used by the CLI and tests)."""
        while True:
            job = self._claim()
            if job is None:
                return
            self.run_job(job)

    def _claim(self):
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            job = self.conn.execute("SELECT * FROM jobs WHERE status = 'queued' ORDER BY "
                                    "CASE kind WHEN 'scan' THEN 0 ELSE 1 END, id LIMIT 1").fetchone()
            if job:
                self.conn.execute("UPDATE jobs SET status = 'running', started_at = ?, stage = 'starting' "
                                  "WHERE id = ?", (db.now(), job["id"]))
        return job

    def _update(self, job_id, **fields):
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE jobs SET {sets} WHERE id = ?", (*fields.values(), job_id))
        self.conn.commit()

    def _cancelled(self, job_id):
        row = self.conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return row is None or row["status"] == "cancelled"

    def run_job(self, job):
        jid = job["id"]
        opts = json.loads(job["options"] or "{}")
        try:
            if job["kind"] == "scan":
                msg = self.scan_folder(job["path"], jid)
                vid = None
            else:
                vid, msg = self.index_file(job["path"], jid, **opts)
            if not self._cancelled(jid):
                self._update(jid, status="done", stage="", progress=1, message=msg,
                             video_id=vid, finished_at=db.now())
        except InterruptedError:
            self.conn.rollback()
        except Exception as e:   # one bad file must never stop the queue
            self.conn.rollback()
            log.exception("job %s failed", jid)
            self._update(jid, status="failed", stage="", message=str(e)[:500], finished_at=db.now())

    # ---------------------------------------------------------------- scan

    def scan_folder(self, root, jid):
        if not os.path.isdir(root):
            raise RuntimeError("Folder not found: " + root)
        if not self.cfg.is_allowed_path(root):
            raise RuntimeError("Folder is outside the configured library/scan folders.")
        self._update(jid, stage="looking for videos")
        seen, queued = set(), 0
        for path in media.find_videos(root):
            if self._cancelled(jid):
                raise InterruptedError
            seen.add(path)
            if self._needs_work(path):
                enqueue(self.conn, "file", path)
                queued += 1
        # Anything indexed under this folder that's gone is flagged, not deleted.
        prefix = os.path.abspath(root).rstrip(os.sep) + os.sep
        for r in self.conn.execute("SELECT id, path, missing FROM videos WHERE path LIKE ? ESCAPE '\\'",
                                   (_like_prefix(prefix),)).fetchall():
            missing = 0 if r["path"] in seen else 1
            if missing != r["missing"]:
                self.conn.execute("UPDATE videos SET missing = ? WHERE id = ?", (missing, r["id"]))
        self.conn.commit()
        self.wake.set()
        return f"Found {len(seen)} video{'s' if len(seen) != 1 else ''}, {queued} to process"

    def _needs_work(self, path):
        row = self.conn.execute("SELECT size_bytes, mtime, has_audio, transcribed_at FROM videos WHERE path = ?",
                                (path,)).fetchone()
        if row is None:
            return True
        st = os.stat(path)
        if row["size_bytes"] != st.st_size or abs((row["mtime"] or 0) - st.st_mtime) >= 1:
            return True
        return bool(self.transcriber and row["has_audio"] and not row["transcribed_at"])

    # ---------------------------------------------------------------- file

    def index_file(self, path, jid, force=False, retranscribe=False):
        if not os.path.isfile(path):
            raise RuntimeError("File not found: " + path)
        st = os.stat(path)
        row = self.conn.execute("SELECT * FROM videos WHERE path = ?", (path,)).fetchone()
        unchanged = row is not None and row["size_bytes"] == st.st_size and abs((row["mtime"] or 0) - st.st_mtime) < 1

        if unchanged and not force:
            vid, has_audio, duration = row["id"], row["has_audio"], row["duration_sec"]
            self.conn.execute("UPDATE videos SET missing = 0 WHERE id = ?", (vid,))
        else:
            self._update(jid, stage="reading file", progress=0.02)
            probe = media.ffprobe(path)
            info = media.summarize(probe, path)
            has_video = info.pop("has_video")
            if not has_video and not info["has_audio"]:
                raise RuntimeError("No video or audio found in this file.")
            code = media.code_name_for(path, self.cfg.codename_regex)
            values = dict(path=path, filename=os.path.basename(path), code_name=code,
                          size_bytes=st.st_size, mtime=st.st_mtime, probe_json=json.dumps(probe),
                          scanned_at=db.now(), missing=0, transcript=None, transcript_lang=None,
                          transcribed_at=None, **info)
            if row:
                vid = row["id"]
                values.pop("code_name")      # keep a code name someone edited by hand
                self.conn.execute("UPDATE videos SET " + ", ".join(f"{k} = :{k}" for k in values) +
                                  " WHERE id = :id", dict(values, id=vid))
                self.conn.execute("DELETE FROM segments WHERE video_id = ?", (vid,))
            else:
                values["added_at"] = db.now()
                vid = self.conn.execute(
                    f"INSERT INTO videos ({', '.join(values)}) VALUES ({', '.join(':' + k for k in values)})",
                    values).lastrowid
            db.ensure_codename(self.conn, code)
            db.reindex(self.conn, vid)
            self.conn.commit()   # searchable by name/date right away, before the slow part
            has_audio, duration = info["has_audio"], info["duration_sec"]
            if has_video:
                self._update(jid, stage="making thumbnail", progress=0.05)
                media.make_thumbnail(path, os.path.join(self.cfg.thumbs_dir, f"{vid}.jpg"), duration)
            row = None

        needs_transcript = has_audio and self.transcriber and (
            retranscribe or row is None or not row["transcribed_at"])
        if not needs_transcript:
            db.reindex(self.conn, vid)
            self.conn.commit()
            if not has_audio:
                return vid, "Indexed (no audio track)"
            return vid, "Indexed" if self.transcriber else "Indexed (transcription is turned off)"

        self._update(jid, stage="transcribing", progress=0.08)
        last = [0.0]

        def on_segment(end):
            t = time.monotonic()
            if duration and t - last[0] > 1.5:
                last[0] = t
                self._update(jid, progress=min(0.99, 0.08 + 0.92 * end / duration))

        def should_stop():
            return self._cancelled(jid)

        segs, lang = self.transcriber.transcribe(path, on_segment=on_segment, should_stop=should_stop)
        self.conn.execute("DELETE FROM segments WHERE video_id = ?", (vid,))
        self.conn.executemany("INSERT INTO segments(video_id, start, end, text) VALUES (?,?,?,?)",
                              [(vid, a, b, t) for a, b, t in segs])
        self.conn.execute("UPDATE videos SET transcript = ?, transcript_lang = ?, transcribed_at = ? WHERE id = ?",
                          (" ".join(t for _, _, t in segs), lang, db.now(), vid))
        db.reindex(self.conn, vid)
        self.conn.commit()
        return vid, f"Indexed and transcribed ({len(segs)} lines, {lang})" if segs else "Indexed (no speech found)"


def _like_prefix(prefix):
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
