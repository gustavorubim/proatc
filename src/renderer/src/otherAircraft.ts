// Whether the other aircraft on the frequency are written in the radio log. Only what is shown: they are heard as
// before. Kept here and not by the engine, as the way numbers are written is (figures.ts): it is a choice of the
// screen the log is read on.

import { useSyncExternalStore } from 'react'

const KEY = 'proatc-others-in-log'
const CHANGED = 'proatc-others-in-log-changed'

export function savedOthersShown(): boolean {
  try {
    return localStorage.getItem(KEY) !== 'off'
  } catch {
    return true
  }
}

export function rememberOthersShown(shown: boolean): void {
  try {
    localStorage.setItem(KEY, shown ? 'on' : 'off')
  } catch {
    // Without storage there is nothing to keep it in: they stay in the log.
  }
  window.dispatchEvent(new Event(CHANGED))
}

function onChange(tell: () => void): () => void {
  window.addEventListener('storage', tell)
  window.addEventListener(CHANGED, tell)
  return () => {
    window.removeEventListener('storage', tell)
    window.removeEventListener(CHANGED, tell)
  }
}

export const useOthersShown = (): boolean => useSyncExternalStore(onChange, savedOthersShown, () => true)
