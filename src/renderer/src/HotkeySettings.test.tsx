import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { EngineMessage, EngineState, HotkeyAction, Hotkeys } from '../../shared/protocol'
import { grouped, HotkeySettings } from './HotkeySettings'
import { keyFor, shortKey, writes } from './hotkeys'
import { initialStore, reduce } from './store'

const actions: HotkeyAction[] = [
  { id: 'next', name: 'The highlighted call', group: 'Calls on the screen' },
  { id: 'place:1', name: 'Call 1 on the screen', group: 'Calls on the screen' },
  { id: 'call:Say again', name: 'Say again', group: 'Answers' }
]
const f5 = { action: 'call:Say again', on: 'key::f5', label: 'F5', name: 'Say again', types: false }
const one = { action: 'next', on: 'key::vk49', label: '1', name: 'The highlighted call', types: true }
const none: Hotkeys = { keys: [], recording: null, replaces: null, note: '' }

const draw = (over: Partial<Hotkeys> = {}, more: { ready?: boolean; unheard?: string } = {}): string =>
  renderToStaticMarkup(
    <HotkeySettings hotkeys={{ ...none, ...over }} actions={actions} ready send={() => undefined} {...more} />
  )

describe('hotkeys in the settings', () => {
  it('starts with none, and with a Record button', () => {
    const page = draw()
    expect(page).toContain('Add a hotkey')
    expect(page).toMatch(/<button class="primary">Record</)
    expect(page).toContain('<optgroup label="Calls on the screen">')
    expect(page).not.toContain('<kbd>')
  })

  it('lists each with its key, to change or remove', () => {
    const page = draw({ keys: [f5, one] })
    expect(page).toContain('<kbd>F5</kbd>')
    expect(page).toContain('aria-label="Change the hotkey for Say again"')
    expect(page).toContain('aria-label="Remove the hotkey for The highlighted call"')
    expect(page.match(/typed in another program/g)).toHaveLength(1) // the letter, not the function key
  })

  it('says to press the key while one is recorded, and offers nothing else but to cancel', () => {
    const adding = draw({ keys: [f5], recording: 'next' })
    expect(adding).toContain('Press the key, combination or joystick button now')
    expect(adding).toContain('>Cancel<')
    expect(adding).not.toContain('>Record<')
    expect(adding).toMatch(/disabled=""[^>]*>Change</)
    const changing = draw({ keys: [f5, one], recording: 'next', replaces: 'key::vk49' })
    expect(changing).toContain('Press the new key')
    expect(changing.match(/>Cancel</g)).toHaveLength(1)
  })

  it('says what came of the last one, and when keys are not heard here', () => {
    expect(draw({ note: 'F5 was “Say again” and is now “Read back”.' })).toContain('is now “Read back”')
    expect(draw({}, { unheard: 'This is a Wayland session.' })).toContain('A joystick button works')
    expect(draw({}, { ready: false })).toMatch(/disabled=""[^>]*>Record</)
  })

  it('keeps the groups in the order they come', () => {
    expect(grouped(actions).map(([group, members]) => [group, members.length])).toEqual([
      ['Calls on the screen', 2],
      ['Answers', 1]
    ])
  })
})

describe('the key on a button', () => {
  it('leaves out the joystick’s name', () => {
    expect(shortKey('Honeycomb Alpha, left, button 12')).toBe('Button 12')
    expect(shortKey('Ctrl+1 or Yoke, button 3')).toBe('Ctrl+1 or Button 3')
    expect(keyFor({ ...none, keys: [f5, { ...f5, on: 'button:3:Yoke', label: 'Yoke, button 4' }] }, f5.action)).toBe(
      'F5 or Button 4'
    )
    expect(keyFor(undefined, 'tune')).toBe('')
  })
})

describe('typing in the window', () => {
  const field = (tagName: string, type: string | null = null): Element =>
    ({ tagName, getAttribute: () => type }) as unknown as Element
  it('is known by what has the keyboard', () => {
    for (const element of [field('INPUT'), field('INPUT', 'text'), field('TEXTAREA'), field('SELECT')])
      expect(writes(element)).toBe(true)
    for (const element of [null, field('BUTTON'), field('BODY'), field('INPUT', 'range'), field('INPUT', 'checkbox')])
      expect(writes(element)).toBe(false)
  })
})

describe('the store', () => {
  it('takes the hotkeys as they change, without waiting for the next state', () => {
    const message = { type: 'hotkeys', ...none, recording: 'next' } as EngineMessage
    expect(reduce(initialStore, { type: 'message', message }).engine).toBeNull()
    const store = { ...initialStore, engine: { hotkeys: none } as unknown as EngineState }
    expect(reduce(store, { type: 'message', message }).engine?.hotkeys).toEqual({ ...none, recording: 'next' })
  })
})
