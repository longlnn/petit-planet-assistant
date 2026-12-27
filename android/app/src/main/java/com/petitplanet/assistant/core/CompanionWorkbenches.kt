package com.petitplanet.assistant.core

import java.util.Calendar

data class CompostMaterial(
    val id: String,
    val name: String,
    val n: Int,
    val p: Int,
    val k: Int,
)

data class CompostSolution(
    val items: List<Pair<CompostMaterial, Int>>,
    val resultN: Int,
    val resultP: Int,
    val resultK: Int,
    val overflow: Int,
    val totalItems: Int,
)

data class FlowerRecipe(
    val parentA: String,
    val parentB: String,
    val offspring: String,
    val tier: String,
    val chance: String,
    val dough: Int,
    val tip: String,
)

/**
 * Pure-Kotlin offline companion tools:
 * - Zero-overflow N-P-K Compost Barrel Solver
 * - Flower Crossbreeding Recipes
 * - Daily Reset (04:00) & Market Refresh (04:00 / 12:00 / 20:00) Countdowns
 */
object CompanionWorkbenches {

    val compostMaterials: List<CompostMaterial> = listOf(
        CompostMaterial("weed", "Cỏ dại / Lá rụng", 2, 1, 1),
        CompostMaterial("seaweed", "Rong biển / Tảo", 3, 1, 2),
        CompostMaterial("small_fish", "Cá nhỏ / Phế phẩm cá", 4, 2, 0),
        CompostMaterial("shell", "Vỏ sò / Vỏ ốc biển", 0, 4, 1),
        CompostMaterial("bone", "Xương cá / Khoáng nghiền", 1, 4, 1),
        CompostMaterial("wood_ash", "Tro gỗ / Cành khô", 0, 1, 4),
        CompostMaterial("fruit_scrap", "Trái cây rụng / Vỏ quả", 1, 1, 3),
        CompostMaterial("rich_humus", "Phân hữu cơ tinh chế", 3, 3, 3),
    )

    val flowerRecipes: List<FlowerRecipe> = listOf(
        FlowerRecipe("Hồng Đỏ", "Hồng Vàng", "Hồng Cam", "F1", "25%", 12, "Xếp chữ X kim cương để tối ưu ô nảy mầm"),
        FlowerRecipe("Hồng Đỏ", "Hồng Trắng", "Hồng Phấn", "F1", "25%", 12, "Tưới nước đều hằng ngày để tăng tỷ lệ lai"),
        FlowerRecipe("Hồng Trắng", "Hồng Trắng", "Hồng Tím", "F1", "20%", 14, "Cách ly cặp trắng tránh lẫn phấn đỏ"),
        FlowerRecipe("Hồng Cam", "Hồng Tím", "Hồng Xanh Dương", "F2", "12%", 45, "Giống hiếm giá cao — dùng sơ đồ chữ X"),
        FlowerRecipe("Tulip Đỏ", "Tulip Vàng", "Tulip Cam", "F1", "25%", 12, "Tưới cùng lúc với bạn bè để x2 tỷ lệ"),
        FlowerRecipe("Tulip Đỏ", "Tulip Trắng", "Tulip Hồng", "F1", "25%", 12, "Dùng làm bố mẹ cho Tulip Tím F2"),
        FlowerRecipe("Tulip Cam", "Tulip Hồng", "Tulip Tím Tinh Vân", "F2", "15%", 38, "Ưu tiên trồng luống bàn cờ"),
        FlowerRecipe("Cúc Sao Trắng", "Cúc Sao Vàng", "Cúc Sao Bạch Kim", "F1", "22%", 16, "Rất dễ nảy mầm ở luống 5×5"),
        FlowerRecipe("Ly Trắng", "Ly Vàng", "Ly Ánh Trăng", "F2", "14%", 40, "Thu hoạch bán tại Chợ Greenmarket"),
    )

    fun solveCompostNpk(
        targetN: Int,
        targetP: Int,
        targetK: Int,
        maxItems: Int = 6,
        topK: Int = 5,
    ): List<CompostSolution> {
        val tn = targetN.coerceIn(0, 30)
        val tp = targetP.coerceIn(0, 30)
        val tk = targetK.coerceIn(0, 30)
        val limit = maxItems.coerceIn(1, 8)
        val mats = compostMaterials
        val results = mutableListOf<CompostSolution>()
        val counts = IntArray(mats.size)

        fun dfs(idx: Int, used: Int, curN: Int, curP: Int, curK: Int) {
            if (curN >= tn && curP >= tp && curK >= tk && used > 0) {
                val ov = (curN - tn) + (curP - tp) + (curK - tk)
                val items = mats.indices.filter { counts[it] > 0 }.map { mats[it] to counts[it] }
                results += CompostSolution(items, curN, curP, curK, ov, used)
                return
            }
            if (idx >= mats.size || used >= limit) return
            val m = mats[idx]
            val maxQty = limit - used
            for (q in 0..maxQty) {
                counts[idx] = q
                val nextN = curN + m.n * q
                val nextP = curP + m.p * q
                val nextK = curK + m.k * q
                val excess = maxOf(0, nextN - tn) + maxOf(0, nextP - tp) + maxOf(0, nextK - tk)
                if (excess <= 4) {
                    dfs(idx + 1, used + q, nextN, nextP, nextK)
                }
            }
            counts[idx] = 0
        }

        dfs(0, 0, 0, 0, 0)
        return results
            .sortedWith(compareBy<CompostSolution> { it.overflow }.thenBy { it.totalItems })
            .take(topK)
    }

    fun countdownStrings(nowMillis: Long = System.currentTimeMillis()): Pair<String, String> {
        val now = Calendar.getInstance().apply { timeInMillis = nowMillis }
        val nextReset = (now.clone() as Calendar).apply {
            set(Calendar.HOUR_OF_DAY, 4)
            set(Calendar.MINUTE, 0)
            set(Calendar.SECOND, 0)
            set(Calendar.MILLISECOND, 0)
            if (timeInMillis <= nowMillis) add(Calendar.DAY_OF_YEAR, 1)
        }
        val marketHours = intArrayOf(4, 12, 20)
        var nextMarket: Calendar? = null
        for (h in marketHours) {
            val cand = (now.clone() as Calendar).apply {
                set(Calendar.HOUR_OF_DAY, h)
                set(Calendar.MINUTE, 0)
                set(Calendar.SECOND, 0)
                set(Calendar.MILLISECOND, 0)
            }
            if (cand.timeInMillis > nowMillis) {
                nextMarket = cand
                break
            }
        }
        if (nextMarket == null) {
            nextMarket = (now.clone() as Calendar).apply {
                add(Calendar.DAY_OF_YEAR, 1)
                set(Calendar.HOUR_OF_DAY, 4)
                set(Calendar.MINUTE, 0)
                set(Calendar.SECOND, 0)
                set(Calendar.MILLISECOND, 0)
            }
        }
        return formatSeconds((nextReset.timeInMillis - nowMillis) / 1000) to
            formatSeconds((nextMarket.timeInMillis - nowMillis) / 1000)
    }

    fun formatSeconds(totalSec: Long): String {
        val s = totalSec.coerceAtLeast(0L)
        val h = s / 3600
        val m = (s % 3600) / 60
        val r = s % 60
        return if (h > 0) "${h}g %02dp %02ds".format(m, r) else "${m}p %02ds".format(r)
    }
}
