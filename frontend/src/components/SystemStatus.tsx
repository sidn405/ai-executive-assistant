import { useQuery } from "@tanstack/react-query";
import { fetchReadiness } from "../services/health";
import { textButton } from "./Form";

const statusText = {
  up: { label: "Connected", color: "text-good" },
  down: { label: "Not reachable", color: "text-bad" },
  not_configured: { label: "Not set up", color: "text-warn" },
} as const;

const faultNames: Record<string, string> = { claude_off: "Claude switched off", relay_off: "live calls switched off" };
const providerNames: Record<string, string> = {
  llm: "Claude", mail: "Email sending", telephony: "Phone calls", embeddings: "Document search by meaning", calendar: "Practice calendar", billing: "Payments",
};

function Row({ name, status }: { name: string; status: keyof typeof statusText }) {
  return (
    <div className="flex justify-between gap-4 border-b border-line py-3 last:border-0">
      <dt>{name}</dt>
      <dd className={`font-medium ${statusText[status].color}`}>{statusText[status].label}</dd>
    </div>
  );
}

/** One quiet line while everything works, and the details when something doesn't. */
export function SystemStatus() {
  const { data, isPending, isError, refetch } = useQuery({
    queryKey: ["readiness"], queryFn: fetchReadiness, refetchInterval: 30_000, retry: false,
  });
  return (
    <section aria-label="System status" aria-live="polite" className="mt-10 max-w-2xl border-t border-line pt-5 text-sm">
      {isPending && <p className="text-muted">Checking the system…</p>}
      {isError && (
        <>
          <p className="text-bad">The system isn’t answering.</p>
          <button type="button" onClick={() => void refetch()} className={textButton}>Try again</button>
        </>
      )}
      {data && !isError && (data.status === "ready" ? <p className="text-muted">Database and Redis are connected.</p> : (
        <dl className="rounded-lg border border-line bg-surface px-5 py-1">
          <Row name="Database" status={data.database} />
          <Row name="Redis" status={data.redis} />
        </dl>
      ))}
      {data && !isError && data.mocked_providers.length > 0 && (
        <p className="mt-2 text-warn">
          Development mocks in use: {data.mocked_providers.map((p) => providerNames[p] ?? p).join(", ")}.
          Nothing is sent to the real services.
        </p>
      )}
      {data && !isError && data.faults.length > 0 && (
        <p className="mt-2 font-medium text-bad">
          Fault switch on for testing: {data.faults.map((f) => faultNames[f] ?? f).join(", ")}.
        </p>
      )}
    </section>
  );
}
