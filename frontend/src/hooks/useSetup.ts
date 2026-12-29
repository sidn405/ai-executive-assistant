import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import type { Setup, SetupStep } from "../services/api";
import { useBusiness } from "./useBusiness";

/** How far the owner is with setting up. Asked again after anything is saved, on any page. */
export function useSetup({ waiting = false } = {}) {
  const { api, key, business } = useBusiness();
  const client = useQueryClient();
  const queryKey = [...key, "setup"];
  const setup = useQuery({
    queryKey,
    queryFn: () => api.get<Setup>("/setup"),
    enabled: business.role === "owner",
    refetchInterval: waiting ? 5000 : false,
  });
  const { id } = business;
  useEffect(() => client.getMutationCache().subscribe((event) => {
    if (event.type === "updated" && event.action.type === "success") void client.invalidateQueries({ queryKey: ["business", id, "setup"] });
  }), [client, id]);
  const choose = useMutation({
    mutationFn: ({ step, choice }: { step: SetupStep; choice: "done" | "later" }) => api.put<Setup>(`/setup/${step}`, { choice }),
    onSuccess: (now) => { client.setQueryData(queryKey, now); },
  });
  return { setup, choose };
}

/** The setup of a business whose owner still has some to do. Not the demo's, which comes filled in. */
export function useUnfinishedSetup() {
  const { business } = useBusiness();
  const { setup } = useSetup();
  return setup.data && !setup.data.finished && !business.is_demo && business.role === "owner" ? setup.data : undefined;
}
