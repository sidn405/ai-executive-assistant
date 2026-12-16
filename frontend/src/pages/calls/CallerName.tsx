import { useMutation, useQueryClient, type QueryKey } from "@tanstack/react-query";
import { FormError } from "../../components/Form";
import { useBusiness } from "../../hooks/useBusiness";
import type { CallItem } from "../../services/api";

type Choice = "rename" | "new_customer" | "keep";

/** The caller gave another name than the customer their number belongs to. Nothing changes
 * until the owner chooses. */
export function CallerName({ callId, customerName, callerName, invalidate }: {
  callId: string; customerName: string | null; callerName: string; invalidate: QueryKey[];
}) {
  const { api, key } = useBusiness();
  const queryClient = useQueryClient();
  const settle = useMutation({
    mutationFn: (choice: Choice) => api.post<CallItem>(`/calls/${callId}/caller-name`, { choice }),
    onSuccess: () => {
      for (const k of [...invalidate, [...key, "calls"], [...key, "customers"], [...key, "documents"]]) {
        void queryClient.invalidateQueries({ queryKey: k });
      }
    },
  });
  const saved = customerName ?? "this customer";
  const button = "min-h-11 rounded-md border border-line px-3 font-medium disabled:opacity-60";
  return (
    <div role="status" className="rounded-lg border border-line bg-surface p-4">
      <p className="mb-1">
        The caller said they’re <span className="font-medium">{callerName}</span>, but this number is saved as{" "}
        <span className="font-medium">{saved}</span>.
      </p>
      <p className="mb-3 text-sm text-muted">Nothing changes until you choose. The phone number stays with {saved} either way.</p>
      <div className="flex flex-wrap gap-3">
        <button type="button" className={button} disabled={settle.isPending} onClick={() => settle.mutate("new_customer")}>
          Make {callerName} a new customer
        </button>
        <button type="button" className={button} disabled={settle.isPending} onClick={() => settle.mutate("rename")}>
          Rename {saved} to {callerName}
        </button>
        <button type="button" className={button} disabled={settle.isPending} onClick={() => settle.mutate("keep")}>
          Keep it as {saved}
        </button>
      </div>
      <FormError error={settle.error} />
    </div>
  );
}
