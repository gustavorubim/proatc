import { type PointerEvent, useCallback, useEffect, useRef } from 'react'
import type { Side } from '../../shared/protocol'
import { useNumbers } from './figures'
import { RadioBar } from './RadioBar'
import { useEngine } from './useEngine'
import { useViewKey } from './viewKey'

/** A side of the bar, to pull it wider or narrower by. */
function BarSide({ side }: { side: Side }) {
  const from = useRef<number | null>(null)
  const take = (event: PointerEvent<HTMLDivElement>): void => {
    if (event.button !== 0) return
    event.currentTarget.setPointerCapture(event.pointerId)
    // On the screen, not in the window: the window's own left side moves with the pointer.
    from.current = event.screenX
  }
  const pull = (event: PointerEvent<HTMLDivElement>): void => {
    if (from.current !== null) void window.proatc?.barSide(side, event.screenX - from.current)
  }
  const letGo = (): void => {
    if (from.current === null) return
    from.current = null
    void window.proatc?.barSide(side, null)
  }
  return (
    <div
      className={`bar-side bar-side-${side}`}
      title="Pull to make the bar wider or narrower"
      onPointerDown={take}
      onPointerMove={pull}
      onPointerUp={letGo}
      onLostPointerCapture={letGo}
    />
  )
}

/** The radio bar's window: as high as what it shows. */
export function BarWindow() {
  const { store, send } = useEngine()
  const viewKey = useViewKey()
  const numbers = useNumbers()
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
        numbers={numbers}
        onFull={() => void window.proatc?.showView('full')}
        onExit={() => void window.proatc?.exit()}
        onKeyboard={keyboard}
      />
      <BarSide side="left" />
      <BarSide side="right" />
    </div>
  )
}
