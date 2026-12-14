import { useMutation } from "@tanstack/react-query";
import { Link } from "react-router";
import { Field, FormError, SubmitButton } from "../../components/Form";
import { api } from "../../services/api";
import { CheckEmail } from "./CheckEmail";

export function ForgotPassword() {
  const request = useMutation({ mutationFn: (email: string) => api.post("/auth/forgot-password", { email }) });
  if (request.isSuccess) {
    return <CheckEmail email={request.variables}>If this address has an account, we’ll send a link to choose a new password.</CheckEmail>;
  }
  return (
    <>
      <h1 className="text-2xl font-semibold">Reset your password</h1>
      <p className="mt-2 mb-5 text-muted">Enter your email address and we’ll send a link.</p>
      <form onSubmit={(event) => {
        event.preventDefault();
        request.mutate(String(new FormData(event.currentTarget).get("email")));
      }}>
        <Field label="Email" name="email" type="email" autoComplete="username" />
        <FormError error={request.error} />
        <SubmitButton pending={request.isPending}>Send link</SubmitButton>
      </form>
      <Link to="/login" className="mt-5 inline-block text-sm text-accent underline">Back to sign in</Link>
    </>
  );
}
