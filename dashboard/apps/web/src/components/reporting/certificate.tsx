import { useMutation } from "@tanstack/react-query"
import { QRCodeSVG } from "qrcode.react"
import { Button } from "@workspace/ui/components/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@workspace/ui/components/dialog"
import { useMockDataSettings } from "@/components/mock-data-provider"
import { Note } from "@/components/ui-cdi"
import { fetchFile, saveBlob } from "@/lib/api"
import { formatExactTime } from "@/lib/report-utils"
import { inspectCertificate } from "@/lib/certificate"

export function Certificate({ scanId }: { scanId: string }) {
  const { useMockData } = useMockDataSettings()
  const mutation = useMutation({
    mutationFn: async () => {
      const blob = await fetchFile(
        `history/${encodeURIComponent(scanId)}/certificate`
      )
      return inspectCertificate(scanId, blob)
    },
    retry: false,
  })
  if (useMockData) return null
  const data = mutation.data
  return (
    <>
      <Button
        variant="outline"
        onClick={() => mutation.mutate()}
        disabled={mutation.isPending}
      >
        {mutation.isPending
          ? "Requesting certificate…"
          : "Issue signed certificate"}
      </Button>
      {mutation.error && (
        <Note tone="warn">
          {mutation.error.message} You can still view the saved scan and create
          a report.
        </Note>
      )}
      {data && (
        <Dialog
          open
          onOpenChange={(open) => {
            if (!open) mutation.reset()
          }}
        >
          <DialogContent
            data-certificate=""
            className="max-h-[90vh] overflow-auto"
          >
            <style>{`@media print {
          body > *:not([data-certificate]), [data-certificate] button { display:none !important }
          [data-certificate] { display:block !important; position: static !important; transform:none !important; translate:none !important; max-height:none !important; max-width:none !important; overflow:visible !important; box-shadow:none !important }
        }`}</style>
            <DialogHeader>
              <DialogTitle>CDI Health grading certificate</DialogTitle>
              <DialogDescription>
                Keep the signed JSON file with this summary. Verify the
                signature with the station’s trusted public key.
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-1">
              <p>Station · {data.station}</p>
              <p>
                Issued by {data.issued_by} · {formatExactTime(data.issued_at)}
              </p>
              <p>
                Scan · <span className="font-mono break-all">{scanId}</span>
              </p>
              <p>
                Scanned {formatExactTime(data.scan.scanned_at)} ·{" "}
                {data.scan.device_count} drives
              </p>
              <p>
                {Object.entries(data.scan.grades)
                  .map(([grade, n]) => `${grade} (${n})`)
                  .join(" · ")}
              </p>
            </div>
            {data.digest ? (
              <div>
                <QRCodeSVG
                  marginSize={4}
                  size={164}
                  value={`sha256:${data.digest}`}
                />
                <p>SHA-256 of the downloaded JSON</p>
                <p className="font-mono break-all">{data.digest}</p>
              </div>
            ) : (
              <Note tone="info">
                Open the dashboard over HTTPS or localhost to print a QR
                checksum.
              </Note>
            )}
            <DialogFooter className="print:hidden">
              <Button
                variant="outline"
                disabled={!data.digest}
                onClick={() => window.print()}
              >
                Print summary
              </Button>
              <Button
                onClick={() =>
                  saveBlob(data.blob, `${scanId}-certificate.json`)
                }
              >
                Download signed JSON
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </>
  )
}
