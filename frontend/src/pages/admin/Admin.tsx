import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Field, FormError, SubmitButton, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { api, ApiError, type AdminBoard, type AdminLock } from "../../services/api";
import { AccessLog } from "./AccessLog";
import { Businesses } from "./Businesses";
import { Plans } from "./Plans";

export const adminKey = ["admin"];
const lockKey = ["admin-lock"];
const time = new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit" });
const tabs = ["Businesses", "Plans", "Access log"] as const;

export function Admin() {
  const lock = useQuery({ queryKey: lockKey, queryFn: () => api.get<AdminLock>("/platform-admin/lock") });
  if (!lock.data) return <Loading error={lock.error} retry={lock.refetch} />;
  return lock.data.unlocked_until ? <Board until={lock.data.unlocked_until} /> : <Unlock />;
}

function Unlock() {
  const client = useQueryClient();
  const unlock = useMutation({
    mutationFn: (body: { password: string; code: string }) => api.post<AdminLock>("/platform-admin/unlock", body),
    onSuccess: (lock) => client.setQueryData(lockKey, lock),
  });
  return (
    <div className="mx-auto max-w-md rounded-lg border border-line bg-surface p-6">
      <h1 className="mb-2 text-xl font-semibold">Confirm it’s you</h1>
      <p className="mb-5 text-muted">This page covers every business, so it opens for 30 minutes at a time.</p>
      <form onSubmit={(event) => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        unlock.mutate({ password: String(form.get("password")), code: String(form.get("code")).replace(/\s/g, "") });
      }}>
        <FormError error={unlock.error} />
        <Field label="Password" name="password" type="password" autoComplete="current-password" />
        <Field label="6-digit code" name="code" inputMode="numeric" autoComplete="one-time-code" maxLength={7}
          hint="From your authenticator app. Each code works once." />
        <SubmitButton pending={unlock.isPending}>Open the admin page</SubmitButton>
      </form>
    </div>
  );
}

function Board({ until }: { until: string }) {
  const client = useQueryClient();
  const [tab, setTab] = useState<(typeof tabs)[number]>("Businesses");
  // Each load is written to the access log, so it isn't repeated when the window regains focus.
  const board = useQuery({
    queryKey: [...adminKey, "board"], queryFn: () => api.get<AdminBoard>("/platform-admin/businesses"),
    staleTime: Infinity, refetchOnWindowFocus: false, refetchOnReconnect: false, retry: false,
  });
  const shut = () => {
    client.removeQueries({ queryKey: adminKey });
    client.setQueryData(lockKey, { unlocked_until: null });
  };
  const lock = useMutation({ mutationFn: () => api.post("/platform-admin/lock"), onSuccess: shut });
  const locked = isLocked(board.error);

  return (
    <>
      <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Site administration</h1>
        <p className="text-sm text-muted">Open until {time.format(new Date(until))}{" "}
          <button type="button" className={`${textButton} ml-2`} disabled={lock.isPending} onClick={() => lock.mutate()}>Lock now</button>
        </p>
      </div>
      <FormError error={lock.error} />
      <div role="group" aria-label="Sections" className="mb-6 flex gap-1 border-b border-line">
        {tabs.map((name) => (
          <button key={name} type="button" aria-pressed={tab === name} onClick={() => setTab(name)}
            className={`min-h-11 border-b-2 px-3 text-sm font-medium ${tab === name ? "border-accent text-accent" : "border-transparent text-muted hover:text-ink"}`}>
            {name}
          </button>
        ))}
      </div>
      {locked ? <Expired onContinue={shut} /> : !board.data ? <Loading error={board.error} retry={board.refetch} />
        : tab === "Businesses" ? <Businesses board={board.data} />
        : tab === "Plans" ? <Plans board={board.data} />
        : <AccessLog board={board.data} />}
    </>
  );
}

const isLocked = (error: Error | null) => error instanceof ApiError && error.code === "admin_locked";

function Expired({ onContinue }: { onContinue: () => void }) {
  return (
    <div role="alert">
      <p>The admin page has locked itself.</p>
      <button type="button" className={textButton} onClick={onContinue}>Enter your password and code</button>
    </div>
  );
}
