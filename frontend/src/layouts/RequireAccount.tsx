import { Navigate, Outlet, useLocation } from "react-router";
import { useAccount } from "../hooks/useAccount";

export function RequireAccount() {
  const { data, isPending, isError, error, refetch } = useAccount();
  const location = useLocation();

  if (isPending) return <p className="p-8 text-muted">Loading…</p>;
  if (isError && !data) {
    return (
      <main className="p-8">
        <p role="alert" className="text-bad">{error.message}</p>
        <button type="button" onClick={() => void refetch()} className="mt-3 min-h-11 font-medium text-accent underline">
          Try again
        </button>
      </main>
    );
  }
  if (!data) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return <Outlet />;
}
