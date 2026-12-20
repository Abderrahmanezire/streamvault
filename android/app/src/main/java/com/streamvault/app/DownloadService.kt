package com.streamvault.app

import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.media.MediaScannerConnection
import android.os.Environment
import android.os.IBinder
import androidx.core.app.NotificationCompat
import com.yausername.youtubedl_android.YoutubeDL
import com.yausername.youtubedl_android.YoutubeDLRequest
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.ConcurrentHashMap

class DownloadService : Service() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val activeProcessIds = ConcurrentHashMap<String, String>()
    private val cancelledIds = ConcurrentHashMap.newKeySet<String>()

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_CANCEL -> {
                val taskId = intent.getStringExtra(EXTRA_TASK_ID)
                if (taskId != null) cancelTask(taskId)
                return START_NOT_STICKY
            }
            ACTION_ENQUEUE -> {
                val taskId = intent.getStringExtra(EXTRA_TASK_ID) ?: return START_NOT_STICKY
                val task = _tasks.value.firstOrNull { it.id == taskId } ?: return START_NOT_STICKY
                startForeground(NOTIF_ID, buildNotification("Starting ${task.title}", 0, task.id))
                scope.launch { runTask(task) }
            }
        }
        return START_NOT_STICKY
    }

    private fun runTask(task: DownloadTask) {
        if (cancelledIds.contains(task.id)) return

        val outputDir = File(
            Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS),
            "StreamVault"
        ).apply { mkdirs() }

        updateTask(task.id) {
            it.copy(status = JobStatus.DOWNLOADING, stageText = "Connecting...")
        }

        try {
            val savedFilePath = if (task.isDirectHttp) {
                runDirectHttpDownload(task, outputDir)
            } else {
                runYtdlpDownload(task, outputDir)
            }

            if (cancelledIds.remove(task.id)) {
                updateTask(task.id) { it.copy(status = JobStatus.CANCELLED, stageText = "Cancelled") }
                return
            }

            savedFilePath?.let { path ->
                MediaScannerConnection.scanFile(this, arrayOf(path), null, null)
            }

            updateTask(task.id) {
                it.copy(
                    status = JobStatus.COMPLETED,
                    progress = 100f,
                    stageText = "Saved to Downloads/StreamVault",
                    savedPath = savedFilePath
                )
            }
            postFinalNotification(task.title, "Saved to Downloads/StreamVault")
        } catch (t: Throwable) {
            if (cancelledIds.remove(task.id)) {
                updateTask(task.id) { it.copy(status = JobStatus.CANCELLED, stageText = "Cancelled") }
            } else {
                val msg = (t.message ?: t.javaClass.simpleName).take(220)
                updateTask(task.id) {
                    it.copy(status = JobStatus.FAILED, stageText = "Failed", error = msg)
                }
                postFinalNotification(task.title, "Download failed: $msg")
            }
        } finally {
            activeProcessIds.remove(task.id)
            if (_tasks.value.none { it.status == JobStatus.DOWNLOADING || it.status == JobStatus.PROCESSING }) {
                stopForeground(STOP_FOREGROUND_DETACH)
                stopSelf()
            }
        }
    }

    private fun runYtdlpDownload(task: DownloadTask, outputDir: File): String {
        val processId = "sv_${task.id}"
        activeProcessIds[task.id] = processId

        val safeTitle = sanitizeFileName(task.title)
        val escapedTitle = safeTitle.replace("%", "%%")
        val request = YoutubeDLRequest(task.url).apply {
            addOption("--newline")
            addOption("--no-warnings")
            addOption("-f", task.formatSelector)
            addOption("-o", File(outputDir, "$escapedTitle.%(ext)s").absolutePath)
            if (!task.allowPlaylist) addOption("--no-playlist")
            if (task.extractAudioMp3 && StreamVaultApp.ffmpegReady) {
                addOption("-x")
                addOption("--audio-format", "mp3")
                addOption("--audio-quality", "192K")
            }
            if (task.downloadSubtitles) {
                addOption("--write-subs")
                addOption("--write-auto-subs")
                addOption("--sub-langs", "en.*,all")
            }
            if (task.useAria2 && StreamVaultApp.aria2Ready) {
                addOption("--downloader", "libaria2c.so")
                addOption("--downloader-args", "aria2c:-x 4 -s 4 -k 1M")
            }
            if (!task.cookiesFilePath.isNullOrBlank()) {
                addOption("--cookies", task.cookiesFilePath)
            }
            task.headers.forEach { (key, value) ->
                addOption("--add-header", "$key:$value")
            }
        }

        YoutubeDL.getInstance().execute(request, processId) { progress, etaInSeconds, line ->
            val pct = progress.coerceIn(0f, 100f)
            val stage = when {
                line.contains("[Merger]", ignoreCase = true) || line.contains("[ExtractAudio]", ignoreCase = true) -> "Processing via FFmpeg..."
                etaInSeconds > 0 -> String.format("%.1f%% · ETA %ds", pct, etaInSeconds)
                else -> String.format("%.1f%%", pct)
            }
            updateTask(task.id) {
                it.copy(
                    status = if (stage.startsWith("Processing")) JobStatus.PROCESSING else JobStatus.DOWNLOADING,
                    progress = pct,
                    stageText = stage
                )
            }
            updateNotification(task.title, pct.toInt(), task.id)
        }

        return File(outputDir, "$safeTitle.${task.ext}").takeIf { it.exists() }?.absolutePath
            ?: outputDir.listFiles()?.maxByOrNull { it.lastModified() }?.absolutePath
            ?: outputDir.absolutePath
    }

    private fun runDirectHttpDownload(task: DownloadTask, outputDir: File): String {
        val safeName = "${sanitizeFileName(task.title)}.${task.ext.ifBlank { "mp4" }}"
        val target = File(outputDir, safeName)
        val partFile = File(outputDir, "$safeName.part")

        val existingBytes = if (partFile.exists()) partFile.length() else 0L
        val conn = (URL(task.url).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            instanceFollowRedirects = true
            connectTimeout = 15_000
            readTimeout = 30_000
            task.headers.forEach { (k, v) -> setRequestProperty(k, v) }
            if (existingBytes > 0) setRequestProperty("Range", "bytes=$existingBytes-")
        }

        try {
            val code = conn.responseCode
            val resume = code == HttpURLConnection.HTTP_PARTIAL && existingBytes > 0
            if (code !in 200..299 && code != HttpURLConnection.HTTP_PARTIAL) {
                throw IllegalStateException("HTTP Error $code")
            }

            val total = if (resume) {
                conn.contentLengthLong + existingBytes
            } else {
                conn.contentLengthLong
            }.coerceAtLeast(-1L)

            var downloaded = if (resume) existingBytes else 0L
            conn.inputStream.use { input ->
                FileOutputStream(partFile, resume).use { output ->
                    val buf = ByteArray(32 * 1024)
                    var lastNotify = 0L
                    while (true) {
                        if (cancelledIds.contains(task.id)) break
                        val n = input.read(buf)
                        if (n <= 0) break
                        output.write(buf, 0, n)
                        downloaded += n
                        val now = System.currentTimeMillis()
                        if (now - lastNotify >= 250) {
                            lastNotify = now
                            val pct = if (total > 0) (downloaded * 100f / total).coerceIn(0f, 100f) else 0f
                            updateTask(task.id) {
                                it.copy(
                                    status = JobStatus.DOWNLOADING,
                                    progress = pct,
                                    stageText = if (total > 0) String.format("%.1f%%", pct) else "${downloaded / 1024} KB"
                                )
                            }
                            updateNotification(task.title, pct.toInt(), task.id)
                        }
                    }
                }
            }

            if (cancelledIds.contains(task.id)) {
                partFile.delete()
                return target.absolutePath
            }
            if (target.exists()) target.delete()
            if (!partFile.renameTo(target)) {
                partFile.copyTo(target, overwrite = true)
                partFile.delete()
            }
            return target.absolutePath
        } finally {
            conn.disconnect()
        }
    }

    private fun cancelTask(taskId: String) {
        cancelledIds.add(taskId)
        activeProcessIds[taskId]?.let { pid ->
            runCatching { YoutubeDL.getInstance().destroyProcessById(pid) }
        }
        updateTask(taskId) { it.copy(status = JobStatus.CANCELLED, stageText = "Cancelled") }
    }

    private fun buildNotification(title: String, progress: Int, taskId: String): Notification {
        val openIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val cancelIntent = PendingIntent.getService(
            this,
            taskId.hashCode(),
            Intent(this, DownloadService::class.java).apply {
                action = ACTION_CANCEL
                putExtra(EXTRA_TASK_ID, taskId)
            },
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        return NotificationCompat.Builder(this, StreamVaultApp.CHANNEL_DOWNLOADS)
            .setSmallIcon(R.drawable.ic_launcher_streamvault)
            .setContentTitle(title)
            .setContentText(if (progress > 0) "Downloading $progress%" else "Preparing transfer...")
            .setProgress(100, progress, progress <= 0)
            .setOngoing(true)
            .setContentIntent(openIntent)
            .addAction(0, "Cancel", cancelIntent)
            .build()
    }

    private fun updateNotification(title: String, progress: Int, taskId: String) {
        getSystemService(NotificationManager::class.java)
            ?.notify(NOTIF_ID, buildNotification(title, progress, taskId))
    }

    private fun postFinalNotification(title: String, text: String) {
        val notif = NotificationCompat.Builder(this, StreamVaultApp.CHANNEL_DOWNLOADS)
            .setSmallIcon(R.drawable.ic_launcher_streamvault)
            .setContentTitle(title)
            .setContentText(text)
            .setAutoCancel(true)
            .build()
        getSystemService(NotificationManager::class.java)?.notify(title.hashCode(), notif)
    }

    private fun sanitizeFileName(raw: String): String =
        raw.replace(Regex("[\\\\/:*?\"<>|\\p{Cntrl}]"), " ")
            .replace(Regex("\\s+"), " ")
            .trim()
            .take(120)
            .ifBlank { "streamvault_media" }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    companion object {
        private const val NOTIF_ID = 4201
        const val ACTION_ENQUEUE = "com.streamvault.app.ENQUEUE"
        const val ACTION_CANCEL = "com.streamvault.app.CANCEL"
        const val EXTRA_TASK_ID = "task_id"

        private val _tasks = MutableStateFlow<List<DownloadTask>>(emptyList())
        val tasks: StateFlow<List<DownloadTask>> = _tasks.asStateFlow()

        fun enqueue(context: Context, task: DownloadTask) {
            _tasks.value = listOf(task) + _tasks.value
            val intent = Intent(context, DownloadService::class.java).apply {
                action = ACTION_ENQUEUE
                putExtra(EXTRA_TASK_ID, task.id)
            }
            if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }

        fun cancel(context: Context, taskId: String) {
            val intent = Intent(context, DownloadService::class.java).apply {
                action = ACTION_CANCEL
                putExtra(EXTRA_TASK_ID, taskId)
            }
            context.startService(intent)
        }

        private fun updateTask(id: String, transform: (DownloadTask) -> DownloadTask) {
            _tasks.value = _tasks.value.map { if (it.id == id) transform(it) else it }
        }
    }
}
