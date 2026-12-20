/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

import {useState} from 'react';
import {OfflineIndicator} from './components/OfflineIndicator';
import {PWAInstallButton} from './components/PWAInstallButton';

type SampleProfileKey = 'uhd_hdr' | 'live_stream' | 'gallery_album' | 'direct_http';
type OsTab = 'windows' | 'macos' | 'linux' | 'android';

interface SampleTier {
  id: string;
  label: string;
  specs: string;
  size: string;
  method: string;
  selector: string;
  container: string;
  disabled?: boolean;
}

interface SampleProfile {
  key: SampleProfileKey;
  tabLabel: string;
  engineLabel: string;
  backendLabel: string;
  sourceTitle: string;
  sourceMeta: string;
  engineState: string;
  tiers: SampleTier[];
}

const SAMPLE_PROFILES: Record<SampleProfileKey, SampleProfile> = {
  uhd_hdr: {
    key: 'uhd_hdr',
    tabLabel: 'Video (yt-dlp)',
    engineLabel: 'yt-dlp',
    backendLabel: 'Native + FFmpeg -c copy',
    sourceTitle: 'Alpine Dawn — 60fps Master Reel',
    sourceMeta: 'Sample source · 04:18 · 3840x2160 max · HDR10 · Subtitles: en, es',
    engineState: 'FFmpeg stream copy active (-c copy)',
    tiers: [
      {
        id: 'best',
        label: 'Best Available (2160p 4K)',
        specs: '3840x2160 · 60 fps · VP9 + Opus · HDR10 · WEBM',
        size: '424 MB',
        method: 'FFmpeg merge',
        selector: '315+251/bv*+ba/b',
        container: 'webm',
      },
      {
        id: 'res_1080',
        label: '1080p',
        specs: '1920x1080 · 60 fps · H.264 + AAC · MP4',
        size: '113 MB',
        method: 'FFmpeg merge',
        selector: '299+140/bv*[height<=1080]+ba',
        container: 'mp4',
      },
      {
        id: 'audio_original',
        label: 'Audio Only (Original Format)',
        specs: 'Opus 160 kbps · WEBM',
        size: '4.0 MB',
        method: 'Direct stream',
        selector: '251/ba/b',
        container: 'webm',
      },
    ],
  },
  live_stream: {
    key: 'live_stream',
    tabLabel: 'Live (Streamlink)',
    engineLabel: 'Streamlink',
    backendLabel: 'Streamlink Auto-Reconnect',
    sourceTitle: 'Twitch Live — Broadcast Control Feed',
    sourceMeta: 'Sample source · Live broadcast · Automatic reconnect (up to 4 retries)',
    engineState: 'Streamlink quality pipe active',
    tiers: [
      {
        id: 'sl_1080p60',
        label: '1080p60',
        specs: 'Live Stream + Stream Audio · TS',
        size: 'Live',
        method: 'Streamlink',
        selector: '1080p60',
        container: 'ts',
      },
      {
        id: 'sl_720p60',
        label: '720p60',
        specs: 'Live Stream + Stream Audio · TS',
        size: 'Live',
        method: 'Streamlink',
        selector: '720p60',
        container: 'ts',
      },
      {
        id: 'sl_audio_only',
        label: 'Audio Only (Live)',
        specs: 'Stream Audio · TS',
        size: 'Live',
        method: 'Streamlink',
        selector: 'audio_only',
        container: 'ts',
      },
    ],
  },
  gallery_album: {
    key: 'gallery_album',
    tabLabel: 'Gallery (gallery-dl)',
    engineLabel: 'gallery-dl',
    backendLabel: 'Native HTTP Batch',
    sourceTitle: 'Architectural Study — 18-Frame Collection',
    sourceMeta: 'Sample source · 18 original-resolution assets · Preserves filenames',
    engineState: 'Confined album subfolder inside Downloads',
    tiers: [
      {
        id: 'gallery_original',
        label: 'Original Quality Collection (18 files)',
        specs: 'Original Assets · PNG / JPG · COLLECTION',
        size: 'Variable',
        method: 'Original gallery',
        selector: 'original (18 selected)',
        container: 'folder',
      },
    ],
  },
  direct_http: {
    key: 'direct_http',
    tabLabel: 'Direct URL (aria2/HTTP)',
    engineLabel: 'Direct HTTP',
    backendLabel: 'aria2c (4 conn) / Native Range',
    sourceTitle: 'master_archive_clip.mp4',
    sourceMeta: 'Sample source · video/mp4 · Accept-Ranges: bytes · Resume supported',
    engineState: 'Validates MIME headers & rejects HTML pages',
    tiers: [
      {
        id: 'direct_original',
        label: 'Direct File (master_archive_clip.mp4)',
        specs: 'video/mp4 · MP4 · Accept-Ranges: bytes',
        size: '248 MB',
        method: 'aria2c / Range',
        selector: 'aria2c -x4 -s4 --continue=true',
        container: 'mp4',
      },
    ],
  },
};

const INSTALL_COMMANDS: Record<OsTab, {tools: string; launch: string; note: string}> = {
  windows: {
    tools: 'winget install Gyan.FFmpeg aria2.aria2 DenoLand.Deno',
    launch: 'pip install -r requirements.txt && py -3 launcher.py',
    note: 'Restart PowerShell after winget finishes so PATH updates apply cleanly.',
  },
  macos: {
    tools: 'brew install ffmpeg aria2 deno',
    launch: 'pip3 install -r requirements.txt && python3 launcher.py',
    note: 'Install optional pip extractors (yt-dlp, streamlink, gallery-dl) directly in Python or from Settings.',
  },
  linux: {
    tools: 'sudo apt update && sudo apt install -y ffmpeg aria2',
    launch: 'pip3 install -r requirements.txt && python3 launcher.py',
    note: 'Binds exclusively to 127.0.0.1 and validates public HTTP/HTTPS destinations.',
  },
  android: {
    tools: 'bash install_android.sh',
    launch: 'bash start_android.sh',
    note: 'Termux mode runs all 5 PC engines natively with Share Sheet support (saves to Download/StreamVault). For a standalone APK, build android/ via Android Studio or the included .github/workflows/android-apk.yml GitHub Action.',
  },
};

const REPO_FILES = [
  {path: 'launcher.py', role: 'Single runnable entry point, CLI flags (--url Share Sheet support), port binding, auto browser launch'},
  {path: 'install_android.sh + start_android.sh', role: 'One-command Termux installer & wake-locked launcher with Android Share Sheet (termux-url-opener)'},
  {path: 'android/ (Kotlin + Gradle)', role: 'Standalone native Android APK project bundling yt-dlp, FFmpeg, aria2c, Foreground Service & ACTION_SEND Share Sheet'},
  {path: '.github/workflows/android-apk.yml', role: 'Cloud GitHub Actions workflow that builds installable debug APKs without local Android Studio'},
  {path: 'streamvault/engine_manager.py', role: 'Site detection, intelligent 5-engine routing, and controlled fallback'},
  {path: 'streamvault/extractors.py', role: 'yt-dlp (formats/playlists/subtitles), Streamlink, gallery-dl, Direct HTTP probes'},
  {path: 'streamvault/http_downloader.py', role: 'Independent streaming HTTP downloader with Range resume, validated redirects & retries'},
  {path: 'streamvault/backends.py', role: 'Execution adapters for Native HTTP, aria2c, yt-dlp + FFmpeg, Streamlink, gallery-dl'},
  {path: 'streamvault/queue_manager.py', role: 'Unified thread-safe queue (9 statuses, duplicate guard, pause/resume/cancel/retry)'},
  {path: 'streamvault/deps.py', role: 'Dependency inspector (8 tools) + user-consented whitelisted pip upgrades'},
  {path: 'templates/index.html + static/*', role: 'Installable PWA Broadcast Reference Room UI with Share Target & live SSE updates'},
];

export default function App() {
  const [profileKey, setProfileKey] = useState<SampleProfileKey>('uhd_hdr');
  const [selectedTierId, setSelectedTierId] = useState<string>('best');
  const [osTab, setOsTab] = useState<OsTab>('windows');
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const activeProfile = SAMPLE_PROFILES[profileKey];
  const activeTier =
    activeProfile.tiers.find((t) => t.id === selectedTierId && !t.disabled) ||
    activeProfile.tiers[0];

  function handleProfileSwitch(nextKey: SampleProfileKey) {
    setProfileKey(nextKey);
    const firstValid = SAMPLE_PROFILES[nextKey].tiers[0];
    if (firstValid) {
      setSelectedTierId(firstValid.id);
    }
  }

  async function handleCopy(id: string, text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(id);
      window.setTimeout(() => {
        setCopiedId((current) => (current === id ? null : current));
      }, 1800);
    } catch {
      setCopiedId(null);
    }
  }

  return (
    <div className="min-h-screen bg-[#141413] text-[#edeae2]">
      <header className="sticky top-0 z-20 border-b border-[#edeae2]/12 bg-[#141413]/95 backdrop-blur-xs">
        <div className="mx-auto flex max-w-[1240px] items-center justify-between gap-3 px-4 py-3.5 sm:px-8 md:gap-8">
          <a
            href="#top"
            className="flex shrink-0 items-baseline gap-2 whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-[#e09f3e]"
          >
            <svg
              className="h-5 w-5 self-center text-[#e09f3e]"
              viewBox="0 0 24 24"
              fill="none"
              aria-hidden="true"
            >
              <rect x="2.5" y="4" width="19" height="13" rx="1.5" stroke="currentColor" strokeWidth="1.75" />
              <path
                d="M12 8V13.5M12 13.5L9.5 11M12 13.5L14.5 11"
                stroke="currentColor"
                strokeWidth="1.75"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
              <path d="M8.5 20H15.5" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" />
            </svg>
            <span className="font-display text-lg font-bold tracking-[-0.02em]">StreamVault</span>
            <span className="font-mono-tabular hidden text-xs text-[#8b867b] min-[380px]:inline">v2.0.0</span>
          </a>

          <nav className="hidden items-center gap-7 text-sm font-medium text-[#b5b0a4] md:flex" aria-label="Primary">
            <a
              href="#workbench"
              className="shrink-0 whitespace-nowrap transition-colors hover:text-[#edeae2] focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-[#e09f3e]"
            >
              Engine Router
            </a>
            <a
              href="#architecture"
              className="shrink-0 whitespace-nowrap transition-colors hover:text-[#edeae2] focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-[#e09f3e]"
            >
              Multi-Engine Stack
            </a>
            <a
              href="#install"
              className="shrink-0 whitespace-nowrap transition-colors hover:text-[#edeae2] focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-[#e09f3e]"
            >
              Run Locally
            </a>
            <a
              href="#files"
              className="shrink-0 whitespace-nowrap transition-colors hover:text-[#edeae2] focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-[#e09f3e]"
            >
              Source Map
            </a>
          </nav>

          <div className="flex shrink-0 items-center gap-2">
            <PWAInstallButton />
            <a
              href="#install"
              className="inline-flex min-h-[40px] shrink-0 items-center justify-center rounded-[4px] bg-[#e09f3e] px-3.5 py-2 text-sm font-semibold whitespace-nowrap text-[#141413] transition-colors hover:bg-[#ebb052] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#e09f3e] sm:px-4"
            >
              Launch Guide
            </a>
          </div>
        </div>
      </header>

      <main id="top" className="mx-auto max-w-[1240px] px-5 pb-20 sm:px-8">
        <section
          id="workbench"
          className="grid grid-cols-1 gap-10 border-b border-[#edeae2]/12 py-10 lg:grid-cols-[minmax(0,0.95fr)_minmax(0,1.15fr)] lg:items-start lg:gap-12 lg:py-16"
        >
          <div className="flex min-w-0 flex-col justify-between gap-8">
            <div className="min-w-0">
              <h1 className="font-display max-w-[16ch] text-[clamp(2rem,4.4vw,3.5rem)] leading-[1.06] font-bold tracking-[-0.03em] text-balance text-[#edeae2]">
                Five local engines. One controlled queue.
              </h1>
              <p className="mt-5 max-w-[58ch] text-base leading-relaxed text-[#b5b0a4]">
                StreamVault routes every pasted link across{' '}
                <span className="font-mono-tabular text-[#edeae2]">yt-dlp</span>,{' '}
                <span className="font-mono-tabular text-[#edeae2]">Streamlink</span>,{' '}
                <span className="font-mono-tabular text-[#edeae2]">gallery-dl</span>,{' '}
                <span className="font-mono-tabular text-[#edeae2]">aria2c</span>, and an independent{' '}
                <span className="font-mono-tabular text-[#edeae2]">Native HTTP</span> streamer with HTTP Range resume, FFmpeg <span className="font-mono-tabular text-[#edeae2]">-c copy</span>, and pause/retry controls.
              </p>

              <div className="mt-7 flex flex-wrap items-center gap-3">
                <a
                  href="#install"
                  className="inline-flex min-h-[44px] items-center justify-center rounded-[4px] bg-[#e09f3e] px-5 py-2.5 text-sm font-semibold whitespace-nowrap text-[#141413] transition-colors hover:bg-[#ebb052] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#e09f3e]"
                >
                  Run Python Launcher
                </a>
                <a
                  href="#architecture"
                  className="inline-flex min-h-[44px] items-center justify-center rounded-[4px] border border-[#edeae2]/22 bg-[#1b1b19] px-5 py-2.5 text-sm font-semibold whitespace-nowrap text-[#edeae2] transition-colors hover:bg-[#232320] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#e09f3e]"
                >
                  Inspect Architecture
                </a>
              </div>
            </div>

            <dl className="min-w-0 border-t border-[#edeae2]/12 pt-5 text-sm">
              <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 border-b border-[#edeae2]/10 py-2.5">
                <dt className="text-[#8b867b]">Extractors</dt>
                <dd className="font-mono-tabular text-[#edeae2]">yt-dlp · Streamlink · gallery-dl · HTTP</dd>
              </div>
              <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 border-b border-[#edeae2]/10 py-2.5">
                <dt className="text-[#8b867b]">Transfer backends</dt>
                <dd className="font-mono-tabular text-[#edeae2]">Native Range HTTP · aria2c segmented</dd>
              </div>
              <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 py-2.5">
                <dt className="text-[#8b867b]">Queue controls</dt>
                <dd className="text-[#edeae2]">Pause · Resume · Retry · Cancel · SSE</dd>
              </div>
            </dl>
          </div>

          <div className="min-w-0 border border-[#edeae2]/18 bg-[#1b1b19]">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#edeae2]/12 px-4 py-3.5 sm:px-5">
              <div className="min-w-0">
                <h2 className="font-display text-base font-semibold text-[#edeae2]">
                  Multi-Engine Routing Inspector
                </h2>
                <p className="text-xs text-[#8b867b]">
                  Sample demonstration profiles across all 5 local engines
                </p>
              </div>

              <div className="flex flex-wrap gap-1" role="tablist" aria-label="Sample engine profiles">
                {(Object.keys(SAMPLE_PROFILES) as SampleProfileKey[]).map((key) => {
                  const item = SAMPLE_PROFILES[key];
                  const active = key === profileKey;
                  return (
                    <button
                      key={key}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      onClick={() => handleProfileSwitch(key)}
                      className={`min-h-[36px] rounded-[4px] px-3 py-1.5 text-xs font-medium whitespace-nowrap transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#e09f3e] ${
                        active
                          ? 'bg-[#e09f3e] text-[#141413]'
                          : 'bg-[#141413] text-[#b5b0a4] hover:text-[#edeae2]'
                      }`}
                    >
                      {item.tabLabel}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="border-b border-[#edeae2]/12 px-4 py-3.5 sm:px-5">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <div className="font-display text-base font-semibold text-[#edeae2]">
                  {activeProfile.sourceTitle}
                </div>
                <span className="font-mono-tabular text-xs text-[#e09f3e]">
                  {activeProfile.engineLabel} · {activeProfile.backendLabel}
                </span>
              </div>
              <div className="mt-1 flex flex-wrap items-center justify-between gap-2 text-xs text-[#b5b0a4]">
                <span>{activeProfile.sourceMeta}</span>
                <span className="font-mono-tabular text-[#8b867b]">{activeProfile.engineState}</span>
              </div>
            </div>

            <div role="radiogroup" aria-label="Sample quality options">
              {activeProfile.tiers.map((tier) => {
                const isSelected = activeTier.id === tier.id && !tier.disabled;
                return (
                  <button
                    key={tier.id}
                    type="button"
                    role="radio"
                    aria-checked={isSelected}
                    disabled={tier.disabled}
                    onClick={() => !tier.disabled && setSelectedTierId(tier.id)}
                    className={`flex min-h-[56px] w-full items-center justify-between gap-3 border-b border-[#edeae2]/10 px-4 py-3 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-[#e09f3e] disabled:cursor-not-allowed disabled:opacity-45 sm:px-5 ${
                      isSelected
                        ? 'bg-[#e09f3e]/14'
                        : 'bg-transparent hover:bg-[#232320]'
                    }`}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="text-sm font-semibold text-[#edeae2]">{tier.label}</div>
                      <div className="font-mono-tabular mt-0.5 truncate text-xs text-[#b5b0a4]">
                        {tier.specs}
                      </div>
                    </div>
                    <div className="shrink-0 text-right">
                      <div className="font-mono-tabular text-sm text-[#edeae2]">{tier.size}</div>
                      <div className="text-xs text-[#8b867b]">{tier.method}</div>
                    </div>
                  </button>
                );
              })}
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 bg-[#10100f] px-4 py-3.5 text-xs sm:px-5">
              <div className="min-w-0 break-all">
                <span className="text-[#8b867b]">Selected selector: </span>
                <code className="font-mono-tabular text-[#edeae2]">{activeTier.selector}</code>
              </div>
              <div className="font-mono-tabular shrink-0 text-[#e09f3e]">
                Output: .{activeTier.container}
              </div>
            </div>
          </div>
        </section>

        <section id="architecture" className="border-b border-[#edeae2]/12 py-12 lg:py-16">
          <div className="max-w-[68ch]">
            <h2 className="font-display text-2xl font-bold tracking-[-0.02em] text-balance text-[#edeae2]">
              Clean separation between extraction and file transfer
            </h2>
            <p className="mt-2 text-sm leading-relaxed text-[#b5b0a4]">
              Each engine performs only what it does best, with explicit overrides, controlled fallback that distinguishes unsupported links from network hiccups, and unified pause/resume state.
            </p>
          </div>

          <div className="mt-8 grid grid-cols-1 gap-8 border-t border-[#edeae2]/12 pt-8 md:grid-cols-3">
            <div className="min-w-0">
              <h3 className="font-display text-base font-semibold text-[#edeae2]">
                Video, Live &amp; Gallery Extractors
              </h3>
              <p className="mt-2 text-sm leading-relaxed text-[#b5b0a4]">
                Uses <span className="font-mono-tabular text-[#edeae2]">yt-dlp</span> Python API for VOD/playlists/subtitles,{' '}
                <span className="font-mono-tabular text-[#edeae2]">Streamlink</span> for live channels with reconnects, and{' '}
                <span className="font-mono-tabular text-[#edeae2]">gallery-dl</span> for original-resolution image albums.
              </p>
            </div>

            <div className="min-w-0">
              <h3 className="font-display text-base font-semibold text-[#edeae2]">
                Native HTTP &amp; aria2c Acceleration
              </h3>
              <p className="mt-2 text-sm leading-relaxed text-[#b5b0a4]">
                Direct URLs probe <span className="font-mono-tabular text-[#edeae2]">HEAD</span> /{' '}
                <span className="font-mono-tabular text-[#edeae2]">Range</span> headers, reject accidental{' '}
                <span className="font-mono-tabular text-[#edeae2]">text/html</span> webpages, support{' '}
                <span className="font-mono-tabular text-[#edeae2]">.part</span> byte resume, and cap <span className="font-mono-tabular text-[#edeae2]">aria2c</span> connections safely.
              </p>
            </div>

            <div className="min-w-0">
              <h3 className="font-display text-base font-semibold text-[#edeae2]">
                Dependency Control &amp; Boundaries
              </h3>
              <p className="mt-2 text-sm leading-relaxed text-[#b5b0a4]">
                Detects all 8 local tools, allows custom portable executable paths, runs only user-consented whitelisted pip upgrades, and confines all file writes strictly to your download folder.
              </p>
            </div>
          </div>
        </section>

        <section id="install" className="border-b border-[#edeae2]/12 py-12 lg:py-16">
          <div className="flex flex-wrap items-end justify-between gap-6">
            <div className="min-w-0 max-w-[60ch]">
              <h2 className="font-display text-2xl font-bold tracking-[-0.02em] text-balance text-[#edeae2]">
                Launch from a single Python script
              </h2>
              <p className="mt-2 text-sm leading-relaxed text-[#b5b0a4]">
                Preserves your existing <span className="font-mono-tabular text-[#edeae2]">yt-dlp</span> environment and lets you enable optional engines as needed.
              </p>
            </div>

            <div className="flex flex-wrap gap-1 border border-[#edeae2]/14 bg-[#1b1b19] p-1" role="tablist" aria-label="Operating system">
              {(['windows', 'macos', 'linux', 'android'] as OsTab[]).map((tab) => {
                const active = osTab === tab;
                const label =
                  tab === 'windows'
                    ? 'Windows'
                    : tab === 'macos'
                      ? 'macOS'
                      : tab === 'linux'
                        ? 'Linux'
                        : 'Android';
                return (
                  <button
                    key={tab}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    onClick={() => setOsTab(tab)}
                    className={`min-h-[36px] rounded-[3px] px-4 py-1.5 text-xs font-semibold whitespace-nowrap transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#e09f3e] ${
                      active
                        ? 'bg-[#e09f3e] text-[#141413]'
                        : 'text-[#b5b0a4] hover:text-[#edeae2]'
                    }`}
                  >
                    {label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="mt-8 grid grid-cols-1 gap-6 md:grid-cols-2">
            <div className="min-w-0 border border-[#edeae2]/14 bg-[#1b1b19] p-5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h3 className="text-sm font-semibold text-[#edeae2]">
                  {osTab === 'android' ? '1. Install Termux Engines & Share Sheet' : 'Install FFmpeg, aria2c & Deno'}
                </h3>
                <button
                  type="button"
                  onClick={() => handleCopy('tools', INSTALL_COMMANDS[osTab].tools)}
                  className="min-h-[36px] rounded-[4px] border border-[#edeae2]/18 px-3 py-1 text-xs font-medium whitespace-nowrap text-[#edeae2] transition-colors hover:bg-[#232320] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#e09f3e]"
                >
                  {copiedId === 'tools' ? 'Copied' : 'Copy Command'}
                </button>
              </div>
              <pre className="font-mono-tabular mt-3 overflow-x-auto bg-[#10100f] p-3.5 text-sm text-[#edeae2]">
                {INSTALL_COMMANDS[osTab].tools}
              </pre>
            </div>

            <div className="min-w-0 border border-[#edeae2]/14 bg-[#1b1b19] p-5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h3 className="text-sm font-semibold text-[#edeae2]">
                  {osTab === 'android' ? '2. Start StreamVault on Android' : 'Install Python Deps & Launch'}
                </h3>
                <button
                  type="button"
                  onClick={() => handleCopy('launch', INSTALL_COMMANDS[osTab].launch)}
                  className="min-h-[36px] rounded-[4px] border border-[#edeae2]/18 px-3 py-1 text-xs font-medium whitespace-nowrap text-[#edeae2] transition-colors hover:bg-[#232320] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#e09f3e]"
                >
                  {copiedId === 'launch' ? 'Copied' : 'Copy Command'}
                </button>
              </div>
              <pre className="font-mono-tabular mt-3 overflow-x-auto bg-[#10100f] p-3.5 text-sm text-[#edeae2]">
                {INSTALL_COMMANDS[osTab].launch}
              </pre>
            </div>
          </div>

          <p className="mt-4 text-xs text-[#8b867b]">{INSTALL_COMMANDS[osTab].note}</p>
        </section>

        <section id="files" className="pt-12 lg:pt-16">
          <h2 className="font-display text-2xl font-bold tracking-[-0.02em] text-[#edeae2]">
            Modular Architecture Map
          </h2>
          <p className="mt-2 max-w-[64ch] text-sm text-[#b5b0a4]">
            Structured cleanly inside the <span className="font-mono-tabular text-[#edeae2]">streamvault/</span> Python package with zero Node/React dependencies required at runtime.
          </p>

          <div className="mt-6 overflow-x-auto border-y border-[#edeae2]/18">
            <table className="w-full border-collapse text-left text-sm">
              <thead>
                <tr className="border-b border-[#edeae2]/12 bg-[#1b1b19] text-xs font-semibold text-[#8b867b]">
                  <th className="px-4 py-3">Module / File</th>
                  <th className="px-4 py-3">Responsibility</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#edeae2]/10">
                {REPO_FILES.map((item) => (
                  <tr key={item.path} className="hover:bg-[#edeae2]/[0.02]">
                    <td className="font-mono-tabular px-4 py-3 text-xs whitespace-nowrap text-[#e09f3e]">
                      {item.path}
                    </td>
                    <td className="px-4 py-3 text-[#b5b0a4]">{item.role}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </main>
      <OfflineIndicator />
    </div>
  );
}
