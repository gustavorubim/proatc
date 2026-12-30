// The window's connection to the engine, and what it has heard from it.

import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import type { Command, EngineMessage, SoundCheckAnswer } from '../../shared/protocol'
import { writes } from './hotkeys'
import { initialStore, reduce } from './store'

/** A button that waited this long for its answer is given back: something went wrong on the way. */
const CLICK_FORGOTTEN_MS = 60_000

const CODE_KEY = 'proatc-pairing-code'

/** In a browser on another device there is no app around the page: it pairs with a code instead. */
export const inApp = Boolean(window.proatc)

function savedCode(): string {
  try {
    return localStorage.getItem(CODE_KEY) ?? ''
  } catch {
    return ''
  }
}

/** The device's own token, given by the computer once the pairing code was accepted. Kept as it is: it is not typed. */
function rememberCode(token: string): void {
  try {
    localStorage.setItem(CODE_KEY, token)
  } catch {
    // Without storage the device pairs again on its next visit.
  }
}

export function useEngine() {
  const [store, dispatch] = useReducer(reduce, initialStore)
  const socket = useRef<WebSocket | null>(null)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let closed = false
    let retry: ReturnType<typeof setTimeout> | undefined

    const open = async (): Promise<void> => {
      let address: string
      if (inApp) {
        const connection = await window.proatc?.connection()
        if (closed) return
        if (!connection) {
          dispatch({ type: 'fatal', text: 'The engine has not been started.' })
          return
        }
        address = `ws://127.0.0.1:${connection.port}/?token=${connection.token}`
      } else {
        const code = savedCode()
        if (!code) {
          dispatch({ type: 'pair', pairing: 'ask' })
          return
        }
        address = `ws://${window.location.host}/?token=${encodeURIComponent(code)}`
      }
      const ws = new WebSocket(address)
      socket.current = ws
      ws.onopen = () => dispatch({ type: 'link', link: 'open' })
      ws.onmessage = (event) => {
        try {
          const message = JSON.parse(String(event.data)) as EngineMessage | { type: 'paired'; device: string }
          if (message.type === 'paired') {
            // Paired with a code: this device's own token from now on, kept instead of the code.
            if (typeof message.device === 'string') rememberCode(message.device)
            return
          }
          dispatch({ type: 'message', message })
        } catch {
          // A malformed message is dropped; the next state message repairs the view.
        }
      }
      ws.onclose = (event) => {
        if (closed) return
        dispatch({ type: 'link', link: 'connecting' })
        if (!inApp && event.code === 1008) {
          dispatch({ type: 'pair', pairing: 'wrong' }) // the code was refused: ask again instead of retrying
          return
        }
        retry = setTimeout(() => void open(), 1000) // the engine takes a moment to start listening
      }
    }
    void open()
    // Until the engine is listening, its console output is the only sign of progress (the first run installs
    // Python and the speech libraries): the loading bar measures the downloads in it.
    window.proatc?.onEngineLog((line) => dispatch({ type: 'engine_log', line }))
    window.proatc?.onEngineExit((text) => dispatch({ type: 'fatal', text }))
    void window.proatc?.engineLog().then(({ lines, failure }) => {
      if (closed) return
      for (const line of lines) dispatch({ type: 'engine_log', line })
      if (failure) dispatch({ type: 'fatal', text: failure })
    })
    return () => {
      closed = true
      clearTimeout(retry)
      socket.current?.close()
    }
  }, [attempt])

  const pair = useCallback((code: string) => {
    try {
      localStorage.setItem(CODE_KEY, code.trim().toUpperCase())
    } catch {
      // Without storage the code is asked for again on the next visit.
    }
    dispatch({ type: 'pair', pairing: 'no' })
    setAttempt((count) => count + 1)
  }, [])

  const send = useCallback((command: Command) => {
    if (socket.current?.readyState !== WebSocket.OPEN) return
    socket.current.send(JSON.stringify(command))
    if (command.cmd !== 'click') return
    const label = command.label ?? command.text
    dispatch({ type: 'clicked', label })
    setTimeout(() => dispatch({ type: 'click_forgotten', label }), CLICK_FORGOTTEN_MS)
  }, [])

  // The engine hears the keyboard whatever has the focus: while a text field here has it, letters are not hotkeys.
  const { link } = store
  useEffect(() => {
    if (!inApp || link !== 'open') return
    let told = false
    const tell = (): void => {
      const now = document.hasFocus() && writes(document.activeElement)
      if (now !== told) send({ cmd: 'typing', on: now })
      told = now
    }
    // Between a field losing the focus and the next one having it, nothing has: looked at when both are over.
    const later = (): void => void setTimeout(tell)
    tell()
    const events = ['focusin', 'focusout', 'focus', 'blur']
    for (const name of events) window.addEventListener(name, later)
    return () => {
      for (const name of events) window.removeEventListener(name, later)
    }
  }, [link, send])

  const answerSoundCheck = useCallback(
    (heard: SoundCheckAnswer) => {
      dispatch({ type: 'sound_check_answered' })
      send({ cmd: 'sound_check_answer', heard })
    },
    [send]
  )

  return {
    store,
    send,
    pair,
    answerSoundCheck,
    closeDebrief: () => dispatch({ type: 'close_debrief' }),
    closeSoundCheck: () => dispatch({ type: 'close_sound_check' }),
    closeReport: () => dispatch({ type: 'close_report' }),
    closeReview: () => dispatch({ type: 'close_review' }),
    forgetKeyCheck: () => dispatch({ type: 'forget_key_check' })
  }
}
