import { Link, Route, Routes } from "react-router";
import { AdminLayout } from "./layouts/AdminLayout";
import { AppLayout } from "./layouts/AppLayout";
import { AuthLayout } from "./layouts/AuthLayout";
import { PublicLayout } from "./layouts/PublicLayout";
import { RequireAccount } from "./layouts/RequireAccount";
import { RequireBusiness } from "./layouts/RequireBusiness";
import { Tabs } from "./layouts/Tabs";
import { allSections, isBuilt } from "./navigation";
import { Admin } from "./pages/admin/Admin";
import { Automations } from "./pages/automations/Automations";
import { Integrations } from "./pages/integrations/Integrations";
import { Outbound } from "./pages/outbound/Outbound";
import { Supplies } from "./pages/supplies/Supplies";
import { CreateBusiness } from "./pages/CreateBusiness";
import { Dashboard } from "./pages/Dashboard";
import { DevOutbox } from "./pages/DevOutbox";
import { Newsletters } from "./pages/newsletters/Newsletters";
import { NewsletterPage } from "./pages/newsletters/NewsletterPage";
import { Unsubscribe } from "./pages/Unsubscribe";
import { Contact } from "./pages/legal/Contact";
import { LegalPage } from "./pages/legal/LegalPage";
import { NotBuiltYet } from "./pages/NotBuiltYet";
import { Pay } from "./pages/Pay";
import { Payments } from "./pages/settings/Payments";
import { CallDetail } from "./pages/calls/CallDetail";
import { CallHistory } from "./pages/calls/CallHistory";
import { Messages } from "./pages/calls/Messages";
import { Receptionist } from "./pages/calls/Receptionist";
import { CustomerDetail } from "./pages/customers/CustomerDetail";
import { Customers } from "./pages/customers/Customers";
import { Leads } from "./pages/customers/Leads";
import { Tasks } from "./pages/customers/Tasks";
import { Calendar } from "./pages/customers/Calendar";
import { DocumentPage, Quotes } from "./pages/customers/Quotes";
import { Email } from "./pages/calls/Email";
import { AssistantSettings } from "./pages/assistant/AssistantSettings";
import { Chat } from "./pages/assistant/Chat";
import { Permissions } from "./pages/assistant/Permissions";
import { Documents } from "./pages/knowledge/Documents";
import { Faqs } from "./pages/knowledge/Faqs";
import { Services } from "./pages/knowledge/Services";
import { Account } from "./pages/settings/Account";
import { BusinessDetails } from "./pages/settings/BusinessDetails";
import { Calls } from "./pages/settings/Calls";
import { Hours } from "./pages/settings/Hours";
import { ConfirmNewEmail, ResetPassword, VerifyEmail } from "./pages/auth/EmailLink";
import { Setup } from "./pages/setup/Setup";
import { Subscription } from "./pages/settings/Subscription";
import { Team } from "./pages/settings/Team";
import { ForgotPassword } from "./pages/auth/ForgotPassword";
import { Invitation } from "./pages/auth/Invitation";
import { Login } from "./pages/auth/Login";
import { Register } from "./pages/auth/Register";

const assistantTabs = [
  { path: "/assistant", label: "Personality and voice" },
  { path: "/assistant/permissions", label: "Permissions" },
  { path: "/assistant/chat", label: "Try it" },
];
const settingsTabs = [
  { path: "/settings", label: "Account" },
  { path: "/settings/team", label: "Team" },
  { path: "/settings/business", label: "Business details" },
  { path: "/settings/hours", label: "Hours" },
  { path: "/settings/calls", label: "Calls" },
  { path: "/settings/payments", label: "Online payments" },
];
const knowledgeTabs = [
  { path: "/knowledge", label: "Services and prices" },
  { path: "/knowledge/faqs", label: "Common questions" },
];

export function App() {
  return (
    <Routes>
      <Route element={<AuthLayout />}>
        <Route path="/login" element={<Login />} />
        <Route path="/register" element={<Register />} />
        <Route path="/verify-email" element={<VerifyEmail />} />
        <Route path="/forgot-password" element={<ForgotPassword />} />
        <Route path="/reset-password" element={<ResetPassword />} />
        <Route path="/change-email" element={<ConfirmNewEmail />} />
        <Route path="/invitation" element={<Invitation />} />
        <Route path="/pay" element={<Pay />} />
        <Route path="/unsubscribe" element={<Unsubscribe />} />
      </Route>
      <Route element={<PublicLayout />}>
        <Route path="/terms" element={<LegalPage page="terms" />} />
        <Route path="/privacy" element={<LegalPage page="privacy" />} />
        <Route path="/refunds" element={<LegalPage page="refunds" />} />
        <Route path="/contact" element={<Contact />} />
      </Route>
      {import.meta.env.DEV && <Route path="/dev/outbox" element={<DevOutbox />} />}
      <Route element={<RequireAccount />}>
        <Route element={<AuthLayout />}><Route path="/new-business" element={<CreateBusiness />} /></Route>
      <Route element={<AdminLayout />}><Route path="/admin" element={<Admin />} /></Route>
      <Route element={<RequireBusiness />}><Route element={<AppLayout />}>
        <Route index element={<Dashboard />} />
        <Route path="/setup" element={<Setup />} />
        <Route path="/assistant" element={<Tabs title="My AI Assistant" tabs={assistantTabs} />}>
          <Route index element={<AssistantSettings />} />
          <Route path="permissions" element={<Permissions />} />
          <Route path="chat" element={<Chat />} />
        </Route>
        <Route path="/settings" element={<Tabs title="Settings" tabs={settingsTabs} />}>
          <Route index element={<Account />} />
          <Route path="team" element={<Team />} />
          <Route path="business" element={<BusinessDetails />} />
          <Route path="hours" element={<Hours />} />
          <Route path="calls" element={<Calls />} />
          <Route path="payments" element={<Payments />} />
        </Route>
        <Route path="/receptionist" element={<Receptionist />} />
        <Route path="/calls" element={<CallHistory />} />
        <Route path="/calls/:id" element={<CallDetail />} />
        <Route path="/messages" element={<Messages />} />
        <Route path="/email" element={<Email />} />
        <Route path="/newsletters" element={<Newsletters />} />
        <Route path="/newsletters/:id" element={<NewsletterPage />} />
        <Route path="/automations" element={<Automations />} />
        <Route path="/billing" element={<Subscription />} />
        <Route path="/customers" element={<Customers />} />
        <Route path="/customers/:id" element={<CustomerDetail />} />
        <Route path="/leads" element={<Leads />} />
        <Route path="/tasks" element={<Tasks />} />
        <Route path="/calendar" element={<Calendar />} />
        <Route path="/documents" element={<Documents />} />
        <Route path="/quotes" element={<Quotes />} />
        <Route path="/integrations" element={<Integrations />} />
        <Route path="/outbound" element={<Outbound />} />
        <Route path="/supplies" element={<Supplies />} />
        <Route path="/quotes/:id" element={<DocumentPage />} />
        <Route path="/knowledge" element={<Tabs title="Knowledge Base" tabs={knowledgeTabs} />}>
          <Route index element={<Services />} />
          <Route path="faqs" element={<Faqs />} />
        </Route>
        {allSections.filter((s) => !isBuilt(s)).map((section) => (
          <Route key={section.path} path={section.path} element={<NotBuiltYet section={section} />} />
        ))}
        <Route path="*" element={
          <>
            <h1 className="text-2xl font-semibold">Page not found</h1>
            <Link to="/" className="mt-3 inline-block text-accent underline">Go to the dashboard</Link>
          </>
        } />
      </Route></Route></Route>
    </Routes>
  );
}
