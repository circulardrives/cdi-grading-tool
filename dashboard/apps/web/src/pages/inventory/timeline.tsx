import { useState } from "react"
import { useInfiniteQuery } from "@tanstack/react-query"
import { Link } from "react-router-dom"
import { ArrowLeftIcon } from "lucide-react"
import { Button } from "@workspace/ui/components/button"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@workspace/ui/components/table"
import {
  GradeChip,
  Note,
  PageIntro,
  PageSection,
  useBenchNames,
} from "@/components/ui-cdi"
import { request } from "@/lib/api"
import { formatExactTime } from "@/lib/report-utils"
import { comparisonDelta, selectClass, type InventoryRow } from "./inventory"
import { InventoryActions } from "./inventory-actions"

const metrics = [
  ["score", "Health score"],
  ["power_on_hours", "Powered on (h)"],
  ["defects", "Defects"],
  ["pending", "Pending sectors"],
  ["media_errors", "Media errors"],
  ["wear", "Writes used (%)"],
  ["temperature", "Temperature (°C)"],
] as const

function Compare({ rows }: { rows: InventoryRow[] }) {
  // Identify both snapshots by ID so a background scan cannot move a selection.
  const [beforeId, setBefore] = useState(rows[1].scan_id)
  const [afterId, setAfter] = useState(rows[0].scan_id)
  const before = rows.find((row) => row.scan_id === beforeId)
  const after = rows.find((row) => row.scan_id === afterId)
  return (
    <PageSection
      title="Before and after"
      description="Changes are calculated from the two saved scans. A dash means a reading was unavailable."
    >
      <div className="mb-4 grid gap-3 sm:grid-cols-2">
        {["Before", "After"].map((label, i) => (
          <label key={label} className="grid min-w-0 gap-1 font-semibold">
            {label}
            <select
              className={selectClass}
              value={i ? afterId : beforeId}
              onChange={(e) => (i ? setAfter : setBefore)(e.target.value)}
            >
              <option disabled value="">
                Choose a scan
              </option>
              {rows.map((row) => (
                <option key={row.scan_id} value={row.scan_id}>
                  {formatExactTime(row.scanned_at)} · {row.device} ·{" "}
                  {row.scan_id.slice(-6)}
                </option>
              ))}
            </select>
          </label>
        ))}
      </div>
      {!before || !after ? (
        <Note tone="warn">
          A selected scan was removed. Choose another scan.
        </Note>
      ) : rows.indexOf(before) <= rows.indexOf(after) ? (
        <Note tone="warn">Choose an earlier scan for “Before”.</Note>
      ) : (
        <>
          {before.profile !== after.profile && (
            <Note tone="warn">
              These scans used different grading profiles. Scores and grades may
              not be comparable.
            </Note>
          )}
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Reading</TableHead>
                <TableHead>Before</TableHead>
                <TableHead>After</TableHead>
                <TableHead>Change</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow>
                <TableCell>Grade</TableCell>
                <TableCell>
                  <GradeChip grade={before.grade} />
                </TableCell>
                <TableCell>
                  <GradeChip grade={after.grade} />
                </TableCell>
                <TableCell>
                  {before.grade === after.grade ? "Unchanged" : "Changed"}
                </TableCell>
              </TableRow>
              {metrics.map(([key, label]) => (
                <TableRow className="tabular-nums" key={key}>
                  <TableCell>{label}</TableCell>
                  <TableCell>{before[key] ?? "—"}</TableCell>
                  <TableCell>{after[key] ?? "—"}</TableCell>
                  <TableCell>
                    {comparisonDelta(before[key], after[key])}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </>
      )}
    </PageSection>
  )
}

export function Timeline({
  serial,
  mock,
  back,
}: {
  serial: string
  mock: boolean
  back: string
}) {
  const benchName = useBenchNames()
  const query = useInfiniteQuery({
    queryKey: ["history", "inventory", mock, "timeline", serial],
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      request<InventoryRow[]>(
        `/api/v1/inventory/timeline?${new URLSearchParams({ serial, mock: String(mock), offset: String(pageParam), limit: "100" })}`
      ),
    getNextPageParam: (last, _, offset) =>
      last.length === 100 ? offset + 100 : undefined,
    retry: false,
  })
  const rows = query.data?.pages.flat() ?? []
  const latest = rows[0]
  const ambiguous = rows.some((row) => row.ambiguous)
  return (
    <>
      <PageIntro
        actions={
          latest && !ambiguous && !query.isError ? (
            <InventoryActions rows={[latest]} mock={mock} />
          ) : null
        }
      >
        <Button variant="quiet" asChild>
          <Link to={back}>
            <ArrowLeftIcon />
            All inventory
          </Link>
        </Button>
      </PageIntro>
      {query.isPending && <p>Loading history…</p>}
      {query.error && <Note tone="bad">{query.error.message}</Note>}
      {query.isSuccess && !latest && (
        <Note tone="warn">
          No saved scans for this serial in the current mode.
        </Note>
      )}
      {latest && (
        <>
          <PageSection title={serial} description={latest.model}>
            {ambiguous ? (
              <Note tone="warn">
                More than one drive may have this serial. Check the original
                scans. Comparisons, edits and label printing are disabled.
              </Note>
            ) : (
              <>
                <dl className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-6">
                  {[
                    ["Asset tag", latest.asset_tag],
                    ["Location", latest.location],
                    ["Workflow", latest.workflow],
                    ["Disposition", latest.disposition],
                    ["Last operator", latest.operator],
                    [
                      "Updated",
                      latest.updated_at && formatExactTime(latest.updated_at),
                    ],
                  ].map(([key, value]) => (
                    <div key={key}>
                      <dt className="text-sm text-muted-foreground">{key}</dt>
                      <dd className="font-semibold break-all">
                        {value || "—"}
                      </dd>
                    </div>
                  ))}
                </dl>
                {latest.note && (
                  <p className="mt-4 break-words whitespace-pre-wrap">
                    {latest.note}
                  </p>
                )}
              </>
            )}
          </PageSection>
          <PageSection
            title="Scan timeline"
            description="Newest first. Select a date to open the original scan."
            flush
            className="overflow-hidden"
          >
            <Table>
              <TableHeader>
                <TableRow>
                  {[
                    "Scanned",
                    "Bench",
                    "Slot",
                    "Grade",
                    "Profile",
                    "Score",
                    "Hours",
                    "Defects",
                  ].map((label) => (
                    <TableHead key={label}>{label}</TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.map((row, index) => (
                  <TableRow
                    key={`${row.scan_id}-${row.device}-${index}`}
                    className="tabular-nums"
                  >
                    <TableCell>
                      <Link
                        className="text-link underline"
                        to={`/reports/history/${encodeURIComponent(row.scan_id)}`}
                      >
                        {formatExactTime(row.scanned_at)}
                      </Link>
                    </TableCell>
                    <TableCell>
                      {benchName(
                        row.machine_id,
                        row.machine_id ?? "This bench"
                      )}
                    </TableCell>
                    <TableCell>{row.device}</TableCell>
                    <TableCell>
                      <GradeChip grade={row.grade} />
                    </TableCell>
                    <TableCell>{row.profile ?? "—"}</TableCell>
                    <TableCell>{row.score ?? "—"}</TableCell>
                    <TableCell>{row.power_on_hours ?? "—"}</TableCell>
                    <TableCell>{row.defects ?? "—"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            {query.hasNextPage && (
              <Button
                className="m-4"
                variant="outline"
                disabled={query.isFetching}
                onClick={() => void query.fetchNextPage()}
              >
                Load older scans
              </Button>
            )}
          </PageSection>
          {!ambiguous && rows.length > 1 && <Compare rows={rows} />}
        </>
      )}
    </>
  )
}
