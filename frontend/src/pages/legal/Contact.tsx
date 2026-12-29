import { Link } from "react-router";
import { Loading } from "../../components/Status";
import { useSite } from "../../hooks/useSite";
import { productName } from "../../services/site";

export function Contact() {
  const site = useSite();
  if (!site.data) return <Loading error={site.error} retry={site.refetch} />;
  const { contact } = site.data;
  return (
    <>
      <h1 className="text-3xl font-semibold tracking-tight">Contact</h1>
      {contact ? (
        <>
          <p className="mt-4">For help with {productName}, a bill, or your information, write to us. Include the name of your business, and never your password or card number.</p>
          <dl className="mt-8 space-y-6">
            <div><dt className="text-sm text-muted">Email</dt><dd className="mt-1"><a href={`mailto:${contact.email}`} className="inline-flex min-h-11 items-center font-medium break-all text-accent underline">{contact.email}</a></dd></div>
            <div><dt className="text-sm text-muted">Post</dt><dd className="mt-1">{contact.name}<br />{contact.address}</dd></div>
          </dl>
        </>
      ) : <p className="mt-4 text-warn">The contact details haven’t been filled in yet.</p>}
      <h2 className="mt-10 text-xl font-semibold">Looking for a business you called?</h2>
      <p className="mt-3">We make the assistant that answered. For an appointment, a quote, a bill or anything the business knows about you, ask the business itself. Our <Link to="/privacy" className="text-accent underline">privacy policy</Link> says how that works.</p>
    </>
  );
}
