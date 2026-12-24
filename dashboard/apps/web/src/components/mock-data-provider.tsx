/* eslint-disable react-refresh/only-export-components */
import * as React from "react"

import { appConfig } from "@/lib/config"
import {
  readStoredMockData,
  writeStoredMockData,
  onMockModeChange,
} from "@/lib/mock-mode"

type MockDataSettingsState = {
  useMockData: boolean
  setUseMockData: (enabled: boolean) => void
  mockDataPath: string
}

const MockDataSettingsContext = React.createContext<
  MockDataSettingsState | undefined
>(undefined)

export function MockDataProvider({ children }: { children: React.ReactNode }) {
  const [useMockData, setUseMockDataState] = React.useState(readStoredMockData)

  const setUseMockData = React.useCallback((enabled: boolean) => {
    if (__CDI_DEMO__) {
      return
    }
    writeStoredMockData(enabled)
    setUseMockDataState(enabled)
  }, [])

  React.useEffect(() => {
    if (__CDI_DEMO__) {
      return
    }
    const handleStorageChange = (event: StorageEvent) => {
      onMockModeChange(event, setUseMockDataState)
    }

    window.addEventListener("storage", handleStorageChange)

    return () => {
      window.removeEventListener("storage", handleStorageChange)
    }
  }, [])

  const value = React.useMemo(
    () => ({
      useMockData,
      setUseMockData,
      mockDataPath: appConfig.mockDataPath,
    }),
    [useMockData, setUseMockData]
  )

  return (
    <MockDataSettingsContext.Provider value={value}>
      {children}
    </MockDataSettingsContext.Provider>
  )
}

export function useMockDataSettings() {
  const context = React.useContext(MockDataSettingsContext)

  if (context === undefined) {
    throw new Error(
      "useMockDataSettings must be used within a MockDataProvider"
    )
  }

  return context
}

export function mockDataRequestFields(
  useMockData: boolean,
  mockDataPath: string
) {
  return useMockData ? { mock_data: mockDataPath } : {}
}
