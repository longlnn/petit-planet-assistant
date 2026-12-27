package com.petitplanet.assistant.core

/**
 * Pure-Kotlin state machine driving all 5 Android touch automation modes.
 * Emits `TouchCommand`s without holding Android UI references -> 100% unit-testable on JVM!
 */
class AutomationEngine(private var config: AutomationConfig = AutomationConfig()) {

    private var state: String = "idle"
    private var stateEnteredMs: Long = 0L
    private var cyclesCompleted: Int = 0
    private var actionsPerformed: Int = 0
    private var lastDetail: String = "Sẵn sàng"
    private val logs: ArrayDeque<String> = ArrayDeque()

    // Fishing
    private var lastReelActionMs: Long = 0L
    private var redReleaseUntilMs: Long = 0L

    // Cooking
    private var cookEscPressed: Boolean = false
    private var cookContinueClicks: Int = 0
    private var cookMissSinceMs: Long = 0L

    // Explore & Wood Chop
    private var lastPickupMs: Long = 0L
    private var woodSwingsDone: Int = 0
    private var lastSwingMs: Long = 0L

    // Rhythm Dance (adaptive luminance baseline per lane)
    private val laneBaseline = FloatArray(3) { -1f }
    private val laneLastHitMs = LongArray(3) { 0L }

    private var prevFrame: FrameBuffer? = null

    fun updateConfig(newConfig: AutomationConfig) {
        val modeChanged = newConfig.mode != config.mode
        config = newConfig
        if (modeChanged) reset()
    }

    fun reset() {
        state = "idle"
        stateEnteredMs = 0L
        cyclesCompleted = 0
        actionsPerformed = 0
        lastDetail = "Sẵn sàng (${config.mode.title})"
        lastReelActionMs = 0L
        redReleaseUntilMs = 0L
        cookEscPressed = false
        cookContinueClicks = 0
        cookMissSinceMs = 0L
        lastPickupMs = 0L
        woodSwingsDone = 0
        lastSwingMs = 0L
        laneBaseline.fill(-1f)
        laneLastHitMs.fill(0L)
        prevFrame = null
    }

    fun snapshot(running: Boolean): RuntimeSnapshot = RuntimeSnapshot(
        running = running,
        mode = config.mode,
        stateLabel = state,
        detail = lastDetail,
        cyclesCompleted = cyclesCompleted,
        actionsPerformed = actionsPerformed,
        logs = logs.toList(),
    )

    private fun log(msg: String) {
        lastDetail = msg
        logs.addFirst(msg)
        while (logs.size > 40) logs.removeLast()
    }

    private fun transition(newState: String, nowMs: Long) {
        state = newState
        stateEnteredMs = nowMs
    }

    fun step(frame: FrameBuffer, nowMs: Long = frame.timestampMs): List<TouchCommand> {
        if (stateEnteredMs == 0L) stateEnteredMs = nowMs
        val cmds = when (config.mode) {
            AutomationMode.FISHING -> stepFishing(frame, nowMs)
            AutomationMode.COOKING -> stepCooking(frame, nowMs)
            AutomationMode.EXPLORE_PICKUP -> stepExplorePickup(frame, nowMs)
            AutomationMode.WOOD_CHOP -> stepWoodChop(frame, nowMs)
            AutomationMode.RHYTHM_DANCE -> stepRhythm(frame, nowMs)
        }
        actionsPerformed += cmds.size
        prevFrame = frame
        return cmds
    }

    // -------------------- 1. FISHING --------------------
    private fun stepFishing(frame: FrameBuffer, nowMs: Long): List<TouchCommand> {
        val (fx, fy) = config.pointOf(CalibrationPointId.FISH_ACTION).toScreen(frame.width, frame.height)
        val elapsed = nowMs - stateEnteredMs

        if (state == "idle") {
            if (config.fishingAutoCast) {
                transition("casting", nowMs)
                log("🎣 Quăng cần câu...")
                return listOf(TouchCommand.Hold(fx, fy, 360L, "Quăng cần"))
            } else {
                transition("watching_bite", nowMs)
                log("🎣 Đang canh cá cắn câu...")
                return emptyList()
            }
        }

        if (state == "casting") {
            if (elapsed >= 1300L) {
                transition("watching_bite", nowMs)
                log("🎣 Chờ cá cắn câu...")
            }
            return emptyList()
        }

        if (state == "watching_bite") {
            val bite = MobilePixelScanner.detectFishBiteGold(frame)
            if (bite.found) {
                transition("reeling", nowMs)
                lastReelActionMs = nowMs
                log("⚡ Cá cắn câu (${bite.detail}) -> Giật cần ngay!")
                return listOf(TouchCommand.Hold(fx, fy, 420L, "Giật cần"))
            }
            if (config.fishingAutoCast && elapsed >= 18000L) {
                transition("idle", nowMs)
                log("⏱️ Quá 18s chưa có cá -> Quăng lại")
            }
            return emptyList()
        }

        if (state == "reeling") {
            val red = MobilePixelScanner.detectRedTension(frame)
            if (red.found) {
                redReleaseUntilMs = nowMs + 220L
                lastDetail = "🛑 Thấy ĐỎ (${red.detail}) -> Buông cần an toàn!"
                return emptyList()
            }
            if (nowMs < redReleaseUntilMs) {
                return emptyList()
            }
            // If reeling has lasted >= 16s without red or bite -> finish cycle cleanly
            if (elapsed >= 22000L) {
                cyclesCompleted++
                transition("cooldown", nowMs)
                log("🐟 Hoàn tất lượt kéo cá #$cyclesCompleted")
                return listOf(TouchCommand.Tap(fx, fy, 70L, "Đóng bảng cá"))
            }
            if ((nowMs - lastReelActionMs) >= 240L) {
                lastReelActionMs = nowMs
                lastDetail = "🟢 Dây an toàn -> Đang kéo cá..."
                return listOf(TouchCommand.Hold(fx, fy, 210L, "Kéo cá"))
            }
            return emptyList()
        }

        if (state == "cooldown" && elapsed >= 1100L) {
            transition("idle", nowMs)
        }
        return emptyList()
    }

    // -------------------- 2. COOKING --------------------
    private fun stepCooking(frame: FrameBuffer, nowMs: Long): List<TouchCommand> {
        val cookPt = config.pointOf(CalibrationPointId.COOK_BUTTON)
        val skipPt = config.pointOf(CalibrationPointId.COOK_SKIP)
        val contPt = config.pointOf(CalibrationPointId.COOK_CONTINUE)
        val (bx, by) = cookPt.toScreen(frame.width, frame.height)
        val (sx, sy) = skipPt.toScreen(frame.width, frame.height)
        val (cx, cy) = contPt.toScreen(frame.width, frame.height)
        val elapsed = nowMs - stateEnteredMs

        if (state == "idle" || state == "clicking_cook") {
            if (config.cookingTargetCount > 0 && cyclesCompleted >= config.cookingTargetCount) {
                log("🎉 Đã nấu đủ $cyclesCompleted/${config.cookingTargetCount} món!")
                transition("completed", nowMs)
                return emptyList()
            }
            val activeBtn = MobilePixelScanner.isGoldenButtonActive(frame, cookPt)
            if (activeBtn.found) {
                cookMissSinceMs = 0L
                cookEscPressed = false
                cookContinueClicks = 0
                transition("waiting_skip", nowMs)
                log("🍳 Bấm Nấu Ăn món #${cyclesCompleted + 1} (${activeBtn.detail})")
                return listOf(TouchCommand.Tap(bx, by, 70L, "Bấm Nấu Ăn"))
            }
            if (cookMissSinceMs == 0L) cookMissSinceMs = nowMs
            lastDetail = "🔍 Đợi nút Nấu Ăn sáng vàng..."
            if (cyclesCompleted >= 1 && (nowMs - cookMissSinceMs) >= 3000L) {
                log("🚫 Nút Nấu Ăn đã tắt (hết nguyên liệu) -> Dừng sau $cyclesCompleted món")
                transition("completed", nowMs)
            }
            return emptyList()
        }

        if (state == "waiting_skip") {
            if (elapsed >= 180L) {
                val skipHit = MobilePixelScanner.detectSkipPrompt(frame, skipPt)
                if (skipHit.found) {
                    cookEscPressed = true
                    transition("dismissing_reward", nowMs)
                    log("⏭️ Thấy Skip (${skipHit.detail}) -> Bấm bỏ qua ngay!")
                    return listOf(TouchCommand.Tap(sx, sy, 60L, "Bỏ qua hoạt ảnh"))
                }
            }
            if (elapsed >= config.cookingMaxAnimMs) {
                transition("dismissing_reward", nowMs)
                log("⚡ Hết chờ hoạt ảnh -> Chạm tiếp tục")
                return listOf(TouchCommand.Tap(cx, cy, 65L, "Đóng bảng thành phẩm"))
            }
            return emptyList()
        }

        if (state == "dismissing_reward") {
            val activeBtn = MobilePixelScanner.isGoldenButtonActive(frame, cookPt)
            if (activeBtn.found && elapsed >= 220L) {
                cyclesCompleted++
                transition("clicking_cook", nowMs)
                log("✅ Xong món #$cyclesCompleted -> Quay lại nấu tiếp!")
                return emptyList()
            }
            if (elapsed >= 260L && cookContinueClicks < 8) {
                cookContinueClicks++
                stateEnteredMs = nowMs
                lastDetail = "⚡ Chạm vùng an toàn đóng bảng thưởng (#$cookContinueClicks)"
                return listOf(TouchCommand.Tap(cx, cy, 60L, "Tiếp tục"))
            }
            if (cookContinueClicks >= 8) {
                cyclesCompleted++
                transition("clicking_cook", nowMs)
            }
            return emptyList()
        }

        return emptyList()
    }

    // -------------------- 3. EXPLORE & HOLD-PICKUP --------------------
    private fun stepExplorePickup(frame: FrameBuffer, nowMs: Long): List<TouchCommand> {
        state = "scanning_pickup"
        val pickPt = config.pointOf(CalibrationPointId.PICKUP_BUTTON)
        if ((nowMs - lastPickupMs) < config.pickupHoldMs + 350L) {
            return emptyList()
        }
        val hit = MobilePixelScanner.detectPickupPrompt(frame, pickPt)
        if (hit.found) {
            lastPickupMs = nowMs
            cyclesCompleted++
            val (px, py) = pickPt.toScreen(frame.width, frame.height)
            log("🧲 Thấy nút Nhặt (${hit.detail}) -> Nhấn giữ ${config.pickupHoldMs}ms (#$cyclesCompleted)")
            return listOf(TouchCommand.Hold(px, py, config.pickupHoldMs, "Giữ nút Nhặt hút đồ"))
        }
        lastDetail = "🧭 Đang quét nút Nhặt (${hit.detail})"
        return emptyList()
    }

    // -------------------- 4. WOOD CHOPPING & PROACTIVE HOLD-PICKUP --------------------
    private fun stepWoodChop(frame: FrameBuffer, nowMs: Long): List<TouchCommand> {
        val axePt = config.pointOf(CalibrationPointId.AXE_BUTTON)
        val pickPt = config.pointOf(CalibrationPointId.PICKUP_BUTTON)
        val (ax, ay) = axePt.toScreen(frame.width, frame.height)
        val (px, py) = pickPt.toScreen(frame.width, frame.height)

        // Proactive pickup scan: whenever Pickup prompt appears between swings, hold to vacuum!
        if ((nowMs - lastPickupMs) >= config.woodHoldPickupMs + 450L) {
            val pickHit = MobilePixelScanner.detectPickupPrompt(frame, pickPt)
            if (pickHit.found) {
                lastPickupMs = nowMs
                log("🧲 Chủ động quét thấy gỗ rơi -> Nhấn giữ Nhặt ${config.woodHoldPickupMs}ms!")
                return listOf(TouchCommand.Hold(px, py, config.woodHoldPickupMs, "Giữ Nhặt hút gỗ"))
            }
        }

        if (state == "idle" || state == "chopping") {
            if (state == "idle") {
                woodSwingsDone = 0
                transition("chopping", nowMs)
            }
            if (woodSwingsDone < config.woodSwingsPerTree) {
                if (woodSwingsDone == 0 || (nowMs - lastSwingMs) >= config.woodSwingIntervalMs) {
                    woodSwingsDone++
                    lastSwingMs = nowMs
                    log("🪓 Chặt gỗ nhát $woodSwingsDone/${config.woodSwingsPerTree}")
                    return listOf(TouchCommand.Tap(ax, ay, 80L, "Chặt cây"))
                }
                return emptyList()
            }
            // Wait 850ms after final swing so wood drops before holding Pickup
            if ((nowMs - lastSwingMs) >= 850L) {
                transition("vacuum_hold", nowMs)
                lastPickupMs = nowMs
                log("🧲 Xong ${config.woodSwingsPerTree} nhát -> Nhấn giữ Nhặt hút sạch gỗ!")
                return listOf(TouchCommand.Hold(px, py, config.woodHoldPickupMs, "Hút sạch gỗ"))
            }
            return emptyList()
        }

        if (state == "vacuum_hold") {
            if ((nowMs - stateEnteredMs) >= config.woodHoldPickupMs + 250L) {
                cyclesCompleted++
                transition("wait_next_tree", nowMs)
                log("✅ Xong cây #$cyclesCompleted · Hãy đi sang cây tiếp (${config.woodWaitNextTreeMs / 1000f}s)")
            }
            return emptyList()
        }

        if (state == "wait_next_tree") {
            if ((nowMs - stateEnteredMs) >= config.woodWaitNextTreeMs) {
                woodSwingsDone = 0
                transition("chopping", nowMs)
            }
        }
        return emptyList()
    }

    // -------------------- 5. RHYTHM DANCE (3-LANE ADAPTIVE PULSE) --------------------
    private fun stepRhythm(frame: FrameBuffer, nowMs: Long): List<TouchCommand> {
        state = "listening"
        val laneIds = arrayOf(
            CalibrationPointId.RHYTHM_LEFT,
            CalibrationPointId.RHYTHM_MID,
            CalibrationPointId.RHYTHM_RIGHT,
        )
        val cmds = mutableListOf<TouchCommand>()
        val thresh = config.rhythmSensitivity.coerceIn(0.10f, 0.60f)

        for (i in laneIds.indices) {
            val pt = config.pointOf(laneIds[i])
            val lum = MobilePixelScanner.patchLuminance(frame, pt)
            val base = laneBaseline[i]
            if (base < 0f) {
                laneBaseline[i] = lum
                continue
            }
            val delta = lum - base
            if (delta >= thresh && (nowMs - laneLastHitMs[i]) >= config.rhythmMinGapMs) {
                laneLastHitMs[i] = nowMs
                cyclesCompleted++
                val (tx, ty) = pt.toScreen(frame.width, frame.height)
                log("💃 Bắt nhịp ${laneIds[i].shortLabel} (+${"%.2f".format(delta)}) · #$cyclesCompleted")
                cmds += TouchCommand.Tap(tx, ty, 38L, "Nhịp ${laneIds[i].shortLabel}")
            } else {
                // Smooth EMA baseline adaptation so stage lights don't false-trigger
                laneBaseline[i] = base * 0.88f + lum * 0.12f
            }
        }
        return cmds
    }
}
