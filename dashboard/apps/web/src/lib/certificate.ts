import type { HistorySummary } from "./types"

/** Display an issued certificate without implying client-side verification.
 * Hash and download exactly the same bytes, even across repeat issuances. */
export async function inspectCertificate(scanId: string, blob: Blob) {
  const bytes = await blob.arrayBuffer()
  const document = JSON.parse(new TextDecoder().decode(bytes))
  const payload = document?.payload
  if (
    !document?.signature ||
    payload?.schema !== "cdi-health/scan/v1" ||
    payload?.scan?.id !== scanId ||
    !payload.scan.grades ||
    payload.scan.mock
  ) {
    throw new Error("Could not match the certificate to this scan.")
  }
  const digest = globalThis.crypto?.subtle
    ? Array.from(
        new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
        (byte) => byte.toString(16).padStart(2, "0")
      ).join("")
    : null
  return {
    blob,
    digest,
    scan: payload.scan as HistorySummary,
    station: String(payload.station),
    issued_by: String(payload.issued_by),
    issued_at: String(payload.issued_at),
  }
}
