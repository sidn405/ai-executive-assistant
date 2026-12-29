import { LogOut, Menu, Moon, ShieldCheck, Sun, X } from "lucide-react";
import { useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router";
import { PageGuard } from "../components/PageGuard";
import { SetupReminder } from "../components/SetupReminder";
import { SiteLinks } from "../components/SiteLinks";
import { useAccount } from "../hooks/useAccount";
import { useSelectBusiness } from "../hooks/useBusiness";
import { useSignOut } from "../hooks/useSignOut";
import { useTheme } from "../hooks/useTheme";
import { isBuilt, navigation } from "../navigation";
import { productName } from "../services/site";

export function AppLayout() {
  const [open, setOpen] = useState(false);
  const menu = useRef<HTMLButtonElement>(null);
  const [theme, toggleTheme] = useTheme();
  const { data: account } = useAccount();
  const { businesses, selected, select } = useSelectBusiness();
  const logout = useSignOut();
  const { pathname } = useLocation();

  return (
    <div className="min-h-dvh lg:grid lg:grid-cols-[17.5rem_minmax(0,1fr)]">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:z-10 focus:bg-surface focus:p-3">
        Skip to content
      </a>
      <div onKeyDown={(event) => { if (event.key === "Escape" && open) { setOpen(false); menu.current?.focus(); } }}
        className="menu-panel border-line bg-surface lg:sticky lg:top-0 lg:h-dvh lg:overflow-y-auto lg:border-r">
        <div className="flex items-center justify-between gap-2 border-b border-line px-4 py-3">
          <span className="font-semibold">{productName}</span>
          <div className="flex">
            <button type="button" onClick={toggleTheme} className="grid size-11 place-items-center rounded-md text-muted hover:text-ink"
              aria-label={theme === "dark" ? "Use light theme" : "Use dark theme"}>
              {theme === "dark" ? <Sun size={18} /> : <Moon size={18} />}
            </button>
            <button ref={menu} type="button" onClick={() => setOpen(!open)} aria-expanded={open} aria-controls="navigation"
              className="grid size-11 place-items-center rounded-md lg:hidden" aria-label={open ? "Close menu" : "Open menu"}>
              {open ? <X size={20} /> : <Menu size={20} />}
            </button>
          </div>
        </div>
        <nav id="navigation" aria-label="Main" className={`${open ? "block" : "hidden"} px-2 py-4 lg:block`}>
          {businesses.length > 1 && (
            <div className="mb-5 px-3">
              <label htmlFor="business" className="mb-1 block text-xs font-medium text-muted">Business</label>
              <select id="business" value={selected?.id} onChange={(event) => select(event.target.value)}
                className="min-h-11 w-full rounded-md border border-line bg-canvas px-2 text-sm">
                {businesses.map((b) => <option key={b.id} value={b.id}>{b.name}{b.is_demo && " (demo)"}</option>)}
              </select>
            </div>
          )}
          {businesses.length === 1 && <p className="mb-5 truncate px-3 text-sm font-medium">{selected?.name}</p>}
          {navigation.map(({ group, sections }) => (
            <div key={group} className="mb-5">
              <h2 className="px-3 pb-1 text-xs font-medium text-muted">{group}</h2>
              <ul>
                {sections.map(({ path, label, phase, built, icon: Icon }) => (
                  <li key={path}>
                    <NavLink to={path} end={path === "/"} onClick={() => setOpen(false)}
                      className={({ isActive }) =>
                        `flex min-h-11 items-center gap-3 rounded-md px-3 text-sm lg:min-h-9 ${isActive ? "bg-canvas font-medium text-accent" : "hover:bg-canvas"}`}>
                      <Icon size={16} aria-hidden className="shrink-0" />
                      <span className="min-w-0 flex-1">{label}</span>
                      {!isBuilt({ phase, built }) && <span className="text-xs text-muted">Later</span>}
                    </NavLink>
                  </li>
                ))}
              </ul>
            </div>
          ))}
          <div className="border-t border-line px-3 pt-4">
            <p className="truncate text-sm text-muted" title={account?.email}>{account?.email}</p>
            {account?.site_operator && (
              <Link to="/admin" className="flex min-h-11 items-center gap-2 text-sm font-medium hover:text-accent"><ShieldCheck size={16} aria-hidden /> Site administration</Link>
            )}
            <button type="button" onClick={() => logout.mutate()} disabled={logout.isPending}
              className="flex min-h-11 items-center gap-2 text-sm font-medium hover:text-accent">
              <LogOut size={16} aria-hidden /> Sign out
            </button>
            <SiteLinks />
            {logout.error && <p role="alert" className="text-sm text-bad">{logout.error.message}</p>}
          </div>
        </nav>
      </div>
      <main id="main" className="px-4 py-8 sm:px-8 lg:px-12">
        {selected?.is_demo && (
          <p className="mb-6 w-fit rounded-md border border-warn px-3 py-1.5 text-sm text-warn"><strong>Demo.</strong> This business, its prices and its contact details are made up.</p>
        )}
        {selected && pathname !== "/" && pathname !== "/setup" && <SetupReminder key={selected.id} />}
        <PageGuard path={pathname}><Outlet /></PageGuard>
      </main>
    </div>
  );
}
