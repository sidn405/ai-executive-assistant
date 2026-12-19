import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent } from "react";
import { Field, FormError, SaveBar, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { NewOwnerLine, OwnerLine as Line } from "../../services/api";

/** The phone and PIN with which the signed-in owner can call their own assistant. */
export function OwnerLine() {
  const { api, key } = useBusiness();
  const queryClient = useQueryClient();
  const queryKey = [...key, "owner-line"];
  const line = useQuery({ queryKey, queryFn: () => api.get<Line>("/owner-line") });
  const save = useMutation({
    mutationFn: (wanted: NewOwnerLine) => api.put<Line>("/owner-line", wanted),
    onSuccess: (saved) => { queryClient.setQueryData(queryKey, saved); },
  });
  const remove = useMutation({
    mutationFn: () => api.delete("/owner-line"),
    onSuccess: () => { save.reset(); return queryClient.invalidateQueries({ queryKey }); },
  });
  if (!line.data) return <Loading error={line.error} retry={line.refetch} />;
  const { phone, locked } = line.data;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const given = new FormData(form);
    save.mutate(
      { phone: String(given.get("phone") ?? ""), pin: String(given.get("pin") ?? "") },
      { onSuccess: () => { (form.elements.namedItem("pin") as HTMLInputElement).value = ""; } },
    );
  }

  return (
    <section aria-labelledby="owner-line" className="mt-12 border-t border-line pt-8">
      <h2 id="owner-line" className="mb-2 text-lg font-medium">Call your assistant yourself</h2>
      <p className="mb-4 text-muted">
        Ring your assistant’s number from your own phone and enter a PIN. Then ask what’s on tomorrow, hear your
        messages, add a task, or move an appointment. Changes to appointments are read back, and happen only when you press 1.
      </p>
      <p className="mb-4 text-sm">
        {locked
          ? <span className="font-medium text-bad">Locked after five wrong PINs in a row. Set a new PIN to open it again.</span>
          : phone ? <>On for <span className="font-medium">{phone}</span>.</> : <span className="text-muted">Off. Set a phone and PIN to turn it on.</span>}
      </p>
      <form key={phone} onSubmit={submit} onChange={() => { if (save.isSuccess) save.reset(); }}>
        <Field label="The phone you’ll call from" name="phone" type="tel" maxLength={30} defaultValue={phone ?? ""} />
        <Field label={phone ? "New PIN" : "PIN"} name="pin" type="password" inputMode="numeric" autoComplete="off"
          pattern="[0-9]{6,8}" minLength={6} maxLength={8} title="6 to 8 digits"
          hint="6 to 8 digits. We can’t show it again, so choose one you’ll remember. Your phone number alone never opens this line." />
        <FormError error={save.error ?? remove.error} />
        <SaveBar pending={save.isPending} saved={save.isSuccess}>{phone ? "Change phone or PIN" : "Turn on"}</SaveBar>
      </form>
      {phone && (
        <button type="button" className={`mt-2 ${textButton}`} disabled={remove.isPending} onClick={() => remove.mutate()}>
          Turn off
        </button>
      )}
    </section>
  );
}
