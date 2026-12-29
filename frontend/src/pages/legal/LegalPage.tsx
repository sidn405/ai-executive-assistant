import { useQuery } from "@tanstack/react-query";
import { Loading } from "../../components/Status";
import { api, type LegalPage as Found } from "../../services/api";
import { Written } from "./Written";

const day = new Intl.DateTimeFormat("en-US", { dateStyle: "long", timeZone: "UTC" });

export function LegalPage({ page }: { page: "terms" | "privacy" | "refunds" }) {
  const found = useQuery({ queryKey: ["legal", page], queryFn: () => api.get<Found>(`/site/pages/${page}`) });
  if (!found.data) return <Loading error={found.error} retry={found.refetch} />;
  const { title, version, draft, text } = found.data;
  return (
    <>
      <h1 className="text-3xl font-semibold tracking-tight">{title}</h1>
      <p className="mt-2 text-sm text-muted">Version of {day.format(new Date(version))}</p>
      {draft && (
        <p className="mt-5 rounded-md border border-warn px-3 py-2 text-sm text-warn">
          <strong>Draft.</strong> A lawyer hasn’t checked this yet, and it may change before the service opens to everyone.
        </p>
      )}
      <Written text={text} />
    </>
  );
}
