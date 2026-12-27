import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { Newsletter, Newsletters as Found } from "../../services/api";
import { planNames } from "../../services/planNames";
import { productName } from "../../services/site";
import { OwnersOnly } from "../calls/OwnersOnly";
import { when } from "../calls/parts";
import { button, quiet } from "../customers/Customers";
import { Editor, type Words } from "./Editor";
import { People } from "./People";

const number = (n: number) => n.toLocaleString("en-US");
const day = new Intl.DateTimeFormat("en-US", { month: "long", day: "numeric" });
const blank = (kind: Words["kind"]): Words => ({ kind, subject: "", heading: "", body: "", button_label: null, button_url: null });
export const kinds = { newsletter: "Newsletter", flyer: "Flyer" };

export function useNewsletters() {
  const { api, key } = useBusiness();
  return useQuery({
    queryKey: [...key, "newsletters", "all"],
    queryFn: () => api.get<Found>("/newsletters"),
    refetchInterval: ({ state }) => state.data?.items.some((n) => n.status === "sending") ? 5000 : false,
  });
}

/** Why one can't be sent yet, besides having nobody to send it to. */
export function Notices({ found }: { found: Found }) {
  const { business } = useBusiness();
  const { paused } = found;
  return (
    <>
      {paused && (
        <div className="space-y-2 rounded-lg border border-bad p-4">
          <p className="font-medium text-bad">Your newsletters are paused</p>
          <p>
            {paused.reason === "bounces"
              ? `${number(paused.harmed)} of the last ${number(paused.emails)} emails came back because the address doesn’t work.`
              : `${number(paused.harmed)} of the last ${number(paused.emails)} emails were marked as spam by the people who got them.`}{" "}
            Too many of these can stop everyone’s email from arriving, so nothing more is sent for now. Those people are already off your list. Your other emails, such as invoices, aren’t affected.
          </p>
          <p>Before newsletters are turned back on, take off anyone who didn’t ask for them or whose address is old. {productName} has to turn them back on.</p>
        </div>
      )}
      {!found.included && (
        <p className="rounded-lg border border-warn p-4">
          Newsletters and flyers come with {planNames(found.plans)}.{" "}
          {business.role === "owner" && <Link to="/billing" className="text-accent underline">See plans</Link>}
        </p>
      )}
      {!found.has_address && (
        <p className="rounded-lg border border-warn p-4">
          Add your business’s street, city, state and postal code before you send. The law asks for a postal address in every newsletter.{" "}
          <Link to="/settings/business" className="text-accent underline">Add it</Link>
        </p>
      )}
    </>
  );
}

export function Newsletters() {
  return <OwnersOnly title="Newsletters and Flyers"><Board /></OwnersOnly>;
}

function Board() {
  const found = useNewsletters();
  const navigate = useNavigate();
  const [writing, setWriting] = useState<Words["kind"] | null>(null);
  if (!found.data) return <Loading error={found.error} retry={found.refetch} />;
  const { included, monthly, used, renews_at, items } = found.data;
  return (
    <div className="space-y-8">
      <p className="text-muted">Write to customers who agreed to hear from you. Nothing is sent until the owner approves it.</p>
      <Notices found={found.data} />
      {included && monthly !== null && (
        <p>{number(used)} of {number(monthly)} emails used this period. Each person counts as one.{renews_at && ` More on ${day.format(new Date(renews_at))}.`}</p>
      )}
      {included && (writing ? (
        <Editor key={writing} start={blank(writing)} saved={(n) => { void navigate(`/newsletters/${n.id}`); }} close={() => setWriting(null)} />
      ) : (
        <div className="flex flex-wrap gap-3">
          <button type="button" className={button} onClick={() => setWriting("newsletter")}>Write a newsletter</button>
          <button type="button" className={quiet} onClick={() => setWriting("flyer")}>Make a flyer</button>
        </div>
      ))}
      <section aria-labelledby="yours">
        <h2 id="yours" className="mb-3 font-medium">Yours</h2>
        {items.length === 0 ? <p className="rounded-lg border border-line bg-surface p-5 text-muted">None yet.</p> : (
          <ul className="rounded-lg border border-line bg-surface px-5 py-1">
            {items.map((n) => (
              <li key={n.id} className="border-b border-line last:border-0">
                <Link to={`/newsletters/${n.id}`} className="block py-3 hover:text-accent">
                  <span className="font-medium break-words">{n.subject}</span>
                  <span className="block text-sm text-muted">{kinds[n.kind]} · {progress(n)}</span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>
      <section aria-labelledby="people">
        <h2 id="people" className="mb-3 font-medium">Who gets them</h2>
        <People audience={found.data.audience} />
      </section>
    </div>
  );
}

export function progress(n: Newsletter) {
  if (n.status === "draft") return "Draft";
  if (n.status === "sending") return `Sending: ${number(n.sent)} of ${number(n.people)} so far`;
  const at = n.finished_at ? `, ${when.format(new Date(n.finished_at))}` : "";
  if (n.stopped > 0) return `Stopped after ${number(n.sent)} of ${number(n.people)}${at}`;
  return `Sent to ${number(n.sent)} ${n.sent === 1 ? "person" : "people"}${at}`;
}
