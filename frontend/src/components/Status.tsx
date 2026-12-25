import { textButton } from "./Form";

/** What to show while a page's data is missing. */
export function Loading({ error, retry }: { error: Error | null; retry: () => unknown }) {
  if (!error) return <p className="text-muted">Loading…</p>;
  return (
    <div role="alert">
      <p className="text-bad">{error.message}</p>
      <button type="button" onClick={() => void retry()} className={textButton}>Try again</button>
    </div>
  );
}

export function ReadOnlyNote({ only = "Only an owner or admin can make changes here." }: { only?: string }) {
  return <p className="mb-6 text-sm text-muted">{only}</p>;
}
