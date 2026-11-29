"""Tiny helper for infra/copy-data.ps1 (kept in a file: Windows PowerShell mangles quotes in inline Python).

    python infra/sqlite_tool.py backup <src.db> <dst.db>   clean self-contained copy (folds in WAL), DELETE journal
    python infra/sqlite_tool.py count <db>                 number of sessions (0 if the table doesn't exist)
"""
import sqlite3
import sys


def backup(src: str, dst: str) -> None:
    s, d = sqlite3.connect(src), sqlite3.connect(dst)
    s.backup(d)
    d.execute("PRAGMA journal_mode=DELETE")  # safe on Azure's network storage
    d.commit()
    d.close()
    s.close()


def count(path: str) -> int:
    c = sqlite3.connect(path)
    try:
        has = c.execute("select count(*) from sqlite_master where type='table' and name='sessions'").fetchone()[0]
        return c.execute("select count(*) from sessions").fetchone()[0] if has else 0
    finally:
        c.close()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "backup" and len(sys.argv) == 4:
        backup(sys.argv[2], sys.argv[3])
    elif cmd == "count" and len(sys.argv) == 3:
        print(count(sys.argv[2]))
    else:
        sys.exit(__doc__)
