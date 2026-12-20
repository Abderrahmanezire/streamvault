package com.streamvault.app

import android.Manifest
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.LayoutInflater
import android.view.View
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.google.android.material.button.MaterialButton
import com.google.android.material.card.MaterialCardView
import com.streamvault.app.databinding.ActivityMainBinding
import kotlinx.coroutines.launch
import java.io.File
import java.io.FileOutputStream

class MainActivity : AppCompatActivity() {

    private lateinit var binding: ActivityMainBinding
    private var currentAnalysis: MediaAnalysis? = null
    private var selectedOption: QualityOption? = null
    private var cookiesPath: String? = null

    private val notificationPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { /* optional notification permission */ }

    private val cookiesPicker = registerForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri: Uri? ->
        if (uri != null) {
            copyCookiesToCache(uri)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        requestRuntimePermissions()
        bindUi()
        observeQueue()
        refreshEngineBadge()
        handleIncomingIntent(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIncomingIntent(intent)
    }

    private fun requestRuntimePermissions() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED
            ) {
                notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
    }

    private fun bindUi() {
        binding.pasteBtn.setOnClickListener {
            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
            val clip = cm?.primaryClip?.getItemAt(0)?.text?.toString()?.trim()
            if (!clip.isNullOrBlank()) {
                binding.urlInput.setText(clip)
            } else {
                Toast.makeText(this, "Clipboard is empty", Toast.LENGTH_SHORT).show()
            }
        }

        binding.analyzeBtn.setOnClickListener {
            val url = binding.urlInput.text?.toString().orEmpty().trim()
            if (url.isBlank()) {
                binding.feedbackText.text = "Paste a URL before analyzing."
                return@setOnClickListener
            }
            analyzeUrl(url)
        }

        binding.downloadBtn.setOnClickListener {
            val analysis = currentAnalysis ?: return@setOnClickListener
            val option = selectedOption ?: return@setOnClickListener
            val task = DownloadTask(
                url = option.directUrl ?: analysis.sourceUrl,
                title = analysis.title,
                qualityLabel = option.label,
                formatSelector = option.formatSelector,
                ext = option.ext,
                useAria2 = binding.aria2Switch.isChecked,
                downloadSubtitles = binding.subtitlesSwitch.isChecked,
                allowPlaylist = binding.playlistSwitch.isChecked,
                extractAudioMp3 = option.extractAudioMp3,
                cookiesFilePath = cookiesPath,
                isDirectHttp = option.isDirectHttp,
                headers = option.headers
            )
            DownloadService.enqueue(this, task)
            Toast.makeText(this, "Queued: ${option.label}", Toast.LENGTH_SHORT).show()
        }

        binding.cookiesBtn.setOnClickListener {
            cookiesPicker.launch(arrayOf("text/plain", "*/*"))
        }

        binding.updateEngineBtn.setOnClickListener {
            binding.updateEngineBtn.isEnabled = false
            binding.feedbackText.text = "Checking yt-dlp updates..."
            lifecycleScope.launch {
                val msg = runCatching { EngineRepository.updateYtdlp(this@MainActivity) }
                    .getOrElse { "Update failed: ${it.message}" }
                binding.feedbackText.text = msg
                binding.updateEngineBtn.isEnabled = true
            }
        }

        binding.openTermuxBtn.setOnClickListener {
            val intent = Intent(Intent.ACTION_VIEW, Uri.parse("http://127.0.0.1:5050"))
            runCatching { startActivity(intent) }.onFailure {
                Toast.makeText(this, "Start start_android.sh in Termux first", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun handleIncomingIntent(intent: Intent?) {
        if (intent?.action != Intent.ACTION_SEND || intent.type != "text/plain") return
        val sharedText = intent.getStringExtra(Intent.EXTRA_TEXT).orEmpty()
        val match = Regex("""https?://\S+""").find(sharedText)?.value ?: return
        binding.urlInput.setText(match)
        analyzeUrl(match)
    }

    private fun analyzeUrl(url: String) {
        val settings = EngineSettings(
            useAria2 = binding.aria2Switch.isChecked,
            downloadSubtitles = binding.subtitlesSwitch.isChecked,
            allowPlaylists = binding.playlistSwitch.isChecked,
            cookiesFilePath = cookiesPath
        )
        binding.analyzeBtn.isEnabled = false
        binding.analyzeBtn.text = "Analyzing..."
        binding.feedbackText.text = "Inspecting available streams..."

        lifecycleScope.launch {
            runCatching { EngineRepository.analyzeUrl(url, settings) }
                .onSuccess { analysis ->
                    currentAnalysis = analysis
                    selectedOption = analysis.options.firstOrNull()
                    binding.feedbackText.text = ""
                    renderAnalysis(analysis)
                }
                .onFailure { err ->
                    binding.feedbackText.text = err.message ?: "Failed to analyze URL."
                }
            binding.analyzeBtn.isEnabled = true
            binding.analyzeBtn.text = "Analyze URL"
        }
    }

    private fun renderAnalysis(analysis: MediaAnalysis) {
        binding.resultsCard.visibility = View.VISIBLE
        binding.videoTitle.text = analysis.title
        binding.videoMeta.text = listOfNotNull(
            analysis.engineLabel,
            analysis.uploader.takeIf { it.isNotBlank() },
            if (analysis.availableResolutions.isNotEmpty()) {
                analysis.availableResolutions.joinToString(" / ") { "${it}p" }
            } else null
        ).joinToString(" · ")

        binding.qualityContainer.removeAllViews()
        val inflater = LayoutInflater.from(this)
        for (option in analysis.options) {
            val row = inflater.inflate(R.layout.item_quality_option, binding.qualityContainer, false)
            val card = row.findViewById<MaterialCardView>(R.id.optionCard)
            val title = row.findViewById<TextView>(R.id.optionTitle)
            val specs = row.findViewById<TextView>(R.id.optionSpecs)
            val size = row.findViewById<TextView>(R.id.optionSize)

            title.text = option.label
            specs.text = option.specs
            size.text = option.estimatedBytes?.let { formatBytes(it) } ?: option.ext.uppercase()

            val active = option.id == selectedOption?.id
            card.strokeColor = ContextCompat.getColor(
                this,
                if (active) R.color.accent else R.color.border_subtle
            )
            card.setOnClickListener {
                selectedOption = option
                renderAnalysis(analysis)
            }
            binding.qualityContainer.addView(row)
        }

        binding.downloadBtn.isEnabled = selectedOption != null
        binding.downloadBtn.text = selectedOption?.let { "Download ${it.label}" } ?: "Download Selection"
    }

    private fun observeQueue() {
        lifecycleScope.launch {
            DownloadService.tasks.collect { tasks ->
                binding.queueContainer.removeAllViews()
                binding.emptyQueueText.visibility = if (tasks.isEmpty()) View.VISIBLE else View.GONE
                val inflater = LayoutInflater.from(this@MainActivity)
                for (task in tasks) {
                    val row = inflater.inflate(R.layout.item_download_task, binding.queueContainer, false)
                    row.findViewById<TextView>(R.id.taskTitle).text = task.title
                    row.findViewById<TextView>(R.id.taskMeta).text =
                        "${task.qualityLabel} · ${task.stageText}"
                    row.findViewById<ProgressBar>(R.id.taskProgress).progress = task.progress.toInt()
                    val errorView = row.findViewById<TextView>(R.id.taskError)
                    if (!task.error.isNullOrBlank()) {
                        errorView.visibility = View.VISIBLE
                        errorView.text = task.error
                    } else {
                        errorView.visibility = View.GONE
                    }
                    val cancelBtn = row.findViewById<MaterialButton>(R.id.taskCancelBtn)
                    if (task.status == JobStatus.DOWNLOADING || task.status == JobStatus.QUEUED) {
                        cancelBtn.visibility = View.VISIBLE
                        cancelBtn.setOnClickListener { DownloadService.cancel(this@MainActivity, task.id) }
                    } else {
                        cancelBtn.visibility = View.GONE
                    }
                    binding.queueContainer.addView(row)
                }
            }
        }
    }

    private fun copyCookiesToCache(uri: Uri) {
        runCatching {
            val dest = File(filesDir, "cookies.txt")
            contentResolver.openInputStream(uri)?.use { input ->
                FileOutputStream(dest).use { output -> input.copyTo(output) }
            }
            cookiesPath = dest.absolutePath
            binding.cookiesBtn.text = "Cookies Loaded"
            Toast.makeText(this, "cookies.txt imported", Toast.LENGTH_SHORT).show()
        }.onFailure {
            Toast.makeText(this, "Unable to read cookies file", Toast.LENGTH_SHORT).show()
        }
    }

    private fun refreshEngineBadge() {
        val parts = listOfNotNull(
            if (StreamVaultApp.ytdlpReady) "yt-dlp" else null,
            if (StreamVaultApp.ffmpegReady) "FFmpeg" else null,
            if (StreamVaultApp.aria2Ready) "aria2c" else null,
            "HTTP"
        )
        binding.engineStatus.text = "Ready: ${parts.joinToString(" · ")}"
    }

    private fun formatBytes(bytes: Long): String {
        val units = arrayOf("B", "KB", "MB", "GB")
        var v = bytes.toDouble()
        var idx = 0
        while (v >= 1024 && idx < units.lastIndex) {
            v /= 1024
            idx++
        }
        return if (idx == 0) "${v.toInt()} B" else String.format("%.1f %s", v, units[idx])
    }
}
