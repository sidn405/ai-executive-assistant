import type { ReactNode } from "react";
import { Link } from "react-router";

/** Shows our own legal text: headings, lists, tables, bold and links to other pages of the site. Nothing else is
    understood, and anything else is shown as it was typed. */
export function Written({ text }: { text: string }) {
  return <div className="mt-8 space-y-4">{text.trim().split(/\n{2,}/).map((block, i) => <Block key={i} text={block} />)}</div>;
}

function Block({ text }: { text: string }) {
  if (text.startsWith("## ")) return <h2 className="pt-4 text-xl font-semibold">{text.slice(3)}</h2>;
  const lines = text.split("\n");
  if (lines.every((l) => l.startsWith("- "))) {
    return <ul className="list-disc space-y-2 pl-5">{lines.map((l) => <li key={l}>{inline(l.slice(2))}</li>)}</ul>;
  }
  if (lines.length > 2 && lines.every((l) => l.startsWith("|"))) {
    const [head = [], , ...rows] = lines.map((l) => l.slice(1, -1).split("|").map((cell) => cell.trim()));
    return (
      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead><tr>{head.map((cell) => <th key={cell} scope="col" className="border-b border-line py-2 pr-4 font-medium">{cell}</th>)}</tr></thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row[0]} className="align-top">{row.map((cell, i) => <td key={i} className="border-b border-line py-2 pr-4">{inline(cell)}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  return <p>{inline(text)}</p>;
}

function inline(text: string): ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*|\[[^\]]+\]\(\/[a-z]*\))/).map((part, i) => {
    if (part.startsWith("**") && part.length > 4) return <strong key={i} className="font-medium">{part.slice(2, -2)}</strong>;
    const link = /^\[(.+)\]\((\/[a-z]*)\)$/.exec(part);
    return link ? <Link key={i} to={link[2] ?? "/"} className="text-accent underline">{link[1]}</Link> : part;
  });
}
