import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Field, FormError, NewPasswordField, SaveBar, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { api, type RecoveryCodes, type TwoStep, type TwoStepSetup } from "../../services/api";
import { quiet } from "../customers/Customers";

type Given = { password: string; code?: string };
const twoStepKey = ["two-step"];
const useTwoStep = () => useQuery({ queryKey: twoStepKey, queryFn: () => api.get<TwoStep>("/auth/two-step") });

const text = (form: FormData, name: string) => {
  const value = form.get(name);
  return typeof value === "string" ? value : "";
};

function given(form: FormData): Given {
  const code = text(form, "code");
  return { password: text(form, "current_password"), ...(code && { code }) };
}

/** The password again, and a code if two-step sign-in is on: a browser may have been left open. */
function Identity({ on }: { on: boolean }) {
  return (
    <>
      <Field label="Current password" name="current_password" type="password" autoComplete="current-password" maxLength={128} />
      {on && <Field label="Code from your authenticator app, or a recovery code" name="code" autoComplete="one-time-code" autoCapitalize="off" maxLength={40} />}
    </>
  );
}

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="mt-8">
      <h2 id={id} className="mb-3 font-medium">{title}</h2>
      <div className="rounded-lg border border-line bg-surface p-5">{children}</div>
    </section>
  );
}

export function Security({ email }: { email: string }) {
  const twoStep = useTwoStep();
  if (!twoStep.data) return <div className="mt-8"><Loading error={twoStep.error} retry={twoStep.refetch} /></div>;
  return (
    <>
      <Section id="email" title="Email address"><ChangeEmail email={email} on={twoStep.data.on} /></Section>
      <Section id="password" title="Password"><ChangePassword on={twoStep.data.on} /></Section>
      <Section id="two-step" title="Two-step sign-in"><TwoStepSignIn state={twoStep.data} /></Section>
    </>
  );
}

function ChangeEmail({ email, on }: { email: string; on: boolean }) {
  const [open, setOpen] = useState(false);
  const change = useMutation({
    mutationFn: (body: Given & { email: string }) => api.post("/auth/change-email", body),
    onSuccess: () => setOpen(false),
  });
  return (
    <>
      <p className="break-all">{email}</p>
      <div role="status">{change.isSuccess && <p className="mt-2 text-sm text-good">We sent a link to {change.variables.email}. Open it within 24 hours to finish. Until then, nothing changes.</p>}</div>
      {!open ? <button type="button" className={textButton} onClick={() => { change.reset(); setOpen(true); }}>Change email address</button> : (
        <form className="mt-4 max-w-sm" onSubmit={(event) => {
          event.preventDefault();
          const form = new FormData(event.currentTarget);
          change.mutate({ ...given(form), email: text(form, "email") });
        }}>
          <Field label="New email address" name="email" type="email" autoComplete="email" />
          <Identity on={on} />
          <FormError error={change.error} />
          <Buttons pending={change.isPending} close={() => setOpen(false)}>Send the link</Buttons>
        </form>
      )}
    </>
  );
}

function ChangePassword({ on }: { on: boolean }) {
  const [open, setOpen] = useState(false);
  const client = useQueryClient();
  const change = useMutation({
    mutationFn: (body: Given & { new_password: string }) => api.post("/auth/change-password", body),
    onSuccess: () => { setOpen(false); return client.invalidateQueries({ queryKey: ["sessions"] }); },
  });
  return (
    <>
      <div role="status">{change.isSuccess && <p className="text-sm text-good">Password changed. Your other devices were signed out.</p>}</div>
      {!open ? <button type="button" className={textButton} onClick={() => { change.reset(); setOpen(true); }}>Change password</button> : (
        <form className="max-w-sm" onSubmit={(event) => {
          event.preventDefault();
          const form = new FormData(event.currentTarget);
          change.mutate({ ...given(form), new_password: text(form, "password") });
        }}>
          <Identity on={on} />
          <NewPasswordField label="New password" />
          <FormError error={change.error} />
          <Buttons pending={change.isPending} close={() => setOpen(false)}>Save new password</Buttons>
        </form>
      )}
    </>
  );
}

function Buttons({ pending, close, children }: { pending: boolean; close: () => void; children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end gap-4">
      <SaveBar pending={pending} saved={false}>{children}</SaveBar>
      <button type="button" className={textButton} onClick={close}>Go back</button>
    </div>
  );
}

type Asking = "start" | "codes" | "off";
const ask: Record<Asking, { path: string; button: string }> = {
  start: { path: "/auth/two-step/start", button: "Continue" },
  codes: { path: "/auth/two-step/recovery-codes", button: "Make new codes" },
  off: { path: "/auth/two-step/off", button: "Turn off" },
};

function TwoStepSignIn({ state }: { state: TwoStep }) {
  const client = useQueryClient();
  const [asking, setAsking] = useState<Asking>();
  const [setup, setSetup] = useState<TwoStepSetup>();
  const [codes, setCodes] = useState<string[]>();
  const refresh = () => client.invalidateQueries({ queryKey: twoStepKey });

  const identify = useMutation({
    mutationFn: async ({ what, body }: { what: Asking; body: Given }) => {
      if (what === "start") setSetup(await api.post<TwoStepSetup>(ask.start.path, body));
      else if (what === "codes") setCodes((await api.post<RecoveryCodes>(ask.codes.path, body)).codes);
      else await api.post(ask.off.path, body);
    },
    onSuccess: () => { setAsking(undefined); return refresh(); },
  });
  const confirm = useMutation({
    mutationFn: (code: string) => api.post<RecoveryCodes>("/auth/two-step/confirm", { code }),
    onSuccess: ({ codes: made }) => { setCodes(made); setSetup(undefined); return refresh(); },
  });
  const open = (what: Asking) => { identify.reset(); setAsking(what); };

  if (codes) return <Codes codes={codes} done={() => setCodes(undefined)} />;
  if (setup) {
    return (
      <form className="max-w-sm" onSubmit={(event) => { event.preventDefault(); confirm.mutate(text(new FormData(event.currentTarget), "app_code")); }}>
        <p className="mb-4">Scan this with an authenticator app on your phone, such as Google Authenticator, Microsoft Authenticator or Apple’s Passwords.</p>
        {/* Black on white in both themes, as phone cameras expect. */}
        <svg viewBox={`-4 -4 ${setup.picture_size + 8} ${setup.picture_size + 8}`} role="img" aria-label="QR code for your authenticator app"
          shapeRendering="crispEdges" className="mb-4 w-52 rounded-md">
          <rect x={-4} y={-4} width="100%" height="100%" fill="#fff" /><path d={setup.picture} fill="#000" />
        </svg>
        <p className="mb-4 text-sm text-muted">
          Can’t scan it? <a href={setup.link} className="text-accent underline">Open the app on this device</a>, or type this key into it:{" "}
          <span className="font-mono break-all text-ink">{setup.key.match(/.{1,4}/g)?.join(" ")}</span>
        </p>
        <Field label="6-digit code from the app" name="app_code" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{3} ?[0-9]{3}" title="6 digits" maxLength={7} />
        <FormError error={confirm.error} />
        <Buttons pending={confirm.isPending} close={() => { confirm.reset(); setSetup(undefined); }}>Turn on</Buttons>
      </form>
    );
  }
  return (
    <>
      <p>{state.on ? <><span className="font-medium text-good">On.</span> Signing in needs a code from your authenticator app.</> : "Off. Turn it on to need a code from your phone as well as your password, so a stolen password isn’t enough."}</p>
      {state.on && <p className={`mt-1 text-sm ${state.recovery_codes_left < 3 ? "text-warn" : "text-muted"}`}>{state.recovery_codes_left} recovery {state.recovery_codes_left === 1 ? "code" : "codes"} left.</p>}
      {!state.on && !state.available && <p className="mt-2 text-sm text-muted">It isn’t set up on this site yet.</p>}
      {asking ? (
        <form key={asking} className="mt-4 max-w-sm" onSubmit={(event) => { event.preventDefault(); identify.mutate({ what: asking, body: given(new FormData(event.currentTarget)) }); }}>
          {asking === "codes" && <p className="mb-4 text-sm text-muted">Your present recovery codes will stop working.</p>}
          <Identity on={state.on} />
          <FormError error={identify.error} />
          <Buttons pending={identify.isPending} close={() => setAsking(undefined)}>{ask[asking].button}</Buttons>
        </form>
      ) : state.on ? (
        <div className="mt-3 flex flex-wrap gap-x-6">
          <button type="button" className={textButton} onClick={() => open("codes")}>New recovery codes</button>
          <button type="button" className={textButton} onClick={() => open("off")}>Turn off two-step sign-in</button>
        </div>
      ) : state.available && <button type="button" className={textButton} onClick={() => open("start")}>Turn on two-step sign-in</button>}
    </>
  );
}

function Codes({ codes, done }: { codes: string[]; done: () => void }) {
  const copy = useMutation({ mutationFn: () => navigator.clipboard.writeText(codes.join("\n")) });
  return (
    <div>
      <h3 className="font-medium">Save your recovery codes</h3>
      <p className="mt-1 mb-4 text-sm text-muted">Each one signs you in once if you lose your phone. Keep them somewhere safe, away from your phone. We can’t show them again.</p>
      <ul aria-label="Recovery codes" className="mb-4 grid max-w-sm grid-cols-1 gap-x-6 gap-y-1 font-mono sm:grid-cols-2">{codes.map((code) => <li key={code}>{code}</li>)}</ul>
      <div className="flex flex-wrap items-center gap-4">
        <button type="button" className={quiet} onClick={() => copy.mutate()}>{copy.isSuccess ? "Copied" : "Copy"}</button>
        <button type="button" className={textButton} onClick={done}>I’ve saved them</button>
      </div>
      {copy.error && <p role="alert" className="mt-2 text-sm text-bad">Your browser didn’t allow copying. Select the codes instead.</p>}
    </div>
  );
}
