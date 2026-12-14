import { useMutation } from "@tanstack/react-query";
import { Link } from "react-router";
import { Field, FormError, NewPasswordField, SubmitButton } from "../../components/Form";
import { api } from "../../services/api";
import { CheckEmail } from "./CheckEmail";

export function Register() {
  const register = useMutation({
    mutationFn: (form: { email: string; full_name: string; password: string }) => api.post("/auth/register", form),
  });
  if (register.isSuccess) {
    return <CheckEmail email={register.variables.email}>Open the link in our message to continue.</CheckEmail>;
  }
  return (
    <>
      <h1 className="mb-5 text-2xl font-semibold">Create your account</h1>
      <form onSubmit={(event) => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        register.mutate({
          full_name: String(form.get("full_name")),
          email: String(form.get("email")),
          password: String(form.get("password")),
        });
      }}>
        <Field label="Your name" name="full_name" autoComplete="name" maxLength={200} />
        <Field label="Email" name="email" type="email" autoComplete="username" />
        <NewPasswordField />
        <FormError error={register.error} />
        <SubmitButton pending={register.isPending}>Create account</SubmitButton>
      </form>
      <p className="mt-5 text-sm text-muted">
        Already have an account? <Link to="/login" className="text-accent underline">Sign in</Link>
      </p>
    </>
  );
}
