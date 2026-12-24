import type { DeviceRecord } from "./types"

/** Match a serial across slots. A repeated serial also needs an exact slot. */
export function historicalDrive(
  devices: DeviceRecord[],
  serial: string,
  devicePath?: string
): DeviceRecord | undefined {
  const key = serial.trim()
  if (!key || /^(not reported|unknown)$/i.test(key)) return undefined
  const matches = devices.filter(
    (d) => String(d.serial_number ?? "").trim() === key
  )
  if (matches.length === 1) return matches[0]
  if (!devicePath) return undefined
  const sameSlot = matches.filter((d) => d.dut === devicePath)
  return sameSlot.length === 1 ? sameSlot[0] : undefined
}
