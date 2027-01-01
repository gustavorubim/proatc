// Looks for known vulnerabilities in what ships to users: the npm packages in the app and the engine's Python packages.
// Run every week (audit.yml), and on a pull request that changes a locked version (ci.yml).
//
//   node scripts/audit.mjs npm      what the app and its window are made of
//   node scripts/audit.mjs python   what the engine is made of
//
// Which npm packages ship is worked out here, not kept in a list: a list left out the PDF reader when it was added.
// Advisories in the tools that only build the app reach no user; `npm audit` lists those.

import { spawnSync } from 'node:child_process'
import { readdirSync, readFileSync } from 'node:fs'
import { join, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('..', import.meta.url))

/** The package an import is of: 'react-dom/client' is react-dom. Null for this app's own files and Node's. */
export function packageOf(specifier) {
  if (/^[./]|^node:/.test(specifier)) return null
  return specifier
    .split('/')
    .slice(0, specifier.startsWith('@') ? 2 : 1)
    .join('/')
}

export function importsOf(source) {
  const said = source.matchAll(/(?:\bfrom|\bimport)\s*\(?\s*['"]([@\w./:-]+)['"]/g)
  return [...said].map((found) => packageOf(found[1])).filter(Boolean)
}

/** Where the package `name` is found from the package at `from`, as Node looks for it. */
function placeOf(name, from, lock) {
  for (let folder = from; ; folder = folder.slice(0, Math.max(folder.lastIndexOf('/node_modules/'), 0))) {
    const place = `${folder}${folder && '/'}node_modules/${name}`
    if (lock.packages[place]) return place
    if (!folder) return null
  }
}

/** Every package with code in the installed app, by its place in the lock file: what the app's code imports and
 * package.json's dependencies, and what those bring. Electron is itself only: what it brings downloads it at build time. */
export function shipped(sources, dependencies, lock) {
  const names = [...sources.flatMap(importsOf), ...Object.keys(dependencies)]
  const places = new Set(names.map((name) => placeOf(name, '', lock)))
  if (places.has(null))
    throw new Error(`Not in the lock file: ${names.filter((name) => !placeOf(name, '', lock)).join()}`)
  for (const place of places) {
    if (place === 'node_modules/electron') continue
    for (const name of Object.keys(lock.packages[place].dependencies ?? {})) {
      const brought = placeOf(name, place, lock)
      if (brought) places.add(brought)
    }
  }
  return places
}

/** The advisories against the packages at these places, as lines to print. */
export function advisories(report, places) {
  return Object.entries(report.vulnerabilities)
    .filter(([, found]) => found.nodes.some((place) => places.has(place)))
    .flatMap(([name, found]) =>
      found.via
        .filter((via) => typeof via === 'object')
        .map((via) => `${name}: ${via.severity} ${via.title} ${via.url} (affects ${via.range})`)
    )
}

export function sources() {
  return readdirSync(join(ROOT, 'src'), { recursive: true })
    .filter((path) => /\.tsx?$/.test(path) && !/\.test\.tsx?$/.test(path) && !path.startsWith(`testing${sep}`))
    .map((path) => readFileSync(join(ROOT, 'src', path), 'utf8'))
}

/** A program's output. `npm audit` ends with an error when it finds anything, so that is not looked at here. */
function run(command, args, options = {}) {
  // npm is a script on Windows, which only a shell runs. Every argument is written here: none comes from outside.
  const line = process.platform === 'win32' ? [[command, ...args].join(' '), []] : [command, args]
  const done = spawnSync(...line, { cwd: ROOT, encoding: 'utf8', shell: process.platform === 'win32', ...options })
  if (done.error) throw done.error
  return done
}

function auditNpm() {
  const lock = JSON.parse(readFileSync(join(ROOT, 'package-lock.json'), 'utf8'))
  const { dependencies } = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'))
  const places = shipped(sources(), dependencies, lock)
  const report = JSON.parse(run('npm', ['audit', '--json']).stdout)
  if (report.error || !report.vulnerabilities)
    throw new Error(`npm audit gave no answer: ${JSON.stringify(report).slice(0, 500)}`)
  const found = advisories(report, places)
  console.log(found.length ? found.join('\n') : `No advisories for: ${[...places].sort().join(', ')}`)
  return found.length === 0
}

function auditPython() {
  const locked = ['export', '--frozen', '--no-dev', '--no-hashes', '--no-emit-project', '--format', 'requirements-txt']
  const exported = run('uv', [...locked, '-o', 'requirements-audit.txt'])
  if (exported.status !== 0) throw new Error(exported.stderr)
  const audit = ['pip-audit@2.10.1', '--requirement', 'requirements-audit.txt', '--disable-pip', '--no-deps']
  return run('uvx', audit, { stdio: 'inherit' }).status === 0
}

const audits = { npm: auditNpm, python: auditPython }
if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const audit = audits[process.argv[2]]
  if (!audit) throw new Error(`Say which: ${Object.keys(audits).join(' or ')}`)
  if (!audit()) process.exit(1)
}
