"""MaaPetit-inspired offline planning workbenches for Petit Planet:
1. N-P-K Zero-Overflow Compost Barrel Calculator (`solve_compost_npk`)
2. Reverse Recipe & Ingredient Finder with parent-category inference (`search_recipes_by_ingredients`)
"""

from __future__ import annotations

from typing import Any

# ---- 1. N-P-K COMPOST BARREL CALCULATOR ----

COMPOST_MATERIALS: list[dict[str, Any]] = [
    {"id": "weed", "name": "Cỏ dại / Lá rụng", "n": 2, "p": 1, "k": 1, "tag": "Đạm nhẹ"},
    {"id": "seaweed", "name": "Rong biển / Tảo", "n": 3, "p": 1, "k": 2, "tag": "Đạm + Kali"},
    {"id": "small_fish", "name": "Cá nhỏ / Phế phẩm cá", "n": 4, "p": 2, "k": 0, "tag": "Giàu Đạm (N)"},
    {"id": "shell", "name": "Vỏ sò / Vỏ ốc biển", "n": 0, "p": 4, "k": 1, "tag": "Giàu Lân (P)"},
    {"id": "bone", "name": "Xương cá / Khoáng nghiền", "n": 1, "p": 4, "k": 1, "tag": "Siêu Lân (P)"},
    {"id": "wood_ash", "name": "Tro gỗ / Cành khô", "n": 0, "p": 1, "k": 4, "tag": "Giàu Kali (K)"},
    {"id": "fruit_scrap", "name": "Trái cây rụng / Vỏ quả", "n": 1, "p": 1, "k": 3, "tag": "Kali + Cân bằng"},
    {"id": "rich_humus", "name": "Phân hữu cơ tinh chế", "n": 3, "p": 3, "k": 3, "tag": "Cân bằng cao"},
]

COMPOST_PRESETS: list[dict[str, Any]] = [
    {"id": "balanced", "name": "🌱 Phân cân bằng cơ bản (6-6-6)", "n": 6, "p": 6, "k": 6, "max_items": 6},
    {"id": "leaf_n", "name": "🌿 Phân giàu Đạm tăng trưởng (10-4-4)", "n": 10, "p": 4, "k": 4, "max_items": 6},
    {"id": "flower_p", "name": "🌸 Phân giàu Lân kích hoa/lai màu (4-10-4)", "n": 4, "p": 10, "k": 4, "max_items": 6},
    {"id": "fruit_k", "name": "🍓 Phân giàu Kali đột biến quả (4-4-10)", "n": 4, "p": 4, "k": 10, "max_items": 6},
    {"id": "king_crop", "name": "👑 Phân Quả Vua 3 chỉ số cao (9-9-9)", "n": 9, "p": 9, "k": 9, "max_items": 6},
]


def solve_compost_npk(
    target_n: int = 6,
    target_p: int = 6,
    target_k: int = 6,
    max_items: int = 6,
    allowed_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Find optimal zero-overflow / minimal-overflow N-P-K compost ingredient combinations."""
    tn = max(0, min(30, int(target_n)))
    tp = max(0, min(30, int(target_p)))
    tk = max(0, min(30, int(target_k)))
    cap = max(1, min(10, int(max_items)))

    allowed = set(allowed_ids) if allowed_ids else None
    mats = [m for m in COMPOST_MATERIALS if (allowed is None or m["id"] in allowed)]
    if not mats:
        mats = list(COMPOST_MATERIALS)

    best_solutions: list[tuple[int, int, int, tuple[int, ...], tuple[int, int, int]]] = []
    counts = [0] * len(mats)

    def _dfs(idx: int, used: int, cn: int, cp: int, ck: int) -> None:
        if cn >= tn and cp >= tp and ck >= tk and used > 0:
            overflow = (cn - tn) + (cp - tp) + (ck - tk)
            distinct = sum(1 for c in counts if c > 0)
            best_solutions.append((overflow, used, distinct, tuple(counts), (cn, cp, ck)))
            return
        if idx >= len(mats) or used >= cap:
            return
        m = mats[idx]
        rem = cap - used
        # Upper-bound prune
        max_add_n = max(x["n"] for x in mats[idx:]) * rem
        max_add_p = max(x["p"] for x in mats[idx:]) * rem
        max_add_k = max(x["k"] for x in mats[idx:]) * rem
        if cn + max_add_n < tn or cp + max_add_p < tp or ck + max_add_k < tk:
            return

        for take in range(0, rem + 1):
            counts[idx] = take
            _dfs(idx + 1, used + take, cn + take * m["n"], cp + take * m["p"], ck + take * m["k"])
        counts[idx] = 0

    _dfs(0, 0, 0, 0, 0)
    best_solutions.sort(key=lambda row: (row[0], row[1], row[2]))

    formatted: list[dict[str, Any]] = []
    for overflow, used, _distinct, cnt_tuple, (cn, cp, ck) in best_solutions[:6]:
        items = [
            {"id": mats[i]["id"], "name": mats[i]["name"], "qty": cnt_tuple[i]}
            for i in range(len(mats))
            if cnt_tuple[i] > 0
        ]
        formatted.append(
            {
                "items": items,
                "total_items": used,
                "result_npk": [cn, cp, ck],
                "overflow": overflow,
                "zero_overflow": overflow == 0,
            }
        )

    return {
        "target_npk": [tn, tp, tk],
        "max_items": cap,
        "solutions": formatted,
    }


# ---- 2. OFFLINE REVERSE RECIPE & INGREDIENT FINDER ----

INGREDIENT_CATALOG: list[dict[str, Any]] = [
    {"id": "wheat", "name": "Lúa mì / Bột mì", "group": "Ngũ cốc", "categories": ["grain"]},
    {"id": "rice", "name": "Gạo", "group": "Ngũ cốc", "categories": ["grain"]},
    {"id": "egg", "name": "Trứng", "group": "Đạm & Sữa", "categories": ["protein"]},
    {"id": "milk", "name": "Sữa tươi", "group": "Đạm & Sữa", "categories": ["dairy"]},
    {"id": "butter", "name": "Bơ", "group": "Đạm & Sữa", "categories": ["dairy"]},
    {"id": "sugar", "name": "Đường / Mật ong", "group": "Gia vị", "categories": ["sweet"]},
    {"id": "salt", "name": "Muối biển", "group": "Gia vị", "categories": ["seasoning"]},
    {"id": "herb", "name": "Thảo mộc thơm", "group": "Gia vị", "categories": ["seasoning"]},
    {"id": "mushroom", "name": "Nấm rừng", "group": "Rau & Nấm", "categories": ["mushroom", "veggie"]},
    {"id": "truffle", "name": "Nấm Truffle hiếm", "group": "Rau & Nấm", "categories": ["mushroom"]},
    {"id": "tomato", "name": "Cà chua", "group": "Rau & Nấm", "categories": ["veggie"]},
    {"id": "potato", "name": "Khoai tây", "group": "Rau & Nấm", "categories": ["veggie"]},
    {"id": "carrot", "name": "Cà rốt", "group": "Rau & Nấm", "categories": ["veggie"]},
    {"id": "pumpkin", "name": "Bí ngô", "group": "Rau & Nấm", "categories": ["veggie"]},
    {"id": "berry", "name": "Quả mọng (Starberry)", "group": "Trái cây", "categories": ["fruit"]},
    {"id": "apple", "name": "Táo", "group": "Trái cây", "categories": ["fruit"]},
    {"id": "orange", "name": "Cam / Quýt", "group": "Trái cây", "categories": ["fruit"]},
    {"id": "coconut", "name": "Dừa bãi biển", "group": "Trái cây", "categories": ["fruit"]},
    {"id": "river_fish", "name": "Cá nước ngọt", "group": "Hải sản & Cá", "categories": ["fish", "seafood"]},
    {"id": "sea_fish", "name": "Cá biển", "group": "Hải sản & Cá", "categories": ["fish", "seafood"]},
    {"id": "shrimp", "name": "Tôm / Cua", "group": "Hải sản & Cá", "categories": ["seafood"]},
    {"id": "clam", "name": "Sò / Ngao bãi biển", "group": "Hải sản & Cá", "categories": ["seafood"]},
    {"id": "kelp", "name": "Rong biển", "group": "Hải sản & Cá", "categories": ["seafood"]},
]

CATEGORY_LABELS: dict[str, str] = {
    "fish": "Bất kỳ Cá",
    "seafood": "Bất kỳ Hải sản",
    "fruit": "Bất kỳ Trái cây",
    "veggie": "Bất kỳ Rau củ",
    "mushroom": "Bất kỳ Nấm",
    "dairy": "Sữa / Bơ",
    "grain": "Lúa mì / Gạo",
}

RECIPE_CATALOG: list[dict[str, Any]] = [
    {"id": "baked_bread", "name": "Bánh mì nướng bơ", "station": "Lò nướng", "buff": "stamina", "buff_label": "⚡ Hồi thể lực nhanh", "requires": ["wheat", "butter"]},
    {"id": "mushroom_soup", "name": "Súp nấm kem", "station": "Nồi nấu", "buff": "stamina", "buff_label": "⚡ Hồi thể lực +35", "requires": ["cat:mushroom", "milk"]},
    {"id": "grilled_fish", "name": "Cá nướng muối thảo mộc", "station": "Bếp nướng", "buff": "fishing", "buff_label": "🎣 Tăng may mắn câu cá", "requires": ["cat:fish", "salt", "herb"]},
    {"id": "seafood_chowder", "name": "Súp hải sản kem béo", "station": "Nồi nấu", "buff": "fishing", "buff_label": "🎣 Bóng cá vàng +15%", "requires": ["cat:seafood", "milk", "potato"]},
    {"id": "clam_soup", "name": "Canh ngao rong biển", "station": "Nồi nấu", "buff": "stamina", "buff_label": "⚡ Hồi thể lực +40", "requires": ["clam", "kelp", "salt"]},
    {"id": "berry_jam", "name": "Mứt Starberry ngọt", "station": "Nồi nấu", "buff": "gift", "buff_label": "🎁 Quà tặng hàng xóm", "requires": ["berry", "sugar"]},
    {"id": "fruit_smoothie", "name": "Sinh tố trái cây mát lạnh", "station": "Máy xay", "buff": "speed", "buff_label": "🏃 Tăng tốc chạy", "requires": ["cat:fruit", "milk", "sugar"]},
    {"id": "coconut_juice", "name": "Nước dừa bãi biển", "station": "Máy xay", "buff": "speed", "buff_label": "🏃 Giảm hao thể lực chạy", "requires": ["coconut", "sugar"]},
    {"id": "pumpkin_pie", "name": "Bánh bí ngô nướng", "station": "Lò nướng", "buff": "gather", "buff_label": "🧭 Tăng tỷ lệ nhặt đồ", "requires": ["pumpkin", "wheat", "egg", "sugar"]},
    {"id": "veggie_salad", "name": "Salad rau củ tươi", "station": "Bếp nấu", "buff": "gather", "buff_label": "🧭 Thu hoạch nhẹ nhàng", "requires": ["tomato", "carrot", "herb"]},
    {"id": "fried_rice", "name": "Cơm chiên trứng hải sản", "station": "Chảo nấu", "buff": "stamina", "buff_label": "⚡ Hồi thể lực lớn +65", "requires": ["rice", "egg", "shrimp"]},
    {"id": "apple_tart", "name": "Bánh tart táo bơ", "station": "Lò nướng", "buff": "gift", "buff_label": "🎁 Độ thân thiện +cao", "requires": ["apple", "wheat", "butter", "sugar"]},
    {"id": "orange_tea", "name": "Trà cam thảo mộc", "station": "Máy xay", "buff": "speed", "buff_label": "🏃 Hồi lực & tốc độ", "requires": ["orange", "herb", "sugar"]},
    {"id": "truffle_pasta", "name": "Mì Ý nấm Truffle", "station": "Nồi nấu", "buff": "gift", "buff_label": "🎁 Món siêu cấp (quà VIP)", "requires": ["truffle", "wheat", "butter", "milk"]},
    {"id": "fish_stew", "name": "Cá kho cà chua", "station": "Nồi nấu", "buff": "fishing", "buff_label": "🎣 Bền dây câu cá", "requires": ["cat:fish", "tomato", "salt"]},
    {"id": "baked_potato", "name": "Khoai tây bỏ lò phô mai bơ", "station": "Lò nướng", "buff": "stamina", "buff_label": "⚡ Hồi thể lực +45", "requires": ["potato", "butter", "salt"]},
    {"id": "carrot_cake", "name": "Bánh cà rốt mật ong", "station": "Lò nướng", "buff": "gather", "buff_label": "🧭 Thám hiểm dẻo dai", "requires": ["carrot", "wheat", "egg", "sugar"]},
    {"id": "sashimi_platter", "name": "Đĩa hải sản tươi sống", "station": "Bếp nấu", "buff": "fishing", "buff_label": "🎣 Săn cá hiếm", "requires": ["sea_fish", "shrimp", "kelp"]},
    {"id": "omelette", "name": "Trứng cuộn nấm cà chua", "station": "Chảo nấu", "buff": "stamina", "buff_label": "⚡ Hồi thể lực nhanh", "requires": ["egg", "mushroom", "tomato"]},
    {"id": "berry_pancake", "name": "Bánh kếp dâu bơ sữa", "station": "Chảo nấu", "buff": "gift", "buff_label": "🎁 Quà hàng xóm ưa thích", "requires": ["wheat", "egg", "milk", "berry"]},
]


def _ingredient_name(req: str) -> str:
    if req.startswith("cat:"):
        cat = req[4:]
        return CATEGORY_LABELS.get(cat, cat)
    for item in INGREDIENT_CATALOG:
        if item["id"] == req:
            return item["name"]
    return req


def search_recipes_by_ingredients(
    owned_ids: list[str] | None = None,
    *,
    buff_filter: str = "all",
    query: str = "",
) -> dict[str, Any]:
    """Reverse-lookup craftable and 1-missing recipes using owned ingredients + parent-category inference."""
    owned = {str(x).strip().lower() for x in (owned_ids or []) if str(x).strip()}
    owned_cats: set[str] = set()
    for item in INGREDIENT_CATALOG:
        if item["id"] in owned:
            owned_cats.update(item.get("categories", []))

    q = str(query or "").strip().lower()
    bf = str(buff_filter or "all").strip().lower()

    craftable: list[dict[str, Any]] = []
    missing_one: list[dict[str, Any]] = []
    others: list[dict[str, Any]] = []

    for rec in RECIPE_CATALOG:
        if bf not in ("", "all") and rec["buff"] != bf:
            continue
        if q and q not in rec["name"].lower() and q not in rec["buff_label"].lower():
            continue

        missing: list[str] = []
        req_labels: list[str] = []
        for req in rec["requires"]:
            req_labels.append(_ingredient_name(req))
            if req.startswith("cat:"):
                if req[4:] not in owned_cats:
                    missing.append(_ingredient_name(req))
            elif req not in owned:
                missing.append(_ingredient_name(req))

        row = {
            **rec,
            "requires_labels": req_labels,
            "missing": missing,
            "missing_count": len(missing),
        }
        if len(missing) == 0:
            craftable.append(row)
        elif len(missing) == 1:
            missing_one.append(row)
        else:
            others.append(row)

    return {
        "owned_count": len(owned),
        "craftable_now": craftable,
        "missing_one": missing_one,
        "others_count": len(others),
        "total_recipes": len(RECIPE_CATALOG),
    }


def get_workbench_catalog() -> dict[str, Any]:
    return {
        "compost_materials": COMPOST_MATERIALS,
        "compost_presets": COMPOST_PRESETS,
        "ingredients": INGREDIENT_CATALOG,
        "recipes_count": len(RECIPE_CATALOG),
    }
