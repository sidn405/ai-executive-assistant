import type { Section } from "../navigation";

export function NotBuiltYet({ section }: { section: Section }) {
  return (
    <div className="max-w-2xl">
      <h1 className="text-2xl font-semibold">{section.label}</h1>
      <p className="mt-2 text-muted">Not built yet. Planned for phase {section.phase}.</p>
    </div>
  );
}
