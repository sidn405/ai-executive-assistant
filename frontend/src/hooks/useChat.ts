import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import type { Conversation, Line } from "../services/api";
import { useBusiness } from "./useBusiness";

/** The conversation named in the address, and the reply being written. */
export function useChat() {
  const { api, key } = useBusiness();
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const id = params.get("c");
  const listKey = [...key, "conversations"];
  const linesKey = (conversation: string) => [...key, "conversation", conversation];

  const [reply, setReply] = useState<{ question: Line; answer: Line; lookingUp: boolean } | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const reading = useRef<AbortController>(null);
  // Leaving the page stops reading. The server still finishes and stores the reply.
  useEffect(() => () => reading.current?.abort(), []);

  const list = useQuery({ queryKey: listKey, queryFn: () => api.get<Conversation[]>("/conversations") });
  const lines = useQuery({
    queryKey: linesKey(id ?? ""),
    queryFn: () => api.get<Line[]>(`/conversations/${id}/messages`),
    enabled: id !== null,
  });

  function open(conversation: string | null) {
    setError(null);
    setParams(conversation ? { c: conversation } : {});
  }

  /** Resolves to whether the reply arrived. */
  async function send(text: string): Promise<boolean> {
    const question: Line = { role: "user", text, lookups: [], cut_short: false };
    let answer: Line = { role: "assistant", text: "", lookups: [], cut_short: false };
    const controller = reading.current = new AbortController();
    setError(null);
    setReply({ question, answer, lookingUp: false });
    try {
      let conversation = id;
      if (!conversation) {
        conversation = (await api.post<Conversation>("/conversations", undefined)).id;
        if (controller.signal.aborted) return false;
        queryClient.setQueryData<Line[]>(linesKey(conversation), []);
        setParams({ c: conversation }, { replace: true });
      }
      for await (const { name, data } of api.stream(`/conversations/${conversation}/messages`, { text }, controller.signal)) {
        if (name === "text.delta") answer = { ...answer, text: answer.text + data.text };
        if (name === "text.withdrawn") answer = { ...answer, text: "" };
        if (name === "tool.started" && data.label && !answer.lookups.includes(data.label)) {
          answer = { ...answer, lookups: [...answer.lookups, data.label] };
        }
        if (name === "message.end") answer = { ...answer, cut_short: data.cut_short };
        setReply({ question, answer, lookingUp: name === "tool.started" });
      }
      await queryClient.cancelQueries({ queryKey: linesKey(conversation) });
      queryClient.setQueryData<Line[]>(linesKey(conversation), (before = []) => [...before, question, answer]);
      void queryClient.invalidateQueries({ queryKey: listKey });
      return true;
    } catch (problem) {
      if (!controller.signal.aborted) setError(problem as Error);
      return false;
    } finally {
      setReply(null);
    }
  }

  return { id, list, lines, reply, error, open, send };
}
