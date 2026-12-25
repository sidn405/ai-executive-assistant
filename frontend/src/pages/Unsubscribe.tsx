import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocation } from "react-router";
import { FormError } from "../components/Form";
import { api, type SubscriptionStanding } from "../services/api";

/** Opened from a newsletter. Nothing changes until the button is pressed, because mail scanners open every link. */
export function Unsubscribe() {
  const token = useLocation().hash.slice(1);
  const queryClient = useQueryClient();
  const queryKey = ["unsubscribe", token];
  const found = useQuery({ queryKey, queryFn: () => api.post<SubscriptionStanding>("/unsubscribe/view", { token }), enabled: token.length >= 20, retry: false });
  const change = useMutation({
    mutationFn: (subscribed: boolean) => api.post<SubscriptionStanding>("/unsubscribe", { token, subscribed }),
    onSuccess: (now) => queryClient.setQueryData(queryKey, now),
  });
  if (!token) return <Message title="This was a test copy">There is nothing to unsubscribe from. In a real newsletter, this link opens the reader’s own page.</Message>;
  if (token.length < 20) return <Message title="This link is incomplete">Open it again from the email, or copy the whole address.</Message>;
  if (!found.data) return found.error ? <Message title="This link can’t be opened">{found.error.message}</Message> : <p className="text-muted">Loading…</p>;
  const { business, subscribed } = found.data;
  return (
    <>
      <h1 className="mb-2 text-xl font-semibold break-words">{subscribed ? `Newsletters from ${business}` : "You’re unsubscribed"}</h1>
      <p role="status" className="mb-6 text-muted">
        {subscribed ? "You get these by email because you agreed to them." : `${business} won’t send you newsletters or flyers. You may still get emails about your own appointments and invoices.`}
      </p>
      <FormError error={change.error} />
      {subscribed ? (
        <button type="button" disabled={change.isPending} onClick={() => change.mutate(false)}
          className="min-h-11 w-full rounded-md bg-accent px-4 font-medium text-surface hover:bg-accent-strong disabled:opacity-60">Unsubscribe</button>
      ) : (
        <button type="button" disabled={change.isPending} onClick={() => change.mutate(true)}
          className="min-h-11 w-full rounded-md border border-line px-4 font-medium hover:bg-canvas disabled:opacity-60">Get them again</button>
      )}
    </>
  );
}

function Message({ title, children }: { title: string; children: React.ReactNode }) {
  return <><h1 className="mb-2 text-xl font-semibold">{title}</h1><div role="alert" className="text-muted">{children}</div></>;
}
