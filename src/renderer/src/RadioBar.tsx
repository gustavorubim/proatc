// The radio bar: the frequency, the last thing said, and a button for each call, in a window of its own above the
// sim. Everything else is in the full window.

import { type SubmitEvent, useEffect, useState } from 'react'
import type { Command, Suggestion } from '../../shared/protocol'
import { barText } from './bar'
import { CopilotSwitch } from './CopilotSwitch'
import { type Numbers, shownAs } from './figures'
import { keyFor, shortKey } from './hotkeys'
import { ACTIVITY_LABEL, xplaneLight } from './status'
import { askFor, filled, stillOffered, type Store } from './store'
import { Talk, talkHint } from './Talk'

type Send = (command: Command) => void

export interface RadioBarProps {
  store: Store
  send: Send
  /** The key that brings the full window back, when there is one. */
  viewKey: string | null
  /** How the numbers of a call are written. */
  numbers: Numbers
  onFull: () => void
  /** Close the app: the bar has no title bar to do it with. */
  onExit: () => void
  /** Whether there is something to type into. */
  onKeyboard: (wanted: boolean) => void
}

export function RadioBar({ store, send, viewKey, numbers, onFull, onExit, onKeyboard }: RadioBarProps) {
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
    if (suggestion.needs) ask(suggestion)
    else send({ cmd: 'click', text: suggestion.text, intent: suggestion.intent, label: suggestion.label })
  }
  const submit = (event: SubmitEvent): void => {
    event.preventDefault()
    if (!asking || !destination.trim()) return
    send({ cmd: 'click', ...filled(asking, destination), label: asking.label })
    ask(null)
  }

  const heard = barText(store)
  const said = heard.spoken ? { ...heard, text: shownAs(numbers, heard.text) } : heard
  const light = xplaneLight(engine)
  const tone = !ready || light.ok === 'wait' ? 'wait' : light.ok ? 'ok' : 'bad'
  const next = engine?.flight?.next_frequency
  const needsKey = ready && (engine?.status.provider ?? 'openrouter') === 'openrouter' && !engine?.status.has_key
  const back = `Back to the full window${viewKey ? ` (${viewKey})` : ''}`
  const activity = ACTIVITY_LABEL[store.activity]
  const station =
    engine?.radio?.station?.callsign ??
    (ready && engine?.radio?.off
      ? `COM${engine.radio.off} is off`
      : ready && engine?.status.sim
        ? 'No controller here'
        : light.label)

  return (
    <div className="bar">
      <div className="bar-radio">
        <div className="bar-tuned">
          <div className="bar-mhz">{engine?.radio?.mhz ?? '---.---'}</div>
          <div className="bar-station">
            <span className={`bar-dot bar-dot-${tone}`} title={light.detail ?? light.label} />
            <span className="bar-name" title={station}>
              {station}
            </span>
          </div>
        </div>
        <div className={`bar-said bar-said-${said.tone}`} aria-live="polite">
          <div className="bar-text" title={said.tone === 'atis' ? said.text : undefined}>
            {said.text}
          </div>
          {(activity || said.note) && (
            <div className="bar-note" title={activity || said.note}>
              {activity || said.note}
            </div>
          )}
        </div>
        <button className="bar-full" title={back} aria-label={back} onClick={onFull}>
          <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
            <path d="M9.5 2H14v4.5M14 2 9 7M6.5 14H2V9.5M2 14l5-5" />
          </svg>
        </button>
        <button className="bar-full bar-exit" title="Exit Pro ATC" aria-label="Exit Pro ATC" onClick={onExit}>
          <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
            <path d="M3.5 3.5l9 9M12.5 3.5l-9 9" />
          </svg>
        </button>
      </div>

      {asking && !gone ? (
        <form className="bar-calls" onSubmit={submit}>
          <input
            autoFocus
            aria-label={askFor(asking).label}
            placeholder={`${askFor(asking).label}, ${askFor(asking).placeholder}`}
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
          <Talk live={store.transmitting} ready={ready} hint={talkHint(engine)} send={send} />
          {needsKey && (
            <button className="call tune" title="The key is added in the full window" onClick={onFull}>
              Add OpenRouter key
            </button>
          )}
          {next && engine.status.can_tune && (
            <button
              className="call tune"
              title="Tune the frequency you were just given on your COM radio"
              onClick={() => send({ cmd: 'tune', mhz: next })}
            >
              Tune {next}
              {keyFor(engine.hotkeys, 'tune') && <kbd>{keyFor(engine.hotkeys, 'tune')}</kbd>}
            </button>
          )}
          {(engine?.suggestions ?? []).map((suggestion) => (
            <button
              key={suggestion.label}
              className={suggestion.primary ? 'call primary' : 'call'}
              title={shownAs(numbers, suggestion.text)}
              disabled={!ready || store.calling.includes(suggestion.label)}
              onClick={() => click(suggestion)}
            >
              {suggestion.label}
              {suggestion.hotkey && <kbd>{shortKey(suggestion.hotkey)}</kbd>}
            </button>
          ))}
          <button
            className="call hint"
            disabled={!ready}
            title="The instructor tells you what to say now"
            onClick={() => send({ cmd: 'what_next' })}
          >
            What do I say?
            {keyFor(engine?.hotkeys, 'what_next') && <kbd>{keyFor(engine?.hotkeys, 'what_next')}</kbd>}
          </button>
          <CopilotSwitch engine={engine} send={send} className="call hint copilot" />
        </div>
      )}
    </div>
  )
}
