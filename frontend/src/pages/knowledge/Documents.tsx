import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ChangeEvent, type FormEvent } from "react";
import { Checkbox, Field, FormError, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { KnowledgeFile, KnowledgePassage } from "../../services/api";
import { OwnersOnly } from "../calls/OwnersOnly";
import { quiet } from "../customers/Customers";

const MAX_BYTES = 10_000_000;
const uploaded = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" });
const kindLabel: Record<string, string> = { "application/pdf": "PDF", "text/plain": "Text", "text/markdown": "Markdown" };

const countPassages = (n: number) => `${n} ${n === 1 ? "passage" : "passages"}`;

function size(bytes: number) {
  return bytes < 1_000_000 ? `${Math.max(1, Math.round(bytes / 1000))} KB` : `${(bytes / 1_000_000).toFixed(1)} MB`;
}

export function Documents() {
  return <OwnersOnly title="Documents"><Library /></OwnersOnly>;
}

function useRefresh() {
  const { key } = useBusiness();
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: [...key, "knowledge"] });
}

function Library() {
  const { api, key } = useBusiness();
  const documents = useQuery({ queryKey: [...key, "knowledge", "documents"], queryFn: () => api.get<KnowledgeFile[]>("/knowledge/documents") });
  return (
    <div className="space-y-8">
      <p className="text-muted">
        Upload handbooks, guides and policies for your assistant to answer from. When your common questions don’t cover something,
        it searches these and says which document the answer came from. Prices and appointment times still come only from your
        services and calendar, never from a document.
      </p>
      <Upload />
      <section aria-labelledby="your-documents">
        <h2 id="your-documents" className="mb-2 font-medium">Your documents</h2>
        {!documents.data ? <Loading error={documents.error} retry={documents.refetch} />
          : documents.data.length === 0 ? <p className="text-muted">None yet.</p>
          : <ul className="space-y-3">{documents.data.map((d) => <DocumentRow key={d.id} document={d} />)}</ul>}
      </section>
      {(documents.data?.length ?? 0) > 0 && <TrySearch />}
    </div>
  );
}

function Upload() {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const send = useMutation({
    mutationFn: (body: { filename: string; data: string }) => api.post<KnowledgeFile>("/knowledge/documents", body),
    onSuccess: (made) => { setDone(`Added “${made.title}”: ${countPassages(made.chunk_count)} read.`); void refresh(); },
  });
  const choose = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    setDone(null);
    if (!file) return;
    if (file.size > MAX_BYTES) { setProblem("Files can be up to 10 MB."); return; }
    setProblem(null);
    const reader = new FileReader();
    reader.onload = () => { send.mutate({ filename: file.name, data: String(reader.result).split(",", 2)[1] ?? "" }); };
    reader.readAsDataURL(file);
  };
  return (
    <section aria-labelledby="add-document" className="rounded-lg border border-line bg-surface p-5">
      <h2 id="add-document" className="mb-2 font-medium">Add a document</h2>
      <div className="flex flex-wrap items-center gap-3">
        <label className={`${quiet} inline-flex cursor-pointer items-center`}>
          {send.isPending ? "Reading…" : "Choose a file"}
          <input type="file" accept=".pdf,.txt,.md,.markdown,application/pdf,text/plain,text/markdown" className="sr-only"
            onChange={choose} disabled={send.isPending} />
        </label>
        <span className="text-sm text-muted">PDF, text (.txt) or Markdown (.md), up to 10 MB. A scanned PDF needs text recognition first.</span>
      </div>
      {problem && <p role="alert" className="mt-3 text-sm text-bad">{problem}</p>}
      <div className="mt-3"><FormError error={send.error} /></div>
      {done && <p role="status" className="text-sm text-muted">{done}</p>}
    </section>
  );
}

function DocumentRow({ document: d }: { document: KnowledgeFile }) {
  const { api, key, business } = useBusiness();
  const refresh = useRefresh();
  const [editing, setEditing] = useState(false);
  const [reading, setReading] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const change = useMutation({
    mutationFn: (body: { title?: string; active?: boolean }) => api.patch<KnowledgeFile>(`/knowledge/documents/${d.id}`, body),
    onSuccess: () => { setEditing(false); void refresh(); },
  });
  const remove = useMutation({ mutationFn: () => api.delete(`/knowledge/documents/${d.id}`), onSuccess: () => void refresh() });
  const passages = useQuery({
    queryKey: [...key, "knowledge", "passages", d.id],
    queryFn: () => api.get<KnowledgePassage[]>(`/knowledge/documents/${d.id}/passages`),
    enabled: reading,
  });
  const file = `/api/v1/knowledge/documents/${d.id}/file?business=${business.id}`;
  const rename = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    change.mutate({ title: String(new FormData(event.currentTarget).get("title")) });
  };
  const facts = [kindLabel[d.content_type] ?? "File", d.page_count ? `${d.page_count} ${d.page_count === 1 ? "page" : "pages"}` : null, size(d.size_bytes),
    countPassages(d.chunk_count), `added ${uploaded.format(new Date(d.created_at))}`].filter(Boolean).join(" · ");
  return (
    <li className="rounded-lg border border-line bg-surface p-4">
      {editing ? (
        <form onSubmit={rename} className="max-w-md">
          <Field label="Title" name="title" maxLength={200} defaultValue={d.title} />
          <div className="flex gap-3">
            <button type="submit" className={quiet} disabled={change.isPending}>Save</button>
            <button type="button" className={textButton} onClick={() => setEditing(false)}>Cancel</button>
          </div>
        </form>
      ) : (
        <>
          <p className="font-medium">{d.title}</p>
          <p className="text-sm text-muted">{d.filename} · {facts}</p>
        </>
      )}
      <div className="mt-2">
        <Checkbox label="The assistant answers from this" name={`active-${d.id}`} checked={d.active}
          disabled={change.isPending} onChange={(event) => change.mutate({ active: event.target.checked })} />
      </div>
      <div className="flex flex-wrap items-center gap-x-4">
        <button type="button" className={textButton} aria-expanded={reading} onClick={() => setReading(!reading)}>
          {reading ? "Hide the text" : "See the text it read"}
        </button>
        {d.content_type === "application/pdf" && <a className={`${textButton} inline-flex items-center`} href={file} target="_blank" rel="noreferrer">Open</a>}
        <a className={`${textButton} inline-flex items-center`} href={`${file}&download=true`}>Download</a>
        {!editing && <button type="button" className={textButton} onClick={() => setEditing(true)}>Rename</button>}
        {deleting ? (
          <span className="flex items-center gap-3">
            <span className="text-sm">Delete it and its text?</span>
            <button type="button" className={textButton} disabled={remove.isPending} onClick={() => remove.mutate()}>Yes, delete</button>
            <button type="button" className={textButton} onClick={() => setDeleting(false)}>Keep it</button>
          </span>
        ) : <button type="button" className={textButton} onClick={() => setDeleting(true)}>Delete</button>}
      </div>
      <FormError error={change.error ?? remove.error} />
      {reading && (
        !passages.data ? <Loading error={passages.error} retry={passages.refetch} /> : (
          <ol className="mt-3 max-h-96 space-y-3 overflow-y-auto border-t border-line pt-3 text-sm">
            {passages.data.map((p, i) => (
              <li key={i}>
                {p.page && <p className="text-xs text-muted">Page {p.page}</p>}
                <p className="whitespace-pre-line">{p.text}</p>
              </li>
            ))}
          </ol>
        )
      )}
    </li>
  );
}

function TrySearch() {
  const { api } = useBusiness();
  const search = useMutation({ mutationFn: (q: string) => api.get<KnowledgePassage[]>(`/knowledge/search?q=${encodeURIComponent(q)}`) });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    search.mutate(String(new FormData(event.currentTarget).get("q")));
  };
  return (
    <section aria-labelledby="try-search">
      <h2 id="try-search" className="mb-2 font-medium">Try a question</h2>
      <form onSubmit={submit} className="flex max-w-xl flex-wrap items-end gap-3">
        <div className="min-w-64 flex-1"><Field label="A question a customer might ask" name="q" maxLength={300} /></div>
        <button type="submit" className={`${quiet} mb-4`} disabled={search.isPending}>Search</button>
      </form>
      <FormError error={search.error} />
      {search.data && (
        search.data.length === 0
          ? <p className="text-muted">Nothing found. The assistant would say it needs to check with you.</p>
          : (<>
            <p className="mb-2 text-sm text-muted">What the assistant would read, best first:</p>
            <ol className="space-y-3">
              {search.data.map((p, i) => (
                <li key={i} className="rounded-lg border border-line bg-surface p-4 text-sm">
                  <p className="mb-1 font-medium">{p.title}{p.page ? `, page ${p.page}` : ""}</p>
                  <p className="whitespace-pre-line">{p.text}</p>
                </li>
              ))}
            </ol>
          </>)
      )}
    </section>
  );
}
