import { Pause, Play } from "lucide-react";
import { useRef, useState } from "react";

type Gender = "female" | "male";

/** Recordings of the voices as callers hear them, named female.mp3 and male.mp3. One that isn't there isn't offered. */
const recordings = import.meta.glob<string>("../assets/voices/*.mp3", { eager: true, query: "?url", import: "default" });

export const recorded = (files: Record<string, string>) =>
  (["female", "male"] as const).flatMap((gender) => {
    const url = Object.entries(files).find(([path]) => path.endsWith(`/${gender}.mp3`))?.[1];
    return url ? [{ gender, url }] : [];
  });

const labels: Record<Gender, string> = { female: "Hear the female voice", male: "Hear the male voice" };

export function VoiceSamples({ files = recordings }: { files?: Record<string, string> }) {
  const audio = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState<Gender | null>(null);
  const [failed, setFailed] = useState(false);
  const samples = recorded(files);
  if (samples.length === 0) return <p className="mb-4 text-sm text-muted">You hear the voice when you call your assistant’s number.</p>;

  const toggle = (gender: Gender, url: string) => {
    const player = audio.current;
    if (!player) return;
    if (playing === gender) return player.pause();
    setFailed(false);
    player.src = url;
    setPlaying(gender);
    player.play().catch(() => { setPlaying(null); setFailed(true); });
  };
  return (
    <div className="mb-4">
      <div className="flex flex-wrap gap-3">
        {samples.map(({ gender, url }) => (
          <button key={gender} type="button" onClick={() => toggle(gender, url)}
            className="inline-flex min-h-11 items-center gap-2 rounded-md border border-line px-4 font-medium hover:border-accent hover:text-accent">
            {playing === gender ? <Pause size={16} aria-hidden /> : <Play size={16} aria-hidden />}
            {playing === gender ? "Stop" : labels[gender]}
          </button>
        ))}
      </div>
      <audio ref={audio} onPause={() => setPlaying(null)} onEnded={() => setPlaying(null)} />
      <p className="mt-2 text-sm text-muted">Recorded from a phone call, so it sounds as it does to a caller. The words are a sample, not your greeting.</p>
      <div role="alert">{failed && <p className="text-sm text-bad">The recording couldn’t be played.</p>}</div>
    </div>
  );
}
