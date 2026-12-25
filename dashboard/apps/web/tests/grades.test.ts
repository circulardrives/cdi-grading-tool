import { expect, test } from "bun:test"
import {
  countByGrade,
  gradeOf,
  gradeReason,
} from "../src/components/ui-cdi/grade"
import { formatGradeLabel, formatHealthLabel } from "../src/lib/health-badges"

test("a saved final grade takes precedence over legacy health and defect grades", () => {
  const capped = {
    health_grade: "A",
    defect_grade: "A",
    age_cap_grade: "B",
    final_grade: "B",
    drive_class: "enterprise",
    power_on_hours: 24500,
  }
  expect(gradeOf(capped)).toBe("B")
  expect(formatGradeLabel(capped)).toBe("B")
  expect(formatHealthLabel(capped)).toBe("B")
  const reason = gradeReason(capped)
  expect(reason).toContain("Defect grade A")
  expect(reason).toContain("24,500")
  expect(reason).toContain("Age cap B")
  // Custom thresholds are not part of every saved record.
  expect(reason).not.toContain("40,000")
})

test("grade totals include mixed scans, legacy grades and ungraded results", () => {
  const drives = [
    { final_grade: "A" },
    { health_grade: "A" },
    { final_grade: "B", defect_grade: "A", age_cap_grade: "B" },
    { grading_status: "UNGRADED", health_grade: "A" },
  ]
  expect(countByGrade(drives)).toEqual({
    A: 2,
    B: 1,
    C: 0,
    D: 0,
    F: 0,
    UNGRADED: 1,
  })
})
