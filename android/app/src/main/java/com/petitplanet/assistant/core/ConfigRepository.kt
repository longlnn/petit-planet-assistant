package com.petitplanet.assistant.core

import android.content.Context
import android.content.SharedPreferences

/**
 * Persistent preferences store for Android automation config and calibrated screen points.
 */
class ConfigRepository(context: Context) {

    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences("petit_planet_android_v2", Context.MODE_PRIVATE)

    fun load(): AutomationConfig {
        val modeId = prefs.getString("mode", AutomationMode.FISHING.id)
        val mode = AutomationMode.entries.firstOrNull { it.id == modeId } ?: AutomationMode.FISHING
        val pts = CalibrationPointId.entries.associateWith { id ->
            val x = prefs.getFloat("pt_${id.key}_x", id.defaultX)
            val y = prefs.getFloat("pt_${id.key}_y", id.defaultY)
            NormPoint(x.coerceIn(0.02f, 0.98f), y.coerceIn(0.02f, 0.98f))
        }
        return AutomationConfig(
            mode = mode,
            fishingAutoCast = prefs.getBoolean("fish_auto_cast", false),
            cookingTargetCount = prefs.getInt("cook_target_count", 0),
            cookingStepDelayMs = prefs.getLong("cook_step_delay_ms", 450L),
            cookingMaxAnimMs = prefs.getLong("cook_max_anim_ms", 4200L),
            pickupHoldMs = prefs.getLong("pickup_hold_ms", 1000L),
            woodSwingsPerTree = prefs.getInt("wood_swings", 3),
            woodSwingIntervalMs = prefs.getLong("wood_swing_ms", 1150L),
            woodHoldPickupMs = prefs.getLong("wood_hold_pickup_ms", 1200L),
            woodWaitNextTreeMs = prefs.getLong("wood_wait_next_ms", 1800L),
            rhythmSensitivity = prefs.getFloat("rhythm_sens", 0.24f),
            rhythmMinGapMs = prefs.getLong("rhythm_min_gap_ms", 135L),
            minimizeBubbleWhileRunning = prefs.getBoolean("min_bubble_running", true),
            points = pts,
        )
    }

    fun save(cfg: AutomationConfig) {
        prefs.edit().apply {
            putString("mode", cfg.mode.id)
            putBoolean("fish_auto_cast", cfg.fishingAutoCast)
            putInt("cook_target_count", cfg.cookingTargetCount)
            putLong("cook_step_delay_ms", cfg.cookingStepDelayMs)
            putLong("cook_max_anim_ms", cfg.cookingMaxAnimMs)
            putLong("pickup_hold_ms", cfg.pickupHoldMs)
            putInt("wood_swings", cfg.woodSwingsPerTree)
            putLong("wood_swing_ms", cfg.woodSwingIntervalMs)
            putLong("wood_hold_pickup_ms", cfg.woodHoldPickupMs)
            putLong("wood_wait_next_ms", cfg.woodWaitNextTreeMs)
            putFloat("rhythm_sens", cfg.rhythmSensitivity)
            putLong("rhythm_min_gap_ms", cfg.rhythmMinGapMs)
            putBoolean("min_bubble_running", cfg.minimizeBubbleWhileRunning)
            for ((id, pt) in cfg.points) {
                putFloat("pt_${id.key}_x", pt.x)
                putFloat("pt_${id.key}_y", pt.y)
            }
            apply()
        }
    }

    fun updatePoint(id: CalibrationPointId, x: Float, y: Float): AutomationConfig {
        val cur = load()
        val updated = cur.copy(points = cur.points + (id to NormPoint(x.coerceIn(0.02f, 0.98f), y.coerceIn(0.02f, 0.98f))))
        save(updated)
        return updated
    }

    fun resetPoints(): AutomationConfig {
        val cur = load()
        val updated = cur.copy(points = AutomationConfig.defaultPoints())
        save(updated)
        return updated
    }
}
