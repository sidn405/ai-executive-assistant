import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Field, FormError, TextArea } from "../../components/Form";
import { useBusiness } from "../../hooks/useBusiness";
import type { Newsletter, NewsletterDraft, NewsletterInput } from "../../services/api";
import { button, quiet } from "../customers/Customers";

export type Words = Pick<NewsletterInput, "kind" | "subject" | "heading" | "body" | "button_label" | "button_url">;

export function useRefresh() {
  const { key } = useBusiness();
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: [...key, "newsletters"] });
}

/** The words of a draft. The assistant's draft only fills the form in: nothing is kept until it is saved. */
export function Editor({ start, id, saved, changed, close }: {
  start: Words; id?: string; saved: (n: Newsletter) => void; changed?: () => void; close?: () => void;
}) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [words, setWords] = useState(start);
  const [toCheck, setToCheck] = useState<string[]>([]);
  const save = useMutation({
    mutationFn: (body: NewsletterInput) => id ? api.put<Newsletter>(`/newsletters/${id}`, body) : api.post<Newsletter>("/newsletters", body),
    onSuccess: (n) => { void refresh(); saved(n); },
  });
  const set = (field: keyof Words) => (event: { target: { value: string } }) => {
    setWords((all) => ({ ...all, [field]: event.target.value }));
    save.reset();
    changed?.();
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate({ ...words, button_label: words.button_label || null, button_url: words.button_url || null });
  };
  return (
    <div className="rounded-lg border border-line bg-surface p-5">
      <Ask kind={words.kind} filled={Boolean(words.body.trim())} use={({ to_check, ...draft }) => { setWords((all) => ({ ...all, ...draft })); setToCheck(to_check); save.reset(); changed?.(); }} />
      {toCheck.length > 0 && (
        <div role="status" className="mb-4 rounded-md border border-warn p-3 text-sm">
          <p className="font-medium">Check before you send:</p>
          <ul className="list-disc pl-5">{toCheck.map((c) => <li key={c} className="break-words">{c}</li>)}</ul>
        </div>
      )}
      <form onSubmit={submit} aria-label={id ? "Edit" : `New ${words.kind}`}>
        <Field label="Email subject" name="subject" maxLength={200} value={words.subject} onChange={set("subject")} autoComplete="off" />
        <Field label="Heading" name="heading" maxLength={200} value={words.heading} onChange={set("heading")} autoComplete="off" />
        <TextArea label="Message" name="body" rows={words.kind === "flyer" ? 6 : 12} maxLength={10000} required value={words.body} onChange={set("body")}
          hint="Leave an empty line between paragraphs. Start a line with “## ” for a small heading, or “- ” for a list." />
        <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
          <Field label="Button words (optional)" name="button_label" maxLength={200} required={false} value={words.button_label ?? ""} onChange={set("button_label")} hint="Such as Book a clean" />
          <Field label="Button opens (optional)" name="button_url" maxLength={500} required={false} value={words.button_url ?? ""} onChange={set("button_url")} hint="A web address" />
        </div>
        <p className="mb-4 text-sm text-muted">Your name, postal address, phone and an unsubscribe link are added to every email.</p>
        <FormError error={save.error} />
        <div className="flex flex-wrap items-center gap-3">
          <button type="submit" className={button} disabled={save.isPending}>{save.isPending ? "Saving…" : id ? "Save changes" : "Save draft"}</button>
          {close && <button type="button" className={quiet} onClick={close}>Cancel</button>}
          <p role="status" className="text-sm text-good">{save.isSuccess && id && "Saved"}</p>
        </div>
      </form>
    </div>
  );
}

function Ask({ kind, filled, use }: { kind: Words["kind"]; filled: boolean; use: (draft: NewsletterDraft) => void }) {
  const { api } = useBusiness();
  const ask = useMutation({ mutationFn: (about: string) => api.post<NewsletterDraft>("/newsletters/suggest", { kind, about }), onSuccess: use });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (filled && !window.confirm("Replace the words below with a new draft?")) return;
    ask.mutate(String(new FormData(event.currentTarget).get("about")));
  };
  return (
    <form onSubmit={submit} className="mb-6 border-b border-line pb-6" aria-label="Ask your assistant">
      <TextArea label="Let your assistant draft it (optional)" name="about" required maxLength={2000} rows={2}
        placeholder={kind === "flyer" ? "Two rooms free with any deep clean booked in April" : "Spring cleaning tips, and that we now clean offices"}
        hint="Say what it’s about. It uses your stored services and prices, and what you write here." />
      <FormError error={ask.error} />
      <button type="submit" className={quiet} disabled={ask.isPending}>{ask.isPending ? "Drafting…" : "Draft it for me"}</button>
    </form>
  );
}
