package com.streamvault.app

import java.util.UUID

enum class JobStatus {
    QUEUED,
    DOWNLOADING,
    PROCESSING,
    COMPLETED,
    FAILED,
    CANCELLED
}

data class QualityOption(
    val id: String,
    val label: String,
    val specs: String,
    val formatSelector: String,
    val ext: String,
    val resolutionP: Int? = null,
    val estimatedBytes: Long? = null,
    val extractAudioMp3: Boolean = false,
    val needsMerge: Boolean = false,
    val directUrl: String? = null,
    val headers: Map<String, String> = emptyMap(),
    val isDirectHttp: Boolean = false
)

data class MediaAnalysis(
    val sourceUrl: String,
    val title: String,
    val uploader: String,
    val durationSeconds: Long,
    val engineLabel: String,
    val isLive: Boolean,
    val availableResolutions: List<Int>,
    val options: List<QualityOption>
)

data class DownloadTask(
    val id: String = UUID.randomUUID().toString().take(8),
    val url: String,
    val title: String,
    val qualityLabel: String,
    val formatSelector: String,
    val ext: String,
    val useAria2: Boolean,
    val downloadSubtitles: Boolean,
    val allowPlaylist: Boolean,
    val extractAudioMp3: Boolean,
    val cookiesFilePath: String?,
    val isDirectHttp: Boolean,
    val headers: Map<String, String> = emptyMap(),
    val status: JobStatus = JobStatus.QUEUED,
    val progress: Float = 0f,
    val stageText: String = "Queued",
    val savedPath: String? = null,
    val error: String? = null
)

data class EngineSettings(
    val useAria2: Boolean = true,
    val downloadSubtitles: Boolean = false,
    val allowPlaylists: Boolean = false,
    val aria2Connections: Int = 4,
    val cookiesFilePath: String? = null
)
