package io.github.anymeansai.mrpostman

import android.app.ActivityManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ComponentName
import android.content.ContentValues
import android.content.Intent
import android.net.Uri
import android.os.Binder
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.provider.MediaStore
import android.provider.Settings
import android.util.Log
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.google.android.gms.common.moduleinstall.ModuleInstall
import com.google.android.gms.common.moduleinstall.ModuleInstallRequest
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import java.io.File
import java.util.TimeZone
import kotlin.concurrent.thread
import kotlin.system.exitProcess

/**
 * Keeps the program running: the same Python as on the Mac, with its page on http://127.0.0.1. As a service in the foreground,
 * so that Android leaves it alone while it makes or sends something and nobody looks, and while Google asks for the login in
 * the browser. postman/androidapp.py calls the functions at the bottom, on threads of its own.
 *
 * Once a day it can also be here for a moment without anybody opening it, see Daily.kt.
 */
class Program : Service() {
    companion object {
        var running = false
        var open = false  // somebody has opened the app, and not swiped it away since
        var address: String? = null  // of the page, once it is there
        var cookie = ""  // what lets our own window in, and no other app
        var trouble: String? = null
        var screen: Screen? = null  // the window, while there is one
        var tell = {}  // shows the notification, once that is allowed
        var left = true  // something still has to be handed over. Until the program has said that there is nothing
        var visible = false  // somebody looks at the window
        private var ending = false  // the program is about to end
        private var over = false  // it has. Python can only start once in a process, so that has to end too. Not of one service:
                                  // Android makes another for who opens the app after this one was stopped

        private fun python(what: String) = Python.getInstance().getModule("postman.androidapp").callAttr(what)

        /** Closes it, also in the middle of something: that goes on the next time. */
        fun stop() {
            if (address != null) {
                ending = true
                address = null  // who opens the app from here on waits for the next start
                python("stop")
            } else if (!ending) exitProcess(0)
        }

        /** From the scanner: what it read, "" when the person went back, null when it did not open. */
        fun scanned(text: String?) { Python.getInstance().getModule("postman.androidapp").callAttr("scanned", text) }
    }

    private var working = false
    private var noted = false  // there is a notification
    private val main = Handler(Looper.getMainLooper())
    private val notes by lazy { getSystemService(NotificationManager::class.java) }
    private val awake by lazy {
        getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "mrpostman:work")
            .apply { setReferenceCounted(false) }
    }

    override fun onCreate() = notes.createNotificationChannels(listOf(
        NotificationChannel("open", "While it is open", NotificationManager.IMPORTANCE_LOW),
        NotificationChannel("needs", "A video needs you", NotificationManager.IMPORTANCE_DEFAULT)))

    /** For Daily. */
    override fun onBind(intent: Intent?): IBinder {
        begin()
        return Binder()
    }

    /** Somebody opens the app. Or Android brings it back after it had to end it, without an intent: swiped away before that, it
     *  only finishes what is left. */
    override fun onStartCommand(intent: Intent?, flags: Int, id: Int): Int {
        val before = open
        open = intent != null || getSystemService(ActivityManager::class.java).appTasks.isNotEmpty()
        try {
            startForeground(1, note())
        } catch (e: IllegalStateException) {  // brought back by Android while nobody looks, and not allowed to stay
            Log.w("postman", e)
            open = before
            stopSelf()
            return START_NOT_STICKY
        }
        if (open && over) again()  // opened while it was closing
        noted = true
        tell = { startForeground(1, note()) }
        Daily.now?.done()
        begin()
        if (address != null) screen?.show()  // it was here already, for its moment once a day, and has not looked for a window
        return START_STICKY
    }

    private fun begin() {
        if (running) return
        running = true
        thread(name = "start") {
            try {
                if (!Python.isStarted()) Python.start(AndroidPlatform(this))
                val (port, key) = Python.getInstance().getModule(getString(R.string.start)).callAttr(
                    "start", this, "$filesDir/home", "$filesDir/data", applicationInfo.nativeLibraryDir + "/libffmpeg.so").toString().split(" ")
                main.post {
                    address = "http://127.0.0.1:$port/"
                    cookie = "key=$key; HttpOnly; SameSite=Strict"
                    if (open) screen?.show() else python(if (Daily.now != null) "visit" else "leave")
                }
            } catch (e: Throwable) {
                Log.e("postman", "could not start", e)
                main.post { trouble = e.toString(); if (open) screen?.show() else closed(false) }
            }
        }
    }

    /** The app was swiped away: that closes it, but not in the middle of something. While it still starts, `begin` sees to it. */
    override fun onTaskRemoved(intent: Intent?) {
        if (!running) {  // Android had ended it before that. Brought back, it is told this, and not that it starts
            onStartCommand(null, 0, 0)
            return
        }
        open = false
        screen = null  // it may be told a moment later than this
        if (noted) notes.notify(1, note())
        if (address != null) python("leave") else if (trouble != null) closed(false)
    }

    private fun note(): Notification = Notification.Builder(this, "open")
        .setSmallIcon(R.drawable.note).setColor(getColor(R.color.yellow)).setOngoing(true).setShowWhen(false)
        .setContentTitle(if (!open) "Finishing your videos" else if (working) "Working on it" else "Mr. Postman is open")
        .setContentText(if (!open) "It closes by itself when it's done." else if (working) "You can close the app, it keeps going."
            else "Swipe the app away to close it.")
        .setContentIntent(toOpen())
        .apply { if (Build.VERSION.SDK_INT >= 31) setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE) }  // not 10 s later
        .build()

    private fun toOpen() = PendingIntent.getActivity(
        this, 0, packageManager.getLaunchIntentForPackage(packageName), PendingIntent.FLAG_IMMUTABLE)

    // ---------------------------------------------------------------- for androidapp.py

    /** Something is being made or sent, or it is all done. */
    fun busy(now: Boolean) {
        if (now) awake.acquire() else awake.release()
        working = now
        if (noted) notes.notify(1, note())
        if (now) main.post { screen?.askToTell() }
    }

    fun zone(): String = TimeZone.getDefault().id

    fun seen() = open

    fun looking() = visible

    /** For how many seconds the phone has been on. */
    fun up() = SystemClock.elapsedRealtime() / 1000.0

    /** Something still has to go out, or nothing any more. */
    fun daily(on: Boolean) = Daily.plan(this, on)

    /** Something has to be handed over now, or nothing any more. */
    fun soon(on: Boolean) {
        left = on
        Daily.soon(this, on)
    }

    /** For when nobody looks. It stays after the program has ended, until it is pressed or the app is opened. */
    fun notice(what: String) = notes.notify(2, Notification.Builder(this, "needs")
        .setSmallIcon(R.drawable.note).setColor(getColor(R.color.yellow)).setAutoCancel(true)
        .setContentTitle(what).setContentText("Open the app to see why.").setContentIntent(toOpen()).build())

    /** Does the phone let it wake up by itself? In its settings that is Battery, Unrestricted. */
    fun free() = getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(packageName)

    /** The page about this app in the phone's settings. */
    fun settings() = startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null))
        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))

    fun scan() { main.post { screen?.scan() ?: scanned(null) } }

    /** Google brings the scanner to the phone the first time an app asks for it. Asked early, it is there when it is needed. */
    fun fetchScanner() {
        ModuleInstall.getClient(this)
            .installModules(ModuleInstallRequest.newBuilder().addApi(GmsBarcodeScanning.getClient(this)).build())
            .addOnFailureListener { Log.w("postman", "the scanner does not come early", it) }  // then Screen.scan waits for it
    }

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

    /** It is done and ends in a moment. */
    fun closing() {
        ending = true
        address = null
    }

    /** The program has ended. pressed: because somebody pressed Close. Otherwise whoever has opened the app meanwhile stays. */
    fun closed(pressed: Boolean) {
        main.post {
            over = true
            address = null
            Daily.now?.done()
            val window = screen
            if (!pressed && open) again()
            else if (!pressed && window != null) main.postDelayed({ again() }, 3000)  // onStartCommand comes any moment, and is faster
            else {
                noted = false  // or it would say once more that it finishes, when Android tells it that the window is gone
                open = false
                screen = null
                window?.finishAndRemoveTask()
                stopSelf()
                // A swipe by mistake is put right within seconds. Until then the process stays: Android would drop a window that
                // is just being opened in one that ends.
                main.postDelayed({ if (!open && screen == null) exitProcess(0) }, 5000)
            }
        }
    }

    /** From the start, in a new process, for somebody who is here now. */
    private fun again() {
        stopSelf()
        startActivity(Intent.makeRestartActivityTask(ComponentName(this, Screen::class.java)))
        exitProcess(0)
    }
}
