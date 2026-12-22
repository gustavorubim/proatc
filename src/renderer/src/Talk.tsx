import { useEffect, useRef } from 'react'
import type { Command, EngineState } from '../../shared/protocol'

interface TalkProps {
  live: boolean
  ready: boolean
  hint: string
  send: (command: Command) => void
}

/** What the talk button says when pointed at: the key or joystick button that does the same, where there is one. */
export function talkHint(engine: EngineState | null): string {
  const key = engine?.status.ptt_key
  return key ? `Hold to talk (or hold ${key})` : 'Hold to talk'
}

/**
 * The talk button, held while speaking. Let go of anywhere, it is let go of: the pointer is followed outside the
 * button and the window. It is let go of too when the window is hidden with it held.
 */
export function Talk({ live, ready, hint, send }: TalkProps) {
  const held = useRef(false)
  const key = (down: boolean): void => {
    if (held.current === down) return
    held.current = down
    send({ cmd: 'ptt', down })
  }
  const release = useRef(key)
  useEffect(() => {
    release.current = key
  })
  useEffect(() => {
    const hidden = (): void => {
      if (document.hidden) release.current(false)
    }
    document.addEventListener('visibilitychange', hidden)
    return () => document.removeEventListener('visibilitychange', hidden)
  }, [])
  return (
    <button
      type="button"
      className={live ? 'ptt live' : 'ptt'}
      disabled={!ready}
      title={hint}
      onPointerDown={(event) => {
        if (event.button !== 0) return
        event.currentTarget.setPointerCapture(event.pointerId)
        key(true)
      }}
      onPointerUp={() => key(false)}
      onPointerCancel={() => key(false)}
      onLostPointerCapture={() => key(false)}
    >
      {live ? 'Transmitting' : 'Hold to talk'}
    </button>
  )
}
