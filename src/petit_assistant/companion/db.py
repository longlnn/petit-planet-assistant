"""SQLite companion database for Petit Planet (Daily tasks, Crop timers, Neighbors, Recipes, Inventory, Events)."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Iterator


class CompanionDB:
    def __init__(self, db_path: Path, seed_path: Path | None = None) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.seed_path = Path(seed_path) if seed_path else None
        self._lock = threading.RLock()
        self._init_schema()
        if self.seed_path and self.seed_path.exists():
            self._seed_if_empty(self.seed_path)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS daily_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'general',
                    notes TEXT NOT NULL DEFAULT '',
                    completed INTEGER NOT NULL DEFAULT 0,
                    completed_date TEXT DEFAULT NULL
                );

                CREATE TABLE IF NOT EXISTS crop_timers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    crop_name TEXT NOT NULL,
                    plot_label TEXT NOT NULL DEFAULT '',
                    planted_at REAL NOT NULL,
                    ready_at REAL NOT NULL,
                    harvested INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS neighbors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    species TEXT NOT NULL DEFAULT 'Fuzzy Neighbor',
                    affinity_level INTEGER NOT NULL DEFAULT 1,
                    favorite_gifts_json TEXT NOT NULL DEFAULT '[]',
                    disliked_gifts_json TEXT NOT NULL DEFAULT '[]',
                    notes TEXT NOT NULL DEFAULT '',
                    gifted_date TEXT DEFAULT NULL,
                    talked_date TEXT DEFAULT NULL
                );

                CREATE TABLE IF NOT EXISTS recipes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'Món ăn',
                    ingredients_json TEXT NOT NULL DEFAULT '{}',
                    buff TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS inventory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_name TEXT NOT NULL UNIQUE,
                    category TEXT NOT NULL DEFAULT 'Nguyên liệu',
                    quantity INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    event_type TEXT NOT NULL DEFAULT 'custom',
                    schedule_text TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    done INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS flower_collection (
                    flower_id TEXT PRIMARY KEY,
                    collected INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT ''
                );
                """
            )

    def _seed_if_empty(self, seed_path: Path) -> None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = 'seeded'").fetchone()
            if row is not None:
                return
            with seed_path.open("r", encoding="utf-8") as fh:
                seed = json.load(fh)

            for t in seed.get("daily_tasks", []):
                conn.execute(
                    "INSERT INTO daily_tasks (title, category, notes) VALUES (?, ?, ?)",
                    (t["title"], t.get("category", "general"), t.get("notes", "")),
                )
            for nb in seed.get("neighbors", []):
                conn.execute(
                    """
                    INSERT INTO neighbors (name, species, affinity_level, favorite_gifts_json, disliked_gifts_json, notes)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        nb["name"],
                        nb.get("species", "Fuzzy Neighbor"),
                        int(nb.get("affinity_level", 1)),
                        json.dumps(nb.get("favorite_gifts", []), ensure_ascii=False),
                        json.dumps(nb.get("disliked_gifts", []), ensure_ascii=False),
                        nb.get("notes", ""),
                    ),
                )
            for rec in seed.get("recipes", []):
                conn.execute(
                    """
                    INSERT INTO recipes (name, category, ingredients_json, buff, notes)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        rec["name"],
                        rec.get("category", "Món ăn"),
                        json.dumps(rec.get("ingredients", {}), ensure_ascii=False),
                        rec.get("buff", ""),
                        rec.get("notes", ""),
                    ),
                )
            for inv in seed.get("inventory", []):
                conn.execute(
                    "INSERT OR IGNORE INTO inventory (item_name, category, quantity) VALUES (?, ?, ?)",
                    (inv["item_name"], inv.get("category", "Nguyên liệu"), int(inv.get("quantity", 0))),
                )
            for ev in seed.get("events", []):
                conn.execute(
                    "INSERT INTO events (title, event_type, schedule_text, notes) VALUES (?, ?, ?, ?)",
                    (ev["title"], ev.get("event_type", "custom"), ev.get("schedule_text", ""), ev.get("notes", "")),
                )
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('seeded', '1')")

    @staticmethod
    def _today_str() -> str:
        return date.today().isoformat()

    # -------------------- Daily Tasks --------------------
    def list_daily_tasks(self) -> list[dict[str, Any]]:
        today = self._today_str()
        with self._lock, self._connect() as conn:
            # Auto-reset tasks completed on previous days
            conn.execute(
                "UPDATE daily_tasks SET completed = 0, completed_date = NULL WHERE completed = 1 AND completed_date != ?",
                (today,),
            )
            rows = conn.execute("SELECT * FROM daily_tasks ORDER BY id ASC").fetchall()
            return [dict(r) for r in rows]

    def add_daily_task(self, title: str, category: str = "general", notes: str = "") -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO daily_tasks (title, category, notes) VALUES (?, ?, ?)",
                (title.strip(), category.strip() or "general", notes.strip()),
            )
            row = conn.execute("SELECT * FROM daily_tasks WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def toggle_daily_task(self, task_id: int, completed: bool | None = None) -> dict[str, Any] | None:
        today = self._today_str()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM daily_tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                return None
            new_val = (not bool(row["completed"])) if completed is None else bool(completed)
            conn.execute(
                "UPDATE daily_tasks SET completed = ?, completed_date = ? WHERE id = ?",
                (1 if new_val else 0, today if new_val else None, task_id),
            )
            updated = conn.execute("SELECT * FROM daily_tasks WHERE id = ?", (task_id,)).fetchone()
            return dict(updated)

    def delete_daily_task(self, task_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM daily_tasks WHERE id = ?", (task_id,))
            return cur.rowcount > 0

    # -------------------- Crop Timers --------------------
    def list_crop_timers(self, include_harvested: bool = False) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock, self._connect() as conn:
            sql = "SELECT * FROM crop_timers"
            if not include_harvested:
                sql += " WHERE harvested = 0"
            sql += " ORDER BY ready_at ASC"
            rows = conn.execute(sql).fetchall()
            result = []
            for r in rows:
                d = dict(r)
                rem = max(0.0, float(d["ready_at"]) - now)
                d["remaining_seconds"] = int(round(rem))
                d["is_ready"] = rem <= 0.0 and not bool(d["harvested"])
                d["ready_at_iso"] = datetime.fromtimestamp(d["ready_at"]).strftime("%H:%M:%S")
                result.append(d)
            return result

    def add_crop_timer(self, crop_name: str, plot_label: str = "", growth_minutes: float = 45.0) -> dict[str, Any]:
        now = time.time()
        ready_at = now + max(0.1, float(growth_minutes)) * 60.0
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO crop_timers (crop_name, plot_label, planted_at, ready_at) VALUES (?, ?, ?, ?)",
                (crop_name.strip(), plot_label.strip(), now, ready_at),
            )
            row = conn.execute("SELECT * FROM crop_timers WHERE id = ?", (cur.lastrowid,)).fetchone()
            d = dict(row)
            d["remaining_seconds"] = max(0, int(round(ready_at - now)))
            d["is_ready"] = False
            d["ready_at_iso"] = datetime.fromtimestamp(ready_at).strftime("%H:%M:%S")
            return d

    def harvest_crop_timer(self, timer_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE crop_timers SET harvested = 1 WHERE id = ?", (timer_id,))
            return cur.rowcount > 0

    def delete_crop_timer(self, timer_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM crop_timers WHERE id = ?", (timer_id,))
            return cur.rowcount > 0

    # -------------------- Neighbors --------------------
    def list_neighbors(self) -> list[dict[str, Any]]:
        today = self._today_str()
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM neighbors ORDER BY affinity_level DESC, name ASC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["favorite_gifts"] = json.loads(d.pop("favorite_gifts_json") or "[]")
                d["disliked_gifts"] = json.loads(d.pop("disliked_gifts_json") or "[]")
                d["gifted_today"] = d["gifted_date"] == today
                d["talked_today"] = d["talked_date"] == today
                out.append(d)
            return out

    def add_neighbor(
        self,
        name: str,
        species: str = "Fuzzy Neighbor",
        affinity_level: int = 1,
        favorite_gifts: list[str] | None = None,
        disliked_gifts: list[str] | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO neighbors (name, species, affinity_level, favorite_gifts_json, disliked_gifts_json, notes)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    name.strip(),
                    species.strip() or "Fuzzy Neighbor",
                    int(affinity_level),
                    json.dumps(favorite_gifts or [], ensure_ascii=False),
                    json.dumps(disliked_gifts or [], ensure_ascii=False),
                    notes.strip(),
                ),
            )
            nid = cur.lastrowid
        return next(n for n in self.list_neighbors() if n["id"] == nid)

    def update_neighbor_interaction(
        self,
        neighbor_id: int,
        gifted_today: bool | None = None,
        talked_today: bool | None = None,
        affinity_level: int | None = None,
    ) -> dict[str, Any] | None:
        today = self._today_str()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM neighbors WHERE id = ?", (neighbor_id,)).fetchone()
            if row is None:
                return None
            new_gifted = row["gifted_date"]
            new_talked = row["talked_date"]
            new_aff = int(row["affinity_level"])
            if gifted_today is not None:
                new_gifted = today if gifted_today else None
            if talked_today is not None:
                new_talked = today if talked_today else None
            if affinity_level is not None:
                new_aff = max(0, int(affinity_level))
            conn.execute(
                "UPDATE neighbors SET gifted_date = ?, talked_date = ?, affinity_level = ? WHERE id = ?",
                (new_gifted, new_talked, new_aff, neighbor_id),
            )
        return next((n for n in self.list_neighbors() if n["id"] == neighbor_id), None)

    def delete_neighbor(self, neighbor_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM neighbors WHERE id = ?", (neighbor_id,))
            return cur.rowcount > 0

    # -------------------- Inventory & Recipes --------------------
    def list_inventory(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM inventory ORDER BY category ASC, item_name ASC").fetchall()
            return [dict(r) for r in rows]

    def upsert_inventory_item(self, item_name: str, quantity: int, category: str = "Nguyên liệu") -> dict[str, Any]:
        clean = item_name.strip()
        qty = max(0, int(quantity))
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO inventory (item_name, category, quantity)
                VALUES (?, ?, ?)
                ON CONFLICT(item_name) DO UPDATE SET
                    quantity = excluded.quantity,
                    category = excluded.category
                """,
                (clean, category.strip() or "Nguyên liệu", qty),
            )
            row = conn.execute("SELECT * FROM inventory WHERE item_name = ?", (clean,)).fetchone()
            return dict(row)

    def list_recipes(self) -> list[dict[str, Any]]:
        inv_map = {item["item_name"].lower(): int(item["quantity"]) for item in self.list_inventory()}
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM recipes ORDER BY name ASC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                ingredients: dict[str, int] = json.loads(d.pop("ingredients_json") or "{}")
                d["ingredients"] = ingredients
                missing = {}
                for ing_name, needed in ingredients.items():
                    have = inv_map.get(ing_name.lower(), 0)
                    if have < int(needed):
                        missing[ing_name] = int(needed) - have
                d["missing"] = missing
                d["can_cook"] = len(missing) == 0 and len(ingredients) > 0
                out.append(d)
            return out

    def add_recipe(
        self,
        name: str,
        ingredients: dict[str, int],
        category: str = "Món ăn",
        buff: str = "",
        notes: str = "",
    ) -> dict[str, Any]:
        clean_ing = {str(k).strip(): max(1, int(v)) for k, v in ingredients.items() if str(k).strip()}
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO recipes (name, category, ingredients_json, buff, notes) VALUES (?, ?, ?, ?, ?)",
                (
                    name.strip(),
                    category.strip() or "Món ăn",
                    json.dumps(clean_ing, ensure_ascii=False),
                    buff.strip(),
                    notes.strip(),
                ),
            )
            rid = cur.lastrowid
        return next(r for r in self.list_recipes() if r["id"] == rid)

    def cook_recipe(self, recipe_id: int) -> tuple[bool, str]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            if row is None:
                return False, "Không tìm thấy công thức."
            ingredients: dict[str, int] = json.loads(row["ingredients_json"] or "{}")
            # Verify quantities
            for ing_name, needed in ingredients.items():
                inv_row = conn.execute(
                    "SELECT id, quantity FROM inventory WHERE LOWER(item_name) = LOWER(?)",
                    (ing_name,),
                ).fetchone()
                have = int(inv_row["quantity"]) if inv_row else 0
                if have < int(needed):
                    return False, f"Thiếu nguyên liệu '{ing_name}' (cần {needed}, đang có {have})."
            # Deduct
            for ing_name, needed in ingredients.items():
                conn.execute(
                    "UPDATE inventory SET quantity = MAX(0, quantity - ?) WHERE LOWER(item_name) = LOWER(?)",
                    (int(needed), ing_name),
                )
            # Add cooked dish into inventory
            dish_name = row["name"]
            existing = conn.execute(
                "SELECT id, quantity FROM inventory WHERE LOWER(item_name) = LOWER(?)",
                (dish_name,),
            ).fetchone()
            if existing:
                conn.execute("UPDATE inventory SET quantity = quantity + 1 WHERE id = ?", (existing["id"],))
            else:
                conn.execute(
                    "INSERT INTO inventory (item_name, category, quantity) VALUES (?, 'Món đã nấu', 1)",
                    (dish_name,),
                )
            return True, f"Đã nấu 1x {dish_name} và cập nhật kho nguyên liệu!"

    def delete_recipe(self, recipe_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM recipes WHERE id = ?", (recipe_id,))
            return cur.rowcount > 0

    # -------------------- Events --------------------
    def list_events(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM events ORDER BY done ASC, id ASC").fetchall()
            return [dict(r) for r in rows]

    def add_event(
        self,
        title: str,
        event_type: str = "custom",
        schedule_text: str = "",
        notes: str = "",
    ) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO events (title, event_type, schedule_text, notes) VALUES (?, ?, ?, ?)",
                (title.strip(), event_type.strip() or "custom", schedule_text.strip(), notes.strip()),
            )
            row = conn.execute("SELECT * FROM events WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def toggle_event(self, event_id: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
            if row is None:
                return None
            new_done = 0 if row["done"] else 1
            conn.execute("UPDATE events SET done = ? WHERE id = ?", (new_done, event_id))
            updated = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
            return dict(updated)

    def delete_event(self, event_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
            return cur.rowcount > 0

    # -------------------- Flower Collection --------------------
    def list_flower_collection(self) -> dict[str, bool]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT flower_id, collected FROM flower_collection").fetchall()
            return {str(r["flower_id"]): bool(r["collected"]) for r in rows}

    def toggle_flower_collected(self, flower_id: str, collected: bool | None = None) -> dict[str, Any]:
        clean = str(flower_id).strip()
        if not clean:
            raise ValueError("flower_id không được để trống.")
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT collected FROM flower_collection WHERE flower_id = ?", (clean,)
            ).fetchone()
            cur_val = bool(row["collected"]) if row else False
            new_val = (not cur_val) if collected is None else bool(collected)
            conn.execute(
                """
                INSERT INTO flower_collection (flower_id, collected)
                VALUES (?, ?)
                ON CONFLICT(flower_id) DO UPDATE SET collected = excluded.collected
                """,
                (clean, 1 if new_val else 0),
            )
            return {"flower_id": clean, "collected": new_val}

    def get_summary(self) -> dict[str, Any]:
        daily = self.list_daily_tasks()
        crops = self.list_crop_timers()
        neighbors = self.list_neighbors()
        recipes = self.list_recipes()
        inventory = self.list_inventory()
        events = self.list_events()
        return {
            "daily_tasks": daily,
            "daily_completed": sum(1 for t in daily if t["completed"]),
            "daily_total": len(daily),
            "crop_timers": crops,
            "crops_ready": sum(1 for c in crops if c["is_ready"]),
            "neighbors": neighbors,
            "recipes": recipes,
            "inventory": inventory,
            "events": events,
        }
