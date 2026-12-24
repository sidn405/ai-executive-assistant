import { Link, Outlet } from "react-router";
import { productName } from "../services/site";

export function AuthLayout() {
  return (
    <main className="grid min-h-dvh content-start justify-items-center px-4 py-12 sm:content-center">
      <Link to="/" className="mb-3 flex min-h-11 items-center font-semibold hover:text-accent">{productName}</Link>
      <div className="w-full max-w-md rounded-lg border border-line bg-surface p-6 sm:p-8">
        <Outlet />
      </div>
    </main>
  );
}
