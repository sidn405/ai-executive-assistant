import { useEffect } from "react";
import { Navigate, Outlet } from "react-router";
import { useAccount } from "../hooks/useAccount";
import { rememberOpened, useSelectBusiness } from "../hooks/useBusiness";

export function RequireBusiness() {
  const { data: account } = useAccount();
  const { selected } = useSelectBusiness();
  const opened = selected && account?.id;
  useEffect(() => { if (opened) rememberOpened(opened); }, [opened]);
  if (!selected) return <Navigate to="/new-business" replace />;
  // The key gives each business its own page state, so a half-filled form never moves across.
  return <Outlet key={selected.id} />;
}
