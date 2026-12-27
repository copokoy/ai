"""Penyimpanan bot (SQLite): kredit user, tagihan, dan pemakaian harian."""

import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Union

from payment import WIB

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id      INTEGER PRIMARY KEY,
    credits INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
    id         TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    chat_id    INTEGER NOT NULL,
    amount     INTEGER NOT NULL,
    credits    INTEGER NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending',  -- pending, expired, paid, review
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS payments_user ON payments (user_id, status);
CREATE TABLE IF NOT EXISTS usage (
    user_id INTEGER NOT NULL,
    day     TEXT NOT NULL,
    count   INTEGER NOT NULL,
    PRIMARY KEY (user_id, day)
);
"""


def _today() -> str:
    return datetime.now(WIB).date().isoformat()


class Storage:
    def __init__(self, path: Union[str, Path], free_credits: int = 0):
        self.free_credits = free_credits
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # --- Kredit ---

    def _ensure_user(self, user_id: int) -> None:
        """Daftarkan user baru beserta kredit gratisnya (hanya sekali per akun)."""
        self.db.execute("INSERT OR IGNORE INTO users VALUES (?, ?)", (user_id, self.free_credits))

    def credits(self, user_id: int) -> int:
        with self.db:
            self._ensure_user(user_id)
        return self.db.execute("SELECT credits FROM users WHERE id = ?", (user_id,)).fetchone()[0]

    def use_credit(self, user_id: int) -> None:
        with self.db:
            self.db.execute("UPDATE users SET credits = credits - 1 WHERE id = ? AND credits > 0", (user_id,))

    # --- Pemakaian harian (hari berganti pukul 00.00 WIB) ---

    def usage_today(self, user_id: int) -> int:
        row = self.db.execute(
            "SELECT count FROM usage WHERE user_id = ? AND day = ?", (user_id, _today())
        ).fetchone()
        return row[0] if row else 0

    def add_usage(self, user_id: int) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO usage VALUES (?, ?, 1) ON CONFLICT (user_id, day) DO UPDATE SET count = count + 1",
                (user_id, _today()),
            )

    # --- Tagihan ---

    def add_payment(
        self, payment_id: str, user_id: int, chat_id: int, amount: int, credits: int, expires_at: float
    ) -> sqlite3.Row:
        with self.db:
            self.db.execute(
                "INSERT INTO payments (id, user_id, chat_id, amount, credits, created_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (payment_id, user_id, chat_id, amount, credits, time.time(), expires_at),
            )
        return self.db.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()

    def active_payments(self, user_id: int) -> int:
        """Jumlah tagihan yang masih bisa dibayar."""
        return self.db.execute(
            "SELECT COUNT(*) FROM payments WHERE user_id = ? AND status = 'pending' AND expires_at > ?",
            (user_id, time.time()),
        ).fetchone()[0]

    def unpaid_payments(self, user_id: Union[int, None] = None, max_age: float = 86400) -> list[sqlite3.Row]:
        """Tagihan yang belum lunas, termasuk yang expired. user_id kosong = semua user."""
        return self.db.execute(
            "SELECT * FROM payments WHERE status IN ('pending', 'expired') AND created_at > ?"
            " AND (? IS NULL OR user_id = ?) ORDER BY created_at",
            (time.time() - max_age, user_id, user_id),
        ).fetchall()

    def mark_paid(self, payment_id: str) -> bool:
        """Tandai lunas + tambah kredit dalam satu transaksi. False bila sudah pernah diproses."""
        with self.db:
            changed = self.db.execute(
                "UPDATE payments SET status = 'paid' WHERE id = ? AND status IN ('pending', 'expired')",
                (payment_id,),
            ).rowcount
            if not changed:
                return False
            row = self.db.execute("SELECT user_id, credits FROM payments WHERE id = ?", (payment_id,)).fetchone()
            self._ensure_user(row["user_id"])
            self.db.execute(
                "UPDATE users SET credits = credits + ? WHERE id = ?", (row["credits"], row["user_id"])
            )
        return True

    def mark_review(self, payment_id: str) -> bool:
        """Dibayar tetapi tidak sesuai, perlu diperiksa admin. False bila sudah pernah diproses."""
        with self.db:
            return self.db.execute(
                "UPDATE payments SET status = 'review' WHERE id = ? AND status IN ('pending', 'expired')",
                (payment_id,),
            ).rowcount > 0

    def mark_expired(self, payment_id: str) -> bool:
        with self.db:
            return self.db.execute(
                "UPDATE payments SET status = 'expired' WHERE id = ? AND status = 'pending'", (payment_id,)
            ).rowcount > 0
