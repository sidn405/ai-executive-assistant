import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { FormError, textButton } from "../components/Form";
import { accountKey, useAccount } from "../hooks/useAccount";
import { useSelectBusiness } from "../hooks/useBusiness";
import { useSignOut } from "../hooks/useSignOut";
import { businessApi, type BusinessSummary } from "../services/api";
import { productName } from "../services/site";
import { DeleteAccount, DeleteBusiness, DownloadRecords } from "./settings/Leaving";

export const isClosed = (business: BusinessSummary) => business.status === "suspended" || business.status === "deleting";

const longDate = new Intl.DateTimeFormat("en-US", { dateStyle: "long" });

/** In place of every page of a business that is suspended or being deleted. */
export function Closed({ business }: { business: BusinessSummary }) {
  const client = useQueryClient();
  const { data: account } = useAccount();
  const { businesses, select } = useSelectBusiness();
  const signOut = useSignOut();
  const keep = useMutation({
    mutationFn: () => businessApi(business.id).post("/business/keep", {}),
    // Also after a refusal: the 30 days may have ended while this page was open.
    onSettled: () => client.invalidateQueries({ queryKey: accountKey }),
  });
  const owner = business.role === "owner";
  const until = business.erase_after ? new Date(business.erase_after) : null;
  const over = until !== null && until <= new Date();
  return (
    <main className="mx-auto min-h-dvh max-w-xl px-4 py-12">
      <p className="mb-3 font-semibold">{productName}</p>
      <div className="rounded-lg border border-line bg-surface p-6 sm:p-8">
        {businesses.length > 1 && (
          <div className="mb-6">
            <label htmlFor="business" className="mb-1 block text-sm font-medium">Business</label>
            <select id="business" value={business.id} onChange={(event) => select(event.target.value)} className="min-h-11 w-full rounded-md border border-line bg-canvas px-3">
              {businesses.map((b) => <option key={b.id} value={b.id}>{b.name}{b.is_demo && " (demo)"}</option>)}
            </select>
          </div>
        )}
        {until ? (
          <>
            <h1 className="mb-2 text-xl font-semibold break-words">{business.name} is being deleted</h1>
            {over ? <p className="text-muted">The 30 days are over, so this can’t be undone any more. Everything in it is about to be erased.</p> : (
              <>
                <p className="text-muted">It has stopped working. On {longDate.format(until)}, everything in it is erased for good.</p>
                {owner ? (
                  <div className="mt-5">
                    <FormError error={keep.error} />
                    <button type="button" disabled={keep.isPending} onClick={() => keep.mutate()}
                      className="min-h-11 rounded-md bg-accent px-5 font-medium text-surface disabled:opacity-60">{keep.isPending ? "One moment…" : "Keep this business"}</button>
                  </div>
                ) : <p className="mt-3 text-muted">An owner can still keep it until then.</p>}
              </>
            )}
          </>
        ) : (
          <>
            <h1 className="mb-2 text-xl font-semibold break-words">{business.name} is suspended</h1>
            <p className="text-muted">The people who run this service have stopped it. Calls aren’t answered, nothing is sent, and its plan won’t renew while it is suspended. Its records are kept. If you think this is a mistake, <Link to="/contact" className="text-accent underline">write to us</Link>.</p>
          </>
        )}
        <div className="mt-6 border-t border-line">
          {owner && <DownloadRecords business={business} />}
          {owner && !until && <DeleteBusiness business={business} />}
          <DeleteAccount />
        </div>
        <FormError error={signOut.error} />
        <div className="mt-2 flex flex-wrap gap-x-6">
          <button type="button" disabled={signOut.isPending} onClick={() => signOut.mutate()} className={textButton}>Sign out</button>
          <Link to="/new-business" className={`${textButton} inline-flex items-center`}>Add another business</Link>
          {account?.site_operator && <Link to="/admin" className={`${textButton} inline-flex items-center`}>Site administration</Link>}
        </div>
      </div>
    </main>
  );
}
