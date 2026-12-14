import { useQuery } from "@tanstack/react-query";
import { api, ApiError, type Account } from "../services/api";

export const accountKey = ["account"];

/** The signed-in person, or null when nobody is signed in. */
export function useAccount() {
  return useQuery({
    queryKey: accountKey,
    queryFn: async () => {
      try {
        return await api.get<Account>("/auth/me");
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) return null;
        throw error;
      }
    },
    retry: false,
  });
}
