import { useQuery } from "@tanstack/react-query";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { Approval, CallItem } from "../../services/api";
import { OwnersOnly } from "./OwnersOnly";
import { CallList, Decisions } from "./parts";

export function Messages() {
  return <OwnersOnly title="Messages"><Inbox /></OwnersOnly>;
}

function Inbox() {
  const { api, key } = useBusiness();
  const approvals = useQuery({ queryKey: [...key, "approvals"], queryFn: () => api.get<Approval[]>("/approvals?status=pending") });
  // Not plain "calls": Call History keeps its pages there, in another shape.
  const calls = useQuery({ queryKey: [...key, "calls", "latest"], queryFn: () => api.get<CallItem[]>("/calls") });
  return (
    <div className="space-y-8">
      <section aria-labelledby="waiting">
        <h2 id="waiting" className="mb-2 font-medium">Waiting for your decision</h2>
        {!approvals.data ? <Loading error={approvals.error} retry={approvals.refetch} /> : approvals.data.length === 0
          ? <p className="text-muted">Nothing is waiting.</p>
          : <Decisions approvals={approvals.data} invalidate={[[...key, "approvals"], [...key, "dashboard"], [...key, "calls"]]} />}
      </section>
      <section aria-labelledby="left">
        <h2 id="left" className="mb-2 font-medium">Messages left by callers</h2>
        {calls.data
          ? <CallList calls={calls.data.filter((c) => c.summary?.message)} empty="No messages in your latest 50 calls." />
          : <Loading error={calls.error} retry={calls.refetch} />}
      </section>
    </div>
  );
}
