package com.vibemusic.app

import android.annotation.SuppressLint
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.appcompat.app.AppCompatActivity
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackParameters
import androidx.media3.exoplayer.ExoPlayer
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {
    private lateinit var webView: WebView
    private lateinit var player: ExoPlayer
    private lateinit var pyBackend: PyObject
    private val io = Executors.newCachedThreadPool()
    private val mainHandler = Handler(Looper.getMainLooper())

    @Volatile private var currentIndex = -1
    @Volatile private var isLoading = false
    @Volatile private var shuffle = false
    @Volatile private var repeat = false

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(this))
        }
        val py = Python.getInstance()
        pyBackend = py.getModule("backend")
        val dbPath = File(filesDir, "vibemusic.db").absolutePath
        pyBackend.callAttr("init", dbPath)

        player = ExoPlayer.Builder(this).build()

        webView = WebView(this)
        setContentView(webView)
        webView.settings.javaScriptEnabled = true
        webView.settings.domStorageEnabled = true
        webView.settings.mediaPlaybackRequiresUserGesture = false
        webView.webChromeClient = WebChromeClient()
        webView.webViewClient = WebViewClient()
        webView.addJavascriptInterface(Bridge(), "AndroidBridge")
        webView.loadUrl("file:///android_asset/ui/index.html")
    }

    override fun onDestroy() {
        player.release()
        super.onDestroy()
    }

    inner class Bridge {
        @JavascriptInterface
        fun invoke(method: String, argsJson: String): String {
            return try {
                val args = JSONArray(argsJson)
                when (method) {
                    "get_init_data" -> {
                        val tracks = JSONArray(pyBackend.callAttr("get_tracks_json").toString())
                        val settings = JSONObject(pyBackend.callAttr("get_settings_json").toString())
                        JSONObject()
                            .put("tracks", tracks)
                            .put("settings", settings)
                            .put("volume", settings.optDouble("volume", 80.0))
                            .put("speed", settings.optDouble("speed", 1.0))
                            .put("shuffle", shuffle)
                            .put("repeat", repeat)
                            .toString()
                    }
                    "get_state" -> {
                        var pos = 0.0
                        var dur = 0.0
                        var playing = false
                        val latch = java.util.concurrent.CountDownLatch(1)
                        mainHandler.post {
                            pos = player.currentPosition / 1000.0
                            dur = if (player.duration > 0) player.duration / 1000.0 else 0.0
                            playing = player.isPlaying
                            latch.countDown()
                        }
                        latch.await()
                        JSONObject()
                            .put("index", currentIndex)
                            .put("playing", playing)
                            .put("loading", isLoading)
                            .put("position", pos)
                            .put("duration", dur)
                            .put("shuffle", shuffle)
                            .put("repeat", repeat)
                            .toString()
                    }
                    "play_index" -> {
                        val idx = args.optInt(0, -1)
                        currentIndex = idx
                        isLoading = true
                        io.execute {
                            val res = JSONObject(pyBackend.callAttr("resolve_track_json", idx).toString())
                            if (res.optBoolean("ok", false)) {
                                val url = res.getString("stream_url")
                                mainHandler.post {
                                    player.setMediaItem(MediaItem.fromUri(url))
                                    player.prepare()
                                    player.play()
                                    isLoading = false
                                }
                            } else {
                                isLoading = false
                            }
                        }
                        JSONObject().put("ok", true).toString()
                    }
                    "toggle_play" -> {
                        mainHandler.post { if (player.isPlaying) player.pause() else player.play() }
                        JSONObject().put("ok", true).toString()
                    }
                    "pause_now" -> {
                        mainHandler.post { player.pause() }
                        JSONObject().put("ok", true).toString()
                    }
                    "seek" -> {
                        val sec = args.optDouble(0, 0.0)
                        mainHandler.post { player.seekTo((sec * 1000).toLong()) }
                        JSONObject().put("ok", true).toString()
                    }
                    "set_volume" -> {
                        val v = (args.optDouble(0, 80.0) / 100.0).coerceIn(0.0, 1.0).toFloat()
                        mainHandler.post { player.volume = v }
                        pyBackend.callAttr("set_setting", "volume", args.optDouble(0, 80.0).toString())
                        JSONObject().put("ok", true).toString()
                    }
                    "set_speed" -> {
                        val sp = args.optDouble(0, 1.0).coerceIn(0.5, 2.0).toFloat()
                        mainHandler.post { player.playbackParameters = PlaybackParameters(sp) }
                        pyBackend.callAttr("set_setting", "speed", sp.toString())
                        JSONObject().put("ok", true).toString()
                    }
                    "toggle_shuffle" -> {
                        shuffle = !shuffle
                        JSONObject().put("ok", true).put("shuffle", shuffle).toString()
                    }
                    "toggle_repeat" -> {
                        repeat = !repeat
                        JSONObject().put("ok", true).put("repeat", repeat).toString()
                    }
                    "search_and_add" -> pyBackend.callAttr("search_and_add_json", args.optString(0)).toString()
                    "add_url" -> pyBackend.callAttr("add_url_json", args.optString(0)).toString()
                    "import_playlist" -> pyBackend.callAttr("add_url_json", args.optString(0)).toString()
                    "delete_track" -> pyBackend.callAttr("delete_track_json", args.optInt(0)).toString()
                    "toggle_like" -> pyBackend.callAttr("toggle_like_json", args.optInt(0)).toString()
                    "prefetch_index" -> {
                        val idx = args.optInt(0, -1)
                        io.execute { pyBackend.callAttr("resolve_track_json", idx) }
                        JSONObject().put("ok", true).toString()
                    }
                    else -> JSONObject().put("ok", true).toString()
                }
            } catch (e: Exception) {
                JSONObject().put("ok", false).put("error", e.message ?: "error").toString()
            }
        }
    }
}
