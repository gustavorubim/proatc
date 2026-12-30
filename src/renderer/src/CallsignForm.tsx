// What the controllers call the flight, typed by the pilot, and kept for the aircraft and its livery. With none typed it is
// the flight plan's callsign, and with no plan the registration in the aircraft's file.

import { type SubmitEvent, useState } from 'react'
import type { Command, EngineState } from '../../shared/protocol'

interface CallsignFormProps {
  engine: EngineState | null
  send: (command: Command) => void
  onClose: () => void
}

export function CallsignForm({ engine, send, onClose }: CallsignFormProps) {
  const set = engine?.callsign_set ?? ''
  const [callsign, setCallsign] = useState(set)
  const give = (next: string): void => {
    send({ cmd: 'callsign', callsign: next })
    onClose()
  }
  const submit = (event: SubmitEvent): void => {
    event.preventDefault()
    if (callsign.trim()) give(callsign.trim())
  }
  return (
    <form className="plan-form callsign-form" onSubmit={submit}>
      <input
        autoFocus
        aria-label="Callsign"
        placeholder="Callsign, e.g. BAW123, N512SR or Cirrus 4GR"
        maxLength={40}
        value={callsign}
        onChange={(event) => setCallsign(event.target.value)}
      />
      <div className="muted">
        Kept for this aircraft and livery. A flight plan with a callsign of its own goes first.
      </div>
      <div className="row">
        {set ? (
          <button type="button" className="link" onClick={() => give('')}>
            use the plan’s or the aircraft’s
          </button>
        ) : (
          <button type="button" className="link" onClick={onClose}>
            cancel
          </button>
        )}
        <button type="submit" className="primary" disabled={!callsign.trim()}>
          Set
        </button>
      </div>
    </form>
  )
}
