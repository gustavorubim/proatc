import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { EngineMessage, EngineState } from '../../shared/protocol'
import { barText } from './bar'
import type { Numbers } from './figures'
import { RadioBar } from './RadioBar'
import { initialStore, reduce, type Store } from './store'

const READY = {
  type: 'state',
  ready: true,
  status: { sim: true, has_key: true, can_tune: true, ptt_key: 'ctrl_r' },
  radio: { mhz: '118.505', station: { callsign: 'Heathrow Tower', kind: 'tower' } },
  suggestions: [
    { label: 'Ready for departure', text: 'ready', intent: {}, primary: true },
    { label: 'Radio check', text: 'check', intent: {} }
  ]
}
const state = (over: Record<string, unknown> = {}): EngineMessage => ({ ...READY, ...over }) as unknown as EngineState
const heard = (...messages: unknown[]): Store =>
  [state(), ...(messages as EngineMessage[])].reduce<Store>(
    (store, message) => reduce(store, { type: 'message', message }),
    {
      ...initialStore,
      link: 'open'
    }
  )
const atc = (text: string): unknown => ({ type: 'atc', station: 'Heathrow Tower', text })
const pilot = { type: 'pilot', text: 'Holding short 27R', source: 'voice' }
const draw = (store: Store, numbers: Numbers = 'words'): string =>
  renderToStaticMarkup(
    <RadioBar
      store={store}
      send={() => {}}
      viewKey="Ctrl+Shift+B"
      numbers={numbers}
      onFull={() => {}}
      onExit={() => {}}
      onKeyboard={() => {}}
    />
  )

describe('the radio bar', () => {
  it('gives back no button for a call that is being made, until it is answered', () => {
    const button = (html: string): string => html.match(/<button[^>]*>Radio check</)?.[0] ?? ''
    const clicked = reduce(heard(), { type: 'clicked', label: 'Radio check' })
    expect(button(draw(heard()))).not.toContain('disabled')
    expect(button(draw(clicked))).toContain('disabled')
    expect(draw(clicked).match(/<button[^>]*>Ready for departure</)?.[0]).not.toContain('disabled')
    const answered = reduce(clicked, { type: 'message', message: { type: 'calling', labels: [] } })
    expect(button(draw(answered))).not.toContain('disabled')
  })

  it('writes the numbers of a call in figures when that is chosen', () => {
    const said = atc('Contact Tampa Approach one one eight decimal one five')
    expect(draw(heard(said))).toContain('one one eight decimal one five')
    expect(draw(heard(said), 'figures')).toContain('Contact Tampa Approach 118.15')
    const problem = { type: 'error', text: 'Number one of two thousand five hundred' }
    expect(draw(heard(problem), 'figures')).toContain('two thousand five hundred') // the app's own message
    const offered = { label: 'Climb', text: 'request flight level two four zero', intent: {} }
    expect(draw(heard(state({ suggestions: [offered] })), 'figures')).toContain('title="request FL240"')
  })

  it('has the copilot on a button, and says what it does', () => {
    const settings = { values: { atc: { copilot_help: 'full' } } }
    const bar = (copilot: string): string =>
      draw(heard(state({ settings, status: { sim: true, has_key: true, copilot }, hotkeys: undefined })))
    expect(bar('off')).toMatch(/aria-pressed="false"[^>]*>Copilot · off</)
    expect(bar('off')).toContain('tunes hand-offs and checks in')
    expect(bar('readbacks')).toMatch(/aria-pressed="true"[^>]*>Copilot · reads back</)
    expect(bar('full')).toContain('Press to switch it off')
  })

  it('has a button that closes the app', () => {
    expect(draw(heard())).toMatch(/<button[^>]*bar-exit[^>]*>/)
  })

  it('says what to hold to talk, with a joystick and no key', () => {
    const joystick = { sim: true, has_key: true, can_tune: true, ptt_key: 'button 3' }
    expect(draw(heard(state({ status: joystick })))).toContain('button 3')
  })
})

describe('what the radio bar says', () => {
  it('is the last thing said to the pilot, kept while they answer it', () => {
    expect(barText(heard(atc('Hold short 27R')))).toMatchObject({ text: 'Hold short 27R', tone: 'atc' })
    expect(barText(heard(atc('Hold short 27R'), pilot)).text).toBe('Hold short 27R')
  })

  it('says below it what came of the last call, and only of that one', () => {
    const silent = { type: 'silent', text: 'Readback correct.' }
    expect(barText(heard(atc('Hold short 27R'), pilot, silent)).note).toBe('Readback correct.')
    expect(barText(heard(atc('Hold short 27R'), pilot, silent, pilot)).note).toBeUndefined()
  })

  it('is not another aircraft’s call', () => {
    const chatter = {
      type: 'chatter',
      station: 'Heathrow Tower',
      said: 'BAW1, go around',
      callsign: 'BAW1',
      answered: 'x'
    }
    expect(barText(heard(atc('Hold short 27R'), chatter)).text).toBe('Hold short 27R')
  })

  it('starts again with a new flight', () => {
    expect(barText(heard(atc('Hold short 27R'), { type: 'info', text: 'New flight: N123AB' })).tone).toBe('quiet')
  })

  it('says first what stops the radio: the bar has no other place for it', () => {
    const said = heard(atc('Hold short 27R'))
    expect(barText({ ...said, fatal: 'The engine stopped.' })).toEqual({ text: 'The engine stopped.', tone: 'problem' })
    expect(barText({ ...said, link: 'connecting' }).text).toBe('Reconnecting to the engine…')
    expect(barText(initialStore).text).toBe('Engine starting…')
    const lost = { sim: false, xplane: { problem: { kind: 'lost', text: 'The connection to X-Plane was lost.' } } }
    expect(barText(heard(atc('Hold short 27R'), state({ status: lost })))).toEqual({
      text: 'The connection to X-Plane was lost.',
      tone: 'problem'
    })
  })
})

describe('the radio bar', () => {
  it('has the frequency, a button for every call offered, and the way back', () => {
    const shown = draw(heard(atc('Hold short 27R')))
    for (const text of ['118.505', 'Heathrow Tower', 'Hold to talk', 'Ready for departure', 'Radio check']) {
      expect(shown).toContain(text)
    }
    expect(shown).toContain('Back to the full window (Ctrl+Shift+B)')
    expect(shown).not.toContain('Tune ')
    expect(shown).not.toContain('OpenRouter')
  })

  it('tunes the frequency the pilot was given, where the radio can be tuned from here', () => {
    expect(draw(heard(state({ flight: { next_frequency: '121.705' } })))).toContain('Tune 121.705')
  })

  it('says that the key is missing', () => {
    expect(draw(heard(state({ status: { sim: true, has_key: false } })))).toContain('Add OpenRouter key')
    expect(draw(heard(state({ status: { sim: true, has_key: false, provider: 'local' } })))).not.toContain('OpenRouter')
    expect(draw(heard(state({ status: { sim: true, has_key: false, provider: 'builtin' } })))).not.toContain(
      'OpenRouter'
    )
  })
})
