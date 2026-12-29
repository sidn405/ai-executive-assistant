import { Link } from "react-router";

const links = [["/terms", "Terms"], ["/privacy", "Privacy"], ["/refunds", "Refunds"], ["/contact", "Contact"]] as const;

export function SiteLinks({ className = "" }: { className?: string }) {
  return (
    <nav aria-label="About this site" className={`flex flex-wrap gap-x-6 text-sm text-muted ${className}`}>
      {links.map(([path, label]) => <Link key={path} to={path} className="flex min-h-11 items-center hover:text-accent">{label}</Link>)}
    </nav>
  );
}
