import { useQuery } from "@tanstack/react-query";
import { Loading } from "../../components/Status";
import { api, type AdminBoard, type AdminLogEntry } from "../../services/api";
import { formatCents } from "../../services/money";
import { adminKey } from "./Admin";
import { extras } from "./Plans";

const when = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeStyle: "short" });

export function AccessLog({ board }: { board: AdminBoard }) {
  const log = useQuery({ queryKey: [...adminKey, "log"], queryFn: () => api.get<AdminLogEntry[]>("/platform-admin/log") });
  if (!log.data) return <Loading error={log.error} retry={log.refetch} />;
  return (
    <>
      <p className="mb-4 text-muted">Every time this page was opened, and everything done on it. The latest 200, newest first.</p>
      <ul className="divide-y divide-line rounded-lg border border-line bg-surface px-5">
        {log.data.map((entry) => (
          <li key={entry.id} className="py-3">
            <span className="block">{describe(entry, board)}</span>
            <span className="text-sm text-muted">{when.format(new Date(entry.created_at))}{entry.reason && `. ${entry.reason}`}</span>
          </li>
        ))}
      </ul>
    </>
  );
}

const cents = (value: unknown) => typeof value === "number" ? formatCents(value) : "none";
const plain = (value: unknown) => typeof value === "number" ? value.toLocaleString("en-US") : "none";
const figures: Record<string, [string, (value: unknown) => string]> = {
  price_cents: ["price", cents], call_minutes: ["call minutes", plain], chats: ["chats", plain], extra_minute_cents: ["extra minute", cents],
  newsletter_emails: ["newsletter emails", plain], daily_ai_limit_micros: ["Claude’s daily limit", (value) => cents(Number(value) / 10_000)],
};

function differences(changes: AdminLogEntry["changes"]) {
  const [from, to] = [changes?.from, changes?.to] as (Record<string, unknown> | undefined)[];
  if (!from || !to) return "";
  const found = [
    ...Object.entries(figures).filter(([key]) => from[key] !== to[key]).map(([key, [name, show]]) => `${name} from ${show(from[key])} to ${show(to[key])}`),
    ...Object.entries(extras).filter(([key]) => from[key] !== to[key]).map(([key, name]) => `${name} ${to[key] ? "added" : "taken away"}`),
  ];
  return found.length ? `: ${found.join(", ")}` : "";
}

function describe({ action, business_id, changes }: AdminLogEntry, board: AdminBoard) {
  const business = board.businesses.find((b) => b.id === business_id)?.name ?? "a business";
  const plan = (key: unknown) => board.plans.find((p) => p.key === key)?.name ?? "no plan";
  if (action === "unlock") return "Opened the admin page";
  if (action === "list") return "Saw the list of businesses";
  if (action === "view") return `Opened ${business}`;
  if (action === "set_plan") return `Moved ${business} from ${plan(changes?.from)} to ${plan(changes?.to)}`;
  if (action === "resume_newsletters") return `Turned ${business}’s newsletters back on`;
  if (action === "suspend") return `Suspended ${business}`;
  if (action === "reinstate") return `Reinstated ${business}`;
  return `Changed the ${plan(changes?.plan)} plan${differences(changes)}`;
}
