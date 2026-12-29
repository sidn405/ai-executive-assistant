import { Link } from "react-router";
import { useUnfinishedSetup } from "../hooks/useSetup";

/** The way back to the guided page from any other, such as after paying or signing in to a calendar. */
export function SetupReminder() {
  const setup = useUnfinishedSetup();
  if (!setup) return null;
  return (
    <p className="mb-6 flex flex-wrap items-center gap-x-4 rounded-lg border border-line bg-surface px-4 py-1 text-sm">
      <span>Setting up: {setup.done} of {setup.total} steps done.</span>
      <Link to="/setup" className="inline-flex min-h-11 items-center font-medium text-accent underline">Continue setting up</Link>
    </p>
  );
}
