// Opens the app's real page in a real browser, in every window it has and every scene of tests/scenes.py, and looks at it
// as a person would: is anything there, can each control be reached and pressed, is any text cut off, does what opens
// come in front, does the page stand after each press.
//
// The tests of the window (vitest) have no layout: nothing in them can be behind something else, too narrow or off the
// screen. This is where a page that is blank on a phone, a window that opens behind the map or a button nobody can
// press is found.
//
// Usage: npm run build && npm run look [-- --scene <part of a name> --view <name> --shots <folder>]

import { spawn } from 'node:child_process'
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs'
import { cpus, tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { createInterface } from 'node:readline'
import { fileURLToPath } from 'node:url'
import { app, BrowserWindow, ipcMain } from 'electron'
import { lookAt } from './look-page.mjs'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')
const option = (name) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : undefined)
const shots = option('--shots')
if (shots) mkdirSync(shots, { recursive: true })

/** Each window a person can have: its size, which page it is, and what was chosen in it. */
const VIEWS = {
  window: { width: 1180, height: 780 },
  'smallest window': { width: 900, height: 600, kept: { 'proatc-layout': 'strip' } },
  'radio bar': { width: 420, height: 320, query: { view: 'bar' } },
  'smallest radio bar': { width: 320, height: 320, query: { view: 'bar' } },
  phone: { width: 390, height: 780, remote: true },
  'small phone': { width: 320, height: 568, remote: true },
  tablet: { width: 820, height: 1100, remote: true, kept: { 'proatc-layout': 'strip' } }
}

/** The page spoiled on purpose, as it once was, and what has to be found then: a check that finds nothing any more goes on
 *  passing, and nobody notices. */
const SPOILED = [
  {
    view: 'phone',
    css: '.main { flex: 1 !important; height: 200px; min-height: 0 !important }',
    found: /cannot be pressed: it is under/
  },
  { view: 'window', css: '.scrim { z-index: -1 !important }', found: /opens is behind/, press: true },
  { view: 'phone', css: '#root { display: none }', found: /the page is blank/ },
  { view: 'window', css: '.entry input { flex: 0 0 60px !important }', found: /too narrow for its own words/ },
  { view: 'window', css: '.station { width: 20px; overflow: hidden }', found: /is cut off/ }
]

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

/** The engine's side: one line in for a scene, one line out when it is played. */
function startStage() {
  const python = process.env.PROATC_PYTHON
  const [command, ...args] = python ? [python] : ['uv', 'run', '--no-sync', 'python']
  const stage = spawn(command, [...args, '-m', 'tests.scenes'], { cwd: root, stdio: ['pipe', 'pipe', 'inherit'] })
  const answers = []
  const waiting = []
  createInterface({ input: stage.stdout }).on('line', (line) => {
    if (!line.startsWith('{')) return console.log(line)
    const next = waiting.shift()
    if (next) next.resolve(JSON.parse(line))
    else answers.push(JSON.parse(line))
  })
  stage.once('exit', (code) => {
    for (const each of waiting) each.reject(new Error(`the scenes ended (${code})`))
  })
  const answer = () =>
    answers.length > 0
      ? Promise.resolve(answers.shift())
      : new Promise((resolve, reject) => waiting.push({ resolve, reject }))
  return {
    first: answer,
    play: (name) => {
      stage.stdin.write(`${name}\n`)
      return answer()
    },
    end: () => stage.stdin.end()
  }
}

/** What the page asks of the app around it, as src/main answers it. */
let connection = null
const ANSWERS = {
  connection: () => connection,
  'engine-log': () => ({ lines: [], failure: null }),
  'app-version': () => '9.9.9',
  'update-state': () => ({ state: 'none' }),
  'update-check': () => ({ state: 'none' }),
  'view-key': () => 'Ctrl+Shift+B'
}
const ASKED = [
  'reveal', 'choose-folder', 'choose-plan', 'update-install', 'update-open', 'news', 'news-recent', 'news-picture',
  'news-seen', 'exit', 'view', 'bar-height', 'bar-side', 'bar-keyboard'
] // prettier-ignore
for (const name of [...Object.keys(ANSWERS), ...ASKED]) ipcMain.handle(name, () => ANSWERS[name]?.() ?? null)

async function open(name, view, played) {
  const window = new BrowserWindow({
    width: view.width,
    height: view.height,
    useContentSize: true,
    frame: false,
    show: false,
    backgroundColor: '#1b1e26',
    webPreferences: {
      // A phone has no app around its page: nothing but the page and the computer's address.
      preload: view.remote ? undefined : join(root, 'out', 'preload', 'index.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: false,
      partition: `look ${name}` // what is chosen in one window is not in another
    }
  })
  connection = { port: played.port, token: played.token }
  await window.webContents.session.clearStorageData()
  const errors = []
  window.webContents.on('console-message', (event) => {
    if (event.level === 'error') errors.push(event.message)
  })
  window.webContents.on('render-process-gone', (_event, { reason }) => {
    if (reason !== 'clean-exit') errors.push(`the page ended: ${reason}`)
  })
  const once = () =>
    view.remote
      ? window.loadURL(`http://127.0.0.1:${played.remote}/`)
      : window.loadFile(join(root, 'out', 'renderer', 'index.html'), view.query ? { query: view.query } : {})
  // Now and then the browser does not begin to load with many windows opening at once (ERR_FAILED): that is not the page's.
  const load = () => once().catch(() => pause(500).then(once))
  await load()
  const kept = { ...view.kept, ...(view.remote ? { 'proatc-pairing-code': played.device } : {}) }
  if (Object.keys(kept).length > 0) {
    await window.webContents.executeJavaScript(
      `for (const [key, value] of Object.entries(${JSON.stringify(kept)})) localStorage.setItem(key, value)`
    )
    errors.length = 0
    await load()
  }
  return { window, errors }
}

/** What is wrong with one window in one scene. */
async function looked(scene, name, view, played, press, css = '') {
  const { window, errors } = await open(name, view, played)
  if (css) await window.webContents.insertCSS(css)
  await pause(1500) // the state comes every 0.7 s
  const found = await window.webContents.executeJavaScript(`(${lookAt})(${press})`, true)
  for (const error of errors) found.push(`an error in the page: ${error.slice(0, 300)}`)
  if (shots && !press) {
    const image = await window.webContents.capturePage()
    writeFileSync(join(shots, `${scene} - ${name}.png`.replaceAll(/[^\w .-]/g, '')), image.toPNG())
  }
  window.destroy()
  return [...new Set(found)].map((each) => `${scene}, ${name}: ${each}`)
}

/** Everything there is to see of one scene, played on `stage`. */
async function see(stage, scene, turn, wrong) {
  const played = await stage.play(scene)
  const views = Object.entries(VIEWS).filter(([each]) => each === (option('--view') ?? each))
  const found = (await Promise.all(views.map(([name, view]) => looked(scene, name, view, played, false)))).flat()
  // Every button pressed, in one window at a time: what one of them asks of the engine, the others are told too. Two of
  // the windows in each scene, and others in the next, so that all of them come round.
  const pressed = views.filter(
    (_, index) => option('--view') || [turn, turn + 3].some((each) => each % views.length === index)
  )
  for (const [name, view] of pressed) found.push(...(await looked(scene, name, view, played, true)))
  wrong.push(...found)
  for (const each of found) console.error(each)
  const names = pressed.map(([name]) => name).join(' and ')
  console.log(`${scene}: ${views.length} windows looked at, and every button pressed in ${names}`)
  return views.length
}

/** What the check finds on pages that are spoiled: it has to find each. */
async function provenOn(stage, wrong) {
  const played = await stage.play('a plan from SimBrief, the copilot off')
  for (const { view, css, found, press } of SPOILED) {
    const all = await looked('spoiled', view, VIEWS[view], played, Boolean(press), css)
    if (!all.some((each) => found.test(each))) {
      wrong.push(`this check is blind: with ${css} it finds ${JSON.stringify(all)}`)
      console.error(wrong.at(-1))
    }
  }
  console.log(`${SPOILED.length} spoiled pages looked at`)
}

const AT_ONCE = Math.max(2, Math.min(11, Math.floor(cpus().length / 2)))
const LONGEST_MS = 180_000 // for one scene; it takes some fifteen seconds

/** One scene, or the spoiled pages, in this process. The number of things that are wrong. */
async function one(stage, scenes) {
  const wrong = []
  const scene = option('--scene')
  if (process.argv.includes('--spoiled')) await provenOn(stage, wrong)
  else {
    const found = scenes.filter((name) => name.includes(scene))
    if (found.length === 0) wrong.push(`there is no scene "${scene}": ${scenes.join(', ')}`)
    for (const name of found) await see(stage, name, scenes.indexOf(name), wrong)
  }
  return wrong.length
}

/** Each scene in a browser and on an engine of its own, several at once: with all the windows in one browser it stood
 *  still now and then. */
async function all(scenes) {
  const jobs = [['--spoiled'], ...scenes.map((scene) => ['--scene', scene])]
  const passed = process.argv.slice(2)
  let wrong = 0
  const lane = async () => {
    for (let job = jobs.shift(); job; job = jobs.shift()) {
      const child = spawn(process.execPath, [fileURLToPath(import.meta.url), ...job, ...passed], {
        stdio: ['ignore', 'pipe', 'inherit']
      })
      child.stdout.pipe(process.stdout, { end: false })
      const clock = setTimeout(() => {
        console.error(`${job.join(' ')}: not done after ${LONGEST_MS / 1000} s`)
        child.kill('SIGKILL')
      }, LONGEST_MS)
      const code = await new Promise((resolve) => child.once('close', resolve))
      clearTimeout(clock)
      if (code !== 0) wrong += 1
    }
  }
  await Promise.all(Array.from({ length: AT_ONCE }, lane))
  return wrong
}

async function main() {
  const stage = startStage()
  const { scenes } = await stage.first()
  const alone = option('--scene') || process.argv.includes('--spoiled')
  const wrong = alone ? await one(stage, scenes) : await all(scenes)
  stage.end()
  if (!alone)
    console.log(
      wrong > 0
        ? `${wrong} of ${scenes.length} scenes are not right.`
        : `${scenes.length} scenes looked at, and nothing wrong.`
    )
  app.exit(wrong > 0 ? 1 : 0)
}

// Electron shows a window about it and waits for somebody to press OK.
process.on('uncaughtException', (error) => {
  console.error(error)
  app.exit(1)
})
app.setPath('userData', mkdtempSync(join(tmpdir(), 'proatc-look-'))) // nothing of the app that is installed here
app.on('window-all-closed', () => {}) // the next one is opened
app
  .whenReady()
  .then(main)
  .catch((error) => {
    console.error(error)
    app.exit(1)
  })
