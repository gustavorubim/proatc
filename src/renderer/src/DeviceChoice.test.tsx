import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { DeviceChoice, missing } from './Settings'

const draw = (chosen: string | null): string =>
  renderToStaticMarkup(
    <DeviceChoice chosen={chosen} devices={[{ name: 'Speakers' }, { name: 'Headset' }]} onChoose={() => undefined} />
  )

describe('the choice of a sound device', () => {
  it('lists the devices by name under the system default', () => {
    expect(draw(null)).toContain('<option value="" selected="">System default</option>')
    expect(draw('Headset')).toContain('<option value="Headset" selected="">Headset</option>')
    expect(missing('Headset', [{ name: 'Headset' }])).toBeUndefined()
    expect(missing(null, [])).toBeUndefined()
  })

  it('keeps one that is not connected, and says so', () => {
    expect(draw('USB headset')).toContain('<option value="USB headset" selected="">USB headset</option>')
    expect(missing('USB headset', [{ name: 'Headset' }])).toContain('Not connected')
  })
})
