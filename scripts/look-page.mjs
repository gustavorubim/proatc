// Run inside the page by look.mjs: what is wrong with what is shown, in words. It uses nothing from outside itself.

export async function lookAt(press) {
  const wrong = []
  const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
  const words = (element) =>
    (
      element.getAttribute('aria-label') ||
      element.innerText ||
      element.getAttribute('placeholder') ||
      element.title ||
      element.className ||
      element.tagName
    )
      .toString()
      .trim()
      .replaceAll(/\s+/g, ' ')
      .slice(0, 60)
  const shown = (element) => {
    const box = element.getBoundingClientRect()
    return box.width > 0 && box.height > 0 && getComputedStyle(element).visibility !== 'hidden'
  }
  const CONTROLS = 'button, a[href], input, select, textarea, summary, [role="button"], [role="tab"]'

  /** Whether a finger or a mouse on the middle of it meets it, once it is scrolled to. */
  const reachable = (element) => {
    element.scrollIntoView({ block: 'center', inline: 'center' })
    const box = element.getBoundingClientRect()
    const met = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2)
    if (met && (element.contains(met) || (met.contains(element) && met.closest('label') !== null))) return null
    return met ? `under "${words(met)}"` : 'off the screen'
  }

  /** What is wrong with everything inside `part`. */
  const look = (part, where) => {
    for (const element of part.querySelectorAll(CONTROLS)) {
      if (!shown(element) || element.disabled) continue
      if (element.matches('input[type="checkbox"], input[type="radio"]') && element.closest('label')) continue // its label is pressed
      const fault = reachable(element)
      if (fault) wrong.push(`${where}"${words(element)}" cannot be pressed: it is ${fault}`)
    }
    for (const element of part.querySelectorAll('*')) {
      const text = [...element.childNodes].some((node) => node.nodeType === 3 && node.textContent.trim())
      if (!text || !shown(element)) continue
      const style = getComputedStyle(element)
      const cut = style.overflowX !== 'visible' && element.scrollWidth > element.clientWidth + 1
      // Cut off with three dots on purpose: the whole of it is then told when pointed at.
      if (
        cut &&
        !['auto', 'scroll'].includes(style.overflowX) &&
        !(style.textOverflow === 'ellipsis' && element.closest('[title]'))
      )
        wrong.push(`${where}"${words(element)}" is cut off (${element.parentElement.className} ${element.className})`)
    }
    for (const field of part.querySelectorAll('input[placeholder]')) {
      if (!shown(field) || field.value) continue
      const drawn = Object.assign(document.createElement('canvas').getContext('2d'), {
        font: getComputedStyle(field).font
      })
      const style = getComputedStyle(field)
      const room = field.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight)
      if (drawn.measureText(field.placeholder).width > room + 1)
        wrong.push(`${where}the field "${field.placeholder}" is too narrow for its own words`)
    }
    if (document.documentElement.scrollWidth > window.innerWidth + 1)
      wrong.push(`${where}the page is ${document.documentElement.scrollWidth} wide in a window of ${window.innerWidth}`)
  }

  if (document.body.innerText.trim().length < 20) return ['the page is blank']
  if (!press) {
    look(document.body, '')
    return wrong
  }

  /** What lies over the page once something is opened. */
  const opened = () => [...document.querySelectorAll('.dialog')].filter(shown)
  const pressed = new Set()
  const next = (part) =>
    [...part.querySelectorAll('button')].find(
      (button) =>
        shown(button) &&
        !button.disabled &&
        !button.matches('.ptt') &&
        !pressed.has(`${part.className} ${words(button)}`)
    )
  const close = async () => {
    for (let tries = 0; opened().length > 0 && tries < 3; tries += 1) {
      const last = opened().at(-1)
      const way = [...last.querySelectorAll('button')].find((button) =>
        /^(close|cancel|done|not now|continue|ok)\b/i.test(words(button))
      )
      if (way) way.click()
      else last.parentElement.click()
      await pause(60)
    }
    if (opened().length > 0) wrong.push(`"${words(opened().at(-1))}" cannot be closed`)
    return opened().length === 0
  }
  // Each button once, by its words: a list of calls is made anew after each of them.
  for (let count = 0; count < 80; count += 1) {
    const button = next(document.body)
    if (!button) break
    const name = words(button)
    pressed.add(`${document.body.className} ${name}`)
    button.click()
    await pause(80)
    if (document.body.innerText.trim().length < 20) return [...wrong, `the page is blank after "${name}"`]
    for (const dialog of opened()) {
      const box = dialog.getBoundingClientRect()
      const met = document.elementFromPoint(
        Math.min(Math.max(box.left + box.width / 2, 1), window.innerWidth - 2),
        Math.min(Math.max(box.top + Math.min(box.height / 2, 200), 1), window.innerHeight - 2)
      )
      if (!met || !dialog.contains(met)) wrong.push(`what "${name}" opens is behind "${met ? words(met) : 'the edge'}"`)
      look(dialog, `after "${name}": `)
    }
    if (!(await close())) break
  }
  return wrong
}
