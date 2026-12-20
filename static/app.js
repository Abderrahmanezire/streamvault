(() => {
  "use strict";

  const state = {
    status: null,
    config: null,
    tools: [],
    video: null,
    selectedQualityId: null,
    selectedItemIndices: new Set(),
    jobs: new Map(),
    history: [],
    eventSource: null,
    pendingConfirmPkg: null,
  };

  const dom = {
    statusDot: document.getElementById("status-dot"),
    statusText: document.getElementById("status-text"),
    ffmpegWarning: document.getElementById("ffmpeg-warning"),
    analyzeForm: document.getElementById("analyze-form"),
    urlInput: document.getElementById("video-url-input"),
    pasteBtn: document.getElementById("paste-url-btn"),
    analyzeBtn: document.getElementById("analyze-btn"),
    engineOverrideSelect: document.getElementById("engine-override-select"),
    playlistToggleCheckbox: document.getElementById("playlist-toggle-checkbox"),
    urlFeedback: document.getElementById("url-feedback"),
    emptyAnalysisState: document.getElementById("empty-analysis-state"),
    standbyDestinationText: document.getElementById("standby-destination-text"),
    analysisResults: document.getElementById("analysis-results"),
    thumbnail: document.getElementById("video-thumbnail"),
    thumbnailFallback: document.getElementById("thumbnail-fallback"),
    durationBadge: document.getElementById("video-duration-badge"),
    videoTitle: document.getElementById("video-title"),
    videoMetaLine: document.getElementById("video-meta-line"),
    detectedEngineText: document.getElementById("detected-engine-text"),
    resolutionsText: document.getElementById("available-resolutions-text"),
    subtitlesSpecRow: document.getElementById("subtitles-spec-row"),
    subtitlesSummaryText: document.getElementById("subtitles-summary-text"),
    toggleRawBtn: document.getElementById("toggle-raw-formats-btn"),
    rawFormatCount: document.getElementById("raw-format-count"),
    rawFormatsWrap: document.getElementById("raw-formats-wrap"),
    rawFormatsTbody: document.getElementById("raw-formats-tbody"),
    qualityList: document.getElementById("quality-list"),
    collectionPanel: document.getElementById("collection-panel"),
    collectionCountLabel: document.getElementById("collection-count-label"),
    collectionItemsList: document.getElementById("collection-items-list"),
    selectAllItemsBtn: document.getElementById("select-all-items-btn"),
    clearItemsBtn: document.getElementById("clear-items-btn"),
    selectedQualitySummary: document.getElementById("selected-quality-summary"),
    downloadBackendSelect: document.getElementById("download-backend-select"),
    downloadDestinationText: document.getElementById("download-destination-text"),
    startDownloadBtn: document.getElementById("start-download-btn"),
    activeDownloadsList: document.getElementById("active-downloads-list"),
    historyTbody: document.getElementById("history-tbody"),
    clearHistoryBtn: document.getElementById("clear-history-btn"),
    toggleSettingsBtn: document.getElementById("toggle-settings-btn"),
    closeSettingsBtn: document.getElementById("close-settings-btn"),
    cancelSettingsBtn: document.getElementById("cancel-settings-btn"),
    settingsDrawer: document.getElementById("settings-drawer"),
    settingsForm: document.getElementById("settings-form"),
    settingDownloadDir: document.getElementById("setting-download-dir"),
    settingFragments: document.getElementById("setting-fragments"),
    settingJobs: document.getElementById("setting-jobs"),
    settingContainer: document.getElementById("setting-container"),
    settingPreferredEngine: document.getElementById("setting-preferred-engine"),
    settingPreferredDownloader: document.getElementById("setting-preferred-downloader"),
    settingAria2Connections: document.getElementById("setting-aria2-connections"),
    settingAria2Split: document.getElementById("setting-aria2-split"),
    settingCookiesBrowser: document.getElementById("setting-cookies-browser"),
    settingCookiesFile: document.getElementById("setting-cookies-file"),
    settingAllowPlaylists: document.getElementById("setting-allow-playlists"),
    settingDownloadSubtitles: document.getElementById("setting-download-subtitles"),
    toggleToolPathsBtn: document.getElementById("toggle-tool-paths-btn"),
    toolPathsGrid: document.getElementById("tool-paths-grid"),
    toolPathFfmpeg: document.getElementById("tool-path-ffmpeg"),
    toolPathAria2c: document.getElementById("tool-path-aria2c"),
    toolPathDeno: document.getElementById("tool-path-deno"),
    toolPathStreamlink: document.getElementById("tool-path-streamlink"),
    toolPathGalleryDl: document.getElementById("tool-path-gallery-dl"),
    toolPathYtdlp: document.getElementById("tool-path-yt-dlp"),
    settingsFeedback: document.getElementById("settings-feedback"),
    refreshDepsBtn: document.getElementById("refresh-deps-btn"),
    depsTbody: document.getElementById("deps-tbody"),
    depsFeedback: document.getElementById("deps-feedback"),
  };

  function formatBytes(bytes, isApprox = false) {
    if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes <= 0) {
      return "Unknown size";
    }
    const units = ["B", "KB", "MB", "GB", "TB"];
    let value = bytes;
    let idx = 0;
    while (value >= 1024 && idx < units.length - 1) {
      value /= 1024;
      idx += 1;
    }
    const formatted = value >= 100 || idx === 0 ? value.toFixed(0) : value.toFixed(1);
    return `${isApprox ? "~" : ""}${formatted} ${units[idx]}`;
  }

  function formatDuration(totalSeconds) {
    if (typeof totalSeconds !== "number" || !Number.isFinite(totalSeconds) || totalSeconds <= 0) {
      return "Live / Collection";
    }
    const hrs = Math.floor(totalSeconds / 3600);
    const mins = Math.floor((totalSeconds % 3600) / 60);
    const secs = Math.floor(totalSeconds % 60);
    if (hrs > 0) {
      return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
    }
    return `${mins}:${String(secs).padStart(2, "0")}`;
  }

  function formatEta(seconds) {
    if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) {
      return "--:--";
    }
    const mins = Math.floor(seconds / 60);
    const secs = Math.floor(seconds % 60);
    return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }

  function validateClientUrl(raw) {
    const trimmed = (raw || "").trim();
    if (!trimmed) {
      return "Please paste a media URL before analyzing.";
    }
    try {
      const parsed = new URL(trimmed);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
        return "Only http:// and https:// URLs are supported.";
      }
    } catch {
      return "Enter a complete URL starting with http:// or https://.";
    }
    return null;
  }

  function setUrlFeedback(message, isInfo = false) {
    dom.urlFeedback.textContent = message || "";
    dom.urlFeedback.classList.toggle("info", Boolean(isInfo));
  }

  function updateConnectionBanner(connected, detail) {
    dom.statusDot.classList.remove("connected", "error");
    if (connected) {
      dom.statusDot.classList.add("connected");
    } else {
      dom.statusDot.classList.add("error");
    }
    dom.statusText.textContent = detail;
  }

  function syncDestinationLabels(dir) {
    dom.downloadDestinationText.textContent = dir || "";
    dom.standbyDestinationText.textContent = dir || "";
  }

  async function fetchJson(url, options = {}) {
    const response = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.error || `Request failed (${response.status})`);
    }
    return data;
  }

  async function loadStatus() {
    try {
      const data = await fetchJson("/api/status");
      state.status = data;
      state.config = data.config;
      state.tools = Array.isArray(data.tools) ? data.tools : [];
      syncDestinationLabels(data.config.download_dir);
      dom.ffmpegWarning.classList.toggle("hidden", Boolean(data.ffmpeg_available));

      if (data.config.preferred_engine) {
        dom.engineOverrideSelect.value = data.config.preferred_engine;
      }
      dom.playlistToggleCheckbox.checked = Boolean(data.config.allow_playlists);

      const enginesReady = [
        data.ytdlp_available ? `yt-dlp ${data.ytdlp_version}` : null,
        data.streamlink_available ? "Streamlink" : null,
        data.gallerydl_available ? "gallery-dl" : null,
        data.aria2_available ? "aria2" : null,
        data.ffmpeg_available ? "FFmpeg" : null,
      ]
        .filter(Boolean)
        .join(" · ");

      updateConnectionBanner(true, `Connected · ${enginesReady || "Native HTTP ready"}`);
      renderDependenciesTable();
    } catch {
      updateConnectionBanner(false, "Disconnected from local server");
    }
  }

  async function loadDependencies() {
    try {
      const data = await fetchJson("/api/dependencies");
      state.tools = Array.isArray(data.tools) ? data.tools : [];
      renderDependenciesTable();
    } catch (err) {
      dom.depsFeedback.textContent = err.message || "Unable to inspect dependencies.";
    }
  }

  function renderDependenciesTable() {
    dom.depsTbody.replaceChildren();
    if (!state.tools || state.tools.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 5;
      td.className = "empty-table-cell";
      td.textContent = "No dependency metadata available.";
      tr.appendChild(td);
      dom.depsTbody.appendChild(tr);
      return;
    }

    state.tools.forEach((tool) => {
      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      tdName.textContent = tool.name;

      const tdStatus = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = `status-label ${tool.installed ? "ready" : "missing"}`;
      badge.textContent = tool.installed ? "Ready" : "Missing";
      tdStatus.appendChild(badge);

      const tdVer = document.createElement("td");
      tdVer.className = "mono";
      tdVer.textContent = tool.version || "—";

      const tdGuide = document.createElement("td");
      const desc = document.createElement("div");
      desc.textContent = tool.required_for;
      tdGuide.appendChild(desc);

      if (!tool.installed && tool.install_hint) {
        const hintCmd = document.createElement("code");
        hintCmd.className = "deps-hint-cmd";
        hintCmd.textContent = `${tool.install_hint.windows}  |  ${tool.install_hint.macos}`;
        tdGuide.appendChild(hintCmd);
      } else if (tool.path) {
        const pathEl = document.createElement("code");
        pathEl.className = "deps-hint-cmd truncate";
        pathEl.style.maxWidth = "340px";
        pathEl.textContent = tool.path;
        tdGuide.appendChild(pathEl);
      }

      const tdAction = document.createElement("td");
      tdAction.className = "num";
      if (tool.pip_installable) {
        const isConfirming = state.pendingConfirmPkg === tool.id;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = isConfirming ? "btn btn-primary btn-sm" : "btn btn-ghost btn-sm";
        btn.textContent = isConfirming
          ? "Confirm pip install"
          : tool.installed
            ? "Upgrade"
            : "Install";
        btn.addEventListener("click", () => handleInstallToolClick(tool.id));
        tdAction.appendChild(btn);
      } else {
        tdAction.textContent = tool.installed ? "System" : "Manual";
      }

      tr.append(tdName, tdStatus, tdVer, tdGuide, tdAction);
      dom.depsTbody.appendChild(tr);
    });
  }

  async function handleInstallToolClick(packageId) {
    if (state.pendingConfirmPkg !== packageId) {
      state.pendingConfirmPkg = packageId;
      dom.depsFeedback.textContent = `Click "Confirm pip install" to run pip install --upgrade ${packageId} in your local Python environment.`;
      renderDependenciesTable();
      return;
    }

    state.pendingConfirmPkg = null;
    dom.depsFeedback.textContent = `Installing ${packageId} via pip...`;
    renderDependenciesTable();

    try {
      const data = await fetchJson("/api/dependencies/install", {
        method: "POST",
        body: JSON.stringify({ package: packageId, consent: true }),
      });
      if (data.dependencies && Array.isArray(data.dependencies.tools)) {
        state.tools = data.dependencies.tools;
      }
      dom.depsFeedback.textContent = data.ok
        ? `Successfully updated ${packageId}. Restart StreamVault if yt-dlp was loaded in memory.`
        : data.error || `Failed to install ${packageId}.`;
      renderDependenciesTable();
      loadStatus();
    } catch (err) {
      dom.depsFeedback.textContent = err.message || `Failed to install ${packageId}.`;
    }
  }

  async function loadHistory() {
    try {
      const data = await fetchJson("/api/history");
      state.history = Array.isArray(data.history) ? data.history : [];
      renderHistory();
    } catch {
      // Keep workbench usable if history fails to parse
    }
  }

  function renderVideoAnalysis(video) {
    state.video = video;
    dom.emptyAnalysisState.classList.add("hidden");
    dom.analysisResults.classList.remove("hidden", "analysis-reveal");
    void dom.analysisResults.offsetWidth;
    dom.analysisResults.classList.add("analysis-reveal");

    if (video.thumbnail) {
      dom.thumbnail.classList.remove("hidden");
      dom.thumbnailFallback.classList.add("hidden");
      dom.thumbnail.src = video.thumbnail;
    } else {
      dom.thumbnail.classList.add("hidden");
      dom.thumbnailFallback.classList.remove("hidden");
    }

    dom.durationBadge.textContent = video.is_live
      ? "LIVE"
      : formatDuration(video.duration_seconds);
    dom.videoTitle.textContent = video.title;

    dom.videoMetaLine.replaceChildren();
    const metaParts = [
      video.uploader,
      video.extractor,
      video.is_live ? "Live Stream" : formatDuration(video.duration_seconds),
      video.is_collection
        ? `${(video.items || []).length} items`
        : `${(video.raw_formats || []).length} streams`,
    ].filter(Boolean);

    metaParts.forEach((part, index) => {
      if (index > 0) {
        const sep = document.createElement("span");
        sep.setAttribute("aria-hidden", "true");
        sep.textContent = "·";
        dom.videoMetaLine.appendChild(sep);
      }
      const span = document.createElement("span");
      span.textContent = part;
      dom.videoMetaLine.appendChild(span);
    });

    dom.detectedEngineText.textContent = `${video.engine || "yt-dlp"} · ${video.detected_site || "Source"}`;

    if (video.available_resolutions && video.available_resolutions.length > 0) {
      dom.resolutionsText.textContent = video.available_resolutions.map((r) => `${r}p`).join(" · ");
    } else if (video.is_collection) {
      dom.resolutionsText.textContent = `${video.collection_type === "gallery" ? "Original gallery assets" : "Playlist presets"}`;
    } else if (video.extracted_from_webpage) {
      dom.resolutionsText.textContent = "Extracted webpage media";
    } else if (video.engine === "http") {
      dom.resolutionsText.textContent = "Direct binary/media file";
    } else {
      dom.resolutionsText.textContent = "Audio / Source";
    }

    const subs = Array.isArray(video.subtitles) ? video.subtitles : [];
    if (subs.length > 0) {
      dom.subtitlesSpecRow.classList.remove("hidden");
      dom.subtitlesSummaryText.textContent = subs
        .slice(0, 6)
        .map((s) => `${s.lang}${s.auto ? "*" : ""}`)
        .join(", ");
    } else {
      dom.subtitlesSpecRow.classList.add("hidden");
    }

    renderRawFormats(video.raw_formats || []);
    renderQualityOptions(video.quality_options || []);
    renderCollectionItems(video);
  }

  function renderCollectionItems(video) {
    const items = Array.isArray(video.items) ? video.items : [];
    if (!video.is_collection || items.length === 0) {
      dom.collectionPanel.classList.add("hidden");
      state.selectedItemIndices.clear();
      return;
    }

    dom.collectionPanel.classList.remove("hidden");
    dom.collectionCountLabel.textContent = `${video.collection_type === "gallery" ? "Gallery Assets" : "Playlist Entries"} (${items.length})`;
    state.selectedItemIndices = new Set(items.map((it) => it.index));

    dom.collectionItemsList.replaceChildren();
    items.forEach((item) => {
      const row = document.createElement("label");
      row.className = "collection-item-row";

      const left = document.createElement("span");
      left.className = "collection-item-left";

      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = true;
      checkbox.dataset.itemIndex = String(item.index);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked) {
          state.selectedItemIndices.add(item.index);
        } else {
          state.selectedItemIndices.delete(item.index);
        }
        updateSelectedQualityUI();
      });

      const title = document.createElement("span");
      title.className = "collection-item-title";
      title.textContent = `${item.index}. ${item.title || item.filename || "Item"}`;

      left.append(checkbox, title);

      const meta = document.createElement("span");
      meta.className = "collection-item-meta";
      if (item.duration_seconds) {
        meta.textContent = formatDuration(item.duration_seconds);
      } else if (item.width && item.height) {
        meta.textContent = `${item.width}x${item.height}`;
      } else if (item.ext) {
        meta.textContent = item.ext.toUpperCase();
      } else {
        meta.textContent = "";
      }

      row.append(left, meta);
      dom.collectionItemsList.appendChild(row);
    });
  }

  function renderRawFormats(formats) {
    dom.rawFormatCount.textContent = String(formats.length);
    dom.rawFormatsTbody.replaceChildren();

    formats.forEach((fmt) => {
      const tr = document.createElement("tr");

      const tdId = document.createElement("td");
      tdId.className = "mono";
      tdId.textContent = fmt.format_id;

      const tdType = document.createElement("td");
      tdType.textContent =
        fmt.stream_type === "muxed"
          ? "Video+Audio"
          : fmt.stream_type === "video_only"
            ? "Video"
            : fmt.stream_type === "audio_only"
              ? "Audio"
              : fmt.stream_type || "Stream";

      const tdRes = document.createElement("td");
      tdRes.className = "mono";
      tdRes.textContent = fmt.resolution_p ? `${fmt.resolution_p}p` : "—";

      const tdFps = document.createElement("td");
      tdFps.className = "mono";
      tdFps.textContent = fmt.fps ? String(fmt.fps) : "—";

      const tdCodecs = document.createElement("td");
      const codecs = [fmt.vcodec, fmt.acodec].filter(Boolean).join(" + ");
      tdCodecs.textContent = fmt.hdr ? `${codecs} (${fmt.hdr})` : codecs || fmt.ext;

      const tdBitrate = document.createElement("td");
      tdBitrate.className = "num";
      tdBitrate.textContent = fmt.tbr ? `${Math.round(fmt.tbr)} kbps` : "—";

      const tdSize = document.createElement("td");
      tdSize.className = "num";
      tdSize.textContent = fmt.filesize ? formatBytes(fmt.filesize, fmt.filesize_approx) : "—";

      tr.append(tdId, tdType, tdRes, tdFps, tdCodecs, tdBitrate, tdSize);
      dom.rawFormatsTbody.appendChild(tr);
    });
  }

  function renderQualityOptions(options) {
    dom.qualityList.replaceChildren();
    const firstAvailable = options.find((opt) => opt.available);
    state.selectedQualityId = firstAvailable ? firstAvailable.id : null;

    options.forEach((opt) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "quality-option";
      btn.setAttribute("role", "radio");
      btn.disabled = !opt.available;
      btn.dataset.qualityId = opt.id;

      const isSelected = opt.id === state.selectedQualityId;
      btn.classList.toggle("selected", isSelected);
      btn.setAttribute("aria-checked", String(isSelected));

      const left = document.createElement("div");
      left.className = "quality-main";

      const title = document.createElement("div");
      title.className = "quality-title";
      title.textContent = opt.label;

      const specParts = [];
      if (opt.dimensions) {
        specParts.push(opt.dimensions);
      }
      if (opt.fps) {
        specParts.push(`${opt.fps} fps`);
      }
      const codecStr = [opt.vcodec, opt.acodec].filter(Boolean).join(" + ");
      if (codecStr) {
        specParts.push(codecStr);
      }
      if (opt.hdr) {
        specParts.push(opt.hdr);
      }
      if (opt.ext) {
        specParts.push(opt.ext.toUpperCase());
      }

      const specs = document.createElement("div");
      specs.className = "quality-specs";
      specs.textContent = specParts.join(" · ");

      left.append(title, specs);

      const right = document.createElement("div");
      right.className = "quality-right";

      const sizeEl = document.createElement("div");
      sizeEl.className = "quality-size";
      sizeEl.textContent = opt.estimated_bytes
        ? formatBytes(opt.estimated_bytes, opt.estimated_approx)
        : "Variable";

      const noteEl = document.createElement("div");
      noteEl.className = "quality-note";
      if (!opt.available && opt.unavailable_reason) {
        noteEl.textContent = "Requires FFmpeg";
      } else if (opt.needs_merge) {
        noteEl.textContent = "FFmpeg merge";
      } else if (opt.extract_audio) {
        noteEl.textContent = "FFmpeg convert";
      } else if (opt.engine === "streamlink") {
        noteEl.textContent = "Live Streamlink";
      } else if (opt.engine === "ffmpeg") {
        noteEl.textContent = "FFmpeg HLS stream";
      } else if (opt.engine === "gallery-dl") {
        noteEl.textContent = "Original gallery";
      } else if (opt.downloader_backend === "aria2") {
        noteEl.textContent = "aria2c compatible";
      } else {
        noteEl.textContent = "Direct stream";
      }

      right.append(sizeEl, noteEl);
      btn.append(left, right);

      btn.addEventListener("click", () => {
        if (!opt.available) {
          return;
        }
        state.selectedQualityId = opt.id;
        updateSelectedQualityUI();
      });

      dom.qualityList.appendChild(btn);
    });

    updateSelectedQualityUI();
  }

  function updateSelectedQualityUI() {
    if (!state.video) {
      dom.startDownloadBtn.disabled = true;
      dom.selectedQualitySummary.textContent = "None";
      return;
    }

    const buttons = dom.qualityList.querySelectorAll(".quality-option");
    buttons.forEach((btn) => {
      const active = btn.dataset.qualityId === state.selectedQualityId;
      btn.classList.toggle("selected", active);
      btn.setAttribute("aria-checked", String(active));
    });

    const selected = (state.video.quality_options || []).find(
      (opt) => opt.id === state.selectedQualityId && opt.available
    );

    if (selected) {
      if (state.video.is_collection && state.selectedItemIndices.size === 0) {
        dom.selectedQualitySummary.textContent = "Select at least 1 collection item";
        dom.startDownloadBtn.disabled = true;
        return;
      }
      const countNote = state.video.is_collection
        ? ` · ${state.selectedItemIndices.size} selected`
        : "";
      dom.selectedQualitySummary.textContent = `${selected.label} (${(selected.ext || "").toUpperCase()})${countNote}`;
      dom.startDownloadBtn.disabled = false;

      if (selected.downloader_backend === "aria2") {
        dom.downloadBackendSelect.value = "aria2";
      } else if (state.config && state.config.preferred_downloader) {
        dom.downloadBackendSelect.value = state.config.preferred_downloader;
      } else {
        dom.downloadBackendSelect.value = "auto";
      }
    } else {
      dom.selectedQualitySummary.textContent = "No compatible quality selected";
      dom.startDownloadBtn.disabled = true;
    }
  }

  async function handleAnalyzeSubmit(event) {
    event.preventDefault();
    const rawUrl = dom.urlInput.value;
    const validationErr = validateClientUrl(rawUrl);
    if (validationErr) {
      setUrlFeedback(validationErr);
      return;
    }

    setUrlFeedback("Analyzing URL via multi-engine router...", true);
    dom.analyzeBtn.disabled = true;
    dom.analyzeBtn.textContent = "Analyzing...";

    try {
      const data = await fetchJson("/api/analyze", {
        method: "POST",
        body: JSON.stringify({
          url: rawUrl.trim(),
          engine: dom.engineOverrideSelect.value,
          allow_playlist: dom.playlistToggleCheckbox.checked,
        }),
      });
      setUrlFeedback("");
      renderVideoAnalysis(data.video || data.media);
    } catch (err) {
      setUrlFeedback(err.message || "Failed to analyze URL. Verify the link and try again.");
    } finally {
      dom.analyzeBtn.disabled = false;
      dom.analyzeBtn.textContent = "Analyze URL";
    }
  }

  async function handlePasteClick() {
    if (!navigator.clipboard || typeof navigator.clipboard.readText !== "function") {
      setUrlFeedback("Clipboard access is unavailable in this browser. Paste manually with Ctrl+V.", true);
      dom.urlInput.focus();
      return;
    }
    try {
      const text = await navigator.clipboard.readText();
      if (text) {
        dom.urlInput.value = text.trim();
        setUrlFeedback("");
      } else {
        setUrlFeedback("Clipboard is empty. Copy a URL first.", true);
      }
    } catch {
      setUrlFeedback("Clipboard permission denied. Paste manually with Ctrl+V.", true);
      dom.urlInput.focus();
    }
  }

  async function handleStartDownloadClick() {
    if (!state.video || !state.selectedQualityId) {
      return;
    }
    const selected = (state.video.quality_options || []).find(
      (opt) => opt.id === state.selectedQualityId && opt.available
    );
    if (!selected) {
      return;
    }

    const backendChoice = dom.downloadBackendSelect.value;
    const explicitBackend = backendChoice === "auto" ? selected.downloader_backend : backendChoice;

    const payload = {
      url: selected.target_url || state.video.webpage_url,
      title: state.video.title,
      engine: selected.engine || state.video.engine,
      detected_site: state.video.detected_site,
      downloader_backend: explicitBackend,
      is_live: Boolean(state.video.is_live),
      quality_option: selected,
    };

    if (state.video.is_collection && Array.isArray(state.video.items)) {
      const chosenItems = state.video.items.filter((it) =>
        state.selectedItemIndices.has(it.index)
      );
      if (state.video.collection_type === "gallery") {
        payload.items = chosenItems;
      } else {
        payload.batch_items = chosenItems;
      }
    }

    dom.startDownloadBtn.disabled = true;
    try {
      const data = await fetchJson("/api/downloads", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      const returnedJobs = Array.isArray(data.jobs) ? data.jobs : data.job ? [data.job] : [];
      returnedJobs.forEach((job) => {
        state.jobs.set(job.task_id || job.job_id, job);
      });
      renderActiveDownloads();
      setUrlFeedback("");
    } catch (err) {
      setUrlFeedback(err.message || "Unable to start download. Check settings and disk space.");
    } finally {
      dom.startDownloadBtn.disabled = false;
    }
  }

  async function sendTaskAction(taskId, action) {
    try {
      const data = await fetchJson(`/api/downloads/${encodeURIComponent(taskId)}/${action}`, {
        method: "POST",
      });
      if (data.job) {
        state.jobs.set(data.job.task_id || data.job.job_id, data.job);
        renderActiveDownloads();
      }
    } catch (err) {
      setUrlFeedback(err.message || `Failed to ${action} task.`);
    }
  }

  function renderActiveDownloads() {
    const jobs = Array.from(state.jobs.values()).sort((a, b) =>
      (b.created_at || "").localeCompare(a.created_at || "")
    );
    const activeAndRecent = jobs.filter(
      (job) =>
        job.status !== "completed" ||
        Date.now() - Date.parse(job.completed_at || 0) < 30000
    );

    dom.activeDownloadsList.replaceChildren();
    if (activeAndRecent.length === 0) {
      const empty = document.createElement("p");
      empty.className = "empty-list-msg";
      empty.textContent = "No active downloads in queue.";
      dom.activeDownloadsList.appendChild(empty);
      return;
    }

    activeAndRecent.forEach((job) => {
      const id = job.task_id || job.job_id;
      const card = document.createElement("div");
      card.className = "download-item";

      const top = document.createElement("div");
      top.className = "download-item-top";

      const info = document.createElement("div");
      const title = document.createElement("div");
      title.className = "download-item-title";
      title.textContent = job.filename || job.title;

      const meta = document.createElement("div");
      meta.className = "download-item-meta";
      meta.textContent = `${job.engine || "yt-dlp"} (${job.downloader_backend || "native"}) · ${job.resolution} · ${job.stage}`;

      info.append(title, meta);

      const controls = document.createElement("div");
      controls.className = "queue-controls";

      if (["queued", "extracting", "retrieving_formats", "downloading"].includes(job.status)) {
        const pauseBtn = document.createElement("button");
        pauseBtn.type = "button";
        pauseBtn.className = "btn btn-secondary btn-sm";
        pauseBtn.textContent = "Pause";
        pauseBtn.addEventListener("click", () => sendTaskAction(id, "pause"));
        controls.appendChild(pauseBtn);
      }

      if (job.status === "paused") {
        const resumeBtn = document.createElement("button");
        resumeBtn.type = "button";
        resumeBtn.className = "btn btn-primary btn-sm";
        resumeBtn.textContent = "Resume";
        resumeBtn.addEventListener("click", () => sendTaskAction(id, "resume"));
        controls.appendChild(resumeBtn);
      }

      if (job.status === "failed" || job.status === "cancelled") {
        const retryBtn = document.createElement("button");
        retryBtn.type = "button";
        retryBtn.className = "btn btn-secondary btn-sm";
        retryBtn.textContent = "Retry";
        retryBtn.addEventListener("click", () => sendTaskAction(id, "retry"));
        controls.appendChild(retryBtn);
      }

      if (
        ["queued", "paused", "extracting", "retrieving_formats", "downloading", "processing"].includes(
          job.status
        )
      ) {
        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "btn btn-danger-ghost btn-sm";
        cancelBtn.textContent = "Cancel";
        cancelBtn.addEventListener("click", () => sendTaskAction(id, "cancel"));
        controls.appendChild(cancelBtn);
      }

      top.append(info, controls);

      const track = document.createElement("div");
      track.className = "progress-track";
      const fill = document.createElement("div");
      fill.className = `progress-fill ${job.status}`;
      fill.style.width = `${Math.max(0, Math.min(100, job.percent || 0))}%`;
      track.appendChild(fill);

      const metrics = document.createElement("div");
      metrics.className = "download-item-metrics";

      const leftMetric = document.createElement("span");
      const pct = typeof job.percent === "number" ? `${job.percent.toFixed(1)}%` : "0.0%";
      const dl = formatBytes(job.downloaded_bytes);
      const tot = job.total_bytes ? formatBytes(job.total_bytes) : "Unknown";
      leftMetric.textContent = `${pct} · ${dl} / ${tot}`;

      const rightMetric = document.createElement("span");
      const speedText = job.speed_bytes ? `${formatBytes(job.speed_bytes)}/s` : "--/s";
      const etaText = job.eta_seconds != null ? `ETA ${formatEta(job.eta_seconds)}` : "ETA --:--";
      rightMetric.textContent = `${speedText} · ${etaText}`;

      metrics.append(leftMetric, rightMetric);
      card.append(top, track, metrics);

      if (job.error) {
        const errEl = document.createElement("p");
        errEl.className = "download-error-text";
        errEl.textContent = job.error;
        card.appendChild(errEl);
      }

      dom.activeDownloadsList.appendChild(card);
    });
  }

  function renderHistory() {
    dom.historyTbody.replaceChildren();
    if (!state.history || state.history.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 7;
      td.className = "empty-table-cell";
      td.textContent = "No completed or failed downloads yet.";
      tr.appendChild(td);
      dom.historyTbody.appendChild(tr);
      return;
    }

    state.history.forEach((item) => {
      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      tdName.textContent = item.filename || item.title || "Untitled";
      tdName.title = item.error ? `${item.filename}: ${item.error}` : item.filename;

      const tdEngine = document.createElement("td");
      tdEngine.className = "mono";
      tdEngine.textContent = item.engine
        ? `${item.engine}${item.downloader_backend ? `/${item.downloader_backend}` : ""}`
        : "yt-dlp";

      const tdRes = document.createElement("td");
      tdRes.className = "mono";
      tdRes.textContent = item.resolution || "—";

      const tdSize = document.createElement("td");
      tdSize.className = "num";
      tdSize.textContent = item.filesize ? formatBytes(item.filesize) : "—";

      const tdStatus = document.createElement("td");
      const statusSpan = document.createElement("span");
      statusSpan.className = `status-label ${item.status}`;
      statusSpan.textContent =
        item.status === "completed"
          ? "Completed"
          : item.status === "cancelled"
            ? "Cancelled"
            : item.status === "paused"
              ? "Paused"
              : "Failed";
      tdStatus.appendChild(statusSpan);

      const tdLoc = document.createElement("td");
      tdLoc.className = "mono truncate";
      tdLoc.style.maxWidth = "220px";
      tdLoc.textContent = item.output_dir || "—";
      tdLoc.title = item.filepath || item.output_dir || "";

      const tdAction = document.createElement("td");
      tdAction.className = "num";
      if (item.url) {
        const reanalyzeBtn = document.createElement("button");
        reanalyzeBtn.type = "button";
        reanalyzeBtn.className = "btn btn-ghost btn-sm";
        reanalyzeBtn.textContent = "Load URL";
        reanalyzeBtn.addEventListener("click", () => {
          dom.urlInput.value = item.url;
          dom.urlInput.focus();
          dom.analyzeForm.requestSubmit();
        });
        tdAction.appendChild(reanalyzeBtn);
      }

      tr.append(tdName, tdEngine, tdRes, tdSize, tdStatus, tdLoc, tdAction);
      dom.historyTbody.appendChild(tr);
    });
  }

  function connectEventStream() {
    if (state.eventSource) {
      state.eventSource.close();
    }
    const source = new EventSource("/api/downloads/stream");
    state.eventSource = source;

    source.addEventListener("open", () => {
      loadStatus();
    });

    source.addEventListener("snapshot", (event) => {
      const payload = JSON.parse(event.data);
      state.jobs.clear();
      (payload.jobs || []).forEach((job) => state.jobs.set(job.task_id || job.job_id, job));
      renderActiveDownloads();
    });

    source.addEventListener("job_update", (event) => {
      const job = JSON.parse(event.data);
      state.jobs.set(job.task_id || job.job_id, job);
      renderActiveDownloads();
      if (["completed", "failed", "cancelled"].includes(job.status)) {
        loadHistory();
      }
    });

    source.addEventListener("error", () => {
      updateConnectionBanner(false, "Reconnecting to local server...");
    });
  }

  function openSettingsDrawer() {
    if (state.config) {
      dom.settingDownloadDir.value = state.config.download_dir;
      dom.settingFragments.value = String(state.config.concurrent_fragments);
      dom.settingJobs.value = String(state.config.max_concurrent_jobs);
      dom.settingContainer.value = state.config.container_preference || "auto";
      dom.settingPreferredEngine.value = state.config.preferred_engine || "auto";
      dom.settingPreferredDownloader.value = state.config.preferred_downloader || "auto";
      dom.settingAria2Connections.value = String(state.config.aria2_connections || 4);
      dom.settingAria2Split.value = String(state.config.aria2_split || 4);
      dom.settingCookiesBrowser.value = state.config.cookies_from_browser || "none";
      dom.settingCookiesFile.value = state.config.cookies_file || "";
      dom.settingAllowPlaylists.checked = Boolean(state.config.allow_playlists);
      dom.settingDownloadSubtitles.checked = Boolean(state.config.download_subtitles);

      const paths = state.config.tool_paths || {};
      dom.toolPathFfmpeg.value = paths.ffmpeg || "";
      dom.toolPathAria2c.value = paths.aria2c || "";
      dom.toolPathDeno.value = paths.deno || "";
      dom.toolPathStreamlink.value = paths.streamlink || "";
      dom.toolPathGalleryDl.value = paths["gallery-dl"] || "";
      dom.toolPathYtdlp.value = paths["yt-dlp"] || "";
    }
    dom.settingsFeedback.textContent = "";
    dom.depsFeedback.textContent = "";
    dom.settingsDrawer.classList.remove("hidden");
    dom.toggleSettingsBtn.setAttribute("aria-expanded", "true");
    loadDependencies();
    dom.settingDownloadDir.focus();
  }

  function closeSettingsDrawer() {
    dom.settingsDrawer.classList.add("hidden");
    dom.toggleSettingsBtn.setAttribute("aria-expanded", "false");
    dom.toggleSettingsBtn.focus();
  }

  function toggleSettingsDrawer() {
    if (dom.settingsDrawer.classList.contains("hidden")) {
      openSettingsDrawer();
    } else {
      closeSettingsDrawer();
    }
  }

  async function handleSettingsSubmit(event) {
    event.preventDefault();
    dom.settingsFeedback.textContent = "";

    const payload = {
      download_dir: dom.settingDownloadDir.value.trim(),
      concurrent_fragments: Number(dom.settingFragments.value),
      max_concurrent_jobs: Number(dom.settingJobs.value),
      container_preference: dom.settingContainer.value,
      preferred_engine: dom.settingPreferredEngine.value,
      preferred_downloader: dom.settingPreferredDownloader.value,
      aria2_connections: Number(dom.settingAria2Connections.value),
      aria2_split: Number(dom.settingAria2Split.value),
      cookies_from_browser: dom.settingCookiesBrowser.value,
      cookies_file: dom.settingCookiesFile.value.trim(),
      allow_playlists: dom.settingAllowPlaylists.checked,
      download_subtitles: dom.settingDownloadSubtitles.checked,
      tool_paths: {
        ffmpeg: dom.toolPathFfmpeg.value.trim(),
        aria2c: dom.toolPathAria2c.value.trim(),
        deno: dom.toolPathDeno.value.trim(),
        streamlink: dom.toolPathStreamlink.value.trim(),
        "gallery-dl": dom.toolPathGalleryDl.value.trim(),
        "yt-dlp": dom.toolPathYtdlp.value.trim(),
      },
    };

    try {
      const data = await fetchJson("/api/settings", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      state.config = data.config;
      if (data.dependencies && Array.isArray(data.dependencies.tools)) {
        state.tools = data.dependencies.tools;
      }
      syncDestinationLabels(data.config.download_dir);
      closeSettingsDrawer();
      loadStatus();
      if (state.video) {
        dom.analyzeForm.requestSubmit();
      }
    } catch (err) {
      dom.settingsFeedback.textContent = err.message || "Failed to update settings. Check path permissions.";
    }
  }

  async function handleClearHistory() {
    try {
      await fetchJson("/api/history", { method: "DELETE" });
      state.history = [];
      renderHistory();
    } catch (err) {
      setUrlFeedback(err.message || "Failed to clear history.");
    }
  }

  function bindEvents() {
    dom.analyzeForm.addEventListener("submit", handleAnalyzeSubmit);
    dom.pasteBtn.addEventListener("click", handlePasteClick);
    dom.startDownloadBtn.addEventListener("click", handleStartDownloadClick);
    dom.clearHistoryBtn.addEventListener("click", handleClearHistory);

    dom.selectAllItemsBtn.addEventListener("click", () => {
      if (!state.video || !Array.isArray(state.video.items)) return;
      state.selectedItemIndices = new Set(state.video.items.map((it) => it.index));
      dom.collectionItemsList.querySelectorAll("input[type=checkbox]").forEach((cb) => {
        cb.checked = true;
      });
      updateSelectedQualityUI();
    });

    dom.clearItemsBtn.addEventListener("click", () => {
      state.selectedItemIndices.clear();
      dom.collectionItemsList.querySelectorAll("input[type=checkbox]").forEach((cb) => {
        cb.checked = false;
      });
      updateSelectedQualityUI();
    });

    dom.toggleRawBtn.addEventListener("click", () => {
      const expanded = dom.toggleRawBtn.getAttribute("aria-expanded") === "true";
      dom.toggleRawBtn.setAttribute("aria-expanded", String(!expanded));
      dom.rawFormatsWrap.classList.toggle("hidden", expanded);
    });

    dom.toggleToolPathsBtn.addEventListener("click", () => {
      const expanded = dom.toggleToolPathsBtn.getAttribute("aria-expanded") === "true";
      dom.toggleToolPathsBtn.setAttribute("aria-expanded", String(!expanded));
      dom.toolPathsGrid.classList.toggle("hidden", expanded);
    });

    dom.refreshDepsBtn.addEventListener("click", loadDependencies);

    dom.thumbnail.addEventListener("error", () => {
      dom.thumbnail.classList.add("hidden");
      dom.thumbnailFallback.classList.remove("hidden");
    });

    dom.toggleSettingsBtn.addEventListener("click", toggleSettingsDrawer);
    dom.closeSettingsBtn.addEventListener("click", closeSettingsDrawer);
    dom.cancelSettingsBtn.addEventListener("click", closeSettingsDrawer);
    dom.settingsForm.addEventListener("submit", handleSettingsSubmit);

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !dom.settingsDrawer.classList.contains("hidden")) {
        closeSettingsDrawer();
      }
    });
  }

  function extractSharedUrlFromLocation() {
    const params = new URLSearchParams(window.location.search);
    const direct = params.get("url") || "";
    if (/^https?:\/\//i.test(direct.trim())) {
      return direct.trim();
    }
    // Android Web Share Target often passes the URL inside "text"
    const text = params.get("text") || "";
    const match = text.match(/https?:\/\/[^\s<>"']+/i);
    return match ? match[0] : "";
  }

  function registerServiceWorker() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {
        // Non-fatal if browser blocks SW on non-standard ports/origins
      });
    }
  }

  async function init() {
    bindEvents();
    registerServiceWorker();
    await Promise.all([loadStatus(), loadHistory()]);
    connectEventStream();

    const sharedUrl = extractSharedUrlFromLocation();
    if (sharedUrl) {
      dom.urlInput.value = sharedUrl;
      window.history.replaceState({}, document.title, window.location.pathname);
      dom.analyzeForm.requestSubmit();
    }
  }

  init();
})();
