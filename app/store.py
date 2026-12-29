"""Хранилище: состояние диалогов, заказы и статистика для панели (SQLite)."""
import hashlib
import json
import os
import sqlite3
import threading
from datetime import datetime

from .schedule import now_local

STATUSES = ("новый", "принят", "готовится", "выполнен", "отменён")


def guest_code(user: str) -> str:
    """Телефон не храним: только код, по которому номер не восстановить."""
    return hashlib.sha256((os.getenv("HASH_SALT", "") + user).encode()).hexdigest()[:12]


class Store:
    def __init__(self, path: str | None = None):
        self.db = sqlite3.connect(path or os.getenv("DB_PATH", "bot.db"), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock, self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions(guest TEXT PRIMARY KEY, state TEXT, last_bot TEXT, at TEXT);
                CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY AUTOINCREMENT, guest TEXT, data TEXT, status TEXT, at TEXT);
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, guest TEXT, kind TEXT, data TEXT, at TEXT);
                CREATE TABLE IF NOT EXISTS seen(sid TEXT PRIMARY KEY, at TEXT);""")

    def session(self, guest: str):
        with self.lock:
            r = self.db.execute("SELECT * FROM sessions WHERE guest=?", (guest,)).fetchone()
        if not r or (now_local() - datetime.fromisoformat(r["at"])).total_seconds() > 6 * 3600:
            return None, ""
        return json.loads(r["state"]), r["last_bot"]

    def save(self, guest: str, state: dict, last_bot: str):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO sessions VALUES(?,?,?,?)",
                            (guest, json.dumps(state, ensure_ascii=False), last_bot, now_local().isoformat()))

    def add_order(self, guest: str, data: dict) -> str:
        with self.lock, self.db:
            c = self.db.execute("INSERT INTO orders(guest,data,status,at) VALUES(?,?,?,?)",
                                (guest, json.dumps(data, ensure_ascii=False), STATUSES[0], now_local().isoformat()))
        return f"MK-{c.lastrowid:04d}"

    def add_event(self, guest: str, kind: str, data: dict):
        with self.lock, self.db:
            self.db.execute("INSERT INTO events(guest,kind,data,at) VALUES(?,?,?,?)",
                            (guest, kind, json.dumps(data, ensure_ascii=False), now_local().isoformat()))

    def forget(self, guest: str):
        """Гость попросил удалить его данные."""
        with self.lock, self.db:
            for table in ("sessions", "orders", "events"):
                self.db.execute(f"DELETE FROM {table} WHERE guest=?", (guest,))

    def first_time(self, sid: str) -> bool:
        """Meta и Twilio могут прислать сообщение дважды: второе пропускаем.

        Внутри идентификатора Meta бывает номер телефона, поэтому храним только код."""
        sid = guest_code(sid)
        with self.lock, self.db:
            return self.db.execute("INSERT OR IGNORE INTO seen VALUES(?,?)", (sid, now_local().isoformat())).rowcount == 1

    def set_status(self, order_id: int, status: str) -> bool:
        with self.lock, self.db:
            return self.db.execute("UPDATE orders SET status=? WHERE id=?", (status, order_id)).rowcount == 1

    def orders(self, limit=100) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM orders ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{**json.loads(r["data"]), "id": r["id"], "guest": r["guest"], "status": r["status"], "at": r["at"]} for r in rows]

    def events(self, limit=3000) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{**json.loads(r["data"]), "kind": r["kind"], "guest": r["guest"], "at": r["at"]} for r in rows]
