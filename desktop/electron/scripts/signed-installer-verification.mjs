const SHA256_HEX = /^[a-f0-9]{64}$/u;

export function signatureInspectionCommand() {
  return [
    "$signature = Get-AuthenticodeSignature -LiteralPath $env:VIBE_SIGNED_ARTIFACT_PATH",
    "if ($signature.Status -ne 'Valid') {",
    '  throw "Artifact signature is $($signature.Status): $($signature.StatusMessage)"',
    "}",
    "if ($null -eq $signature.TimeStamperCertificate) {",
    '  throw "Artifact signature is missing an RFC-3161 timestamp counter-signature"',
    "}",
    "if ($null -eq $signature.SignerCertificate) {",
    '  throw "Artifact signature is missing its signer certificate"',
    "}",
    "$certificateHasher = [System.Security.Cryptography.SHA256]::Create()",
    "try {",
    "  $certificateFingerprint = ([System.BitConverter]::ToString($certificateHasher.ComputeHash($signature.SignerCertificate.RawData))).Replace('-', '').ToLowerInvariant()",
    "} finally { $certificateHasher.Dispose() }",
    "@{ signerSubject = $signature.SignerCertificate.Subject; certificateSha256 = $certificateFingerprint; timeStamperSubject = $signature.TimeStamperCertificate.Subject } | ConvertTo-Json -Compress",
  ].join("\n");
}

export function normalizeCertificatePins(pins = []) {
  if (!Array.isArray(pins)) {
    throw new Error("Configured publisher certificate pins must be an array");
  }
  return pins.map((value) => {
    if (typeof value !== "string") {
      throw new Error("Every configured publisher certificate pin must be a SHA-256 hex string");
    }
    const normalized = value.replaceAll(":", "").trim().toLowerCase();
    if (!SHA256_HEX.test(normalized)) {
      throw new Error(`Malformed publisher certificate SHA-256 pin: ${value}`);
    }
    return normalized;
  });
}

export function parseSignatureInspection(stdout, artifactName) {
  let parsed;
  try {
    parsed = JSON.parse(String(stdout).replace(/^\uFEFF/u, "").trim());
  } catch (error) {
    throw new Error(`Authenticode inspection for ${artifactName} returned invalid JSON: ${error.message}`);
  }
  if (!parsed || typeof parsed !== "object") {
    throw new Error(`Authenticode inspection for ${artifactName} returned an invalid payload`);
  }
  if (typeof parsed.signerSubject !== "string" || !parsed.signerSubject.trim()) {
    throw new Error(`Authenticode inspection for ${artifactName} is missing the signer certificate subject`);
  }
  if (typeof parsed.timeStamperSubject !== "string" || !parsed.timeStamperSubject.trim()) {
    throw new Error(`Authenticode inspection for ${artifactName} is missing an RFC-3161 timestamp counter-signature`);
  }
  const certificateSha256 = typeof parsed.certificateSha256 === "string"
    ? parsed.certificateSha256.replaceAll(":", "").trim().toLowerCase()
    : "";
  if (!SHA256_HEX.test(certificateSha256)) {
    throw new Error(`Authenticode inspection for ${artifactName} did not return a signer certificate SHA-256`);
  }
  return {
    signerSubject: parsed.signerSubject.trim(),
    certificateSha256,
    timeStamperSubject: parsed.timeStamperSubject.trim(),
  };
}

export function assertPublisherPin(inspection, pins, artifactName) {
  if (!Array.isArray(pins) || pins.length === 0) return null;
  const certificateSha256 = typeof inspection?.certificateSha256 === "string"
    ? inspection.certificateSha256.replaceAll(":", "").trim().toLowerCase()
    : "";
  if (!SHA256_HEX.test(certificateSha256)) {
    throw new Error(`${artifactName}: signer certificate SHA-256 is missing or malformed`);
  }
  if (!pins.includes(certificateSha256)) {
    throw new Error(
      `${artifactName}: publisher certificate SHA-256 is not in configured pins (got ${certificateSha256})`,
    );
  }
  return certificateSha256;
}
