"""WAL guard (2026-11-28: the -wal file grew to 6.4 GB in two hours and filled the disk: a connection kept one read
transaction open, so no checkpoint could move the WAL back into the database).

Every CHECK_S a side thread runs a PASSIVE checkpoint on its own connection (never blocks a writer) and reads the size
of the -wal file:
- above DUMP_BYTES: the stack of every thread is written to stderr (the log) once per DUMP_EVERY_S, to find the
  connection that holds the old snapshot;
- above EXIT_BYTES, or less than MIN_FREE_BYTES left on the disk: the stacks are written and the process exits
  (code 3); run_kol_radar.ps1 starts it again in 10 s, the last connection to close folds the WAL into the database.
INSIDER_WAL_GUARD=0 turns it off. Read only on the data (a checkpoint only copies committed pages)."""
from __future__ import annotations

import faulthandler
import os
import shutil
import sqlite3
import sys
import threading
import time
from pathlib import Path

CHECK_S = 60
DUMP_BYTES = 1 << 30                 # 1 GB
EXIT_BYTES = 4 << 30                 # 4 GB
MIN_FREE_BYTES = 2 << 30             # 2 GB
DUMP_EVERY_S = 1800


class WalGuard:
    def __init__(self, db_path: str | Path, exit_fn=os._exit, now=time.time, out=None):
        self.db, self.exit_fn, self.now, self.out = str(db_path), exit_fn, now, out
        self.last_dump = float("-inf")
        self.stat = {"wal_mb": None, "checkpoint": None, "dumps": 0, "free_gb": None, "error": None}

    def _dump(self, why: str) -> None:
        f = self.out or sys.stderr
        print(f"[walguard] {why}: stack of every thread", file=f, flush=True)
        try:
            faulthandler.dump_traceback(file=f, all_threads=True)
        except (ValueError, OSError, AttributeError):          # a stream without a file descriptor (tests)
            import traceback
            for tid, fr in sys._current_frames().items():
                print(f"--- thread {tid}", file=f)
                traceback.print_stack(fr, file=f)
        f.flush()
        self.last_dump = self.now()
        self.stat["dumps"] += 1

    def check(self) -> str | None:
        """One look; returns 'dump' / 'exit' / None."""
        wal = Path(self.db + "-wal")
        size = wal.stat().st_size if wal.exists() else 0
        free = shutil.disk_usage(Path(self.db).parent).free
        self.stat.update(wal_mb=round(size / 2**20), free_gb=round(free / 2**30, 2))
        try:
            c = sqlite3.connect(self.db, timeout=5)
            try:
                self.stat["checkpoint"] = list(c.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone())
            finally:
                c.close()
            self.stat["error"] = None
        except sqlite3.Error as e:
            self.stat["error"] = f"{type(e).__name__}: {str(e)[:80]}"
        if size > EXIT_BYTES or (size > 0 and free < MIN_FREE_BYTES):
            self._dump(f"WAL {size / 2**30:.1f} GB, disk free {free / 2**30:.1f} GB: restarting")
            self.exit_fn(3)
            return "exit"
        if size > DUMP_BYTES and self.now() - self.last_dump >= DUMP_EVERY_S:
            self._dump(f"WAL {size / 2**30:.1f} GB, checkpoint {self.stat['checkpoint']}")
            return "dump"
        return None

    def run(self, stop: threading.Event) -> None:
        while not stop.wait(CHECK_S):
            try:
                self.check()
            except Exception as e:                               # never stops
                self.stat["error"] = f"{type(e).__name__}: {str(e)[:80]}"


def start(db_path: str | Path) -> WalGuard | None:
    if os.environ.get("INSIDER_WAL_GUARD") == "0":
        return None
    g = WalGuard(db_path)
    threading.Thread(target=g.run, args=(threading.Event(),), daemon=True, name="walguard").start()
    return g

def startup_checkpoint(db_path: str | Path, timeout_s: float = 900.0, out=None) -> tuple | None:
    """Before any thread opens the database (2026-12-03: a 4.7 GB -wal made every start fail with "database is locked"
    for 3 h: the background backup and the store raced through the slow WAL recovery and the store gave up after 30 s).
    One connection, nothing else open yet: fold the WAL into the database and truncate it. Copies committed pages only."""
    p = Path(db_path)
    wal = Path(f"{p}-wal")
    if not p.is_file() or not wal.is_file() or wal.stat().st_size < (64 << 20):
        return None
    out = out or sys.stderr
    size, t = wal.stat().st_size, time.time()
    try:
        db = sqlite3.connect(str(p), timeout=timeout_s)
        try:
            db.execute(f"PRAGMA busy_timeout={int(timeout_s * 1000)}")
            r = tuple(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
        finally:
            db.close()
    except sqlite3.Error as e:                                 # never blocks the start: the old path still runs
        print(f"[insiders] WAL lúc khởi động {size >> 20} MB: không gộp được ({e})", file=out, flush=True)
        return None
    print(f"[insiders] WAL lúc khởi động {size >> 20} MB: đã gộp vào DB trong {time.time() - t:.0f} s {r}", file=out, flush=True)
    return r

