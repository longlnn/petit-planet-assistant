package com.petitplanet.assistant.core

import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min

/**
 * Pure-Kotlin high-speed (<2ms) pixel scanner for Petit Planet Mobile screen buffers.
 * Works directly on `0xAARRGGBB` pixel arrays with subsampling so battery & CPU stay ultra-low.
 */
object MobilePixelScanner {

    data class DetectionResult(
        val found: Boolean,
        val score: Float = 0f,
        val centerX: Float = 0f,
        val centerY: Float = 0f,
        val detail: String = "",
    )

    private fun rgbToHsv(r: Int, g: Int, b: Int, out: FloatArray) {
        val rf = r / 255f
        val gf = g / 255f
        val bf = b / 255f
        val maxV = max(rf, max(gf, bf))
        val minV = min(rf, min(gf, bf))
        val delta = maxV - minV
        val h = when {
            delta < 1e-4f -> 0f
            maxV == rf -> 60f * (((gf - bf) / delta) % 6f)
            maxV == gf -> 60f * (((bf - rf) / delta) + 2f)
            else -> 60f * (((rf - gf) / delta) + 4f)
        }.let { if (it < 0f) it + 360f else it }
        val s = if (maxV <= 1e-4f) 0f else delta / maxV
        out[0] = h
        out[1] = s
        out[2] = maxV
    }

    /**
     * Detect golden fish bite exclamation/glow inside the center-upper water region.
     * Calibrated for luminous warm gold (`H in 32..62 deg`, `S >= 0.48`, `V >= 0.72`).
     */
    fun detectFishBiteGold(frame: FrameBuffer): DetectionResult {
        val x0 = (frame.width * 0.18f).toInt()
        val x1 = (frame.width * 0.82f).toInt()
        val y0 = (frame.height * 0.14f).toInt()
        val y1 = (frame.height * 0.74f).toInt()
        val step = max(2, frame.width / 320)
        val hsv = FloatArray(3)

        var goldHits = 0
        var sumX = 0L
        var sumY = 0L
        var sampled = 0

        var y = y0
        while (y < y1) {
            val rowOff = y * frame.width
            var x = x0
            while (x < x1) {
                val px = frame.pixels[rowOff + x]
                val r = (px ushr 16) and 0xFF
                val g = (px ushr 8) and 0xFF
                val b = px and 0xFF
                sampled++
                if (r >= 185 && g >= 145 && (r - b) >= 70 && (g - b) >= 45) {
                    rgbToHsv(r, g, b, hsv)
                    if (hsv[0] in 30f..64f && hsv[1] >= 0.46f && hsv[2] >= 0.72f) {
                        goldHits++
                        sumX += x
                        sumY += y
                    }
                }
                x += step
            }
            y += step
        }

        val ratio = if (sampled > 0) goldHits.toFloat() / sampled else 0f
        // Compact bright golden burst (not a giant yellow beach filling half the screen)
        val found = goldHits >= 18 && ratio in 0.0008f..0.09f
        val cx = if (goldHits > 0) sumX.toFloat() / goldHits else frame.width * 0.5f
        val cy = if (goldHits > 0) sumY.toFloat() / goldHits else frame.height * 0.45f
        return DetectionResult(
            found = found,
            score = (ratio * 25f).coerceIn(0f, 1f),
            centerX = cx,
            centerY = cy,
            detail = "gold=$goldHits (${"%.3f".format(ratio)})",
        )
    }

    /**
     * Detect red tension line / fish struggle warning in the central reeling arena.
     * Vivid red: `R >= 180`, `R - G >= 68`, `R - B >= 68`.
     */
    fun detectRedTension(frame: FrameBuffer): DetectionResult {
        val x0 = (frame.width * 0.16f).toInt()
        val x1 = (frame.width * 0.84f).toInt()
        val y0 = (frame.height * 0.18f).toInt()
        val y1 = (frame.height * 0.76f).toInt()
        val step = max(2, frame.width / 320)

        var redHits = 0
        var sampled = 0
        var y = y0
        while (y < y1) {
            val rowOff = y * frame.width
            var x = x0
            while (x < x1) {
                val px = frame.pixels[rowOff + x]
                val r = (px ushr 16) and 0xFF
                val g = (px ushr 8) and 0xFF
                val b = px and 0xFF
                sampled++
                if (r >= 180 && (r - g) >= 68 && (r - b) >= 68 && g <= 135 && b <= 135) {
                    redHits++
                }
                x += step
            }
            y += step
        }
        val ratio = if (sampled > 0) redHits.toFloat() / sampled else 0f
        val found = redHits >= 20 && ratio >= 0.0012f
        return DetectionResult(
            found = found,
            score = (ratio * 40f).coerceIn(0f, 1f),
            detail = "red=$redHits (${"%.3f".format(ratio)})",
        )
    }

    /**
     * Check whether the calibrated golden "Nấu Ăn" button is bright/active (vs grayed out = out of ingredients).
     */
    fun isGoldenButtonActive(frame: FrameBuffer, center: NormPoint): DetectionResult {
        val (cx, cy) = center.toScreen(frame.width, frame.height)
        val halfW = max(14, (frame.width * 0.045f).toInt())
        val halfH = max(10, (frame.height * 0.032f).toInt())
        val x0 = (cx.toInt() - halfW).coerceIn(0, frame.width - 1)
        val x1 = (cx.toInt() + halfW).coerceIn(x0 + 1, frame.width)
        val y0 = (cy.toInt() - halfH).coerceIn(0, frame.height - 1)
        val y1 = (cy.toInt() + halfH).coerceIn(y0 + 1, frame.height)
        val hsv = FloatArray(3)

        var gold = 0
        var total = 0
        for (y in y0 until y1 step 2) {
            val rowOff = y * frame.width
            for (x in x0 until x1 step 2) {
                val px = frame.pixels[rowOff + x]
                val r = (px ushr 16) and 0xFF
                val g = (px ushr 8) and 0xFF
                val b = px and 0xFF
                total++
                if (r >= 155 && g >= 120 && (r - b) >= 45) {
                    rgbToHsv(r, g, b, hsv)
                    if (hsv[0] in 24f..68f && hsv[1] >= 0.32f && hsv[2] >= 0.58f) {
                        gold++
                    }
                }
            }
        }
        val ratio = if (total > 0) gold.toFloat() / total else 0f
        return DetectionResult(
            found = ratio >= 0.16f,
            score = ratio.coerceIn(0f, 1f),
            centerX = cx,
            centerY = cy,
            detail = "goldBtn=${"%.2f".format(ratio)}",
        )
    }

    /**
     * Detect top-right Skip / Bỏ qua prompt by checking crisp high-contrast bright ink + dark pill around `skipPoint`.
     */
    fun detectSkipPrompt(frame: FrameBuffer, skipPoint: NormPoint): DetectionResult {
        val (cx, cy) = skipPoint.toScreen(frame.width, frame.height)
        val halfW = max(18, (frame.width * 0.06f).toInt())
        val halfH = max(12, (frame.height * 0.045f).toInt())
        val x0 = (cx.toInt() - halfW).coerceIn(0, frame.width - 1)
        val x1 = (cx.toInt() + halfW).coerceIn(x0 + 1, frame.width)
        val y0 = (cy.toInt() - halfH).coerceIn(0, frame.height - 1)
        val y1 = (cy.toInt() + halfH).coerceIn(y0 + 1, frame.height)

        var bright = 0
        var dark = 0
        var total = 0
        for (y in y0 until y1 step 2) {
            val rowOff = y * frame.width
            for (x in x0 until x1 step 2) {
                val px = frame.pixels[rowOff + x]
                val r = (px ushr 16) and 0xFF
                val g = (px ushr 8) and 0xFF
                val b = px and 0xFF
                val luma = (r * 30 + g * 59 + b * 11) / 100
                val spread = max(r, max(g, b)) - min(r, min(g, b))
                total++
                if (luma >= 190 && spread <= 55) bright++
                else if (luma <= 95 && spread <= 65) dark++
            }
        }
        val brightRatio = if (total > 0) bright.toFloat() / total else 0f
        val darkRatio = if (total > 0) dark.toFloat() / total else 0f
        val found = brightRatio in 0.04f..0.48f && darkRatio >= 0.14f
        return DetectionResult(
            found = found,
            score = (brightRatio + darkRatio).coerceIn(0f, 1f),
            centerX = cx,
            centerY = cy,
            detail = "skipB=${"%.2f".format(brightRatio)},D=${"%.2f".format(darkRatio)}",
        )
    }

    /**
     * Detect active pickup prompt around calibrated `pickupPoint` (dark translucent pill + crisp bright icon/text).
     */
    fun detectPickupPrompt(frame: FrameBuffer, pickupPoint: NormPoint): DetectionResult {
        val (cx, cy) = pickupPoint.toScreen(frame.width, frame.height)
        val halfW = max(16, (frame.width * 0.055f).toInt())
        val halfH = max(12, (frame.height * 0.04f).toInt())
        val x0 = (cx.toInt() - halfW).coerceIn(0, frame.width - 1)
        val x1 = (cx.toInt() + halfW).coerceIn(x0 + 1, frame.width)
        val y0 = (cy.toInt() - halfH).coerceIn(0, frame.height - 1)
        val y1 = (cy.toInt() + halfH).coerceIn(y0 + 1, frame.height)

        var dark = 0
        var cream = 0
        var total = 0
        for (y in y0 until y1 step 2) {
            val rowOff = y * frame.width
            for (x in x0 until x1 step 2) {
                val px = frame.pixels[rowOff + x]
                val r = (px ushr 16) and 0xFF
                val g = (px ushr 8) and 0xFF
                val b = px and 0xFF
                val luma = (r * 30 + g * 59 + b * 11) / 100
                val spread = max(r, max(g, b)) - min(r, min(g, b))
                total++
                if (luma in 24..108 && spread <= 52) dark++
                else if (luma >= 188 && spread <= 60) cream++
            }
        }
        val darkRatio = if (total > 0) dark.toFloat() / total else 0f
        val creamRatio = if (total > 0) cream.toFloat() / total else 0f
        val found = darkRatio >= 0.24f && creamRatio in 0.03f..0.46f
        return DetectionResult(
            found = found,
            score = (darkRatio * 0.6f + creamRatio).coerceIn(0f, 1f),
            centerX = cx,
            centerY = cy,
            detail = "pickD=${"%.2f".format(darkRatio)},W=${"%.2f".format(creamRatio)}",
        )
    }

    /**
     * Compute mean luminance (0..1) inside a small patch around a Rhythm lane target.
     */
    fun patchLuminance(frame: FrameBuffer, point: NormPoint): Float {
        val (cx, cy) = point.toScreen(frame.width, frame.height)
        val half = max(10, (frame.height * 0.035f).toInt())
        val x0 = (cx.toInt() - half).coerceIn(0, frame.width - 1)
        val x1 = (cx.toInt() + half).coerceIn(x0 + 1, frame.width)
        val y0 = (cy.toInt() - half).coerceIn(0, frame.height - 1)
        val y1 = (cy.toInt() + half).coerceIn(y0 + 1, frame.height)

        var sum = 0L
        var cnt = 0
        for (y in y0 until y1 step 2) {
            val rowOff = y * frame.width
            for (x in x0 until x1 step 2) {
                val px = frame.pixels[rowOff + x]
                val r = (px ushr 16) and 0xFF
                val g = (px ushr 8) and 0xFF
                val b = px and 0xFF
                sum += (r * 30 + g * 59 + b * 11) / 100
                cnt++
            }
        }
        return if (cnt > 0) (sum.toFloat() / cnt) / 255f else 0f
    }

    /**
     * Mean absolute luminance delta between two same-size frames (0..255).
     */
    fun motionScore(a: FrameBuffer?, b: FrameBuffer): Float {
        if (a == null || a.width != b.width || a.height != b.height) return 0f
        val step = max(6, b.width / 96)
        var diffSum = 0L
        var cnt = 0
        var y = 0
        while (y < b.height) {
            val rowOff = y * b.width
            var x = 0
            while (x < b.width) {
                val pa = a.pixels[rowOff + x]
                val pb = b.pixels[rowOff + x]
                val la = (((pa ushr 16) and 0xFF) + ((pa ushr 8) and 0xFF) + (pa and 0xFF)) / 3
                val lb = (((pb ushr 16) and 0xFF) + ((pb ushr 8) and 0xFF) + (pb and 0xFF)) / 3
                diffSum += abs(la - lb)
                cnt++
                x += step
            }
            y += step
        }
        return if (cnt > 0) diffSum.toFloat() / cnt else 0f
    }
}
