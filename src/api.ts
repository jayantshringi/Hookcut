export interface ClipItem {
  index: number;
  file: string;
  title: string;
  hook: string;
  reason: string;
  hashtags: string[];
  viral_score: number;
  start: number;
  end: number;
  duration: number;
}

export interface JobStatusResponse {
  job_id: string;
  created_at?: string;
  status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
  step: string;
  percent: number;
  video_title: string | null;
  language: string | null;
  error: string | null;
  timings?: Record<string, number>;
  clips: ClipItem[];
}

export interface HealthResponse {
  ok: boolean;
  ffmpeg: boolean;
  ffmpeg_error: string | null;
  gemini_api_key: boolean;
}

export interface CreateJobPayload {
  url: string;
  clips: number;
  language: string;
  model: string;
  caption_script: string;
  caption_style: string;
}

export async function fetchHealth(): Promise<HealthResponse> {
  const res = await fetch('/api/health');
  if (!res.ok) throw new Error(`Health check failed (${res.status})`);
  return res.json() as Promise<HealthResponse>;
}

export async function saveGeminiKey(geminiApiKey: string): Promise<HealthResponse> {
  const res = await fetch('/api/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ gemini_api_key: geminiApiKey }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error((err as { detail?: string }).detail || `Failed to save API key (${res.status})`);
  }
  return res.json() as Promise<HealthResponse>;
}

export async function createJob(payload: CreateJobPayload): Promise<{ job_id: string }> {
  const res = await fetch('/api/jobs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error((err as { detail?: string }).detail || `Failed to create job (${res.status})`);
  }
  return res.json() as Promise<{ job_id: string }>;
}

export async function fetchJob(jobId: string): Promise<JobStatusResponse> {
  const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`);
  if (!res.ok) throw new Error(`Failed to fetch job (${res.status})`);
  return res.json() as Promise<JobStatusResponse>;
}

export async function fetchRecentJobs(): Promise<JobStatusResponse[]> {
  const res = await fetch('/api/jobs');
  if (!res.ok) return [];
  return res.json() as Promise<JobStatusResponse[]>;
}

export async function cancelJob(jobId: string): Promise<void> {
  await fetch(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' });
}
