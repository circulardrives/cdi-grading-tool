import { expect, test } from "bun:test"
import { createHash } from "node:crypto"
import {
  comparisonDelta,
  editPayload,
  zplLabel,
  type InventoryRow,
} from "../src/pages/inventory/inventory"
import { inspectCertificate } from "../src/lib/certificate"
import {
  buildDriveRows,
  controllerOf,
  resultKind,
} from "../src/components/self-tests/self-test-format"

const first: InventoryRow = {
  serial: "DRV1",
  model: "Model A",
  grade: "B",
  score: 80,
  power_on_hours: 5040,
  defects: 0,
  wear: 3,
  pending: null,
  temperature: 30,
  media_errors: 0,
  scanned_at: "2026-12-21T00:00:00Z",
  scan_id: "s1",
  machine_id: null,
  device: "/dev/sda",
  profile: "abcdf",
  asset_tag: "123",
  disposition: "resale",
  workflow: "certified",
  note: "Intake",
  operator: "Ada",
  location: "A4",
  updated_at: null,
  ambiguous: false,
}

function form(fields: Record<string, string>) {
  const data = new FormData()
  for (const [name, value] of Object.entries(fields)) data.set(name, value)
  return data
}

test("one edit can clear existing values without copying unchanged metadata", () => {
  const patch = editPayload(
    [first],
    form({
      note: "",
      operator: "  Sam ",
      asset_tag: "123",
      disposition: "hold",
    }),
    false
  )
  expect(patch).toEqual({
    serials: ["DRV1"],
    operator: "Sam",
    mock: false,
    note: null,
    disposition: "hold",
  })
})

test("batch edits preserve blanks and never assign one tag to multiple drives", () => {
  const patch = editPayload(
    [first, { ...first, serial: "DRV2" }],
    form({
      location: "",
      operator: "Sam",
      asset_tag: "123",
      workflow: "testing",
    }),
    true
  )
  expect(patch).toEqual({
    serials: ["DRV1", "DRV2"],
    operator: "Sam",
    mock: true,
    workflow: "testing",
  })
})

test("empty selection, ambiguous serials, missing operators and no-op writes are rejected", () => {
  const data = form({ operator: "Sam", note: "Intake" })
  expect(() => editPayload([], data, false)).toThrow()
  expect(() =>
    editPayload([{ ...first, ambiguous: true }], data, false)
  ).toThrow()
  expect(() => editPayload([first], form({ operator: "  " }), false)).toThrow()
  expect(() => editPayload([first], data, false)).toThrow()
})

test("a missing metric stays missing, even when the other value is zero", () => {
  expect(comparisonDelta(0, null)).toBe("—")
  expect(comparisonDelta(null, 4)).toBe("—")
  expect(comparisonDelta(4, 0)).toBe("-4")
  expect(comparisonDelta(0, 4)).toBe("+4")
  expect(comparisonDelta(0, 0)).toBe("0")
})

test("ZPL hex-escapes printer commands in arbitrary user or drive text", () => {
  const label = zplLabel({ ...first, serial: "a^XZ~JA\n", asset_tag: "_00^XA" })
  expect(label.split("^XA")).toHaveLength(2)
  expect(label.split("^XZ")).toHaveLength(2)
  expect(label).not.toContain("~JA")
  expect(label).toContain("^FDLA,_61_5E_58_5A_7E_4A_41_0A^FS")
  expect(label).toContain("_5F_30_30_5E_58_41")
})

test("certificate QR hashes the exact JSON download and rejects a different scan", async () => {
  const json =
    JSON.stringify(
      {
        signature: "example",
        payload: {
          schema: "cdi-health/scan/v1",
          scan: { id: "s1", grades: { B: 1 } },
        },
      },
      null,
      2
    ) + "\n"
  const blob = new Blob([json])
  const issued = await inspectCertificate("s1", blob)
  expect(issued.blob).toBe(blob)
  expect(issued.digest).toBe(createHash("sha256").update(json).digest("hex"))
  await expect(inspectCertificate("s2", blob)).rejects.toThrow("match")
  await expect(inspectCertificate("s1", new Blob(["{}"]))).rejects.toThrow(
    "match"
  )
})

test("SMART and NVMe rows require whole targets and explicit live support", () => {
  for (const path of [
    "/dev/sda2",
    "/dev/nvme1n1p1",
    "/dev/sd",
    "/dev/sdA",
    "/dev/bus/0",
    "",
  ])
    expect(controllerOf(path)).toBeNull()
  const { rows } = buildDriveRows(
    [
      { device: "/dev/sda", supported: true },
      { device: "/dev/sdb", supported: false },
      { device: "/dev/sdc" },
      { device: "/dev/sdd", supported: true, error: "unavailable" },
      { device: "/dev/sda1", supported: true },
      { device: "/dev/nvme0", supported: true },
    ],
    [
      { dut: "/dev/sda", serial_number: "A" },
      { dut: "/dev/sdaa", serial_number: "B" },
      { dut: "/dev/nvme0n1", serial_number: "C" },
    ]
  )
  expect(
    rows.filter((row) => !row.unavailable).map((row) => row.serial)
  ).toEqual(["C", "A"])
  expect(
    rows.find((row) => row.device === "/dev/sdaa")?.unavailable
  ).toBeTruthy()
  expect(rows.some((row) => row.device === "/dev/sda1")).toBe(false)
  expect(resultKind({ result_code: 7 })).toBe("failed")
})

test("shared RAID paths cannot select an arbitrary drive for a test", () => {
  const statuses = [{ device: "/dev/sda", supported: true }]
  expect(
    buildDriveRows(statuses, [{ dut: "/dev/sda", transport: "megaraid,1" }])
      .rows[0].unavailable
  ).toBeTruthy()
  expect(
    buildDriveRows(statuses, [{ dut: "/dev/sda" }, { dut: "/dev/sda" }]).rows[0]
      .unavailable
  ).toBeTruthy()
})
