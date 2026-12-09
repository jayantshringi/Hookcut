import { useEffect, useState, type FormEvent } from 'react';
import {
  AlertCircle,
  Check,
  Copy,
  Download,
  Flame,
  Loader2,
  Scissors,
  SlidersHorizontal,
  Sparkles,
  X,
} from 'lucide-react';
import {
  cancelJob,
  createJob,
  fetchHealth,
  fetchJob,
  fetchRecentJobs,
  saveGeminiKey,
  type ClipItem,
  type HealthResponse,
  type JobStatusResponse,
} from './api';
import { Footer } from './components/Footer';
import { LegalModal } from './components/LegalModal';

const PIPELINE_STEPS = [
  'Downloading video',
  'Transcribing audio',
  'Finding viral clips',
  'Rendering clips',
  'Done',
];

function formatRange(start: number, end: number): string {
  const fmt = (s: number) => {
    const m = Math.floor(s / 60);
    const r = Math.floor(s % 60);
    return `${m}:${String(r).padStart(2, '0')}`;
  };
  return `${fmt(start)}–${fmt(end)}`;
}

function scoreBadge(score: number): string {
  if (score >= 85) return 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300';
  if (score >= 70) return 'border-amber-500/40 bg-amber-500/15 text-amber-300';
  return 'border-zinc-700 bg-zinc-800 text-zinc-300';
}

export function App() {
  const [url, setUrl] = useState('');
  const [clipsCount, setClipsCount] = useState(8);
  const [language, setLanguage] = useState('auto');
  const [model, setModel] = useState('small');
  const [captionStyle, setCaptionStyle] = useState('clean-minimal');
  const [captionScript, setCaptionScript] = useState('auto');
  const [showAdvanced, setShowAdvanced] = useState(false);

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [recentJobs, setRecentJobs] = useState<JobStatusResponse[]>([]);
  const [jobId, setJobId] = useState<string | null>(null);
  const [job, setJob] = useState<JobStatusResponse | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [copiedIdx, setCopiedIdx] = useState<number | null>(null);
  const [legalTab, setLegalTab] = useState<'privacy' | 'terms' | null>(null);
  const [apiKeyInput, setApiKeyInput] = useState('');
  const [apiKeyError, setApiKeyError] = useState<string | null>(null);
  const [savingKey, setSavingKey] = useState(false);

  useEffect(() => {
    fetchHealth()
      .then(setHealth)
      .catch(() => {
        setHealth({
          ok: false,
          ffmpeg: false,
          ffmpeg_error: 'Backend API is unreachable. Start the server with `npm run dev`.',
          gemini_api_key: false,
        });
      });
    fetchRecentJobs()
      .then((items) => {
        setRecentJobs(items);
        if (items.length > 0) {
          const latestWithClips = items.find((j) => j.clips.length > 0) ?? items[0]!;
          setJob(latestWithClips);
        }
      })
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    if (!jobId) return;
    let active = true;
    const poll = async () => {
      try {
        const data = await fetchJob(jobId);
        if (!active) return;
        setJob(data);
        if (data.status === 'queued' || data.status === 'running') {
          timer = setTimeout(poll, 1500);
        } else {
          void fetchRecentJobs().then(setRecentJobs).catch(() => undefined);
        }
      } catch (err) {
        if (!active) return;
        setSubmitError(err instanceof Error ? err.message : 'Lost connection to backend');
      }
    };
    let timer: ReturnType<typeof setTimeout> | undefined;
    void poll();
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
    };
  }, [jobId]);

  const isRunning = job?.status === 'queued' || job?.status === 'running';

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    const trimmed = url.trim();
    if (!trimmed) return;
    setSubmitError(null);
    setJob(null);
    try {
      const res = await createJob({
        url: trimmed,
        clips: clipsCount,
        language,
        model,
        caption_script: captionScript,
        caption_style: captionStyle,
      });
      setJobId(res.job_id);
    } catch (err) {
      setSubmitError(err instanceof Error ? err.message : 'Failed to start job');
    }
  }

  async function handleCancel() {
    if (!jobId) return;
    await cancelJob(jobId);
  }

  async function copyHashtags(clip: ClipItem) {
    await navigator.clipboard.writeText(clip.hashtags.join(' '));
    setCopiedIdx(clip.index);
    setTimeout(() => setCopiedIdx((cur) => (cur === clip.index ? null : cur)), 1800);
  }

  async function handleSaveKey(e: FormEvent) {
    e.preventDefault();
    const trimmed = apiKeyInput.trim();
    if (!trimmed) return;
    setSavingKey(true);
    setApiKeyError(null);
    try {
      const updated = await saveGeminiKey(trimmed);
      setHealth(updated);
      setApiKeyInput('');
    } catch (err) {
      setApiKeyError(err instanceof Error ? err.message : 'Failed to save API key');
    } finally {
      setSavingKey(false);
    }
  }

  return (
    <div className="min-h-screen bg-zinc-950 text-zinc-100 flex flex-col">
      <header className="border-b border-zinc-800/80 px-4 sm:px-6 py-3.5">
        <div className="mx-auto max-w-6xl flex items-center justify-between gap-4">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-amber-500 text-zinc-950 font-bold text-sm">
              <Scissors className="h-4 w-4" />
            </span>
            <div>
              <span className="text-base sm:text-lg font-bold tracking-tight">Hookcut</span>
              <span className="ml-2 rounded-md border border-zinc-800 bg-zinc-900 px-1.5 py-0.5 text-[10px] font-mono text-zinc-400">
                v0.2.0
              </span>
            </div>
          </div>
          <span className="text-xs text-zinc-400">YouTube → 9:16 Viral Shorts (EN / HI / Hinglish)</span>
        </div>
      </header>

      <main className="flex-1 mx-auto w-full max-w-6xl px-4 sm:px-6 py-6 space-y-6">
        {health && !health.ok && (
          <div className="rounded-xl border border-amber-500/40 bg-amber-950/20 p-4 text-sm text-amber-100 space-y-3">
            <div className="flex items-start gap-3">
              <AlertCircle className="h-5 w-5 text-amber-400 shrink-0 mt-0.5" />
              <div className="space-y-1">
                <p className="font-semibold">Quick Setup Required</p>
                {!health.ffmpeg && <p className="text-xs text-rose-300">{health.ffmpeg_error || 'ffmpeg not found on PATH.'}</p>}
                {!health.gemini_api_key && (
                  <p className="text-xs text-zinc-300">
                    Paste your free{' '}
                    <a
                      href="https://aistudio.google.com/apikey"
                      target="_blank"
                      rel="noreferrer"
                      className="text-amber-300 underline hover:text-amber-200"
                    >
                      Google AI Studio Gemini API key
                    </a>{' '}
                    below (saved locally to your machine&apos;s <code>.env</code>).
                  </p>
                )}
              </div>
            </div>

            {!health.gemini_api_key && (
              <form onSubmit={handleSaveKey} className="flex flex-col sm:flex-row gap-2 pl-8">
                <input
                  type="password"
                  required
                  value={apiKeyInput}
                  onChange={(e) => setApiKeyInput(e.target.value)}
                  placeholder="Paste GEMINI_API_KEY..."
                  className="flex-1 rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs text-zinc-100 placeholder:text-zinc-500 focus:border-amber-500 focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={savingKey || !apiKeyInput.trim()}
                  className="rounded-lg bg-amber-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-amber-400 disabled:opacity-50 cursor-pointer"
                >
                  {savingKey ? 'Saving…' : 'Save API Key'}
                </button>
              </form>
            )}
            {apiKeyError && <p className="text-xs text-rose-300 pl-8">{apiKeyError}</p>}
          </div>
        )}

        <form onSubmit={handleSubmit} className="rounded-2xl border border-zinc-800 bg-zinc-900/60 p-5 space-y-4">
          <div className="flex flex-col sm:flex-row gap-3">
            <input
              type="url"
              required
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="Paste a YouTube URL (e.g. https://www.youtube.com/watch?v=...)"
              disabled={isRunning}
              className="flex-1 rounded-xl border border-zinc-700 bg-zinc-950 px-4 py-3 text-sm text-zinc-100 placeholder:text-zinc-500 focus:border-amber-500 focus:outline-none"
            />
            <button
              type="submit"
              disabled={isRunning || !url.trim()}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-amber-500 px-6 py-3 text-sm font-semibold text-zinc-950 hover:bg-amber-400 disabled:opacity-50 cursor-pointer"
            >
              {isRunning ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
              {isRunning ? 'Processing…' : 'Generate Shorts'}
            </button>
          </div>

          <div className="flex items-center justify-between">
            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              className="inline-flex items-center gap-1.5 text-xs text-zinc-400 hover:text-zinc-200 cursor-pointer"
            >
              <SlidersHorizontal className="h-3.5 w-3.5" />
              {showAdvanced ? 'Hide advanced options' : 'Advanced options'}
            </button>
            <span className="text-xs text-zinc-500">
              {clipsCount} clips • {language === 'auto' ? 'Auto lang' : language} • {captionStyle} • {captionScript}
            </span>
          </div>

          {showAdvanced && (
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5 pt-2 border-t border-zinc-800/80 text-xs">
              <label className="space-y-1.5 block">
                <span className="text-zinc-400">Target Clips ({clipsCount})</span>
                <input
                  type="range"
                  min={5}
                  max={10}
                  value={clipsCount}
                  onChange={(e) => setClipsCount(Number(e.target.value))}
                  className="w-full accent-amber-500"
                />
              </label>

              <label className="space-y-1.5 block">
                <span className="text-zinc-400">Language</span>
                <select
                  value={language}
                  onChange={(e) => setLanguage(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-2 text-zinc-100"
                >
                  <option value="auto">Auto-detect (EN/HI/Hinglish)</option>
                  <option value="en">English (en)</option>
                  <option value="hi">Hindi / Hinglish (hi)</option>
                </select>
              </label>

              <label className="space-y-1.5 block">
                <span className="text-zinc-400">Whisper Model</span>
                <select
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-2 text-zinc-100"
                >
                  <option value="small">small (fast, accurate)</option>
                  <option value="medium">medium (higher accuracy)</option>
                  <option value="base">base</option>
                  <option value="tiny">tiny</option>
                </select>
              </label>

              <label className="space-y-1.5 block">
                <span className="text-zinc-400">Caption Style</span>
                <select
                  value={captionStyle}
                  onChange={(e) => setCaptionStyle(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-2 text-zinc-100"
                >
                  <option value="clean-minimal">Clean Minimal (Yellow)</option>
                  <option value="bold-amber">Bold Amber</option>
                  <option value="neon-pill">Neon Cyan</option>
                  <option value="kinetic-pop">Kinetic Pop</option>
                  <option value="studio-box">Studio Emerald</option>
                  <option value="editorial-mono">Editorial Mono</option>
                </select>
              </label>

              <label className="space-y-1.5 block">
                <span className="text-zinc-400">Caption Script</span>
                <select
                  value={captionScript}
                  onChange={(e) => setCaptionScript(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-2 text-zinc-100"
                >
                  <option value="auto">Auto (Roman for Hindi)</option>
                  <option value="roman">Roman (Hinglish)</option>
                  <option value="native">Native (Devanagari/Original)</option>
                </select>
              </label>
            </div>
          )}
        </form>

        {(submitError || job) && (
          <section className="rounded-xl border border-zinc-800 bg-zinc-900/70 p-4 space-y-3">
            <div className="flex items-center justify-between gap-3">
              <div>
                <p className={`text-sm font-medium ${submitError || job?.status === 'failed' ? 'text-rose-300' : 'text-zinc-100'}`}>
                  {submitError
                    ? 'Error'
                    : job?.status === 'failed'
                      ? (job.video_title ? `${job.video_title} — Failed` : 'Job failed')
                      : job?.video_title || 'Processing job'}
                </p>
                <p className="text-xs text-zinc-400 mt-0.5">
                  {submitError || job?.error || job?.step}
                </p>
              </div>
              <div className="flex items-center gap-3">
                {job?.status === 'completed' && job.timings?.total_sec !== undefined && (
                  <span className="font-mono text-xs text-emerald-300">
                    {job.timings.total_sec.toFixed(1)}s total
                  </span>
                )}
                {job && <span className="font-mono text-xs text-amber-400">{job.percent}%</span>}
                {isRunning && (
                  <button
                    type="button"
                    onClick={handleCancel}
                    className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 px-2.5 py-1 text-xs text-zinc-300 hover:bg-zinc-800 cursor-pointer"
                  >
                    <X className="h-3.5 w-3.5" />
                    Cancel
                  </button>
                )}
              </div>
            </div>

            {job && (
              <>
                <div className="h-2 w-full overflow-hidden rounded-full bg-zinc-800">
                  <div
                    className={`h-full transition-all duration-300 ${
                      job.status === 'failed'
                        ? 'bg-rose-500'
                        : job.status === 'completed'
                          ? 'bg-emerald-500'
                          : 'bg-amber-500'
                    }`}
                    style={{ width: `${job.percent}%` }}
                  />
                </div>
                <div className="grid grid-cols-5 gap-2 text-[11px] text-zinc-400">
                  {PIPELINE_STEPS.map((label, i) => {
                    const threshold = [10, 25, 45, 50, 100][i]!;
                    const reached = job.percent >= threshold;
                    return (
                      <span
                        key={label}
                        className={`truncate ${reached ? 'text-amber-300 font-medium' : 'text-zinc-500'}`}
                      >
                        {label}
                      </span>
                    );
                  })}
                </div>
              </>
            )}
          </section>
        )}

        {recentJobs.length > 0 && !isRunning && (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="text-zinc-500">Recent:</span>
            {recentJobs.slice(0, 6).map((rj) => {
              const active = job?.job_id === rj.job_id;
              return (
                <button
                  key={rj.job_id}
                  type="button"
                  onClick={() => {
                    setSubmitError(null);
                    setJobId(rj.job_id);
                    setJob(rj);
                  }}
                  className={`max-w-[220px] truncate rounded-lg border px-2.5 py-1 transition cursor-pointer ${
                    active
                      ? 'border-amber-500/60 bg-amber-500/10 text-amber-200'
                      : 'border-zinc-800 bg-zinc-900/60 text-zinc-400 hover:border-zinc-700 hover:text-zinc-200'
                  }`}
                  title={rj.video_title || rj.job_id}
                >
                  {rj.video_title || rj.job_id} ({rj.clips.length})
                </button>
              );
            })}
          </div>
        )}

        {job && job.clips.length > 0 && (
          <section className="space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-base font-semibold flex items-center gap-2">
                <Flame className="h-4 w-4 text-amber-400" />
                Generated Shorts ({job.clips.length})
              </h2>
              {job.language && (
                <span className="text-xs font-mono text-zinc-400">Detected language: {job.language}</span>
              )}
            </div>

            <div className="grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
              {job.clips.map((clip) => (
                <article
                  key={clip.index}
                  className="rounded-2xl border border-zinc-800 bg-zinc-900/60 overflow-hidden flex flex-col"
                >
                  <div className="aspect-[9/16] bg-black">
                    <video
                      src={`/api/clips/${job.job_id}/${clip.index}`}
                      controls
                      playsInline
                      preload="metadata"
                      className="h-full w-full object-contain"
                    />
                  </div>

                  <div className="p-4 flex-1 flex flex-col justify-between space-y-3">
                    <div className="space-y-2">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-mono text-zinc-400">
                          #{clip.index} • {formatRange(clip.start, clip.end)} ({clip.duration.toFixed(1)}s)
                        </span>
                        <span className={`rounded-full border px-2 py-0.5 text-xs font-mono font-semibold ${scoreBadge(clip.viral_score)}`}>
                          {clip.viral_score}/100
                        </span>
                      </div>

                      <h3 className="text-sm font-semibold text-zinc-100">{clip.title}</h3>
                      <p className="text-xs text-zinc-400">{clip.reason}</p>

                      <div className="flex flex-wrap gap-1.5 pt-1">
                        {clip.hashtags.map((tag) => (
                          <span
                            key={tag}
                            className="rounded-md bg-zinc-800/80 px-2 py-0.5 text-[11px] text-amber-300/90"
                          >
                            {tag}
                          </span>
                        ))}
                      </div>
                    </div>

                    <div className="flex items-center gap-2 pt-2 border-t border-zinc-800/80">
                      <button
                        type="button"
                        onClick={() => void copyHashtags(clip)}
                        className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-lg border border-zinc-700 px-3 py-2 text-xs font-medium text-zinc-200 hover:bg-zinc-800 cursor-pointer"
                      >
                        {copiedIdx === clip.index ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
                        {copiedIdx === clip.index ? 'Copied' : 'Copy Hashtags'}
                      </button>

                      <a
                        href={`/api/clips/${job.job_id}/${clip.index}`}
                        download={clip.file}
                        className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-lg bg-amber-500 px-3 py-2 text-xs font-semibold text-zinc-950 hover:bg-amber-400"
                      >
                        <Download className="h-3.5 w-3.5" />
                        Download
                      </a>
                    </div>
                  </div>
                </article>
              ))}
            </div>
          </section>
        )}
      </main>

      <Footer onOpenLegal={setLegalTab} />
      <LegalModal openTab={legalTab} onSwitchTab={setLegalTab} onClose={() => setLegalTab(null)} />
    </div>
  );
}

export default App;
