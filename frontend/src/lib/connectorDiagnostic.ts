import type { TFunction } from "i18next";

export function connectorDiagnostic(errorCode: string | null | undefined, t: TFunction): string {
  switch (errorCode) {
    case "openalgo_mode_unconfirmed": return t("runtime.openalgoModeUnconfirmed");
    case "credentials_missing": return t("runtime.diagnosticCredentialsMissing");
    case "credentials_partial": return t("runtime.diagnosticCredentialsPartial");
    case "credentials_conflict": return t("runtime.diagnosticCredentialsConflict");
    case "sdk_missing": return t("runtime.diagnosticSdkMissing");
    case "authentication_failed": return t("runtime.diagnosticAuthenticationFailed");
    case "network_unreachable": return t("runtime.diagnosticNetworkUnreachable");
    default: return t("runtime.diagnosticBrokerError");
  }
}
