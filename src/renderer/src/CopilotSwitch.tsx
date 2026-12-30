import type { Command, EngineState } from '../../shared/protocol'
import { keyFor } from './hotkeys'

const DOES: Record<string, string> = { readbacks: 'reads back', full: 'flies the radio' }

/** The copilot on or off with one press. How much it helps once on is chosen in the settings, and is what it did last. */
export function CopilotSwitch({
  engine,
  send,
  className
}: {
  engine: EngineState | null
  send: (command: Command) => void
  className: string
}) {
  const now = engine?.status.copilot
  if (!now) return null
  const on = now !== 'off'
  const help = on ? now : engine.settings.values.atc.copilot_help
  const key = keyFor(engine.hotkeys, 'copilot')
  const does = help === 'full' ? 'reads instructions back, tunes hand-offs and checks in' : 'reads instructions back'
  return (
    <button
      className={on ? `${className} on` : className}
      aria-pressed={on}
      disabled={!engine.ready}
      title={
        on ? `The copilot ${does}. Press to switch it off` : `Press for a copilot who ${does} (Settings has how much)`
      }
      onClick={() => send({ cmd: 'settings', changes: { atc: { copilot: on ? 'off' : help } } })}
    >
      Copilot · {on ? (DOES[now] ?? 'on') : 'off'}
      {key && <kbd>{key}</kbd>}
    </button>
  )
}
