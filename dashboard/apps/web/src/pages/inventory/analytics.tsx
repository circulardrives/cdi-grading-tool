import { useQuery } from "@tanstack/react-query"
import { GradeChip, Note, PageSection } from "@/components/ui-cdi"
import { request } from "@/lib/api"
import type { Analytics } from "./inventory"

export function FleetAnalytics({ mock }: { mock: boolean }) {
  const { data, error } = useQuery({
    queryKey: ["history", "inventory", mock, "analytics"],
    queryFn: () =>
      request<Analytics>(`/api/v1/inventory/analytics?mock=${mock}`),
  })
  if (error) return <Note tone="bad">{error.message}</Note>
  if (!data) return <p>Loading trends…</p>
  const days = data.trend.slice(-30)
  const peak = Math.max(...days.map((d) => d.total), 1)
  return (
    <>
      <PageSection
        title="Drive checks over time"
        description={`${data.total.toLocaleString()} observations across all saved scans, including retests. Showing the last 30 active days.`}
      >
        <div className="flex gap-4 overflow-x-auto">
          {days.map((day) => (
            <div
              key={day.date}
              className="flex min-w-20 flex-1 flex-col items-center gap-1 tabular-nums"
            >
              <strong>{day.total}</strong>
              <div className="relative flex h-32 w-8 flex-col justify-end">
                <div
                  className="bg-primary"
                  style={{
                    height: `${((day.total - day.failed) * 100) / peak}%`,
                  }}
                />
                <div
                  className="bg-grade-f-solid"
                  style={{ height: `${(day.failed * 100) / peak}%` }}
                />
              </div>
              <span className="text-sm text-muted-foreground">{day.date}</span>
              <span className="text-grade-f-fg">{day.failed} failed</span>
            </div>
          ))}
        </div>
      </PageSection>
      <div className="grid gap-6 lg:grid-cols-2">
        <PageSection title="Grades">
          {Object.entries(data.grades).map(([grade, n]) => (
            <div
              className="mb-3 grid grid-cols-[11rem_1fr_3rem] items-center gap-2"
              key={grade}
            >
              <div>
                <GradeChip grade={grade} />
              </div>
              <meter
                className="w-full"
                value={n}
                max={Math.max(data.total, 1)}
              />
              <span className="text-right tabular-nums">{n}</span>
            </div>
          ))}
        </PageSection>
        <PageSection title="Failure reasons">
          {Object.entries(data.failures)
            .sort((a, b) => b[1] - a[1])
            .map(([name, n]) => (
              <div
                className="flex items-center justify-between gap-3 border-b py-2"
                key={name}
              >
                <span className="break-words">{name.replaceAll("_", " ")}</span>
                <strong>{n}</strong>
              </div>
            ))}
          {!Object.keys(data.failures).length && <p>No failures recorded.</p>}
        </PageSection>
      </div>
    </>
  )
}
