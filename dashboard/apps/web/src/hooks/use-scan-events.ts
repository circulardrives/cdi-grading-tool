import { useEffect } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { useMockDataSettings } from "@/components/mock-data-provider"
import { appConfig } from "@/lib/config"
import { queryKeys } from "@/lib/query-keys"
import { cancelQueuedTests } from "@/components/self-tests/start-queue"

/** Re-read snapshots after hot-plug without requesting a hardware scan. */
export function useScanEvents() {
  const client = useQueryClient()
  const { useMockData } = useMockDataSettings()
  useEffect(() => {
    if (__CDI_DEMO__ || useMockData || typeof EventSource === "undefined")
      return
    const events = new EventSource(`${appConfig.apiBaseUrl}/api/v1/events`)
    const refresh = (event: MessageEvent<string>) => {
      let machineId: string | null = null
      try {
        const message = JSON.parse(event.data)
        if (typeof message.machine_id === "string")
          machineId = message.machine_id
      } catch {
        return
      }
      if (event.type === "removed") cancelQueuedTests(machineId)
      for (const queryKey of [
        queryKeys.fleetDevices,
        queryKeys.machines,
        queryKeys.devices(machineId),
        queryKeys.selfTestStatus(machineId),
        ["history"],
      ]) {
        void client.invalidateQueries({ queryKey })
      }
    }
    events.addEventListener("disposition.changed", () => {
      void client.invalidateQueries({ queryKey: ["history", "inventory"] })
    })
    events.addEventListener("scan", refresh)
    events.addEventListener("removed", refresh)
    return () => events.close()
  }, [client, useMockData])
}
