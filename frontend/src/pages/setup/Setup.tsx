import { ChevronDown, Circle, CircleCheck, CircleDashed } from "lucide-react";
import { useEffect, useRef, type ReactNode } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { FormError } from "../../components/Form";
import { SetupProgress } from "../../components/SetupProgress";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import { useSetup } from "../../hooks/useSetup";
import type { Setup as Found, SetupStep } from "../../services/api";
import { Permissions } from "../assistant/Permissions";
import { Rules } from "../calls/Email";
import { NumberPicker } from "../calls/NumberPicker";
import { button, quiet } from "../customers/Customers";
import { CalendarSync } from "../customers/CalendarSync";
import { Faqs } from "../knowledge/Faqs";
import { Services } from "../knowledge/Services";
import { Hours } from "../settings/Hours";
import { Account, AssistantForm, BusinessForm, Industry, NumberReady, Plan, Replies, TestCall, VoiceForm } from "./steps";

type State = Found["steps"][number]["state"];
/** `done` tells the server the owner has looked at a step that starts with a usable choice. */
interface StepProps { done: () => void }

const titles: Record<SetupStep, string> = {
  account: "Create your account",
  email_confirmed: "Confirm your email",
  business: "Describe your business",
  industry: "Choose your industry",
  assistant: "Name your assistant",
  voice: "Choose its voice",
  hours: "Set your opening hours",
  services: "Add your services and prices",
  knowledge: "Answer common questions",
  permissions: "Decide what it may do alone",
  plan: "Choose a plan",
  number: "Get a phone number",
  test_call: "Make a test call",
  customer_emails: "Check emails to your customers",
  calendar: "Connect your calendar",
  finish: "Finish",
};

const stateNames: Record<State, string> = { done: "Done", to_do: "To do", later: "Later", not_included: "Not in your plan" };

export function Setup() {
  const { business } = useBusiness();
  return (
    <div className="max-w-3xl">
      <h1 className="text-2xl font-semibold">Set up your assistant</h1>
      <p className="mt-1 mb-6 break-words text-muted">{business.name}</p>
      {business.role === "owner" ? <Steps /> : <p className="text-muted">Only the owner can set up the business.</p>}
    </div>
  );
}

function Steps() {
  const [params, setParams] = useSearchParams();
  const asked = params.get("step");
  const { setup, choose } = useSetup({ waiting: asked === "test_call" });
  const navigate = useNavigate();
  const opened = useRef<HTMLButtonElement>(null);
  const moved = useRef(false);
  const arrived = useRef(false);
  const first = setup.data?.steps.find((s) => s.state === "to_do")?.step ?? "finish";
  const ready = setup.data !== undefined;
  // The step shown is kept in the address, so that finishing it doesn't take it away while it is being read.
  useEffect(() => { if (ready && asked === null) setParams({ step: first }, { replace: true }); }, [ready, asked, first, setParams]);
  useEffect(() => {
    if (!moved.current || !opened.current) return;
    moved.current = false;
    opened.current.scrollIntoView({ block: "start" });
    opened.current.focus({ preventScroll: true });
  }, [asked]);
  // Coming back, the step to do can be far down the page. The first few are in view anyway.
  const place = setup.data?.steps.findIndex((s) => s.step === asked) ?? -1;
  useEffect(() => {
    if (arrived.current || !ready || asked === null) return;
    arrived.current = true;
    if (place > 4) opened.current?.scrollIntoView({ block: "start" });
  }, [ready, asked, place]);
  if (!setup.data) return <Loading error={setup.error} retry={setup.refetch} />;

  const { steps, finished } = setup.data;
  const show = (step: string) => { choose.reset(); setParams({ step }, { replace: true }); };
  const after = (step: SetupStep, now: Found) => {
    const from = now.steps.findIndex((s) => s.step === step);
    // Later steps first, then any that were passed over.
    const next = [...now.steps.slice(from + 1, -1), ...now.steps.slice(0, from)].find((s) => s.state === "to_do");
    moved.current = true;
    show(next?.step ?? "finish");
  };
  const say = (step: SetupStep, choice: "done" | "later") => choose.mutate({ step, choice }, {
    onSuccess: (now) => { if (step === "finish") void navigate("/"); else after(step, now); },
  });
  return (
    <>
      <SetupProgress setup={setup.data} />
      <p className="mt-3 mb-6 text-sm text-muted">
        {finished ? "You’ve finished. You can still change any step here." : "What you’ve done is kept, so you can stop and come back. Steps marked “can wait” aren’t needed to start."}
      </p>
      <ol className="rounded-lg border border-line bg-surface">
        {steps.map(({ step, state, can_wait }, index) => {
          const open = asked === step;
          return (
            <li key={step} className="border-b border-line last:border-0">
              <h2>
                <button ref={open ? opened : undefined} type="button" aria-expanded={open} aria-controls={`step-${step}`}
                  onClick={() => show(open ? "none" : step)} className="flex min-h-14 w-full items-center gap-3 px-4 py-2 text-left hover:text-accent sm:px-5">
                  <Icon state={state} />
                  <span className={`min-w-0 flex-1 ${open ? "font-semibold" : "font-medium"}`}>{index + 1}. {titles[step]}</span>
                  <span className={`shrink-0 text-sm font-normal ${state === "done" ? "text-good" : "text-muted"}`}>
                    {state === "to_do" && can_wait ? "Can wait" : stateNames[state]}
                  </span>
                  <ChevronDown size={16} aria-hidden className={`shrink-0 text-muted ${open ? "rotate-180" : ""}`} />
                </button>
              </h2>
              <div id={`step-${step}`} hidden={!open} className="px-4 pt-2 pb-6 sm:px-5">
                {open && (
                  <>
                    <Content step={step} state={state} setup={setup.data} done={() => say(step, "done")} />
                    <FormError error={choose.error} />
                    <Onward step={step} state={state} canWait={can_wait} busy={choose.isPending} setup={setup.data}
                      next={() => after(step, setup.data)} later={() => say(step, "later")} done={() => say(step, "done")} />
                  </>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    </>
  );
}

function Icon({ state }: { state: State }) {
  if (state === "done") return <CircleCheck size={20} aria-hidden className="shrink-0 text-good" />;
  if (state === "to_do") return <Circle size={20} aria-hidden className="shrink-0 text-muted" />;
  return <CircleDashed size={20} aria-hidden className="shrink-0 text-muted" />;
}

function Content({ step, state, setup, done }: StepProps & { step: SetupStep; state: State; setup: Found }): ReactNode {
  if (state === "not_included") {
    return <p>Your plan has no phone answering, so there’s nothing to do here. To have calls answered, <Link to="/billing" className="font-medium text-accent underline">choose a plan with call minutes</Link>.</p>;
  }
  switch (step) {
    case "account": case "email_confirmed": return <Account />;
    case "business": return <BusinessForm />;
    case "industry": return <Industry />;
    case "assistant": return <AssistantForm done={done} />;
    case "voice": return <VoiceForm done={done} />;
    case "hours": return <Hours />;
    case "services": return <><Tip>Suggested ones are off until you’ve checked them. Press Edit, set your price, tick “We offer this service” and save. One is enough to start.</Tip><Services /></>;
    case "knowledge": return <><Tip>Press Edit beside a suggested question, write your answer and save. One is enough to start.</Tip><Faqs /></>;
    case "permissions": return <Permissions />;
    case "plan": return <Plan />;
    case "number": return state === "done" ? <NumberReady /> : <NumberPicker />;
    case "test_call": return <TestCall made={state === "done"} />;
    case "customer_emails": return <><Replies /><Rules /></>;
    case "calendar": return <><Tip>Your assistant then sees when you’re busy, and puts appointments in your calendar. You can use the app’s own calendar without this.</Tip><CalendarSync /></>;
    case "finish": return <Last setup={setup} />;
  }
}

const Tip = ({ children }: { children: ReactNode }) => <p className="mb-4">{children}</p>;

function Last({ setup: { steps } }: { setup: Found }) {
  const left = steps.filter((s) => s.step !== "finish" && !s.can_wait && s.state === "to_do");
  const waiting = steps.filter((s) => s.can_wait && (s.state === "to_do" || s.state === "later"));
  const list = (some: typeof steps) => <ul className="mb-4 list-disc pl-5">{some.map((s) => <li key={s.step}>{titles[s.step]}</li>)}</ul>;
  if (left.length > 0) return <><p className="mb-2">These still need doing first:</p>{list(left)}</>;
  return (
    <>
      <p className="mb-4">Everything your assistant needs is in place. <Link to="/assistant/chat" className="font-medium text-accent underline">Try a conversation</Link> with it any time.</p>
      {waiting.length > 0 && <><p className="mb-2">You can come back to these whenever you like:</p>{list(waiting)}</>}
    </>
  );
}

/** The way out of a step. Steps with a form of their own that finishes them have none until they are done. */
function Onward({ step, state, canWait, busy, setup, next, later, done }: {
  step: SetupStep; state: State; canWait: boolean; busy: boolean; setup: Found; next: () => void; later: () => void; done: () => void;
}) {
  const own = step === "assistant" || step === "voice";
  if (step === "finish") {
    const blocked = setup.steps.some((s) => s.step !== "finish" && !s.can_wait && s.state === "to_do");
    return blocked || setup.finished ? null : <button type="button" disabled={busy} onClick={done} className={button}>Finish setting up</button>;
  }
  if (own) return null;
  const looked = step === "permissions" || step === "customer_emails";
  return (
    <div className="mt-6 flex flex-wrap items-center gap-3 border-t border-line pt-4">
      {state === "done" || state === "not_included" ? <button type="button" onClick={next} className={button}>Next step</button>
        : looked ? <button type="button" disabled={busy} onClick={done} className={button}>This is right</button> : null}
      {canWait && state === "to_do" && <button type="button" disabled={busy} onClick={later} className={quiet}>Do this later</button>}
      {!canWait && !looked && state === "to_do" && <p className="text-sm text-muted">The next step opens once this one is saved. You can also open any step above or below.</p>}
    </div>
  );
}
