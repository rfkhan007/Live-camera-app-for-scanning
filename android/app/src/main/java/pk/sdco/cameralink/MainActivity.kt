package pk.sdco.cameralink

import android.app.Application
import android.graphics.Color
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge

class CameraLinkApp : Application() {
    val server: LinkServer by lazy { LinkServer(this) }
}

class MainActivity : ComponentActivity() {

    private lateinit var controller: CameraController
    private val app get() = application as CameraLinkApp

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
        )
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        controller = CameraController(this)
        app.server.start()
        app.server.bridge = controller

        setContent {
            CameraLinkTheme {
                AppRoot(controller = controller, server = app.server)
            }
        }
    }

    override fun onDestroy() {
        if (app.server.bridge === controller) app.server.bridge = null
        controller.release()
        if (isFinishing) app.server.stop()
        super.onDestroy()
    }
}
