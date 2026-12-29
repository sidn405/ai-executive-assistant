import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { Navigate, Outlet } from "react-router";
import { accountKey, useAccount } from "../hooks/useAccount";
import { rememberOpened, useSelectBusiness } from "../hooks/useBusiness";
import { Closed, isClosed } from "../pages/Closed";
import { ApiError } from "../services/api";

export function RequireBusiness() {
  const client = useQueryClient();
  const { data: account } = useAccount();
  const { selected } = useSelectBusiness();
  const opened = selected && account?.id;
  useEffect(() => { if (opened) rememberOpened(opened); }, [opened]);
  // Closed while a page was open: the account says how, and this shows it.
  useEffect(() => client.getQueryCache().subscribe((event) => {
    if (event.type === "updated" && event.action.type === "error" && event.action.error instanceof ApiError && event.action.error.code === "business_closed") {
      void client.invalidateQueries({ queryKey: accountKey });
    }
  }), [client]);
  if (!selected) return <Navigate to="/new-business" replace />;
  if (isClosed(selected)) return <Closed key={selected.id} business={selected} />;
  // The key gives each business its own page state, so a half-filled form never moves across.
  return <Outlet key={selected.id} />;
}
