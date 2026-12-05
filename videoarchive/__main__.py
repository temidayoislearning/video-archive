"""Command line:

    python -m videoarchive serve                 start the web app (and the background worker)
    python -m videoarchive scan FOLDER           index a folder without the web app
    python -m videoarchive codes export FILE.csv code names → spreadsheet
    python -m videoarchive codes import FILE.csv spreadsheet → code names
    python -m videoarchive reindex               rebuild the search index
"""
import argparse
import logging
import os
import sys

from . import __version__, config, db, jobs, media


def make_transcriber(cfg):
    if not cfg.transcribe:
        return None
    from .transcribe import Transcriber
    return Transcriber(cfg.whisper_model, cfg.whisper_device, cfg.language)


def cmd_serve(cfg, args):
    media.check_tools()
    from .web import create_app
    worker = jobs.Worker(cfg, make_transcriber(cfg))
    worker.start()
    app = create_app(cfg, worker)
    host = args.host or cfg.host
    port = args.port or cfg.port
    local = host in ("127.0.0.1", "localhost", "::1")
    print(f"Video Archive {__version__}")
    print(f"  Library folder: {cfg.library_dir}")
    for d in cfg.scan_dirs:
        print(f"  Scan folder:    {d}")
    print(f"  Data folder:    {cfg.data_dir}")
    print(f"  Transcription:  {'on, model ' + cfg.whisper_model if cfg.transcribe else 'off'}")
    print(f"Open http://localhost:{port} in a browser on this computer.")
    if not local:
        print(f"From other computers use http://<this computer's address>:{port} "
              f"(e.g. http://{_lan_address() or '192.168.1.20'}:{port}).")
    if not cfg.password:
        if local:
            print("  No password set: only this computer can open it (VA_HOST=127.0.0.1).")
        else:
            print("  WARNING: no password set and the app is reachable from the network. "
                  "Set VA_USER and VA_PASSWORD in .env.")
    try:
        from waitress import serve
        serve(app, host=host, port=port, threads=8, channel_timeout=600,
              max_request_body_size=128 * 1024 * 1024)
    except ImportError:
        app.run(host=host, port=port, threaded=True)


def _lan_address():
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))   # no packet is sent
            return sock.getsockname()[0]
    except OSError:
        return None


def cmd_scan(cfg, args):
    media.check_tools()
    conn = db.connect(cfg.db_path)
    folders = [os.path.abspath(f) for f in args.folders]
    for f in folders:
        if not os.path.isdir(f):
            sys.exit(f"Not a folder: {f}")
    # Folders scanned from the command line are allowed for this run.
    outside = [f for f in folders if not cfg.is_allowed_path(f)]
    cfg.scan_dirs = cfg.scan_dirs + outside
    if args.no_transcribe:
        cfg.transcribe = False
    worker = jobs.Worker(cfg, make_transcriber(cfg))
    for f in folders:
        jobs.enqueue(conn, "scan", f)
    print("Scanning… (this can take a while: each video with speech is transcribed)", flush=True)
    last = None
    while True:
        job = worker._claim()
        if job is None:
            break
        if job["kind"] == "file":
            print(f"  {os.path.basename(job['path'])}", flush=True)
        worker.run_job(job)
        last = conn.execute("SELECT status, message FROM jobs WHERE id = ?", (job["id"],)).fetchone()
        if last and last["status"] == "failed":
            print(f"    failed: {last['message']}", flush=True)
    counts = jobs.queue_counts(conn)
    print(f"Done. {counts.get('done', 0)} finished, {counts.get('failed', 0)} failed.")
    if outside:
        print("Note: to play these videos in the web app, add this folder to VA_SCAN_DIRS in .env:")
        for f in outside:
            print("  " + f)


def cmd_codes(cfg, args):
    conn = db.connect(cfg.db_path)
    if args.action == "export":
        with open(args.csv, "w", newline="", encoding="utf-8-sig") as f:
            n = db.export_codenames_csv(conn, f)
        print(f"Wrote {n} code names to {args.csv}")
    else:
        with open(args.csv, newline="", encoding="utf-8-sig") as f:
            n = db.import_codenames_csv(conn, f)
        print(f"Imported {n} code names from {args.csv}")


def cmd_reindex(cfg, args):
    db.reindex_all(db.connect(cfg.db_path))
    print("Search index rebuilt.")


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m videoarchive", description="Video Archive")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="start the web app")
    s.add_argument("--host", help="address to listen on (default from VA_HOST, 127.0.0.1)")
    s.add_argument("--port", type=int, help="port (default from VA_PORT, 8000)")
    s = sub.add_parser("scan", help="index folders from the command line")
    s.add_argument("folders", nargs="+")
    s.add_argument("--no-transcribe", action="store_true", help="skip speech-to-text this time")
    s = sub.add_parser("codes", help="import/export code-name descriptions as CSV")
    s.add_argument("action", choices=["import", "export"])
    s.add_argument("csv")
    sub.add_parser("reindex", help="rebuild the search index")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("faster_whisper").setLevel(logging.WARNING)
    cfg = config.from_env()
    cfg.ensure_dirs()
    {"serve": cmd_serve, "scan": cmd_scan, "codes": cmd_codes, "reindex": cmd_reindex}[args.cmd](cfg, args)


if __name__ == "__main__":
    main()
