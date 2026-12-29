import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Field, FormError, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { AvailableNumber, NumberOffer } from "../../services/api";
import { button, quiet } from "../customers/Customers";

const link = "font-medium text-accent underline";

/** +13125550142 as (312) 555-0142. */
export const readable = (e164: string) => e164.replace(/^\+1(\d{3})(\d{3})(\d{4})$/, "($1) $2-$3");

/** For a business without a number: its owner picks one, and the app buys it. */
export function NumberPicker() {
  const { api, key, business } = useBusiness();
  const client = useQueryClient();
  const queryKey = [...key, "number-offer"];
  const offer = useQuery({
    queryKey,
    queryFn: () => api.get<NumberOffer>("/phone-numbers/offer"),
    refetchInterval: (query) => (query.state.data?.standing === "buying" ? 2000 : false),
  });
  const standing = offer.data?.standing;
  const { id } = business;
  useEffect(() => {
    if (standing !== "connected") return;
    for (const what of ["phone-numbers", "setup"]) void client.invalidateQueries({ queryKey: ["business", id, what] });
  }, [standing, client, id]);
  if (!offer.data) return <Loading error={offer.error} retry={offer.refetch} />;
  const { failed, pretend } = offer.data;
  return (
    <div>
      {pretend && <p className="mb-4 rounded-lg border border-line p-4 text-sm text-warn">Practice numbers: they’re made up, nothing is bought and nobody can call them.</p>}
      {failed && standing === "ready" && <p role="alert" className="mb-4 text-sm text-bad">That number couldn’t be set up. Please choose another.</p>}
      {standing === "ready" && <Search onPicked={(now) => client.setQueryData(queryKey, now)} />}
      {standing === "buying" && <p role="status">Setting up your number. This usually takes a few seconds.</p>}
      {standing === "connected" && <p role="status">Your number is ready.</p>}
      {standing === "plan_needed" && <p>A number comes with a plan that includes call minutes. <Link to="/billing" className={link}>Choose a plan</Link></p>}
      {standing === "no_minutes" && <p>Your plan has no phone answering. <Link to="/billing" className={link}>Choose one with call minutes</Link> to get a number.</p>}
      {standing === "not_paid" && <p>You can pick a number once a payment for your plan has gone through. <Link to="/billing" className={link}>See your plan</Link></p>}
      {standing === "full" && <p>No more numbers can be added at the moment. Please try again later, or <Link to="/contact" className={link}>contact us</Link>.</p>}
      {standing === "off" && (
        <p className="text-muted">
          No number is connected yet, so calls can’t reach the assistant. The site’s operator connects one, using your business ID:{" "}
          <code className="select-all text-ink">{business.id}</code>
        </p>
      )}
    </div>
  );
}

function Search({ onPicked }: { onPicked: (now: NumberOffer) => void }) {
  const { api } = useBusiness();
  const [chosen, setChosen] = useState<string | null>(null);
  const search = useMutation({
    mutationFn: (code: string) => api.get<AvailableNumber[]>(`/phone-numbers/available?area_code=${code}`),
    onSuccess: () => setChosen(null),
  });
  const pick = useMutation({ mutationFn: (e164: string) => api.post<NumberOffer>("/phone-numbers", { e164 }), onSuccess: onPicked });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    pick.reset();
    search.mutate(String(new FormData(event.currentTarget).get("area_code")));
  };
  const found = search.data;
  return (
    <>
      <p className="mb-4">Choose the number your assistant answers. It’s included in your plan, one for each business. You can still keep the number your customers call now, and have it forwarded.</p>
      <form onSubmit={submit} className="flex flex-wrap items-end gap-x-3">
        <div className="w-40"><Field label="Area code" name="area_code" inputMode="numeric" pattern="[2-9][0-9]{2}" maxLength={3} title="Three digits, such as 312" autoComplete="off" /></div>
        <button type="submit" disabled={search.isPending} className={`${quiet} mb-4`}>{search.isPending ? "Looking…" : "Find numbers"}</button>
      </form>
      <FormError error={search.error} />
      <div role="status">{found?.length === 0 && <p className="mb-4">No numbers are for sale in that area code. Try one nearby.</p>}</div>
      {found && found.length > 0 && !chosen && (
        <ul aria-label="Numbers you can have" className="mb-4 grid gap-2 sm:grid-cols-2">
          {found.map(({ e164, place }) => (
            <li key={e164}>
              <button type="button" onClick={() => { pick.reset(); setChosen(e164); }} className="min-h-14 w-full rounded-md border border-line px-4 py-2 text-left hover:border-accent">
                <span className="block font-medium tabular-nums">{readable(e164)}</span>
                {place && <span className="block text-sm text-muted">{place}</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
      {chosen && (
        <div className="mb-4 rounded-lg border border-line p-4">
          <p className="mb-3">Use <strong className="tabular-nums">{readable(chosen)}</strong> for your business? You can’t swap it for another yourself later.</p>
          <FormError error={pick.error} />
          <div className="flex flex-wrap items-center gap-4">
            <button type="button" disabled={pick.isPending} onClick={() => pick.mutate(chosen)} className={button}>{pick.isPending ? "One moment…" : "Use this number"}</button>
            <button type="button" disabled={pick.isPending} onClick={() => setChosen(null)} className={textButton}>Choose another</button>
          </div>
        </div>
      )}
    </>
  );
}
