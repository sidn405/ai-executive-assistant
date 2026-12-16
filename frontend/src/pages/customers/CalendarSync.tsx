import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useSearchParams } from "react-router";
import { Field, FormError, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { CalendarStatus, OwnerCalendar } from "../../services/api";
import { button, quiet } from "./Customers";

type Connection = NonNullable<CalendarStatus["connection"]>;

const names: Record<Connection["provider"], string> = {
  apple: "Apple iCloud", google: "Google Calendar", microsoft: "Outlook", mock: "the practice calendar",
};

const problems: Record<NonNullable<Connection["problem"]>, string> = {
  signed_out: "The calendar no longer accepts the sign-in, so nothing is syncing. Disconnect, then connect again.",
  calendar_gone: "The calendar chosen for appointments can’t be found. Choose another.",
  unavailable: "The calendar couldn’t be reached at the last try. It will try again by itself.",
  unexpected: "The last sync went wrong. It will try again by itself.",
};

const returned: Record<string, string> = {
  sign_in_expired: "That sign-in took too long or was started in another browser. Please try again.",
  sign_in_cancelled: "The sign-in was cancelled, so nothing was connected.",
  calendar_already_connected: "A calendar is already connected. Disconnect it first.",
};

const when = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

/** The owner's own Apple, Google or Outlook calendar, synced both ways. */
export function CalendarSync() {
  const { api, key } = useBusiness();
  const [params, setParams] = useSearchParams();
  const status = useQuery({ queryKey: [...key, "calendar-sync"], queryFn: () => api.get<CalendarStatus>("/calendar/connection") });
  const back = params.get("connected");
  const error = params.get("calendar_error");
  const dismiss = () => setParams((p) => { p.delete("connected"); p.delete("calendar_error"); return p; }, { replace: true });
  return (
    <section aria-labelledby="your-calendar">
      <h2 id="your-calendar" className="mb-2 font-medium">Your own calendar</h2>
      {back && <Notice onClose={dismiss} kind="status">Connected. Choose a calendar below if asked.</Notice>}
      {error && <Notice onClose={dismiss} kind="alert">{returned[error] ?? "That calendar couldn’t be connected. Please try again."}</Notice>}
      {!status.data ? <Loading error={status.error} retry={status.refetch} /> : (
        status.data.connection ? <Connected connection={status.data.connection} /> : <Connect available={status.data.available} />
      )}
    </section>
  );
}

function Notice({ kind, onClose, children }: { kind: "status" | "alert"; onClose: () => void; children: string }) {
  return (
    <p role={kind} className={`mb-3 flex items-baseline gap-3 text-sm ${kind === "alert" ? "text-bad" : "text-muted"}`}>
      <span className="flex-1">{children}</span>
      <button type="button" className={textButton} onClick={onClose}>Dismiss</button>
    </p>
  );
}

function useRefresh() {
  const { key } = useBusiness();
  const queryClient = useQueryClient();
  return () => Promise.all(["calendar-sync", "appointments"].map((k) => queryClient.invalidateQueries({ queryKey: [...key, k] })));
}

function Connect({ available }: { available: CalendarStatus["available"] }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [apple, setApple] = useState(false);
  const signIn = useMutation({
    mutationFn: (provider: "google" | "microsoft") => api.post<{ url: string }>(`/calendar/sign-in/${provider}`, {}),
    onSuccess: ({ url }) => { window.location.assign(url); },
  });
  const practice = useMutation({
    mutationFn: () => api.post<CalendarStatus>("/calendar/connection/practice", {}),
    onSuccess: () => { void refresh(); },
  });
  if (!available.apple) {
    return <p className="rounded-lg border border-line bg-surface p-5 text-muted">Calendar sync isn’t set up on this site yet.</p>;
  }
  return (
    <div className="rounded-lg border border-line bg-surface p-5">
      <p className="mb-4">
        Connect the calendar you already use. Appointments appear in it, and your own events stop the assistant offering those
        times. Of your own events, only when they start and end is copied, never what they are.
      </p>
      {apple ? <AppleForm close={() => setApple(false)} /> : (
        <div className="flex flex-wrap gap-3">
          <button type="button" className={button} onClick={() => setApple(true)}>Connect Apple iCloud</button>
          <ProviderButton ready={available.google} pending={signIn.isPending} onClick={() => signIn.mutate("google")}>Connect Google Calendar</ProviderButton>
          <ProviderButton ready={available.microsoft} pending={signIn.isPending} onClick={() => signIn.mutate("microsoft")}>Connect Outlook</ProviderButton>
          {available.mock && (
            <button type="button" className={quiet} disabled={practice.isPending} onClick={() => practice.mutate()}>
              Use a practice calendar (not real)
            </button>
          )}
        </div>
      )}
      {(!available.google || !available.microsoft) && !apple && (
        <p className="mt-3 text-sm text-muted">
          {[!available.google && "Google", !available.microsoft && "Outlook"].filter(Boolean).join(" and ")} can’t be connected
          on this site yet: the site’s owner still has to register it.
        </p>
      )}
      <FormError error={signIn.error ?? practice.error} />
    </div>
  );
}

function ProviderButton({ ready, pending, onClick, children }: { ready: boolean; pending: boolean; onClick: () => void; children: string }) {
  return <button type="button" className={quiet} disabled={!ready || pending} onClick={onClick}>{children}</button>;
}

function AppleForm({ close }: { close: () => void }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const connect = useMutation({
    mutationFn: (body: object) => api.post<CalendarStatus>("/calendar/connection/apple", body),
    onSuccess: () => { void refresh(); close(); },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    connect.mutate({ apple_id: String(form.get("apple_id")), app_password: String(form.get("app_password")) });
  };
  return (
    <form onSubmit={submit}>
      <ol className="mb-4 list-decimal space-y-1 pl-5 text-sm">
        <li>Sign in at <a href="https://account.apple.com" target="_blank" rel="noreferrer" className="text-accent underline">account.apple.com</a>.</li>
        <li>Under Sign-In and Security, choose App-Specific Passwords and make one named “Assistant”.</li>
        <li>Enter it below. It only opens iCloud data such as calendars, and you can revoke it there at any time.</li>
      </ol>
      <Field label="Apple ID" name="apple_id" type="email" autoComplete="username" required />
      <Field label="App-specific password" name="app_password" type="password" autoComplete="off" required
        hint="Not your Apple ID password. Stored encrypted and never shown again" />
      <FormError error={connect.error} />
      <div className="flex gap-3">
        <button type="submit" className={button} disabled={connect.isPending}>{connect.isPending ? "Checking with Apple…" : "Connect"}</button>
        <button type="button" className={quiet} onClick={close}>Cancel</button>
      </div>
    </form>
  );
}

function Connected({ connection: c }: { connection: Connection }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [choosing, setChoosing] = useState(false);
  const [queued, setQueued] = useState(false);
  const sync = useMutation({
    mutationFn: () => api.post<null>("/calendar/connection/sync", {}),
    onSuccess: () => { setQueued(true); window.setTimeout(() => { void refresh(); }, 4000); },
  });
  const disconnect = useMutation({
    mutationFn: () => api.delete("/calendar/connection"),
    onSuccess: () => { void refresh(); },
  });
  const choose = choosing || !c.write_calendar_id;
  return (
    <div className="rounded-lg border border-line bg-surface p-5">
      <p className="mb-1">
        Connected to <span className="font-medium">{names[c.provider]}</span>
        {c.account_name && <> as <span className="break-all">{c.account_name}</span></>}.
      </p>
      {c.provider === "mock" && <p className="mb-1 text-sm text-muted">This practice calendar is not real: nothing leaves this site.</p>}
      {c.write_calendar_name && !choose && (
        <p className="mb-1 text-sm text-muted">
          Appointments go to “{c.write_calendar_name}”
          {c.busy_calendar_ids.length > 1 && `, and ${c.busy_calendar_ids.length - 1} more ${c.busy_calendar_ids.length === 2 ? "calendar blocks" : "calendars block"} times`}.
          {" "}Moving or deleting one there changes it here.
        </p>
      )}
      {c.problem
        ? <p role="alert" className="mb-1 text-sm text-bad">{problems[c.problem]}</p>
        : !choose && <p className="mb-1 text-sm text-muted">{c.last_synced_at ? `Last synced ${when.format(new Date(c.last_synced_at))}.` : "Not synced yet."} It syncs every few minutes and after each change.</p>}
      {choose ? <Choose connection={c} close={() => setChoosing(false)} cancellable={Boolean(c.write_calendar_id)} /> : (
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button type="button" className={quiet} disabled={sync.isPending || c.problem === "signed_out"} onClick={() => sync.mutate()}>Sync now</button>
          <button type="button" className={quiet} onClick={() => setChoosing(true)}>Change calendars</button>
          <span className="flex-1" />
          <button type="button" className={textButton} disabled={disconnect.isPending}
            onClick={() => { if (window.confirm("Disconnect this calendar? Appointments already in it stay there, and nothing syncs any more.")) disconnect.mutate(); }}>
            Disconnect
          </button>
          {queued && <span role="status" className="w-full text-sm text-muted">Syncing now.</span>}
        </div>
      )}
      <FormError error={sync.error ?? disconnect.error} />
    </div>
  );
}

function Choose({ connection: c, close, cancellable }: { connection: Connection; close: () => void; cancellable: boolean }) {
  const { api, key } = useBusiness();
  const refresh = useRefresh();
  const calendars = useQuery({
    queryKey: [...key, "calendar-sync", "calendars"],
    queryFn: () => api.get<OwnerCalendar[]>("/calendar/connection/calendars"),
  });
  const [write, setWrite] = useState(c.write_calendar_id ?? "");
  const [busy, setBusy] = useState<string[]>(c.busy_calendar_ids);
  const save = useMutation({
    mutationFn: () => api.put<CalendarStatus>("/calendar/connection/calendars", { write_calendar_id: write, busy_calendar_ids: busy.filter((b) => b !== write) }),
    onSuccess: () => { void refresh(); close(); },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => { event.preventDefault(); save.mutate(); };
  if (!calendars.data) return <Loading error={calendars.error} retry={calendars.refetch} />;
  const writable = calendars.data.filter((x) => x.writable);
  return (
    <form onSubmit={submit} className="mt-3">
      <fieldset className="mb-4">
        <legend className="mb-1 text-sm font-medium">Put appointments in</legend>
        {writable.length === 0 && <p className="text-sm text-muted">None of this account’s calendars accept new events.</p>}
        {writable.map((x) => (
          <label key={x.id} className="flex min-h-11 items-center gap-2">
            <input type="radio" name="write" value={x.id} checked={write === x.id} onChange={() => setWrite(x.id)} required />
            <span className="break-words">{x.name}</span>
          </label>
        ))}
      </fieldset>
      <fieldset className="mb-4">
        <legend className="mb-1 text-sm font-medium">Also keep these times free</legend>
        <p className="mb-1 text-sm text-muted">Your events in these calendars stop the assistant offering those times. Events marked free, and all-day events, don’t.</p>
        {calendars.data.filter((x) => x.id !== write).map((x) => (
          <label key={x.id} className="flex min-h-11 items-center gap-2">
            <input type="checkbox" checked={busy.includes(x.id)}
              onChange={(e) => setBusy((b) => e.target.checked ? [...b, x.id] : b.filter((y) => y !== x.id))} />
            <span className="break-words">{x.name}</span>
          </label>
        ))}
      </fieldset>
      <FormError error={save.error} />
      <div className="flex gap-3">
        <button type="submit" className={button} disabled={save.isPending || !write}>Save calendars</button>
        {cancellable && <button type="button" className={quiet} onClick={close}>Cancel</button>}
      </div>
    </form>
  );
}
