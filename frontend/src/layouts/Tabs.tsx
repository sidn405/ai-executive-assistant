import { NavLink, Outlet } from "react-router";

export function Tabs({ title, tabs }: { title: string; tabs: { path: string; label: string }[] }) {
  return (
    <div className="max-w-2xl">
      <h1 className="text-2xl font-semibold">{title}</h1>
      <nav aria-label={title} className="mt-4 mb-8 flex flex-wrap gap-x-6 border-b border-line">
        {tabs.map(({ path, label }) => (
          <NavLink key={path} to={path} end className={({ isActive }) =>
            `-mb-px flex min-h-11 items-center border-b-2 ${isActive ? "border-accent font-medium text-accent" : "border-transparent text-muted hover:text-ink"}`}>
            {label}
          </NavLink>
        ))}
      </nav>
      <Outlet />
    </div>
  );
}
