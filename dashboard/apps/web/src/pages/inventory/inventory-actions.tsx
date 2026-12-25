import { useState } from "react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { QRCodeSVG } from "qrcode.react"
import { toast } from "sonner"
import { Button } from "@workspace/ui/components/button"
import { Input } from "@workspace/ui/components/input"
import { Textarea } from "@workspace/ui/components/textarea"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@workspace/ui/components/dialog"
import { request } from "@/lib/api"
import { readStoredMockData } from "@/lib/mock-mode"
import { Note } from "@/components/ui-cdi"
import {
  dispositions,
  editPayload,
  selectClass,
  workflows,
  zplLabel,
  type InventoryRow,
} from "./inventory"

type Props = { rows: InventoryRow[]; mock: boolean; onSaved?: () => void }

export function InventoryActions({ rows, mock, onSaved }: Props) {
  // Freeze the target list on open, so live updates cannot change who gets edited.
  const [edit, setEdit] = useState<InventoryRow[] | null>(null)
  const [labels, setLabels] = useState<InventoryRow[] | null>(null)
  const disabled = !rows.length || rows.some((row) => row.ambiguous)
  return (
    <>
      <Button
        variant="outline"
        disabled={disabled || mock}
        onClick={() => setLabels(rows)}
      >
        Print labels
      </Button>
      <Button disabled={disabled} onClick={() => setEdit(rows)}>
        Edit {rows.length > 1 ? `${rows.length} drives` : "inventory"}
      </Button>
      {edit && (
        <Editor
          rows={edit}
          mock={mock}
          onClose={() => setEdit(null)}
          onSaved={onSaved}
        />
      )}
      {labels && <LabelPreview rows={labels} onClose={() => setLabels(null)} />}
    </>
  )
}

function Editor({
  rows,
  mock,
  onClose,
  onSaved,
}: Props & { onClose: () => void }) {
  const client = useQueryClient()
  const single = rows.length === 1 ? rows[0] : null
  const mutation = useMutation({
    mutationFn: (form: FormData) => {
      if (readStoredMockData() !== mock)
        throw new Error("Demo mode changed. Reload the page.")
      return request<InventoryRow[]>("/api/v1/inventory", {
        method: "PATCH",
        body: JSON.stringify(editPayload(rows, form, mock)),
      })
    },
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["history", "inventory"] })
      toast.success("Inventory updated")
      onSaved?.()
      onClose()
    },
  })
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !mutation.isPending) onClose()
      }}
    >
      <DialogContent className="max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>
            {single ? `Edit ${single.serial}` : `Edit ${rows.length} drives`}
          </DialogTitle>
          <DialogDescription>
            {single
              ? "Clear a field to remove its value."
              : "Blank fields keep existing values. Entered values replace each selected drive’s data."}{" "}
            Disposition records a decision. It never erases a drive.
          </DialogDescription>
        </DialogHeader>
        {!single && (
          <details>
            <summary>Selected serials</summary>
            <div className="max-h-24 overflow-auto font-mono break-all">
              {rows.map((row) => row.serial).join(", ")}
            </div>
          </details>
        )}
        <form
          className="flex flex-col gap-4"
          onSubmit={(e) => {
            e.preventDefault()
            mutation.mutate(new FormData(e.currentTarget))
          }}
        >
          <label>
            Operator
            <Input
              required
              name="operator"
              placeholder="Your name or ID"
              maxLength={100}
            />
          </label>
          <div className="grid grid-cols-2 gap-3">
            {(["workflow", "disposition"] as const).map((key) => (
              <label key={key} className="grid gap-1 capitalize">
                {key}
                <select
                  name={key}
                  className={selectClass}
                  defaultValue={single?.[key] ?? ""}
                >
                  <option value="">
                    {single ? "Unassigned" : "Keep current"}
                  </option>
                  {(key === "workflow" ? workflows : dispositions).map((v) => (
                    <option key={v} value={v}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          {single && (
            <label>
              Asset tag
              <Input
                name="asset_tag"
                defaultValue={single.asset_tag ?? ""}
                maxLength={128}
              />
            </label>
          )}
          <label>
            Location
            <Input
              name="location"
              defaultValue={single?.location ?? ""}
              maxLength={200}
            />
          </label>
          <label>
            Note
            <Textarea
              name="note"
              defaultValue={single?.note ?? ""}
              maxLength={2000}
            />
          </label>
          {mutation.error && <Note tone="bad">{mutation.error.message}</Note>}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={mutation.isPending}
              onClick={onClose}
            >
              Cancel
            </Button>
            <Button type="submit" disabled={mutation.isPending}>
              {mutation.isPending ? "Saving…" : "Save changes"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

function downloadZpl(rows: InventoryRow[]) {
  const file = new Blob([rows.map(zplLabel).join("\n")], { type: "text/plain" })
  const link = document.createElement("a")
  link.href = URL.createObjectURL(file)
  link.download = "drive-labels.zpl"
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(link.href), 60000)
}

function LabelPreview({
  rows,
  onClose,
}: {
  rows: InventoryRow[]
  onClose: () => void
}) {
  const printable = rows.every(
    (row) => new TextEncoder().encode(row.serial).length <= 128
  )
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
    >
      <DialogContent
        className="max-h-[90vh] overflow-auto"
        data-print-labels=""
      >
        <DialogHeader className="print:hidden">
          <DialogTitle>Drive labels</DialogTitle>
          <DialogDescription>
            4 × 2 inches · QR contains only the drive serial. Use 203 dpi for
            ZPL.
          </DialogDescription>
        </DialogHeader>
        {!printable ? (
          <Note tone="warn">
            A serial exceeds the 128-byte label limit. Check your selection.
          </Note>
        ) : (
          <>
            <style>{`@media print {
          @page { size: 4in 2in; margin: 0 }
          body > *:not([data-print-labels]), [data-print-labels] > button { display:none !important }
          [data-print-labels] { display:block !important; position: static !important; transform:none !important; translate:none !important; max-height:none !important; width:100% !important; padding:0 !important; border:none !important; box-shadow:none !important; overflow:visible !important }
          [data-drive-label] + [data-drive-label] { break-before:page }
        }`}</style>
            {rows.map((row) => (
              <div
                key={row.serial}
                data-drive-label=""
                className="flex h-[2in] w-[4in] shrink-0 items-center justify-between gap-2 border bg-white px-3 text-sm text-black print:border-none"
              >
                <div className="min-w-0 break-all">
                  <strong>{row.asset_tag || row.model}</strong>
                  <p className="font-mono">{row.serial}</p>
                  <p>
                    Grade {row.grade} · {row.disposition || "Unassigned"}
                  </p>
                </div>
                <QRCodeSVG
                  className="shrink-0"
                  marginSize={4}
                  size={136}
                  value={row.serial}
                />
              </div>
            ))}
            <DialogFooter className="print:hidden">
              <Button variant="outline" onClick={() => downloadZpl(rows)}>
                Download ZPL
              </Button>
              <Button onClick={() => window.print()}>Print</Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}
