import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, Navigate, useLocation } from "react-router";
import { Field, FormError, SubmitButton, textButton } from "../../components/Form";
import { accountKey, useAccount } from "../../hooks/useAccount";
import { api, ApiError } from "../../services/api";
import { CheckEmail } from "./CheckEmail";

export function Login() {
  const [email, setEmail] = useState("");
  // Kept only while a code is asked for, as the server checks both together.
  const [password, setPassword] = useState<string>();
  const queryClient = useQueryClient();
  const state = useLocation().state as { from?: string; notice?: string } | null;
  const { data: account } = useAccount();

  const login = useMutation({
    mutationFn: (given: { password: string; code?: string }) => api.post("/auth/login", { email, ...given }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: accountKey }),
    onError: (error, given) => {
      if (error instanceof ApiError && error.code === "code_needed") setPassword(given.password);
      if (error instanceof ApiError && error.code === "invalid_credentials") setPassword(undefined);
    },
  });
  const resend = useMutation({ mutationFn: () => api.post("/auth/resend-verification", { email }) });

  if (account) return <Navigate to={state?.from ?? "/"} replace />;
  if (resend.isSuccess) return <CheckEmail email={email}>We’ve asked for a new confirmation link.</CheckEmail>;

  const unverified = login.error instanceof ApiError && login.error.code === "email_not_verified";
  if (password !== undefined) {
    const asked = login.error instanceof ApiError && login.error.code === "code_needed";
    return (
      <>
        <h1 className="text-2xl font-semibold">Enter your code</h1>
        <p className="mt-2 mb-5 text-muted">Open your authenticator app for a 6-digit code. If you don’t have it, use one of your recovery codes.</p>
        <form onSubmit={(event) => {
          event.preventDefault();
          login.mutate({ password, code: String(new FormData(event.currentTarget).get("code")) });
        }}>
          <Field label="Code" name="code" autoComplete="one-time-code" autoCapitalize="off" autoFocus maxLength={40} />
          <FormError error={asked ? null : login.error} />
          <SubmitButton pending={login.isPending}>Sign in</SubmitButton>
        </form>
        <button type="button" className={`mt-5 text-sm ${textButton}`} onClick={() => { setPassword(undefined); login.reset(); }}>Go back</button>
      </>
    );
  }
  return (
    <>
      <h1 className="mb-5 text-2xl font-semibold">Sign in</h1>
      {state?.notice && <p role="status" className="mb-4 text-sm text-good">{state.notice}</p>}
      <form onSubmit={(event) => {
        event.preventDefault();
        login.mutate({ password: String(new FormData(event.currentTarget).get("password")) });
      }}>
        <Field label="Email" name="email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} />
        <Field label="Password" name="password" type="password" autoComplete="current-password" />
        <FormError error={resend.error ?? login.error} />
        {unverified && (
          <button type="button" onClick={() => resend.mutate()} disabled={resend.isPending}
            className="mb-4 min-h-11 text-sm font-medium text-accent underline">
            Send a new confirmation link
          </button>
        )}
        <SubmitButton pending={login.isPending}>Sign in</SubmitButton>
      </form>
      <div className="mt-5 flex flex-wrap justify-between gap-3 text-sm">
        <Link to="/forgot-password" className="text-accent underline">Forgot your password?</Link>
        <Link to="/register" className="text-accent underline">Create an account</Link>
      </div>
    </>
  );
}
