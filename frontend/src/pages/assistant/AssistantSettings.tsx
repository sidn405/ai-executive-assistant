import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Field, FormError, SaveBar, Select, TextArea } from "../../components/Form";
import { Loading, ReadOnlyNote } from "../../components/Status";
import { VoiceSamples } from "../../components/VoiceSamples";
import { useBusiness } from "../../hooks/useBusiness";
import type { Assistant, AssistantChanges } from "../../services/api";

export const personalities: { value: Assistant["personality"]; label: string }[] = [
  { value: "professional", label: "Professional: courteous, clear and efficient" },
  { value: "friendly", label: "Friendly: warm and upbeat" },
  { value: "formal", label: "Formal: polite, no slang or first names" },
  { value: "conversational", label: "Conversational: natural and relaxed" },
];
const languages: { value: Assistant["language"]; label: string }[] = [
  { value: "en-US", label: "English" },
  { value: "es-US", label: "Spanish" },
];
const accents: Record<Assistant["language"], { value: string; label: string }[]> = {
  "en-US": [
    { value: "american", label: "American" }, { value: "british", label: "British" },
    { value: "australian", label: "Australian" }, { value: "indian", label: "Indian" },
  ],
  "es-US": [
    { value: "mexican", label: "Mexican" }, { value: "caribbean", label: "Caribbean" },
    { value: "castilian", label: "Castilian" },
  ],
};
const speeds = [
  { value: "0.85", label: "Slower" }, { value: "1", label: "Normal" }, { value: "1.15", label: "Faster" },
];
const heading = "mt-8 mb-4 font-medium";

export function AssistantSettings() {
  const { api, key, canEdit } = useBusiness();
  const queryClient = useQueryClient();
  const queryKey = [...key, "assistant"];
  const assistant = useQuery({
    queryKey,
    queryFn: () => api.get<Assistant>("/assistant"),
    // A refresh in the background would replace the version that the open form was based on.
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const save = useMutation({
    mutationFn: (changes: AssistantChanges) => api.patch<Assistant>("/assistant", changes),
    onSuccess: (saved) => { queryClient.setQueryData(queryKey, saved); },
  });
  if (!assistant.data) return <Loading error={assistant.error} retry={assistant.refetch} />;
  return (
    <>
      {!canEdit && <ReadOnlyNote />}
      <SettingsForm key={assistant.data.version} data={assistant.data} canEdit={canEdit} save={save} />
    </>
  );
}

interface FormProps {
  data: Assistant;
  canEdit: boolean;
  save: {
    mutate: (changes: AssistantChanges) => void; reset: () => void;
    isPending: boolean; isSuccess: boolean; error: Error | null;
  };
}

function SettingsForm({ data, canEdit, save }: FormProps) {
  const [language, setLanguage] = useState(data.language);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const value = (name: string) => String(form.get(name) ?? "");
    save.mutate({
      version: data.version,
      name: value("name"),
      personality: value("personality") as Assistant["personality"],
      language,
      communication_style: value("communication_style"),
      greeting: value("greeting"),
      difficult_customer_instructions: value("difficult_customer_instructions"),
      intake_questions: value("intake_questions").split("\n").map((q) => q.trim()).filter(Boolean),
      voice_gender: value("voice_gender") as Assistant["voice_gender"],
      voice_accent: (value("voice_accent") || null) as Assistant["voice_accent"],
      speaking_rate: Number(value("speaking_rate")),
    });
  }

  const rate = String(data.speaking_rate);
  return (
    <form onSubmit={submit} onChange={() => { if (save.isSuccess) save.reset(); }}>
      <figure className="mb-8 rounded-lg border border-line bg-surface p-5">
        <figcaption className="mb-2 text-sm text-muted">What customers get first</figcaption>
        <blockquote className="text-lg break-words whitespace-pre-line">{data.opening}</blockquote>
        {canEdit && <p className="mt-3 text-sm text-muted">Updates when you save. It always says that this is an AI.</p>}
      </figure>
      <fieldset disabled={!canEdit}>
        <Field label="Assistant’s name" name="name" maxLength={50} defaultValue={data.name} />
        <Select label="Language" name="language" value={language} options={languages}
          onChange={(event) => setLanguage(event.target.value as Assistant["language"])} />
        <TextArea label="Greeting" name="greeting" maxLength={500} defaultValue={data.greeting ?? ""}
          hint="{business} and {assistant} are replaced with the names. Write it in the language chosen above, or leave it blank for a standard one." />

        <h2 className={heading}>Manner</h2>
        <Select label="Personality" name="personality" defaultValue={data.personality} options={personalities} />
        <TextArea label="Communication style" name="communication_style" defaultValue={data.communication_style ?? ""}
          hint="For example: keep answers to two sentences" />
        <TextArea label="With difficult customers" name="difficult_customer_instructions" defaultValue={data.difficult_customer_instructions ?? ""}
          hint="For example: apologize once, then offer a call back from the owner" />

        <h2 className={heading}>Questions for callers</h2>
        <TextArea label="Questions to ask" name="intake_questions" defaultValue={data.intake_questions.join("\n")}
          hint="Up to 10, one per line. The assistant asks the ones that apply, one at a time, and doesn’t insist." />

        <h2 className={heading}>Voice</h2>
        <p className="-mt-3 mb-4 text-sm text-muted">On calls, US English with an American accent or no preference uses the female or male voice you choose. Other accents, Spanish and the speed aren’t available on calls yet: those calls use Twilio’s standard voice for the language, at its usual speed.</p>
        <VoiceSamples />
        <div className="grid gap-x-4 sm:grid-cols-3">
          <Select label="Voice" name="voice_gender" defaultValue={data.voice_gender}
            options={[{ value: "female", label: "Female" }, { value: "male", label: "Male" }]} />
          {/* The key clears an accent that the other language doesn't have. */}
          <Select key={language} label="Accent" name="voice_accent" defaultValue={language === data.language ? data.voice_accent ?? "" : ""}
            options={[{ value: "", label: "No preference" }, ...accents[language]]} />
          <Select label="Speed" name="speaking_rate" defaultValue={rate}
            options={speeds.some((s) => s.value === rate) ? speeds : [...speeds, { value: rate, label: `${rate}×` }]} />
        </div>
      </fieldset>
      <FormError error={save.error} />
      {canEdit && <SaveBar pending={save.isPending} saved={save.isSuccess} />}
    </form>
  );
}
