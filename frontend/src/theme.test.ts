import { readFileSync } from "node:fs";
import { expect, test } from "vitest";

const css = readFileSync("src/index.css", "utf8");

/** The colours one rule sets. */
function colours(selector: string): Record<string, string> {
  const start = css.indexOf(`\n${selector} {`);
  if (start < 0) throw new Error(`No rule for ${selector}`);
  const rule = css.slice(start, css.indexOf("}", start));
  return Object.fromEntries([...rule.matchAll(/--([\w-]+): (#[0-9a-f]{6});/g)].map(([, name, hex]) => [name, hex]));
}

function luminance(hex: string) {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  }) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string) {
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (light + 0.05) / (dark + 0.05);
}

const light = colours(":root");
const dark = { ...light, ...colours('[data-theme="dark"]') };
const menu = colours(".menu-panel");
const themes = {
  light, dark,
  "light menu": { ...light, ...menu },
  "dark menu": { ...dark, ...menu, ...colours('[data-theme="dark"] .menu-panel') },
};

// 4.5 to 1 is WCAG AA for body text.
test.each(Object.entries(themes))("text is readable in the %s", (name, c) => {
  const words = name.endsWith("menu") ? ["ink", "muted", "accent", "bad"] : ["ink", "muted", "accent", "accent-strong", "good", "bad", "warn"];
  for (const text of words) {
    for (const ground of ["canvas", "surface"]) {
      expect(contrast(c[text] ?? "", c[ground] ?? ""), `${text} on ${ground}`).toBeGreaterThanOrEqual(4.5);
    }
  }
});
