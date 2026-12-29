import { useQuery } from "@tanstack/react-query";
import { api, type Site } from "../services/api";

/** What anyone may know about the site: its plans, who runs it and the terms in force. */
export const useSite = () => useQuery({ queryKey: ["site"], queryFn: () => api.get<Site>("/site") });
