import { useState } from 'react'
import type { AppState, BuiltinModel, BuiltinModels, Command, EngineState } from '../../shared/protocol'
import { Row, Toggle } from './Row'

type Send = (command: Command) => void

/** The light at the top of the window while the built-in model is the one in use. */
export function builtinLight(engine: EngineState): { ok: boolean | 'wait'; label: string; detail?: string } {
  const detail = engine.status.model || undefined
  if (engine.status.has_key) return { ok: true, label: 'Built-in model', detail }
  const failed = engine.builtin?.state === 'failed' || engine.builtin?.state === 'off'
  return { ok: failed ? false : 'wait', label: failed ? 'Built-in model stopped' : 'Built-in model starting', detail }
}

const facts = (model: BuiltinModel, of: number): string =>
  `Understood ${model.right} of ${of} calls in unusual wording and asked again for ${model.asked} · ` +
  `about ${model.seconds} s a call on the processor · ${model.memory_gb} GB of memory · ${model.licence} licence`

function BuiltinRow({
  model,
  builtin,
  inUse,
  best,
  send
}: {
  model: BuiltinModel
  builtin: BuiltinModels
  inUse: boolean
  best: boolean
  send: Send
}) {
  const fetching = builtin.fetching === model.key
  const running = inUse && builtin.model === model.key
  const percent = Math.floor(builtin.progress * 100)
  return (
    <Row label={best ? `${model.name} (recommended)` : model.name} hint={facts(model, builtin.measured_with)}>
      {fetching ? (
        <>
          <span className="mono">{percent}%</span>
          <button className="ghost" onClick={() => send({ cmd: 'builtin', do: 'cancel', model: model.key })}>
            Stop
          </button>
        </>
      ) : (
        <>
          {running ? (
            <span className="mono">
              {builtin.state === 'ready' ? 'In use' : builtin.state === 'failed' ? 'Stopped' : 'Starting…'}
            </span>
          ) : (
            <button
              disabled={builtin.fetching !== null}
              onClick={() => send({ cmd: 'builtin', do: 'use', model: model.key })}
            >
              {model.installed ? 'Use' : `Download and use (${model.size_gb} GB)`}
            </button>
          )}
          {model.installed && (
            <button className="ghost" onClick={() => send({ cmd: 'builtin', do: 'remove', model: model.key })}>
              Remove
            </button>
          )}
        </>
      )}
    </Row>
  )
}

/** Which language model reads the calls: OpenRouter's, a small one the app downloads and runs itself, or the user's own. */
export function LanguageModel({ engine, send, onKey }: { engine: AppState; send: Send; onKey: () => void }) {
  const { llm } = engine.settings.values
  const builtin = engine.builtin
  // The built-in models are shown before one is there to be used: until then nothing changes.
  const [looking, setLooking] = useState(Boolean(builtin?.fetching))
  const [model, setModel] = useState(llm.model)
  const [localModel, setLocalModel] = useState(llm.local_model)
  const [localUrl, setLocalUrl] = useState(llm.local_url)
  const shown = looking ? 'builtin' : llm.provider
  const change = (key: string, value: unknown): void => send({ cmd: 'settings', changes: { llm: { [key]: value } } })
  const choose = (where: string): void => {
    const ready = where !== 'builtin' || builtin?.models.some((m) => m.key === llm.builtin_model && m.installed)
    setLooking(!ready)
    if (ready && where !== llm.provider) change('provider', where)
  }
  const test = engine.model_test

  return (
    <>
      <Row
        label="Where the model runs"
        hint={
          shown === 'local'
            ? 'A server of your own on this computer or network, such as Ollama or LM Studio: no key, no cost'
            : shown === 'builtin'
              ? 'On this computer, downloaded and run by Pro ATC: no key, no cost, and nothing you say is sent out'
              : 'OpenRouter, with your own key'
        }
      >
        <select value={shown} onChange={(e) => choose(e.target.value)}>
          <option value="openrouter">OpenRouter</option>
          {(builtin?.available || shown === 'builtin') && <option value="builtin">Built-in model</option>}
          <option value="local">Your own server</option>
        </select>
      </Row>
      {shown === 'builtin' && builtin && (
        <>
          {llm.provider !== 'builtin' && (
            <p className="settings-note">
              {llm.provider === 'local' ? 'Your own server' : 'OpenRouter'} stays in use until a model below is
              downloaded. Standard calls and exact readbacks need no model at all.
            </p>
          )}
          {builtin.models.map((m, at) => (
            <BuiltinRow
              key={m.key}
              model={m}
              builtin={builtin}
              inUse={llm.provider === 'builtin'}
              best={at === 0}
              send={send}
            />
          ))}
          {builtin.note && (
            <p className="settings-note bad" role="alert">
              {builtin.note}
            </p>
          )}
          <Row
            label="Use the graphics card"
            hint="Faster, but it takes memory X-Plane may need. Off: four processor cores"
          >
            <Toggle on={llm.builtin_graphics} onChange={(on) => change('builtin_graphics', on)} />
          </Row>
        </>
      )}
      {shown === 'local' && (
        <>
          <Row label="Model" hint="As the server names it, for example llama3.1 or qwen2.5:7b">
            <input
              value={localModel}
              spellCheck={false}
              onChange={(e) => setLocalModel(e.target.value)}
              onBlur={() =>
                localModel.trim() && localModel !== llm.local_model && change('local_model', localModel.trim())
              }
            />
          </Row>
          <Row label="Address" hint="An OpenAI-compatible chat address">
            <input
              value={localUrl}
              spellCheck={false}
              onChange={(e) => setLocalUrl(e.target.value)}
              onBlur={() => localUrl.trim() && localUrl !== llm.local_url && change('local_url', localUrl.trim())}
            />
          </Row>
          {test && (
            <p className={test.enough ? 'settings-note' : 'settings-note bad'} role={test.enough ? undefined : 'alert'}>
              {test.error
                ? `This model could not be tried: ${test.error}`
                : test.enough
                  ? `Tried with ${test.of} ordinary calls: it understood ${test.right}.`
                  : `This model understood only ${test.right} of ${test.of} ordinary calls. Calls will be misunderstood: choose a larger model, or a built-in one.`}
            </p>
          )}
        </>
      )}
      {shown === 'openrouter' && (
        <>
          <Row label="OpenRouter model" hint="Used to understand what you say">
            <input
              value={model}
              spellCheck={false}
              onChange={(e) => setModel(e.target.value)}
              onBlur={() => model.trim() && model !== llm.model && change('model', model.trim())}
            />
          </Row>
          <Row label="OpenRouter key" hint={engine.status.has_key ? 'A key is saved' : 'No key yet'}>
            <button onClick={onKey}>{engine.status.has_key ? 'Replace…' : 'Add…'}</button>
          </Row>
        </>
      )}
    </>
  )
}
