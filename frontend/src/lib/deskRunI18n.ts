export type ManifestTranslation = (
  key: string,
  options?: Record<string, string | number>,
) => string;

export const STATUS_TRANSLATION_KEYS = {
  waiting: "deskRun.status.waiting",
  running: "deskRun.status.running",
  done: "deskRun.status.done",
  failed: "deskRun.status.failed",
  blocked: "deskRun.status.blocked",
  retry: "deskRun.status.retry",
  cancelled: "deskRun.status.cancelled",
  pending: "deskRun.status.pending",
  completed: "deskRun.status.completed",
  unknown: "deskRun.status.unknown",
} as const;

const PRESET_WELCOME_KEYS: Record<string, string> = {
  investment_committee: "welcome.examples.investmentCommittee",
  quant_strategy_desk: "welcome.examples.quantStrategyDesk",
  value_investing_committee: "welcome.examples.valueCommittee",
};

export function localizeStatus(
  status: keyof typeof STATUS_TRANSLATION_KEYS,
  t: ManifestTranslation,
): string {
  return t(STATUS_TRANSLATION_KEYS[status]);
}

export function localizePreset(
  preset: string,
  t: ManifestTranslation,
): string {
  if (preset === "swarm") return t("desk.title");

  const humanized = preset
    .replace(/_/g, " ")
    .replace(/^\p{L}/u, (letter) => letter.toLocaleUpperCase());
  const welcomeKey = PRESET_WELCOME_KEYS[preset];
  const fallback = welcomeKey
    ? t(welcomeKey, { defaultValue: humanized })
    : humanized;

  return t(`deskRun.presets.${preset}`, { defaultValue: fallback });
}
