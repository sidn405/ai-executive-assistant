/** Phase in which each section becomes usable. See docs/ROADMAP.md. */
export interface Section { path: string; label: string; phase: number }

export const navigation: { group: string; sections: Section[] }[] = [
  { group: "Overview", sections: [
    { path: "/", label: "Dashboard", phase: 1 },
    { path: "/assistant", label: "My AI Assistant", phase: 1 },
    { path: "/reports", label: "Reports and Analytics", phase: 4 },
  ] },
  { group: "Communication", sections: [
    { path: "/receptionist", label: "Telephone Receptionist", phase: 2 },
    { path: "/calls", label: "Call History", phase: 2 },
    { path: "/messages", label: "Messages", phase: 2 },
    { path: "/email", label: "Email Inbox", phase: 3 },
  ] },
  { group: "Business", sections: [
    { path: "/calendar", label: "Calendar", phase: 3 },
    { path: "/customers", label: "Customers", phase: 2 },
    { path: "/leads", label: "Leads", phase: 3 },
    { path: "/tasks", label: "Tasks and Reminders", phase: 3 },
    { path: "/documents", label: "Documents", phase: 3 },
    { path: "/invoices", label: "Invoices", phase: 3 },
  ] },
  { group: "Setup", sections: [
    { path: "/knowledge", label: "Knowledge Base", phase: 1 },
    { path: "/automations", label: "Automations", phase: 4 },
    { path: "/integrations", label: "Integrations", phase: 3 },
    { path: "/billing", label: "Subscription and Billing", phase: 4 },
    { path: "/settings", label: "Settings", phase: 1 },
  ] },
];

export const allSections = navigation.flatMap((g) => g.sections);
