import { X } from "lucide-react";
import { useState, type FormEvent } from "react";
import { FormError, SaveBar, textButton } from "../../components/Form";
import { Loading, ReadOnlyNote } from "../../components/Status";
import { useBusiness, useProfile } from "../../hooks/useBusiness";
import type { Profile } from "../../services/api";

const days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const input = "min-h-11 rounded-md border border-line bg-canvas px-3 disabled:opacity-70";

export function Hours() {
  const { canEdit } = useBusiness();
  const { profile, save } = useProfile();
  if (!profile.data) return <Loading error={profile.error} retry={profile.refetch} />;
  return (
    <>
      {!canEdit && <ReadOnlyNote />}
      <HoursForm key={profile.data.version} profile={profile.data} canEdit={canEdit} save={save} />
    </>
  );
}

// Rows need an identity that survives edits and removals.
let nextId = 0;
const withId = <T,>(row: T) => ({ ...row, id: nextId++ });

function nextDayNote(opens: string, closes: string) {
  if (!opens || !closes || closes > opens) return null;
  return opens === "00:00" && closes === "00:00" ? "Open all day" : "Closes the next day";
}

function HoursForm({ profile, canEdit, save }: { profile: Profile; canEdit: boolean; save: ReturnType<typeof useProfile>["save"] }) {
  const [periods, setPeriods] = useState(() => profile.hours.map((h) =>
    withId({ weekday: h.weekday, opens_at: h.opens_at.slice(0, 5), closes_at: h.closes_at.slice(0, 5) })));
  const [closures, setClosures] = useState(() => profile.closures.map((c) => withId({ ...c, reason: c.reason ?? "" })));

  const changePeriod = (id: number, change: object) =>
    setPeriods(periods.map((p) => (p.id === id ? { ...p, ...change } : p)));
  const changeClosure = (id: number, change: object) =>
    setClosures(closures.map((c) => (c.id === id ? { ...c, ...change } : c)));
  const open = (...weekdays: number[]) =>
    setPeriods([...periods, ...weekdays.map((weekday) => withId({ weekday, opens_at: "09:00", closes_at: "17:00" }))]);

  function submit(event: FormEvent) {
    event.preventDefault();
    save.mutate({
      version: profile.version,
      hours: periods.map(({ weekday, opens_at, closes_at }) => ({ weekday, opens_at, closes_at })),
      closures: closures.map(({ starts_on, ends_on, reason }) => ({ starts_on, ends_on, reason })),
    });
  }

  // "Saved" must not stay on screen once something else has changed.
  const clearSaved = () => { if (save.isSuccess) save.reset(); };
  return (
    <form onSubmit={submit} onChange={clearSaved} onClick={clearSaved}>
      <fieldset disabled={!canEdit}>
        <h2 className="mb-1 font-medium">Opening hours</h2>
        <p className="mb-3 text-sm text-muted">Times are in {profile.timezone.replaceAll("_", " ")}.</p>
        {periods.length === 0 && canEdit && (
          <button type="button" onClick={() => open(0, 1, 2, 3, 4)} className={textButton}>Start with Monday to Friday, 9 to 5</button>
        )}
        <ul className="rounded-lg border border-line bg-surface px-5 py-1">
          {days.map((day, weekday) => {
            const today = periods.filter((p) => p.weekday === weekday);
            return (
              <li key={day} className="grid gap-x-4 border-b border-line py-2 last:border-0 sm:grid-cols-[7rem_1fr_auto]">
                <span className="flex min-h-11 items-center font-medium">{day}</span>
                <div className="grid gap-2">
                  {today.length === 0 && <span className="flex min-h-11 items-center text-muted">Closed</span>}
                  {today.map((p) => (
                    <div key={p.id} className="flex flex-wrap items-center gap-2">
                      <input type="time" required value={p.opens_at} aria-label={`${day} opens`} className={input}
                        onChange={(e) => changePeriod(p.id, { opens_at: e.target.value })} />
                      <span className="text-muted">to</span>
                      <input type="time" required value={p.closes_at} aria-label={`${day} closes`} className={input}
                        onChange={(e) => changePeriod(p.id, { closes_at: e.target.value })} />
                      {canEdit && (
                        <button type="button" aria-label={`Remove ${day} hours`} className="grid size-11 place-items-center text-muted hover:text-bad"
                          onClick={() => setPeriods(periods.filter((other) => other.id !== p.id))}><X size={18} /></button>
                      )}
                      {nextDayNote(p.opens_at, p.closes_at) && <span className="text-sm text-muted">{nextDayNote(p.opens_at, p.closes_at)}</span>}
                    </div>
                  ))}
                </div>
                {canEdit && (
                  <button type="button" onClick={() => open(weekday)} aria-label={`Add ${day} hours`} className={`${textButton} justify-self-start`}>
                    Add hours
                  </button>
                )}
              </li>
            );
          })}
        </ul>

        <h2 className="mt-8 mb-1 font-medium">Holidays and closures</h2>
        <p className="mb-3 text-sm text-muted">Days you’re closed even though your usual hours say open.</p>
        <ul className="grid gap-3">
          {closures.map((c, index) => (
            <li key={c.id} className="flex flex-wrap items-end gap-3 rounded-lg border border-line bg-surface p-4">
              <label className="text-sm font-medium">First day
                <input type="date" required value={c.starts_on} className={`${input} mt-1 block`}
                  onChange={(e) => changeClosure(c.id, { starts_on: e.target.value, ...(c.ends_on < e.target.value && { ends_on: e.target.value }) })} />
              </label>
              <label className="text-sm font-medium">Last day
                <input type="date" required min={c.starts_on} value={c.ends_on} className={`${input} mt-1 block`}
                  onChange={(e) => changeClosure(c.id, { ends_on: e.target.value })} />
              </label>
              <label className="min-w-0 grow text-sm font-medium">Reason
                <input value={c.reason} maxLength={200} className={`${input} mt-1 block w-full`}
                  onChange={(e) => changeClosure(c.id, { reason: e.target.value })} />
              </label>
              {canEdit && (
                <button type="button" aria-label={`Remove closure ${index + 1}`} className="grid size-11 place-items-center text-muted hover:text-bad"
                  onClick={() => setClosures(closures.filter((other) => other.id !== c.id))}><X size={18} /></button>
              )}
            </li>
          ))}
        </ul>
        {closures.length === 0 && !canEdit && <p className="text-muted">None.</p>}
        {canEdit && (
          <button type="button" className={textButton}
            onClick={() => setClosures([...closures, withId({ starts_on: "", ends_on: "", reason: "" })])}>Add a closure</button>
        )}
      </fieldset>
      <FormError error={save.error} />
      {canEdit && <SaveBar pending={save.isPending} saved={save.isSuccess} />}
    </form>
  );
}
