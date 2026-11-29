"""Edit code-name descriptions with a spreadsheet.

    python -m videoindex.codenames export codenames.csv   # every code name, ready to fill in
    python -m videoindex.codenames import codenames.csv   # load your edits back

Open the CSV in Excel, Numbers or Google Sheets, fill in the description
column (add any extra columns you like: project, location, people …), save
as CSV, and import. Then re-run the site export.
"""
import argparse
import csv
import json
import sys

from . import db


def export_csv(conn, path):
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
    # utf-8-sig so Excel opens accented characters correctly
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["code_name", "description", *extra, "files", "first_date"])
        for r in rows:
            meta = json.loads(r["metadata"] or "{}")
            w.writerow([r["code_name"], r["description"], *[meta.get(k, "") for k in extra],
                        r["files"], (r["first_date"] or "")[:10]])
    return len(rows)


def main(argv=None):
    p = argparse.ArgumentParser(description="Import or export code-name descriptions as CSV.")
    p.add_argument("action", choices=["import", "export"])
    p.add_argument("csv")
    p.add_argument("--db", default=db.default_db_path())
    a = p.parse_args(argv)
    conn = db.connect(a.db)
    if a.action == "export":
        n = export_csv(conn, a.csv)
        print(f"Wrote {n} code names to {a.csv}", file=sys.stderr)
    else:
        with open(a.csv, newline="", encoding="utf-8-sig") as f:
            n = db.import_codenames_csv(conn, f, ignore={"files", "first_date"})
        print(f"Imported {n} code names from {a.csv}", file=sys.stderr)


if __name__ == "__main__":
    main()
