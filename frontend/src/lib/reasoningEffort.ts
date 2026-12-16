import type { LLMProviderOption, LLMSettings } from "./api";

// i18n key for each reasoning effort level; a level missing here has no label.
export const EFFORT_LABEL_KEYS = {
  none: "settings.reasoningEffortNone",
  minimal: "settings.reasoningEffortMinimal",
  ultra: "settings.reasoningEffortUltra",
  persistent: "settings.reasoningEffortPersistent",
  low: "settings.reasoningEffortLow",
  medium: "settings.reasoningEffortMedium",
  high: "settings.reasoningEffortHigh",
  xhigh: "settings.reasoningEffortXhigh",
  max: "settings.reasoningEffortMax",
} as const;

export function effortLabelKey(level: string) {
  return EFFORT_LABEL_KEYS[level as keyof typeof EFFORT_LABEL_KEYS];
}

export function allowedEfforts(
  settings: LLMSettings | null | undefined, provider: LLMProviderOption | undefined,
  model: string, baseUrl?: string,
) {
  const fallback = provider?.reasoning_efforts ?? [];
  if (!provider) return fallback;
  const rule = settings?.effort_rules?.[provider.name];
  if (!rule || !rule.prefixes.some(prefix => model.trim().toLowerCase().startsWith(prefix))) return fallback;
  const savedUrl = settings?.provider === provider.name ? settings.base_url : settings?.saved_base_urls?.[provider.name];
  try {
    const host = new URL((baseUrl ?? savedUrl) || provider.default_base_url).hostname;
    if (rule.hosts.length && !rule.hosts.includes(host)) return fallback;
  } catch {
    return fallback;
  }
  return rule.levels;
}
