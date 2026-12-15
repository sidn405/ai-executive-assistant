import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { CallItem, CustomerItem } from "../../services/api";
import { OwnersOnly } from "../calls/OwnersOnly";
import { CallList, when } from "../calls/parts";

const name = (c: CustomerItem) => c.display_name ?? c.phones[0] ?? "Name not given";

export function Customers() {
  return <OwnersOnly title="Customers"><CustomerList /></OwnersOnly>;
}

function CustomerList() {
  const { api, key } = useBusiness();
  const customers = useQuery({ queryKey: [...key, "customers"], queryFn: () => api.get<CustomerItem[]>("/customers") });
  if (!customers.data) return <Loading error={customers.error} retry={customers.refetch} />;
  if (customers.data.length === 0) {
    return <p className="rounded-lg border border-line bg-surface p-5 text-muted">No customers yet. A caller becomes one by their phone number.</p>;
  }
  return (
    <>
      <ul className="rounded-lg border border-line bg-surface px-5 py-1">
        {customers.data.map((c) => (
          <li key={c.id} className="border-b border-line last:border-0">
            <Link to={`/customers/${c.id}`} className="flex flex-col gap-1 py-3 hover:text-accent sm:flex-row sm:items-baseline sm:gap-4">
              <span className="min-w-0 flex-1">
                <span className="font-medium">{name(c)}</span>
                {c.display_name && c.phones.length > 0 && <span className="text-sm text-muted"> · {c.phones.join(", ")}</span>}
              </span>
              <span className="shrink-0 text-sm text-muted">
                {c.calls === 1 ? "1 call" : `${c.calls} calls`}
                {c.last_call_at && <> · last <time dateTime={c.last_call_at}>{when.format(new Date(c.last_call_at))}</time></>}
              </span>
            </Link>
          </li>
        ))}
      </ul>
      <p className="mt-3 text-sm text-muted">Full customer records, with notes, email and merging duplicates, come in Phase 3.</p>
    </>
  );
}

export function CustomerDetail() {
  return <OwnersOnly title="Customer"><Customer /></OwnersOnly>;
}

function Customer() {
  const { id = "" } = useParams();
  const { api, key } = useBusiness();
  const customer = useQuery({ queryKey: [...key, "customers", id], queryFn: () => api.get<CustomerItem>(`/customers/${id}`) });
  const calls = useQuery({ queryKey: [...key, "calls", "customer", id], queryFn: () => api.get<CallItem[]>(`/calls?customer_id=${id}`) });
  if (!customer.data) return <Loading error={customer.error} retry={customer.refetch} />;
  const c = customer.data;
  return (
    <div className="space-y-6">
      <header>
        <p className="text-lg font-medium">{name(c)}</p>
        <p className="text-sm text-muted">
          {c.phones.join(", ") || "No phone number"} · first seen <time dateTime={c.first_seen_at}>{when.format(new Date(c.first_seen_at))}</time>
        </p>
      </header>
      <section aria-labelledby="calls">
        <h2 id="calls" className="mb-2 font-medium">Calls</h2>
        {calls.data ? <CallList calls={calls.data} empty="No calls." /> : <Loading error={calls.error} retry={calls.refetch} />}
      </section>
    </div>
  );
}
