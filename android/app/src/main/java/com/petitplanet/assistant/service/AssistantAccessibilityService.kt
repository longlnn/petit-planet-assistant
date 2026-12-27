package com.petitplanet.assistant.service

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.graphics.Path
import android.view.accessibility.AccessibilityEvent
import com.petitplanet.assistant.core.TouchCommand
import java.lang.ref.WeakReference

/**
 * Non-root touch gesture executor using Android's official AccessibilityService `dispatchGesture`.
 */
class AssistantAccessibilityService : AccessibilityService() {

    override fun onServiceConnected() {
        super.onServiceConnected()
        instanceRef = WeakReference(this)
        RuntimeBus.setAccessibilityConnected(true)
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        // No UI tree scraping needed — pixel-only automation
    }

    override fun onInterrupt() = Unit

    override fun onDestroy() {
        super.onDestroy()
        if (instanceRef?.get() === this) {
            instanceRef = null
        }
        RuntimeBus.setAccessibilityConnected(false)
    }

    fun execute(command: TouchCommand): Boolean {
        val path = Path()
        val durationMs: Long
        when (command) {
            is TouchCommand.Tap -> {
                path.moveTo(command.x, command.y)
                durationMs = command.durationMs.coerceIn(25L, 250L)
            }
            is TouchCommand.Hold -> {
                path.moveTo(command.x, command.y)
                durationMs = command.durationMs.coerceIn(80L, 4000L)
            }
            is TouchCommand.Swipe -> {
                path.moveTo(command.x1, command.y1)
                path.lineTo(command.x2, command.y2)
                durationMs = command.durationMs.coerceIn(100L, 2000L)
            }
        }
        val stroke = GestureDescription.StrokeDescription(path, 0L, durationMs)
        val desc = GestureDescription.Builder().addStroke(stroke).build()
        return try {
            dispatchGesture(desc, null, null)
        } catch (_: Throwable) {
            false
        }
    }

    companion object {
        @Volatile
        private var instanceRef: WeakReference<AssistantAccessibilityService>? = null

        fun current(): AssistantAccessibilityService? = instanceRef?.get()

        fun isConnected(): Boolean = current() != null

        fun dispatch(command: TouchCommand): Boolean = current()?.execute(command) ?: false
    }
}
