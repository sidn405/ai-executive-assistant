import type { Setup } from "../services/api";

export function SetupProgress({ setup: { done, total } }: { setup: Setup }) {
  return (
    <div>
      <p className="mb-2 text-sm font-medium">{done} of {total} steps done</p>
      <div role="progressbar" aria-label="Setup" aria-valuemin={0} aria-valuemax={total} aria-valuenow={done} className="h-2 overflow-hidden rounded-full bg-line">
        <div className="h-full rounded-full bg-accent" style={{ width: `${(done / total) * 100}%` }} />
      </div>
    </div>
  );
}
