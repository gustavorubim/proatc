// The keys and joystick buttons radio calls are on (hotkeys.py), as the window shows them.

import type { Hotkeys } from '../../shared/protocol'

/** Short enough for a call's button: a joystick's button without the joystick's name. */
export function shortKey(label: string): string {
  return label
    .split(' or ')
    .map((one) => one.replace(/^.*, button (\d+)$/, 'Button $1'))
    .join(' or ')
}

/** The key or button an action is on, for its button in the window; empty when it is on none. */
export function keyFor(hotkeys: Hotkeys | null | undefined, action: string): string {
  return (hotkeys?.keys ?? [])
    .filter((key) => key.action === action)
    .map((key) => shortKey(key.label))
    .join(' or ')
}

const NOT_WRITTEN_IN = ['button', 'checkbox', 'color', 'file', 'image', 'radio', 'range', 'reset', 'submit']

/** Whether keys pressed with this focused go into it as text, or choose in it. */
export function writes(element: Element | null): boolean {
  if (!element) return false
  const name = element.tagName.toLowerCase()
  if (name === 'textarea' || name === 'select') return true
  if (name === 'input') return !NOT_WRITTEN_IN.includes((element.getAttribute('type') ?? 'text').toLowerCase())
  return (element as Partial<HTMLElement>).isContentEditable === true
}
