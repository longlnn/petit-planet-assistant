"""MaaPetit-inspired Flower Crossbreeding Workbench & Optimal Garden Grid Generator.

Provides:
  - Curated Petit Planet flower catalog (Wild + Tier 1/2/3 Hybrids) with Dough sell values
  - Multi-generation reverse recipe lookup (find parents + grandparents for any target hybrid)
  - 1-Click Optimal Garden Grid Layout Generator (`checkerboard`, `cross_x`, `isolated_pairs`)
    calculating exact active breeding slots (empty tiles touching both Parent A & Parent B).
  - Daily Reset (04:00) and Greenmarket Refresh (04:00 / 12:00 / 20:00) countdown helper.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any


FLOWER_CATALOG: list[dict[str, Any]] = [
    # --- Family 1: Cúc Sao (Starry Daisy) ---
    {"id": "daisy_white", "family": "Cúc Sao (Starry Daisy)", "name": "Cúc Sao Trắng", "tier": 0, "dough": 2, "hex": "#f4f6fb", "source": "Hoa dại / Hạt giống"},
    {"id": "daisy_yellow", "family": "Cúc Sao (Starry Daisy)", "name": "Cúc Sao Vàng", "tier": 0, "dough": 2, "hex": "#ffd859", "source": "Hoa dại / Hạt giống"},
    {"id": "daisy_red", "family": "Cúc Sao (Starry Daisy)", "name": "Cúc Sao Đỏ", "tier": 0, "dough": 2, "hex": "#ff5c74", "source": "Hoa dại / Hạt giống"},
    {"id": "daisy_pink", "family": "Cúc Sao (Starry Daisy)", "name": "Cúc Sao Hồng Phấn", "tier": 1, "dough": 12, "hex": "#ff9ec4", "source": "Lai F1"},
    {"id": "daisy_orange", "family": "Cúc Sao (Starry Daisy)", "name": "Cúc Sao Cam Nắng", "tier": 1, "dough": 12, "hex": "#ff9843", "source": "Lai F1"},
    {"id": "daisy_starlight", "family": "Cúc Sao (Starry Daisy)", "name": "Cúc Sao Ánh Trăng (Hiếm)", "tier": 2, "dough": 24, "hex": "#8ce8ff", "source": "Lai F2 Hiếm"},

    # --- Family 2: Tulip Tinh Vân (Nebula Tulip) ---
    {"id": "tulip_red", "family": "Tulip Tinh Vân (Nebula Tulip)", "name": "Tulip Đỏ", "tier": 0, "dough": 2, "hex": "#e84a5f", "source": "Hoa dại / Hạt giống"},
    {"id": "tulip_yellow", "family": "Tulip Tinh Vân (Nebula Tulip)", "name": "Tulip Vàng", "tier": 0, "dough": 2, "hex": "#f9d448", "source": "Hoa dại / Hạt giống"},
    {"id": "tulip_white", "family": "Tulip Tinh Vân (Nebula Tulip)", "name": "Tulip Trắng", "tier": 0, "dough": 2, "hex": "#eef2ff", "source": "Hoa dại / Hạt giống"},
    {"id": "tulip_orange", "family": "Tulip Tinh Vân (Nebula Tulip)", "name": "Tulip Cam", "tier": 1, "dough": 12, "hex": "#ff8547", "source": "Lai F1"},
    {"id": "tulip_pink", "family": "Tulip Tinh Vân (Nebula Tulip)", "name": "Tulip Hồng", "tier": 1, "dough": 12, "hex": "#ff88c2", "source": "Lai F1"},
    {"id": "tulip_black", "family": "Tulip Tinh Vân (Nebula Tulip)", "name": "Tulip Đêm Đen", "tier": 1, "dough": 14, "hex": "#3b3556", "source": "Lai F1"},
    {"id": "tulip_purple", "family": "Tulip Tinh Vân (Nebula Tulip)", "name": "Tulip Tím Tinh Vân (Hiếm)", "tier": 2, "dough": 26, "hex": "#a86bff", "source": "Lai F2 Hiếm"},

    # --- Family 3: Hoa Hồng Mộng (Dream Rose) ---
    {"id": "rose_red", "family": "Hoa Hồng Mộng (Dream Rose)", "name": "Hồng Đỏ", "tier": 0, "dough": 2, "hex": "#e63956", "source": "Hoa dại / Hạt giống"},
    {"id": "rose_white", "family": "Hoa Hồng Mộng (Dream Rose)", "name": "Hồng Trắng", "tier": 0, "dough": 2, "hex": "#ffffff", "source": "Hoa dại / Hạt giống"},
    {"id": "rose_yellow", "family": "Hoa Hồng Mộng (Dream Rose)", "name": "Hồng Vàng", "tier": 0, "dough": 2, "hex": "#ffe066", "source": "Hoa dại / Hạt giống"},
    {"id": "rose_pink", "family": "Hoa Hồng Mộng (Dream Rose)", "name": "Hồng Phấn", "tier": 1, "dough": 12, "hex": "#ffa6c9", "source": "Lai F1"},
    {"id": "rose_orange", "family": "Hoa Hồng Mộng (Dream Rose)", "name": "Hồng Cam Đào", "tier": 1, "dough": 12, "hex": "#ff9b54", "source": "Lai F1"},
    {"id": "rose_purple", "family": "Hoa Hồng Mộng (Dream Rose)", "name": "Hồng Tím Nhung", "tier": 1, "dough": 14, "hex": "#9b5de5", "source": "Lai F1"},
    {"id": "rose_blue", "family": "Hoa Hồng Mộng (Dream Rose)", "name": "Hồng Xanh Biển Sao (Cực Hiếm)", "tier": 3, "dough": 36, "hex": "#3a86ff", "source": "Lai F3 Cực Hiếm"},
    {"id": "rose_gold", "family": "Hoa Hồng Mộng (Dream Rose)", "name": "Hồng Hoàng Kim (Cực Hiếm)", "tier": 3, "dough": 40, "hex": "#ffd166", "source": "Tưới bình vàng / Lai F3"},

    # --- Family 4: Hoa Ly Biển Sao (Starsea Lily) ---
    {"id": "lily_white", "family": "Hoa Ly Biển Sao (Starsea Lily)", "name": "Ly Trắng", "tier": 0, "dough": 3, "hex": "#f5f8ff", "source": "Đảo Biển Sao / Hạt giống"},
    {"id": "lily_yellow", "family": "Hoa Ly Biển Sao (Starsea Lily)", "name": "Ly Vàng", "tier": 0, "dough": 3, "hex": "#ffde6a", "source": "Đảo Biển Sao / Hạt giống"},
    {"id": "lily_red", "family": "Hoa Ly Biển Sao (Starsea Lily)", "name": "Ly Đỏ", "tier": 0, "dough": 3, "hex": "#ff5d73", "source": "Đảo Biển Sao / Hạt giống"},
    {"id": "lily_coral", "family": "Hoa Ly Biển Sao (Starsea Lily)", "name": "Ly San Hô", "tier": 1, "dough": 14, "hex": "#ff7b72", "source": "Lai F1"},
    {"id": "lily_aqua", "family": "Hoa Ly Biển Sao (Starsea Lily)", "name": "Ly Lam Ngọc (Hiếm)", "tier": 2, "dough": 28, "hex": "#38d9c0", "source": "Lai F2 Hiếm"},
]

BREEDING_RECIPES: list[dict[str, Any]] = [
    # Starry Daisy
    {"parent_a": "daisy_red", "parent_b": "daisy_white", "offspring": "daisy_pink", "chance": "25%", "tip": "Trồng xen kẽ chéo hoặc cặp đôi cách ly, tưới nước mỗi ngày."},
    {"parent_a": "daisy_red", "parent_b": "daisy_yellow", "offspring": "daisy_orange", "chance": "25%", "tip": "Hoa F1 bán giá gấp 6 lần hoa dại (~12 Dough)."},
    {"parent_a": "daisy_pink", "parent_b": "daisy_white", "offspring": "daisy_starlight", "chance": "12%", "tip": "Cần Cúc Hồng F1 + Cúc Trắng, ưu tiên sơ đồ Chữ X để nhiều ô trống."},

    # Nebula Tulip
    {"parent_a": "tulip_red", "parent_b": "tulip_yellow", "offspring": "tulip_orange", "chance": "25%", "tip": "Rất dễ ra để farm tiền Dough nhanh."},
    {"parent_a": "tulip_red", "parent_b": "tulip_white", "offspring": "tulip_pink", "chance": "25%", "tip": "Có thể bán hoặc giữ làm bố mẹ lai tiếp."},
    {"parent_a": "tulip_red", "parent_b": "tulip_red", "offspring": "tulip_black", "chance": "18%", "tip": "Ghép 2 Tulip Đỏ cạnh nhau để mở khóa Tulip Đêm Đen."},
    {"parent_a": "tulip_orange", "parent_b": "tulip_black", "offspring": "tulip_purple", "chance": "12%", "tip": "Dùng Tulip Cam + Đêm Đen theo sơ đồ Bàn Cờ để ra Tím Tinh Vân."},

    # Dream Rose
    {"parent_a": "rose_red", "parent_b": "rose_white", "offspring": "rose_pink", "chance": "25%", "tip": "Lai F1 cơ bản của dòng Hồng Mộng."},
    {"parent_a": "rose_red", "parent_b": "rose_yellow", "offspring": "rose_orange", "chance": "25%", "tip": "Nguyên liệu quan trọng để lên Hồng Xanh Biển Sao."},
    {"parent_a": "rose_white", "parent_b": "rose_white", "offspring": "rose_purple", "chance": "20%", "tip": "Ghép 2 Hồng Trắng từ hạt giống gốc."},
    {"parent_a": "rose_orange", "parent_b": "rose_purple", "offspring": "rose_blue", "chance": "8%", "tip": "Dùng sơ đồ Chữ X với Hồng Cam + Hồng Tím, tưới đều mỗi ngày."},
    {"parent_a": "rose_yellow", "parent_b": "rose_orange", "offspring": "rose_gold", "chance": "10%", "tip": "Nên trồng ô riêng và tưới nước/phân bón đều để tăng tỷ lệ."},

    # Starsea Lily
    {"parent_a": "lily_red", "parent_b": "lily_yellow", "offspring": "lily_coral", "chance": "25%", "tip": "Bán ~14 Dough/bông hoặc làm nền cho Ly Lam Ngọc."},
    {"parent_a": "lily_coral", "parent_b": "lily_white", "offspring": "lily_aqua", "chance": "12%", "tip": "Màu hiếm dòng Biển Sao — dùng sơ đồ Bàn Cờ mở rộng."},
]

FLOWER_BY_ID: dict[str, dict[str, Any]] = {f["id"]: f for f in FLOWER_CATALOG}


def find_recipes_for(target_flower_id: str) -> list[dict[str, Any]]:
    """Return direct recipes and any prerequisite F1 recipes needed for a target flower."""
    direct = [r for r in BREEDING_RECIPES if r["offspring"] == target_flower_id]
    enriched: list[dict[str, Any]] = []
    for rec in direct:
        pa = FLOWER_BY_ID.get(rec["parent_a"], {"id": rec["parent_a"], "name": rec["parent_a"], "hex": "#888"})
        pb = FLOWER_BY_ID.get(rec["parent_b"], {"id": rec["parent_b"], "name": rec["parent_b"], "hex": "#888"})
        out = FLOWER_BY_ID.get(rec["offspring"], {"id": rec["offspring"], "name": rec["offspring"], "hex": "#fff"})
        prereqs: list[dict[str, Any]] = []
        for pid in (rec["parent_a"], rec["parent_b"]):
            for pr in BREEDING_RECIPES:
                if pr["offspring"] == pid:
                    prereqs.append(
                        {
                            "offspring": FLOWER_BY_ID[pid]["name"],
                            "parent_a": FLOWER_BY_ID[pr["parent_a"]]["name"],
                            "parent_b": FLOWER_BY_ID[pr["parent_b"]]["name"],
                        }
                    )
        enriched.append(
            {
                "parent_a": pa,
                "parent_b": pb,
                "offspring": out,
                "chance": rec["chance"],
                "tip": rec["tip"],
                "prerequisites": prereqs,
            }
        )
    return enriched


def generate_optimal_layout(
    rows: int = 5,
    cols: int = 5,
    parent_a: str = "rose_orange",
    parent_b: str = "rose_purple",
    pattern: str = "cross_x",
) -> dict[str, Any]:
    """Generate an optimal garden crossbreeding layout and evaluate active breeding slots.

    Supported patterns:
      - `cross_x`: Classic diamond/X clusters leaving generous open cells around A-B pairs.
      - `checkerboard`: High-density checkerboard alternating A & B on even diagonals, open cells on odd diagonals.
      - `isolated_pairs`: Clean 2-flower A-B pairs separated by buffer lanes so self-cloning never blocks hybrids.
    """
    r_cnt = max(3, min(8, int(rows)))
    c_cnt = max(3, min(8, int(cols)))
    fa = FLOWER_BY_ID.get(parent_a) or FLOWER_CATALOG[0]
    fb = FLOWER_BY_ID.get(parent_b) or FLOWER_CATALOG[1]
    pat = pattern if pattern in ("cross_x", "checkerboard", "isolated_pairs") else "cross_x"

    # Build role matrix: 'A', 'B', or 'empty'
    roles: list[list[str]] = [["empty" for _ in range(c_cnt)] for _ in range(r_cnt)]

    if pat == "checkerboard":
        for r in range(r_cnt):
            for c in range(c_cnt):
                if (r + c) % 2 == 0:
                    roles[r][c] = "A" if (r % 2 == 0) else "B"
    elif pat == "isolated_pairs":
        for r in range(0, r_cnt, 2):
            for c in range(0, c_cnt, 3):
                roles[r][c] = "A"
                if c + 1 < c_cnt:
                    roles[r][c + 1] = "B"
    else:
        # cross_x (diamond lattice): places A and B in offset 3-stride X hubs maximizing 8-neighbor spawn slots
        for r in range(r_cnt):
            for c in range(c_cnt):
                mod_r = r % 3
                mod_c = c % 3
                if mod_r == 1 and mod_c == 1:
                    roles[r][c] = "A"
                elif (mod_r == 0 and mod_c == 0) or (mod_r == 2 and mod_c == 2):
                    roles[r][c] = "B"
                elif (mod_r == 0 and mod_c == 2) or (mod_r == 2 and mod_c == 0):
                    roles[r][c] = "B"

    # Evaluate each empty tile: a tile is an "active breeding slot" if within its 8 neighbors
    # there is at least one 'A' AND at least one 'B' (or >=2 'A' if same-color cross).
    same_parent = fa["id"] == fb["id"]
    grid: list[list[dict[str, Any]]] = []
    count_a = 0
    count_b = 0
    active_slots = 0
    total_empty = 0

    for r in range(r_cnt):
        row_cells: list[dict[str, Any]] = []
        for c in range(c_cnt):
            role = roles[r][c]
            if role == "A":
                count_a += 1
                row_cells.append({"role": "A", "flower_id": fa["id"], "name": fa["name"], "hex": fa["hex"], "active_slot": False})
            elif role == "B":
                count_b += 1
                row_cells.append({"role": "B", "flower_id": fb["id"], "name": fb["name"], "hex": fb["hex"], "active_slot": False})
            else:
                total_empty += 1
                nbr_a = 0
                nbr_b = 0
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        if dr == 0 and dc == 0:
                            continue
                        nr, nc = r + dr, c + dc
                        if 0 <= nr < r_cnt and 0 <= nc < c_cnt:
                            if roles[nr][nc] == "A":
                                nbr_a += 1
                            elif roles[nr][nc] == "B":
                                nbr_b += 1
                is_active = (nbr_a + nbr_b >= 2) if same_parent else (nbr_a >= 1 and nbr_b >= 1)
                if is_active:
                    active_slots += 1
                row_cells.append(
                    {
                        "role": "empty",
                        "flower_id": None,
                        "name": "Ô nảy mầm lai" if is_active else "Ô trống",
                        "hex": "#1f2e47",
                        "active_slot": is_active,
                    }
                )
        grid.append(row_cells)

    efficiency = round((active_slots / float(max(1, r_cnt * c_cnt))) * 100.0, 1)
    # Find expected offspring for this A + B pair
    matching_offspring = [
        FLOWER_BY_ID[rec["offspring"]]
        for rec in BREEDING_RECIPES
        if {rec["parent_a"], rec["parent_b"]} == {fa["id"], fb["id"]}
    ]

    return {
        "rows": r_cnt,
        "cols": c_cnt,
        "pattern": pat,
        "parent_a": fa,
        "parent_b": fb,
        "expected_offspring": matching_offspring,
        "grid": grid,
        "stats": {
            "total_tiles": r_cnt * c_cnt,
            "parent_a_count": count_a,
            "parent_b_count": count_b,
            "empty_tiles": total_empty,
            "active_breeding_slots": active_slots,
            "efficiency_pct": efficiency,
        },
    }


def compute_live_timers(now: datetime | None = None) -> dict[str, Any]:
    """Compute remaining seconds until daily reset (04:00) and next Greenmarket refresh (04/12/20h)."""
    cur = now or datetime.now()
    # Next 04:00 daily reset
    next_reset = cur.replace(hour=4, minute=0, second=0, microsecond=0)
    if next_reset <= cur:
        next_reset += timedelta(days=1)

    # Next Greenmarket refresh (04:00, 12:00, 20:00)
    market_hours = (4, 12, 20)
    next_market: datetime | None = None
    for hr in market_hours:
        cand = cur.replace(hour=hr, minute=0, second=0, microsecond=0)
        if cand > cur:
            next_market = cand
            break
    if next_market is None:
        next_market = (cur + timedelta(days=1)).replace(hour=4, minute=0, second=0, microsecond=0)

    return {
        "server_time": cur.strftime("%H:%M:%S"),
        "daily_reset_at": next_reset.strftime("%H:%M"),
        "daily_reset_seconds": max(0, int((next_reset - cur).total_seconds())),
        "market_refresh_at": next_market.strftime("%H:%M"),
        "market_refresh_seconds": max(0, int((next_market - cur).total_seconds())),
    }
