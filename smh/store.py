"""SQLite price history (data/prices.db) and the editable staples list (data/config.json)."""
from __future__ import annotations

import json
import sqlite3
import statistics
from datetime import date, timedelta
from pathlib import Path

DEFAULT = {
    # what the parents cook with every week; edit here or with /staples add|del
    "staples": ["rice", "cooking oil", "eggs", "chicken", "pork", "fish fillet", "prawns", "choy sum",
                "tofu", "soy sauce", "noodles", "onion", "tomato", "milk"],
    # brands the family trusts: marked with a star so a cheap unknown brand never hides a good one
    "brands": {"rice": ["Thai Hom Mali", "Royal Umbrella", "SongHe", "Golden Peony"],
               "cooking oil": ["Knife", "Naturel", "Simply"],
               "eggs": ["Pasar", "Seng Choon", "Chew"],
               "soy sauce": ["Kikkoman", "Lee Kum Kee", "Tai Hua"],
               "tofu": ["Unicurd", "Fortune", "Yeo"],
               "milk": ["Meiji", "Marigold", "Farmhouse"]},
}


class Store:
    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        self.cfg_path = data_dir / "config.json"
        # several readers (page views, health checks) and writers (the refreshes, a manual `smh refresh` in another process)
        # share this file: WAL lets readers and the writer run side by side; a busy writer is waited for, not an error
        self.db = sqlite3.connect(data_dir / "prices.db", isolation_level=None, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        if self.db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            self.db.execute("PRAGMA journal_mode=WAL")   # stored in the file: done once
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "prices" not in tables:   # schema work only when something is missing: opening for a page view stays read-only
            self.db.execute("CREATE TABLE prices(day TEXT, query TEXT, name TEXT, price REAL, was REAL, "
                            "promo TEXT, url TEXT, unit_price REAL, unit TEXT, PRIMARY KEY(day, url))")
        cols = {c["name"] for c in self.db.execute("PRAGMA table_info(prices)")}
        if "image" not in cols:   # added 2026-10-08 (web page photos)
            self.db.execute("ALTER TABLE prices ADD COLUMN image TEXT DEFAULT ''")
        if "sold" not in cols:   # added 2026-10-09 (RedMart sales counts)
            self.db.execute("ALTER TABLE prices ADD COLUMN sold INTEGER")
        if "alerts" not in tables:
            self.db.execute("CREATE TABLE alerts(url TEXT, promo TEXT, day TEXT, PRIMARY KEY(url, promo))")

    # ---- promo alerts: one alert per (product, promo text), re-alert only after `days` ----
    def promo_seen(self, url: str, promo: str, today: date, days: int = 14) -> bool:
        row = self.db.execute("SELECT day FROM alerts WHERE url=? AND promo=?", (url, promo)).fetchone()
        return bool(row) and row["day"] >= (today - timedelta(days=days)).isoformat()

    def new_promo_urls(self, day: date) -> set[str]:
        """Products whose promo was first seen on `day` (🆕 on the Promotions tab)."""
        return {r["url"] for r in self.db.execute("SELECT url FROM alerts WHERE day=?", (day.isoformat(),))}

    def promo_mark(self, url: str, promo: str, today: date) -> None:
        self.db.execute("INSERT OR REPLACE INTO alerts VALUES(?,?,?)", (url, promo, today.isoformat()))

    # ---- config ----
    def config(self) -> dict:
        if not self.cfg_path.exists():
            self.save_config(DEFAULT)
        return json.loads(self.cfg_path.read_text(encoding="utf-8"))

    def save_config(self, cfg: dict) -> None:
        tmp = self.cfg_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.cfg_path)

    # ---- prices ----
    def save(self, day: date, query: str, rows: list[dict]) -> None:
        self.db.executemany(
            "INSERT OR REPLACE INTO prices(day, query, name, price, was, promo, url, unit_price, unit, image, sold) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [(day.isoformat(), query, r["name"], r["price"], r["was"], r["promo"], r["url"], r["unit_price"], r["unit"], r.get("image") or "",
              r.get("sold"))
             for r in rows])

    def previous(self, query: str, before: date) -> dict[str, float]:
        """url -> unit price from the most recent run before `before` (last week's report, normally)."""
        row = self.db.execute("SELECT MAX(day) d FROM prices WHERE query=? AND day<?", (query, before.isoformat())).fetchone()
        if not row or not row["d"]:
            return {}
        return {r["url"]: r["unit_price"] for r in self.db.execute(
            "SELECT url, unit_price FROM prices WHERE query=? AND day=? AND unit_price IS NOT NULL", (query, row["d"]))}

    def low(self, url: str, before: date, weeks: int = 8) -> float | None:
        """Lowest unit price seen for this product in the `weeks` before `before` (None if never seen)."""
        row = self.db.execute("SELECT MIN(unit_price) m FROM prices WHERE url=? AND day<? AND day>=?",
                              (url, before.isoformat(), (before - timedelta(weeks=weeks)).isoformat())).fetchone()
        return row["m"] if row else None

    def usual(self, query: str, before: date, days: int = 28, least: int = 7) -> dict[str, float]:
        """url -> the product's usual price: its median over the `days` before `before`, for products seen on at least
        `least` of those days. A "promotion" at that price is the normal price with a sticker on it.
        ponytail: one scan of 4 weeks of rows per item (about +0.3 s on a page view at 135,000 rows); share one scan
        or add an index on (query, day) when the page feels slow."""
        seen: dict[str, list[float]] = {}
        for r in self.db.execute("SELECT url, price FROM prices WHERE query=? AND day<? AND day>=?",
                                 (query, before.isoformat(), (before - timedelta(days=days)).isoformat())):
            seen.setdefault(r["url"], []).append(r["price"])
        return {u: statistics.median(p) for u, p in seen.items() if len(p) >= least}
