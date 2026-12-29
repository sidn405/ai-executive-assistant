import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { FormError, textButton } from "../../components/Form";
import { given, Identity, useTwoStep, type Given } from "../../components/Identity";
import { accountKey, useAccount } from "../../hooks/useAccount";
import { api, businessApi, type BusinessSummary } from "../../services/api";

/** A button that opens an explanation and asks for the password before anything happens. */
function Confirmed({ title, about, button, busy, run, done, final = false, children }: {
  title: string; about: ReactNode; button: string; busy: string; run: (body: Given) => Promise<unknown>; done?: string; final?: boolean; children?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const twoStep = useTwoStep();
  const act = useMutation({ mutationFn: run, onSuccess: () => setOpen(false) });
  return (
    <section aria-label={title} className="border-b border-line py-4 last:border-0">
      <h3 className="font-medium">{title}</h3>
      <div className="mt-1 text-sm text-muted">{about}</div>
      <div role="status">{act.isSuccess && done && <p className="mt-2 text-sm text-good">{done}</p>}</div>
      {!open ? <button type="button" className={textButton} onClick={() => { act.reset(); setOpen(true); }}>{title}</button> : (
        <form className="mt-3 max-w-sm" onSubmit={(event) => { event.preventDefault(); act.mutate(given(new FormData(event.currentTarget))); }}>
          {children}
          <Identity on={twoStep.data?.on ?? false} />
          <FormError error={act.error ?? twoStep.error} />
          <div className="flex flex-wrap items-center gap-4">
            <button type="submit" disabled={act.isPending || !twoStep.data}
              className={`min-h-11 rounded-md px-5 font-medium text-surface disabled:opacity-60 ${final ? "bg-bad" : "bg-accent"}`}>{act.isPending ? busy : button}</button>
            <button type="button" className={textButton} disabled={act.isPending} onClick={() => setOpen(false)}>Go back</button>
          </div>
        </form>
      )}
    </section>
  );
}

function save(file: Blob, name: string) {
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  // Some browsers start reading it only after this returns.
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

export function DownloadRecords({ business }: { business: BusinessSummary }) {
  return (
    <Confirmed title="Download everything" button="Download" busy="Preparing the file…" done="Downloaded. It holds your customers’ details, so keep it somewhere safe."
      about={<p>Every record {business.name} has, as spreadsheets in one zip file, with the documents and pictures you uploaded.</p>}
      run={async (body) => save(await businessApi(business.id).download("/business/download", body), "business-records.zip")} />
  );
}

export function DeleteBusiness({ business }: { business: BusinessSummary }) {
  const client = useQueryClient();
  return (
    <Confirmed title="Delete this business" button={`Delete ${business.name}`} busy="Deleting…" final
      about={<p>It stops working at once. You have 30 days to change your mind, then everything in it is erased for good.</p>}
      run={async (body) => {
        await businessApi(business.id).post("/business/delete", body);
        await client.invalidateQueries({ queryKey: accountKey });
      }}>
      <ul className="mb-4 list-disc space-y-1 pl-5 text-sm">
        <li>Calls won’t be answered. If you forward your own number here, turn that off first.</li>
        <li>Nothing more is sent, payment links stop working, and nobody in your team can open it.</li>
        <li>Its plan won’t renew after the time already paid for.</li>
      </ul>
    </Confirmed>
  );
}

export function DeleteAccount() {
  const client = useQueryClient();
  const { data: account } = useAccount();
  const going = account?.businesses.filter((b) => b.status === "deleting" && b.role === "owner") ?? [];
  return (
    <Confirmed title="Delete your account" button="Delete my account" busy="Deleting…" final
      about={<p>Your name, email address, password and sign-ins are erased at once. This can’t be undone.</p>}
      run={async (body) => {
        await api.post("/auth/delete-account", body);
        // Nothing from this account may stay visible to the next person.
        client.removeQueries({ predicate: (query) => query.queryKey[0] !== accountKey[0] });
        client.setQueryData(accountKey, null);
      }}>
      <ul className="mb-4 list-disc space-y-1 pl-5 text-sm">
        <li>You’ll be taken out of every business you belong to. What you did there stays with the business.</li>
        <li>A business can’t be left without an owner. Make someone else an owner first, or delete it.</li>
      </ul>
      {going.length > 0 && <p className="mb-4 text-sm text-warn">{going.map((b) => b.name).join(" and ")} is being deleted. Unless it has another owner, nobody will be able to keep it or download its records after this.</p>}
    </Confirmed>
  );
}
