// Radio calls on keys, key combinations and joystick buttons: recorded by pressing them. The engine hears the press
// (hotkeys.py), wherever the focus is; this only asks for it and shows what there is.

import { useEffect, useState } from 'react'
import type { Command, HotkeyAction, Hotkeys } from '../../shared/protocol'
import { Row } from './Row'

type Send = (command: Command) => void

/** The actions under their headings, in the engine's order. */
export function grouped(actions: HotkeyAction[]): [string, HotkeyAction[]][] {
  const groups = new Map<string, HotkeyAction[]>()
  for (const action of actions) groups.set(action.group, [...(groups.get(action.group) ?? []), action])
  return [...groups]
}

/** While a press is recorded it must not also work the window: Space or Enter would click the button just clicked. */
function useKeysHeldBack(active: boolean): void {
  useEffect(() => {
    if (!active) return
    const hold = (event: KeyboardEvent): void => {
      event.preventDefault()
      event.stopPropagation()
    }
    const names = ['keydown', 'keypress', 'keyup'] as const
    for (const name of names) window.addEventListener(name, hold, true)
    return () => {
      for (const name of names) window.removeEventListener(name, hold, true)
    }
  }, [active])
}

export function HotkeySettings({
  hotkeys,
  actions,
  ready,
  unheard,
  send
}: {
  hotkeys: Hotkeys
  actions: HotkeyAction[]
  ready: boolean
  /** Why keys are not heard on this computer, when they are not. Joystick buttons still are. */
  unheard?: string
  send: Send
}) {
  const [chosen, setChosen] = useState('next')
  const { keys, recording, replaces, note } = hotkeys
  const listening = recording !== null
  const adding = listening && !replaces
  useKeysHeldBack(listening)
  useEffect(() => {
    send({ cmd: 'hotkey_actions' })
  }, [send])
  // A recording belongs to this screen: closed, there is nothing to say what the next key pressed would become.
  useEffect(() => {
    return () => {
      send({ cmd: 'cancel_hotkey' })
    }
  }, [send])

  const cancel = (
    <button className="ghost" onClick={() => send({ cmd: 'cancel_hotkey' })}>
      Cancel
    </button>
  )
  return (
    <>
      <h3>Hotkeys</h3>
      <div className="setting-hint">
        Radio calls on a key, a combination of keys or a joystick button. They work while X-Plane has the focus, and
        X-Plane still gets the key. A call goes out only when it is one of those on offer.
      </div>
      {unheard && <div className="setting-hint hotkey-note">{unheard} A joystick button works.</div>}
      {keys.map((key) => {
        const changing = listening && replaces === key.on
        return (
          <Row
            key={key.on}
            label={key.name}
            hint={
              changing
                ? 'Press the new key, combination or joystick button now. Esc cancels.'
                : key.types
                  ? 'Also sent when this key is typed in another program. With Ctrl or Alt, or as a function key, it is not'
                  : undefined
            }
          >
            <kbd>{changing ? '…' : key.label}</kbd>
            {changing ? (
              cancel
            ) : (
              <>
                <button
                  disabled={!ready || listening}
                  aria-label={`Change the hotkey for ${key.name}`}
                  onClick={() => send({ cmd: 'record_hotkey', action: key.action, replaces: key.on })}
                >
                  Change
                </button>
                <button
                  className="ghost"
                  disabled={listening}
                  aria-label={`Remove the hotkey for ${key.name}`}
                  onClick={() => send({ cmd: 'remove_hotkey', on: key.on })}
                >
                  Remove
                </button>
              </>
            )}
          </Row>
        )
      })}
      <Row
        label={keys.length ? 'Add another' : 'Add a hotkey'}
        hint={
          adding
            ? 'Press the key, combination or joystick button now. Esc cancels.'
            : 'Choose what it does, press Record, then press the key or button'
        }
      >
        <select
          aria-label="What the hotkey does"
          value={adding ? recording : chosen}
          disabled={listening}
          onChange={(event) => setChosen(event.target.value)}
        >
          {grouped(actions).map(([group, members]) => (
            <optgroup key={group} label={group}>
              {members.map((action) => (
                <option key={action.id} value={action.id}>
                  {action.name}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
        {adding ? (
          cancel
        ) : (
          <button
            className="primary"
            disabled={!ready || listening || actions.length === 0}
            onClick={() => send({ cmd: 'record_hotkey', action: chosen })}
          >
            Record
          </button>
        )}
      </Row>
      <div className="setting-hint hotkey-note" role="status">
        {note}
      </div>
    </>
  )
}
