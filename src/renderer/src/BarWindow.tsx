import { useCallback, useEffect, useRef } from 'react'
import { RadioBar } from './RadioBar'
import { useEngine } from './useEngine'
import { useViewKey } from './viewKey'

/** The radio bar's window: as high as what it shows. */
export function BarWindow() {
  const { store, send } = useEngine()
  const viewKey = useViewKey()
  const box = useRef<HTMLDivElement | null>(null)
  useEffect(() => {
    const shown = box.current
    if (!shown) return
    const sized = new ResizeObserver(() => void window.proatc?.barHeight(shown.offsetHeight))
    sized.observe(shown)
    return () => sized.disconnect()
  }, [])
  const keyboard = useCallback((wanted: boolean) => void window.proatc?.barKeyboard(wanted), [])
  return (
    <div ref={box}>
      <RadioBar
        store={store}
        send={send}
        viewKey={viewKey}
        onFull={() => void window.proatc?.showView('full')}
        onKeyboard={keyboard}
      />
    </div>
  )
}
