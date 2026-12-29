import { Check, Moon, Sun } from "lucide-react";
import { Link } from "react-router";
import calendarDark from "../assets/home/calendar-dark.webp";
import calendarLight from "../assets/home/calendar-light.webp";
import quoteDark from "../assets/home/quote-dark.webp";
import quoteLight from "../assets/home/quote-light.webp";
import { SiteLinks } from "../components/SiteLinks";
import { Loading } from "../components/Status";
import { useSite } from "../hooks/useSite";
import { useTheme } from "../hooks/useTheme";
import { formatCents } from "../services/money";
import { productName } from "../services/site";

// Everything said here must be built and true for a new business. Not yet: text messages, reading an inbox,
// outbound calls. No reviews, customer counts or savings: there are none to report.

const primary = "inline-flex min-h-11 items-center justify-center rounded-md bg-accent px-5 font-medium text-surface hover:bg-accent-strong";
const wide = "mx-auto max-w-6xl px-4 sm:px-8";
const number = (n: number) => n.toLocaleString("en-US");

export function Home() {
  const [theme, toggleTheme] = useTheme();
  const dark = theme === "dark";
  return (
    <>
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:z-10 focus:bg-surface focus:p-3">Skip to content</a>
      <div className="menu-panel bg-surface">
        <header className={`${wide} flex flex-wrap items-center justify-between gap-x-6 py-3`}>
          <span className="font-semibold">{productName}</span>
          <nav aria-label="Main" className="flex items-center gap-x-5 text-sm font-medium">
            <a href="#prices" className="hidden min-h-11 items-center hover:text-accent sm:flex">Prices</a>
            <Link to="/login" className="flex min-h-11 items-center hover:text-accent">Sign in</Link>
            <button type="button" onClick={toggleTheme} className="grid size-11 place-items-center rounded-md text-muted hover:text-ink"
              aria-label={dark ? "Use light theme" : "Use dark theme"}>
              {dark ? <Sun size={18} /> : <Moon size={18} />}
            </button>
          </nav>
        </header>
        <div className={`${wide} grid items-center gap-12 pt-10 pb-16 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)] lg:gap-16 lg:pt-16 lg:pb-24`}>
          <div>
            <h1 className="text-4xl leading-[1.1] font-semibold tracking-tight text-balance sm:text-5xl">Your calls get answered while you’re working.</h1>
            <p className="mt-5 max-w-xl text-lg text-muted">
              {productName} is an AI receptionist for small businesses. It answers every day of the year from the prices and hours you’ve saved, takes messages, and holds appointments for you to approve.
            </p>
            <div className="mt-8 flex flex-wrap items-center gap-x-6 gap-y-3">
              <Link to="/register" className={primary}>Create an account</Link>
              <a href="#prices" className="flex min-h-11 items-center font-medium text-accent underline underline-offset-4">See prices</a>
            </div>
          </div>
          <ExampleCall />
        </div>
      </div>

      <main id="main">
        <section aria-labelledby="start" className={`${wide} py-16 lg:py-24`}>
          <h2 id="start" className="text-3xl font-semibold tracking-tight">Getting started</h2>
          <ol className="mt-8 grid gap-8 md:grid-cols-3 md:gap-10">
            <Step n={1} title="Save what you know">Add your services, prices, hours and common questions. Try the assistant in a practice chat before any customer hears it.</Step>
            <Step n={2} title="Keep your number">We connect a number for your assistant. Your phone company forwards your calls to it, so customers still dial the number they have.</Step>
            <Step n={3} title="Decide what matters">Read every call, answer messages, and approve or decline each appointment and quote it prepares.</Step>
          </ol>
        </section>

        <section aria-labelledby="after" className="border-y border-line bg-surface">
          <div className={`${wide} py-16 lg:py-24`}>
            <h2 id="after" className="max-w-2xl text-3xl font-semibold tracking-tight text-balance">After the call, the work is already written down</h2>
            <p className="mt-3 max-w-2xl text-muted">These are screens from the app, showing a made-up cleaning company.</p>
            <Shown title="Appointments wait for your yes" image={dark ? calendarDark : calendarLight} height={646}
              alt="The Calendar page, with a standard home clean held for approval beside Approve and Decline buttons.">
              It offers only times you’re free, from your hours and the length of the job. A time it holds isn’t booked until you approve it.
            </Shown>
            <Shown flip title="Quotes and invoices from your own prices" image={dark ? quoteDark : quoteLight} height={886}
              alt="A quote for a made-up customer, with each line and its total.">
              Turn a request into a numbered quote, then an invoice, with your logo and color. Any price that differs from your list is marked for you to check.
            </Shown>
            <dl className="mt-16 grid gap-x-10 gap-y-8 sm:grid-cols-2 lg:grid-cols-3">
              <Also term="Call summaries">What each caller wanted, by email, with the whole conversation in your dashboard.</Also>
              <Also term="Customers and leads">New callers are added to your list, with their calls, notes and quotes together.</Also>
              <Also term="Tasks and reminders">A callback a customer asked for becomes a task, with one email reminder when you set a time.</Also>
              <Also term="Morning briefing">The day’s appointments, tasks and open decisions, at the top of your dashboard.</Also>
              <Also term="Email to customers">Write to a customer from your records. Confirmations and reminders send themselves only if you turn that on.</Also>
              <Also term="Your own line in">Call from your phone, enter your PIN, and ask about your day.</Also>
            </dl>
          </div>
        </section>

        <section aria-labelledby="limits" className={`${wide} grid gap-8 py-16 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)] lg:gap-16 lg:py-24`}>
          <h2 id="limits" className="text-3xl font-semibold tracking-tight text-balance">It knows what it doesn’t know</h2>
          <ul className="space-y-5">
            <Rule title="It doesn’t guess a price.">If you haven’t saved one, it says it will check with you and takes the caller’s details.</Rule>
            <Rule title="It says it’s an AI.">Every call opens that way, and it never claims to be a person.</Rule>
            <Rule title="It can’t commit you.">Appointments and quotes it prepares always need your approval. No setting turns that off.</Rule>
            <Rule title="Calls aren’t recorded.">You get a written transcript, kept only as long as you choose.</Rule>
          </ul>
        </section>

        <Prices />
      </main>

      <footer className="border-t border-line">
        <div className={`${wide} flex flex-wrap items-center justify-between gap-x-6 gap-y-2 py-6 text-sm text-muted`}>
          <span>{productName}</span>
          <SiteLinks />
          <span className="flex gap-6">
            <Link to="/login" className="flex min-h-11 items-center hover:text-accent">Sign in</Link>
            <Link to="/register" className="flex min-h-11 items-center hover:text-accent">Create an account</Link>
          </span>
        </div>
      </footer>
    </>
  );
}

const example: { who: "Caller" | "Assistant"; words: string }[] = [
  { who: "Assistant", words: "Thanks for calling Bright Harbor Cleaning. This is Robin, an AI assistant. How can I help?" },
  { who: "Caller", words: "How much is a standard home clean?" },
  { who: "Assistant", words: "It’s $120 and takes about two hours. Would you like me to hold a time?" },
  { who: "Caller", words: "Thursday morning. And what would my office cost?" },
  { who: "Assistant", words: "I’m holding Thursday at 10 for the owner to approve. I don’t have a price for offices, so I’ll ask them to send you a quote." },
];

function ExampleCall() {
  return (
    <figure className="rounded-lg border border-line bg-canvas p-5 sm:p-6">
      <figcaption className="border-b border-line pb-3 text-sm text-muted">Example call to a made-up business</figcaption>
      <dl className="mt-4 space-y-4">
        {example.map(({ who, words }) => (
          <div key={words}>
            <dt className={`text-sm font-medium ${who === "Assistant" ? "text-accent" : "text-muted"}`}>{who}</dt>
            <dd className="mt-0.5">{words}</dd>
          </div>
        ))}
      </dl>
    </figure>
  );
}

function Step({ n, title, children }: { n: number; title: string; children: string }) {
  return (
    <li className="border-t-2 border-accent pt-4">
      <h3 className="text-lg font-medium"><span className="text-accent tabular-nums">{n}.</span> {title}</h3>
      <p className="mt-2 text-muted">{children}</p>
    </li>
  );
}

function Shown({ title, image, height, alt, flip, children }: { title: string; image: string; height: number; alt: string; flip?: boolean; children: string }) {
  return (
    <div className={`mt-12 grid items-center gap-6 lg:gap-12 ${flip ? "lg:grid-cols-[minmax(0,1.7fr)_minmax(0,1fr)]" : "lg:grid-cols-[minmax(0,1fr)_minmax(0,1.7fr)]"}`}>
      <div className={flip ? "lg:order-2" : ""}>
        <h3 className="text-xl font-medium text-balance">{title}</h3>
        <p className="mt-2 text-muted">{children}</p>
      </div>
      <img src={image} alt={alt} width={1456} height={height} loading="lazy" className="h-auto w-full rounded-lg border border-line" />
    </div>
  );
}

function Also({ term, children }: { term: string; children: string }) {
  return <div><dt className="font-medium">{term}</dt><dd className="mt-1 text-muted">{children}</dd></div>;
}

function Rule({ title, children }: { title: string; children: string }) {
  return (
    <li className="flex gap-3">
      <Check size={20} aria-hidden className="mt-0.5 shrink-0 text-good" />
      <p><strong className="font-medium">{title}</strong> <span className="text-muted">{children}</span></p>
    </li>
  );
}

const notLive = "We’re still testing. You can create an account and look around, but plans can’t be bought with a real card yet.";

function Prices() {
  const site = useSite();
  return (
    <section id="prices" aria-labelledby="prices-title" className="border-t border-line bg-surface">
      <div className={`${wide} py-16 lg:py-24`}>
        <h2 id="prices-title" className="text-3xl font-semibold tracking-tight">Prices</h2>
        <p className="mt-3 mb-8 max-w-2xl text-muted">Paid monthly, in US dollars. You choose a plan after creating your account, and can change or cancel it at any time. It renews each month until you cancel. <Link to="/refunds" className="text-accent underline">Refunds and cancelling</Link></p>
        {site.data && site.data.payments !== "live" && <p className="mb-6 w-fit rounded-md border border-warn px-3 py-1.5 text-sm text-warn">{notLive}</p>}
        {!site.data ? <Loading error={site.error} retry={site.refetch} /> : (
          <ul className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {site.data.plans.map((p) => (
              <li key={p.key} className="flex flex-col rounded-lg border border-line bg-canvas p-5">
                <h3 className="font-medium">{p.name}</h3>
                <p className="mt-2 mb-4"><span className="text-3xl font-semibold tabular-nums">{formatCents(p.price_cents)}</span> <span className="text-sm text-muted">a month</span></p>
                <ul className="space-y-2 text-sm">
                  <li>{p.call_minutes ? `${number(p.call_minutes)} minutes of answered calls` : "No phone answering"}</li>
                  {p.extra_minute_cents !== null && <li>{formatCents(p.extra_minute_cents)} for each extra minute, with a limit you can set</li>}
                  <li>{number(p.chats)} chats with your assistant</li>
                  {p.colleagues && <li>Invite colleagues, each with their own sign-in</li>}
                  {p.newsletter_emails > 0 && <li>Newsletters and flyers: {number(p.newsletter_emails)} emails a month</li>}
                  {p.automations && <li>Automations that email, add tasks and prepare documents for you</li>}
                  {p.supplies && <li>Supply lists and recurring orders, each approved by you</li>}
                  {p.outbound_calls && <li>Calls to customers who agreed to them, each approved by you</li>}
                  {p.quickbooks && <li>Invoices copied to your QuickBooks</li>}
                  {p.zapier && <li>Zapier, to connect other apps you use</li>}
                  {p.more_businesses && <li>Add more businesses, each on its own plan</li>}
                </ul>
              </li>
            ))}
          </ul>
        )}
        <p className="mt-6 max-w-2xl text-muted">Every plan has the calendar, customers, quotes, invoices, tasks and email.</p>
        <Link to="/register" className={`${primary} mt-8`}>Create an account</Link>
      </div>
    </section>
  );
}
