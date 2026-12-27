package com.petitplanet.assistant

import com.petitplanet.assistant.core.AutomationConfig
import com.petitplanet.assistant.core.AutomationEngine
import com.petitplanet.assistant.core.AutomationMode
import com.petitplanet.assistant.core.CalibrationPointId
import com.petitplanet.assistant.core.CompanionWorkbenches
import com.petitplanet.assistant.core.FrameBuffer
import com.petitplanet.assistant.core.MobilePixelScanner
import com.petitplanet.assistant.core.TouchCommand
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AutomationEngineTest {

    private fun solidFrame(w: Int = 640, h: Int = 360, argb: Int = 0xFF284664.toInt(), ts: Long = 1000L): FrameBuffer {
        return FrameBuffer(w, h, IntArray(w * h) { argb }, ts)
    }

    private fun fillRect(frame: FrameBuffer, x0: Int, y0: Int, x1: Int, y1: Int, argb: Int) {
        val cx0 = x0.coerceIn(0, frame.width - 1)
        val cx1 = x1.coerceIn(cx0 + 1, frame.width)
        val cy0 = y0.coerceIn(0, frame.height - 1)
        val cy1 = y1.coerceIn(cy0 + 1, frame.height)
        for (y in cy0 until cy1) {
            val rowOff = y * frame.width
            for (x in cx0 until cx1) {
                frame.pixels[rowOff + x] = argb
            }
        }
    }

    @Test
    fun fishingDetectsGoldBiteAndReleasesOnRedTension() {
        val engine = AutomationEngine(AutomationConfig(mode = AutomationMode.FISHING, fishingAutoCast = false))
        // Step 1: idle -> watching_bite
        assertTrue(engine.step(solidFrame(ts = 1000L), 1000L).isEmpty())

        // Step 2: Golden bite burst appears -> immediately holds fishing button to hook!
        val biteFrame = solidFrame(ts = 1500L)
        fillRect(biteFrame, 300, 130, 340, 170, 0xFFFFD238.toInt())
        val hookCmds = engine.step(biteFrame, 1500L)
        assertEquals(1, hookCmds.size)
        assertTrue(hookCmds[0] is TouchCommand.Hold)

        // Step 3: Red tension appears -> MUST emit ZERO hold commands (release rod!)
        val redFrame = solidFrame(ts = 1800L)
        fillRect(redFrame, 280, 120, 360, 160, 0xFFE62828.toInt())
        assertTrue(MobilePixelScanner.detectRedTension(redFrame).found)
        assertTrue(engine.step(redFrame, 1800L).isEmpty())

        // Step 4: Red clears after 250ms -> resumes holding reel immediately!
        val safeFrame = solidFrame(ts = 2100L)
        val reelCmds = engine.step(safeFrame, 2100L)
        assertEquals(1, reelCmds.size)
        assertTrue(reelCmds[0] is TouchCommand.Hold)
    }

    @Test
    fun cookingTapsGoldenButtonSkipsImmediatelyAndLoops() {
        val cfg = AutomationConfig(mode = AutomationMode.COOKING, cookingTargetCount = 1)
        val engine = AutomationEngine(cfg)

        // Golden "Nấu Ăn" button at default (0.82, 0.86) on 640x360 = (525, 310)
        val kitFrame = solidFrame(ts = 1000L)
        fillRect(kitFrame, 495, 294, 555, 326, 0xFFF2BE3C.toInt())
        assertTrue(MobilePixelScanner.isGoldenButtonActive(kitFrame, cfg.pointOf(CalibrationPointId.COOK_BUTTON)).found)

        val cookCmds = engine.step(kitFrame, 1000L)
        assertEquals(1, cookCmds.size)
        assertTrue(cookCmds[0] is TouchCommand.Tap)

        // Top-right Skip badge appears at (0.90, 0.08) = (576, 29) -> dark pill + bright text
        val skipFrame = solidFrame(ts = 1250L)
        fillRect(skipFrame, 540, 16, 612, 42, 0xFF363A42.toInt())
        fillRect(skipFrame, 552, 24, 600, 34, 0xFFF5F7FA.toInt())
        assertTrue(MobilePixelScanner.detectSkipPrompt(skipFrame, cfg.pointOf(CalibrationPointId.COOK_SKIP)).found)

        val skipCmds = engine.step(skipFrame, 1250L)
        assertEquals(1, skipCmds.size)
        assertTrue(skipCmds[0] is TouchCommand.Tap)

        // Kitchen returns -> counts dish #1 and reaches target_count = 1
        engine.step(kitFrame, 1600L)
        assertEquals(1, engine.snapshot(true).cyclesCompleted)
    }

    @Test
    fun woodChopSwingsThreeTimesAndHoldsPickupVacuum() {
        val cfg = AutomationConfig(
            mode = AutomationMode.WOOD_CHOP,
            woodSwingsPerTree = 3,
            woodSwingIntervalMs = 1000L,
            woodHoldPickupMs = 1200L,
        )
        val engine = AutomationEngine(cfg)
        val plain = solidFrame()

        assertTrue(engine.step(plain, 1000L).single() is TouchCommand.Tap)
        assertTrue(engine.step(plain, 2050L).single() is TouchCommand.Tap)
        assertTrue(engine.step(plain, 3100L).single() is TouchCommand.Tap)
        // Waiting settle (<850ms)
        assertTrue(engine.step(plain, 3500L).isEmpty())
        // After settle -> holds Pickup button for 1200ms!
        val holdCmd = engine.step(plain, 4000L).single()
        assertTrue(holdCmd is TouchCommand.Hold)
        assertEquals(1200L, (holdCmd as TouchCommand.Hold).durationMs)
    }

    @Test
    fun rhythmDanceDetectsLaneFlashAboveAdaptiveBaseline() {
        val cfg = AutomationConfig(mode = AutomationMode.RHYTHM_DANCE, rhythmSensitivity = 0.22f)
        val engine = AutomationEngine(cfg)
        val darkStage = solidFrame(argb = 0xFF282036.toInt())

        // Warm-up baseline frames -> zero false triggers
        assertTrue(engine.step(darkStage, 1000L).isEmpty())
        assertTrue(engine.step(darkStage, 1040L).isEmpty())

        // Flash bright cyan note on LEFT lane (0.34*640=217, 0.80*360=288)
        val flash = solidFrame(argb = 0xFF282036.toInt(), ts = 1200L)
        fillRect(flash, 195, 266, 240, 310, 0xFF55F0FF.toInt())
        val hitCmds = engine.step(flash, 1200L)
        assertEquals(1, hitCmds.size)
        assertTrue(hitCmds[0] is TouchCommand.Tap)
    }

    @Test
    fun compostSolverFindsZeroOverflowSolution() {
        val sols = CompanionWorkbenches.solveCompostNpk(6, 6, 6, maxItems = 6)
        assertTrue(sols.isNotEmpty())
        assertEquals(0, sols.first().overflow)
        assertEquals(6, sols.first().resultN)
        assertEquals(6, sols.first().resultP)
        assertEquals(6, sols.first().resultK)
        assertFalse(CompanionWorkbenches.flowerRecipes.isEmpty())
    }
}
