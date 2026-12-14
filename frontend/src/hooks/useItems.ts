import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useBusiness } from "./useBusiness";

/** A short list of records that belong to the business, with add, change and delete. */
export function useItems<T extends { id: string }>(path: "/services" | "/faqs") {
  const { api, key } = useBusiness();
  const queryClient = useQueryClient();
  const queryKey = [...key, path];
  const refresh = () => queryClient.invalidateQueries({ queryKey });
  return {
    list: useQuery({ queryKey, queryFn: () => api.get<T[]>(path) }),
    save: useMutation({
      mutationFn: ({ id, values }: { id: string | null; values: Omit<Partial<T>, "id"> }) =>
        id ? api.patch<T>(`${path}/${id}`, values) : api.post<T>(path, values),
      onSuccess: refresh,
    }),
    remove: useMutation({ mutationFn: (id: string) => api.delete(`${path}/${id}`), onSuccess: refresh }),
  };
}
