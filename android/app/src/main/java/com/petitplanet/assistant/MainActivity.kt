package com.petitplanet.assistant

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import com.petitplanet.assistant.core.AutomationConfig
import com.petitplanet.assistant.core.AutomationMode
import com.petitplanet.assistant.core.CalibrationPointId
import com.petitplanet.assistant.core.CompanionWorkbenches
import com.petitplanet.assistant.core.ConfigRepository
import com.petitplanet.assistant.service.AssistantAccessibilityService
import com.petitplanet.assistant.service.OverlayAutomationService
import com.petitplanet.assistant.service.RuntimeBus
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

private val AppDarkColors = darkColorScheme(
    primary = Color(0xFF389BFF),
    secondary = Color(0xFF38C976),
    background = Color(0xFF16181C),
    surface = Color(0xFF1E2127),
    surfaceVariant = Color(0xFF252932),
    onPrimary = Color.White,
    onBackground = Color(0xFFECEFF4),
    onSurface = Color(0xFFECEFF4),
    onSurfaceVariant = Color(0xFF9AA3B2),
    error = Color(0xFFF25C66),
)

class MainActivity : ComponentActivity() {

    private lateinit var configRepo: ConfigRepository

    private val mediaProjectionLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult(),
    ) { result ->
        if (result.resultCode == Activity.RESULT_OK && result.data != null) {
            val svcIntent = Intent(this, OverlayAutomationService::class.java).apply {
                putExtra(OverlayAutomationService.EXTRA_RESULT_CODE, result.resultCode)
                putExtra(OverlayAutomationService.EXTRA_RESULT_DATA, result.data)
            }
            ContextCompat.startForegroundService(this, svcIntent)
            Toast.makeText(this, "✅ Đã bật nút nổi! Hãy mở game Petit Planet để dùng ngay.", Toast.LENGTH_LONG).show()
        } else {
            Toast.makeText(this, "Bạn đã hủy cấp quyền Ghi màn hình.", Toast.LENGTH_SHORT).show()
        }
    }

    private val notifPermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { _ -> }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        configRepo = ConfigRepository(this)
        RuntimeBus.publishConfig(configRepo.load())

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }

        setContent {
            MaterialTheme(colorScheme = AppDarkColors) {
                PetitPlanetAndroidApp(
                    onRequestStartOverlay = { requestStartOverlay() },
                    onStopOverlay = { stopOverlayService() },
                    onOpenCalibrator = { openCalibratorOnGame() },
                    onOpenOverlayPerm = { openOverlayPermissionSettings() },
                    onOpenAccessibilityPerm = { openAccessibilitySettings() },
                    onSaveConfig = { cfg ->
                        configRepo.save(cfg)
                        RuntimeBus.publishConfig(cfg)
                        if (RuntimeBus.overlayActive.value) {
                            startService(
                                Intent(this, OverlayAutomationService::class.java)
                                    .setAction(OverlayAutomationService.ACTION_RELOAD_CONFIG),
                            )
                        }
                    },
                    onResetPoints = {
                        val reset = configRepo.resetPoints()
                        RuntimeBus.publishConfig(reset)
                        Toast.makeText(this, "↺ Đã khôi phục tọa độ mặc định!", Toast.LENGTH_SHORT).show()
                    },
                    hasOverlayPerm = { Settings.canDrawOverlays(this) },
                    onOpenUrl = { url ->
                        try {
                            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
                        } catch (_: Throwable) {}
                    },
                )
            }
        }
    }

    override fun onResume() {
        super.onResume()
        RuntimeBus.setAccessibilityConnected(AssistantAccessibilityService.isConnected())
    }

    private fun requestStartOverlay() {
        if (!Settings.canDrawOverlays(this)) {
            Toast.makeText(this, "Hãy bật quyền 'Hiển thị trên ứng dụng khác' trước!", Toast.LENGTH_LONG).show()
            openOverlayPermissionSettings()
            return
        }
        val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        mediaProjectionLauncher.launch(mpm.createScreenCaptureIntent())
    }

    private fun stopOverlayService() {
        startService(
            Intent(this, OverlayAutomationService::class.java)
                .setAction(OverlayAutomationService.ACTION_STOP_SERVICE),
        )
    }

    private fun openCalibratorOnGame() {
        if (!RuntimeBus.overlayActive.value) {
            Toast.makeText(this, "Hãy bấm 'Bật Nút Nổi' trước rồi mở công cụ chấm tọa độ!", Toast.LENGTH_LONG).show()
            return
        }
        startService(
            Intent(this, OverlayAutomationService::class.java)
                .setAction(OverlayAutomationService.ACTION_OPEN_CALIBRATOR),
        )
    }

    private fun openOverlayPermissionSettings() {
        val intent = Intent(
            Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
            Uri.parse("package:$packageName"),
        )
        startActivity(intent)
    }

    private fun openAccessibilitySettings() {
        startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
    }
}

private enum class BottomTab(val emoji: String, val label: String) {
    AUTO("🤖", "Tự động"),
    POINTS("🎯", "Tọa độ"),
    TOOLS("🌸", "Tiện ích"),
    UPDATE("🔄", "Cập nhật"),
}

@Composable
private fun PetitPlanetAndroidApp(
    onRequestStartOverlay: () -> Unit,
    onStopOverlay: () -> Unit,
    onOpenCalibrator: () -> Unit,
    onOpenOverlayPerm: () -> Unit,
    onOpenAccessibilityPerm: () -> Unit,
    onSaveConfig: (AutomationConfig) -> Unit,
    onResetPoints: () -> Unit,
    hasOverlayPerm: () -> Boolean,
    onOpenUrl: (String) -> Unit,
) {
    var tab by remember { mutableStateOf(BottomTab.AUTO) }
    val cfg by RuntimeBus.configFlow.collectAsState()
    val snap by RuntimeBus.snapshot.collectAsState()
    val overlayActive by RuntimeBus.overlayActive.collectAsState()
    val a11yOk by RuntimeBus.accessibilityConnected.collectAsState()

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        bottomBar = {
            NavigationBar(containerColor = MaterialTheme.colorScheme.surface) {
                BottomTab.entries.forEach { item ->
                    NavigationBarItem(
                        selected = tab == item,
                        onClick = { tab = item },
                        icon = { Text(item.emoji, fontSize = 18.sp) },
                        label = { Text(item.label, fontSize = 11.sp) },
                    )
                }
            }
        },
    ) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
                .padding(horizontal = 14.dp, vertical = 10.dp),
        ) {
            // Compact Header
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column {
                    Text("🪐 Petit Planet Assistant", fontSize = 18.sp, fontWeight = FontWeight.Bold)
                    Text(
                        "Android v${BuildConfig.VERSION_NAME} · ${if (snap.running) "🟢 Đang chạy" else "⚪ Sẵn sàng"}",
                        fontSize = 12.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                if (overlayActive) {
                    OutlinedButton(onClick = onStopOverlay) {
                        Text("⏹ Tắt nổi", color = MaterialTheme.colorScheme.error, fontSize = 12.sp)
                    }
                }
            }

            Spacer(Modifier.height(10.dp))

            when (tab) {
                BottomTab.AUTO -> AutoTabContent(
                    cfg = cfg,
                    snap = snap,
                    overlayActive = overlayActive,
                    overlayPermOk = hasOverlayPerm(),
                    a11yOk = a11yOk,
                    onRequestStartOverlay = onRequestStartOverlay,
                    onStopOverlay = onStopOverlay,
                    onOpenOverlayPerm = onOpenOverlayPerm,
                    onOpenAccessibilityPerm = onOpenAccessibilityPerm,
                    onSaveConfig = onSaveConfig,
                )
                BottomTab.POINTS -> PointsTabContent(
                    cfg = cfg,
                    onOpenCalibrator = onOpenCalibrator,
                    onResetPoints = onResetPoints,
                )
                BottomTab.TOOLS -> ToolsTabContent()
                BottomTab.UPDATE -> UpdateTabContent(onOpenUrl = onOpenUrl)
            }
        }
    }
}

@Composable
private fun AutoTabContent(
    cfg: AutomationConfig,
    snap: com.petitplanet.assistant.core.RuntimeSnapshot,
    overlayActive: Boolean,
    overlayPermOk: Boolean,
    a11yOk: Boolean,
    onRequestStartOverlay: () -> Unit,
    onStopOverlay: () -> Unit,
    onOpenOverlayPerm: () -> Unit,
    onOpenAccessibilityPerm: () -> Unit,
    onSaveConfig: (AutomationConfig) -> Unit,
) {
    LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        // 1. Permission Setup Card
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("1. Cấp quyền chạy không cần Root", fontWeight = FontWeight.Bold, fontSize = 14.sp)
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            if (overlayPermOk) "✅ Hiện nút nổi trên game" else "⚠️ Cần quyền Hiện trên app khác",
                            fontSize = 13.sp,
                        )
                        if (!overlayPermOk) {
                            OutlinedButton(onClick = onOpenOverlayPerm) { Text("Bật ngay", fontSize = 12.sp) }
                        }
                    }
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            if (a11yOk) "✅ Dịch vụ Trợ năng (tự chạm)" else "⚠️ Cần bật Trợ năng (Accessibility)",
                            fontSize = 13.sp,
                        )
                        if (!a11yOk) {
                            OutlinedButton(onClick = onOpenAccessibilityPerm) { Text("Mở cài đặt", fontSize = 12.sp) }
                        }
                    }
                    Button(
                        onClick = if (overlayActive) onStopOverlay else onRequestStartOverlay,
                        modifier = Modifier.fillMaxWidth(),
                        colors = ButtonDefaults.buttonColors(
                            containerColor = if (overlayActive) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary,
                        ),
                    ) {
                        Text(
                            if (overlayActive) "⏹ Tắt Nút Nổi & Dừng Quét Màn Hình" else "🚀 Bật Nút Nổi & Cấp quyền Quét Màn Hình",
                            fontWeight = FontWeight.Bold,
                        )
                    }
                }
            }
        }

        // 2. Mode Picker
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("2. Chọn chế độ tự động", fontWeight = FontWeight.Bold, fontSize = 14.sp)
                    AutomationMode.entries.forEach { mode ->
                        val selected = cfg.mode == mode
                        Card(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clickable { onSaveConfig(cfg.copy(mode = mode)) },
                            colors = CardDefaults.cardColors(
                                containerColor = if (selected) Color(0xFF1D334D) else MaterialTheme.colorScheme.surfaceVariant,
                            ),
                            border = if (selected) BorderStroke(1.5.dp, MaterialTheme.colorScheme.primary) else null,
                        ) {
                            Column(Modifier.padding(10.dp)) {
                                Text("${mode.emoji} ${mode.title}", fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                                Text(mode.subtitle, fontSize = 11.5.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                    }
                }
            }
        }

        // 3. Mode-Specific Settings
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text("3. Tùy chỉnh nhanh (${cfg.mode.title})", fontWeight = FontWeight.Bold, fontSize = 14.sp)
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text("Thu nhỏ nút nổi khi đang chạy", fontSize = 13.sp)
                            Text("Không che màn hình game; chạm chấm xanh để dừng", fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        Switch(
                            checked = cfg.minimizeBubbleWhileRunning,
                            onCheckedChange = { onSaveConfig(cfg.copy(minimizeBubbleWhileRunning = it)) },
                        )
                    }
                    when (cfg.mode) {
                        AutomationMode.FISHING -> {
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                                Column(Modifier.weight(1f)) {
                                    Text("Tự động quăng cần tại chỗ", fontSize = 13.sp)
                                    Text("Tắt = Câu chủ động (bạn tự quăng, app tự giật & kéo)", fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                                Switch(
                                    checked = cfg.fishingAutoCast,
                                    onCheckedChange = { onSaveConfig(cfg.copy(fishingAutoCast = it)) },
                                )
                            }
                        }
                        AutomationMode.COOKING -> {
                            Text("Số vòng lặp nấu (0 = nấu đến khi hết NL): ${cfg.cookingTargetCount}", fontSize = 13.sp)
                            Slider(
                                value = cfg.cookingTargetCount.toFloat(),
                                onValueChange = { onSaveConfig(cfg.copy(cookingTargetCount = it.toInt())) },
                                valueRange = 0f..99f,
                            )
                        }
                        AutomationMode.EXPLORE_PICKUP -> {
                            Text("Thời gian nhấn giữ nút Nhặt: ${cfg.pickupHoldMs} ms", fontSize = 13.sp)
                            Slider(
                                value = cfg.pickupHoldMs.toFloat(),
                                onValueChange = { onSaveConfig(cfg.copy(pickupHoldMs = (it.toLong() / 100L) * 100L)) },
                                valueRange = 400f..2000f,
                            )
                        }
                        AutomationMode.WOOD_CHOP -> {
                            Text("Số nhát chặt mỗi cây: ${cfg.woodSwingsPerTree} nhát", fontSize = 13.sp)
                            Slider(
                                value = cfg.woodSwingsPerTree.toFloat(),
                                onValueChange = { onSaveConfig(cfg.copy(woodSwingsPerTree = it.toInt().coerceAtLeast(1))) },
                                valueRange = 1f..6f,
                                steps = 4,
                            )
                            Text("Thời gian giữ Nhặt hút gỗ: ${cfg.woodHoldPickupMs} ms", fontSize = 13.sp)
                            Slider(
                                value = cfg.woodHoldPickupMs.toFloat(),
                                onValueChange = { onSaveConfig(cfg.copy(woodHoldPickupMs = (it.toLong() / 100L) * 100L)) },
                                valueRange = 500f..2200f,
                            )
                        }
                        AutomationMode.RHYTHM_DANCE -> {
                            Text("Độ nhạy bắt nhịp: ${"%.2f".format(cfg.rhythmSensitivity)}", fontSize = 13.sp)
                            Slider(
                                value = cfg.rhythmSensitivity,
                                onValueChange = { onSaveConfig(cfg.copy(rhythmSensitivity = it)) },
                                valueRange = 0.12f..0.45f,
                            )
                        }
                    }
                }
            }
        }

        // 4. Live Status & Logs
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text("📜 Nhật ký chạy (${snap.cyclesCompleted} chu kỳ · ${snap.actionsPerformed} thao tác)", fontWeight = FontWeight.Bold, fontSize = 13.5.sp)
                    Text(snap.detail, fontSize = 12.sp, color = MaterialTheme.colorScheme.primary)
                    snap.logs.take(6).forEach { line ->
                        Text("• $line", fontSize = 11.5.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
        }
    }
}

@Composable
private fun PointsTabContent(
    cfg: AutomationConfig,
    onOpenCalibrator: () -> Unit,
    onResetPoints: () -> Unit,
) {
    LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("🎯 Căn chỉnh vị trí nút cảm ứng trên game", fontWeight = FontWeight.Bold, fontSize = 14.sp)
                    Text(
                        "Mỗi máy Android có tỷ lệ màn hình khác nhau. Hãy bật Nút Nổi → vào game Petit Planet → bấm biểu tượng 🎯 trên nút nổi để kéo các vòng tròn đặt đúng tâm từng nút cảm ứng rồi bấm Lưu.",
                        fontSize = 12.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(onClick = onOpenCalibrator, modifier = Modifier.weight(1f)) {
                            Text("🎯 Mở bộ chấm nút", fontSize = 12.5.sp)
                        }
                        OutlinedButton(onClick = onResetPoints) {
                            Text("↺ Mặc định", fontSize = 12.5.sp)
                        }
                    }
                }
            }
        }
        items(CalibrationPointId.entries) { pid ->
            val pt = cfg.pointOf(pid)
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Row(
                    Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 14.dp, vertical = 10.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column {
                        Text(pid.label, fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                        Text("Nhãn trên game: [${pid.shortLabel}]", fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Text(
                        "${(pt.x * 100).toInt()}% × ${(pt.y * 100).toInt()}%",
                        fontWeight = FontWeight.Bold,
                        color = MaterialTheme.colorScheme.primary,
                        fontSize = 13.sp,
                    )
                }
            }
        }
    }
}

@Composable
private fun ToolsTabContent() {
    var resetTxt by remember { mutableStateOf("--:--") }
    var marketTxt by remember { mutableStateOf("--:--") }
    LaunchedEffect(Unit) {
        while (true) {
            val (r, m) = CompanionWorkbenches.countdownStrings()
            resetTxt = r
            marketTxt = m
            delay(1000L)
        }
    }

    var targetN by remember { mutableIntStateOf(6) }
    var targetP by remember { mutableIntStateOf(6) }
    var targetK by remember { mutableIntStateOf(6) }
    val solutions = remember(targetN, targetP, targetK) {
        CompanionWorkbenches.solveCompostNpk(targetN, targetP, targetK, maxItems = 6, topK = 4)
    }

    LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Row(
                    Modifier
                        .fillMaxWidth()
                        .padding(14.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Column {
                        Text("⏳ Reset ngày 04:00", fontSize = 11.5.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        Text(resetTxt, fontWeight = FontWeight.Bold, fontSize = 15.sp, color = MaterialTheme.colorScheme.primary)
                    }
                    Column(horizontalAlignment = Alignment.End) {
                        Text("🛒 Làm mới Chợ", fontSize = 11.5.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        Text(marketTxt, fontWeight = FontWeight.Bold, fontSize = 15.sp, color = MaterialTheme.colorScheme.secondary)
                    }
                }
            }
        }

        // N-P-K Compost Calculator
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("🧪 Máy tính Phân bón N-P-K (0 tràn)", fontWeight = FontWeight.Bold, fontSize = 14.sp)
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                        NpkStepper("Đạm (N)", targetN) { targetN = it }
                        NpkStepper("Lân (P)", targetP) { targetP = it }
                        NpkStepper("Kali (K)", targetK) { targetK = it }
                    }
                    HorizontalDivider(color = Color(0xFF2C303A))
                    if (solutions.isEmpty()) {
                        Text("Không có tổ hợp đạt [$targetN-$targetP-$targetK] trong 6 món.", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    } else {
                        solutions.forEachIndexed { idx, sol ->
                            val itemsStr = sol.items.joinToString(" + ") { "${it.second}× ${it.first.name}" }
                            val tag = if (sol.overflow == 0) "✅ 0 tràn" else "Tràn +${sol.overflow}"
                            Column(
                                Modifier
                                    .fillMaxWidth()
                                    .background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(8.dp))
                                    .padding(8.dp),
                            ) {
                                Text("#${idx + 1} · N-P-K: ${sol.resultN}-${sol.resultP}-${sol.resultK} ($tag)", fontWeight = FontWeight.SemiBold, fontSize = 12.5.sp)
                                Text(itemsStr, fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                    }
                }
            }
        }

        // Flower Breeding Recipes
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("🌸 Công thức Lai tạo Hoa phổ biến", fontWeight = FontWeight.Bold, fontSize = 14.sp)
                    CompanionWorkbenches.flowerRecipes.forEach { rec ->
                        Column(
                            Modifier
                                .fillMaxWidth()
                                .background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(8.dp))
                                .padding(9.dp),
                        ) {
                            Text("${rec.parentA} + ${rec.parentB} → ${rec.offspring} (${rec.tier})", fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                            Text("Tỷ lệ: ${rec.chance} · ~${rec.dough} Dough · ${rec.tip}", fontSize = 11.5.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun NpkStepper(label: String, value: Int, onChange: (Int) -> Unit) {
    Column(horizontalAlignment = Alignment.CenterHorizontally) {
        Text(label, fontSize = 11.5.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Row(verticalAlignment = Alignment.CenterVertically) {
            OutlinedButton(onClick = { onChange((value - 1).coerceAtLeast(0)) }) { Text("-") }
            Spacer(Modifier.width(6.dp))
            Text("$value", fontWeight = FontWeight.Bold, fontSize = 14.sp)
            Spacer(Modifier.width(6.dp))
            OutlinedButton(onClick = { onChange((value + 1).coerceAtMost(20)) }) { Text("+") }
        }
    }
}

@Composable
private fun UpdateTabContent(onOpenUrl: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    var statusMsg by remember { mutableStateOf("Bấm 'Kiểm tra bản mới' để kiểm tra bản phát hành Android trên GitHub.") }
    var latestTag by remember { mutableStateOf("v${BuildConfig.VERSION_NAME}") }
    var apkDownloadUrl by remember { mutableStateOf("https://github.com/longlnn/petit-planet-assistant/releases") }
    var checking by remember { mutableStateOf(false) }

    Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("🔄 Cập nhật Petit Planet Assistant (Android)", fontWeight = FontWeight.Bold, fontSize = 15.sp)
            Text("Phiên bản hiện tại: v${BuildConfig.VERSION_NAME}", fontSize = 13.sp)
            Text("Phiên bản mới nhất: $latestTag", fontSize = 13.sp, color = MaterialTheme.colorScheme.primary)
            Text(statusMsg, fontSize = 12.5.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)

            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    enabled = !checking,
                    onClick = {
                        checking = true
                        statusMsg = "Đang kiểm tra GitHub Releases..."
                        scope.launch {
                            val res = withContext(Dispatchers.IO) {
                                try {
                                    val conn = (URL("https://api.github.com/repos/longlnn/petit-planet-assistant/releases/latest").openConnection() as HttpURLConnection).apply {
                                        connectTimeout = 8000
                                        readTimeout = 8000
                                        setRequestProperty("Accept", "application/vnd.github+json")
                                        setRequestProperty("User-Agent", "PetitPlanetAssistant-Android/2.0")
                                    }
                                    val body = conn.inputStream.bufferedReader().use { it.readText() }
                                    val json = JSONObject(body)
                                    val tag = json.optString("tag_name", "")
                                    val htmlUrl = json.optString("html_url", apkDownloadUrl)
                                    var apkUrl = htmlUrl
                                    val assets = json.optJSONArray("assets")
                                    if (assets != null) {
                                        for (i in 0 until assets.length()) {
                                            val a = assets.getJSONObject(i)
                                            if (a.optString("name").endsWith(".apk", ignoreCase = true)) {
                                                apkUrl = a.optString("browser_download_url", htmlUrl)
                                                break
                                            }
                                        }
                                    }
                                    Triple(tag, apkUrl, "Đã kiểm tra xong! Phiên bản mới nhất trên GitHub: $tag")
                                } catch (e: Throwable) {
                                    Triple("", apkDownloadUrl, "Lỗi kết nối GitHub: ${e.message}")
                                }
                            }
                            if (res.first.isNotBlank()) latestTag = res.first
                            apkDownloadUrl = res.second
                            statusMsg = res.third
                            checking = false
                        }
                    },
                ) {
                    Text(if (checking) "⏳ Đang kiểm tra..." else "🔄 Kiểm tra bản mới")
                }
                OutlinedButton(onClick = { onOpenUrl(apkDownloadUrl) }) {
                    Text("⬇️ Tải APK")
                }
            }
        }
    }
}
