import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useDeferredValue, useId, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { Field, FormError, TextArea, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { CustomerItem } from "../../services/api";
import { OwnersOnly } from "../calls/OwnersOnly";
import { when } from "../calls/parts";

export const button = "min-h-11 rounded-md bg-accent px-4 font-medium text-surface disabled:opacity-60";
export const quiet = "min-h-11 rounded-md border border-line px-4 font-medium hover:border-accent hover:text-accent disabled:opacity-60";

export const contacts = (c: CustomerItem, kind: "phone" | "email") => c.contacts.filter((x) => x.kind === kind).map((x) => x.value);
export const name = (c: CustomerItem) => c.display_name ?? contacts(c, "phone")[0] ?? contacts(c, "email")[0] ?? "Name not given";

/** Search as the owner types. Shared by the list and by choosing a duplicate to merge. */
export function useCustomers(q: string) {
  const { api, key } = useBusiness();
  const search = useDeferredValue(q.trim());
  return useQuery({
    queryKey: [...key, "customers", "list", search],
    queryFn: () => api.get<CustomerItem[]>(`/customers${search ? `?q=${encodeURIComponent(search)}` : ""}`),
    placeholderData: (previous) => previous,
  });
}

export function Customers() {
  return <OwnersOnly title="Customers"><CustomerList /></OwnersOnly>;
}

function CustomerList() {
  const [q, setQ] = useState("");
  const [adding, setAdding] = useState(false);
  const customers = useCustomers(q);
  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
        <div className="min-w-0 flex-1">
          <label htmlFor="customer-search" className="mb-1 block text-sm font-medium">Search</label>
          <input id="customer-search" type="search" value={q} onChange={(e) => setQ(e.target.value)} maxLength={200}
            placeholder="Name, phone number or email" className="min-h-11 w-full rounded-md border border-line bg-canvas px-3 text-base" />
        </div>
        {!adding && <button type="button" className={button} onClick={() => setAdding(true)}>Add a customer</button>}
      </div>
      {adding && <NewCustomer close={() => setAdding(false)} />}
      {!customers.data ? <Loading error={customers.error} retry={customers.refetch} /> : customers.data.length === 0 ? (
        <p className="rounded-lg border border-line bg-surface p-5 text-muted">
          {q.trim() ? "No customer matches." : "No customers yet. A caller becomes one by their phone number, or add one yourself."}
        </p>
      ) : (
        <ul className="rounded-lg border border-line bg-surface px-5 py-1">
          {customers.data.map((c) => (
            <li key={c.id} className="border-b border-line last:border-0">
              <Link to={`/customers/${c.id}`} className="flex flex-col gap-1 py-3 hover:text-accent sm:flex-row sm:items-baseline sm:gap-4">
                <span className="min-w-0 flex-1">
                  <span className="font-medium">{name(c)}</span>
                  {c.display_name && c.contacts.length > 0 && (
                    <span className="block truncate text-sm text-muted">{c.contacts.map((x) => x.value).join(", ")}</span>
                  )}
                </span>
                <span className="shrink-0 text-sm text-muted">
                  {c.calls === 1 ? "1 call" : `${c.calls} calls`}
                  {c.last_call_at && <> · last <time dateTime={c.last_call_at}>{when.format(new Date(c.last_call_at))}</time></>}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function NewCustomer({ close }: { close: () => void }) {
  const { api, key } = useBusiness();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const create = useMutation({
    mutationFn: (body: Record<string, string>) => api.post<CustomerItem>("/customers", body),
    onSuccess: async (made) => {
      await queryClient.invalidateQueries({ queryKey: [...key, "customers"] });
      void navigate(`/customers/${made.id}`);
    },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    create.mutate(Object.fromEntries(["display_name", "phone", "email", "address"].map((f) => [f, String(form.get(f))])));
  };
  return (
    <form onSubmit={submit} className="rounded-lg border border-line bg-surface p-5">
      <h2 className="mb-4 font-medium">Add a customer</h2>
      <Field label="Name" name="display_name" maxLength={200} autoComplete="off" />
      <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
        <Field label="Phone (optional)" name="phone" type="tel" required={false} autoComplete="off" />
        <Field label="Email (optional)" name="email" type="email" required={false} autoComplete="off" />
      </div>
      <TextArea label="Address (optional)" name="address" maxLength={500} rows={2} />
      <FormError error={create.error} />
      <div className="flex gap-3">
        <button type="submit" disabled={create.isPending} className={button}>{create.isPending ? "One moment…" : "Add customer"}</button>
        <button type="button" onClick={close} className={quiet}>Cancel</button>
      </div>
    </form>
  );
}

/** Search for a customer and choose one, or remove the choice. */
export function CustomerPicker({ chosen, choose, label = "Customer (optional)" }: {
  chosen: CustomerItem | null; choose: (c: CustomerItem | null) => void; label?: string;
}) {
  const [q, setQ] = useState("");
  const found = useCustomers(q);
  const id = useId();
  if (chosen) {
    return <p className="mb-4">For <span className="font-medium">{name(chosen)}</span> <button type="button" className={textButton} onClick={() => choose(null)}>Remove</button></p>;
  }
  return (
    <div className="mb-4">
      <label htmlFor={id} className="mb-1 block text-sm font-medium">{label}</label>
      <input id={id} type="search" value={q} onChange={(e) => setQ(e.target.value)} maxLength={200}
        placeholder="Name, phone number or email" className="min-h-11 w-full rounded-md border border-line bg-canvas px-3 text-base" />
      {q.trim() && found.data && (
        <ul className="mt-2">
          {found.data.slice(0, 8).map((c) => (
            <li key={c.id}><button type="button" className={textButton} onClick={() => choose(c)}>{name(c)}</button></li>
          ))}
        </ul>
      )}
    </div>
  );
}
