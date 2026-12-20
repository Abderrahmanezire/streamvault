package com.streamvault.app

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.os.Build
import android.util.Log
import com.yausername.aria2c.Aria2c
import com.yausername.ffmpeg.FFmpeg
import com.yausername.youtubedl_android.YoutubeDL

class StreamVaultApp : Application() {

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
        initEngines()
    }

    private fun initEngines() {
        try {
            YoutubeDL.getInstance().init(this)
            ytdlpReady = true
        } catch (t: Throwable) {
            ytdlpReady = false
            initError = t.message ?: t.javaClass.simpleName
            Log.e(TAG, "Failed to initialize YoutubeDL", t)
        }

        try {
            FFmpeg.getInstance().init(this)
            ffmpegReady = true
        } catch (t: Throwable) {
            ffmpegReady = false
            Log.w(TAG, "FFmpeg initialization failed", t)
        }

        try {
            Aria2c.getInstance().init(this)
            aria2Ready = true
        } catch (t: Throwable) {
            aria2Ready = false
            Log.w(TAG, "Aria2c initialization failed", t)
        }
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_DOWNLOADS,
                "Media Downloads",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Active StreamVault download progress and completion alerts"
                setShowBadge(false)
            }
            val manager = getSystemService(NotificationManager::class.java)
            manager?.createNotificationChannel(channel)
        }
    }

    companion object {
        private const val TAG = "StreamVaultApp"
        const val CHANNEL_DOWNLOADS = "streamvault_downloads"

        @Volatile var ytdlpReady: Boolean = false
        @Volatile var ffmpegReady: Boolean = false
        @Volatile var aria2Ready: Boolean = false
        @Volatile var initError: String? = null
    }
}
