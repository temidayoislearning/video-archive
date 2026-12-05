"""The web app: search, video pages, importing (upload or scan a folder), code names."""
import hashlib
import io
import json
import os
import re
import secrets
import shutil

from markupsafe import Markup, escape
from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template,
                   request, send_file, session, url_for)

from . import db, jobs, media

PAGE_SIZE = 40
CHUNK_LIMIT = 64 * 1024 * 1024       # largest single upload request (the browser sends 8 MB chunks)

SORTS = {
    "date_desc": "v.creation_date DESC, v.code_name",
    "date_asc": "v.creation_date ASC, v.code_name",
    "code": "v.code_name COLLATE NOCASE ASC",
    "duration": "v.duration_sec DESC",
    "added": "v.id DESC",
}


def fmt_duration(sec):
    if sec is None:
        return "—"
    sec = int(round(sec))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_size(n):
    if not n:
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def fmt_date(iso):
    return (iso or "—").replace("T", " ")[:16]


def safe_relpath(value):
    """Clean a user-supplied relative path (folder or file): no absolute
    paths, no '..', no characters Windows can't store."""
    parts = []
    for part in re.split(r"[\\/]+", value or ""):
        part = re.sub(r'[<>:"|?*\x00-\x1f]', "_", part).strip().rstrip(".")
        if part and part not in (".", ".."):
            parts.append(part[:150])
    return os.path.join(*parts) if parts else ""


def create_app(cfg, worker=None):
    app = Flask(__name__)
    app.config["SECRET_KEY"] = cfg.secret_key or _stable_secret(cfg)
    app.config["MAX_CONTENT_LENGTH"] = CHUNK_LIMIT
    app.jinja_env.filters.update(duration=fmt_duration, size=fmt_size, date=fmt_date)
    cfg.ensure_dirs()
    db.connect(cfg.db_path).close()

    def get_db():
        if "db" not in g:
            g.db = db.connect(cfg.db_path)
        return g.db

    def wake_worker():
        if worker:
            worker.wake.set()

    @app.teardown_appcontext
    def close_db(exc):
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    # ------------------------------------------------------------ security

    @app.before_request
    def guard():
        if cfg.password:
            a = request.authorization
            if not a or not (secrets.compare_digest(a.username or "", cfg.user or "") and
                             secrets.compare_digest(a.password or "", cfg.password)):
                return Response("Login required", 401, {"WWW-Authenticate": 'Basic realm="Video Archive"'})
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(24)
        if request.method == "POST":
            token = request.headers.get("X-CSRF-Token") or request.form.get("csrf")
            if not token or not secrets.compare_digest(token, session["csrf"]):
                abort(400, "This form expired. Reload the page and try again.")

    @app.context_processor
    def inject():
        return dict(csrf=session.get("csrf", ""), cfg=cfg,
                    open_jobs=sum(v for k, v in jobs.queue_counts(get_db()).items() if k in ("queued", "running")))

    @app.after_request
    def headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        return resp

    # -------------------------------------------------------------- search

    @app.route("/")
    def index():
        conn = get_db()
        q = request.args.get("q", "").strip()
        date_from, date_to = request.args.get("from", ""), request.args.get("to", "")
        only = request.args.get("only", "")
        fts, terms = db.parse_query(q)
        sort = request.args.get("sort") or ("relevance" if fts else "date_desc")
        page = max(1, request.args.get("page", 1, type=int))

        where, params, join, extra = ["1=1"], {}, "", ""
        if fts:
            join = "JOIN videos_fts f ON f.rowid = v.id"
            where.append("videos_fts MATCH :fts")
            params["fts"] = fts
            extra = (", snippet(videos_fts, -1, '\x02', '\x03', ' … ', 18) AS snip,"
                     " bm25(videos_fts, 10, 6, 5, 3, 1) AS rank")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_from):
            where.append("substr(v.creation_date, 1, 10) >= :dfrom")
            params["dfrom"] = date_from
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_to):
            where.append("substr(v.creation_date, 1, 10) <= :dto")
            params["dto"] = date_to
        if only == "transcribed":
            where.append("v.transcribed_at IS NOT NULL")
        elif only == "undescribed":
            where.append("COALESCE(c.description, '') = ''")
        elif only == "missing":
            where.append("v.missing = 1")
        order = "rank" if sort == "relevance" and fts else SORTS.get(sort, SORTS["date_desc"])
        base = (f"FROM videos v {join} LEFT JOIN codenames c ON c.code_name = v.code_name "
                f"WHERE {' AND '.join(where)}")
        total = conn.execute(f"SELECT COUNT(*) {base}", params).fetchone()[0]
        rows = [dict(r) for r in conn.execute(
            f"SELECT v.*, c.description {extra} {base} ORDER BY {order} "
            f"LIMIT {PAGE_SIZE} OFFSET {(page - 1) * PAGE_SIZE}", params)]

        for r in rows:
            if r.get("snip"):
                r["snip"] = Markup(str(escape(r["snip"])).replace("\x02", "<mark>").replace("\x03", "</mark>"))
        # For transcript matches, find the moments the words are spoken.
        if terms:
            likes = " OR ".join("text LIKE ?" for _ in terms)
            args = ["%" + t.replace("%", "").replace("_", "") + "%" for t in terms]
            for r in rows:
                r["moments"] = conn.execute(
                    f"SELECT start, text FROM segments WHERE video_id = ? AND ({likes}) ORDER BY start LIMIT 3",
                    [r["id"], *args]).fetchall()

        stats = conn.execute(
            """SELECT COUNT(*) n, COALESCE(SUM(duration_sec), 0) dur, COALESCE(SUM(size_bytes), 0) size,
                      COALESCE(SUM(transcribed_at IS NOT NULL), 0) tx,
                      MIN(creation_date) first, MAX(creation_date) last FROM videos""").fetchone()
        return render_template("index.html", rows=rows, total=total, q=q, terms=terms, page=page,
                               pages=max(1, -(-total // PAGE_SIZE)), sort=sort, only=only,
                               date_from=date_from, date_to=date_to, stats=stats)

    # --------------------------------------------------------------- video

    def load_video(vid):
        v = get_db().execute(
            """SELECT v.*, COALESCE(c.description, '') AS description, COALESCE(c.metadata, '{}') AS metadata
               FROM videos v LEFT JOIN codenames c ON c.code_name = v.code_name WHERE v.id = ?""",
            (vid,)).fetchone()
        if not v:
            abort(404)
        return v

    @app.route("/video/<int:vid>")
    def video(vid):
        conn = get_db()
        v = load_video(vid)
        segs = conn.execute("SELECT start, end, text FROM segments WHERE video_id = ? ORDER BY start",
                            (vid,)).fetchall()
        siblings = conn.execute("SELECT id, filename, path FROM videos WHERE code_name = ? AND id != ?",
                                (v["code_name"], vid)).fetchall()
        job = conn.execute("SELECT * FROM jobs WHERE path = ? AND kind = 'file' AND status IN ('queued','running') "
                           "ORDER BY id DESC LIMIT 1", (v["path"],)).fetchone()
        in_library = cfg.is_allowed_path(v["path"]) and os.path.realpath(v["path"]).startswith(
            os.path.realpath(cfg.library_dir) + os.sep)
        return render_template("video.html", v=v, segs=segs, siblings=siblings, job=job,
                               metadata=json.loads(v["metadata"] or "{}"), in_library=in_library,
                               q=request.args.get("q", ""), playable=_browser_playable(v))

    @app.post("/video/<int:vid>/describe")
    def describe(vid):
        conn = get_db()
        v = load_video(vid)
        code = request.form.get("code_name", "").strip() or v["code_name"]
        if code != v["code_name"]:
            conn.execute("UPDATE videos SET code_name = ? WHERE id = ?", (code, vid))
            db.reindex(conn, vid)
        meta = {k.strip(): val.strip() for k, val in zip(request.form.getlist("meta_key"),
                                                         request.form.getlist("meta_val")) if k.strip()}
        db.set_codename(conn, code, request.form.get("description", "").strip(), meta, replace_metadata=True)
        conn.commit()
        flash("Saved.")
        return redirect(url_for("video", vid=vid))

    @app.post("/video/<int:vid>/retranscribe")
    def retranscribe(vid):
        v = load_video(vid)
        if not cfg.transcribe:
            flash("Transcription is turned off on this server (VA_TRANSCRIBE=0).")
        else:
            jobs.enqueue(get_db(), "file", v["path"], retranscribe=True)
            wake_worker()
            flash("Queued for transcription. Progress is on the Import page.")
        return redirect(url_for("video", vid=vid))

    @app.post("/video/<int:vid>/remove")
    def remove(vid):
        conn = get_db()
        v = load_video(vid)
        delete_file = request.form.get("delete_file") == "1"
        lib = os.path.realpath(cfg.library_dir) + os.sep
        if delete_file and os.path.realpath(v["path"]).startswith(lib) and os.path.exists(v["path"]):
            os.remove(v["path"])
        conn.execute("DELETE FROM videos WHERE id = ?", (vid,))
        conn.execute("DELETE FROM videos_fts WHERE rowid = ?", (vid,))
        conn.commit()
        thumb = os.path.join(cfg.thumbs_dir, f"{vid}.jpg")
        if os.path.exists(thumb):
            os.remove(thumb)
        flash(f"Removed {v['filename']}" + (" and deleted the file." if delete_file else " from the index."))
        return redirect(url_for("index"))

    @app.route("/video/<int:vid>/file")
    def video_file(vid):
        v = load_video(vid)
        if not cfg.is_allowed_path(v["path"]) or not os.path.isfile(v["path"]):
            abort(404)
        download = request.args.get("download") == "1"
        return send_file(v["path"], conditional=True, as_attachment=download, download_name=v["filename"])

    @app.route("/video/<int:vid>/thumb")
    def thumb(vid):
        p = os.path.join(cfg.thumbs_dir, f"{vid}.jpg")
        if not os.path.exists(p):
            abort(404)
        return send_file(p, max_age=3600)

    @app.route("/video/<int:vid>/transcript.txt")
    def transcript_txt(vid):
        v = load_video(vid)
        lines = [f"[{fmt_duration(s['start'])}] {s['text']}" for s in get_db().execute(
            "SELECT start, text FROM segments WHERE video_id = ? ORDER BY start", (vid,))]
        return Response("\n".join(lines) + "\n", mimetype="text/plain; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{v["code_name"]} transcript.txt"'})

    # -------------------------------------------------------------- import

    @app.route("/import")
    def import_page():
        return render_template("import.html", roots=cfg.roots,
                               default_folder="Upload " + db.now()[:10])

    @app.route("/api/jobs")
    def api_jobs():
        conn = get_db()
        rows = conn.execute(
            """SELECT j.*, v.code_name FROM jobs j LEFT JOIN videos v ON v.id = j.video_id
               ORDER BY CASE j.status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END,
                        CASE WHEN j.status IN ('running','queued') THEN j.id ELSE -j.id END
               LIMIT 300""").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d.pop("options", None)
            d["name"] = os.path.basename(r["path"]) or r["path"]
            out.append(d)
        return jsonify(jobs=out, counts=jobs.queue_counts(conn), transcribe=cfg.transcribe)

    @app.post("/api/jobs/<int:jid>/cancel")
    def api_cancel(jid):
        jobs.cancel(get_db(), jid)
        return jsonify(ok=True)

    @app.post("/api/jobs/clear")
    def api_clear():
        jobs.clear_finished(get_db())
        return jsonify(ok=True)

    @app.route("/api/folders")
    def api_folders():
        """Sub-folders of a configured root, for the folder picker."""
        path = request.args.get("path") or ""
        if not path:
            return jsonify(path="", parent=None, folders=[{"name": p, "path": p} for p in cfg.roots])
        if not cfg.is_allowed_path(path) or not os.path.isdir(path):
            abort(404)
        try:
            names = sorted((e.name for e in os.scandir(path) if e.is_dir() and not e.name.startswith(".")),
                           key=str.lower)
        except PermissionError:
            names = []
        parent = os.path.dirname(path)
        is_root = any(os.path.realpath(path) == os.path.realpath(r) for r in cfg.roots)
        return jsonify(path=path, parent="" if is_root else parent,
                       folders=[{"name": n, "path": os.path.join(path, n)} for n in names],
                       videos=sum(1 for e in os.scandir(path) if e.is_file() and media.is_video(e.name)))

    @app.post("/api/scan")
    def api_scan():
        path = (request.get_json(silent=True) or {}).get("path") or request.form.get("path", "")
        path = os.path.abspath(path) if path else ""
        if not path or not os.path.isdir(path):
            return jsonify(error="That folder doesn't exist on the server."), 400
        if not cfg.is_allowed_path(path):
            return jsonify(error="That folder isn't inside the library or a scan folder. "
                                 "Add it to VA_SCAN_DIRS in .env and restart."), 400
        jid = jobs.enqueue(get_db(), "scan", path)
        wake_worker()
        return jsonify(job=jid)

    # Uploads arrive in chunks so multi-gigabyte files survive slow or flaky
    # connections; an interrupted upload resumes where it stopped.

    def upload_paths(uid):
        if not re.fullmatch(r"[0-9a-f]{32}", uid):
            abort(404)
        return os.path.join(cfg.uploads_tmp, uid + ".part"), os.path.join(cfg.uploads_tmp, uid + ".json")

    @app.post("/api/upload/start")
    def upload_start():
        d = request.get_json(silent=True) or {}
        name = safe_relpath(d.get("relpath") or d.get("name") or "")
        folder = safe_relpath(d.get("folder") or "")
        size = int(d.get("size") or 0)
        if not name or size < 0:
            return jsonify(error="Missing file name."), 400
        ext = os.path.splitext(name)[1].lower()
        if ext not in media.VIDEO_EXTS | media.SIDECAR_EXTS:
            return jsonify(error=f"{os.path.basename(name)} isn't a video file."), 400
        target = os.path.join(cfg.library_dir, folder, name)
        if os.path.isfile(target) and os.path.getsize(target) == size:
            return jsonify(done=True, duplicate=True, **_finish_existing(target))
        key = json.dumps([folder, name, size, d.get("lastModified")])
        uid = hashlib.sha256(key.encode()).hexdigest()[:32]
        part, meta = upload_paths(uid)
        if not os.path.exists(meta):
            with open(meta, "w") as f:
                json.dump({"folder": folder, "name": name, "size": size,
                           "lastModified": d.get("lastModified")}, f)
        offset = os.path.getsize(part) if os.path.exists(part) else 0
        return jsonify(id=uid, offset=offset)

    def _finish_existing(target):
        if media.is_video(target):
            jid = jobs.enqueue(get_db(), "file", target)
            wake_worker()
            return {"job": jid, "path": target}
        return {"path": target}

    @app.post("/api/upload/<uid>")
    def upload_chunk(uid):
        part, meta = upload_paths(uid)
        if not os.path.exists(meta):
            abort(404)
        offset = int(request.headers.get("X-Offset", "-1"))
        current = os.path.getsize(part) if os.path.exists(part) else 0
        if offset != current:
            return jsonify(error="offset mismatch", offset=current), 409
        with open(part, "ab") as f:
            shutil.copyfileobj(request.stream, f, 1024 * 1024)
        return jsonify(offset=os.path.getsize(part))

    @app.post("/api/upload/<uid>/finish")
    def upload_finish(uid):
        part, meta_path = upload_paths(uid)
        if not os.path.exists(meta_path):
            abort(404)
        with open(meta_path) as f:
            meta = json.load(f)
        got = os.path.getsize(part) if os.path.exists(part) else 0
        if got != meta["size"]:
            return jsonify(error=f"Upload incomplete ({got} of {meta['size']} bytes)", offset=got), 409
        target = os.path.join(cfg.library_dir, meta["folder"], meta["name"])
        os.makedirs(os.path.dirname(target), exist_ok=True)
        stem, ext = os.path.splitext(target)
        n = 1
        while os.path.exists(target):        # never overwrite: a different file with the same name
            target = f"{stem} ({n}){ext}"
            n += 1
        if meta.get("size") == 0:
            open(part, "ab").close()
        shutil.move(part, target)
        os.remove(meta_path)
        if meta.get("lastModified"):
            # Keep the camera file's own timestamp; it's the fallback recording date.
            t = float(meta["lastModified"]) / 1000
            os.utime(target, (t, t))
        return jsonify(done=True, **_finish_existing(target))

    # ---------------------------------------------------------- code names

    @app.route("/codenames", methods=["GET", "POST"])
    def codenames():
        conn = get_db()
        if request.method == "POST":
            f = request.files.get("csv")
            if not f or not f.filename:
                flash("Choose a CSV file first.")
            else:
                try:
                    n = db.import_codenames_csv(conn, io.TextIOWrapper(f.stream, encoding="utf-8-sig"))
                    flash(f"Imported {n} code names.")
                except (ValueError, UnicodeDecodeError) as e:
                    flash(f"Import failed: {e}")
            return redirect(url_for("codenames"))
        rows = conn.execute(
            """SELECT c.*, COUNT(v.id) AS n, MIN(v.id) AS first_id FROM codenames c
               LEFT JOIN videos v ON v.code_name = c.code_name
               GROUP BY c.code_name HAVING n > 0 OR c.description != '' OR c.metadata != '{}'
               ORDER BY c.code_name COLLATE NOCASE""").fetchall()
        return render_template("codenames.html",
                               rows=[dict(r, metadata=json.loads(r["metadata"] or "{}")) for r in rows])

    @app.route("/codenames.csv")
    def codenames_csv():
        buf = io.StringIO()
        db.export_codenames_csv(get_db(), buf)
        return Response("﻿" + buf.getvalue(), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="codenames.csv"'})

    @app.route("/export.csv")
    def export_csv():
        import csv
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["code_name", "description", "fields", "filename", "path", "recorded", "date_source",
                    "duration_sec", "width", "height", "size_bytes", "transcript"])
        for r in get_db().execute(
                """SELECT v.*, c.description, c.metadata FROM videos v
                   LEFT JOIN codenames c ON c.code_name = v.code_name ORDER BY v.creation_date"""):
            fields = "; ".join(f"{k}: {val}" for k, val in json.loads(r["metadata"] or "{}").items())
            w.writerow([r["code_name"], r["description"], fields, r["filename"], r["path"], r["creation_date"],
                        r["creation_source"], r["duration_sec"], r["width"], r["height"], r["size_bytes"],
                        r["transcript"]])
        return Response("﻿" + buf.getvalue(), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="video-archive.csv"'})

    @app.errorhandler(404)
    def not_found(e):
        if request.path.startswith("/api/"):
            return jsonify(error="Not found"), 404
        return render_template("message.html", title="Not found",
                               message="That page or video doesn't exist."), 404

    @app.errorhandler(400)
    def bad_request(e):
        if request.path.startswith("/api/"):
            return jsonify(error=e.description), 400
        return render_template("message.html", title="Something went wrong", message=e.description), 400

    return app


def _browser_playable(v):
    """Browsers play H.264/VP9/AV1 in MP4/MOV/WebM; ProRes, MXF, HEVC (outside Safari) etc. won't."""
    ext = os.path.splitext(v["filename"])[1].lower()
    return ext in (".mp4", ".m4v", ".mov", ".webm") and (v["video_codec"] or "h264") in ("h264", "vp8", "vp9", "av1", "hevc")


def _stable_secret(cfg):
    """A per-installation secret kept in the data folder, so sessions survive restarts."""
    path = os.path.join(cfg.data_dir, ".secret_key")
    if not os.path.exists(path):
        os.makedirs(cfg.data_dir, exist_ok=True)
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read().strip()
