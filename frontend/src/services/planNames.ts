/** To follow "comes with": which plans have something can change at any time. */
export function planNames(names: string[]) {
  if (names.length === 0) return "no plan at the moment";
  if (names.length === 1) return `the ${names[0]} plan`;
  return `the ${names.slice(0, -1).join(", ")} and ${names.at(-1)} plans`;
}
