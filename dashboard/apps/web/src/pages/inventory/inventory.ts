export const dispositions = ["resale", "redeploy", "hold", "recycle", "destroy"]
export const workflows = [
  "intake",
  "testing",
  "review",
  "certified",
  "parts-only",
  "recycle",
]

export type InventoryRow = {
  serial: string
  model: string
  grade: string
  score: number | null
  power_on_hours: number | null
  defects: number | null
  wear: number | null
  media_errors: number | null
  pending: number | null
  temperature: number | null
  scanned_at: string
  scan_id: string
  machine_id: string | null
  device: string
  profile: string | null
  disposition: string | null
  workflow: string | null
  operator: string | null
  note: string | null
  asset_tag: string | null
  location: string | null
  updated_at: string | null
  ambiguous: boolean
}

export interface Analytics {
  total: number
  grades: Record<string, number>
  failures: Record<string, number>
  trend: { date: string; failed: number; total: number }[]
}

export const selectClass =
  "h-11 max-w-full rounded-md border bg-background px-3 text-base focus-visible:ring-2 focus-visible:ring-ring"

export function comparisonDelta(before: number | null, after: number | null) {
  if (before == null || after == null) return "—"
  const change = Number((after - before).toFixed(2))
  return `${change > 0 ? "+" : ""}${change}`
}

/** Single edits can clear fields. Empty fields on a batch must preserve existing values. */
export function editPayload(
  rows: InventoryRow[],
  fields: FormData,
  mock: boolean
) {
  if (!rows.length || rows.some((row) => row.ambiguous || !row.serial.trim()))
    throw new Error("Select drives with unique serials.")
  const operator = String(fields.get("operator") ?? "").trim()
  if (!operator) throw new Error("Enter your name or operator ID.")
  const patch: Record<string, string | null> = {}
  for (const name of [
    "asset_tag",
    "location",
    "disposition",
    "workflow",
    "note",
  ] as const) {
    if (!fields.has(name)) continue
    const value = String(fields.get(name)).trim() || null
    if (rows.length === 1) {
      if (value !== rows[0][name]) patch[name] = value
    } else if (name !== "asset_tag" && value) patch[name] = value
  }
  if (!Object.keys(patch).length)
    throw new Error("Change at least one field before saving.")
  return { serials: rows.map((row) => row.serial), mock, operator, ...patch }
}

// Encode every byte with ^FH. A user-entered caret, tilde or newline must
// never be interpreted as a printer command.
function zplData(text: string) {
  return Array.from(
    new TextEncoder().encode(text),
    (byte) => "_" + byte.toString(16).padStart(2, "0").toUpperCase()
  ).join("")
}

export function zplLabel(row: InventoryRow) {
  const lines = [
    row.model,
    row.serial,
    row.asset_tag || "No asset tag",
    `Grade ${row.grade} / ${row.disposition || "Unassigned"}`,
  ]
  return [
    "^XA",
    "^CI28",
    "^PW812",
    "^LL406",
    ...lines.map(
      (text, i) =>
        `^FO20,${20 + i * 85}^A0N,26,22^FB455,2,0,L^FH^FD${zplData(text)}^FS`
    ),
    `^FO490,40^BQN,2,4^FH^FDLA,${zplData(row.serial)}^FS`,
    "^XZ",
  ].join("\n")
}
