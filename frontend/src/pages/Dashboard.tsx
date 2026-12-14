import { useQuery } from "@tanstack/react-query";
import { fetchReadiness, type Readiness } from "../services/health";

const statusText = {
  up: { label: "Connected", color: "text-good" },
  down: { label: "Not reachable", color: "text-bad" },
  not_configured: { label: "Not set up", color: "text-warn" },
} as const;

const providerNames: Record<string, string> = { llm: "Claude", mail: "Email sending" };

function Row({ name, status }: { name: string; status: keyof typeof statusText }) {
  return (
    <div className="flex justify-between gap-4 border-b border-line py-3 last:border-0">
      <dt>{name}</dt>
      <dd className={`font-medium ${statusText[status].color}`}>{statusText[status].label}</dd>
    </div>
  );
}

function SystemStatus({ data }: { data: Readiness }) {
  return (
    <>
      <dl className="rounded-lg border border-line bg-surface px-5 py-1">
        <Row name="API" status="up" />
        <Row name="Database" status={data.database} />
        <Row name="Redis" status={data.redis} />
      </dl>
      {data.mocked_providers.length > 0 && (
        <p className="mt-4 text-sm text-warn">
          Development mocks in use: {data.mocked_providers.map((p) => providerNames[p] ?? p).join(", ")}.
          Nothing is sent to the real services.
        </p>
      )}
    </>
  );
}

export function Dashboard() {
  const { data, isPending, isError, refetch } = useQuery({
    queryKey: ["readiness"],
    queryFn: fetchReadiness,
    refetchInterval: 10_000,
    retry: false,
  });

  return (
    <div className="max-w-2xl">
      <h1 className="text-2xl font-semibold">Dashboard</h1>
      <p className="mt-2 text-muted">
        Calls, appointments and tasks will appear here as each part is built. For now, this page shows whether the system is running.
      </p>
      <h2 className="mt-8 mb-3 font-medium">System status</h2>
      <div aria-live="polite">
        {isPending && <p className="text-muted">Checking…</p>}
        {isError && (
          <div className="rounded-lg border border-line bg-surface p-5">
            <p className="text-bad">The API isn’t answering. Check that the backend is running.</p>
            <button type="button" onClick={() => void refetch()} className="mt-3 min-h-11 font-medium text-accent underline">
              Try again
            </button>
          </div>
        )}
        {data && !isError && <SystemStatus data={data} />}
      </div>
    </div>
  );
}
