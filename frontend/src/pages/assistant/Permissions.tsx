import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId } from "react";
import { FormError } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { Permission } from "../../services/api";

/** Reading tools are simply on or off. Anything that acts can also wait for approval. */
const modeNames = (permission: Permission): Record<Permission["mode"], string> =>
  permission.modes.includes("ask")
    ? { allow: "Do it alone", ask: "Ask me first", deny: "Never" }
    : { allow: "On", ask: "Ask me first", deny: "Off" };

export function Permissions() {
  const { business } = useBusiness();
  if (business.role !== "owner") {
    return <p className="text-muted">Only the owner can see and change what the assistant may do.</p>;
  }
  return <PermissionList />;
}

function PermissionList() {
  const { api, key } = useBusiness();
  const queryClient = useQueryClient();
  const queryKey = [...key, "permissions"];
  const permissions = useQuery({ queryKey, queryFn: () => api.get<Permission[]>("/assistant/permissions") });
  const save = useMutation({
    mutationFn: (choices: Record<string, string>) =>
      api.put<Permission[]>("/assistant/permissions", { permissions: choices }),
    onSuccess: (saved) => { queryClient.setQueryData(queryKey, saved); },
  });
  if (!permissions.data) return <Loading error={permissions.error} retry={permissions.refetch} />;
  const data = permissions.data;

  const choose = (changed: string, mode: string) =>
    save.mutate(Object.fromEntries(data.map((p) => [p.key, p.key === changed ? mode : p.mode])));

  return (
    <>
      <p className="mb-6 text-muted">
        What the assistant may do. When something is off, it tells customers it needs to check with you.
      </p>
      <FormError error={save.error} />
      <ul className="rounded-lg border border-line bg-surface px-5 py-1">
        {data.map((permission) => (
          <PermissionRow key={permission.key} permission={permission} disabled={save.isPending}
            choose={(mode) => choose(permission.key, mode)} />
        ))}
      </ul>
      <p role="status" className="mt-3 min-h-5 text-sm text-good">{save.isSuccess && "Saved"}</p>
      <h2 className="mt-6 mb-2 font-medium">Always your decision</h2>
      <p className="text-muted">
        Accepting work, agreeing to a discount or anything involving money will always need your approval. The assistant can’t do
        those things yet. They’ll appear here as they’re built, with no setting to skip your approval.
      </p>
    </>
  );
}

function PermissionRow({ permission, disabled, choose }: { permission: Permission; disabled: boolean; choose: (mode: string) => void }) {
  const id = useId();
  const names = modeNames(permission);
  return (
    <li className="flex items-center justify-between gap-4 border-b border-line py-3 last:border-0">
      <label htmlFor={id}>{permission.label}</label>
      <select id={id} value={permission.mode} disabled={disabled} onChange={(event) => choose(event.target.value)}
        className="min-h-11 shrink-0 rounded-md border border-line bg-canvas px-3">
        {permission.modes.map((mode) => <option key={mode} value={mode}>{names[mode]}</option>)}
      </select>
    </li>
  );
}
