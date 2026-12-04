package pk.sdco.cameralink

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.Settings
import android.view.HapticFeedbackConstants
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.ImageCapture
import androidx.camera.view.PreviewView
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Cameraswitch
import androidx.compose.material.icons.filled.FlashAuto
import androidx.compose.material.icons.filled.FlashOff
import androidx.compose.material.icons.filled.FlashOn
import androidx.compose.material.icons.filled.PhotoCamera
import androidx.compose.material.icons.outlined.Info
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.delay

// iOS system colours (dark appearance)
private val IosBlue = Color(0xFF0A84FF)
private val IosGreen = Color(0xFF30D158)
private val IosOrange = Color(0xFFFF9F0A)
private val IosYellow = Color(0xFFFFD60A)
private val IosGray = Color(0xFF8E8E93)
private val IosCard = Color(0xFF1C1C1E)
private val IosCell = Color(0xFF2C2C2E)
private val IosSeparator = Color(0xFF38383A)
private val Glass = Color(0x40FFFFFF)

@Composable
fun CameraLinkTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = darkColorScheme(primary = IosBlue, background = Color.Black, surface = IosCard),
        content = content,
    )
}

@Composable
fun AppRoot(controller: CameraController, server: LinkServer) {
    val context = LocalContext.current
    var granted by remember {
        mutableStateOf(
            ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) ==
                PackageManager.PERMISSION_GRANTED
        )
    }
    var asked by remember { mutableStateOf(false) }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        granted = it
        asked = true
    }
    LaunchedEffect(Unit) {
        if (!granted) launcher.launch(Manifest.permission.CAMERA)
    }

    Box(Modifier.fillMaxSize().background(Color.Black)) {
        if (granted) {
            CameraScreen(controller, server)
        } else {
            PermissionScreen(
                onAllow = {
                    if (asked) {
                        context.startActivity(
                            Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
                                .setData(Uri.fromParts("package", context.packageName, null))
                        )
                    } else {
                        launcher.launch(Manifest.permission.CAMERA)
                    }
                },
                openSettings = asked,
            )
        }
    }
}

@Composable
private fun CameraScreen(controller: CameraController, server: LinkServer) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val view = LocalView.current

    var connected by remember { mutableStateOf(false) }
    var clientName by remember { mutableStateOf<String?>(null) }
    var ip by remember { mutableStateOf(NetUtil.localIp()) }
    var port by remember { mutableIntStateOf(server.port) }
    var pending by remember { mutableIntStateOf(0) }
    var sent by remember { mutableIntStateOf(0) }
    var code by remember { mutableStateOf(PairCode.get(context)) }
    var showPair by remember { mutableStateOf(true) }
    var banner by remember { mutableStateOf<String?>(null) }
    var bannerTick by remember { mutableIntStateOf(0) }

    LaunchedEffect(Unit) {
        while (true) {
            connected = LinkState.isConnected()
            clientName = LinkState.clientName
            ip = NetUtil.localIp()
            port = server.port
            pending = PendingQueue.size
            sent = LinkState.sentCount.get()
            delay(1000)
        }
    }
    LaunchedEffect(connected) { showPair = !connected }
    LaunchedEffect(bannerTick) {
        if (banner != null) {
            delay(2600)
            banner = null
        }
    }

    fun showBanner(text: String) {
        banner = text
        bannerTick++
    }

    // shutter "blink" like the iOS camera
    val blink = remember { Animatable(0f) }
    LaunchedEffect(controller.shutterTick) {
        if (controller.shutterTick > 0) {
            blink.snapTo(0.9f)
            blink.animateTo(0f, tween(260))
        }
    }

    Column(Modifier.fillMaxSize()) {
        // ---------------------------------------------------------- top bar
        Row(
            Modifier
                .fillMaxWidth()
                .statusBarsPadding()
                .padding(horizontal = 16.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val flashIcon = when (controller.flashMode) {
                ImageCapture.FLASH_MODE_ON -> Icons.Filled.FlashOn
                ImageCapture.FLASH_MODE_AUTO -> Icons.Filled.FlashAuto
                else -> Icons.Filled.FlashOff
            }
            GlassButton(
                icon = flashIcon,
                description = "Flash",
                tint = if (controller.flashMode == ImageCapture.FLASH_MODE_ON) IosYellow else Color.White,
            ) { controller.cycleFlash() }
            Spacer(Modifier.weight(1f))
            StatusPill(connected, clientName) { showPair = !showPair }
            Spacer(Modifier.weight(1f))
            GlassButton(icon = Icons.Outlined.Info, description = "Pairing") { showPair = !showPair }
        }

        // -------------------------------------------------------- viewfinder
        Box(
            Modifier
                .weight(1f)
                .fillMaxWidth()
                .clip(RoundedCornerShape(4.dp))
                .background(Color.Black)
        ) {
            AndroidView(
                factory = { ctx ->
                    PreviewView(ctx).apply {
                        scaleType = PreviewView.ScaleType.FILL_CENTER
                        implementationMode = PreviewView.ImplementationMode.COMPATIBLE
                    }.also { controller.bind(lifecycleOwner, it) }
                },
                modifier = Modifier.fillMaxSize(),
            )
            Box(Modifier.fillMaxSize().alpha(blink.value).background(Color.Black))

            controller.cameraError?.let {
                Text(
                    it,
                    color = Color.White,
                    fontSize = 13.sp,
                    modifier = Modifier
                        .align(Alignment.BottomCenter)
                        .padding(12.dp)
                        .clip(RoundedCornerShape(10.dp))
                        .background(Color(0xCC000000))
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                )
            }

            androidx.compose.animation.AnimatedVisibility(
                visible = showPair,
                enter = fadeIn() + slideInVertically { -it / 4 },
                exit = fadeOut() + slideOutVertically { -it / 4 },
                modifier = Modifier.align(Alignment.TopCenter),
            ) {
                PairCard(
                    ip = ip,
                    port = port,
                    code = code,
                    connected = connected,
                    clientName = clientName,
                    sent = sent,
                    onNewCode = { code = PairCode.regenerate(context) },
                    onDone = { showPair = false },
                )
            }

            androidx.compose.animation.AnimatedVisibility(
                visible = banner != null,
                enter = fadeIn(),
                exit = fadeOut(),
                modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 16.dp),
            ) {
                Text(
                    banner ?: "",
                    color = Color.White,
                    fontSize = 14.sp,
                    fontWeight = FontWeight.SemiBold,
                    textAlign = TextAlign.Center,
                    modifier = Modifier
                        .padding(horizontal = 24.dp)
                        .clip(RoundedCornerShape(50))
                        .background(Color(0xE62C2C2E))
                        .padding(horizontal = 18.dp, vertical = 9.dp),
                )
            }
        }

        // ------------------------------------------------------- bottom tray
        Column(
            Modifier
                .fillMaxWidth()
                .background(Color.Black)
                .navigationBarsPadding()
                .padding(top = 12.dp, bottom = 6.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Text(
                "PHOTO",
                color = IosYellow,
                fontSize = 13.sp,
                fontWeight = FontWeight.SemiBold,
                letterSpacing = 1.2.sp,
            )
            Row(
                Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 32.dp, vertical = 14.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(Modifier.weight(1f)) {
                    Thumbnail(controller, pending)
                }
                ShutterButton {
                    view.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY)
                    controller.takePhoto { bytes ->
                        if (bytes != null) {
                            PendingQueue.add(bytes)
                        }
                        view.post {
                            showBanner(
                                when {
                                    bytes == null -> "Could not take photo"
                                    LinkState.isConnected() -> "Sent to ${LinkState.clientName ?: "computer"}"
                                    else -> "Saved — sends when your computer connects"
                                }
                            )
                        }
                    }
                }
                Box(Modifier.weight(1f), contentAlignment = Alignment.CenterEnd) {
                    var turns by remember { mutableIntStateOf(0) }
                    val angle by animateFloatAsState(turns * 180f, tween(350), label = "flip")
                    GlassButton(
                        icon = Icons.Filled.Cameraswitch,
                        description = "Flip camera",
                        size = 50.dp,
                        modifier = Modifier.rotate(angle),
                    ) {
                        turns++
                        controller.flipLens()
                    }
                }
            }
            Text(
                COPYRIGHT,
                color = IosGray,
                fontSize = 11.sp,
                modifier = Modifier.padding(top = 2.dp, bottom = 4.dp),
            )
        }
    }
}

@Composable
private fun StatusPill(connected: Boolean, clientName: String?, onClick: () -> Unit) {
    val dot = if (connected) IosGreen else IosOrange
    val text = if (connected) (clientName ?: "Computer") else "Waiting for computer"
    Row(
        Modifier
            .clip(RoundedCornerShape(50))
            .background(Glass)
            .clickable(onClick = onClick)
            .padding(horizontal = 14.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(8.dp).clip(CircleShape).background(dot))
        Spacer(Modifier.width(8.dp))
        Text(text, color = Color.White, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, maxLines = 1)
    }
}

@Composable
private fun GlassButton(
    icon: ImageVector,
    description: String,
    size: Dp = 40.dp,
    tint: Color = Color.White,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
) {
    Box(
        modifier
            .size(size)
            .clip(CircleShape)
            .background(Glass)
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Icon(icon, contentDescription = description, tint = tint, modifier = Modifier.size(size * 0.5f))
    }
}

@Composable
private fun ShutterButton(onClick: () -> Unit) {
    val interaction = remember { MutableInteractionSource() }
    val pressed by interaction.collectIsPressedAsState()
    val scale by animateFloatAsState(if (pressed) 0.86f else 1f, tween(120), label = "shutter")
    Box(
        Modifier
            .size(80.dp)
            .border(4.dp, Color.White, CircleShape)
            .padding(8.dp),
        contentAlignment = Alignment.Center,
    ) {
        Box(
            Modifier
                .fillMaxSize()
                .scale(scale)
                .clip(CircleShape)
                .background(Color.White)
                .clickable(interactionSource = interaction, indication = null, onClick = onClick)
        )
    }
}

@Composable
private fun Thumbnail(controller: CameraController, pending: Int) {
    Box {
        Box(
            Modifier
                .size(50.dp)
                .clip(RoundedCornerShape(10.dp))
                .background(IosCell)
                .border(1.dp, Color(0x55FFFFFF), RoundedCornerShape(10.dp)),
        ) {
            controller.lastThumb?.let {
                Image(
                    bitmap = it.asImageBitmap(),
                    contentDescription = "Last photo",
                    contentScale = ContentScale.Crop,
                    modifier = Modifier.fillMaxSize(),
                )
            }
        }
        if (pending > 0) {
            Text(
                pending.toString(),
                color = Color.White,
                fontSize = 11.sp,
                fontWeight = FontWeight.Bold,
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .offset(x = 7.dp, y = (-7).dp)
                    .clip(CircleShape)
                    .background(Color(0xFFFF3B30))
                    .padding(horizontal = 6.dp, vertical = 1.dp),
            )
        }
    }
}

@Composable
private fun PairCard(
    ip: String?,
    port: Int,
    code: String,
    connected: Boolean,
    clientName: String?,
    sent: Int,
    onNewCode: () -> Unit,
    onDone: () -> Unit,
) {
    Column(
        Modifier
            .padding(horizontal = 14.dp, vertical = 10.dp)
            .fillMaxWidth()
            .clip(RoundedCornerShape(24.dp))
            .background(Color(0xF21C1C1E))
            .padding(18.dp)
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                "Pair with Computer",
                color = Color.White,
                fontSize = 20.sp,
                fontWeight = FontWeight.Bold,
                modifier = Modifier.weight(1f),
            )
            Text(
                "Done",
                color = IosBlue,
                fontSize = 17.sp,
                fontWeight = FontWeight.SemiBold,
                modifier = Modifier.clickable(onClick = onDone).padding(4.dp),
            )
        }
        Spacer(Modifier.height(6.dp))
        Text(
            "Open SDCO Camera Link on your computer, click Find Phones (or type the IP address) and enter this code. Both must be on the same Wi-Fi.",
            color = IosGray,
            fontSize = 14.sp,
            lineHeight = 19.sp,
        )
        Spacer(Modifier.height(14.dp))
        Column(
            Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(12.dp))
                .background(IosCell)
        ) {
            val address = when {
                ip == null -> "Not on Wi-Fi"
                port == DEFAULT_PORT -> ip
                else -> "$ip:$port"
            }
            InfoRow("IP Address", address, mono = ip != null)
            Separator()
            InfoRow("Pairing Code", PairCode.pretty(code), mono = true, big = true)
            Separator()
            InfoRow(
                "Status",
                if (connected) "Connected · ${clientName ?: "Computer"}" else "Waiting…",
                valueColor = if (connected) IosGreen else IosGray,
            )
            Separator()
            InfoRow("Photos Sent", sent.toString())
        }
        Spacer(Modifier.height(10.dp))
        Text(
            "Generate New Code",
            color = IosBlue,
            fontSize = 16.sp,
            modifier = Modifier
                .align(Alignment.CenterHorizontally)
                .clickable(onClick = onNewCode)
                .padding(8.dp),
        )
    }
}

@Composable
private fun InfoRow(
    label: String,
    value: String,
    mono: Boolean = false,
    big: Boolean = false,
    valueColor: Color = Color.White,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp, vertical = if (big) 10.dp else 12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Text(label, color = Color.White, fontSize = 16.sp)
        Text(
            value,
            color = valueColor,
            fontSize = if (big) 24.sp else 16.sp,
            fontWeight = if (big) FontWeight.Bold else FontWeight.Normal,
            fontFamily = if (mono) FontFamily.Monospace else FontFamily.Default,
            letterSpacing = if (big) 2.sp else 0.sp,
        )
    }
}

@Composable
private fun Separator() {
    Box(
        Modifier
            .padding(start = 16.dp)
            .fillMaxWidth()
            .height(0.5.dp)
            .background(IosSeparator)
    )
}

@Composable
private fun PermissionScreen(onAllow: () -> Unit, openSettings: Boolean) {
    Column(
        Modifier
            .fillMaxSize()
            .statusBarsPadding()
            .navigationBarsPadding()
            .padding(32.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        Spacer(Modifier.weight(1f))
        Box(
            Modifier.size(84.dp).clip(RoundedCornerShape(20.dp)).background(IosBlue),
            contentAlignment = Alignment.Center,
        ) {
            Icon(Icons.Filled.PhotoCamera, null, tint = Color.White, modifier = Modifier.size(46.dp))
        }
        Spacer(Modifier.height(22.dp))
        Text("Camera Access", color = Color.White, fontSize = 26.sp, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(8.dp))
        Text(
            "Camera Link needs your camera to show a live view on your computer and take photos for it.",
            color = IosGray,
            fontSize = 16.sp,
            textAlign = TextAlign.Center,
            lineHeight = 22.sp,
        )
        Spacer(Modifier.height(28.dp))
        Text(
            if (openSettings) "Open Settings" else "Allow Camera",
            color = Color.White,
            fontSize = 17.sp,
            fontWeight = FontWeight.SemiBold,
            textAlign = TextAlign.Center,
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(14.dp))
                .background(IosBlue)
                .clickable(onClick = onAllow)
                .padding(vertical = 15.dp),
        )
        Spacer(Modifier.weight(1f))
        Text(COPYRIGHT, color = IosGray, fontSize = 11.sp)
    }
}
