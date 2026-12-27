import {
  Bot, BookOpen, Calendar, ChartColumn, CheckSquare, CreditCard, FileText, LayoutDashboard, Mail, MessageSquare, Newspaper, Package, Phone,
  PhoneCall, PhoneOutgoing, Plug, Receipt, Settings, UserPlus, Users, Workflow, type LucideIcon,
} from "lucide-react";

/** The phase being built. See docs/ROADMAP.md. */
export const currentPhase = 3;

/** Phase in which each section becomes usable. `built` marks one finished during the current phase. */
export interface Section { path: string; label: string; phase: number; icon: LucideIcon; built?: boolean }

/** Unbuilt sections say so, and are marked "Later" in the menu. */
export const isBuilt = (section: Pick<Section, "phase" | "built">) => section.phase < currentPhase || section.built === true;

export const navigation: { group: string; sections: Section[] }[] = [
  { group: "Overview", sections: [
    { path: "/", label: "Dashboard", phase: 1, icon: LayoutDashboard },
    { path: "/assistant", label: "My AI Assistant", phase: 1, icon: Bot },
    { path: "/reports", label: "Reports and Analytics", phase: 4, icon: ChartColumn },
  ] },
  { group: "Communication", sections: [
    { path: "/receptionist", label: "Telephone Receptionist", phase: 2, icon: PhoneCall },
    { path: "/calls", label: "Call History", phase: 2, icon: Phone },
    { path: "/outbound", label: "Outbound Calls", phase: 4, icon: PhoneOutgoing, built: true },
    { path: "/messages", label: "Messages", phase: 2, icon: MessageSquare },
    { path: "/email", label: "Email", phase: 3, icon: Mail, built: true },
    { path: "/newsletters", label: "Newsletters and Flyers", phase: 4, icon: Newspaper, built: true },
  ] },
  { group: "Business", sections: [
    { path: "/calendar", label: "Calendar", phase: 3, icon: Calendar, built: true },
    { path: "/customers", label: "Customers", phase: 2, icon: Users },
    { path: "/leads", label: "Leads", phase: 3, icon: UserPlus, built: true },
    { path: "/tasks", label: "Tasks and Reminders", phase: 3, icon: CheckSquare, built: true },
    { path: "/documents", label: "Documents", phase: 3, icon: FileText, built: true },
    { path: "/quotes", label: "Quotes and Invoices", phase: 3, icon: Receipt, built: true },
    { path: "/supplies", label: "Supplies and Orders", phase: 4, icon: Package, built: true },
  ] },
  { group: "Setup", sections: [
    { path: "/knowledge", label: "Knowledge Base", phase: 1, icon: BookOpen },
    { path: "/automations", label: "Automations", phase: 4, icon: Workflow, built: true },
    { path: "/integrations", label: "Integrations", phase: 4, icon: Plug, built: true },
    { path: "/billing", label: "Subscription and Billing", phase: 4, icon: CreditCard, built: true },
    { path: "/settings", label: "Settings", phase: 1, icon: Settings },
  ] },
];

export const allSections = navigation.flatMap((g) => g.sections);
