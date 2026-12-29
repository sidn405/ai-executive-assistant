import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useNavigate } from "react-router";
import { Field, FormError, NewPasswordField, SubmitButton } from "../../components/Form";
import { accountKey } from "../../hooks/useAccount";
import { api, ApiError } from "../../services/api";

function passwordFrom(form: HTMLFormElement) {
  return String(new FormData(form).get("password"));
}

export function BadLink({ to, action, children = "It has expired, was already used, or is incomplete." }: { to: string; action: string; children?: string }) {
  return (
    <>
      <h1 className="text-2xl font-semibold">This link doesn’t work</h1>
      <p className="mt-2 text-muted">{children}</p>
      <Link to={to} className="mt-5 inline-block text-accent underline">{action}</Link>
    </>
  );
}

export function isBadLink(error: Error | null) {
  return error instanceof ApiError && (error.code === "invalid_link" || error.code === "validation_failed");
}

export function VerifyEmail() {
  const token = useLocation().hash.slice(1);
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const verify = useMutation({
    mutationFn: (password: string) => api.post("/auth/verify-email", { token, password }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: accountKey });
      await navigate("/", { replace: true });
    },
  });
  // Signing in offers a new confirmation link to anyone who still needs one.
  // So does someone who confirmed before and has turned on two-step sign-in since.
  const elsewhere = verify.error instanceof ApiError && verify.error.code === "code_needed";
  if (!token || elsewhere || isBadLink(verify.error)) return <BadLink to="/login" action="Sign in to get a new link" />;
  return (
    <>
      <h1 className="text-2xl font-semibold">Confirm your email</h1>
      <p className="mt-2 mb-5 text-muted">Enter the password you chose to finish and sign in.</p>
      <form onSubmit={(event) => { event.preventDefault(); verify.mutate(passwordFrom(event.currentTarget)); }}>
        <Field label="Password" name="password" type="password" autoComplete="current-password" />
        <FormError error={verify.error} />
        <SubmitButton pending={verify.isPending}>Confirm and sign in</SubmitButton>
      </form>
      <Link to="/forgot-password" className="mt-5 inline-block text-sm text-accent underline">Forgot your password?</Link>
    </>
  );
}

export function ResetPassword() {
  const token = useLocation().hash.slice(1);
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const reset = useMutation({
    mutationFn: (password: string) => api.post("/auth/reset-password", { token, password }),
    onSuccess: async () => {
      queryClient.setQueryData(accountKey, null);
      await navigate("/login", { replace: true, state: { notice: "Password changed. Sign in with your new password." } });
    },
  });
  if (!token || isBadLink(reset.error)) return <BadLink to="/forgot-password" action="Request a new link" />;
  return (
    <>
      <h1 className="text-2xl font-semibold">Choose a new password</h1>
      <p className="mt-2 mb-5 text-muted">This signs you out on all devices.</p>
      <form onSubmit={(event) => { event.preventDefault(); reset.mutate(passwordFrom(event.currentTarget)); }}>
        <NewPasswordField label="New password" />
        <FormError error={reset.error} />
        <SubmitButton pending={reset.isPending}>Change password</SubmitButton>
      </form>
    </>
  );
}

export function ConfirmNewEmail() {
  const token = useLocation().hash.slice(1);
  const queryClient = useQueryClient();
  const confirm = useMutation({
    mutationFn: (password: string) => api.post("/auth/confirm-new-email", { token, password }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: accountKey }),
  });
  if (!token || isBadLink(confirm.error)) return <BadLink to="/settings" action="Go to your account" />;
  if (confirm.isSuccess) {
    return (
      <>
        <h1 className="text-2xl font-semibold">Your email address is changed</h1>
        <p role="status" className="mt-2 text-muted">Use the new address to sign in from now on.</p>
        <Link to="/" className="mt-5 inline-block text-accent underline">Continue</Link>
      </>
    );
  }
  return (
    <>
      <h1 className="text-2xl font-semibold">Confirm your new email</h1>
      <p className="mt-2 mb-5 text-muted">Enter your password to start signing in with this address.</p>
      <form onSubmit={(event) => { event.preventDefault(); confirm.mutate(passwordFrom(event.currentTarget)); }}>
        <Field label="Password" name="password" type="password" autoComplete="current-password" />
        <FormError error={confirm.error} />
        <SubmitButton pending={confirm.isPending}>Change my address</SubmitButton>
      </form>
    </>
  );
}
