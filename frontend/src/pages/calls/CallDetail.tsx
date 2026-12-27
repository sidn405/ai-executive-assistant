import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { CallDetail as Detail } from "../../services/api";
import { CallerName } from "./CallerName";
import { OwnersOnly } from "./OwnersOnly";
import { Badges, Decisions, caller, length, when } from "./parts";

const day = new Intl.DateTimeFormat("en-US", { month: "long", day: "numeric", year: "numeric" });
const speakers = { caller: "Caller", owner: "Owner", customer: "Person called", assistant: "Assistant", phone_system: "Phone system" } as const;

export function CallDetail() {
  return <OwnersOnly title="Call"><Call /></OwnersOnly>;
}

function Call() {
  const { id = "" } = useParams();
  const { api, key } = useBusiness();
  const queryKey = [...key, "calls", id];
  const found = useQuery({ queryKey, queryFn: () => api.get<Detail>(`/calls/${id}`) });
  if (!found.data) return <Loading error={found.error} retry={found.refetch} />;
  const call = found.data;
  const who = call.owner ? "owner" : call.direction === "outbound" ? "customer" : "caller";
  return (
    <article className="space-y-8">
      <header>
        <p className="text-lg font-medium">
          {call.customer_id ? <Link to={`/customers/${call.customer_id}`} className="text-accent underline">{caller(call)}</Link> : caller(call)}
        </p>
        <p className="text-sm text-muted">
          {call.from_number && <>{call.from_number} · </>}
          <time dateTime={call.started_at}>{when.format(new Date(call.started_at))}</time>
          {call.duration_seconds !== null && <> · {length(call.duration_seconds)}</>}
        </p>
        <p className="mt-1 flex flex-wrap gap-x-3"><Badges call={call} /></p>
      </header>

      {call.caller_name_differs && call.summary?.caller_name && (
        <CallerName callId={call.id} customerName={call.customer_name} callerName={call.summary.caller_name} invalidate={[queryKey]} />
      )}

      {!call.owner && <section aria-labelledby="summary">
        <h2 id="summary" className="mb-2 font-medium">Summary</h2>
        {call.summary ? (
          <div className="space-y-3 rounded-lg border border-line bg-surface p-5">
            <p className="whitespace-pre-wrap break-words">{call.summary.summary}</p>
            {call.summary.message && (
              <div><h3 className="text-sm font-medium text-muted">Message for you</h3><p className="whitespace-pre-wrap break-words">{call.summary.message}</p></div>
            )}
          </div>
        ) : <p className="text-muted">Not written yet. It usually appears about a minute after the call ends.</p>}
      </section>}

      {call.approvals.length > 0 && (
        <section aria-labelledby="decisions">
          <h2 id="decisions" className="mb-2 font-medium">Waiting for your decision</h2>
          <Decisions approvals={call.approvals} invalidate={[queryKey, [...key, "approvals"], [...key, "dashboard"]]} />
        </section>
      )}

      <section aria-labelledby="transcript">
        <h2 id="transcript" className="mb-2 font-medium">What was said</h2>
        {call.transcript ? (
          <>
            <ol className="space-y-2 rounded-lg border border-line bg-surface p-5">
              {call.transcript.map((line, n) => (
                <li key={n} className={line.speaker === "phone_system" ? "text-sm text-muted" : ""}>
                  <span className="font-medium">{speakers[line.speaker === "caller" ? who : line.speaker]}: </span>
                  <span className="whitespace-pre-wrap break-words">{line.text}</span>
                </li>
              ))}
            </ol>
            <p className="mt-2 text-sm text-muted">Kept until {day.format(new Date(call.transcript_expires_at))}, as set under Business details, then erased.</p>
          </>
        ) : <p className="text-muted">No transcript: nothing was said, or it was erased after the period set under Business details.</p>}
      </section>
    </article>
  );
}
