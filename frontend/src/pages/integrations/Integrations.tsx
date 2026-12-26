import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router";
import { FormError, textButton } from "../../components/Form";
import { Loading, ReadOnlyNote } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { Integrations as Found } from "../../services/api";
import { when } from "../calls/parts";
import { OwnersOnly } from "../calls/OwnersOnly";
import { button, quiet } from "../customers/Customers";

type Books = Found["quickbooks"];
type Zaps = Found["zapier"];

const card = "rounded-lg border border-line bg-surface p-5";
const at = (iso: string) => when.format(new Date(iso));

const refused: Record<string, string> = {
  sign_in_expired: "That sign-in took too long or was started in another browser. Please try again.",
  sign_in_cancelled: "The sign-in was cancelled, so nothing was connected.",
  quickbooks_connected: "QuickBooks is already connected.",
  plan_no_quickbooks: "Your plan doesn’t include QuickBooks.",
  not_allowed: "Only the owner can connect QuickBooks.",
};

const problems: Record<Books["failed"][number]["problem"], string> = {
  currency: "Your QuickBooks company uses another currency than this invoice.",
  sales_tax_off: "This invoice has sales tax, but sales tax is turned off in QuickBooks. Turn it on there, then try again.",
  number_taken: "Another invoice in QuickBooks already has this number.",
  name_taken: "A supplier or employee in QuickBooks already has this customer’s name. Rename one, then try again.",
  no_income_account: "QuickBooks has no income account to put sales in. Add one there, then try again.",
  total_differs: "It was added, but QuickBooks worked out another total. Check it there.",
  deleted_there: "It was deleted in QuickBooks, so this change couldn’t be made there.",
  paid_there: "It was voided here, but QuickBooks has a payment for it, so it was left alone there.",
  unavailable: "QuickBooks couldn’t be reached after several tries.",
  refused: "QuickBooks refused it.",
};

const events: Record<Zaps["events"][number], string> = {
  customer_added: "a new customer", lead_added: "a new lead", lead_won: "a lead won", appointment_confirmed: "a confirmed appointment",
  quote_accepted: "an accepted quote", invoice_issued: "an issued invoice", invoice_paid: "a paid invoice",
  caller_message: "a message from a caller", task_added: "a new task", task_done: "a finished task",
};

const list = (words: string[]) => new Intl.ListFormat("en-US").format(words);

function useRefresh() {
  const { key } = useBusiness();
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: [...key, "integrations"] });
}

export function Integrations() {
  return <OwnersOnly title="Integrations"><Board /></OwnersOnly>;
}

function Board() {
  const { api, key, business } = useBusiness();
  const found = useQuery({
    queryKey: [...key, "integrations"], queryFn: () => api.get<Found>("/integrations"),
    refetchInterval: (query) => {
      const books = query.state.data?.quickbooks;
      return books?.waiting && books.connected && books.included && !books.problem ? 5000 : false;
    },
  });
  if (!found.data) return <Loading error={found.error} retry={found.refetch} />;
  const owner = business.role === "owner";
  return (
    <div className="space-y-8">
      <p className="text-muted">Connect the other services your business uses. Each connection opens this business only, and you can end it here at any time.</p>
      {!owner && <ReadOnlyNote only="Only the owner can connect or disconnect these." />}
      <Returned />
      <QuickBooks books={found.data.quickbooks} owner={owner} />
      <Zapier zaps={found.data.zapier} owner={owner} />
      <Elsewhere found={found.data} />
    </div>
  );
}

/** What came of a sign-in at QuickBooks, when the browser is sent back here. */
function Returned() {
  const [params, setParams] = useSearchParams();
  const error = params.get("quickbooks_error");
  if (!error && params.get("connected") !== "quickbooks") return null;
  return (
    <p role={error ? "alert" : "status"} className={`flex items-baseline gap-3 text-sm ${error ? "text-bad" : ""}`}>
      <span className="flex-1">
        {error ? refused[error] ?? "QuickBooks couldn’t be connected. Please try again." : "QuickBooks is connected. Invoices you issue from now on go there."}
      </span>
      <button type="button" className={textButton} onClick={() => setParams({}, { replace: true })}>Dismiss</button>
    </p>
  );
}

function Card({ id, title, state, children }: { id: string; title: string; state: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className={card}>
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-4">
        <h2 id={id} className="text-lg font-medium">{title}</h2>
        <p className="text-sm font-medium text-muted">{state}</p>
      </div>
      {children}
    </section>
  );
}

function NeedsPlan({ plans, owner, children }: { plans: string[]; owner: boolean; children: ReactNode }) {
  return (
    <p className="mb-3 rounded-md border border-warn p-3">
      {children} the {list(plans)} plans.{" "}
      {owner && <Link to="/billing" className="text-accent underline">See plans</Link>}
    </p>
  );
}

function QuickBooks({ books: b, owner }: { books: Books; owner: boolean }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const connect = useMutation({
    mutationFn: () => api.post<{ url: string }>("/integrations/quickbooks/sign-in", {}),
    onSuccess: ({ url }) => { window.location.assign(url); },
  });
  const disconnect = useMutation({ mutationFn: () => api.delete("/integrations/quickbooks"), onSuccess: refresh });
  const again = useMutation({ mutationFn: () => api.post<Found>("/integrations/quickbooks/send", {}), onSuccess: refresh });
  const works = b.connected && !b.problem;
  const state = b.mode === "off" && !b.connected ? "Not available yet" : !b.connected ? "Not connected" : b.problem ? "Needs attention" : "Connected";
  return (
    <Card id="quickbooks" title="QuickBooks Online" state={state}>
      <p className="mb-3 text-muted">
        Copies each invoice you issue to your QuickBooks, with its customer, and marks it paid or void there when it is here.
        Nothing in QuickBooks is read back into this app, and it doesn’t file or work out tax.
      </p>
      {b.mode === "mock" && <p className="mb-3 text-sm text-muted">This is a practice QuickBooks, not a real one: nothing leaves this site.</p>}
      {b.mode === "sandbox" && <p className="mb-3 text-sm text-muted">Test mode: this reaches Intuit’s test companies only, not real books.</p>}
      {!b.included && <NeedsPlan plans={b.plans} owner={owner}>{b.connected ? "Nothing is sent now. QuickBooks comes with" : "QuickBooks comes with"}</NeedsPlan>}
      {b.mode === "off" && !b.connected && <p>QuickBooks isn’t set up on this site yet.</p>}
      {b.connected && (
        <p>
          <span className="font-medium break-words">{b.company_name}</span>
          <span className="text-sm text-muted">
            {b.connected_at && `, since ${at(b.connected_at)}`}. {b.last_sent_at ? `Last sent ${at(b.last_sent_at)}.` : "Nothing sent yet."}
          </span>
        </p>
      )}
      {b.problem && (
        <p role="alert" className="mt-2 text-bad">
          QuickBooks no longer accepts the sign-in, so nothing is sent. {owner ? "Connect again to carry on." : "The owner has to connect it again."}
        </p>
      )}
      {b.connected && b.waiting > 0 && (
        <p role="status" className="mt-2 text-sm text-muted">{b.waiting === 1 ? "1 invoice is" : `${b.waiting} invoices are`} waiting to be sent.</p>
      )}
      {b.connected && b.failures > 0 && (
        <div className="mt-4">
          <h3 className="mb-2 font-medium">{b.failures === 1 ? "1 invoice needs a look" : `${b.failures} invoices need a look`}</h3>
          <ul className="space-y-2 text-sm">
            {b.failed.map((f) => (
              <li key={f.document_id}>
                <Link to={`/quotes/${f.document_id}`} className="text-accent underline">{f.number ?? "Invoice"}</Link>: {problems[f.problem]}
                {f.problem === "refused" && f.code && ` Its number for this is ${f.code}.`}
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="mt-4 flex flex-wrap items-center gap-3 empty:hidden">
        {owner && b.mode !== "off" && b.included && !works && (
          <button type="button" className={button} disabled={connect.isPending} onClick={() => connect.mutate()}>
            {b.connected ? "Connect again" : "Connect QuickBooks"}
          </button>
        )}
        {works && b.included && b.failures > 0 && (
          <button type="button" className={quiet} disabled={again.isPending} onClick={() => again.mutate()}>Try them again</button>
        )}
        {owner && b.connected && (
          <button type="button" className={textButton} disabled={disconnect.isPending}
            onClick={() => { if (window.confirm("Disconnect QuickBooks? What was sent stays there. New invoices won’t be sent.")) disconnect.mutate(); }}>
            Disconnect QuickBooks
          </button>
        )}
      </div>
      <FormError error={connect.error ?? disconnect.error ?? again.error} />
    </Card>
  );
}

function Zapier({ zaps: z, owner }: { zaps: Zaps; owner: boolean }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [key, setKey] = useState<string>();
  const make = useMutation({
    mutationFn: () => api.post<{ key: string }>("/integrations/zapier/key", {}),
    onSuccess: async (made) => { setKey(made.key); await refresh(); },
  });
  const disconnect = useMutation({
    mutationFn: () => api.delete("/integrations/zapier"),
    onSuccess: async () => { setKey(undefined); await refresh(); },
  });
  const state = !z.app_url && !z.connected ? "Not available yet" : !z.connected ? "Not connected" : z.last_used_at ? "Connected" : "Waiting for Zapier";
  const replace = "Make a new key? The one in use stops at once, and every Zap that uses it, until you enter the new one in Zapier.";
  return (
    <Card id="zapier" title="Zapier" state={state}>
      <p className="mb-3 text-muted">
        Lets your own Zaps hear when something happens here, such as a new lead or a paid invoice, and add customers, leads and tasks.
        A Zap can’t read the rest of your records, send messages or take payments. You need your own Zapier account.
      </p>
      {!z.included && <NeedsPlan plans={z.plans} owner={owner}>{z.connected ? "Your Zaps are stopped. Zapier comes with" : "Zapier comes with"}</NeedsPlan>}
      {!z.app_url && !z.connected && <p>Zapier isn’t set up on this site yet.</p>}
      {key && (
        <div role="group" aria-label="Your new key" className="mb-4 rounded-md border border-warn p-4">
          <p className="mb-2">This is your key. Copy it now: it won’t be shown again. Anyone who has it can do what your Zaps can.</p>
          <code className="block rounded bg-canvas p-2 break-all select-all">{key}</code>
          <ol className="mt-3 list-decimal space-y-1 pl-5 text-sm">
            <li><a href={z.app_url ?? undefined} target="_blank" rel="noreferrer" className="text-accent underline">Add our app in Zapier</a> and accept the invitation.</li>
            <li>Make a Zap, choose our app, and paste the key when Zapier asks for it.</li>
          </ol>
          <button type="button" className={`${quiet} mt-3`} onClick={() => setKey(undefined)}>I’ve saved it</button>
        </div>
      )}
      {z.connected && (
        <p className="text-sm text-muted">
          Key ending {z.key_ending}. {z.last_used_at ? `Last used ${at(z.last_used_at)}.` : "Zapier hasn’t used it yet."}{" "}
          {z.events.length > 0
            ? `${z.events.length === 1 ? "1 Zap is" : `${z.events.length} Zaps are`} told of ${list([...new Set(z.events)].map((e) => events[e]))}.`
            : "No Zap is waiting for news from here."}
        </p>
      )}
      <div className="mt-4 flex flex-wrap items-center gap-3 empty:hidden">
        {owner && z.app_url && z.included && !key && (
          <button type="button" className={z.connected ? quiet : button} disabled={make.isPending}
            onClick={() => { if (!z.connected || window.confirm(replace)) make.mutate(); }}>
            {z.connected ? "Make a new key" : "Connect Zapier"}
          </button>
        )}
        {owner && z.connected && (
          <button type="button" className={textButton} disabled={disconnect.isPending}
            onClick={() => { if (window.confirm("Disconnect Zapier? The key stops at once, and so does every Zap that uses it.")) disconnect.mutate(); }}>
            Disconnect Zapier
          </button>
        )}
      </div>
      <FormError error={make.error ?? disconnect.error} />
    </Card>
  );
}

/** What is connected on other pages, so this one gives the whole picture. */
function Elsewhere({ found }: { found: Found }) {
  const { calendars, calendar_problems, phone_numbers } = found;
  const rows = [
    { to: "/calendar", label: "Your own calendar", state: calendar_problems ? "Needs attention" : calendars ? "Connected" : "Not connected" },
    { to: "/receptionist", label: "Phone number", state: phone_numbers ? "Connected" : "Not connected" },
    { to: "/settings/payments", label: "Card payments from your customers", state: "See Settings" },
  ];
  return (
    <section aria-labelledby="elsewhere">
      <h2 id="elsewhere" className="mb-3 font-medium">Connected on their own pages</h2>
      <ul className="divide-y divide-line rounded-lg border border-line bg-surface">
        {rows.map((r) => (
          <li key={r.to} className="flex flex-wrap items-center justify-between gap-x-4 px-5 py-3">
            <Link to={r.to} className="text-accent underline">{r.label}</Link>
            <span className="text-sm text-muted">{r.state}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
