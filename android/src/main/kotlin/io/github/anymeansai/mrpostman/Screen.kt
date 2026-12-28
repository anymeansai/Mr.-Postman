package io.github.anymeansai.mrpostman

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.NotificationManager
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Message
import android.os.SystemClock
import android.util.Log
import android.view.ViewTreeObserver
import android.view.WindowInsets
import android.webkit.CookieManager
import android.webkit.RenderProcessGoneDetail
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.Toast
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning

/** The one window: the program's own page, and what a page alone cannot do on a phone. */
class Screen : Activity() {
    private lateinit var web: WebView
    private var chosen: ValueCallback<Array<Uri>>? = null  // who waits for the files that are being picked
    private var ready = false
    private var begun = false  // the page is on its way
    private var at = ""  // where on the page to begin

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(saved: Bundle?) {
        super.onCreate(saved)
        at = saved?.getString("at") ?: ""
        startForegroundService(Intent(this, Program::class.java))
        web = WebView(this).apply {
            setBackgroundColor(getColor(R.color.ink))
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.mediaPlaybackRequiresUserGesture = false  // a film goes on by itself when a change comes in
            settings.setSupportMultipleWindows(true)
            settings.textZoom = 100  // the page has its own sizes
            webViewClient = Page()
            webChromeClient = Chrome()
        }
        val frame = FrameLayout(this)
        frame.addView(web)
        // Android 15 and later draw an app behind the bars at the top and the bottom. The page keeps clear of them, of the
        // camera's hole, and of the keyboard.
        frame.setOnApplyWindowInsetsListener { _, all ->
            if (Build.VERSION.SDK_INT >= 30) {
                val room = all.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout() or WindowInsets.Type.ime())
                frame.setPadding(room.left, room.top, room.right, room.bottom)
                WindowInsets.CONSUMED
            } else {
                @Suppress("DEPRECATION")
                frame.setPadding(all.systemWindowInsetLeft, all.systemWindowInsetTop, all.systemWindowInsetRight, all.systemWindowInsetBottom)
                @Suppress("DEPRECATION")
                all.consumeSystemWindowInsets()
            }
        }
        setContentView(frame)
        // Until the page is there the phone goes on showing the app's icon.
        frame.viewTreeObserver.addOnPreDrawListener(object : ViewTreeObserver.OnPreDrawListener {
            override fun onPreDraw(): Boolean {
                if (ready) frame.viewTreeObserver.removeOnPreDrawListener(this)
                return ready
            }
        })
        Program.screen = this
        show()
    }

    /** Asked when the first video is being made, because then there is something to tell. A no is fine, and Android remembers it. */
    fun askToTell() {
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 0)
    }

    override fun onRequestPermissionsResult(request: Int, asked: Array<String>, answers: IntArray) = Program.tell()

    /** Opens the page as soon as the program is there, or says why it is not. Once, whoever says that it is there. */
    fun show() {
        val address = Program.address
        if (begun) return
        if (address != null) {
            begun = true
            CookieManager.getInstance().setCookie(address, Program.cookie)
            web.loadUrl(address + at)
        } else if (Program.trouble != null) web.loadData(
            "<body style='font:20px system-ui;background:%230f1014;color:%23fff;padding:40px 24px'><h2>Mr. Postman could not start.</h2>" +
                "<p>Swipe it away and open it again. If it still happens, restart your phone.</p><p style='font-size:14px;opacity:.7'>" +
                Uri.encode(Program.trouble), "text/html", null)
    }

    /** The code with the logins on the Mac's screen. Google's own scanner reads it, so this app never gets to use the camera.
     *  Google fetches that scanner to the phone the first time an app asks, and says no at once until it is there. */
    fun scan(until: Long = SystemClock.elapsedRealtime() + 60_000, again: Boolean = false) {
        val asked = SystemClock.elapsedRealtime()
        val only = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).enableAutoZoom().build()
        GmsBarcodeScanning.getClient(this, only).startScan()
            .addOnSuccessListener { Program.scanned(it.rawValue ?: "") }
            .addOnCanceledListener { Program.scanned("") }
            .addOnFailureListener {
                Log.w("postman", "the scanner did not open", it)
                val now = SystemClock.elapsedRealtime()
                if (now - asked > 3000 || now > until || isDestroyed) return@addOnFailureListener Program.scanned(null)
                if (!again) Toast.makeText(this, "Getting the scanner ready. Only the first time, up to a minute.", Toast.LENGTH_LONG).show()
                web.postDelayed({ scan(until, true) }, 2000)
            }
    }

    override fun onSaveInstanceState(out: Bundle) {
        super.onSaveInstanceState(out)
        out.putString("at", Uri.parse(web.url ?: "").fragment?.let { "#$it" } ?: "")
    }

    override fun onDestroy() {
        if (Program.screen === this) Program.screen = null
        web.destroy()
        super.onDestroy()
    }

    override fun onStop() {
        super.onStop()
        Program.visible = false
        web.onPause()  // no sound from an app that is not there
    }

    override fun onStart() {
        super.onStart()
        Program.visible = true
        web.onResume()
    }

    /** Somebody looks. Not in onStart: a window that is made anew out of sight goes through that too. */
    override fun onWindowFocusChanged(has: Boolean) {
        super.onWindowFocusChanged(has)
        if (has) getSystemService(NotificationManager::class.java).cancel(2)  // that a video needs somebody: the page says it from here on
    }

    /** First what is open on the page, then the page before. At the start the app only goes out of sight. */
    @Suppress("DEPRECATION", "OVERRIDE_DEPRECATION", "MissingSuperCall")
    override fun onBackPressed() = web.evaluateJavascript("typeof phoneBack === 'function' && phoneBack()") {
        if (it != "true") moveTaskToBack(true)
    }

    /** Anything that is not our own page goes to the browser, or to the app it belongs to. As a tab that lies over this app where
     *  the browser can do that, so that the way back is one press, and so that a finished login can bring the app back. */
    fun browse(url: String) {
        if (!url.startsWith("https://") && !url.startsWith("http://")) return
        try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))
                .putExtras(Bundle().apply { putBinder("android.support.customtabs.extra.SESSION", null) }))
        } catch (e: ActivityNotFoundException) {
            Toast.makeText(this, "There is no browser on this phone. Install one, then try again.", Toast.LENGTH_LONG).show()
        }
    }

    @Suppress("DEPRECATION", "OVERRIDE_DEPRECATION")
    override fun onActivityResult(request: Int, result: Int, data: Intent?) {
        val many = data?.clipData
        chosen?.onReceiveValue(
            if (result == RESULT_OK && many != null) Array(many.itemCount) { many.getItemAt(it).uri }
            else WebChromeClient.FileChooserParams.parseResult(result, data))
        chosen = null
    }

    private inner class Page : WebViewClient() {
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            if (request.url.toString().startsWith(Program.address ?: "-")) return false
            browse(request.url.toString())
            return true
        }

        override fun onPageFinished(view: WebView, url: String) {
            ready = true
            web.invalidate()
            // A film that was never played stays empty here until it is told where to stand.
            web.evaluateJavascript("addEventListener('loadeddata', e => { if (e.target.paused && !e.target.currentTime) e.target.currentTime = 0 }, true)", null)
        }

        override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
            recreate()  // Android took the memory of the page. Everything is saved, so it just opens again.
            return true
        }
    }

    private inner class Chrome : WebChromeClient() {
        override fun onShowFileChooser(view: WebView, answer: ValueCallback<Array<Uri>>, wish: FileChooserParams): Boolean {
            chosen?.onReceiveValue(null)
            chosen = answer
            val kinds = wish.acceptTypes.filter { "/" in it }.map { it.substringBefore("/") }.distinct()
            try {
                @Suppress("DEPRECATION")
                startActivityForResult(Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE)
                    .setType(if (kinds.size == 1) "${kinds[0]}/*" else "*/*")
                    .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, wish.mode == FileChooserParams.MODE_OPEN_MULTIPLE), 1)
            } catch (e: ActivityNotFoundException) {
                chosen = null
                return false
            }
            return true
        }

        /** A link that wants a window of its own. The page opens an empty one first and fills in the address a moment later, so
         *  it gets one that nobody sees, and what is loaded there goes to the browser. */
        override fun onCreateWindow(view: WebView, dialog: Boolean, pressed: Boolean, answer: Message): Boolean {
            val hidden = WebView(this@Screen)
            hidden.webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                    browse(request.url.toString())
                    view.post { view.destroy() }
                    return true
                }
            }
            (answer.obj as WebView.WebViewTransport).webView = hidden
            answer.sendToTarget()
            return true
        }

        /** Instead of the big grey button that Android puts on every video that is still loading. */
        override fun getDefaultVideoPoster(): Bitmap = Bitmap.createBitmap(1, 1, Bitmap.Config.ARGB_8888)
    }
}
