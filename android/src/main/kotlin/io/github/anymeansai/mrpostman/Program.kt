package io.github.anymeansai.mrpostman

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ContentValues
import android.content.Intent
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.MediaStore
import android.util.Log
import android.webkit.CookieManager
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import java.util.TimeZone
import kotlin.concurrent.thread
import kotlin.system.exitProcess

/**
 * Keeps the program running: the same Python as on the Mac, with its page on http://127.0.0.1. As a service in the foreground,
 * so that Android leaves it alone while it makes or sends something and nobody looks, and while Google asks for the login in
 * the browser. postman/androidapp.py calls the functions at the bottom, on threads of its own.
 */
class Program : Service() {
    companion object {
        var address: String? = null  // of the page, once it is there
        var trouble: String? = null
        var screen: Screen? = null  // the window, while there is one
        var tell = {}  // shows the notification, once that is allowed
    }

    private var working = false
    private val main = Handler(Looper.getMainLooper())
    private val notes by lazy { getSystemService(NotificationManager::class.java) }
    private val awake by lazy {
        getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "mrpostman:work")
            .apply { setReferenceCounted(false) }
    }

    override fun onBind(intent: Intent?) = null

    override fun onStartCommand(intent: Intent?, flags: Int, id: Int) = START_STICKY

    override fun onCreate() {
        notes.createNotificationChannel(NotificationChannel("open", "While it is open", NotificationManager.IMPORTANCE_LOW))
        try {
            startForeground(1, note())
        } catch (e: IllegalStateException) {  // brought back by Android while nobody looks, and not allowed to stay
            Log.w("postman", e)
            return stopSelf()
        }
        tell = { startForeground(1, note()) }
        thread(name = "start") {
            try {
                if (!Python.isStarted()) Python.start(AndroidPlatform(this))
                val (port, key) = Python.getInstance().getModule(getString(R.string.start)).callAttr(
                    "start", this, "$filesDir/home", "$filesDir/data", applicationInfo.nativeLibraryDir + "/libffmpeg.so").toString().split(" ")
                main.post {
                    address = "http://127.0.0.1:$port/"
                    CookieManager.getInstance().setCookie(address, "key=$key; HttpOnly; SameSite=Strict")
                    screen?.show()
                }
            } catch (e: Throwable) {
                Log.e("postman", "could not start", e)
                main.post { trouble = e.toString(); screen?.show() }
            }
        }
    }

    /** The app was swiped away: that closes it, but not in the middle of something. */
    override fun onTaskRemoved(intent: Intent?) {
        screen = null  // it may be told a moment later than this
        if (address != null) Python.getInstance().getModule("postman.androidapp").callAttr("leave") else closed()
    }

    private fun note(): Notification = Notification.Builder(this, "open")
        .setSmallIcon(R.drawable.note).setColor(getColor(R.color.yellow)).setOngoing(true).setShowWhen(false)
        .setContentTitle(if (working) "Working on it" else "Mr. Postman is open")
        .setContentText(if (working) "You can use other apps or lock your phone meanwhile." else "Swipe the app away to close it.")
        .setContentIntent(PendingIntent.getActivity(
            this, 0, packageManager.getLaunchIntentForPackage(packageName), PendingIntent.FLAG_IMMUTABLE))
        .build()

    // ---------------------------------------------------------------- for androidapp.py

    /** Something is being made or sent, or it is all done. */
    fun busy(now: Boolean) {
        if (now) awake.acquire() else awake.release()
        working = now
        notes.notify(1, note())
        if (now) main.post { screen?.askToTell() }
    }

    fun zone(): String = TimeZone.getDefault().id

    fun seen() = screen != null

    fun browse(url: String) { main.post { screen?.browse(url) } }

    /** Lays the app over the browser again, which closes the page of the login. */
    fun front() = startActivity(Intent(this, Screen::class.java).addFlags(
        Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP))

    /** Copies a finished video to where the phone keeps its films. */
    fun save(path: String, name: String) {
        val films = MediaStore.Video.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
        val made = contentResolver.insert(films, ContentValues().apply {
            put(MediaStore.Video.Media.DISPLAY_NAME, name)
            put(MediaStore.Video.Media.MIME_TYPE, "video/mp4")
            put(MediaStore.Video.Media.RELATIVE_PATH, "Movies/Mr. Postman")
            put(MediaStore.Video.Media.IS_PENDING, 1)
        })!!
        try {
            contentResolver.openOutputStream(made)!!.use { out -> File(path).inputStream().use { it.copyTo(out) } }
            contentResolver.update(made, ContentValues().apply { put(MediaStore.Video.Media.IS_PENDING, 0) }, null, null)
        } catch (e: Exception) {
            contentResolver.delete(made, null, null)
            throw e
        }
    }

    /** The program has ended. Python can only start once in a process, so that ends too. */
    fun closed() {
        main.post {
            screen?.finishAndRemoveTask()
            stopSelf()
            main.postDelayed({ exitProcess(0) }, 500)
        }
    }
}
