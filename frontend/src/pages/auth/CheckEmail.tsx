import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { fetchReadiness } from "../../services/health";

/** Shown whether or not the address has an account, so it must not claim an email was sent. */
export function CheckEmail({ email, children }: { email: string; children: string }) {
  const { data } = useQuery({ queryKey: ["readiness"], queryFn: fetchReadiness, retry: false, enabled: import.meta.env.DEV });
  return (
    <>
      <h1 className="text-2xl font-semibold">Check your email</h1>
      <p className="mt-3"><strong className="font-medium break-all">{email}</strong></p>
      <p className="mt-2 text-muted">{children} It can take a minute to arrive. Look in spam if you don’t see it.</p>
      {data?.mocked_providers.includes("mail") && (
        <p className="mt-5 border-t border-line pt-4 text-sm text-warn">
          Development mode: no real email is sent.{" "}
          <Link to="/dev/outbox" className="font-medium underline">Open the test outbox</Link>
        </p>
      )}
      <Link to="/login" className="mt-5 inline-block text-sm text-accent underline">Back to sign in</Link>
    </>
  );
}
