import { Moon, Sun } from "lucide-react";
import { useEffect } from "react";
import { Link, Outlet, useLocation } from "react-router";
import { SiteLinks } from "../components/SiteLinks";
import { useTheme } from "../hooks/useTheme";
import { productName } from "../services/site";

/** For pages anyone can read, signed in or not. */
export function PublicLayout() {
  const [theme, toggleTheme] = useTheme();
  const { pathname } = useLocation();
  useEffect(() => { window.scrollTo(0, 0); }, [pathname]);
  const dark = theme === "dark";
  const width = "mx-auto max-w-3xl px-4 sm:px-8";
  return (
    <div className="flex min-h-dvh flex-col">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:z-10 focus:bg-surface focus:p-3">Skip to content</a>
      <header className="menu-panel border-b border-line bg-surface">
        <div className={`${width} flex items-center justify-between py-3`}>
          <Link to="/" className="flex min-h-11 items-center font-semibold hover:text-accent">{productName}</Link>
          <button type="button" onClick={toggleTheme} className="grid size-11 place-items-center rounded-md text-muted hover:text-ink"
            aria-label={dark ? "Use light theme" : "Use dark theme"}>
            {dark ? <Sun size={18} /> : <Moon size={18} />}
          </button>
        </div>
      </header>
      <main id="main" className={`${width} w-full flex-1 py-10 sm:py-14`}><Outlet /></main>
      <footer className="border-t border-line"><SiteLinks className={`${width} py-4`} /></footer>
    </div>
  );
}
