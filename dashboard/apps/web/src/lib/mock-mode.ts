const STORAGE_KEY = "cdi-use-mock-data"
let inMemory = false

export function readStoredMockData(): boolean {
  // The static demo is all sample data already; the API-side switch is off.
  if (__CDI_DEMO__) {
    return false
  }
  try {
    return localStorage.getItem(STORAGE_KEY) === "1"
  } catch {
    return inMemory
  }
}

export function writeStoredMockData(enabled: boolean): void {
  inMemory = enabled
  try {
    if (enabled) {
      localStorage.setItem(STORAGE_KEY, "1")
    } else {
      localStorage.removeItem(STORAGE_KEY)
    }
  } catch {
    /* ignore storage failures */
  }
}

// Queued starts and retries can outlive the React page that scheduled them.
export function requireLiveMode() {
  if (inMemory || readStoredMockData()) {
    throw new Error("Turn off Demo mode before using live self-tests.")
  }
}

export function onMockModeChange(
  event: StorageEvent,
  update: (enabled: boolean) => void
) {
  if (
    event.storageArea === localStorage &&
    (event.key === STORAGE_KEY || event.key === null)
  ) {
    inMemory = event.newValue === "1"
    update(inMemory)
  }
}
