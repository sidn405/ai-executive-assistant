import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { businessApi, type BusinessSummary, type Profile, type ProfileChanges } from "../services/api";
import { accountKey, useAccount } from "./useAccount";

const storageKey = "vea-business";
const listeners = new Set<() => void>();
let choice: string | null = null;
try { choice = localStorage.getItem(storageKey); } catch { /* storage blocked */ }

function choose(id: string) {
  choice = id;
  try { localStorage.setItem(storageKey, id); } catch { /* storage blocked */ }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

/** The signed-in person's businesses and the one being worked on. */
export function useSelectBusiness() {
  const { data: account } = useAccount();
  const chosen = useSyncExternalStore(subscribe, () => choice);
  const businesses = account?.businesses ?? [];
  const selected = businesses.find((b) => b.id === chosen) ?? businesses[0];
  return { businesses, selected, select: choose };
}

const openedKey = "vea-opened-by";

/** Remembers, in this browser, that this person has had a business open. */
export function rememberOpened(accountId: string) {
  try { localStorage.setItem(openedKey, accountId); } catch { /* storage blocked */ }
}

export function hasOpened(accountId: string) {
  try { return localStorage.getItem(openedKey) === accountId; } catch { return false; }
}

/** For pages inside `RequireBusiness`. Query keys must start with `key`, so businesses never mix. */
export function useBusiness() {
  const { selected } = useSelectBusiness();
  if (!selected) throw new Error("useBusiness needs a business");
  return {
    business: selected satisfies BusinessSummary,
    canEdit: selected.role !== "member",
    key: ["business", selected.id],
    api: businessApi(selected.id),
  };
}

export function useProfile() {
  const { api, key } = useBusiness();
  const queryClient = useQueryClient();
  const queryKey = [...key, "profile"];
  const profile = useQuery({
    queryKey,
    queryFn: () => api.get<Profile>("/business-profile"),
    // A refresh in the background would replace the version that the open form was based on.
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const save = useMutation({
    mutationFn: (changes: ProfileChanges) => api.patch<Profile>("/business-profile", changes),
    onSuccess: (saved) => {
      queryClient.setQueryData(queryKey, saved);
      return queryClient.invalidateQueries({ queryKey: accountKey }); // the name may have changed
    },
  });
  return { profile, save };
}
