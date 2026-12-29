import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { PhoneNumber } from "../../services/api";
import { ExistingNumber } from "./ExistingNumber";
import { OwnersOnly } from "./OwnersOnly";

const link = "font-medium text-accent underline";

export function Receptionist() {
  return <OwnersOnly title="Telephone Receptionist"><Overview /></OwnersOnly>;
}

function Overview() {
  const { api, key } = useBusiness();
  const numbers = useQuery({ queryKey: [...key, "phone-numbers"], queryFn: () => api.get<PhoneNumber[]>("/phone-numbers") });
  if (!numbers.data) return <Loading error={numbers.error} retry={numbers.refetch} />;
  return (
    <div className="space-y-6">
      <p>
        {numbers.data.length === 0
          ? <>No number is connected yet, so calls can’t reach the assistant. The owner can pick one under <Link to="/settings/calls" className={link}>Settings &gt; Calls</Link>.</>
          : <>Calls to <span className="font-medium">{numbers.data.map((n) => n.e164).join(", ")}</span> are answered by your assistant. It says it is an AI, answers from your saved records, and takes messages.</>}
      </p>
      <ul className="list-disc space-y-2 pl-5">
        <li><Link to="/calls" className={link}>Call History</Link>: every call with its summary and what was said.</li>
        <li><Link to="/messages" className={link}>Messages</Link>: messages from callers and requests waiting for your decision.</li>
        <li><Link to="/settings/calls" className={link}>Settings &gt; Calls</Link>: your number, transfers to your phone, after hours, spam and blocked numbers.</li>
        <li><Link to="/assistant" className={link}>My AI Assistant</Link>: its name, greeting, voice and questions for callers.</li>
        <li><Link to="/knowledge" className={link}>Knowledge Base</Link>: the prices and answers it gives.</li>
      </ul>
      <p className="text-sm text-muted">Calls aren’t recorded. Transcripts are kept for the period set under Business details.</p>
      <ExistingNumber appNumber={numbers.data[0]?.e164} />
    </div>
  );
}
