// The radio bar: the frequency, the last thing said, and a button for each call, in a window of its own above the
// sim. Everything else is in the full window.

import { type FormEvent, useEffect, useRef, useState } from 'react'
import type { Command, Suggestion } from '../../shared/protocol'
import { barText } from './bar'
import { ACTIVITY_LABEL, xplaneLight } from './status'
import { fillDestination, stillOffered, type Store } from './store'

/** The talk button. The key is let go of when the bar is hidden with it held: the mouse is then let go elsewhere. */
function Talk({ live, ready, hint, send }: { live: boolean; ready: boolean; hint: string; send: Send }) {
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
      className={live ? 'ptt live' : 'ptt'}
      disabled={!ready}
      title={hint}
      onPointerDown={(event) => {
        if (event.button !== 0) return
        event.currentTarget.setPointerCapture(event.pointerId) // let go of anywhere, it is let go of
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

type Send = (command: Command) => void

export interface RadioBarProps {
  store: Store
  send: Send
  /** The key that brings the full window back, when there is one. */
  viewKey: string | null
  onFull: () => void
  /** Whether there is something to type into. */
  onKeyboard: (wanted: boolean) => void
}

export function RadioBar({ store, send, viewKey, onFull, onKeyboard }: RadioBarProps) {
  const engine = store.engine
  const ready = Boolean(engine?.ready) && store.link === 'open'
  const [asking, setAsking] = useState<Suggestion | null>(null)
  const [destination, setDestination] = useState('')
  const ask = (suggestion: Suggestion | null): void => {
    setAsking(suggestion)
    setDestination('')
    onKeyboard(suggestion !== null)
  }
  const gone = asking !== null && !stillOffered(asking, engine?.suggestions)
  useEffect(() => {
    if (!gone) return
    // The plan gave the destination or the clearance came: there is nothing left to ask.
    setAsking(null)
    setDestination('')
    onKeyboard(false)
  }, [gone, onKeyboard])

  const click = (suggestion: Suggestion): void => {
    if (suggestion.needs === 'destination') ask(suggestion)
    else send({ cmd: 'click', text: suggestion.text, intent: suggestion.intent })
  }
  const submit = (event: FormEvent): void => {
    event.preventDefault()
    if (!asking || !destination.trim()) return
    send({
      cmd: 'click',
      text: fillDestination(asking.text, destination),
      intent: { ...asking.intent, destination: destination.trim() }
    })
    ask(null)
  }

  const said = barText(store)
  const light = xplaneLight(engine)
  const tone = !ready || light.ok === 'wait' ? 'wait' : light.ok ? 'ok' : 'bad'
  const next = engine?.flight?.next_frequency
  const needsKey = ready && engine?.status.provider !== 'local' && !engine?.status.has_key
  const back = `Back to the full window${viewKey ? ` (${viewKey})` : ''}`
  const activity = ACTIVITY_LABEL[store.activity]

  return (
    <div className="bar">
      <div className="bar-radio">
        <div className="bar-tuned">
          <div className="bar-mhz">{engine?.radio?.mhz ?? '---.---'}</div>
          <div className="bar-station">
            <span className={`bar-dot bar-dot-${tone}`} title={light.detail ?? light.label} />
            {engine?.radio?.station?.callsign ?? (ready && engine?.status.sim ? 'No controller here' : light.label)}
          </div>
        </div>
        <div className={`bar-said bar-said-${said.tone}`} aria-live="polite">
          <div className="bar-text" title={said.tone === 'atis' ? said.text : undefined}>
            {said.text}
          </div>
          {(activity || said.note) && <div className="bar-note">{activity || said.note}</div>}
        </div>
        <button className="bar-full" title={back} aria-label={back} onClick={onFull}>
          <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
            <path d="M9.5 2H14v4.5M14 2 9 7M6.5 14H2V9.5M2 14l5-5" />
          </svg>
        </button>
      </div>

      {asking && !gone ? (
        <form className="bar-calls" onSubmit={submit}>
          <input
            autoFocus
            aria-label="Destination for the clearance request"
            placeholder="Destination, e.g. Paris Charles de Gaulle"
            value={destination}
            onChange={(event) => setDestination(event.target.value)}
          />
          <button type="button" className="call" onClick={() => ask(null)}>
            Cancel
          </button>
          <button type="submit" className="call primary" disabled={!destination.trim()}>
            Transmit
          </button>
        </form>
      ) : (
        <div className="bar-calls">
          <Talk
            live={store.transmitting}
            ready={ready}
            hint={`Hold to talk (or hold ${engine?.status.ptt_key ?? 'the push-to-talk key'})`}
            send={send}
          />
          {needsKey && (
            <button className="call tune" title="The key is added in the full window" onClick={onFull}>
              Add OpenRouter key
            </button>
          )}
          {next && engine?.status.can_tune && (
            <button
              className="call tune"
              title="Tune the frequency you were just given on your COM radio"
              onClick={() => send({ cmd: 'tune', mhz: next })}
            >
              Tune {next}
            </button>
          )}
          {(engine?.suggestions ?? []).map((suggestion) => (
            <button
              key={suggestion.label}
              className={suggestion.primary ? 'call primary' : 'call'}
              title={suggestion.text}
              disabled={!ready}
              onClick={() => click(suggestion)}
            >
              {suggestion.label}
            </button>
          ))}
          <button
            className="call hint"
            disabled={!ready}
            title="The instructor tells you what to say now"
            onClick={() => send({ cmd: 'what_next' })}
          >
            What do I say?
          </button>
        </div>
      )}
    </div>
  )
}
