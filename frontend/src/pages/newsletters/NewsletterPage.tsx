import { useMutation, useQuery } from "@tanstack/react-query";
import { useState, type ChangeEvent, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { Field, FormError, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { Newsletter, NewsletterInput, Newsletters as Found } from "../../services/api";
import { OwnersOnly } from "../calls/OwnersOnly";
import { button, quiet } from "../customers/Customers";
import { Editor, useRefresh } from "./Editor";
import { kinds, Notices, progress, useNewsletters } from "./Newsletters";

const wordsOf = ({ kind, subject, heading, body, button_label, button_url }: Newsletter): NewsletterInput => ({ kind, subject, heading, body, button_label, button_url });

export function NewsletterPage() {
  return <OwnersOnly title="Newsletters and Flyers"><One /></OwnersOnly>;
}

function One() {
  const { id = "" } = useParams();
  const { api, key, business } = useBusiness();
  const all = useNewsletters();
  const [unsaved, setUnsaved] = useState(false);
  const found = useQuery({
    queryKey: [...key, "newsletters", "one", id],
    queryFn: () => api.get<Newsletter>(`/newsletters/${id}`),
    refetchInterval: ({ state }) => state.data?.status === "sending" ? 3000 : false,
  });
  if (!found.data) return <Loading error={found.error} retry={found.refetch} />;
  const n = found.data;
  const draft = n.status === "draft";
  return (
    <div className="space-y-8">
      <header>
        <Link to="/newsletters" className="text-accent underline">All newsletters and flyers</Link>
        <p className="mt-3 text-lg font-medium break-words">{n.subject}</p>
        <p role="status" className="text-sm text-muted">{kinds[n.kind]} · {progress(n)}</p>
        {n.skipped > 0 && <p className="text-sm text-muted">{n.skipped} left out: they unsubscribed, or their address was removed, before it went.</p>}
        {n.undelivered > 0 && <p className="text-sm text-muted">{n.undelivered} came back: the address doesn’t work, so it’s off your list.</p>}
        {n.complained > 0 && <p className="text-sm text-warn">{n.complained} marked as spam. {n.complained === 1 ? "That person is" : "Those people are"} off your list.</p>}
        {n.stopped > 0 && <p className="text-sm text-bad">{n.stopped} not sent: your newsletters were paused first. <Link to="/newsletters" className="underline">See why</Link></p>}
        {n.failed > 0 && <p className="text-sm text-bad">{n.failed} not sent: the email service wouldn’t take them.</p>}
      </header>
      {draft && <Editor key={n.id} id={n.id} start={wordsOf(n)} changed={() => setUnsaved(true)} saved={() => setUnsaved(false)} />}
      {draft && <Picture newsletter={n} />}
      <Preview newsletter={n} />
      <div className="flex flex-wrap items-center gap-3">
        {n.kind === "flyer" && <a href={`/api/v1/newsletters/${n.id}/pdf?business=${business.id}`} target="_blank" rel="noreferrer" className={`${quiet} inline-flex items-center`}>Print or save as PDF</a>}
        <Test id={n.id} />
        {!draft && <UseAgain newsletter={n} />}
      </div>
      {draft && all.data && <Send newsletter={n} found={all.data} unsaved={unsaved} />}
      {draft && <Delete id={n.id} />}
    </div>
  );
}

function Picture({ newsletter: n }: { newsletter: Newsletter }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [file, setFile] = useState<File | null>(null);
  const [problem, setProblem] = useState<Error | null>(null);
  const done = () => { setFile(null); void refresh(); };
  const save = useMutation({ mutationFn: (body: { data: string; shows: string }) => api.put(`/newsletters/${n.id}/picture`, body), onSuccess: done });
  const remove = useMutation({ mutationFn: () => api.delete(`/newsletters/${n.id}/picture`), onSuccess: done });
  const choose = (event: ChangeEvent<HTMLInputElement>) => {
    const chosen = event.target.files?.[0] ?? null;
    event.target.value = "";
    const large = chosen !== null && chosen.size > 5_000_000;
    setProblem(large ? new Error("Use a picture under 5 MB.") : null);
    setFile(large ? null : chosen);
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!file) return;
    const shows = String(new FormData(event.currentTarget).get("shows"));
    const reader = new FileReader();
    reader.onload = () => save.mutate({ data: String(reader.result).split(",", 2)[1] ?? "", shows });
    reader.readAsDataURL(file);
  };
  return (
    <section aria-labelledby="picture">
      <h2 id="picture" className="mb-2 font-medium">Picture</h2>
      <div className="rounded-lg border border-line bg-surface p-5">
        <p className="mb-3 text-muted break-words">{n.picture_text ? `It shows: ${n.picture_text}` : "None. It’s optional."}</p>
        <div className="flex flex-wrap items-center gap-3">
          <label className={`${quiet} inline-flex cursor-pointer items-center focus-within:outline-2`}>
            {n.picture_text ? "Replace picture" : "Add a picture"}
            <input type="file" accept="image/png,image/jpeg" className="sr-only" onChange={choose} disabled={save.isPending} />
          </label>
          {n.picture_text && <button type="button" className={textButton} disabled={remove.isPending} onClick={() => remove.mutate()}>Remove</button>}
          <span className="text-sm text-muted">PNG or JPEG, up to 5 MB. Use one you have the right to use.</span>
        </div>
        {file && (
          <form onSubmit={submit} className="mt-4">
            <p className="mb-2 text-sm break-words">{file.name}</p>
            <Field label="What does it show?" name="shows" maxLength={200} autoComplete="off" hint="For people who can’t see it, or whose email hides pictures" />
            <button type="submit" className={button} disabled={save.isPending}>{save.isPending ? "Saving…" : "Use this picture"}</button>
          </form>
        )}
        <FormError error={problem ?? save.error ?? remove.error} />
      </div>
    </section>
  );
}

function Preview({ newsletter: n }: { newsletter: Newsletter }) {
  const { api, key } = useBusiness();
  const preview = useQuery({ queryKey: [...key, "newsletters", "one", n.id, "preview"], queryFn: () => api.get<{ html: string }>(`/newsletters/${n.id}/preview`) });
  return (
    <section aria-labelledby="preview">
      <h2 id="preview" className="mb-2 font-medium">How it looks in an email</h2>
      {preview.data
        // Sandboxed: nothing in it can run, open or send anything.
        ? <iframe title="Preview of the email" sandbox="" srcDoc={preview.data.html} className="h-[36rem] w-full rounded-lg border border-line bg-white" />
        : <Loading error={preview.error} retry={preview.refetch} />}
    </section>
  );
}

function Test({ id }: { id: string }) {
  const { api } = useBusiness();
  const test = useMutation({ mutationFn: () => api.post(`/newsletters/${id}/test`, {}) });
  return (
    <>
      <button type="button" className={quiet} disabled={test.isPending} onClick={() => test.mutate()}>Send me a test</button>
      <p role="status" className="text-sm text-good">{test.isSuccess && "On its way to the address you sign in with"}</p>
      <FormError error={test.error} />
    </>
  );
}

function UseAgain({ newsletter }: { newsletter: Newsletter }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const navigate = useNavigate();
  const copy = useMutation({
    mutationFn: () => api.post<Newsletter>("/newsletters", wordsOf(newsletter)),
    onSuccess: (n) => { void refresh(); void navigate(`/newsletters/${n.id}`); },
  });
  return (
    <>
      <button type="button" className={quiet} disabled={copy.isPending} onClick={() => copy.mutate()}>Copy to a new draft</button>
      {newsletter.picture_text && <span className="text-sm text-muted">Without the picture</span>}
      <FormError error={copy.error} />
    </>
  );
}

function Send({ newsletter: n, found, unsaved }: { newsletter: Newsletter; found: Found; unsaved: boolean }) {
  const { api, business } = useBusiness();
  const refresh = useRefresh();
  const [sure, setSure] = useState(false);
  const send = useMutation({
    mutationFn: (people: number) => api.post<Newsletter>(`/newsletters/${n.id}/send`, { people }),
    onSettled: () => { setSure(false); void refresh(); }, // the number of people may be what was wrong
  });
  const { audience, included, has_address, monthly, used } = found;
  const people = `${audience.toLocaleString("en-US")} ${audience === 1 ? "person" : "people"}`;
  const left = monthly === null ? null : Math.max(monthly - used, 0);
  const possible = included && !found.paused && has_address && audience > 0 && (left === null || audience <= left);
  return (
    <section aria-labelledby="send">
      <h2 id="send" className="mb-2 font-medium">Send it</h2>
      <div className="space-y-3 rounded-lg border border-line bg-surface p-5">
        <Notices found={found} />
        {audience === 0
          ? <p>Nobody has agreed to newsletters yet. <Link to="/newsletters" className="text-accent underline">Choose who gets them</Link></p>
          : <p>It goes to the {people} on your list{audience > 1 && ", each in their own email"}.</p>}
        {included && left !== null && audience > left && <p className="text-warn">Your plan has {left.toLocaleString("en-US")} {left === 1 ? "email" : "emails"} left this period, so this can’t go to everyone yet.</p>}
        {business.role !== "owner" ? <p className="text-muted">Only the owner can send it.</p> : !possible ? null : unsaved ? <p className="text-warn">Save your changes first.</p> : sure ? (
          <div className="flex flex-wrap items-center gap-3">
            <p className="w-full font-medium">Send “{n.subject}” to {people} now? You can’t take it back.</p>
            <button type="button" className={button} disabled={send.isPending} onClick={() => send.mutate(audience)}>{send.isPending ? "One moment…" : `Yes, send to ${people}`}</button>
            <button type="button" className={quiet} onClick={() => setSure(false)}>Not yet</button>
          </div>
        ) : <button type="button" className={button} onClick={() => { send.reset(); setSure(true); }}>Send to {people}</button>}
        <FormError error={send.error} />
      </div>
    </section>
  );
}

function Delete({ id }: { id: string }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const navigate = useNavigate();
  const remove = useMutation({ mutationFn: () => api.delete(`/newsletters/${id}`), onSuccess: () => { void navigate("/newsletters"); void refresh(); } });
  return (
    <div>
      <button type="button" className="min-h-11 font-medium text-bad underline disabled:opacity-60" disabled={remove.isPending}
        onClick={() => { if (window.confirm("Delete this draft? It can’t be brought back.")) remove.mutate(); }}>Delete draft</button>
      <FormError error={remove.error} />
    </div>
  );
}
