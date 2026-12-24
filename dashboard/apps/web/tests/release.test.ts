import { expect, test } from "bun:test"
import { historicalDrive } from "../src/lib/drive-history"
import {
  latestResult,
  buildDriveRows,
} from "../src/components/self-tests/self-test-format"
import {
  formatCertification,
  hasConflictingGrades,
} from "../src/lib/health-badges"
import { requireLiveMode, writeStoredMockData } from "../src/lib/mock-mode"

test("a pending hardware action checks Demo mode at dispatch", () => {
  Object.assign(globalThis, { __CDI_DEMO__: false })
  const pending = () => requireLiveMode()
  expect(pending).not.toThrow()
  writeStoredMockData(true)
  try {
    expect(pending).toThrow("Demo mode")
  } finally {
    writeStoredMockData(false)
  }
  expect(pending).not.toThrow()
})

test("a report needs a matching drive and ambiguous serials need a matching slot", () => {
  const one = { serial_number: "A", dut: "/dev/sda" }
  const two = { serial_number: "A", dut: "/dev/sdb" }
  expect(historicalDrive([one], "B", one.dut)).toBeUndefined()
  expect(historicalDrive([one], "A", two.dut)).toBe(one)
  expect(historicalDrive([one, two], "A", "/dev/sdc")).toBeUndefined()
  expect(historicalDrive([one, two], "A", two.dut)).toBe(two)
  expect(
    historicalDrive([{ serial_number: "Not Reported" }], "Not Reported")
  ).toBeUndefined()
})

test("a previous pass cannot fill in an unknown result", () => {
  const recent_results = [{ result_code: 0 }]
  expect(latestResult({ status: "result_unknown", recent_results })).toBeNull()
  expect(latestResult({ recent_results })).toEqual(recent_results[0])
  const { rows } = buildDriveRows(
    [{ device: "/dev/nvme0", error: "unreadable" }],
    []
  )
  expect(rows[0].unavailable).toBeTruthy()
})

test("ungraded and advisory remain distinct from failed", () => {
  expect(
    formatCertification({ grading_status: "UNGRADED", is_certified: true })
  ).toBe("Ungraded")
  expect(
    formatCertification({ certification: "Advisory", is_certified: false })
  ).toBe("Advisory")
  expect(formatCertification({ certification: "false" })).toBe("No")
})

test("conflicting legacy grades are visible without flagging ungraded records", () => {
  expect(hasConflictingGrades({ health_grade: "F", cdi_grade: "C" })).toBe(true)
  expect(
    hasConflictingGrades({ is_certified: false, cdi_certified: true })
  ).toBe(true)
  expect(
    hasConflictingGrades({ health_grade: "UNGRADED", cdi_grade: "U" })
  ).toBe(false)
})
