import { Outlet } from "react-router";

export function AuthLayout() {
  return (
    <main className="grid min-h-dvh content-start justify-items-center px-4 py-12 sm:content-center">
      <p className="mb-6 font-semibold">Executive Assistant</p>
      <div className="w-full max-w-md rounded-lg border border-line bg-surface p-6 sm:p-8">
        <Outlet />
      </div>
    </main>
  );
}
