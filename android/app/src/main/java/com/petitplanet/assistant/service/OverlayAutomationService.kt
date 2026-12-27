package com.petitplanet.assistant.service

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.Looper
import android.util.DisplayMetrics
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import com.petitplanet.assistant.MainActivity
import com.petitplanet.assistant.core.AutomationConfig
import com.petitplanet.assistant.core.AutomationEngine
import com.petitplanet.assistant.core.AutomationMode
import com.petitplanet.assistant.core.CalibrationPointId
import com.petitplanet.assistant.core.ConfigRepository
import com.petitplanet.assistant.core.FrameBuffer
import kotlin.math.abs

/**
 * Foreground Service combining:
 * 1. Android 8-15 compliant MediaProjection screen capture (pure Kotlin RGBA pixel buffer)
 * 2. Minimalist draggable Floating Bubble controller (auto-minimizes while running!)
 * 3. Interactive On-Screen Point Calibrator overlay (drag pins directly onto Petit Planet Mobile buttons)
 */
class OverlayAutomationService : Service() {

    private lateinit var windowManager: WindowManager
    private lateinit var configRepo: ConfigRepository
    private lateinit var engine: AutomationEngine

    private val mainHandler = Handler(Looper.getMainLooper())
    private var workerThread: HandlerThread? = null
    private var workerHandler: Handler? = null

    private var mediaProjection: MediaProjection? = null
    private var virtualDisplay: VirtualDisplay? = null
    private var imageReader: ImageReader? = null

    private var screenWidth = 1280
    private var screenHeight = 720
    private var captureWidth = 640
    private var captureHeight = 360

    @Volatile
    private var isRunningAutomation = false
    private var isExpanded = true
    private var isCalibrating = false

    private var floatingRoot: View? = null
    private var floatingParams: WindowManager.LayoutParams? = null
    private var btnPlayStop: TextView? = null
    private var btnMode: TextView? = null
    private var panelButtons: LinearLayout? = null
    private var bubbleDot: TextView? = null

    private var calibratorRoot: FrameLayout? = null
    private var calibratorParams: WindowManager.LayoutParams? = null

    private val loopRunnable = object : Runnable {
        override fun run() {
            if (!isRunningAutomation) return
            val frame = grabLatestFrame()
            if (frame != null) {
                val cmds = engine.step(frame, System.currentTimeMillis())
                for (cmd in cmds) {
                    // Scale capture-buffer coordinates back to full physical screen coordinates
                    val sx = screenWidth.toFloat() / frame.width.coerceAtLeast(1)
                    val sy = screenHeight.toFloat() / frame.height.coerceAtLeast(1)
                    val scaled = when (cmd) {
                        is com.petitplanet.assistant.core.TouchCommand.Tap ->
                            cmd.copy(x = cmd.x * sx, y = cmd.y * sy)
                        is com.petitplanet.assistant.core.TouchCommand.Hold ->
                            cmd.copy(x = cmd.x * sx, y = cmd.y * sy)
                        is com.petitplanet.assistant.core.TouchCommand.Swipe ->
                            cmd.copy(x1 = cmd.x1 * sx, y1 = cmd.y1 * sy, x2 = cmd.x2 * sx, y2 = cmd.y2 * sy)
                    }
                    AssistantAccessibilityService.dispatch(scaled)
                }
                RuntimeBus.publishSnapshot(engine.snapshot(running = true))
            }
            val delayMs = if (configRepo.load().mode == AutomationMode.RHYTHM_DANCE) 30L else 60L
            workerHandler?.postDelayed(this, delayMs)
        }
    }

    override fun onCreate() {
        super.onCreate()
        windowManager = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        configRepo = ConfigRepository(this)
        val initialCfg = configRepo.load()
        RuntimeBus.publishConfig(initialCfg)
        engine = AutomationEngine(initialCfg)

        val thread = HandlerThread("pp-android-vision").apply { start() }
        workerThread = thread
        workerHandler = Handler(thread.looper)

        refreshScreenDimensions()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP_SERVICE -> {
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_OPEN_CALIBRATOR -> {
                mainHandler.post { openCalibratorOverlay() }
                return START_STICKY
            }
            ACTION_RELOAD_CONFIG -> {
                val cfg = configRepo.load()
                engine.updateConfig(cfg)
                RuntimeBus.publishConfig(cfg)
                mainHandler.post { refreshFloatingUi() }
                return START_STICKY
            }
        }

        startAsForeground()

        val resultCode = intent?.getIntExtra(EXTRA_RESULT_CODE, Activity.RESULT_CANCELED) ?: Activity.RESULT_CANCELED
        val resultData: Intent? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            intent?.getParcelableExtra(EXTRA_RESULT_DATA, Intent::class.java)
        } else {
            @Suppress("DEPRECATION")
            intent?.getParcelableExtra(EXTRA_RESULT_DATA)
        }

        if (resultCode == Activity.RESULT_OK && resultData != null) {
            setupMediaProjection(resultCode, resultData)
        }

        showFloatingBubble()
        RuntimeBus.setOverlayActive(true)
        RuntimeBus.publishSnapshot(engine.snapshot(running = isRunningAutomation))
        return START_STICKY
    }

    private fun startAsForeground() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val channel = NotificationChannel(
            CHANNEL_ID,
            "Petit Planet Assistant",
            NotificationManager.IMPORTANCE_LOW,
        )
        nm.createNotificationChannel(channel)

        val openIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val stopIntent = PendingIntent.getService(
            this,
            1,
            Intent(this, OverlayAutomationService::class.java).setAction(ACTION_STOP_SERVICE),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val notif = Notification.Builder(this, CHANNEL_ID)
            .setContentTitle("Petit Planet Assistant v2.0")
            .setContentText("Nút nổi đang hoạt động — chạm để mở bảng điều khiển")
            .setSmallIcon(android.R.drawable.ic_menu_compass)
            .setContentIntent(openIntent)
            .addAction(Notification.Action.Builder(null, "Tắt nút nổi", stopIntent).build())
            .setOngoing(true)
            .build()

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
        } else {
            startForeground(NOTIF_ID, notif)
        }
    }

    private fun refreshScreenDimensions() {
        val metrics = DisplayMetrics()
        @Suppress("DEPRECATION")
        windowManager.defaultDisplay.getRealMetrics(metrics)
        screenWidth = metrics.widthPixels.coerceAtLeast(360)
        screenHeight = metrics.heightPixels.coerceAtLeast(360)
        // Half-res capture buffer -> 4x faster pixel scanning, ~1ms/frame!
        captureWidth = (screenWidth / 2).coerceAtLeast(320)
        captureHeight = (screenHeight / 2).coerceAtLeast(240)
    }

    private fun setupMediaProjection(resultCode: Int, data: Intent) {
        releaseProjection()
        refreshScreenDimensions()
        val mgr = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val proj = mgr.getMediaProjection(resultCode, data) ?: return
        mediaProjection = proj

        // Android 14+ requires registering a callback BEFORE createVirtualDisplay!
        proj.registerCallback(
            object : MediaProjection.Callback() {
                override fun onStop() {
                    mainHandler.post {
                        stopAutomation()
                        releaseProjection()
                    }
                }
            },
            mainHandler,
        )

        val reader = ImageReader.newInstance(captureWidth, captureHeight, PixelFormat.RGBA_8888, 2)
        imageReader = reader
        virtualDisplay = proj.createVirtualDisplay(
            "PetitPlanetScreen",
            captureWidth,
            captureHeight,
            resources.displayMetrics.densityDpi,
            DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
            reader.surface,
            null,
            workerHandler,
        )
    }

    private fun grabLatestFrame(): FrameBuffer? {
        val reader = imageReader ?: return null
        val image = try {
            reader.acquireLatestImage()
        } catch (_: Throwable) {
            null
        } ?: return null

        return try {
            val plane = image.planes[0]
            val buffer = plane.buffer
            val pixelStride = plane.pixelStride
            val rowStride = plane.rowStride
            val w = image.width
            val h = image.height
            val out = IntArray(w * h)
            val rowBytes = ByteArray(rowStride)

            for (y in 0 until h) {
                buffer.position(y * rowStride)
                val toRead = minOf(rowStride, buffer.remaining())
                buffer.get(rowBytes, 0, toRead)
                val rowOff = y * w
                var x = 0
                while (x < w) {
                    val idx = x * pixelStride
                    if (idx + 2 < toRead) {
                        val r = rowBytes[idx].toInt() and 0xFF
                        val g = rowBytes[idx + 1].toInt() and 0xFF
                        val b = rowBytes[idx + 2].toInt() and 0xFF
                        out[rowOff + x] = (0xFF shl 24) or (r shl 16) or (g shl 8) or b
                    }
                    x++
                }
            }
            FrameBuffer(w, h, out, System.currentTimeMillis())
        } catch (_: Throwable) {
            null
        } finally {
            image.close()
        }
    }

    // -------------------- FLOATING BUBBLE UI --------------------
    private fun showFloatingBubble() {
        if (floatingRoot != null) {
            refreshFloatingUi()
            return
        }
        val dp = resources.displayMetrics.density
        val container = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding((6 * dp).toInt(), (5 * dp).toInt(), (6 * dp).toInt(), (5 * dp).toInt())
            background = GradientDrawable().apply {
                setColor(Color.parseColor("#E016181C"))
                cornerRadius = 24 * dp
                setStroke((1.2f * dp).toInt(), Color.parseColor("#66389BFF"))
            }
        }

        val dot = TextView(this).apply {
            text = "🪐"
            textSize = 15f
            gravity = Gravity.CENTER
            setTextColor(Color.WHITE)
            setPadding((6 * dp).toInt(), (4 * dp).toInt(), (6 * dp).toInt(), (4 * dp).toInt())
        }
        bubbleDot = dot

        val btns = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        panelButtons = btns

        fun pillBtn(label: String, bgHex: String, onClick: () -> Unit): TextView = TextView(this).apply {
            text = label
            textSize = 12f
            setTextColor(Color.WHITE)
            setPadding((9 * dp).toInt(), (5 * dp).toInt(), (9 * dp).toInt(), (5 * dp).toInt())
            background = GradientDrawable().apply {
                setColor(Color.parseColor(bgHex))
                cornerRadius = 16 * dp
            }
            val lp = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            )
            lp.marginStart = (5 * dp).toInt()
            layoutParams = lp
            setOnClickListener { onClick() }
        }

        val playStop = pillBtn("▶ Chạy", "#1D84FF") { toggleAutomation() }
        val modeBtn = pillBtn("🎣", "#252932") { cycleMode() }
        val calibBtn = pillBtn("🎯", "#252932") { openCalibratorOverlay() }
        val closeBtn = pillBtn("✖", "#4A2229") { stopSelf() }

        btnPlayStop = playStop
        btnMode = modeBtn
        btns.addView(playStop)
        btns.addView(modeBtn)
        btns.addView(calibBtn)
        btns.addView(closeBtn)

        container.addView(dot)
        container.addView(btns)

        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = (14 * dp).toInt()
            y = (110 * dp).toInt()
        }

        // Smooth drag-or-tap on the planet icon
        var downX = 0f
        var downY = 0f
        var initX = 0
        var initY = 0
        var dragged = false
        dot.setOnTouchListener { _, ev ->
            when (ev.action) {
                MotionEvent.ACTION_DOWN -> {
                    downX = ev.rawX
                    downY = ev.rawY
                    initX = params.x
                    initY = params.y
                    dragged = false
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = (ev.rawX - downX).toInt()
                    val dy = (ev.rawY - downY).toInt()
                    if (abs(dx) > 8 || abs(dy) > 8) dragged = true
                    params.x = initX + dx
                    params.y = initY + dy
                    try {
                        windowManager.updateViewLayout(container, params)
                    } catch (_: Throwable) {}
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (!dragged) {
                        if (isRunningAutomation && !isExpanded) {
                            stopAutomation()
                        } else {
                            isExpanded = !isExpanded
                            refreshFloatingUi()
                        }
                    }
                    true
                }
                else -> false
            }
        }

        floatingRoot = container
        floatingParams = params
        windowManager.addView(container, params)
        refreshFloatingUi()
    }

    private fun refreshFloatingUi() {
        val cfg = configRepo.load()
        btnMode?.text = "${cfg.mode.emoji} ${cfg.mode.title.substringBefore(' ')}"
        btnPlayStop?.text = if (isRunningAutomation) "⏹ Dừng" else "▶ Chạy"
        (btnPlayStop?.background as? GradientDrawable)?.setColor(
            Color.parseColor(if (isRunningAutomation) "#DC3C48" else "#1D84FF"),
        )
        val showExpanded = isExpanded && !(isRunningAutomation && cfg.minimizeBubbleWhileRunning)
        panelButtons?.visibility = if (showExpanded) View.VISIBLE else View.GONE
        bubbleDot?.text = if (isRunningAutomation) "🟢" else "🪐"
        floatingRoot?.alpha = if (isRunningAutomation && cfg.minimizeBubbleWhileRunning) 0.55f else 0.96f
    }

    private fun toggleAutomation() {
        if (isRunningAutomation) {
            stopAutomation()
        } else {
            startAutomation()
        }
    }

    private fun startAutomation() {
        if (!AssistantAccessibilityService.isConnected()) {
            Toast.makeText(this, "Hãy bật Dịch vụ Trợ năng (Accessibility) cho Petit Planet Assistant!", Toast.LENGTH_LONG).show()
            return
        }
        if (imageReader == null) {
            Toast.makeText(this, "Hãy mở app và cấp quyền Ghi màn hình (MediaProjection) trước!", Toast.LENGTH_LONG).show()
            return
        }
        refreshScreenDimensions()
        val cfg = configRepo.load()
        engine.updateConfig(cfg)
        engine.reset()
        isRunningAutomation = true
        if (cfg.minimizeBubbleWhileRunning) isExpanded = false
        refreshFloatingUi()
        RuntimeBus.publishSnapshot(engine.snapshot(running = true))
        workerHandler?.removeCallbacks(loopRunnable)
        workerHandler?.post(loopRunnable)
    }

    private fun stopAutomation() {
        isRunningAutomation = false
        isExpanded = true
        workerHandler?.removeCallbacks(loopRunnable)
        refreshFloatingUi()
        RuntimeBus.publishSnapshot(engine.snapshot(running = false))
    }

    private fun cycleMode() {
        if (isRunningAutomation) stopAutomation()
        val cur = configRepo.load()
        val nextCfg = cur.copy(mode = cur.mode.next())
        configRepo.save(nextCfg)
        engine.updateConfig(nextCfg)
        RuntimeBus.publishConfig(nextCfg)
        refreshFloatingUi()
        Toast.makeText(this, "Đã chuyển sang: ${nextCfg.mode.emoji} ${nextCfg.mode.title}", Toast.LENGTH_SHORT).show()
    }

    // -------------------- ON-SCREEN INTERACTIVE POINT CALIBRATOR --------------------
    private fun openCalibratorOverlay() {
        if (isCalibrating) {
            closeCalibratorOverlay()
            return
        }
        stopAutomation()
        refreshScreenDimensions()
        isCalibrating = true
        val dp = resources.displayMetrics.density
        val cfg = configRepo.load()

        val relevantPoints = when (cfg.mode) {
            AutomationMode.FISHING -> listOf(CalibrationPointId.FISH_ACTION)
            AutomationMode.COOKING -> listOf(
                CalibrationPointId.COOK_BUTTON,
                CalibrationPointId.COOK_SKIP,
                CalibrationPointId.COOK_CONTINUE,
            )
            AutomationMode.EXPLORE_PICKUP -> listOf(CalibrationPointId.PICKUP_BUTTON)
            AutomationMode.WOOD_CHOP -> listOf(CalibrationPointId.AXE_BUTTON, CalibrationPointId.PICKUP_BUTTON)
            AutomationMode.RHYTHM_DANCE -> listOf(
                CalibrationPointId.RHYTHM_LEFT,
                CalibrationPointId.RHYTHM_MID,
                CalibrationPointId.RHYTHM_RIGHT,
            )
        }

        val root = FrameLayout(this).apply {
            setBackgroundColor(Color.parseColor("#55000000"))
        }

        val workingCoords = relevantPoints.associateWith { cfg.pointOf(it) }.toMutableMap()

        // Top instruction + Save / Cancel bar
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding((12 * dp).toInt(), (8 * dp).toInt(), (12 * dp).toInt(), (8 * dp).toInt())
            background = GradientDrawable().apply {
                setColor(Color.parseColor("#EE16181C"))
                cornerRadius = 18 * dp
                setStroke((1 * dp).toInt(), Color.parseColor("#389BFF"))
            }
        }
        val tip = TextView(this).apply {
            text = "🎯 Kéo các vòng tròn đặt đúng vào nút trong game (${cfg.mode.title})"
            setTextColor(Color.WHITE)
            textSize = 12f
        }
        val btnSave = Button(this).apply {
            text = "💾 Lưu"
            setOnClickListener {
                var updated = configRepo.load()
                for ((id, pt) in workingCoords) {
                    updated = configRepo.updatePoint(id, pt.x, pt.y)
                }
                engine.updateConfig(updated)
                RuntimeBus.publishConfig(updated)
                Toast.makeText(this@OverlayAutomationService, "✅ Đã lưu tọa độ nút!", Toast.LENGTH_SHORT).show()
                closeCalibratorOverlay()
            }
        }
        val btnCancel = Button(this).apply {
            text = "✖ Hủy"
            setOnClickListener { closeCalibratorOverlay() }
        }
        bar.addView(tip)
        bar.addView(btnSave)
        bar.addView(btnCancel)
        val barLp = FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.WRAP_CONTENT,
            FrameLayout.LayoutParams.WRAP_CONTENT,
            Gravity.TOP or Gravity.CENTER_HORIZONTAL,
        ).apply { topMargin = (14 * dp).toInt() }
        root.addView(bar, barLp)

        val pinSize = (54 * dp).toInt()
        for (pid in relevantPoints) {
            val pt = workingCoords[pid]!!
            val (px, py) = pt.toScreen(screenWidth, screenHeight)
            val pin = TextView(this).apply {
                text = pid.shortLabel
                textSize = 11f
                gravity = Gravity.CENTER
                setTextColor(Color.WHITE)
                background = GradientDrawable().apply {
                    shape = GradientDrawable.OVAL
                    setColor(Color.argb(175, ((pid.colorArgb shr 16) and 0xFF).toInt(), ((pid.colorArgb shr 8) and 0xFF).toInt(), (pid.colorArgb and 0xFF).toInt()))
                    setStroke((2.5f * dp).toInt(), Color.WHITE)
                }
            }
            val lp = FrameLayout.LayoutParams(pinSize, pinSize).apply {
                leftMargin = (px - pinSize / 2f).toInt().coerceIn(0, screenWidth - pinSize)
                topMargin = (py - pinSize / 2f).toInt().coerceIn(0, screenHeight - pinSize)
            }
            var startRawX = 0f
            var startRawY = 0f
            var startLeft = 0
            var startTop = 0
            pin.setOnTouchListener { v, ev ->
                val curLp = v.layoutParams as FrameLayout.LayoutParams
                when (ev.action) {
                    MotionEvent.ACTION_DOWN -> {
                        startRawX = ev.rawX
                        startRawY = ev.rawY
                        startLeft = curLp.leftMargin
                        startTop = curLp.topMargin
                        true
                    }
                    MotionEvent.ACTION_MOVE -> {
                        val nl = (startLeft + (ev.rawX - startRawX).toInt()).coerceIn(0, screenWidth - pinSize)
                        val nt = (startTop + (ev.rawY - startRawY).toInt()).coerceIn(0, screenHeight - pinSize)
                        curLp.leftMargin = nl
                        curLp.topMargin = nt
                        v.layoutParams = curLp
                        val nx = ((nl + pinSize / 2f) / screenWidth.toFloat()).coerceIn(0.02f, 0.98f)
                        val ny = ((nt + pinSize / 2f) / screenHeight.toFloat()).coerceIn(0.02f, 0.98f)
                        workingCoords[pid] = com.petitplanet.assistant.core.NormPoint(nx, ny)
                        true
                    }
                    else -> true
                }
            }
            root.addView(pin, lp)
        }

        val cParams = WindowManager.LayoutParams(
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT,
        )
        calibratorRoot = root
        calibratorParams = cParams
        windowManager.addView(root, cParams)
    }

    private fun closeCalibratorOverlay() {
        isCalibrating = false
        calibratorRoot?.let {
            try {
                windowManager.removeView(it)
            } catch (_: Throwable) {}
        }
        calibratorRoot = null
        calibratorParams = null
    }

    private fun releaseProjection() {
        try { virtualDisplay?.release() } catch (_: Throwable) {}
        try { imageReader?.close() } catch (_: Throwable) {}
        try { mediaProjection?.stop() } catch (_: Throwable) {}
        virtualDisplay = null
        imageReader = null
        mediaProjection = null
    }

    override fun onDestroy() {
        super.onDestroy()
        stopAutomation()
        closeCalibratorOverlay()
        floatingRoot?.let {
            try { windowManager.removeView(it) } catch (_: Throwable) {}
        }
        floatingRoot = null
        releaseProjection()
        workerThread?.quitSafely()
        workerThread = null
        workerHandler = null
        RuntimeBus.setOverlayActive(false)
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        const val CHANNEL_ID = "petit_planet_android_overlay"
        const val NOTIF_ID = 2002
        const val EXTRA_RESULT_CODE = "mp_result_code"
        const val EXTRA_RESULT_DATA = "mp_result_data"
        const val ACTION_STOP_SERVICE = "com.petitplanet.assistant.STOP_OVERLAY"
        const val ACTION_OPEN_CALIBRATOR = "com.petitplanet.assistant.OPEN_CALIBRATOR"
        const val ACTION_RELOAD_CONFIG = "com.petitplanet.assistant.RELOAD_CONFIG"
    }
}
