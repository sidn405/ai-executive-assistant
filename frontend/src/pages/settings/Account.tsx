import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { FormError, textButton } from "../../components/Form";
import { accountKey, useAccount } from "../../hooks/useAccount";
import { useBusiness } from "../../hooks/useBusiness";
import { api, businessApi, type BusinessSummary, type SessionInfo } from "../../services/api";
import { quiet } from "../customers/Customers";
import { DeleteAccount, DeleteBusiness, DownloadRecords } from "./Leaving";
import { Security } from "./Security";

function deviceName(agent: string | null) {
  if (!agent) return "Unknown device";
  const browser = /Edg\//.test(agent) ? "Edge" : /Firefox\//.test(agent) ? "Firefox"
    : /Chrome\//.test(agent) ? "Chrome" : /Safari\//.test(agent) ? "Safari" : "Browser";
  const system = /iPhone|iPad/.test(agent) ? "iOS" : /Android/.test(agent) ? "Android"
    : /Mac OS X/.test(agent) ? "Mac" : /Windows/.test(agent) ? "Windows" : /Linux/.test(agent) ? "Linux" : null;
  return system ? `${browser} on ${system}` : browser;
}

function Business({ business }: { business: BusinessSummary }) {
  const client = useQueryClient();
  const [asking, setAsking] = useState(false);
  const leave = useMutation({
    mutationFn: () => businessApi(business.id).post("/team/leave", {}),
    onSuccess: () => client.invalidateQueries({ queryKey: accountKey }),
  });
  return (
    <li className="border-b border-line py-3 last:border-0">
      <div className="flex flex-wrap items-center justify-between gap-x-4">
        <span className="break-words">{business.name}{business.is_demo && " (demo)"}</span>
        <span className="flex items-center gap-4 text-muted"><span className="capitalize">{business.role}</span>
          {business.role !== "owner" && !asking && <button type="button" className={textButton} aria-label={`Leave ${business.name}`} onClick={() => setAsking(true)}>Leave</button>}
        </span>
      </div>
      {asking && (
        <div role="group" aria-label={`Leave ${business.name}`} className="mt-2">
          <p className="mb-3 text-sm">You won’t be able to open {business.name} any more, unless you’re invited again.</p>
          <FormError error={leave.error} />
          <div className="flex flex-wrap items-center gap-3">
            <button type="button" className={quiet} disabled={leave.isPending} onClick={() => leave.mutate()}>Leave this business</button>
            <button type="button" className={textButton} onClick={() => setAsking(false)}>Go back</button>
          </div>
        </div>
      )}
    </li>
  );
}

export function Account() {
  const { data: account } = useAccount();
  const { business } = useBusiness();
  const queryClient = useQueryClient();
  const sessions = useQuery({ queryKey: ["sessions"], queryFn: () => api.get<SessionInfo[]>("/auth/sessions") });
  const revoke = useMutation({
    mutationFn: (id: string) => api.delete(`/auth/sessions/${id}`),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["sessions"] }),
  });

  return (
    <>
      <h2 className="mb-3 font-medium">Your account</h2>
      <dl className="rounded-lg border border-line bg-surface px-5 py-1">
        <div className="flex flex-wrap justify-between gap-x-4 py-3"><dt className="text-muted">Name</dt><dd className="break-all">{account?.full_name}</dd></div>
      </dl>

      <h2 className="mt-8 mb-3 font-medium">Your businesses</h2>
      <ul className="rounded-lg border border-line bg-surface px-5 py-1">
        {account?.businesses.map((business) => (
          <Business key={business.id} business={business} />
        ))}
      </ul>
      <Link to="/new-business" className={`${textButton} mt-2 inline-flex items-center`}>Add another business</Link>

      {account && <Security email={account.email} />}

      <h2 className="mt-8 mb-1 font-medium">Where you’re signed in</h2>
      <p className="mb-3 text-sm text-muted">If you don’t recognize one, sign it out and change your password.</p>
      <FormError error={sessions.error ?? revoke.error} />
      <ul className="rounded-lg border border-line bg-surface px-5 py-1">
        {sessions.isPending && <li className="py-3 text-muted">Loading…</li>}
        {sessions.data?.map((session) => (
          <li key={session.id} className="flex items-center justify-between gap-4 border-b border-line py-3 last:border-0">
            <div>
              <p>{deviceName(session.user_agent)}</p>
              <p className="text-sm text-muted">Last active {new Date(session.last_seen_at).toLocaleString()}</p>
            </div>
            {session.current ? <span className="shrink-0 text-sm font-medium text-good">This device</span> : (
              <button type="button" disabled={revoke.isPending} onClick={() => revoke.mutate(session.id)}
                aria-label={`Sign out ${deviceName(session.user_agent)}`} className="min-h-11 shrink-0 font-medium text-accent underline">
                Sign out
              </button>
            )}
          </li>
        ))}
      </ul>

      <h2 className="mt-8 mb-3 font-medium">Leaving</h2>
      <div className="rounded-lg border border-line bg-surface px-5 py-1">
        {business.role === "owner" && <><DownloadRecords business={business} /><DeleteBusiness business={business} /></>}
        <DeleteAccount />
      </div>
    </>
  );
}
