package com.petitplanet.assistant.core

enum class AutomationMode(
    val id: String,
    val title: String,
    val emoji: String,
    val subtitle: String,
) {
    FISHING(
        id = "fishing",
        title = "Câu cá tự động",
        emoji = "🎣",
        subtitle = "Quét bóng vàng cắn câu · Thấy đỏ tự buông · Hết đỏ kéo ngay",
    ),
    COOKING(
        id = "cooking",
        title = "Nấu ăn hàng loạt",
        emoji = "🍳",
        subtitle = "Chạm Nấu Ăn → Quét Skip góc phải → Đóng bảng thưởng → Lặp",
    ),
    EXPLORE_PICKUP(
        id = "explore_pickup",
        title = "Thám hiểm & Giữ Nhặt",
        emoji = "🧭",
        subtitle = "Quét nút Nhặt sáng → Nhấn giữ hút sạch đồ rơi xung quanh",
    ),
    WOOD_CHOP(
        id = "wood_chop",
        title = "Chặt gỗ & Hút nhặt",
        emoji = "🪓",
        subtitle = "Chặt đủ 3 nhát/cây → Chủ động quét & nhấn giữ nút Nhặt",
    ),
    RHYTHM_DANCE(
        id = "rhythm_dance",
        title = "Nhảy nhịp điệu",
        emoji = "💃",
        subtitle = "Quét 3 ô nhịp Trái / Giữa / Phải theo độ sáng khung hình",
    );

    fun next(): AutomationMode {
        val all = entries
        return all[(ordinal + 1) % all.size]
    }
}

enum class CalibrationPointId(
    val key: String,
    val label: String,
    val shortLabel: String,
    val defaultX: Float,
    val defaultY: Float,
    val colorArgb: Long,
) {
    FISH_ACTION("fish_action", "Nút Câu / Kéo cá", "CÂU", 0.87f, 0.76f, 0xFF389BFF),
    COOK_BUTTON("cook_button", "Nút Nấu Ăn (vàng)", "NẤU", 0.82f, 0.86f, 0xFFF0AD4E),
    COOK_SKIP("cook_skip", "Nút Skip / Bỏ qua", "SKIP", 0.90f, 0.08f, 0xFFFF6B81),
    COOK_CONTINUE("cook_continue", "Chạm tiếp tục (vùng trống)", "TIẾP", 0.50f, 0.90f, 0xFF38C976),
    PICKUP_BUTTON("pickup_button", "Nút Nhặt / Tương tác", "NHẶT", 0.72f, 0.62f, 0xFF5CE1E6),
    AXE_BUTTON("axe_button", "Nút Rìu (Chặt gỗ)", "RÌU", 0.87f, 0.76f, 0xFFFF9F43),
    RHYTHM_LEFT("rhythm_left", "Ô Nhịp Trái (A)", "TRÁI", 0.34f, 0.80f, 0xFF4CC9F0),
    RHYTHM_MID("rhythm_mid", "Ô Nhịp Giữa (W)", "GIỮA", 0.50f, 0.77f, 0xFFFFD154),
    RHYTHM_RIGHT("rhythm_right", "Ô Nhịp Phải (D)", "PHẢI", 0.66f, 0.80f, 0xFFC77DFF),
}

data class NormPoint(val x: Float, val y: Float) {
    fun toScreen(width: Int, height: Int): Pair<Float, Float> {
        val sx = (x.coerceIn(0.01f, 0.99f) * width.coerceAtLeast(1))
        val sy = (y.coerceIn(0.01f, 0.99f) * height.coerceAtLeast(1))
        return sx to sy
    }
}

data class AutomationConfig(
    val mode: AutomationMode = AutomationMode.FISHING,
    val fishingAutoCast: Boolean = false,
    val cookingTargetCount: Int = 0,
    val cookingStepDelayMs: Long = 450L,
    val cookingMaxAnimMs: Long = 4200L,
    val pickupHoldMs: Long = 1000L,
    val woodSwingsPerTree: Int = 3,
    val woodSwingIntervalMs: Long = 1150L,
    val woodHoldPickupMs: Long = 1200L,
    val woodWaitNextTreeMs: Long = 1800L,
    val rhythmSensitivity: Float = 0.24f,
    val rhythmMinGapMs: Long = 135L,
    val minimizeBubbleWhileRunning: Boolean = true,
    val points: Map<CalibrationPointId, NormPoint> = defaultPoints(),
) {
    fun pointOf(id: CalibrationPointId): NormPoint =
        points[id] ?: NormPoint(id.defaultX, id.defaultY)

    companion object {
        fun defaultPoints(): Map<CalibrationPointId, NormPoint> =
            CalibrationPointId.entries.associateWith { NormPoint(it.defaultX, it.defaultY) }
    }
}

/**
 * Lightweight pure-Kotlin ARGB frame buffer (zero native dependencies, JVM testable).
 * Each Int element is `0xAARRGGBB`.
 */
class FrameBuffer(
    val width: Int,
    val height: Int,
    val pixels: IntArray,
    val timestampMs: Long = System.currentTimeMillis(),
) {
    fun pixelAt(x: Int, y: Int): Int {
        val cx = x.coerceIn(0, width - 1)
        val cy = y.coerceIn(0, height - 1)
        return pixels[cy * width + cx]
    }
}

sealed interface TouchCommand {
    data class Tap(val x: Float, val y: Float, val durationMs: Long = 65L, val reason: String = "") : TouchCommand
    data class Hold(val x: Float, val y: Float, val durationMs: Long, val reason: String = "") : TouchCommand
    data class Swipe(
        val x1: Float,
        val y1: Float,
        val x2: Float,
        val y2: Float,
        val durationMs: Long = 320L,
        val reason: String = "",
    ) : TouchCommand
}

data class RuntimeSnapshot(
    val running: Boolean = false,
    val mode: AutomationMode = AutomationMode.FISHING,
    val stateLabel: String = "Sẵn sàng",
    val detail: String = "Bấm ▶ trên nút nổi để bắt đầu",
    val cyclesCompleted: Int = 0,
    val actionsPerformed: Int = 0,
    val logs: List<String> = emptyList(),
)
