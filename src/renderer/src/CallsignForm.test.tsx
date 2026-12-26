import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { EngineState } from '../../shared/protocol'
import { CallsignForm } from './CallsignForm'

const draw = (set: string): string =>
  renderToStaticMarkup(
    <CallsignForm
      engine={{ callsign_set: set } as unknown as EngineState}
      send={() => undefined}
      onClose={() => undefined}
    />
  )

describe('the callsign form', () => {
  it('starts empty when none was given, and sets nothing empty', () => {
    expect(draw('')).toContain('value=""')
    expect(draw('')).toContain('disabled')
    expect(draw('')).toContain('cancel')
  })

  it('has the one that was given, and the way back to the plan’s or the aircraft’s', () => {
    expect(draw('BAW123')).toContain('value="BAW123"')
    expect(draw('BAW123')).toContain('use the plan’s or the aircraft’s')
    expect(draw('BAW123')).not.toContain('disabled')
  })

  it('has room for a name and letters said as words', () => {
    const room = Number(/maxlength="(\d+)"/i.exec(draw(''))?.[1])
    expect(room).toBeGreaterThanOrEqual('King Air four Golf Romeo'.length)
  })
})
