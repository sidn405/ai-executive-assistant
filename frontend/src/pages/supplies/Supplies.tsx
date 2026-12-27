import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Field, FormError, Select, TextArea, textButton } from "../../components/Form";
import { Loading, ReadOnlyNote } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { Supplier, SupplierInput, Supplies as Found, Supply, SupplyInput, SupplyOrder, SupplyOrderInput } from "../../services/api";
import { planNames } from "../../services/planNames";
import { OwnersOnly } from "../calls/OwnersOnly";
import { when } from "../calls/parts";
import { button, quiet } from "../customers/Customers";

type Way = Supplier["order_by"];
type Lines = SupplyOrderInput["lines"];

const ways: Record<Way, string> = {
  email: "By email: the app sends it once you approve",
  phone: "By phone: you call them",
  online: "On their website: you buy it there",
};
const statuses: Record<SupplyOrder["status"], string> = {
  draft: "Waiting", queued: "Being sent", ordered: "Ordered", failed: "Couldn’t be sent", discarded: "Discarded",
};
const card = "rounded-lg border border-line bg-surface p-5";
const day = new Intl.DateTimeFormat("en-US", { month: "long", day: "numeric", year: "numeric", timeZone: "UTC" });
const onDay = (iso: string) => day.format(new Date(`${iso}T00:00:00Z`));
/** +1 numbers as (312) 555-0142; others as stored. */
const phoneText = (n: string) => n.replace(/^\+1(\d{3})(\d{3})(\d{4})$/, "($1) $2-$3");
const amount = (l: { quantity: string | number; unit?: string | null }) => `${Number(l.quantity)}${l.unit ? ` ${l.unit}` : ""}`;
const often = (s: Supply) => s.every && (s.every_count === 1 ? `every ${s.every}` : `every ${s.every_count} ${s.every}s`);

function useRefresh() {
  const { key } = useBusiness();
  const queryClient = useQueryClient();
  return () => Promise.all([
    queryClient.invalidateQueries({ queryKey: [...key, "supplies"] }),
    queryClient.invalidateQueries({ queryKey: [...key, "dashboard"] }),
  ]);
}

export function Supplies() {
  return <OwnersOnly title="Supplies and Orders"><Board /></OwnersOnly>;
}

/** One form is open at a time, so nothing half-typed is lost behind another. */
type Open = { form: "supplier" | "supply" | "order"; id: string; again?: Lines } | null;

function Board() {
  const { api, key, business } = useBusiness();
  const [open, setOpen] = useState<Open>(null);
  const found = useQuery({ queryKey: [...key, "supplies"], queryFn: () => api.get<Found>("/supplies") });
  const orders = useQuery({
    queryKey: [...key, "supplies", "orders"], queryFn: () => api.get<SupplyOrder[]>("/supplies/orders"),
    refetchInterval: (query) => query.state.data?.some((o) => o.status === "queued") ? 2000 : false,
  });
  if (!found.data) return <Loading error={found.error} retry={found.refetch} />;
  if (!orders.data) return <Loading error={orders.error} retry={orders.refetch} />;
  const { included, plans, can_email, suppliers, supplies } = found.data;
  const owner = business.role === "owner";
  const waiting = orders.data.filter((o) => o.status === "draft");
  const past = orders.data.filter((o) => o.status !== "draft");
  const close = () => setOpen(null);
  const again = (o: SupplyOrder) => suppliers.some((s) => s.id === o.supplier_id)
    ? () => setOpen({ form: "order", id: o.supplier_id ?? "", again: o.lines }) : undefined;
  return (
    <div className="space-y-8">
      <p className="text-muted">
        List what you buy and who from. On the day something is needed again, its order is prepared for you.
        Nothing is ordered until the owner approves it here. The app never pays a supplier and has no card for one.
      </p>
      {!included && (
        <p className="rounded-lg border border-warn p-4">
          Supplies and orders come with {planNames(plans)}.{suppliers.length > 0 && " Your list is kept, but no orders are prepared or sent until you are on one."}{" "}
          {owner && <Link to="/billing" className="text-accent underline">See plans</Link>}
        </p>
      )}
      {!owner && <ReadOnlyNote only="You can keep the list and prepare orders. Only the owner can approve one." />}

      <section aria-labelledby="waiting">
        <h2 id="waiting" className="mb-3 font-medium">Waiting for approval</h2>
        {waiting.length === 0 ? <p className={`${card} text-muted`}>No orders are waiting.</p> : (
          <ul className="space-y-4">
            {waiting.map((o) => (
              <li key={o.id} className={card}>
                {open?.form === "order" && open.id === o.id
                  ? <OrderForm order={o} name={o.supplier_name} online={o.order_by === "online"} start={o.lines} close={close} />
                  : <Waiting order={o} owner={owner} included={included} canEmail={can_email} edit={() => setOpen({ form: "order", id: o.id })} />}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="suppliers">
        <h2 id="suppliers" className="mb-3 font-medium">Suppliers and what you buy</h2>
        {suppliers.length === 0 && <p className={`${card} mb-4 text-muted`}>None yet. Add a supplier first, then what you buy from them.</p>}
        <ul className="space-y-4">
          {suppliers.map((s) => (
            <li key={s.id} className={card}>
              <SupplierCard supplier={s} supplies={supplies.filter((x) => x.supplier_id === s.id)} change={included} open={open} setOpen={setOpen} />
            </li>
          ))}
        </ul>
        {included && (open?.form === "supplier" && open.id === "" ? (
          <div className={`${card} mt-4`}><SupplierForm close={close} /></div>
        ) : (
          <button type="button" className={`${suppliers.length ? quiet : button} mt-4`} onClick={() => setOpen({ form: "supplier", id: "" })}>Add a supplier</button>
        ))}
      </section>

      {past.length > 0 && (
        <section aria-labelledby="past">
          <h2 id="past" className="mb-3 font-medium">Past orders</h2>
          <ul className="rounded-lg border border-line bg-surface px-5 py-1">
            {past.map((o) => <Past key={o.id} order={o} again={included ? again(o) : undefined} />)}
          </ul>
        </section>
      )}
    </div>
  );
}

function LineList({ lines }: { lines: SupplyOrder["lines"] }) {
  return (
    <ul className="my-3 space-y-1">
      {lines.map((l, i) => (
        <li key={i} className="break-words">
          <span className="font-medium">{amount(l)}</span> · {l.name}
          {l.link && <> · <a href={l.link} target="_blank" rel="noreferrer" className="text-accent underline">Open its page<span className="sr-only"> for {l.name}</span></a></>}
        </li>
      ))}
    </ul>
  );
}

function Contact({ way, contact }: { way: Way | null; contact: string | null }) {
  if (!contact) return null;
  if (way === "phone") return <>By phone: <a href={`tel:${contact}`} className="text-accent underline">{phoneText(contact)}</a></>;
  if (way === "online") return <>Online: <a href={contact} target="_blank" rel="noreferrer" className="break-all text-accent underline">{contact.replace(/^https?:\/\//, "")}</a></>;
  return <>By email: {contact}</>;
}

function Waiting({ order: o, owner, included, canEmail, edit }: { order: SupplyOrder; owner: boolean; included: boolean; canEmail: boolean; edit: () => void }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const approve = useMutation({
    mutationFn: () => api.post(`/supplies/orders/${o.id}/approve`, { seen: o.seen }),
    onSettled: () => refresh(), // refused because it changed: show how it is now
  });
  const discard = useMutation({ mutationFn: () => api.post(`/supplies/orders/${o.id}/discard`, {}), onSuccess: () => refresh() });
  const byEmail = o.order_by === "email";
  const busy = approve.isPending || discard.isPending;
  return (
    <>
      <h3 className="font-medium break-words">{o.supplier_name}</h3>
      <p className="text-sm break-words text-muted">
        <Contact way={o.order_by} contact={o.contact} />{!byEmail && o.account_number && ` · Your account number: ${o.account_number}`}
      </p>
      <p className="text-sm text-muted">{o.source === "schedule" ? "Prepared on schedule" : "Prepared by hand"}, {when.format(new Date(o.created_at))}</p>
      <LineList lines={o.lines} />
      {byEmail ? (
        <details className="mb-3">
          <summary className="min-h-11 cursor-pointer py-2 text-accent">Read the email</summary>
          <p className="font-medium break-words">{o.email_subject}</p>
          <p className="break-words whitespace-pre-wrap">{o.email_text}</p>
        </details>
      ) : o.note && <p className="mb-3 break-words whitespace-pre-wrap">{o.note}</p>}
      {byEmail && !canEmail && (
        <p className="mb-3 text-sm text-warn">
          Add your business’s email address in <Link to="/settings/business" className="underline">Settings</Link> before sending, so the supplier can answer you.
        </p>
      )}
      <FormError error={approve.error ?? discard.error} />
      <div className="flex flex-wrap items-center gap-3">
        {owner && included && (
          <button type="button" className={button} disabled={busy || (byEmail && !canEmail)} onClick={() => approve.mutate()}>
            {approve.isPending ? "One moment…" : byEmail ? "Approve and send" : "I’ve placed this order"}
          </button>
        )}
        {included && <button type="button" className={quiet} disabled={busy} onClick={edit} aria-label={`Change the order to ${o.supplier_name}`}>Change</button>}
        <button type="button" className={textButton} disabled={busy} onClick={() => discard.mutate()} aria-label={`Discard the order to ${o.supplier_name}`}>Discard</button>
      </div>
    </>
  );
}

function Past({ order: o, again }: { order: SupplyOrder; again?: () => void }) {
  return (
    <li className="border-b border-line py-3 last:border-0">
      <div className="flex flex-wrap items-start justify-between gap-x-4">
        <div className="min-w-0 flex-1 basis-64">
          <p className="font-medium break-words">{o.supplier_name}</p>
          <p className="text-sm text-muted">
            <span className={o.status === "failed" ? "font-medium text-bad" : undefined}>{statuses[o.status]}</span>
            {" · "}{when.format(new Date(o.ordered_at ?? o.created_at))}
          </p>
          <p className="text-sm break-words">{o.lines.map((l) => `${amount(l)} · ${l.name}`).join(", ")}</p>
          {o.status === "failed" && <p className="text-sm">Check with the supplier before you order again.</p>}
        </div>
        {again && <button type="button" className={textButton} onClick={again} aria-label={`Order again from ${o.supplier_name}`}>Order again</button>}
      </div>
    </li>
  );
}

function SupplierCard({ supplier: s, supplies, change, open, setOpen }: {
  supplier: Supplier; supplies: Supply[]; change: boolean; open: Open; setOpen: (open: Open) => void;
}) {
  const close = () => setOpen(null);
  if (open?.form === "supplier" && open.id === s.id) return <SupplierForm supplier={s} close={close} />;
  const contact = { email: s.email, phone: s.phone, online: s.website }[s.order_by];
  const start: Lines = supplies.map((x) => ({ supply_id: x.id, name: x.name, quantity: x.quantity, unit: x.unit, link: x.link }));
  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-x-4">
        <div className="min-w-0 flex-1 basis-64">
          <h3 className="font-medium break-words">{s.name}</h3>
          <p className="text-sm break-words text-muted"><Contact way={s.order_by} contact={contact} /></p>
          {s.notes && <p className="text-sm break-words whitespace-pre-wrap">{s.notes}</p>}
        </div>
        <button type="button" className={textButton} onClick={() => setOpen({ form: "supplier", id: s.id })} aria-label={`Edit ${s.name}`}>Edit</button>
      </div>
      <ul className="my-3">
        {supplies.map((x) => (
          <li key={x.id} className="border-t border-line py-2">
            {open?.form === "supply" && open.id === x.id ? <SupplyForm supplier={s} supply={x} close={close} /> : (
              <div className="flex flex-wrap items-center justify-between gap-x-4">
                <div className="min-w-0 flex-1 basis-56">
                  <p className="break-words">{x.name}</p>
                  <p className="text-sm text-muted">{amount(x)}{x.every ? `, ${often(x)}. Next: ${onDay(x.next_on ?? "")}` : ", when you ask"}</p>
                </div>
                <button type="button" className={textButton} onClick={() => setOpen({ form: "supply", id: x.id })} aria-label={`Edit ${x.name}`}>Edit</button>
              </div>
            )}
          </li>
        ))}
      </ul>
      {change && (open?.form === "supply" && open.id === s.id ? <SupplyForm supplier={s} close={close} />
        : open?.form === "order" && open.id === s.id
          ? <OrderForm key={open.again ? "again" : "new"} supplierId={s.id} name={s.name} online={s.order_by === "online"} start={open.again ?? start} close={close} />
          : (
            <div className="flex flex-wrap gap-3">
              <button type="button" className={quiet} onClick={() => setOpen({ form: "supply", id: s.id })} aria-label={`Add something you buy from ${s.name}`}>Add something</button>
              <button type="button" className={quiet} onClick={() => setOpen({ form: "order", id: s.id })} aria-label={`Prepare an order to ${s.name}`}>Prepare an order</button>
            </div>
          ))}
    </>
  );
}

const read = (event: FormEvent<HTMLFormElement>) => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  return (field: string) => String(form.get(field) ?? "").trim();
};

function Buttons({ busy, save, close, remove }: { busy: boolean; save: string; close: () => void; remove?: () => void }) {
  return (
    <div className="flex flex-wrap items-center gap-3">
      <button type="submit" className={button} disabled={busy}>{busy ? "One moment…" : save}</button>
      <button type="button" className={quiet} onClick={close}>Cancel</button>
      {remove && <button type="button" disabled={busy} className="min-h-11 font-medium text-bad underline disabled:opacity-60" onClick={remove}>Delete</button>}
    </div>
  );
}

function SupplierForm({ supplier, close }: { supplier?: Supplier; close: () => void }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [way, setWay] = useState<Way>(supplier?.order_by ?? "email");
  const onSuccess = () => { void refresh(); close(); };
  const save = useMutation({
    mutationFn: (body: SupplierInput) => supplier ? api.put(`/supplies/suppliers/${supplier.id}`, body) : api.post("/supplies/suppliers", body), onSuccess,
  });
  const remove = useMutation({ mutationFn: () => api.delete(`/supplies/suppliers/${supplier?.id}`), onSuccess });
  const label = (text: string, needed: Way) => way === needed ? text : `${text} (optional)`;
  return (
    <form aria-label={supplier ? `Edit ${supplier.name}` : "New supplier"} onSubmit={(event) => {
      const text = read(event);
      save.mutate({
        name: text("name"), order_by: way, email: text("email") || null, phone: text("phone") || null, website: text("website") || null,
        account_number: text("account_number") || null, notes: text("notes") || null,
      });
    }}>
      <Field label="Supplier" name="name" maxLength={200} defaultValue={supplier?.name} autoComplete="off" />
      <Select label="How you order" name="order_by" value={way} onChange={(e) => setWay(e.target.value as Way)}
        options={Object.entries(ways).map(([value, text]) => ({ value, label: text }))} />
      <Field label={label("Their email", "email")} name="email" type="email" required={way === "email"} defaultValue={supplier?.email ?? ""} autoComplete="off" />
      <Field label={label("Their phone", "phone")} name="phone" type="tel" required={way === "phone"} defaultValue={supplier?.phone ?? ""} autoComplete="off" />
      <Field label={label("Their website", "online")} name="website" inputMode="url" required={way === "online"} defaultValue={supplier?.website ?? ""} autoComplete="off" />
      <Field label="Your account number with them (optional)" name="account_number" required={false} maxLength={200} defaultValue={supplier?.account_number ?? ""} autoComplete="off"
        hint="Goes on your orders. Never enter a card number" />
      <TextArea label="Notes (optional)" name="notes" rows={2} defaultValue={supplier?.notes ?? ""} hint="Only for you. Not sent to them" />
      <FormError error={save.error ?? remove.error} />
      <Buttons busy={save.isPending || remove.isPending} save={supplier ? "Save changes" : "Add supplier"} close={close}
        remove={supplier && (() => { if (window.confirm(`Delete “${supplier.name}” and what you buy from them? Past orders stay.`)) remove.mutate(); })} />
    </form>
  );
}

function SupplyForm({ supplier, supply, close }: { supplier: Supplier; supply?: Supply; close: () => void }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [every, setEvery] = useState<"" | "week" | "month">(supply?.every ?? "");
  const onSuccess = () => { void refresh(); close(); };
  const save = useMutation({
    mutationFn: (body: SupplyInput) => supply ? api.put(`/supplies/items/${supply.id}`, body) : api.post("/supplies/items", body), onSuccess,
  });
  const remove = useMutation({ mutationFn: () => api.delete(`/supplies/items/${supply?.id}`), onSuccess });
  return (
    <form aria-label={supply ? `Edit ${supply.name}` : `New from ${supplier.name}`} onSubmit={(event) => {
      const text = read(event);
      save.mutate({
        supplier_id: supplier.id, name: text("name"), quantity: text("quantity"), unit: text("unit") || null,
        link: supplier.order_by === "online" ? text("link") || null : supply?.link ?? null,
        every: every || null, every_count: every ? Number(text("every_count")) : null, next_on: every ? text("next_on") : null,
      });
    }}>
      <Field label="What you buy" name="name" maxLength={200} defaultValue={supply?.name} autoComplete="off" hint="A product or a service, such as window cleaning" />
      <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
        <Field label="Usual quantity" name="quantity" type="number" min={0.01} max={99999} step={0.01} defaultValue={Number(supply?.quantity ?? 1)} />
        <Field label="Unit (optional)" name="unit" required={false} maxLength={200} defaultValue={supply?.unit ?? ""} autoComplete="off" hint="Such as boxes of 100" />
      </div>
      {supplier.order_by === "online" && <Field label="Link to it (optional)" name="link" inputMode="url" required={false} maxLength={500} defaultValue={supply?.link ?? ""} autoComplete="off" />}
      <Select label="Needed again" name="every" value={every} onChange={(e) => setEvery(e.target.value as typeof every)}
        options={[{ value: "", label: "Only when I ask" }, { value: "week", label: "Every so many weeks" }, { value: "month", label: "Every so many months" }]} />
      {every && (
        <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
          <Field label={`How many ${every}s between orders`} name="every_count" type="number" min={1} max={52} step={1} defaultValue={supply?.every_count ?? 1} />
          <Field label="Prepare the next order on" name="next_on" type="date" defaultValue={supply?.next_on ?? ""} hint="It then waits for approval" />
        </div>
      )}
      <FormError error={save.error ?? remove.error} />
      <Buttons busy={save.isPending || remove.isPending} save={supply ? "Save changes" : "Add it"} close={close}
        remove={supply && (() => { if (window.confirm(`Delete “${supply.name}” from your list?`)) remove.mutate(); })} />
    </form>
  );
}

let lineKey = 0;
const row = (l?: Lines[number]) => ({
  key: ++lineKey, supply_id: l?.supply_id ?? null, name: l?.name ?? "", quantity: String(Number(l?.quantity ?? 1)), unit: l?.unit ?? "", link: l?.link ?? "",
});

const bringIntoView = (form: HTMLFormElement | null) => form?.scrollIntoView?.({ block: "nearest" });

/** A new order to a supplier, or changes to one that waits. Saving it sends nothing. */
function OrderForm({ order, supplierId, name, online, start, close }: {
  order?: SupplyOrder; supplierId?: string; name: string; online: boolean; start: Lines; close: () => void;
}) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [lines, setLines] = useState(() => (start.length ? start : [undefined]).map((l) => row(l)));
  const save = useMutation({
    mutationFn: (body: Omit<SupplyOrderInput, "supplier_id">) =>
      order ? api.put(`/supplies/orders/${order.id}`, body) : api.post("/supplies/orders", { ...body, supplier_id: supplierId }),
    onSuccess: () => { void refresh(); close(); },
  });
  const set = (key: number, field: "name" | "quantity" | "unit" | "link") => (e: { target: { value: string } }) =>
    setLines((all) => all.map((l) => l.key === key ? { ...l, [field]: e.target.value } : l));
  return (
    <form ref={bringIntoView} aria-label={`Order to ${name}`} onSubmit={(event) => {
      const text = read(event);
      save.mutate({
        note: text("note") || null,
        lines: lines.map((l) => ({ supply_id: l.supply_id, name: l.name, quantity: l.quantity, unit: l.unit || null, link: l.link || null })),
      });
    }}>
      <h3 className="mb-3 font-medium break-words">Order to {name}</h3>
      {lines.map((l, i) => (
        <fieldset key={l.key} className="mb-2 border-b border-line">
          <legend className="sr-only">Line {i + 1}</legend>
          <div className="grid grid-cols-1 items-start gap-x-4 sm:grid-cols-[1fr_7rem_10rem_auto]">
            <Field label={`Item ${i + 1}`} name={`name-${l.key}`} maxLength={200} value={l.name} onChange={set(l.key, "name")} autoComplete="off" />
            <Field label={`Quantity ${i + 1}`} name={`quantity-${l.key}`} type="number" min={0.01} max={99999} step={0.01} value={l.quantity} onChange={set(l.key, "quantity")} />
            <Field label={`Unit ${i + 1}`} name={`unit-${l.key}`} required={false} maxLength={200} value={l.unit} onChange={set(l.key, "unit")} autoComplete="off" />
            {lines.length > 1 && <button type="button" className={`${textButton} mb-4 justify-self-start sm:mt-6`} aria-label={`Remove item ${i + 1}`}
              onClick={() => setLines((all) => all.filter((x) => x.key !== l.key))}>Remove</button>}
          </div>
          {online && <Field label={`Link ${i + 1} (optional)`} name={`link-${l.key}`} inputMode="url" required={false} maxLength={500} value={l.link} onChange={set(l.key, "link")} autoComplete="off" />}
        </fieldset>
      ))}
      {lines.length < 200 && <button type="button" className={`${textButton} mb-4`} onClick={() => setLines((all) => [...all, row()])}>Add an item</button>}
      <TextArea label="Note (optional)" name="note" rows={2} defaultValue={order?.note ?? ""} hint="Included in an emailed order. Otherwise a reminder for you" />
      <p className="mb-4 text-sm text-muted">Nothing is sent yet. It waits at the top of this page for approval.</p>
      <FormError error={save.error} />
      <Buttons busy={save.isPending} save={order ? "Save changes" : "Save the order"} close={close} />
    </form>
  );
}
