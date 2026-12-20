package com.streamvault.app

import android.content.Context
import com.yausername.youtubedl_android.YoutubeDL
import com.yausername.youtubedl_android.YoutubeDLRequest
import com.yausername.youtubedl_android.mapper.VideoFormat
import com.yausername.youtubedl_android.mapper.VideoInfo
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.net.URLDecoder
import java.util.Locale
import java.util.regex.Pattern

/**
 * Real multi-strategy media extractor for Android:
 * 1. yt-dlp (via bundled Python + FFmpeg + aria2c) for genuine format/quality inspection
 * 2. Webpage HTML sniffer fallback for embedded .m3u8 / .mpd / .mp4 / .webm streams
 * 3. Direct HTTP HEAD/GET probe for raw media links
 */
object EngineRepository {

    private const val BROWSER_UA =
        "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36"

    private val DIRECT_MEDIA_EXTS = setOf("mp4", "webm", "mkv", "mov", "avi", "mp3", "m4a", "opus", "ogg", "flac", "wav")
    private val MANIFEST_EXTS = setOf("m3u8", "mpd")

    suspend fun analyzeUrl(
        rawUrl: String,
        settings: EngineSettings
    ): MediaAnalysis = withContext(Dispatchers.IO) {
        val cleanUrl = validateUrl(rawUrl)
        val ext = extractExtension(cleanUrl)

        // Direct binary media file bypasses extractor overhead
        if (ext in DIRECT_MEDIA_EXTS) {
            return@withContext probeDirectOrSniff(cleanUrl, settings, fallbackError = null)
        }

        var primaryError: Throwable? = null
        if (StreamVaultApp.ytdlpReady) {
            try {
                val request = YoutubeDLRequest(cleanUrl).apply {
                    addOption("--no-warnings")
                    addOption("--skip-download")
                    if (!settings.allowPlaylists) addOption("--no-playlist")
                    if (!settings.cookiesFilePath.isNullOrBlank()) {
                        addOption("--cookies", settings.cookiesFilePath)
                    }
                }
                val info = YoutubeDL.getInstance().getInfo(request)
                return@withContext buildAnalysisFromVideoInfo(cleanUrl, info)
            } catch (t: Throwable) {
                primaryError = t
            }
        } else {
            primaryError = IllegalStateException(
                StreamVaultApp.initError ?: "Embedded yt-dlp engine is still initializing."
            )
        }

        // Fallback: direct media probe or webpage HTML sniffer
        if (ext in MANIFEST_EXTS) {
            return@withContext MediaAnalysis(
                sourceUrl = cleanUrl,
                title = filenameFromUrl(cleanUrl),
                uploader = hostOf(cleanUrl),
                durationSeconds = 0,
                engineLabel = "FFmpeg HLS/DASH",
                isLive = true,
                availableResolutions = emptyList(),
                options = listOf(
                    QualityOption(
                        id = "manifest_best",
                        label = "Best Stream Quality",
                        specs = "${ext.uppercase(Locale.US)} manifest · FFmpeg remux",
                        formatSelector = "best",
                        ext = "mp4",
                        directUrl = cleanUrl,
                        headers = mapOf("User-Agent" to BROWSER_UA)
                    )
                )
            )
        }

        return@withContext probeDirectOrSniff(cleanUrl, settings, fallbackError = primaryError)
    }

    suspend fun updateYtdlp(context: Context): String = withContext(Dispatchers.IO) {
        val status = YoutubeDL.getInstance().updateYoutubeDL(context, YoutubeDL.UpdateChannel.STABLE)
        when (status) {
            YoutubeDL.UpdateStatus.DONE -> "yt-dlp updated successfully."
            YoutubeDL.UpdateStatus.ALREADY_UP_TO_DATE -> "yt-dlp is already up to date."
            else -> "Update check finished."
        }
    }

    private fun buildAnalysisFromVideoInfo(url: String, info: VideoInfo): MediaAnalysis {
        val formats = (info.formats ?: emptyList()).filter { f ->
            val protocol = (f.protocol ?: "").lowercase(Locale.US)
            val fExt = (f.ext ?: "").lowercase(Locale.US)
            fExt != "mhtml" && protocol != "mhtml"
        }

        val duration = info.duration.toLong().coerceAtLeast(0L)
        val hasAudioFormats = formats.any { hasAudio(it) }
        val videoByHeight = linkedMapOf<Int, VideoFormat>()
        val muxedByHeight = linkedMapOf<Int, VideoFormat>()

        for (fmt in formats) {
            val h = fmt.height
            if (h <= 0 || !hasVideo(fmt)) continue
            if (hasAudio(fmt)) {
                val prev = muxedByHeight[h]
                if (prev == null || fmt.tbr > prev.tbr) muxedByHeight[h] = fmt
            } else {
                val prev = videoByHeight[h]
                if (prev == null || fmt.tbr > prev.tbr) videoByHeight[h] = fmt
            }
        }

        val bestAudio = formats
            .filter { !hasVideo(it) && hasAudio(it) }
            .maxByOrNull { it.abr }

        val heights = (videoByHeight.keys + muxedByHeight.keys).distinct().sortedDescending()
        val options = mutableListOf<QualityOption>()

        val topHeight = heights.firstOrNull()
        if (topHeight != null) {
            val label = if (topHeight >= 2160) "Best Available (${topHeight}p 4K)" else "Best Available (${topHeight}p)"
            options += QualityOption(
                id = "best",
                label = label,
                specs = "Highest genuine source stream · FFmpeg merge",
                formatSelector = if (StreamVaultApp.ffmpegReady) "bv*+ba/b" else "b",
                ext = "mp4",
                resolutionP = topHeight,
                needsMerge = StreamVaultApp.ffmpegReady
            )
        }

        for (h in heights) {
            val muxed = muxedByHeight[h]
            val videoOnly = videoByHeight[h]
            val canMerge = StreamVaultApp.ffmpegReady && videoOnly != null && bestAudio != null
            val chosen = if (canMerge) videoOnly else (muxed ?: videoOnly) ?: continue
            val isMerge = canMerge
            val codecParts = listOfNotNull(
                shortCodec(chosen.vcodec),
                if (isMerge) shortCodec(bestAudio?.acodec) else shortCodec(chosen.acodec)
            ).joinToString(" + ")

            val estBytes = if (isMerge) {
                val vBytes = formatBytes(chosen)
                val aBytes = bestAudio?.let { formatBytes(it) } ?: 0L
                if (vBytes > 0) vBytes + aBytes else null
            } else {
                formatBytes(chosen).takeIf { it > 0 }
            }

            val specParts = buildList {
                if (chosen.width > 0 && chosen.height > 0) add("${chosen.width}x${chosen.height}")
                if (chosen.fps > 0) add("${chosen.fps} fps")
                if (codecParts.isNotBlank()) add(codecParts)
                if (isMerge) add("FFmpeg merge")
            }

            val selector = when {
                isMerge -> "${chosen.formatId}+${bestAudio!!.formatId}/bv*[height<=$h]+ba/b[height<=$h]"
                muxed != null -> "${muxed.formatId}/b[height<=$h]"
                else -> "bv*[height<=$h]+ba/b[height<=$h]"
            }

            val label = when {
                h >= 2160 -> "${h}p (4K)"
                h >= 1440 -> "${h}p (2K)"
                else -> "${h}p"
            }

            options += QualityOption(
                id = "res_$h",
                label = label,
                specs = specParts.joinToString(" · "),
                formatSelector = selector,
                ext = if (isMerge) "mp4" else (chosen.ext ?: "mp4"),
                resolutionP = h,
                estimatedBytes = estBytes,
                needsMerge = isMerge
            )
        }

        if (hasAudioFormats || options.isEmpty()) {
            options += QualityOption(
                id = "audio_original",
                label = "Audio Only (Original)",
                specs = listOfNotNull(shortCodec(bestAudio?.acodec) ?: "Source audio", (bestAudio?.ext ?: "m4a").uppercase(Locale.US)).joinToString(" · "),
                formatSelector = bestAudio?.formatId ?: "ba/b",
                ext = bestAudio?.ext ?: "m4a",
                estimatedBytes = bestAudio?.let { formatBytes(it).takeIf { b -> b > 0 } }
            )
            if (StreamVaultApp.ffmpegReady) {
                options += QualityOption(
                    id = "audio_mp3",
                    label = "Audio Only (MP3)",
                    specs = "FFmpeg audio extraction · 192 kbps MP3",
                    formatSelector = "ba/b",
                    ext = "mp3",
                    extractAudioMp3 = true
                )
            }
        }

        return MediaAnalysis(
            sourceUrl = info.webpageUrl ?: url,
            title = info.title?.takeIf { it.isNotBlank() } ?: filenameFromUrl(url),
            uploader = info.uploader?.takeIf { it.isNotBlank() } ?: (info.extractorKey ?: hostOf(url)),
            durationSeconds = duration,
            engineLabel = "yt-dlp · ${info.extractorKey ?: "Video"}",
            isLive = false,
            availableResolutions = heights,
            options = options
        )
    }

    private fun probeDirectOrSniff(
        urlStr: String,
        settings: EngineSettings,
        fallbackError: Throwable?
    ): MediaAnalysis {
        val conn = (URL(urlStr).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            instanceFollowRedirects = true
            connectTimeout = 10_000
            readTimeout = 12_000
            setRequestProperty("User-Agent", BROWSER_UA)
        }
        try {
            val contentType = (conn.contentType ?: "").lowercase(Locale.US)
            val contentLen = conn.contentLengthLong.takeIf { it > 0 }

            if (contentType.startsWith("video/") || contentType.startsWith("audio/") || contentType == "application/octet-stream") {
                val ext = guessExtension(urlStr, contentType)
                val name = filenameFromUrl(urlStr)
                return MediaAnalysis(
                    sourceUrl = urlStr,
                    title = name,
                    uploader = hostOf(urlStr),
                    durationSeconds = 0,
                    engineLabel = if (settings.useAria2 && StreamVaultApp.aria2Ready) "Direct HTTP · aria2c" else "Direct HTTP",
                    isLive = false,
                    availableResolutions = emptyList(),
                    options = listOf(
                        QualityOption(
                            id = "direct_original",
                            label = "Direct File ($name)",
                            specs = "$contentType · ${ext.uppercase(Locale.US)}",
                            formatSelector = "direct",
                            ext = ext,
                            estimatedBytes = contentLen,
                            directUrl = urlStr,
                            headers = mapOf("User-Agent" to BROWSER_UA),
                            isDirectHttp = true
                        )
                    )
                )
            }

            if (contentType.contains("text/html") || contentType.contains("application/xhtml")) {
                val html = BufferedReader(InputStreamReader(conn.inputStream)).use { reader ->
                    val sb = StringBuilder()
                    val buf = CharArray(8192)
                    var total = 0
                    while (total < 1_000_000) {
                        val n = reader.read(buf)
                        if (n <= 0) break
                        sb.append(buf, 0, n)
                        total += n
                    }
                    sb.toString()
                }
                val sniffed = sniffMediaFromHtml(html, urlStr)
                if (sniffed.options.isNotEmpty()) {
                    return sniffed
                }
            }
        } catch (t: Throwable) {
            if (fallbackError != null) {
                throw IllegalStateException(
                    cleanErrorMessage(fallbackError),
                    fallbackError
                )
            }
            throw IllegalStateException(cleanErrorMessage(t), t)
        } finally {
            conn.disconnect()
        }

        if (fallbackError != null) {
            throw IllegalStateException(cleanErrorMessage(fallbackError), fallbackError)
        }
        throw IllegalStateException("No downloadable video or audio stream found on this page.")
    }

    private fun sniffMediaFromHtml(rawHtml: String, pageUrl: String): MediaAnalysis {
        val decoded = rawHtml
            .replace("\\/", "/")
            .replace("\\u0026", "&")
            .replace("\\x26", "&")
            .replace("\\u003a", ":")
            .replace("\\x3a", ":")
            .replace("\\x2f", "/")
            .replace("&amp;", "&")

        val titlePattern = Pattern.compile(
            "<meta[^>]+property=[\"']og:title[\"'][^>]+content=[\"']([^\"']+)[\"']",
            Pattern.CASE_INSENSITIVE
        )
        val fallbackTitle = Pattern.compile("<title[^>]*>(.*?)</title>", Pattern.CASE_INSENSITIVE or Pattern.DOTALL)
        val titleMatcher = titlePattern.matcher(decoded)
        val title = when {
            titleMatcher.find() -> titleMatcher.group(1)?.trim().orEmpty()
            else -> {
                val m2 = fallbackTitle.matcher(decoded)
                if (m2.find()) m2.group(1)?.replace(Regex("\\s+"), " ")?.trim().orEmpty() else hostOf(pageUrl)
            }
        }.ifBlank { "Webpage Media" }

        val mediaRegex = Regex(
            """https?://[^\s"'<>\\]+?\.(?:m3u8|mpd|mp4|webm|mkv|m4a|mp3)(?:\?[^\s"'<>\\]*)?""",
            RegexOption.IGNORE_CASE
        )
        val pctRegex = Regex(
            """https%3A%2F%2F[^\s"'<>\\]+?\.(?:m3u8|mpd|mp4|webm)(?:%3F[^\s"'<>\\]*)?""",
            RegexOption.IGNORE_CASE
        )

        val foundUrls = linkedSetOf<String>()
        mediaRegex.findAll(decoded).forEach { foundUrls += it.value }
        pctRegex.findAll(rawHtml).forEach {
            runCatching { URLDecoder.decode(it.value, "UTF-8") }.getOrNull()?.let { u ->
                foundUrls += u
            }
        }

        val options = foundUrls.take(10).mapIndexed { idx, mediaUrl ->
            val ext = extractExtension(mediaUrl)
            val isManifest = ext in MANIFEST_EXTS
            QualityOption(
                id = "sniff_$idx",
                label = if (isManifest) "Embedded Stream #${idx + 1} (${ext.uppercase(Locale.US)})" else "Embedded Video #${idx + 1} (${ext.uppercase(Locale.US)})",
                specs = "Extracted from webpage · ${hostOf(mediaUrl)}",
                formatSelector = if (isManifest) "best" else "direct",
                ext = if (isManifest) "mp4" else ext.ifBlank { "mp4" },
                directUrl = mediaUrl,
                headers = mapOf(
                    "Referer" to pageUrl,
                    "User-Agent" to BROWSER_UA
                ),
                isDirectHttp = !isManifest
            )
        }

        return MediaAnalysis(
            sourceUrl = pageUrl,
            title = title,
            uploader = hostOf(pageUrl),
            durationSeconds = 0,
            engineLabel = "Webpage Sniffer",
            isLive = options.any { !it.isDirectHttp },
            availableResolutions = emptyList(),
            options = options
        )
    }

    private fun hasVideo(fmt: VideoFormat): Boolean =
        !fmt.vcodec.isNullOrBlank() && fmt.vcodec != "none" && fmt.vcodec != "images"

    private fun hasAudio(fmt: VideoFormat): Boolean =
        !fmt.acodec.isNullOrBlank() && fmt.acodec != "none"

    private fun shortCodec(codec: String?): String? {
        if (codec.isNullOrBlank() || codec == "none") return null
        val lower = codec.lowercase(Locale.US)
        return when {
            lower.startsWith("av01") -> "AV1"
            lower.startsWith("vp9") || lower.startsWith("vp09") -> "VP9"
            lower.startsWith("avc") || lower.startsWith("h264") -> "H.264"
            lower.startsWith("hev") || lower.startsWith("hvc") -> "HEVC"
            lower.startsWith("mp4a") -> "AAC"
            lower.contains("opus") -> "Opus"
            else -> codec.substringBefore('.').uppercase(Locale.US)
        }
    }

    private fun formatBytes(fmt: VideoFormat): Long =
        if (fmt.fileSize > 0) fmt.fileSize else fmt.fileSizeApproximate

    private fun validateUrl(raw: String): String {
        val trimmed = raw.trim()
        val uri = runCatching { URI(trimmed) }.getOrNull()
            ?: throw IllegalArgumentException("Enter a valid http:// or https:// URL.")
        val scheme = uri.scheme?.lowercase(Locale.US)
        if (scheme != "http" && scheme != "https") {
            throw IllegalArgumentException("Only http:// and https:// URLs are supported.")
        }
        if (uri.host.isNullOrBlank()) {
            throw IllegalArgumentException("URL is missing a host name.")
        }
        return trimmed
    }

    private fun extractExtension(url: String): String =
        url.substringBefore('?').substringBefore('#').substringAfterLast('.', "").lowercase(Locale.US)

    private fun guessExtension(url: String, contentType: String): String {
        val fromUrl = extractExtension(url)
        if (fromUrl in DIRECT_MEDIA_EXTS) return fromUrl
        return when {
            contentType.contains("webm") -> "webm"
            contentType.contains("mpeg") -> "mp3"
            contentType.contains("mp4") -> "mp4"
            else -> "bin"
        }
    }

    private fun filenameFromUrl(url: String): String {
        val raw = url.substringBefore('?').substringBefore('#').substringAfterLast('/')
        return raw.ifBlank { "streamvault_media" }
    }

    private fun hostOf(url: String): String =
        runCatching { URI(url).host.orEmpty() }.getOrDefault("Source")

    private fun cleanErrorMessage(t: Throwable): String {
        val msg = (t.message ?: t.javaClass.simpleName)
            .lines()
            .lastOrNull { it.isNotBlank() }
            ?.removePrefix("ERROR:")
            ?.trim()
            .orEmpty()
        return msg.ifBlank { "Extraction failed. Check the link and try again." }.take(280)
    }
}
