import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { FormError, textButton } from "../../components/Form";
import { useAccount } from "../../hooks/useAccount";
import { api, type SessionInfo } from "../../services/api";

function deviceName(agent: string | null) {
  if (!agent) return "Unknown device";
  const browser = /Edg\//.test(agent) ? "Edge" : /Firefox\//.test(agent) ? "Firefox"
    : /Chrome\//.test(agent) ? "Chrome" : /Safari\//.test(agent) ? "Safari" : "Browser";
  const system = /iPhone|iPad/.test(agent) ? "iOS" : /Android/.test(agent) ? "Android"
    : /Mac OS X/.test(agent) ? "Mac" : /Windows/.test(agent) ? "Windows" : /Linux/.test(agent) ? "Linux" : null;
  return system ? `${browser} on ${system}` : browser;
}

export function Account() {
  const { data: account } = useAccount();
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
        <div className="flex flex-wrap justify-between gap-x-4 border-b border-line py-3"><dt className="text-muted">Name</dt><dd className="break-all">{account?.full_name}</dd></div>
        <div className="flex flex-wrap justify-between gap-x-4 py-3"><dt className="text-muted">Email</dt><dd className="break-all">{account?.email}</dd></div>
      </dl>

      <h2 className="mt-8 mb-3 font-medium">Your businesses</h2>
      <ul className="rounded-lg border border-line bg-surface px-5 py-1">
        {account?.businesses.map((business) => (
          <li key={business.id} className="flex flex-wrap justify-between gap-x-4 border-b border-line py-3 last:border-0">
            <span className="break-words">{business.name}{business.is_demo && " (demo)"}</span><span className="text-muted capitalize">{business.role}</span>
          </li>
        ))}
      </ul>
      <Link to="/new-business" className={`${textButton} mt-2 inline-flex items-center`}>Add another business</Link>

      <h2 className="mt-8 mb-1 font-medium">Where you’re signed in</h2>
      <p className="mb-3 text-sm text-muted">If you don’t recognize one, sign it out and reset your password.</p>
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
    </>
  );
}
