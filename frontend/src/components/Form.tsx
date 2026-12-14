import { useId, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes, type TextareaHTMLAttributes } from "react";

interface FieldProps extends InputHTMLAttributes<HTMLInputElement> { label: string; name: string; hint?: string }

export function Field({ label, hint, ...input }: FieldProps) {
  const id = useId();
  return (
    <div className="mb-4">
      <label htmlFor={id} className="mb-1 block text-sm font-medium">{label}</label>
      <input id={id} required aria-describedby={hint ? `${id}-hint` : undefined} {...input}
        className="min-h-11 w-full rounded-md border border-line bg-canvas px-3 text-base" />
      {hint && <p id={`${id}-hint`} className="mt-1 text-sm text-muted">{hint}</p>}
    </div>
  );
}

const control = "w-full rounded-md border border-line bg-canvas px-3 text-base disabled:opacity-70";

interface TextAreaProps extends TextareaHTMLAttributes<HTMLTextAreaElement> { label: string; name: string; hint?: string }

export function TextArea({ label, hint, ...input }: TextAreaProps) {
  const id = useId();
  return (
    <div className="mb-4">
      <label htmlFor={id} className="mb-1 block text-sm font-medium">{label}</label>
      <textarea id={id} rows={3} maxLength={2000} aria-describedby={hint ? `${id}-hint` : undefined} {...input}
        // Grows with its text. Browsers without support keep the three-line box, which can be dragged.
        className={`${control} field-sizing-content min-h-24 py-2`} />
      {hint && <p id={`${id}-hint`} className="mt-1 text-sm text-muted">{hint}</p>}
    </div>
  );
}

interface SelectProps extends SelectHTMLAttributes<HTMLSelectElement> { label: string; options: { value: string; label: string }[] }

export function Select({ label, options, ...input }: SelectProps) {
  const id = useId();
  return (
    <div className="mb-4">
      <label htmlFor={id} className="mb-1 block text-sm font-medium">{label}</label>
      <select id={id} {...input} className={`${control} min-h-11`}>
        {options.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
      </select>
    </div>
  );
}

export function Checkbox({ label, ...input }: InputHTMLAttributes<HTMLInputElement> & { label: string }) {
  return (
    <label className="flex min-h-11 items-center gap-3">
      <input type="checkbox" {...input} className="size-5 accent-accent" /> {label}
    </label>
  );
}

export function NewPasswordField({ label = "Password" }: { label?: string }) {
  return (
    <Field label={label} name="password" type="password" autoComplete="new-password" minLength={12} maxLength={128}
      hint="At least 12 characters. A few unrelated words work well." />
  );
}

export function SubmitButton({ pending, children }: { pending: boolean; children: ReactNode }) {
  return (
    <button type="submit" disabled={pending}
      className="min-h-11 w-full rounded-md bg-accent px-4 font-medium text-surface disabled:opacity-60">
      {pending ? "One moment…" : children}
    </button>
  );
}

/** Always present, so that screen readers announce a message when it appears. */
export function FormError({ error }: { error: Error | null }) {
  return <div role="alert">{error && <p className="mb-4 text-sm text-bad">{error.message}</p>}</div>;
}

export const textButton = "min-h-11 font-medium text-accent underline disabled:opacity-60";

/** Save button for a settings form, with the outcome beside it. */
export function SaveBar({ pending, saved, children = "Save changes" }: { pending: boolean; saved: boolean; children?: ReactNode }) {
  return (
    <div className="mt-6 flex items-center gap-4">
      <button type="submit" disabled={pending}
        className="min-h-11 rounded-md bg-accent px-5 font-medium text-surface disabled:opacity-60">
        {pending ? "Saving…" : children}
      </button>
      <p role="status" className="text-sm text-good">{saved && !pending && "Saved"}</p>
    </div>
  );
}
