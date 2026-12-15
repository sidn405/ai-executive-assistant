import { useInfiniteQuery } from "@tanstack/react-query";
import { Loading } from "../../components/Status";
import { textButton } from "../../components/Form";
import { useBusiness } from "../../hooks/useBusiness";
import type { CallItem } from "../../services/api";
import { CallList } from "./parts";
import { OwnersOnly } from "./OwnersOnly";

export function CallHistory() {
  return <OwnersOnly title="Call History"><Calls /></OwnersOnly>;
}

function Calls() {
  const { api, key } = useBusiness();
  const calls = useInfiniteQuery({
    queryKey: [...key, "calls"],
    initialPageParam: "",
    queryFn: ({ pageParam }) => api.get<CallItem[]>(`/calls${pageParam ? `?before=${encodeURIComponent(pageParam)}` : ""}`),
    getNextPageParam: (last) => (last.length === 50 ? last.at(-1)?.started_at : undefined),
  });
  if (!calls.data) return <Loading error={calls.error} retry={calls.refetch} />;
  return (
    <>
      <CallList calls={calls.data.pages.flat()} empty="No calls yet. When someone rings your number, the call appears here with its summary." />
      {calls.hasNextPage && (
        <button type="button" className={`mt-4 ${textButton}`} disabled={calls.isFetchingNextPage} onClick={() => void calls.fetchNextPage()}>
          Show earlier calls
        </button>
      )}
    </>
  );
}
