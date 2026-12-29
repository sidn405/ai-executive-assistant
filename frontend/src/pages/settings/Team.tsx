import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { Field, FormError, SaveBar, Select, textButton } from "../../components/Form";
import { Loading, ReadOnlyNote } from "../../components/Status";
import { accountKey } from "../../hooks/useAccount";
import { useBusiness } from "../../hooks/useBusiness";
import { type Team as Found } from "../../services/api";
import { planNames } from "../../services/planNames";
import { quiet } from "../customers/Customers";

type Person = Found["people"][number];
type Role = Person["role"];

const roles: { value: Role; label: string }[] = [
  { value: "member", label: "Member" }, { value: "admin", label: "Admin" }, { value: "owner", label: "Owner" },
];
const day = new Intl.DateTimeFormat("en-US", { month: "long", day: "numeric" });

export function Team() {
  const { api, key, business } = useBusiness();
  const team = useQuery({ queryKey: [...key, "team"], queryFn: () => api.get<Found>("/team"), enabled: business.role !== "member" });
  const owner = business.role === "owner";
  if (business.role === "member") return <ReadOnlyNote only="Only an owner or admin can see who belongs to this business." />;
  if (!team.data) return <Loading error={team.error} retry={team.refetch} />;
  const { people, invitations, can_invite, plans } = team.data;
  const owners = people.filter((p) => p.role === "owner").length;
  return (
    <>
      {!owner && <ReadOnlyNote only="Only an owner can invite, change or remove people." />}
      {!can_invite && (
        <p className="mb-6 rounded-lg border border-line bg-surface p-4 text-muted">
          Inviting colleagues comes with {planNames(plans)}.{people.length > owners && " Until then, only owners can open this business."}
          {owner && <> <Link to="/billing" className="text-accent underline">See plans</Link></>}
        </p>
      )}
      <h2 className="mb-3 font-medium">People</h2>
      <ul className="rounded-lg border border-line bg-surface px-5 py-1">
        {people.map((p) => <Row key={p.user_id} person={p} owner={owner} last={p.role === "owner" && owners === 1} mayPromote={can_invite} />)}
      </ul>
      <dl className="mt-4 space-y-1 text-sm text-muted">
        <div><dt className="inline font-medium">Owner:</dt> <dd className="inline">everything, including the plan, approvals and this page.</dd></div>
        <div><dt className="inline font-medium">Admin:</dt> <dd className="inline">customers, calls, quotes, settings and the rest, but not what only an owner may do.</dd></div>
        <div><dt className="inline font-medium">Member:</dt> <dd className="inline">chatting with the assistant, and seeing the business’s services, hours and details. Not customers or calls.</dd></div>
      </dl>
      {invitations.length > 0 && (
        <>
          <h2 className="mt-8 mb-3 font-medium">Waiting for an answer</h2>
          <ul className="rounded-lg border border-line bg-surface px-5 py-1">
            {invitations.map((i) => <Waiting key={i.id} invitation={i} owner={owner} mayInvite={can_invite} />)}
          </ul>
        </>
      )}
      {owner && can_invite && <Invite />}
    </>
  );
}

function useChange<T>(change: (given: T) => Promise<unknown>) {
  const { key } = useBusiness();
  const client = useQueryClient();
  return useMutation({ mutationFn: change, onSuccess: () => client.invalidateQueries({ queryKey: [...key, "team"] }) });
}

function Row({ person, owner, last, mayPromote }: { person: Person; owner: boolean; last: boolean; mayPromote: boolean }) {
  const { api } = useBusiness();
  const client = useQueryClient();
  const [asking, setAsking] = useState<"remove" | Role>();
  const path = `/team/${person.user_id}`;
  const change = useChange(async (what: "remove" | Role) => {
    await (what === "remove" ? api.delete(path) : api.patch(path, { role: what }));
    setAsking(undefined);
    if (person.you) await client.invalidateQueries({ queryKey: accountKey });
  });
  const name = person.you ? "you" : person.full_name;
  return (
    <li className="border-b border-line py-3 last:border-0">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className="min-w-0">
          <p className="break-words">{person.full_name}{person.you && " (you)"}</p>
          <p className="text-sm break-all text-muted">{person.email}</p>
        </div>
        {!owner || last ? <span className="text-muted capitalize">{person.role}</span> : (
          <div className="flex items-center gap-4">
            <select aria-label={`Role of ${person.full_name}`} value={person.role} disabled={change.isPending}
              onChange={(event) => { change.reset(); setAsking(event.target.value as Role); }}
              className="min-h-11 rounded-md border border-line bg-canvas px-2">
              {roles.filter((r) => r.value !== "owner" || mayPromote || person.role === "owner").map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
            </select>
            <button type="button" className={textButton} aria-label={`Remove ${person.full_name}`} onClick={() => { change.reset(); setAsking("remove"); }}>Remove</button>
          </div>
        )}
      </div>
      <FormError error={change.error} />
      {asking && (
        <div role="group" aria-label={`Change ${person.full_name}`} className="mt-3">
          <p className="mb-3 text-sm">
            {asking === "remove" ? `This takes away access for ${name} at once, on every device. Work already done stays, and so do calendars and other services ${person.you ? "you" : "they"} connected.`
              : asking === "owner" ? `This lets ${name} do everything you can, including changing the plan and removing you.`
              : `This makes ${name} ${asking === "admin" ? "an admin" : "a member"}, at once.`}
          </p>
          <div className="flex flex-wrap items-center gap-3">
            <button type="button" className={quiet} disabled={change.isPending} onClick={() => change.mutate(asking)}>
              {asking === "remove" ? "Take away access" : "Change role"}
            </button>
            <button type="button" className={textButton} onClick={() => setAsking(undefined)}>Go back</button>
          </div>
        </div>
      )}
    </li>
  );
}

function Waiting({ invitation: i, owner, mayInvite }: { invitation: Found["invitations"][number]; owner: boolean; mayInvite: boolean }) {
  const { api } = useBusiness();
  const again = useChange(() => api.post("/team/invitations", { email: i.email, role: i.role }));
  const takeBack = useChange(() => api.delete(`/team/invitations/${i.id}`));
  return (
    <li className="border-b border-line py-3 last:border-0">
      <div className="flex flex-wrap items-center justify-between gap-x-4">
        <div className="min-w-0">
          <p className="break-all">{i.email}</p>
          <p className="text-sm text-muted">{i.role === "admin" ? "Admin" : "Member"}. {i.expired ? "The link has expired." : `The link works until ${day.format(new Date(i.expires_at))}.`}</p>
        </div>
        {owner && (
          <div className="flex gap-4">
            {mayInvite && <button type="button" className={textButton} disabled={again.isPending} aria-label={`Send again to ${i.email}`} onClick={() => again.mutate(undefined)}>{again.isSuccess ? "Sent" : "Send again"}</button>}
            <button type="button" className={textButton} disabled={takeBack.isPending} aria-label={`Take back the invitation to ${i.email}`} onClick={() => takeBack.mutate(undefined)}>Take back</button>
          </div>
        )}
      </div>
      <FormError error={again.error ?? takeBack.error} />
    </li>
  );
}

function Invite() {
  const { api } = useBusiness();
  const invite = useChange((body: { email: string; role: string }) => api.post("/team/invitations", body));
  return (
    <section aria-labelledby="invite" className="mt-8">
      <h2 id="invite" className="mb-3 font-medium">Invite someone</h2>
      <form className="rounded-lg border border-line bg-surface p-5" onSubmit={(event) => {
        event.preventDefault();
        const form = event.currentTarget;
        const found = new FormData(form);
        invite.mutate({ email: String(found.get("email")), role: String(found.get("role")) }, { onSuccess: () => form.reset() });
      }}>
        <Field label="Their email address" name="email" type="email" autoComplete="off" hint="We’ll email them a link that works for 7 days." />
        <Select label="Role" name="role" defaultValue="member" options={roles.filter((r) => r.value !== "owner")} />
        <FormError error={invite.error} />
        <SaveBar pending={invite.isPending} saved={false}>Send invitation</SaveBar>
        <p role="status" className="mt-2 text-sm text-good">{invite.isSuccess && `Invitation sent to ${invite.variables.email}.`}</p>
      </form>
    </section>
  );
}
