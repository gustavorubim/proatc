import { type SubmitEvent, useState } from 'react'
import type { KeyChecked } from '../../shared/protocol'

/** The OpenRouter key: entered, tested with OpenRouter, and only then called saved. */
export function KeyDialog({
  hasKey,
  checked,
  onSave,
  onClose
}: {
  hasKey: boolean
  /** What became of the key last sent; null while none was, or while it is being tested. */
  checked: KeyChecked | null
  onSave: (key: string) => void
  onClose: () => void
}) {
  const [key, setKey] = useState('')
  const [sent, setSent] = useState(false)
  const testing = sent && !checked
  const submit = (event: SubmitEvent): void => {
    event.preventDefault()
    if (!key.trim() || testing) return
    setSent(true)
    onSave(key.trim())
  }
  const done = sent && checked?.saved
  return (
    <div className="scrim" onClick={onClose}>
      <form className="dialog" onClick={(event) => event.stopPropagation()} onSubmit={submit}>
        <h2>OpenRouter key</h2>
        <p>
          {hasKey
            ? 'A key is already saved. Enter a new one to replace it.'
            : 'Without a key the calls to click work; spoken and typed calls are not understood.'}{' '}
          The key is stored in the <code>.env</code> file next to the engine and is sent only to OpenRouter.
        </p>
        {!done && (
          <input
            type="password"
            autoFocus
            placeholder="sk-or-…"
            value={key}
            onChange={(event) => {
              setKey(event.target.value)
              setSent(false)
            }}
            autoComplete="off"
            spellCheck={false}
          />
        )}
        {(testing || (sent && checked)) && (
          <p className={checked?.works === false ? 'key-result key-bad' : 'key-result'} role="status">
            {testing ? 'Testing the key…' : checked?.text}
          </p>
        )}
        <div className="row">
          {done ? (
            <button type="button" className="primary" autoFocus onClick={onClose}>
              Done
            </button>
          ) : (
            <>
              <button type="button" className="ghost" onClick={onClose}>
                Cancel
              </button>
              <button type="submit" className="primary" disabled={!key.trim() || testing}>
                Save key
              </button>
            </>
          )}
        </div>
      </form>
    </div>
  )
}
