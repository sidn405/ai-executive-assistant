import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { FormError } from "../../components/Form";
import { useBusiness } from "../../hooks/useBusiness";
import type { Approval, CallItem } from "../../services/api";

export const when = new Intl.DateTimeFormat("en-US", { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

export function length(seconds: number | null) {
  if (seconds === null) return "";
  return seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

export function caller(call: Pick<CallItem, "owner" | "customer_name" | "from_number" | "summary">) {
  if (call.owner) return "Owner";
  return call.customer_name ?? call.summary?.caller_name ?? call.from_number ?? "Withheld number";
}

/** Short labels for what happened on a call. Only what the records say. */
export function Badges({ call }: { call: CallItem }) {
  const badges: { text: string; tone: string }[] = [];
  if (call.direction === "outbound") badges.push({ text: "Your assistant called", tone: "text-accent" });
  if (call.summary?.urgent) badges.push({ text: "Urgent", tone: "text-bad" });
  if (call.screened_as_spam) badges.push({ text: "Ended as spam", tone: "text-muted" });
  if (call.status === "failed") badges.push({ text: "Technical problem", tone: "text-bad" });
  if (call.status === "in_progress" || call.status === "ringing") badges.push({ text: "In progress", tone: "text-accent" });
  if (call.transfer_status === "answered") badges.push({ text: "Put through to you", tone: "text-muted" });
  if (call.transfer_status === "unanswered" || call.transfer_status === "requested") badges.push({ text: "Transfer not answered", tone: "text-warn" });
  if (call.fallback === "message_mode") badges.push({ text: "Message taken without Claude", tone: "text-warn" });
  if (call.fallback === "speech") badges.push({ text: "Message taken by speech recognition", tone: "text-warn" });
  if (call.summary?.source === "mock") badges.push({ text: "[MOCK] practice summary", tone: "text-warn" });
  return (
    <>
      {badges.map((b) => <span key={b.text} className={`text-xs font-medium ${b.tone}`}>{b.text}</span>)}
    </>
  );
}

export function CallList({ calls, empty }: { calls: CallItem[]; empty: string }) {
  if (calls.length === 0) return <p className="rounded-lg border border-line bg-surface p-5 text-muted">{empty}</p>;
  return (
    <ul className="rounded-lg border border-line bg-surface px-5 py-1">
      {calls.map((call) => (
        <li key={call.id} className="border-b border-line last:border-0">
          <Link to={`/calls/${call.id}`} className="flex flex-col gap-1 py-3 hover:text-accent sm:flex-row sm:items-baseline sm:gap-4">
            <span className="min-w-0 flex-1">
              <span className="font-medium">{caller(call)}</span>
              <span className="block truncate text-sm text-muted">{call.owner ? "On the owner’s line, with their PIN" : call.summary?.reason ?? call.summary?.summary ?? "Summary not written yet"}</span>
              <span className="flex flex-wrap gap-x-3"><Badges call={call} /></span>
            </span>
            <span className="shrink-0 text-sm text-muted">
              <time dateTime={call.started_at}>{when.format(new Date(call.started_at))}</time>
              {call.duration_seconds !== null && <> · {length(call.duration_seconds)}</>}
            </span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

const kinds: Record<Approval["kind"], string> = {
  booking: "Booking", quote: "Quote", callback: "Call back", price_exception: "Price exception", other: "Other",
};

/** A request the assistant recorded for the owner. Deciding it books and sends nothing. */
export function Decisions({ approvals, invalidate }: { approvals: Approval[]; invalidate: unknown[][] }) {
  const { api, canEdit } = useBusiness();
  const queryClient = useQueryClient();
  const decide = useMutation({
    mutationFn: ({ id, decision }: { id: string; decision: "approved" | "declined" }) =>
      api.post<Approval>(`/approvals/${id}/decision`, { decision }),
    onSuccess: () => Promise.all(invalidate.map((queryKey) => queryClient.invalidateQueries({ queryKey }))),
  });
  if (approvals.length === 0) return null;
  return (
    <>
      <ul className="rounded-lg border border-line bg-surface px-5 py-1">
        {approvals.map((a) => (
          <li key={a.id} className="flex flex-col gap-2 border-b border-line py-3 last:border-0 sm:flex-row sm:items-center sm:gap-4">
            <span className="min-w-0 flex-1">
              <span className="font-medium">{kinds[a.kind]}</span>
              {(a.customer_name || a.from_number) && <span className="text-muted"> · {a.customer_name ?? a.from_number}</span>}
              <span className="block break-words text-sm">{a.details}</span>
              {a.call_id && <Link to={`/calls/${a.call_id}`} className="text-sm text-accent underline">The call</Link>}
            </span>
            {a.status === "pending" ? (
              canEdit && (
                <span className="flex shrink-0 gap-2">
                  <button type="button" disabled={decide.isPending} onClick={() => decide.mutate({ id: a.id, decision: "approved" })}
                    className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-surface disabled:opacity-50">Approve</button>
                  <button type="button" disabled={decide.isPending} onClick={() => decide.mutate({ id: a.id, decision: "declined" })}
                    className="rounded-md border border-line px-3 py-1.5 text-sm font-medium disabled:opacity-50">Decline</button>
                </span>
              )
            ) : (
              <span className={`shrink-0 text-sm font-medium ${a.status === "approved" ? "text-good" : "text-muted"}`}>
                {a.status === "approved" ? "Approved" : "Declined"}
              </span>
            )}
          </li>
        ))}
      </ul>
      <FormError error={decide.error} />
      <p className="mt-2 text-sm text-muted">Approving or declining only records your decision. It doesn’t book anything or contact the caller: please get in touch with them yourself.</p>
    </>
  );
}
