"""SQLite 進行中紀錄（runtime/state.db）與單一執行鎖。

有沒有做過以 MD 的「已處理」為準；這裡只記「正在跑哪幾張」與對話網址，
供當機重開時寫 log、日後從舊對話撈圖用。
"""
import os
import sqlite3
from datetime import datetime
from pathlib import Path


class Store:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=15, check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS jobs (
            key TEXT PRIMARY KEY, md_path TEXT NOT NULL, tag TEXT NOT NULL,
            status TEXT NOT NULL, conversation_url TEXT,
            started TEXT NOT NULL, updated TEXT NOT NULL)""")
        self.db.commit()

    def _now(self):
        return datetime.now().isoformat(timespec="seconds")

    def mark_running(self, key: str, md_path: str, tag: str) -> None:
        now = self._now()
        self.db.execute("INSERT OR REPLACE INTO jobs VALUES (?,?,?,'running',NULL,?,?)",
                        (key, str(md_path), tag, now, now))
        self.db.commit()

    def set_conversation(self, key: str, url: str) -> None:
        self.db.execute("UPDATE jobs SET conversation_url=?, updated=? WHERE key=?",
                        (url, self._now(), key))
        self.db.commit()

    def clear(self, key: str) -> None:
        self.db.execute("DELETE FROM jobs WHERE key=?", (key,))
        self.db.commit()

    def stale(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT key FROM jobs WHERE status='running' ORDER BY started")]

    def stale_conversations(self) -> dict[str, str]:
        """上次沒跑完的 key → 對話網址／任務代號（沒有就不列）。"""
        return {r[0]: r[1] for r in self.db.execute(
            "SELECT key, conversation_url FROM jobs WHERE status='running' AND conversation_url IS NOT NULL")}

    def clear_all_running(self) -> None:
        self.db.execute("DELETE FROM jobs WHERE status='running'")
        self.db.commit()

    def close(self) -> None:
        self.db.close()


class BusyError(RuntimeError):
    pass


class RunLock:
    """OS byte lock；程式結束時 Windows 會自動釋放。"""

    def __init__(self, path):
        self.path = Path(path)
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = open(self.path, "a+b")
        self.file.seek(0, os.SEEK_END)
        if self.file.tell() == 0:
            self.file.write(b"0")
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            self.file = None
            raise BusyError("already running") from exc
        return self

    def __exit__(self, *args):
        if self.file:
            self.file.close()
