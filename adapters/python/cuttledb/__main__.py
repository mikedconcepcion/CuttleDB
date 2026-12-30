"""CuttleDB from a terminal: ``python -m cuttledb import people.csv``. docs/FILES.md is the page."""
from __future__ import annotations

import argparse
import os
import sys
import time

from . import CuttleDB, CuttleDBError
from ._formats import _clean


def _arguments() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m cuttledb", description="CSV and JSON files, in and out of CuttleDB.")
    s = p.add_subparsers(dest="do", required=True, metavar="import|export")
    i = s.add_parser("import", help="load a file into a table, which is made when it is not there")
    i.add_argument("file")
    i.add_argument("--table", help="the file's name when not given")
    i.add_argument("--type", action="append", default=[], metavar="COLUMN=TYPE",
                   help='as zip=TEXT or id="INTEGER PRIMARY KEY"')
    i.add_argument("--only", metavar="A,B", help="take these columns")
    i.add_argument("--columns", metavar="A,B", help="the names, for a CSV without a header line")
    e = s.add_parser("export", help="write a table, or the answer of a SELECT, to a file")
    e.add_argument("what", metavar="table|SELECT ...")
    e.add_argument("file")
    e.add_argument("--replace", action="store_true", help="the file may be there already")
    for q in (i, e):
        q.add_argument("--format", choices=["csv", "json", "jsonl"], help="when the file's name does not say it")
        q.add_argument("--delimiter", help="between the values of a CSV (\\t for a tab)")
        q.add_argument("--null", default="", help="the text in a CSV that stands for no value, beside the empty one")
        q.add_argument("--encoding", default="utf-8",
                       help="cp1252 for older Excel files; utf-8-sig to write one for Excel")
        q.add_argument("--db", type=int, default=0,
                       help="the database's number (0, which import opens when there is none)")
        q.add_argument("--host", default="127.0.0.1")
        q.add_argument("--port", type=int, default=7780)
        q.add_argument("--auth", default=os.environ.get("CUTTLEDB_AUTH"), help="the token; better in CUTTLEDB_AUTH")
        q.add_argument("--timeout", type=float, default=300.0, help="seconds to wait for an answer")
    return p


def main(argv=None) -> int:
    a = _arguments().parse_args(argv)
    how = {"format": a.format, "encoding": a.encoding, "null": a.null,
           "delimiter": "\t" if a.delimiter == "\\t" else a.delimiter}
    try:
        with CuttleDB.connect(a.host, a.port, auth=a.auth, timeout=a.timeout) as db:
            t = time.perf_counter()
            if a.do == "export":
                if os.path.exists(a.file) and not a.replace: raise ValueError(f"{a.file} is there already (--replace)")
                n = db.export_file(a.db, a.what, a.file, **how)
                print(f"{a.file}: {n:,} rows in {time.perf_counter() - t:.1f} s")
                return 0
            types = dict(x.partition("=")[::2] for x in a.type)
            if not all(types.values()): raise ValueError("--type takes COLUMN=TYPE")
            _database(db, a.db)
            table = a.table or _clean(os.path.splitext(os.path.basename(a.file))[0], 1)
            n, made = db._import_file(a.db, table, a.file, how.pop("format"), how.pop("encoding"), how.pop("delimiter"),
                                      types=types or None, only=a.only and a.only.split(","),
                                      columns=a.columns and a.columns.split(","), null=a.null)
            if made: print(made + ";")
            print(f"{table}: {n:,} rows in {time.perf_counter() - t:.1f} s")
            return 0
    except (ValueError, OSError, CuttleDBError) as e:
        print(f"{a.file}: {e}" if a.do == "import" else str(e), file=sys.stderr)
        return 1


def _database(db: CuttleDB, number: int) -> None:
    """The first database is opened when the server has none yet."""
    try:
        db.sql(number, "SHOW TABLES")
    except CuttleDBError:
        if number != 0 or db.open() != 0: raise ValueError(f"no database {number}") from None


if __name__ == "__main__":
    sys.exit(main())
