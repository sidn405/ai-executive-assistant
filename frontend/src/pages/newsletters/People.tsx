import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useDeferredValue, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Checkbox, Field, FormError, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { NewsletterPerson } from "../../services/api";
import { button } from "../customers/Customers";

const day = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" });
const on = (at: string | null) => (at ? day.format(new Date(at)) : "");
const SHOWN = 1000; // the server lists this many
const MOST = 200; // the server takes this many at once

function standing(p: NewsletterPerson) {
  if (p.state === "agreed") return `Agreed ${on(p.agreed_at)}: ${p.how}`;
  if (p.state === "unsubscribed") return `Unsubscribed ${on(p.ended_at)}. Only they can undo this, from an email they already have.`;
  if (p.state === "undeliverable") return `Off the list since ${on(p.ended_at)}: emails to this address come back. Ask them for one that works.`;
  if (p.state === "removed") return `You took them off ${on(p.ended_at)}`;
  return "Hasn’t agreed";
}

function usePeople(customerId?: string, q = "") {
  const search = useDeferredValue(q.trim());
  const { api, key } = useBusiness();
  return useQuery({
    queryKey: [...key, "newsletters", "people", customerId ?? "all", search],
    queryFn: () => api.get<NewsletterPerson[]>(`/newsletters/people${customerId ? `?customer_id=${customerId}` : search ? `?q=${encodeURIComponent(search)}` : ""}`),
    placeholderData: (previous) => previous,
  });
}

function useChanges() {
  const { api, key } = useBusiness();
  const queryClient = useQueryClient();
  const onSuccess = () => { void queryClient.invalidateQueries({ queryKey: [...key, "newsletters"] }); };
  return {
    add: useMutation({ mutationFn: (body: { emails: string[]; how: string }) => api.post("/newsletters/people/agreed", { ...body, confirmed: true }), onSuccess }),
    remove: useMutation({ mutationFn: (email: string) => api.post("/newsletters/people/remove", { email }), onSuccess }),
  };
}

/** Records that people agreed. The person recording it says so, and how. */
function Record({ emails, done }: { emails: string[]; done?: () => void }) {
  const { add } = useChanges();
  const one = emails.length === 1;
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const how = String(new FormData(event.currentTarget).get("how"));
    add.mutate({ emails, how }, { onSuccess: done });
  };
  return (
    <form onSubmit={submit} className="mt-4 border-t border-line pt-4">
      <Field label={one ? "How they agreed" : `How these ${emails.length} people agreed`} name="how" maxLength={200} autoComplete="off" hint="Such as in person, or on a form they signed. Kept as your record" />
      <Checkbox label={`${one ? "This person" : "Each of them"} agreed to get newsletters and flyers from us`} name="confirmed" required />
      <FormError error={add.error} />
      <button type="submit" className={`${button} mt-2`} disabled={add.isPending || emails.length > MOST}>{add.isPending ? "One moment…" : "Add to the list"}</button>
      {emails.length > MOST && <p className="mt-2 text-sm text-warn">Choose up to {MOST} at a time.</p>}
    </form>
  );
}

export function People({ audience }: { audience: number }) {
  const [q, setQ] = useState("");
  const people = usePeople(undefined, q);
  const { remove } = useChanges();
  const [chosen, setChosen] = useState<string[]>([]);
  if (!people.data) return <Loading error={people.error} retry={people.refetch} />;
  const agreed = people.data.filter((p) => p.state === "agreed");
  const others = people.data.filter((p) => p.state !== "agreed");
  const fixed = (p: NewsletterPerson) => p.state === "unsubscribed" || p.state === "undeliverable";
  const picked = chosen.filter((e) => others.some((p) => p.email === e && !fixed(p)));
  const toggle = (email: string) => setChosen((all) => (all.includes(email) ? all.filter((e) => e !== email) : [...all, email]));
  const list = "max-h-96 overflow-y-auto rounded-lg border border-line bg-surface px-5 py-1";
  return (
    <>
      <p className="mb-4 text-muted">
        Only people who agreed get newsletters and flyers. Being a customer isn’t enough by itself. Everyone can unsubscribe from any email.
      </p>
      <Field label="Search" name="people-search" type="search" value={q} onChange={(e) => setQ(e.target.value)} maxLength={200} required={false} autoComplete="off" placeholder="Name or email" />
      {people.data.length >= SHOWN && <p className="mb-4 text-sm text-muted">Showing the first {SHOWN.toLocaleString("en-US")}. Search to find others.</p>}
      <FormError error={remove.error} />
      <h3 className="mb-2 text-sm font-medium">On the list ({audience.toLocaleString("en-US")})</h3>
      {agreed.length === 0 ? <p className="rounded-lg border border-line bg-surface p-5 text-muted">{audience ? "No one on the list matches." : "Nobody yet."}</p> : (
        <ul className={list}>
          {agreed.map((p) => (
            <li key={p.email} className="flex flex-wrap items-center justify-between gap-x-4 border-b border-line py-2 last:border-0">
              <Who person={p} />
              <button type="button" className={textButton} disabled={remove.isPending} onClick={() => remove.mutate(p.email)} aria-label={`Take off ${p.email}`}>Take off</button>
            </li>
          ))}
        </ul>
      )}
      <h3 className="mt-6 mb-2 text-sm font-medium">Other customers with an email address</h3>
      {others.length === 0 ? <p className="rounded-lg border border-line bg-surface p-5 text-muted">None.</p> : (
        <>
          <ul className={list}>
            {others.map((p) => (
              <li key={p.email} className="flex items-center gap-3 border-b border-line py-2 last:border-0">
                {fixed(p) ? <span className="w-5 shrink-0" /> : (
                  <label className="flex min-h-11 shrink-0 items-center">
                    <input type="checkbox" className="size-5 accent-accent" checked={picked.includes(p.email)} onChange={() => toggle(p.email)} aria-label={`Choose ${p.email}`} />
                  </label>
                )}
                <Who person={p} />
              </li>
            ))}
          </ul>
          {picked.length > 0 && <Record emails={picked} done={() => setChosen([])} />}
        </>
      )}
    </>
  );
}

function Who({ person: p }: { person: NewsletterPerson }) {
  return (
    <div className="min-w-0 flex-1">
      <p className="break-words"><Link to={`/customers/${p.customer_id}`} className="font-medium hover:text-accent">{p.name ?? "Name not given"}</Link> <span className="text-muted">{p.email}</span></p>
      <p className="text-sm break-words text-muted">{standing(p)}</p>
    </div>
  );
}

/** On a customer's own page. */
export function CustomerNewsletters({ id }: { id: string }) {
  const people = usePeople(id);
  const { remove } = useChanges();
  if (people.data?.length === 0) return null;
  return (
    <section aria-labelledby="newsletters">
      <h2 id="newsletters" className="mb-2 font-medium">Newsletters</h2>
      {!people.data ? <Loading error={people.error} retry={people.refetch} /> : (
        <ul className="space-y-6 rounded-lg border border-line bg-surface p-5">
          {people.data.map((p) => (
            <li key={p.email}>
              <p className="break-words">{p.email}</p>
              <p className="text-sm break-words text-muted">{standing(p)}</p>
              {p.state === "agreed" && <button type="button" className={textButton} disabled={remove.isPending} onClick={() => remove.mutate(p.email)}>Take off the list</button>}
              {(p.state === "not_asked" || p.state === "removed") && <Record emails={[p.email]} />}
            </li>
          ))}
        </ul>
      )}
      <FormError error={remove.error} />
    </section>
  );
}
