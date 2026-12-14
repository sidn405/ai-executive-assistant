import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "../services/api";
import { accountKey } from "./useAccount";

export function useSignOut() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      try { await api.post("/auth/logout"); } catch (error) {
        // Already signed out elsewhere, which is what was asked for.
        if (!(error instanceof ApiError && error.status === 401)) throw error;
      }
    },
    onSuccess: () => {
      // Nothing from this account may stay visible to the next person.
      queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== accountKey[0] });
      queryClient.setQueryData(accountKey, null);
    },
  });
}
