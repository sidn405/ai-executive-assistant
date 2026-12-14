import { useState, type FormEvent, type ReactNode } from "react";
import { useBusiness } from "../hooks/useBusiness";
import { useItems } from "../hooks/useItems";
import { FormError, SaveBar, textButton } from "./Form";
import { Loading, ReadOnlyNote } from "./Status";

interface Item { id: string; active: boolean }

interface Props<T extends Item> {
  path: "/services" | "/faqs";
  intro: string;
  noun: string;
  name: (item: T) => string;
  /** The line under the name, and why an item that is off might need attention. */
  summary: (item: T) => ReactNode;
  fields: (item: T | null) => ReactNode;
  /** Values to save, or an explanation of what to correct. */
  read: (form: FormData) => Omit<Partial<T>, "id"> | string;
}

/** Edits one item at a time in place. `null` is the item being added. */
export function ItemList<T extends Item>({ path, intro, noun, name, summary, fields, read }: Props<T>) {
  const { canEdit } = useBusiness();
  const { list, save, remove } = useItems<T>(path);
  const [editing, setEditing] = useState<string | null | undefined>(undefined);
  const [problem, setProblem] = useState<Error | null>(null);
  if (!list.data) return <Loading error={list.error} retry={list.refetch} />;

  function edit(id: string | null | undefined) {
    setEditing(id);
    setProblem(null);
    save.reset();
    remove.reset();
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = read(new FormData(event.currentTarget));
    if (typeof values === "string") return setProblem(new Error(values));
    setProblem(null);
    save.mutate({ id: editing ?? null, values }, { onSuccess: () => edit(undefined) });
  }

  function confirmRemove(item: T) {
    if (window.confirm(`Delete “${name(item)}”? This can’t be undone.`)) {
      remove.mutate(item.id, { onSuccess: () => edit(undefined) });
    }
  }

  const form = (item: T | null) => (
    <form onSubmit={submit} aria-label={item ? `Edit ${name(item)}` : `Add ${noun}`} className="py-4">
      {fields(item)}
      <FormError error={problem ?? save.error ?? remove.error} />
      <div className="flex flex-wrap items-end gap-x-6">
        <SaveBar pending={save.isPending} saved={false}>{item ? "Save changes" : `Add ${noun}`}</SaveBar>
        <button type="button" onClick={() => edit(undefined)} className={textButton}>Cancel</button>
        {item && (
          <button type="button" disabled={remove.isPending} onClick={() => confirmRemove(item)}
            className="min-h-11 font-medium text-bad underline disabled:opacity-60">Delete</button>
        )}
      </div>
    </form>
  );

  return (
    <>
      <p className="mb-6 text-muted">{intro}</p>
      {!canEdit && <ReadOnlyNote />}
      {(list.data.length > 0 || editing === null) && (
        <ul className="rounded-lg border border-line bg-surface px-5 py-1">
          {list.data.map((item) => (
            <li key={item.id} className="border-b border-line last:border-0">
              {editing === item.id ? form(item) : (
                <div className="flex items-center justify-between gap-4 py-3">
                  <div className="min-w-0">
                    <p className="font-medium break-words">{name(item)}</p>
                    <p className="text-sm break-words text-muted">
                      {!item.active && <span className="font-medium text-warn">Off · </span>}{summary(item)}
                    </p>
                  </div>
                  {canEdit && (
                    <button type="button" onClick={() => edit(item.id)} aria-label={`Edit ${name(item)}`} className={`${textButton} shrink-0`}>Edit</button>
                  )}
                </div>
              )}
            </li>
          ))}
          {editing === null && <li>{form(null)}</li>}
        </ul>
      )}
      {list.data.length === 0 && editing !== null && <p className="text-muted">Nothing here yet.</p>}
      {canEdit && editing !== null && (
        <button type="button" onClick={() => edit(null)} className={`${textButton} mt-3`}>Add {noun}</button>
      )}
    </>
  );
}
