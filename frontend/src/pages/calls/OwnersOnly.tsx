import type { ReactNode } from "react";
import { useBusiness } from "../../hooks/useBusiness";

/** Callers' numbers and what they said are for owners and admins. */
export function OwnersOnly({ title, children }: { title: string; children: ReactNode }) {
  const { business } = useBusiness();
  return (
    <div className="max-w-4xl">
      <h1 className="mb-6 text-2xl font-semibold">{title}</h1>
      {business.role === "member" ? <p className="text-muted">Only an owner or admin can see callers and what they said.</p> : children}
    </div>
  );
}
