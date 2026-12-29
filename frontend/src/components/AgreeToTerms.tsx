import { Link } from "react-router";

/** Unticked at first, and the form can't be sent until it is. The pages open beside the form, so nothing typed is lost. */
export function AgreeToTerms() {
  const page = (path: string, name: string) => <Link to={path} target="_blank" className="text-accent underline">{name}</Link>;
  return (
    <label className="mb-5 flex gap-3 text-sm">
      <input type="checkbox" name="agree" required className="mt-0.5 size-5 shrink-0 accent-accent" />
      <span>I agree to the {page("/terms", "terms")} and {page("/refunds", "refund rules")}, and have read the {page("/privacy", "privacy policy")}.</span>
    </label>
  );
}
