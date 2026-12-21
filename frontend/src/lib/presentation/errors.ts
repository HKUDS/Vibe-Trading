import i18n from "@/i18n";

/** Show only messages the UI owns. Server diagnostics may contain file paths or request bodies. */
export function userError(error: unknown, fallback: string, knownMessages: readonly string[] = []): string {
  const message = error instanceof Error ? error.message : typeof error === "string" ? error : "";
  if (message && knownMessages.includes(message)) return message;
  const common = [
    i18n.t("connection.requestTimeoutMutation"),
    i18n.t("connection.requestTimeout"),
    i18n.t("connection.requestFailed"),
    i18n.t("agent.authRequired"),
  ];
  if (message && common.includes(message)) return message;
  if (error instanceof Error) {
    if ("status" in error && (error.status === 401 || error.status === 403)) return i18n.t("agent.authRequired");
    if ("code" in error && error.code === "network_error") return i18n.t("connection.requestFailed");
  }
  return fallback;
}
