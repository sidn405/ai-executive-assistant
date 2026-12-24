import { ArrowLeft } from "lucide-react";
import { Link, Outlet } from "react-router";
import { useAccount } from "../hooks/useAccount";
import { productName } from "../services/site";

/** Kept apart from the app's own menu: it is about every business, not the selected one. */
export function AdminLayout() {
  const { data: account } = useAccount();
  return (
    <div className="min-h-dvh">
      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-6 px-4 py-2 sm:px-8">
          <span className="font-semibold">{productName}</span>
          <Link to="/" className="flex min-h-11 items-center gap-2 text-sm font-medium text-accent"><ArrowLeft size={16} aria-hidden /> Back to the app</Link>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-4 py-8 sm:px-8">
        {account?.site_operator ? <Outlet /> : (
          <>
            <h1 className="text-2xl font-semibold">Page not found</h1>
            <Link to="/" className="mt-3 inline-block text-accent underline">Go to the dashboard</Link>
          </>
        )}
      </main>
    </div>
  );
}
