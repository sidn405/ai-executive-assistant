import { Navigate, Outlet } from "react-router";
import { useSelectBusiness } from "../hooks/useBusiness";

export function RequireBusiness() {
  const { selected } = useSelectBusiness();
  if (!selected) return <Navigate to="/new-business" replace />;
  // The key gives each business its own page state, so a half-filled form never moves across.
  return <Outlet key={selected.id} />;
}
