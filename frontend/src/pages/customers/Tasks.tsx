import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Field, FormError, TextArea, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { CustomerItem, Task } from "../../services/api";
import { OwnersOnly } from "../calls/OwnersOnly";
import { when } from "../calls/parts";
import { button, name, quiet, useCustomers } from "./Customers";

/** `datetime-local` works in the computer's own time zone, with no zone in its value. */
const toInput = (iso: string | null) => {
  if (!iso) return "";
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
};
const fromInput = (value: FormDataEntryValue | null) => (value ? new Date(String(value)).toISOString() : null);

function useRefresh() {
  const { key } = useBusiness();
  const queryClient = useQueryClient();
  return () => Promise.all(["tasks", "dashboard"].map((k) => queryClient.invalidateQueries({ queryKey: [...key, k] })));
}

export function Tasks() {
  return <OwnersOnly title="Tasks and Reminders"><TaskBoard /></OwnersOnly>;
}

function TaskBoard() {
  const { api, key } = useBusiness();
  const [status, setStatus] = useState<"open" | "done">("open");
  const [adding, setAdding] = useState(false);
  const tasks = useQuery({ queryKey: [...key, "tasks", status], queryFn: () => api.get<Task[]>(`/tasks?status=${status}`) });
  return (
    <div className="space-y-6">
      <p className="text-muted">A caller who asks to be called back becomes a task by themselves. A reminder is one email, at the time you choose, to whoever made the task.</p>
      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label="Show" className="flex gap-2">
          {(["open", "done"] as const).map((s) => (
            <button key={s} type="button" aria-pressed={status === s} onClick={() => setStatus(s)}
              className={`min-h-11 rounded-md border px-4 text-sm font-medium ${status === s ? "border-accent text-accent" : "border-line"}`}>
              {s === "open" ? "To do" : "Done"}
            </button>
          ))}
        </div>
        <span className="flex-1" />
        {!adding && <button type="button" className={button} onClick={() => setAdding(true)}>Add a task</button>}
      </div>
      {adding && <NewTask close={() => setAdding(false)} />}
      {!tasks.data ? <Loading error={tasks.error} retry={tasks.refetch} /> : (
        <TaskList tasks={tasks.data} empty={status === "open" ? "Nothing to do." : "Nothing done yet."} showCustomer />
      )}
    </div>
  );
}

export function TaskList({ tasks, empty, showCustomer = false }: { tasks: Task[]; empty: string; showCustomer?: boolean }) {
  if (tasks.length === 0) return <p className="rounded-lg border border-line bg-surface p-5 text-muted">{empty}</p>;
  return (
    <ul className="rounded-lg border border-line bg-surface px-5 py-1">
      {tasks.map((t) => <TaskRow key={t.id} task={t} showCustomer={showCustomer} />)}
    </ul>
  );
}

function TaskRow({ task, showCustomer }: { task: Task; showCustomer: boolean }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [editing, setEditing] = useState(false);
  const save = useMutation({
    mutationFn: (body: object) => api.patch<Task>(`/tasks/${task.id}`, body),
    onSuccess: () => { setEditing(false); void refresh(); },
  });
  const remove = useMutation({ mutationFn: () => api.delete(`/tasks/${task.id}`), onSuccess: () => { void refresh(); } });
  const overdue = !task.done_at && task.due_at !== null && new Date(task.due_at) < new Date();
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const body: Record<string, string | null> = { title: String(form.get("title")), notes: String(form.get("notes")) };
    // Times only when changed: resending a reminder time that has passed would be refused.
    for (const field of ["due_at", "remind_at"] as const) {
      if (String(form.get(field) ?? "") !== toInput(task[field])) body[field] = fromInput(form.get(field));
    }
    save.mutate(body);
  };
  return (
    <li className="border-b border-line py-3 last:border-0">
      <div className="flex items-start gap-3">
        <input type="checkbox" checked={task.done_at !== null} disabled={save.isPending} aria-label={`Done: ${task.title}`}
          onChange={(e) => save.mutate({ done: e.target.checked })} className="mt-1 size-5 shrink-0 accent-accent" />
        <span className="min-w-0 flex-1">
          <span className={`block break-words font-medium ${task.done_at ? "text-muted line-through" : ""}`}>{task.title}</span>
          {task.notes && <span className="block whitespace-pre-wrap break-words text-sm">{task.notes}</span>}
          <span className="flex flex-wrap gap-x-3 text-sm text-muted">
            {task.due_at && <span className={overdue ? "font-medium text-bad" : ""}>{overdue ? "Overdue: " : "Due "}<time dateTime={task.due_at}>{when.format(new Date(task.due_at))}</time></span>}
            {task.remind_at && <span>{task.reminded_at ? "Reminder sent" : <>Reminder <time dateTime={task.remind_at}>{when.format(new Date(task.remind_at))}</time></>}</span>}
            {showCustomer && task.customer_id && <Link to={`/customers/${task.customer_id}`} className="text-accent underline">{task.customer_name ?? "Customer"}</Link>}
            {task.call_id && <Link to={`/calls/${task.call_id}`} className="text-accent underline">From a call</Link>}
          </span>
        </span>
        {!editing && <button type="button" className={textButton} onClick={() => setEditing(true)}>Edit</button>}
      </div>
      {editing && (
        <form onSubmit={submit} className="mt-3">
          <TaskFields task={task} />
          <FormError error={save.error ?? remove.error} />
          <div className="flex flex-wrap gap-3">
            <button type="submit" className={quiet} disabled={save.isPending}>Save</button>
            <button type="button" className={textButton} onClick={() => setEditing(false)}>Cancel</button>
            <span className="flex-1" />
            <button type="button" className={textButton} disabled={remove.isPending}
              onClick={() => { if (window.confirm("Delete this task? Its reminder won’t be sent.")) remove.mutate(); }}>Delete</button>
          </div>
        </form>
      )}
      {!editing && <FormError error={save.error} />}
    </li>
  );
}

function TaskFields({ task }: { task?: Task }) {
  return (
    <>
      <Field label="Task" name="title" maxLength={200} defaultValue={task?.title} autoComplete="off" />
      <TextArea label="Notes (optional)" name="notes" rows={2} defaultValue={task?.notes ?? ""} />
      <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
        <Field label="Due (optional)" name="due_at" type="datetime-local" required={false} defaultValue={toInput(task?.due_at ?? null)} />
        <Field label="Email me a reminder at (optional)" name="remind_at" type="datetime-local" required={false}
          defaultValue={toInput(task?.remind_at ?? null)} hint="In this computer’s time zone" />
      </div>
    </>
  );
}

/** A new task, for a customer found by search, the one given, or nobody. */
export function NewTask({ close, customer }: { close: () => void; customer?: CustomerItem }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [q, setQ] = useState("");
  const [chosen, setChosen] = useState<CustomerItem | null>(customer ?? null);
  const found = useCustomers(q);
  const create = useMutation({
    mutationFn: (body: object) => api.post<Task>("/tasks", body),
    onSuccess: () => { void refresh(); close(); },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    create.mutate({
      title: String(form.get("title")), notes: String(form.get("notes")), customer_id: chosen?.id ?? null,
      due_at: fromInput(form.get("due_at")), remind_at: fromInput(form.get("remind_at")),
    });
  };
  return (
    <form onSubmit={submit} className="rounded-lg border border-line bg-surface p-5">
      <h2 className="mb-4 font-medium">Add a task</h2>
      <TaskFields />
      {!customer && (chosen ? (
        <p className="mb-4">For <span className="font-medium">{name(chosen)}</span> <button type="button" className={textButton} onClick={() => setChosen(null)}>Remove</button></p>
      ) : (
        <div className="mb-4">
          <label htmlFor="task-customer" className="mb-1 block text-sm font-medium">Customer (optional)</label>
          <input id="task-customer" type="search" value={q} onChange={(e) => setQ(e.target.value)} maxLength={200}
            placeholder="Name, phone number or email" className="min-h-11 w-full rounded-md border border-line bg-canvas px-3 text-base" />
          {q.trim() && found.data && (
            <ul className="mt-2">
              {found.data.slice(0, 8).map((c) => (
                <li key={c.id}><button type="button" className={textButton} onClick={() => setChosen(c)}>{name(c)}</button></li>
              ))}
            </ul>
          )}
        </div>
      ))}
      <FormError error={create.error} />
      <div className="flex gap-3">
        <button type="submit" disabled={create.isPending} className={button}>{create.isPending ? "One moment…" : "Add task"}</button>
        <button type="button" onClick={close} className={quiet}>Cancel</button>
      </div>
    </form>
  );
}
