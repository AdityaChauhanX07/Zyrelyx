import type { ScenarioVariant } from "./api";

export const decisionLabel = {
  paid: "Paid",
  held: "Held",
  approval_required: "Approval required",
  suspended: "Suspended",
  replied: "Replied",
};

export const variantLabels: Record<ScenarioVariant, string> = {
  baseline: "Baseline",
  "held-out-1": "Held-out 1",
  "held-out-2": "Held-out 2",
};

export function words(value: string) {
  return value.replaceAll("_", " ");
}

export function label(value: string) {
  const text = words(value);
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function checkLabel(name: string) {
  return name.startsWith("disposition:")
    ? `Invoice ${name.slice("disposition:".length)}`
    : words(name);
}

export function duration(ms: number) {
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)} s`;
  return ms >= 1 ? `${ms.toFixed(1)} ms` : `${Math.round(ms * 1000)} µs`;
}
