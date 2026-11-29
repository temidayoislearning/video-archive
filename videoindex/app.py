"""Web dashboard: search, browse and describe indexed videos."""
import io
import json
import os
import secrets

from flask import (Flask, Response, abort, g, redirect, render_template, request,
                   send_file, url_for, flash)

from . import db

app = Flask(__name__)
app.secret_key = os.environ.get("VIDEO_INDEX_SECRET") or secrets.token_hex(16)
PAGE_SIZE = 50


def get_db():
    if "db" not in g:
        g.db = db.connect()
    return g.db


@app.teardown_appcontext
def close_db(exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


# Optional HTTP basic auth: set VIDEO_INDEX_USER and VIDEO_INDEX_PASSWORD.
@app.before_request
def basic_auth():
    user, pw = os.environ.get("VIDEO_INDEX_USER"), os.environ.get("VIDEO_INDEX_PASSWORD")
    if not (user and pw):
        return
    a = request.authorization
    if not a or not (secrets.compare_digest(a.username or "", user) and
                     secrets.compare_digest(a.password or "", pw)):
        return Response("Login required", 401, {"WWW-Authenticate": 'Basic realm="Video Index"'})


@app.template_filter("duration")
def fmt_duration(sec):
    if sec is None:
        return "—"
    sec = int(round(sec))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


@app.template_filter("size")
def fmt_size(n):
    if not n:
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


@app.template_filter("date")
def fmt_date(iso):
    return (iso or "—").replace("T", " ")[:16]


# -------------------------------------------------------------------- pages

SORTS = {
    "date_desc": "v.creation_date DESC",
    "date_asc": "v.creation_date ASC",
    "code": "v.code_name ASC",
    "duration": "v.duration_sec DESC",
}


@app.route("/")
def index():
    conn = get_db()
    q = request.args.get("q", "").strip()
    date_from = request.args.get("from", "")
    date_to = request.args.get("to", "")
    only = request.args.get("only", "")
    sort = request.args.get("sort", "relevance" if q else "date_desc")
    page = max(1, request.args.get("page", 1, type=int))

    where, params = ["1=1"], {}
    select_extra, join = "", ""
    fts = db.to_fts_query(q)
    if fts:
        join = "JOIN videos_fts f ON f.rowid = v.id"
        where.append("videos_fts MATCH :fts")
        params["fts"] = fts
        select_extra = (", snippet(videos_fts, -1, '[[', ']]', ' … ', 14) AS snip,"
                        " bm25(videos_fts, 10, 5, 4, 2, 1) AS rank")
    if date_from:
        where.append("v.creation_date >= :dfrom"); params["dfrom"] = date_from
    if date_to:
        where.append("v.creation_date < date(:dto, '+1 day')"); params["dto"] = date_to
    if only == "transcribed":
        where.append("v.transcribed_at IS NOT NULL")
    elif only == "undescribed":
        where.append("COALESCE(c.description, '') = ''")
    elif only == "missing":
        where.append("v.missing = 1")

    order = "rank" if (sort == "relevance" and fts) else SORTS.get(sort, SORTS["date_desc"])
    base = f"""FROM videos v {join}
               LEFT JOIN codenames c ON c.code_name = v.code_name
               WHERE {' AND '.join(where)}"""
    try:
        total = conn.execute(f"SELECT COUNT(*) {base}", params).fetchone()[0]
        rows = conn.execute(
            f"""SELECT v.*, c.description {select_extra} {base}
                ORDER BY {order} LIMIT {PAGE_SIZE} OFFSET {(page - 1) * PAGE_SIZE}""",
            params).fetchall()
    except Exception as e:
        flash(f"Search error: {e}")
        total, rows = 0, []

    stats = conn.execute(
        """SELECT COUNT(*) n, COALESCE(SUM(duration_sec),0) dur, COALESCE(SUM(size_bytes),0) size,
                  SUM(transcribed_at IS NOT NULL) tx, MIN(creation_date) first, MAX(creation_date) last
           FROM videos WHERE missing = 0""").fetchone()
    return render_template("index.html", rows=rows, total=total, q=q, page=page,
                           pages=max(1, -(-total // PAGE_SIZE)), sort=sort, only=only,
                           date_from=date_from, date_to=date_to, stats=stats)


@app.route("/video/<int:vid>")
def video(vid):
    conn = get_db()
    v = conn.execute(
        """SELECT v.*, c.description, c.metadata FROM videos v
           LEFT JOIN codenames c ON c.code_name = v.code_name WHERE v.id = ?""", (vid,)).fetchone()
    if not v:
        abort(404)
    segs = conn.execute("SELECT start, end, text FROM segments WHERE video_id = ? ORDER BY start",
                        (vid,)).fetchall()
    siblings = conn.execute("SELECT id, filename FROM videos WHERE code_name = ? AND id != ?",
                            (v["code_name"], vid)).fetchall()
    probe = json.loads(v["probe_json"] or "{}")
    tags = dict((probe.get("format") or {}).get("tags") or {})
    return render_template("video.html", v=v, segs=segs, siblings=siblings,
                           metadata=json.loads(v["metadata"] or "{}"), tags=tags,
                           q=request.args.get("q", ""))


@app.post("/video/<int:vid>/describe")
def describe(vid):
    conn = get_db()
    v = conn.execute("SELECT code_name FROM videos WHERE id = ?", (vid,)).fetchone()
    if not v:
        abort(404)
    new_code = request.form.get("code_name", "").strip() or v["code_name"]
    if new_code != v["code_name"]:
        conn.execute("UPDATE videos SET code_name = ? WHERE id = ?", (new_code, vid))
    meta = {}
    for k, val in zip(request.form.getlist("meta_key"), request.form.getlist("meta_val")):
        if k.strip():
            meta[k.strip()] = val.strip()
    conn.execute("INSERT OR IGNORE INTO codenames(code_name) VALUES (?)", (new_code,))
    conn.execute("UPDATE codenames SET description = ?, metadata = ? WHERE code_name = ?",
                 (request.form.get("description", "").strip(), json.dumps(meta), new_code))
    db.reindex_code_name(conn, new_code)
    db.reindex(conn, vid)
    conn.commit()
    flash("Saved.")
    return redirect(url_for("video", vid=vid))


@app.route("/video/<int:vid>/file")
def video_file(vid):
    v = get_db().execute("SELECT path FROM videos WHERE id = ?", (vid,)).fetchone()
    if not v or not os.path.exists(v["path"]):
        abort(404)
    return send_file(v["path"], conditional=True)  # supports range requests for seeking


@app.route("/video/<int:vid>/thumb")
def thumb(vid):
    p = os.path.join(os.path.dirname(os.path.abspath(db.default_db_path())), "thumbs", f"{vid}.jpg")
    if not os.path.exists(p):
        abort(404)
    return send_file(p, max_age=86400)


@app.route("/video/<int:vid>/transcript.txt")
def transcript_txt(vid):
    conn = get_db()
    v = conn.execute("SELECT code_name FROM videos WHERE id = ?", (vid,)).fetchone()
    if not v:
        abort(404)
    lines = [f"[{fmt_duration(s['start'])}] {s['text']}" for s in
             conn.execute("SELECT start, text FROM segments WHERE video_id = ? ORDER BY start", (vid,))]
    return Response("\n".join(lines) + "\n", mimetype="text/plain",
                    headers={"Content-Disposition": f'inline; filename="{v["code_name"]}.txt"'})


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
            except Exception as e:
                flash(f"Import failed: {e}")
        return redirect(url_for("codenames"))
    rows = conn.execute(
        """SELECT c.*, COUNT(v.id) AS n FROM codenames c
           LEFT JOIN videos v ON v.code_name = c.code_name
           GROUP BY c.code_name ORDER BY c.code_name""").fetchall()
    return render_template("codenames.html", rows=[dict(r, metadata=json.loads(r["metadata"] or "{}"))
                                                   for r in rows])


@app.route("/export.csv")
def export_csv():
    import csv
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["code_name", "description", "filename", "path", "creation_date", "date_source",
                "duration_sec", "width", "height", "size_bytes", "transcript"])
    for r in get_db().execute(
            """SELECT v.*, c.description FROM videos v LEFT JOIN codenames c ON c.code_name = v.code_name
               ORDER BY v.creation_date"""):
        w.writerow([r["code_name"], r["description"], r["filename"], r["path"], r["creation_date"],
                    r["creation_source"], r["duration_sec"], r["width"], r["height"], r["size_bytes"],
                    r["transcript"]])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="video-index.csv"'})


def main():
    import argparse
    p = argparse.ArgumentParser(description="Run the video index dashboard")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--db", help="SQLite database path (default: data/videos.db)")
    a = p.parse_args()
    if a.db:
        os.environ["VIDEO_INDEX_DB"] = os.path.abspath(a.db)
    db.connect().close()
    try:
        from waitress import serve
        print(f"Serving on http://{a.host}:{a.port}")
        serve(app, host=a.host, port=a.port, threads=8)
    except ImportError:
        app.run(host=a.host, port=a.port, threaded=True)


if __name__ == "__main__":
    main()
