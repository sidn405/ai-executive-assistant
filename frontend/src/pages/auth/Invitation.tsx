import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useNavigate } from "react-router";
import { AgreeToTerms } from "../../components/AgreeToTerms";
import { Field, FormError, NewPasswordField, SubmitButton, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { accountKey, useAccount } from "../../hooks/useAccount";
import { useSelectBusiness } from "../../hooks/useBusiness";
import { useSignOut } from "../../hooks/useSignOut";
import { useSite } from "../../hooks/useSite";
import { api, type InvitationOffer } from "../../services/api";
import { BadLink, isBadLink } from "./EmailLink";

/** Opened from the email that invites someone to a business. */
export function Invitation() {
  const token = useLocation().hash.slice(1);
  const navigate = useNavigate();
  const client = useQueryClient();
  const { select } = useSelectBusiness();
  const signOut = useSignOut();
  const account = useAccount();
  const site = useSite();
  const offer = useQuery({
    queryKey: ["invitation", token], enabled: token !== "", retry: false, refetchOnWindowFocus: false,
    queryFn: () => api.post<InvitationOffer>("/invitations/look", { token }),
  });
  const join = useMutation({
    mutationFn: (person?: { full_name: string; password: string; terms_version: string }) =>
      api.post<{ business_id: string }>(person ? "/invitations/accept-as-new" : "/invitations/accept", { token, ...person }),
    onSuccess: async ({ business_id }) => {
      await client.invalidateQueries({ queryKey: accountKey });
      select(business_id);
      await navigate("/", { replace: true });
    },
  });

  if (!token || isBadLink(offer.error) || isBadLink(join.error)) {
    return <BadLink to="/" action="Go to the first page">It has expired, was already used, or was taken back. Ask for a new invitation.</BadLink>;
  }
  if (!offer.data) return <Loading error={offer.error} retry={offer.refetch} />;
  if (account.data === undefined) return <Loading error={account.error} retry={account.refetch} />;
  const { business_name, email, role, has_account } = offer.data;
  const mine = account.data?.email.toLowerCase() === email.toLowerCase();
  return (
    <>
      <h1 className="text-2xl font-semibold break-words">Join {business_name}</h1>
      <p className="mt-2 mb-5 text-muted">You’re invited as {role === "admin" ? "an admin" : "a member"}{(account.data || has_account) && <>, with the address <span className="break-all">{email}</span></>}.</p>
      {account.data && !mine ? (
        <>
          <p className="mb-4">You’re signed in as <span className="break-all">{account.data.email}</span>. Sign out first, then open the invitation again.</p>
          <FormError error={signOut.error} />
          <button type="button" className={textButton} disabled={signOut.isPending} onClick={() => signOut.mutate()}>Sign out</button>
        </>
      ) : mine ? (
        <form onSubmit={(event) => { event.preventDefault(); join.mutate(undefined); }}>
          <FormError error={join.error} />
          <SubmitButton pending={join.isPending}>Join</SubmitButton>
        </form>
      ) : has_account ? (
        <Link to="/login" state={{ from: `/invitation#${token}` }} className="inline-flex min-h-11 items-center font-medium text-accent underline">Sign in to join</Link>
      ) : (
        <form onSubmit={(event) => {
          event.preventDefault();
          if (!site.data) return;
          const form = new FormData(event.currentTarget);
          join.mutate({ full_name: String(form.get("full_name")), password: String(form.get("password")), terms_version: site.data.terms_version });
        }}>
          <Field label="Email" name="email" type="email" autoComplete="username" value={email} readOnly />
          <Field label="Your name" name="full_name" autoComplete="name" maxLength={200} />
          <NewPasswordField label="Choose a password" />
          <AgreeToTerms />
          <FormError error={join.error ?? site.error} />
          <SubmitButton pending={join.isPending || site.isPending}>Create account and join</SubmitButton>
        </form>
      )}
    </>
  );
}
