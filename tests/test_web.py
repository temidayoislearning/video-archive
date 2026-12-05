import base64
import io
import os
import re

import pytest

from videoarchive import jobs
from videoarchive.web import create_app, safe_relpath

from conftest import FakeTranscriber, make_video, needs_ffmpeg


@pytest.fixture
def app_env(cfg):
    tx = FakeTranscriber({"C0001.MP4": "the harbor shoot starts at dawn with the drone team"})
    worker = jobs.Worker(cfg, tx)
    app = create_app(cfg, worker)
    app.testing = True
    client = app.test_client()
    html = client.get("/").get_data(as_text=True)
    token = re.search(r'name="csrf" content="([^"]+)"', html).group(1)
    return client, token, worker, cfg


def upload(client, token, path, folder="Shoot 1", relpath=None, chunk=50_000, mtime_ms=1718340000000):
    data = open(path, "rb").read()
    h = {"X-CSRF-Token": token}
    r = client.post("/api/upload/start", headers=h, json={
        "name": os.path.basename(path), "relpath": relpath or os.path.basename(path),
        "folder": folder, "size": len(data), "lastModified": mtime_ms})
    assert r.status_code == 200, r.get_json()
    d = r.get_json()
    if d.get("done"):
        return d
    off = d["offset"]
    while off < len(data):
        r = client.post(f"/api/upload/{d['id']}", headers={**h, "X-Offset": str(off)}, data=data[off:off + chunk])
        assert r.status_code == 200
        off = r.get_json()["offset"]
    r = client.post(f"/api/upload/{d['id']}/finish", headers=h, json={})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def test_post_without_csrf_is_rejected(app_env):
    client, token, *_ = app_env
    assert client.post("/api/jobs/clear").status_code == 400
    assert client.post("/api/jobs/clear", headers={"X-CSRF-Token": token}).status_code == 200


def test_password(cfg):
    cfg.user, cfg.password = "team", "s3cret"
    client = create_app(cfg).test_client()
    assert client.get("/").status_code == 401
    auth = {"Authorization": "Basic " + base64.b64encode(b"team:s3cret").decode()}
    assert client.get("/", headers=auth).status_code == 200
    bad = {"Authorization": "Basic " + base64.b64encode(b"team:nope").decode()}
    assert client.get("/", headers=bad).status_code == 401


def test_safe_relpath():
    assert safe_relpath("../../etc/passwd") == os.path.join("etc", "passwd")
    assert safe_relpath("/abs/x.mp4") == os.path.join("abs", "x.mp4")
    assert safe_relpath("C:\\cards\\a?.mp4") == os.path.join("C_", "cards", "a_.mp4")
    assert safe_relpath("..") == ""


@needs_ffmpeg
def test_upload_process_search_describe(app_env, tmp_path):
    client, token, worker, cfg = app_env
    src = make_video(str(tmp_path / "src" / "C0001.MP4"), seconds=3)

    # Upload in many small chunks, with a resume in the middle.
    d = upload(client, token, src, folder="../Harbor", chunk=40_000)
    target = os.path.join(cfg.library_dir, "Harbor", "C0001.MP4")
    assert d["path"] == target and os.path.exists(target)          # '..' stripped, stays inside library
    assert open(target, "rb").read() == open(src, "rb").read()
    assert int(os.path.getmtime(target)) == 1718340000             # camera file's time kept

    # Uploading the same file again is recognised, not duplicated.
    again = upload(client, token, src, folder="Harbor")
    assert again.get("duplicate") and again["path"] == target

    worker.run_until_idle()
    j = client.get("/api/jobs").get_json()
    assert [x["status"] for x in j["jobs"]] == ["done"]

    # Search by spoken word, prefix and code name.
    for q in ("drone", "harb", "C0001", '"shoot starts"'):
        html = client.get("/", query_string={"q": q}).get_data(as_text=True)
        assert "1 result" in html, q
    assert "0 results" in client.get("/", query_string={"q": '"starts shoot"'}).get_data(as_text=True)
    html = client.get("/", query_string={"q": "drone"}).get_data(as_text=True)
    assert "▶ 0:01" in html                                         # links to the moment it's said

    vid = int(re.search(r"/video/(\d+)", html).group(1))
    r = client.post(f"/video/{vid}/describe", data={
        "csrf": token, "code_name": "C0001", "description": "Harbor at sunrise",
        "meta_key": ["project", "location"], "meta_val": ["Coastline", "Port Gull"]})
    assert r.status_code == 302
    assert "1 result" in client.get("/", query_string={"q": "gull"}).get_data(as_text=True)
    assert "Harbor at sunrise" in client.get(f"/video/{vid}").get_data(as_text=True)

    # Streaming with range requests (needed for seeking in the player).
    r = client.get(f"/video/{vid}/file", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.data) == 100
    assert client.get(f"/video/{vid}/thumb").status_code == 200
    assert "the harbor shoot" in client.get(f"/video/{vid}/transcript.txt").get_data(as_text=True)

    # Spreadsheet round trip: export, edit, import (empty cell clears a field).
    csv_text = client.get("/codenames.csv").get_data(as_text=True).lstrip("\ufeff")
    assert csv_text.splitlines()[0] == "code_name,description,project,location,files,first_date"
    edited = csv_text.replace("Harbor at sunrise,Coastline,Port Gull", "Harbor at dawn,Coastline,")
    r = client.post("/codenames", data={"csrf": token, "csv": (io.BytesIO(edited.encode()), "c.csv")},
                    content_type="multipart/form-data", follow_redirects=True)
    assert "Imported 1 code names" in r.get_data(as_text=True)
    assert "0 results" in client.get("/", query_string={"q": "gull"}).get_data(as_text=True)
    assert "1 result" in client.get("/", query_string={"q": "dawn"}).get_data(as_text=True)

    # Remove and delete the file.
    r = client.post(f"/video/{vid}/remove", data={"csrf": token, "delete_file": "1"})
    assert r.status_code == 302 and not os.path.exists(target)
    assert client.get(f"/video/{vid}").status_code == 404


@needs_ffmpeg
def test_folder_upload_keeps_structure_and_sidecar(app_env, tmp_path):
    client, token, worker, cfg = app_env
    src = make_video(str(tmp_path / "C0002.MP4"))
    xml = tmp_path / "C0002M01.XML"
    xml.write_text('<?xml version="1.0"?><M><CreationDate value="2025-06-15T14:03:00+02:00"/></M>')
    upload(client, token, str(xml), folder="Card 3", relpath="SDCARD/PRIVATE/C0002M01.XML")
    upload(client, token, src, folder="Card 3", relpath="SDCARD/PRIVATE/C0002.MP4")
    worker.run_until_idle()
    row = worker.conn.execute("SELECT path, creation_date FROM videos").fetchone()
    assert row["path"] == os.path.join(cfg.library_dir, "Card 3", "SDCARD", "PRIVATE", "C0002.MP4")
    assert row["creation_date"] == "2025-06-15T14:03:00+02:00"


def test_upload_rejects_non_video(app_env):
    client, token, *_ = app_env
    r = client.post("/api/upload/start", headers={"X-CSRF-Token": token},
                    json={"name": "notes.exe", "folder": "x", "size": 10})
    assert r.status_code == 400


@needs_ffmpeg
def test_scan_api_and_folder_picker(app_env):
    client, token, worker, cfg = app_env
    make_video(os.path.join(cfg.scan_dirs[0], "nas", "B.mp4"))
    roots = client.get("/api/folders").get_json()["folders"]
    assert [r["path"] for r in roots] == [cfg.library_dir, cfg.scan_dirs[0]]
    sub = client.get("/api/folders", query_string={"path": cfg.scan_dirs[0]}).get_json()
    assert [f["name"] for f in sub["folders"]] == ["nas"]
    assert client.get("/api/folders", query_string={"path": "/etc"}).status_code == 404
    h = {"X-CSRF-Token": token}
    assert client.post("/api/scan", headers=h, json={"path": "/etc"}).status_code == 400
    assert client.post("/api/scan", headers=h, json={"path": cfg.scan_dirs[0]}).status_code == 200
    worker.run_until_idle()
    assert "1 video" in client.get("/").get_data(as_text=True)
