"""Copy the live SQLite DB into a consistent snapshot that is safe to commit."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import sys


def digest(path: str) -> str:
    if not os.path.exists(path):
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    src, dst = sys.argv[1], sys.argv[2]
    if not os.path.exists(src):
        print("no live db")
        return

    parent = os.path.dirname(dst)
    if parent:
        os.makedirs(parent, exist_ok=True)

    tmp = dst + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)

    con = sqlite3.connect(src, timeout=30)
    out = sqlite3.connect(tmp)
    with out:
        con.backup(out)
    out.close()
    con.close()

    if digest(tmp) != digest(dst):
        os.replace(tmp, dst)
        print("snapshot updated")
    else:
        os.remove(tmp)
        print("snapshot unchanged")


if __name__ == "__main__":
    main()
