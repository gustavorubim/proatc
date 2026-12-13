import { useEffect, useState } from 'react'

/** The key that changes between the full window and the radio bar, as it is written; null when another program has
 * it, or on another device, which has no bar. */
export function useViewKey(): string | null {
  const [key, setKey] = useState<string | null>(null)
  useEffect(() => {
    void window.proatc?.viewKey().then(setKey)
  }, [])
  return key
}
