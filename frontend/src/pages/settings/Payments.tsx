import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { useSearchParams } from "react-router";
import { FormError } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { OnlinePayments } from "../../services/api";
import { button, quiet } from "../customers/Customers";

/** The business's own Stripe account, where its customers' card payments go. */
export function Payments() {
  const { api, key, business } = useBusiness();
  const queryClient = useQueryClient();
  const [search, setSearch] = useSearchParams();
  const queryKey = [...key, "online-payments"];
  const allowed = business.role !== "member";
  const found = useQuery({ queryKey, queryFn: () => api.get<OnlinePayments>("/online-payments"), enabled: allowed });
  const store = (saved: OnlinePayments) => { queryClient.setQueryData(queryKey, saved); };
  const connect = useMutation({
    mutationFn: () => api.post<{ url: string }>("/online-payments/connect", {}),
    onSuccess: ({ url }) => { window.location.assign(url); },
  });
  const refresh = useMutation({ mutationFn: () => api.post<OnlinePayments>("/online-payments/refresh", {}), onSuccess: store });
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => api.put<OnlinePayments>("/online-payments/enabled", { enabled }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: key }),
  });
  const back = search.has("back");
  const again = search.has("again");
  const check = refresh.mutate;
  useEffect(() => { // just back from Stripe: ask once how the account stands
    if (!back) return;
    check();
    setSearch({}, { replace: true });
  }, [back, check, setSearch]);

  if (!allowed) return <p className="text-muted">Only an owner or admin can see how payments are set up.</p>;
  if (!found.data) return <Loading error={found.error} retry={found.refetch} />;
  const { mode, state, enabled, fee_bp } = found.data;
  const owner = business.role === "owner";
  if (mode === "off") return <p className="text-muted">Taking card payments from your customers isn’t available on this site yet.</p>;
  const busy = connect.isPending || connect.isSuccess || refresh.isPending || toggle.isPending;
  return (
    <section aria-labelledby="online-payments" className="max-w-2xl">
      <h2 id="online-payments" className="mb-2 text-lg font-medium">Let customers pay invoices by card</h2>
      <p className="mb-4 text-muted">
        The money goes straight to your own Stripe account. The site keeps {fee_bp / 100}% of each payment, and Stripe charges its own card fee.
        You make refunds in your Stripe dashboard; the {fee_bp / 100}% isn’t returned automatically.
      </p>
      {mode !== "live" && <p className="mb-4 rounded-md border border-line p-3 text-sm text-warn">Test mode: no real money is taken from anyone.</p>}
      {again && state !== "ready" && <p className="mb-4">That Stripe page had expired. Continue below to open a new one.</p>}
      <p className="mb-4 font-medium" role="status">
        {state === "none" && "Not connected"}
        {state === "unfinished" && "Stripe still needs some details from you"}
        {state === "checking" && "Stripe is checking your details, or needs something more"}
        {state === "ready" && (enabled ? "On: customers can pay by card" : "Off: payment links don’t work")}
      </p>
      <FormError error={connect.error ?? refresh.error ?? toggle.error} />
      {!owner ? <p className="text-muted">Only the owner can change this.</p> : (
        <div className="flex flex-wrap gap-3">
          {state !== "ready" && (
            <button type="button" className={button} disabled={busy} onClick={() => connect.mutate()}>
              {connect.isPending ? "One moment…" : state === "none" ? "Connect Stripe" : "Continue with Stripe"}
            </button>
          )}
          {(state === "unfinished" || state === "checking") && (
            <button type="button" className={quiet} disabled={busy} onClick={() => refresh.mutate()}>Check again</button>
          )}
          {state === "ready" && (
            <button type="button" className={enabled ? quiet : button} disabled={busy} onClick={() => toggle.mutate(!enabled)}>
              {enabled ? "Stop taking card payments" : "Turn on card payments"}
            </button>
          )}
        </div>
      )}
      <p className="mt-6 text-sm text-muted">
        Your assistant never takes card numbers. When a caller wants to pay an invoice, it drafts an email with the payment link, and you check and send it.
      </p>
    </section>
  );
}
