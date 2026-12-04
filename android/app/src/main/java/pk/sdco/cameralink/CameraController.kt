package pk.sdco.cameralink

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Size
import android.view.OrientationEventListener
import android.view.Surface
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageCapture
import androidx.camera.core.ImageCaptureException
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.ContextCompat
import androidx.exifinterface.media.ExifInterface
import androidx.lifecycle.LifecycleOwner
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

class CameraController(private val context: Context) : CameraBridge {

    // ---- state observed by the UI (changed on the main thread only)
    var flashMode by mutableIntStateOf(ImageCapture.FLASH_MODE_OFF)
        private set
    var lensFacing by mutableIntStateOf(CameraSelector.LENS_FACING_BACK)
        private set
    var lastThumb by mutableStateOf<Bitmap?>(null)
        private set
    var shutterTick by mutableIntStateOf(0)
        private set
    var cameraError by mutableStateOf<String?>(null)
        private set

    private val main = Handler(Looper.getMainLooper())
    private val ioExecutor = Executors.newSingleThreadExecutor()
    private val analysisExecutor = Executors.newSingleThreadExecutor()

    private var provider: ProcessCameraProvider? = null
    private var owner: LifecycleOwner? = null
    private var previewView: PreviewView? = null
    private var imageCapture: ImageCapture? = null
    private var analysis: ImageAnalysis? = null
    private var rotation = Surface.ROTATION_0
    private var lastFrameAt = 0L

    private val orientationListener = object : OrientationEventListener(context) {
        override fun onOrientationChanged(orientation: Int) {
            if (orientation == ORIENTATION_UNKNOWN) return
            val r = when (orientation) {
                in 45 until 135 -> Surface.ROTATION_270
                in 135 until 225 -> Surface.ROTATION_180
                in 225 until 315 -> Surface.ROTATION_90
                else -> Surface.ROTATION_0
            }
            if (r != rotation) {
                rotation = r
                imageCapture?.targetRotation = r
                analysis?.targetRotation = r
            }
        }
    }

    fun bind(owner: LifecycleOwner, view: PreviewView) {
        this.owner = owner
        this.previewView = view
        if (orientationListener.canDetectOrientation()) orientationListener.enable()
        val future = ProcessCameraProvider.getInstance(context)
        future.addListener({
            provider = future.get()
            rebind()
        }, ContextCompat.getMainExecutor(context))
    }

    fun release() {
        orientationListener.disable()
        provider?.unbindAll()
        owner = null
        previewView = null
        imageCapture = null
        analysis = null
    }

    private fun rebind() {
        val p = provider ?: return
        val o = owner ?: return
        val view = previewView ?: return

        var selector = CameraSelector.Builder().requireLensFacing(lensFacing).build()
        if (!runCatching { p.hasCamera(selector) }.getOrDefault(false)) {
            lensFacing = if (lensFacing == CameraSelector.LENS_FACING_BACK)
                CameraSelector.LENS_FACING_FRONT else CameraSelector.LENS_FACING_BACK
            selector = CameraSelector.Builder().requireLensFacing(lensFacing).build()
        }

        val preview = Preview.Builder().build().also { it.setSurfaceProvider(view.surfaceProvider) }
        val capture = ImageCapture.Builder()
            .setCaptureMode(ImageCapture.CAPTURE_MODE_MINIMIZE_LATENCY)
            .setFlashMode(flashMode)
            .setTargetRotation(rotation)
            .build()
        val frames = ImageAnalysis.Builder()
            .setResolutionSelector(
                ResolutionSelector.Builder()
                    .setResolutionStrategy(
                        ResolutionStrategy(
                            Size(1280, 720),
                            ResolutionStrategy.FALLBACK_RULE_CLOSEST_LOWER_THEN_HIGHER
                        )
                    ).build()
            )
            .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
            .setOutputImageFormat(ImageAnalysis.OUTPUT_IMAGE_FORMAT_RGBA_8888)
            .setTargetRotation(rotation)
            .build()
        frames.setAnalyzer(analysisExecutor) { image -> analyze(image) }

        try {
            p.unbindAll()
            p.bindToLifecycle(o, selector, preview, capture, frames)
            imageCapture = capture
            analysis = frames
            cameraError = null
        } catch (e: Exception) {
            // Some older phones cannot run three camera streams at once:
            // keep preview + capture so photos still work.
            try {
                p.unbindAll()
                p.bindToLifecycle(o, selector, preview, capture)
                imageCapture = capture
                analysis = null
                cameraError = "Live view to the computer is not supported on this phone"
            } catch (e2: Exception) {
                imageCapture = null
                cameraError = "Camera could not start"
            }
        }
    }

    /** Turns preview frames into small JPEGs for the computer's live view (~15 fps). */
    private fun analyze(image: ImageProxy) {
        try {
            val now = SystemClock.elapsedRealtime()
            if (FrameHub.viewers.get() <= 0 || now - lastFrameAt < 66) return
            lastFrameAt = now
            val src = image.toBitmap()
            val rot = image.imageInfo.rotationDegrees
            val longEdge = maxOf(src.width, src.height)
            val scale = if (longEdge > 960) 960f / longEdge else 1f
            val m = Matrix().apply {
                postScale(scale, scale)
                postRotate(rot.toFloat())
            }
            val out = Bitmap.createBitmap(src, 0, 0, src.width, src.height, m, true)
            val bytes = ByteArrayOutputStream(96 * 1024)
            out.compress(Bitmap.CompressFormat.JPEG, 72, bytes)
            if (out !== src) out.recycle()
            src.recycle()
            FrameHub.publish(bytes.toByteArray())
        } catch (e: Exception) {
            // skip this frame
        } finally {
            image.close()
        }
    }

    /** Takes a full-resolution photo; [done] runs on a background thread. */
    fun takePhoto(done: (ByteArray?) -> Unit) {
        val ic = imageCapture
        if (ic == null) {
            done(null)
            return
        }
        val file = try {
            File.createTempFile("capture", ".jpg", context.cacheDir)
        } catch (e: IOException) {
            done(null)
            return
        }
        main.post { shutterTick++ }
        ic.takePicture(
            ImageCapture.OutputFileOptions.Builder(file).build(),
            ioExecutor,
            object : ImageCapture.OnImageSavedCallback {
                override fun onImageSaved(output: ImageCapture.OutputFileResults) {
                    val bytes = try {
                        file.readBytes()
                    } catch (e: IOException) {
                        null
                    } finally {
                        file.delete()
                    }
                    if (bytes != null) {
                        val thumb = makeThumb(bytes)
                        main.post { if (thumb != null) lastThumb = thumb }
                    }
                    done(bytes)
                }

                override fun onError(exception: ImageCaptureException) {
                    file.delete()
                    done(null)
                }
            }
        )
    }

    private fun makeThumb(jpg: ByteArray): Bitmap? = try {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(jpg, 0, jpg.size, bounds)
        var sample = 1
        while (maxOf(bounds.outWidth, bounds.outHeight) / (sample * 2) >= 200) sample *= 2
        val bmp = BitmapFactory.decodeByteArray(jpg, 0, jpg.size, BitmapFactory.Options().apply { inSampleSize = sample })
        val degrees = ExifInterface(ByteArrayInputStream(jpg)).rotationDegrees
        if (bmp != null && degrees != 0) {
            Bitmap.createBitmap(bmp, 0, 0, bmp.width, bmp.height, Matrix().apply { postRotate(degrees.toFloat()) }, true)
        } else bmp
    } catch (e: Exception) {
        null
    }

    // ---- CameraBridge (called from server threads)
    override fun captureBlocking(timeoutMs: Long): ByteArray? {
        val latch = CountDownLatch(1)
        var result: ByteArray? = null
        main.post {
            takePhoto { bytes ->
                result = bytes
                latch.countDown()
            }
        }
        latch.await(timeoutMs, TimeUnit.MILLISECONDS)
        return result
    }

    override fun setFlash(mode: String) {
        val m = when (mode.lowercase()) {
            "on" -> ImageCapture.FLASH_MODE_ON
            "auto" -> ImageCapture.FLASH_MODE_AUTO
            else -> ImageCapture.FLASH_MODE_OFF
        }
        main.post { applyFlash(m) }
    }

    override fun toggleLens() {
        main.post { flipLens() }
    }

    // ---- UI actions (main thread)
    fun cycleFlash() {
        applyFlash(
            when (flashMode) {
                ImageCapture.FLASH_MODE_OFF -> ImageCapture.FLASH_MODE_AUTO
                ImageCapture.FLASH_MODE_AUTO -> ImageCapture.FLASH_MODE_ON
                else -> ImageCapture.FLASH_MODE_OFF
            }
        )
    }

    private fun applyFlash(mode: Int) {
        flashMode = mode
        imageCapture?.flashMode = mode
    }

    fun flipLens() {
        lensFacing = if (lensFacing == CameraSelector.LENS_FACING_BACK)
            CameraSelector.LENS_FACING_FRONT else CameraSelector.LENS_FACING_BACK
        rebind()
    }
}
