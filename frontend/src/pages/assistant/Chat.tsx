import { useQuery } from "@tanstack/react-query";
import { Plus, SendHorizontal } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { FormError, Select } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import { useChat } from "../../hooks/useChat";
import type { Assistant, Line } from "../../services/api";
import { fetchReadiness } from "../../services/health";

export function Chat() {
  const { business } = useBusiness();
  return <Conversation key={business.id} />;
}

function Conversation() {
  const { api, key } = useBusiness();
  const { id, list, lines, reply, error, open, send } = useChat();
  const assistant = useQuery({ queryKey: [...key, "assistant"], queryFn: () => api.get<Assistant>("/assistant") });
  const readiness = useQuery({ queryKey: ["readiness"], queryFn: fetchReadiness, retry: false });
  const [text, setText] = useState("");
  const box = useRef<HTMLTextAreaElement>(null);
  const end = useRef<HTMLDivElement>(null);

  const stored = id ? lines.data ?? [] : [];
  const length = stored.length + (reply?.answer.text.length ?? 0);
  useEffect(() => { if (length) end.current?.scrollIntoView?.({ block: "nearest" }); }, [length]);

  async function submit(event?: FormEvent) {
    event?.preventDefault();
    const question = text.trim();
    if (!question || reply) return;
    setText("");
    if (!await send(question)) setText((typed) => typed || question); // so that it can be sent again
    box.current?.focus();
  }

  function onKeyDown(event: KeyboardEvent) {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    void submit();
  }

  if (!assistant.data) return <Loading error={assistant.error} retry={assistant.refetch} />;
  const name = assistant.data.name;
  const earlier = list.data ?? [];
  return (
    <>
      <p className="mb-4 text-muted">Ask what a customer might ask. {name} answers only from what you have saved.</p>
      {readiness.data?.mocked_providers.includes("llm") && (
        <p className="mb-4 rounded-lg border border-warn px-4 py-3 text-sm text-warn">
          <strong>Practice mode.</strong> Replies come from a simple stand-in, not from Claude. It looks up your real records, but it doesn’t
          understand questions or follow the personality you chose.
        </p>
      )}
      <div className="flex flex-wrap items-end gap-x-4">
        {earlier.length > 0 && (
          <div className="min-w-0 flex-1 basis-56">
            <Select label="Conversation" value={earlier.some((c) => c.id === id) ? id ?? "" : ""} disabled={reply !== null}
              onChange={(event) => open(event.target.value || null)}
              options={[{ value: "", label: "New conversation" }, ...earlier.map((c) => ({ value: c.id, label: c.title ?? "Untitled" }))]} />
          </div>
        )}
        {id && (
          <button type="button" disabled={reply !== null} onClick={() => { open(null); box.current?.focus(); }}
            className="mb-4 flex min-h-11 items-center gap-2 font-medium text-accent disabled:opacity-60">
            <Plus size={18} aria-hidden /> New
          </button>
        )}
      </div>

      <div role="log" aria-label="Conversation" aria-busy={reply !== null} className="space-y-5 rounded-lg border border-line bg-surface p-4 sm:p-6">
        <Bubble name={name} line={{ role: "assistant", text: assistant.data.opening, lookups: [], cut_short: false }} />
        {id && !reply && !lines.data && <Loading error={lines.error} retry={lines.refetch} />}
        {stored.map((line, index) => <Bubble key={index} name={name} line={line} />)}
        {reply && (
          <>
            <Bubble name={name} line={reply.question} />
            <Bubble name={name} line={reply.answer} working={reply.lookingUp ? "Checking your records…" : "Thinking…"} />
          </>
        )}
      </div>

      <form onSubmit={(event) => void submit(event)} className="sticky bottom-0 bg-canvas pt-4 pb-4">
        <FormError error={error} />
        <div className="flex items-end gap-2">
          <textarea ref={box} aria-label="Your message" placeholder="How much is…?" rows={1} maxLength={2000}
            value={text} onChange={(event) => setText(event.target.value)} onKeyDown={onKeyDown}
            className="field-sizing-content max-h-40 min-h-11 w-full min-w-0 resize-none rounded-md border border-line bg-surface px-3 py-2 text-base" />
          <button type="submit" aria-label="Send" disabled={reply !== null || !text.trim()}
            className="grid size-11 shrink-0 place-items-center rounded-md bg-accent text-surface disabled:opacity-60">
            <SendHorizontal size={18} aria-hidden />
          </button>
        </div>
      </form>
      <div ref={end} />
    </>
  );
}

function Bubble({ name, line, working }: { name: string; line: Line; working?: string }) {
  const mine = line.role === "user";
  return (
    <div className={mine ? "ml-auto w-fit max-w-[85%] rounded-lg bg-canvas px-4 py-3" : ""}>
      <p className={mine ? "sr-only" : "mb-1 text-sm font-medium text-accent"}>{mine ? "You" : name}</p>
      {line.text && <p className="break-words whitespace-pre-wrap">{mine ? line.text : withBold(line.text)}</p>}
      {!line.text && working && <p className="text-muted">{working}</p>}
      {line.cut_short && <p className="mt-2 text-sm text-warn">This reply reached its length limit and stopped early.</p>}
      {line.lookups.length > 0 && <p className="mt-2 text-sm text-muted">Looked up with: {line.lookups.join("; ")}</p>}
    </div>
  );
}

/** The assistant is told to write plain text. If it marks bold anyway, show bold rather than the asterisks. */
function withBold(text: string) {
  return text.split(/\*\*(\S(?:[^*\n]*\S)?)\*\*/).map((part, index) => (index % 2 ? <strong key={index}>{part}</strong> : part));
}
