import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { BuiltinModels, EngineState } from '../../shared/protocol'
import { builtinLight, LanguageModel } from './LanguageModel'

const MODEL = { size_gb: 3.1, memory_gb: 3.1, right: 44, asked: 8, seconds: 0.3, licence: 'Apache 2.0', page: '' }
const builtin = (over: Partial<BuiltinModels> = {}): BuiltinModels => ({
  available: true,
  state: 'off',
  model: null,
  fetching: null,
  progress: 0,
  note: '',
  measured_with: 60,
  models: [
    { ...MODEL, key: 'a', name: 'Model A', installed: false },
    { ...MODEL, key: 'b', name: 'Model B', installed: true }
  ],
  ...over
})
const engine = (llm: Record<string, unknown> = {}, over: Record<string, unknown> = {}): EngineState =>
  ({
    status: { sim: true, has_key: true, model: 'Model A' },
    settings: {
      values: {
        llm: {
          model: 'm',
          provider: 'openrouter',
          local_url: 'http://localhost/v1',
          local_model: 'l',
          builtin_model: '',
          builtin_graphics: false,
          ...llm
        }
      }
    },
    builtin: builtin(),
    ...over
  }) as unknown as EngineState
const draw = (state: EngineState): string =>
  renderToStaticMarkup(<LanguageModel engine={state} send={() => {}} onKey={() => {}} />)

describe('which language model reads the calls', () => {
  it('offers the built-in models without listing or downloading any until they are chosen', () => {
    const page = draw(engine())
    expect(page).toContain('Built-in model')
    expect(page).not.toContain('Download')
  })

  it('does not offer them where there are none for the computer', () => {
    expect(draw(engine({}, { builtin: builtin({ available: false }) }))).not.toContain('Built-in model')
  })

  it('says what each model scored, and what the download costs', () => {
    const page = draw(engine({ provider: 'builtin', builtin_model: 'b' }))
    expect(page).toContain('Download and use (3.1 GB)')
    expect(page).toContain('Understood 44 of 60 calls in unusual wording and asked again for 8')
    expect(page).toContain('Model A (recommended)')
    expect(page).toContain('Apache 2.0')
  })

  it('shows how far a download is, with a way to stop it, and that nothing has changed yet', () => {
    const page = draw(engine({}, { builtin: builtin({ fetching: 'a', progress: 0.427 }) }))
    expect(page).toContain('42%')
    expect(page).toContain('Stop')
    expect(page).toContain('OpenRouter stays in use')
  })

  it('shows which one is in use, and why it is not', () => {
    const using = { provider: 'builtin', builtin_model: 'b' }
    expect(draw(engine(using, { builtin: builtin({ state: 'ready', model: 'b' }) }))).toContain('In use')
    const failed = draw(
      engine(using, { builtin: builtin({ state: 'failed', model: 'b', note: 'It keeps stopping.' }) })
    )
    expect(failed).toContain('It keeps stopping.')
    expect(failed).toContain('role="alert"')
  })

  it('warns of a local model that did not understand ordinary calls', () => {
    const poor = { right: 3, of: 12, enough: false, error: '' }
    expect(draw(engine({ provider: 'local' }, { model_test: poor }))).toContain('understood only 3 of 12')
    const good = draw(engine({ provider: 'local' }, { model_test: { ...poor, right: 11, enough: true } }))
    expect(good).toContain('it understood 11')
    expect(good).not.toContain('role="alert"')
  })

  it('lights up when the built-in model is ready, waits while it starts, and says when it stopped', () => {
    const none = { sim: true, has_key: false, model: 'Model A' }
    expect(builtinLight(engine()).ok).toBe(true)
    expect(builtinLight(engine({}, { status: none, builtin: builtin({ state: 'starting' }) })).ok).toBe('wait')
    expect(builtinLight(engine({}, { status: none, builtin: builtin({ state: 'failed' }) })).ok).toBe(false)
  })
})
