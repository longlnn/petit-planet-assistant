"""Tests for SQLite CompanionDB."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from petit_assistant.companion.db import CompanionDB
from petit_assistant.config import PROJECT_ROOT


class TestCompanionDB(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db = CompanionDB(
            db_path=Path(self.tmpdir.name) / "companion.db",
            seed_path=PROJECT_ROOT / "config" / "seed_companion_data.json",
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_seed_data_and_daily_toggle(self) -> None:
        tasks = self.db.list_daily_tasks()
        self.assertGreaterEqual(len(tasks), 5)
        first_id = tasks[0]["id"]
        toggled = self.db.toggle_daily_task(first_id)
        self.assertIsNotNone(toggled)
        self.assertEqual(toggled["completed"], 1)

        # Simulate stale completed_date from yesterday -> should auto-reset on list
        with self.db._connect() as conn:
            conn.execute("UPDATE daily_tasks SET completed_date = '2020-01-01' WHERE id = ?", (first_id,))
        refreshed = self.db.list_daily_tasks()
        self.assertEqual(refreshed[0]["completed"], 0)

    def test_crop_timers_and_harvest(self) -> None:
        crop = self.db.add_crop_timer("Moon Melon", "Vườn Đông", growth_minutes=30)
        self.assertEqual(crop["crop_name"], "Moon Melon")
        self.assertEqual(len(self.db.list_crop_timers()), 1)
        self.assertTrue(self.db.harvest_crop_timer(crop["id"]))
        self.assertEqual(len(self.db.list_crop_timers()), 0)

    def test_neighbors_crud_and_daily_interaction(self) -> None:
        nb = self.db.add_neighbor("Kiki", favorite_gifts=["Fish Soup"], affinity_level=2)
        self.assertFalse(nb["gifted_today"])
        updated = self.db.update_neighbor_interaction(nb["id"], gifted_today=True, talked_today=True, affinity_level=3)
        self.assertTrue(updated["gifted_today"])
        self.assertTrue(updated["talked_today"])
        self.assertEqual(updated["affinity_level"], 3)

    def test_recipes_cooking_deducts_inventory(self) -> None:
        recipes = self.db.list_recipes()
        jam = next(r for r in recipes if r["name"] == "Starberry Jam")
        self.assertTrue(jam["can_cook"])

        inv_before = {i["item_name"]: i["quantity"] for i in self.db.list_inventory()}
        ok, msg = self.db.cook_recipe(jam["id"])
        self.assertTrue(ok, msg)
        inv_after = {i["item_name"]: i["quantity"] for i in self.db.list_inventory()}
        self.assertEqual(inv_after["Starberry"], inv_before["Starberry"] - 3)
        self.assertEqual(inv_after["Sugar Crystal"], inv_before["Sugar Crystal"] - 1)
        self.assertEqual(inv_after["Starberry Jam"], 1)


if __name__ == "__main__":
    unittest.main()
