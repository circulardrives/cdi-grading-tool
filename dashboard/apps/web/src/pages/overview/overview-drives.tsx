/** All drives in the selected scope, with an optional focused review list. */
import { useState, type MouseEvent } from "react"
import { Link, useNavigate } from "react-router-dom"

import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@workspace/ui/components/table"

import { GradeChip, PageSection } from "@/components/ui-cdi"
import { driveTitle } from "@/lib/drive-names"
import {
  slotOf,
  whyLines,
  type OverviewDrive,
} from "@/pages/overview/overview-data"

/** Rows shown before pointing at the full Drives list. */
const ROW_LIMIT = 50

function driveHref(drive: OverviewDrive): string | null {
  const serial = (drive.device.serial_number ?? "").trim()
  if (!serial) return null
  const params = new URLSearchParams({ serial })
  if (drive.machineId) params.set("bench", drive.machineId)
  return `/drives?${params.toString()}`
}

export function OverviewDrives({
  drives,
  review,
}: {
  drives: OverviewDrive[]
  review: OverviewDrive[]
}) {
  const navigate = useNavigate()
  const [reviewOnly, setReviewOnly] = useState(false)
  const [limit, setLimit] = useState(ROW_LIMIT)
  const rows = reviewOnly ? review : drives
  const shown = rows.slice(0, limit)

  const openRow = (event: MouseEvent, href: string | null) => {
    // Let the drive link (and text selection) handle themselves.
    if (!href || (event.target as HTMLElement).closest("a")) {
      return
    }
    if (window.getSelection()?.toString()) {
      return
    }
    navigate(href)
  }

  return (
    <PageSection
      id="overview-drives"
      title="Drives"
      actions={
        <div
          className="flex gap-1 rounded-xl bg-muted p-1"
          role="group"
          aria-label="Drives to show"
        >
          {[false, true].map((focused) => (
            <button
              type="button"
              key={String(focused)}
              aria-pressed={reviewOnly === focused}
              className="min-h-10 rounded-lg px-3 font-semibold text-muted-foreground hover:text-foreground aria-pressed:bg-card aria-pressed:text-foreground aria-pressed:shadow-sm"
              onClick={() => {
                setReviewOnly(focused)
                setLimit(ROW_LIMIT)
              }}
            >
              {focused
                ? `Worth a look (${review.length})`
                : `All (${drives.length})`}
            </button>
          ))}
        </div>
      }
      flush
    >
      {rows.length === 0 ? (
        <p className="px-6 pb-5 text-muted-foreground">
          No drives need review.
        </p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="pl-6">Final grade</TableHead>
              <TableHead>Drive</TableHead>
              <TableHead className="hidden lg:table-cell">Bench</TableHead>
              <TableHead className="pr-6">Grade details</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {shown.map((drive) => {
              const href = driveHref(drive)
              const title = driveTitle(drive.device)
              const serial = (drive.device.serial_number ?? "").trim()
              const slot = slotOf(drive.device)
              const { reason, note } = whyLines(drive)
              const benchSlot = slot
                ? `${drive.benchName} · ${slot}`
                : drive.benchName
              return (
                <TableRow
                  key={drive.key}
                  className={href ? "cursor-pointer" : undefined}
                  onClick={(event) => openRow(event, href)}
                >
                  <TableCell className="pl-6">
                    <GradeChip grade={drive.grade} />
                  </TableCell>
                  <TableCell className="whitespace-normal">
                    {href ? (
                      <Link
                        to={href}
                        className="font-semibold text-foreground underline-offset-4 outline-none hover:underline focus-visible:underline focus-visible:ring-3 focus-visible:ring-ring/40"
                      >
                        {title}
                      </Link>
                    ) : (
                      <span className="font-semibold">{title}</span>
                    )}{" "}
                    {serial ? (
                      <span className="font-mono text-sm whitespace-nowrap text-muted-foreground">
                        {serial}
                      </span>
                    ) : null}
                    {/* Narrow screens: bench and slot move under the drive. */}
                    <div className="text-[15px] text-muted-foreground lg:hidden">
                      {benchSlot}
                    </div>
                  </TableCell>
                  <TableCell className="hidden whitespace-nowrap lg:table-cell">
                    {drive.benchName}
                    {slot ? (
                      <span className="text-muted-foreground"> · {slot}</span>
                    ) : null}
                  </TableCell>
                  <TableCell className="min-w-[200px] pr-6 whitespace-normal">
                    {reason ? <div>{reason}</div> : null}
                    {note ? (
                      <div
                        className={
                          reason
                            ? "text-[15px] text-muted-foreground"
                            : undefined
                        }
                      >
                        Note: {note.charAt(0).toLowerCase() + note.slice(1)}
                      </div>
                    ) : null}
                    {!reason && !note ? (
                      <span className="text-muted-foreground">
                        {drive.grade === "A" &&
                        drive.device.defect_grade === "A" &&
                        drive.device.age_cap_grade === "A"
                          ? "Defect grade A. No age limit applied."
                          : drive.device.certification_rationale || "—"}
                      </span>
                    ) : null}
                  </TableCell>
                </TableRow>
              )
            })}
          </TableBody>
        </Table>
      )}
      {rows.length > shown.length ? (
        <div className="border-t px-6 py-3 text-[15px] text-muted-foreground">
          Showing {shown.length} of {rows.length} drives.{" "}
          <button
            type="button"
            className="font-semibold text-link hover:text-link-hover hover:underline"
            onClick={() => setLimit(limit + ROW_LIMIT)}
          >
            Show more
          </button>
        </div>
      ) : null}
    </PageSection>
  )
}
