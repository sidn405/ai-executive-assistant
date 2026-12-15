import { useQuery } from "@tanstack/react-query";
import { api, type DevMessage } from "../services/api";

function withLinks(text: string) {
  return text.split(/(https?:\/\/\S+)/).map((part, index) =>
    // Only links back to this app, opened in place of this page.
    part.startsWith(`${location.origin}/`)
      ? <a key={index} href={part} className="break-all text-accent underline">{part}</a>
      : part);
}

export function DevOutbox() {
  const { data, isPending, error } = useQuery({
    queryKey: ["dev-outbox"],
    queryFn: () => api.get<DevMessage[]>("/dev/outbox"),
    refetchInterval: 2000,
    retry: false,
  });
  return (
    <main className="mx-auto max-w-2xl px-4 py-10">
      <h1 className="text-2xl font-semibold">Test outbox</h1>
      <p className="mt-2 mb-6 text-warn">Development only. These messages were not sent to anyone.</p>
      {isPending && <p className="text-muted">Loading…</p>}
      {error && <p role="alert" className="text-bad">{error.message}</p>}
      {data?.length === 0 && <p className="text-muted">No messages yet.</p>}
      <ul className="space-y-4">
        {data?.map((message) => (
          <li key={message.id} className="rounded-lg border border-line bg-surface p-5">
            <h2 className="font-medium">{message.subject}</h2>
            <p className="mt-1 text-sm break-all text-muted">
              To {message.to}, {new Date(message.sent_at).toLocaleString()}{message.reply_to ? `. Replies to ${message.reply_to}` : ""}
            </p>
            {(message.attachments ?? []).map((a) => (
              <p key={a.filename} className="mt-1 text-sm text-muted">Attached: {a.filename} ({Math.ceil(a.size / 1024)} KB, not kept here)</p>
            ))}
            <p className="mt-4 text-sm whitespace-pre-wrap">{withLinks(message.text)}</p>
          </li>
        ))}
      </ul>
    </main>
  );
}
