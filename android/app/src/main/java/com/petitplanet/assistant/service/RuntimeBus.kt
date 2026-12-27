package com.petitplanet.assistant.service

import com.petitplanet.assistant.core.AutomationConfig
import com.petitplanet.assistant.core.RuntimeSnapshot
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Shared in-process reactive state between Compose UI and background Android services.
 */
object RuntimeBus {
    private val _snapshot = MutableStateFlow(RuntimeSnapshot())
    val snapshot: StateFlow<RuntimeSnapshot> = _snapshot.asStateFlow()

    private val _overlayActive = MutableStateFlow(false)
    val overlayActive: StateFlow<Boolean> = _overlayActive.asStateFlow()

    private val _accessibilityConnected = MutableStateFlow(false)
    val accessibilityConnected: StateFlow<Boolean> = _accessibilityConnected.asStateFlow()

    private val _configFlow = MutableStateFlow(AutomationConfig())
    val configFlow: StateFlow<AutomationConfig> = _configFlow.asStateFlow()

    fun publishSnapshot(s: RuntimeSnapshot) {
        _snapshot.value = s
    }

    fun setOverlayActive(active: Boolean) {
        _overlayActive.value = active
    }

    fun setAccessibilityConnected(connected: Boolean) {
        _accessibilityConnected.value = connected
    }

    fun publishConfig(cfg: AutomationConfig) {
        _configFlow.value = cfg
    }
}
