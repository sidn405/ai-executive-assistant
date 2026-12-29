import type { ReactNode } from "react";
import { Link, Outlet } from "react-router";
import { SiteLinks } from "../components/SiteLinks";
import { productName } from "../services/site";

export const AuthLayout = () => <AuthCard><Outlet /></AuthCard>;

export function AuthCard({ children }: { children: ReactNode }) {
  return (
    <div className="grid min-h-dvh content-start justify-items-center px-4 py-12 sm:content-center">
      <Link to="/" className="mb-3 flex min-h-11 items-center font-semibold hover:text-accent">{productName}</Link>
      <main className="w-full max-w-md rounded-lg border border-line bg-surface p-6 sm:p-8">{children}</main>
      <SiteLinks className="mt-4 justify-center" />
    </div>
  );
}
