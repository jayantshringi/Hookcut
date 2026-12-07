import { Shield, X } from 'lucide-react';

interface LegalModalProps {
  openTab: 'privacy' | 'terms' | null;
  onClose: () => void;
  onSwitchTab: (tab: 'privacy' | 'terms') => void;
}

export function LegalModal({ openTab, onClose, onSwitchTab }: LegalModalProps) {
  if (!openTab) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={openTab === 'privacy' ? 'Privacy Policy' : 'Terms of Use'}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
    >
      <div className="w-full max-w-lg rounded-2xl border border-zinc-800 bg-zinc-900 p-5 shadow-2xl space-y-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Shield className="h-4 w-4 text-amber-400" />
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => onSwitchTab('privacy')}
                className={`rounded-lg px-2.5 py-1 text-xs font-semibold cursor-pointer ${
                  openTab === 'privacy'
                    ? 'bg-amber-500 text-zinc-950'
                    : 'bg-zinc-800 text-zinc-300 hover:bg-zinc-700'
                }`}
              >
                Privacy Policy
              </button>
              <button
                type="button"
                onClick={() => onSwitchTab('terms')}
                className={`rounded-lg px-2.5 py-1 text-xs font-semibold cursor-pointer ${
                  openTab === 'terms'
                    ? 'bg-amber-500 text-zinc-950'
                    : 'bg-zinc-800 text-zinc-300 hover:bg-zinc-700'
                }`}
              >
                Terms of Use
              </button>
            </div>
          </div>

          <button
            type="button"
            onClick={onClose}
            aria-label="Close legal dialog"
            className="rounded-lg p-1 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100 cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {openTab === 'privacy' ? (
          <div className="space-y-3 text-xs text-zinc-300 leading-relaxed">
            <p>
              <strong>On-device AI &amp; video editing:</strong> Local video files never leave your
              machine. All transcription, highlight scoring, face tracking, caption rendering, and
              MP4 export execute inside your browser. If you paste a direct video URL or YouTube
              link, the media is fetched into your browser via the direct URL, the optional{' '}
              <code>/api/proxy</code> CORS relay (for non-YouTube URLs), or your configured{' '}
              <code>yt-dlp</code> bridge.
            </p>
            <p>
              <strong>Local backend:</strong> Videos, transcripts, and rendered clips are stored
              locally on your machine under <code>cache/</code> and <code>output/</code>. Only
              transcript text is sent to Gemini for viral clip selection.
            </p>
          </div>
        ) : (
          <div className="space-y-3 text-xs text-zinc-300 leading-relaxed">
            <p>
              <strong>Content Ownership &amp; Rights:</strong> You may only use Hookcut on local
              videos or URLs/YouTube links that you own or for which you hold full copyright,
              license, or explicit permission to clip, caption, and distribute.
            </p>
            <p>
              <strong>Local Processing Responsibility:</strong> Because all processing occurs on your
              device, you retain sole responsibility for exported media, captions, and compliance
              with platform policies and applicable copyright laws.
            </p>
            <p>
              <strong>Open-Source License:</strong> Hookcut is open-source software licensed under
              the MIT License and provided &ldquo;AS IS&rdquo; without warranty of any kind.
            </p>
          </div>
        )}
      </div>
    </div>
  );
}
