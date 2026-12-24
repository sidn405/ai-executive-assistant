import { useMutation, useQuery } from "@tanstack/react-query";
import { useLocation, useSearchParams } from "react-router";
import { FormError } from "../components/Form";
import { api, type Bill } from "../services/api";
import { formatMoney } from "../services/money";

const longDate = new Intl.DateTimeFormat("en-US", { month: "long", day: "numeric", year: "numeric" });
const LOOKS = 10; // how often to ask again for a payment that hasn't shown up yet

/** What a customer sees after opening an invoice's payment link. No sign-in: the link is the key. */
export function Pay() {
  const token = useLocation().hash.slice(1);
  const done = useSearchParams()[0].get("done") === "1";
  const bill = useQuery({
    queryKey: ["pay", token, done],
    queryFn: () => api.post<Bill>("/pay/view", { token, check: done }),
    enabled: token.length >= 20,
    retry: false,
    staleTime: 0,
    refetchInterval: ({ state }) => done && state.data && ["payable", "processing"].includes(state.data.state) && state.dataUpdateCount < LOOKS ? 3000 : false,
  });
  const start = useMutation({
    mutationFn: () => api.post<{ url: string | null }>("/pay/start", { token }),
    onSuccess: ({ url }) => { if (url) window.location.assign(url); else void bill.refetch(); },
  });
  if (token.length < 20) return <Message title="This link is incomplete">Open it again from the email, or copy the whole address.</Message>;
  if (bill.error && !bill.data) {
    return (
      <Message title="This invoice can’t be shown">
        {bill.error.message}
        <button type="button" onClick={() => void bill.refetch()} className="mt-3 block min-h-11 font-medium text-accent underline">Try again</button>
      </Message>
    );
  }
  if (!bill.data) return <p className="text-muted">Loading…</p>;
  const { business, number, total_cents, currency, due_on, state, mode } = bill.data;
  const amount = formatMoney(total_cents, currency);
  return (
    <>
      {mode !== "live" && <p className="mb-4 rounded-md border border-line p-3 text-sm text-warn">This is a test page. No real money is taken, so don’t use a real card.</p>}
      <p className="text-sm text-muted">Invoice {number}</p>
      <h1 className="mb-4 text-xl font-semibold break-words">{business}</h1>
      <p className="text-3xl font-semibold tabular-nums">{amount}</p>
      {state === "payable" && due_on && <p className="mt-1 text-muted">Due {longDate.format(new Date(`${due_on}T12:00:00`))}</p>}
      <div className="mt-6" role="status">
        {state === "paid" && <p className="font-medium text-good">Paid. Thank you.</p>}
        {state === "processing" && <p>Your payment is being processed. You don’t need to pay again.</p>}
        {state === "void" && <p>This invoice was cancelled, so there is nothing to pay.</p>}
        {state === "unavailable" && <p>This invoice can’t be paid by card right now. Please contact {business}.</p>}
        {state === "payable" && done && <p className="mb-4">We’re checking for your payment. If you finished paying, it will show here shortly. Please don’t pay twice.</p>}
      </div>
      {state === "payable" && (
        <>
          <FormError error={start.error} />
          <button type="button" disabled={start.isPending || start.data?.url != null} onClick={() => start.mutate()}
            className={`min-h-11 w-full rounded-md px-4 font-medium ${done ? "border border-line hover:bg-canvas" : "bg-accent text-surface hover:bg-accent-strong"}`}>
            {start.isPending ? "One moment…" : `Pay ${amount} by card`}
          </button>
          <p className="mt-3 text-sm text-muted">You pay on Stripe’s secure page. Your card details go to Stripe, not to us or to {business}.</p>
        </>
      )}
    </>
  );
}

function Message({ title, children }: { title: string; children: React.ReactNode }) {
  return <><h1 className="mb-2 text-xl font-semibold">{title}</h1><div role="alert" className="text-muted">{children}</div></>;
}
