import { useState } from "react"
import { Link, Navigate, useSearchParams } from "react-router-dom"
import { useQuery } from "@tanstack/react-query"
import { ClipboardListIcon, DownloadIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@workspace/ui/components/button"
import { Input } from "@workspace/ui/components/input"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@workspace/ui/components/table"
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@workspace/ui/components/tabs"
import { useMockDataSettings } from "@/components/mock-data-provider"
import {
  GradeChip,
  Note,
  PageIntro,
  Card,
  EmptyState,
} from "@/components/ui-cdi"
import { downloadFile, request } from "@/lib/api"
import { formatExactTime } from "@/lib/report-utils"
import { FleetAnalytics } from "./analytics"
import { InventoryActions } from "./inventory-actions"
import {
  dispositions,
  workflows,
  selectClass,
  type InventoryRow,
} from "./inventory"
import { Timeline } from "./timeline"

const PAGE_SIZE = 50

function InventoryTable({ mock }: { mock: boolean }) {
  const [params, setParams] = useSearchParams()
  const offset = Math.max(
    0,
    Number.parseInt(params.get("offset") ?? "0", 10) || 0
  )
  const q = params.get("q") ?? ""
  const workflow = params.get("workflow") ?? ""
  const disposition = params.get("disposition") ?? ""
  const [checked, setChecked] = useState<string[]>([])
  const filters = new URLSearchParams({ mock: String(mock), q })
  if (workflow) filters.set("workflow", workflow)
  if (disposition) filters.set("disposition", disposition)
  const result = useQuery({
    queryKey: [
      "history",
      "inventory",
      mock,
      "list",
      filters.toString(),
      offset,
    ],
    queryFn: () =>
      request<InventoryRow[]>(
        `/api/v1/inventory?${filters}&limit=${PAGE_SIZE + 1}&offset=${offset}`
      ),
    retry: false,
  })
  const rows = (result.data ?? []).slice(0, PAGE_SIZE)
  const editable = rows.filter((row) => !row.ambiguous)
  const selected = editable.filter((row) => checked.includes(row.serial))
  const href = (serial: string) => {
    const next = new URLSearchParams(params)
    next.set("serial", serial)
    return `/inventory?${next}`
  }
  const change = (field: string, value: string) => {
    const next = new URLSearchParams(params)
    next.delete("offset")
    if (value) next.set(field, value)
    else next.delete(field)
    setParams(next)
  }
  // Resolve one barcode submission. Remove the transient flag so Back
  // returns to the filtered results instead of reopening the timeline.
  if (params.has("lookup") && !result.isPending) {
    const next = new URLSearchParams(params)
    next.delete("lookup")
    const exact = rows.filter((row) => row.serial === q || row.asset_tag === q)
    if (exact.length === 1) next.set("serial", exact[0].serial)
    return <Navigate replace to={`/inventory?${next}`} />
  }
  return (
    <div className="flex flex-col gap-4">
      <PageIntro
        actions={
          <Button
            variant="outline"
            disabled={!rows.length}
            onClick={() =>
              void downloadFile(
                `inventory/export?${filters}`,
                "inventory.csv"
              ).catch((error: Error) => toast.error(error.message))
            }
          >
            <DownloadIcon />
            Export CSV
          </Button>
        }
      >
        Latest saved scan per serial across all benches. Drives without a serial
        appear only in scans and trends.
      </PageIntro>
      <div className="flex flex-wrap items-end gap-3">
        <form
          className="flex min-w-0 flex-1 basis-72 gap-2"
          onSubmit={(e) => {
            e.preventDefault()
            const value = String(
              new FormData(e.currentTarget).get("q") ?? ""
            ).trim()
            if (!value) return change("q", "")
            const search = new URLSearchParams(params)
            search.delete("offset")
            search.set("q", value)
            search.set("lookup", "1")
            setParams(search)
          }}
        >
          <Input
            name="q"
            maxLength={256}
            defaultValue={q}
            placeholder="Scan a barcode or search serial, asset, location or model"
            aria-label="Search inventory"
            type="search"
          />
          <Button type="submit" variant="outline">
            Search
          </Button>
        </form>
        {(["workflow", "disposition"] as const).map((key) => (
          <select
            key={key}
            aria-label={key}
            className={selectClass}
            value={params.get(key) ?? ""}
            onChange={(e) => change(key, e.target.value)}
          >
            <option value="">
              {key === "workflow" ? "All workflow states" : "All dispositions"}
            </option>
            {(key === "workflow" ? workflows : dispositions).map((v) => (
              <option key={v} value={v}>
                {v}
              </option>
            ))}
          </select>
        ))}
        {params.size > 0 && (
          <Button variant="quiet" onClick={() => setParams({})}>
            Reset
          </Button>
        )}
      </div>
      {result.isPending && <p>Loading inventory…</p>}
      {result.error && (
        <Note tone="bad">Couldn’t load inventory. {result.error.message}</Note>
      )}
      {result.isSuccess && !rows.length && (
        <EmptyState
          icon={<ClipboardListIcon />}
          title="No matching drives"
          description="Scan a bench or reset your filters."
        />
      )}
      {!!rows.length && (
        <>
          <Card className="overflow-hidden">
            <div className="flex flex-wrap items-center gap-3 p-4">
              <strong className="mr-auto">
                {selected.length
                  ? `${selected.length} selected`
                  : `Drives ${offset + 1}–${offset + rows.length}`}
              </strong>
              <InventoryActions
                mock={mock}
                rows={result.error ? [] : selected}
                onSaved={() => setChecked([])}
              />
            </div>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>
                    <input
                      type="checkbox"
                      className="size-5"
                      aria-label="Select editable drives on this page"
                      checked={
                        !!editable.length && selected.length === editable.length
                      }
                      disabled={!editable.length}
                      onChange={(e) =>
                        setChecked(
                          e.target.checked
                            ? editable.map((row) => row.serial)
                            : []
                        )
                      }
                    />
                  </TableHead>
                  {[
                    "Serial / model",
                    "Grade",
                    "Asset tag",
                    "Location",
                    "Workflow",
                    "Disposition",
                    "Operator",
                    "Scanned",
                  ].map((label) => (
                    <TableHead key={label}>{label}</TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.map((row) => {
                  const active = !row.ambiguous && checked.includes(row.serial)
                  return (
                    <TableRow
                      data-state={active ? "selected" : undefined}
                      key={row.serial}
                    >
                      <TableCell>
                        <input
                          className="size-5"
                          type="checkbox"
                          aria-label={`Select ${row.serial}`}
                          disabled={row.ambiguous}
                          checked={active}
                          onChange={(e) =>
                            setChecked(
                              e.target.checked
                                ? [...checked, row.serial]
                                : checked.filter((id) => id !== row.serial)
                            )
                          }
                        />
                      </TableCell>
                      <TableCell>
                        <Link
                          className="font-mono text-link underline"
                          to={href(row.serial)}
                        >
                          {row.serial}
                        </Link>
                        <div className="text-sm text-muted-foreground">
                          {row.model}
                        </div>
                        {row.ambiguous && <strong>Ambiguous serial</strong>}
                      </TableCell>
                      <TableCell>
                        <GradeChip grade={row.grade} />
                      </TableCell>
                      <TableCell>{row.asset_tag || "—"}</TableCell>
                      <TableCell>{row.location || "—"}</TableCell>
                      <TableCell>{row.workflow || "—"}</TableCell>
                      <TableCell>{row.disposition || "—"}</TableCell>
                      <TableCell>{row.operator || "—"}</TableCell>
                      <TableCell>{formatExactTime(row.scanned_at)}</TableCell>
                    </TableRow>
                  )
                })}
              </TableBody>
            </Table>
          </Card>
        </>
      )}
      {(offset > 0 || (result.data?.length ?? 0) > PAGE_SIZE) && (
        <div className="flex justify-end gap-3">
          <Button
            variant="outline"
            disabled={!offset}
            onClick={() =>
              change("offset", String(Math.max(0, offset - PAGE_SIZE)))
            }
          >
            Previous
          </Button>
          <Button
            variant="outline"
            disabled={(result.data?.length ?? 0) <= PAGE_SIZE}
            onClick={() => change("offset", String(offset + PAGE_SIZE))}
          >
            Next
          </Button>
        </div>
      )}
    </div>
  )
}

export default function InventoryPage() {
  const { useMockData: mock } = useMockDataSettings()
  const [params] = useSearchParams()
  const serial = params.get("serial")
  const back = new URLSearchParams(params)
  back.delete("serial")
  if (serial)
    return (
      <Timeline
        key={`${mock}-${serial}`}
        serial={serial}
        mock={mock}
        back={`/inventory?${back}`}
      />
    )
  return (
    <Tabs defaultValue="inventory" className="gap-5">
      <TabsList>
        <TabsTrigger value="inventory">Drive records</TabsTrigger>
        <TabsTrigger value="trends">Trends</TabsTrigger>
      </TabsList>
      <TabsContent value="inventory">
        <InventoryTable key={`${mock}-${params}`} mock={mock} />
      </TabsContent>
      <TabsContent value="trends" className="flex flex-col gap-6">
        <FleetAnalytics mock={mock} />
      </TabsContent>
    </Tabs>
  )
}
