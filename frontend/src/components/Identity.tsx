import { useQuery } from "@tanstack/react-query";
import { api, type TwoStep } from "../services/api";
import { Field } from "./Form";

export type Given = { password: string; code?: string };
export const twoStepKey = ["two-step"];
export const useTwoStep = () => useQuery({ queryKey: twoStepKey, queryFn: () => api.get<TwoStep>("/auth/two-step") });

export const text = (form: FormData, name: string) => {
  const value = form.get(name);
  return typeof value === "string" ? value : "";
};

export function given(form: FormData): Given {
  const code = text(form, "code");
  return { password: text(form, "current_password"), ...(code && { code }) };
}

/** The password again, and a code if two-step sign-in is on: a browser may have been left open. */
export function Identity({ on }: { on: boolean }) {
  return (
    <>
      <Field label="Current password" name="current_password" type="password" autoComplete="current-password" maxLength={128} />
      {on && <Field label="Code from your authenticator app, or a recovery code" name="code" autoComplete="one-time-code" autoCapitalize="off" maxLength={40} />}
    </>
  );
}
