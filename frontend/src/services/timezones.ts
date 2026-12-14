/** Time zones as select options, always including the current one. */
export function timezoneOptions(current: string) {
  const zones = new Set([...Intl.supportedValuesOf("timeZone"), current]);
  return [...zones].sort().map((value) => ({ value, label: value.replaceAll("_", " ") }));
}

export const localTimezone = () => Intl.DateTimeFormat().resolvedOptions().timeZone;
