import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { AgreeToTerms } from "../components/AgreeToTerms";
import { FormError, SubmitButton, textButton } from "../components/Form";
import { accountKey } from "../hooks/useAccount";
import { useSignOut } from "../hooks/useSignOut";
import { useSite } from "../hooks/useSite";
import { api } from "../services/api";

/** In place of every page for someone who has yet to agree to the terms as they are now. */
export function NewTerms() {
  const client = useQueryClient();
  const site = useSite();
  const signOut = useSignOut();
  const agree = useMutation({
    mutationFn: () => api.post("/auth/agree-to-terms", { version: site.data?.terms_version }),
    onSuccess: () => client.invalidateQueries({ queryKey: accountKey }),
  });
  return (
    <>
      <h1 className="mb-2 text-xl font-semibold">Our terms</h1>
      <p className="mb-6 text-muted">They are new or have changed since you last agreed. Please read them before you go on. Your assistant keeps working meanwhile.</p>
      <form onSubmit={(event) => { event.preventDefault(); agree.mutate(); }}>
        <AgreeToTerms />
        <FormError error={agree.error ?? site.error ?? signOut.error} />
        <SubmitButton pending={agree.isPending || site.isPending}>Continue</SubmitButton>
      </form>
      <p className="mt-6 text-sm text-muted">If you don’t agree, <Link to="/contact" className="text-accent underline">write to us</Link> and we’ll help you get your records and close your account.</p>
      <button type="button" disabled={signOut.isPending} onClick={() => signOut.mutate()} className={`${textButton} mt-2`}>Sign out</button>
    </>
  );
}
