import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, Navigate, useLocation } from "react-router";
import { Field, FormError, SubmitButton } from "../../components/Form";
import { accountKey, useAccount } from "../../hooks/useAccount";
import { api, ApiError } from "../../services/api";
import { CheckEmail } from "./CheckEmail";

export function Login() {
  const [email, setEmail] = useState("");
  const queryClient = useQueryClient();
  const state = useLocation().state as { from?: string; notice?: string } | null;
  const { data: account } = useAccount();

  const login = useMutation({
    mutationFn: (password: string) => api.post("/auth/login", { email, password }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: accountKey }),
  });
  const resend = useMutation({ mutationFn: () => api.post("/auth/resend-verification", { email }) });

  if (account) return <Navigate to={state?.from ?? "/"} replace />;
  if (resend.isSuccess) return <CheckEmail email={email}>We’ve asked for a new confirmation link.</CheckEmail>;

  const unverified = login.error instanceof ApiError && login.error.code === "email_not_verified";
  return (
    <>
      <h1 className="mb-5 text-2xl font-semibold">Sign in</h1>
      {state?.notice && <p role="status" className="mb-4 text-sm text-good">{state.notice}</p>}
      <form onSubmit={(event) => {
        event.preventDefault();
        login.mutate(String(new FormData(event.currentTarget).get("password")));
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
