import { createContext, useCallback, useContext, useState, type ReactNode } from 'react'

export type AiDrawerContextValue = {
  isOpen: boolean
  pendingPrompt: string | null
  openAskDrawer: (prompt?: string) => void
  closeAskDrawer: () => void
  consumePendingPrompt: () => void
}

const DEFAULT_VALUE: AiDrawerContextValue = {
  isOpen: false,
  pendingPrompt: null,
  openAskDrawer: () => {},
  closeAskDrawer: () => {},
  consumePendingPrompt: () => {},
}

const AiDrawerContext = createContext<AiDrawerContextValue>(DEFAULT_VALUE)

export function AiDrawerProvider({ children }: { children: ReactNode }) {
  const [isOpen, setIsOpen] = useState(false)
  const [pendingPrompt, setPendingPrompt] = useState<string | null>(null)

  const openAskDrawer = useCallback((prompt?: string) => {
    if (prompt !== undefined && prompt.trim() !== '') {
      setPendingPrompt(prompt.trim())
    }
    setIsOpen(true)
  }, [])

  const closeAskDrawer = useCallback(() => {
    setIsOpen(false)
  }, [])

  const consumePendingPrompt = useCallback(() => {
    setPendingPrompt(null)
  }, [])

  return (
    <AiDrawerContext.Provider
      value={{ isOpen, pendingPrompt, openAskDrawer, closeAskDrawer, consumePendingPrompt }}
    >
      {children}
    </AiDrawerContext.Provider>
  )
}

// oxlint-disable-next-line react/only-export-components
export function useAiDrawer(): AiDrawerContextValue {
  return useContext(AiDrawerContext)
}
