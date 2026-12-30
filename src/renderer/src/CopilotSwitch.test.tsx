import type { ReactElement } from 'react'
import { describe, expect, it } from 'vitest'
import type { Command, EngineState } from '../../shared/protocol'
import { CopilotSwitch } from './CopilotSwitch'

/** What pressing the button asks of the engine. */
function pressed(copilot: string, help: string): Command[] {
  const sent: Command[] = []
  const engine = {
    ready: true,
    status: { copilot },
    settings: { values: { atc: { copilot, copilot_help: help } } }
  } as unknown as EngineState
  const button = CopilotSwitch({ engine, send: (command) => sent.push(command), className: '' }) as ReactElement<{
    onClick: () => void
  }>
  button.props.onClick()
  return sent
}

describe('the copilot switch', () => {
  it('switches off, and on again to what the copilot did last', () => {
    const to = (copilot: string): Command[] => [{ cmd: 'settings', changes: { atc: { copilot } } }]
    expect(pressed('full', 'full')).toEqual(to('off'))
    expect(pressed('off', 'full')).toEqual(to('full'))
    expect(pressed('off', 'readbacks')).toEqual(to('readbacks'))
  })

  it('is not there before the engine has said anything', () => {
    expect(CopilotSwitch({ engine: null, send: () => undefined, className: '' })).toBeNull()
  })
})
