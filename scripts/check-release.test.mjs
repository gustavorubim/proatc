import { createHash } from 'node:crypto'
import { describe, expect, it } from 'vitest'
import { expected, wrong } from './check-release.mjs'

const README = expected('1.2.3')
  .filter((name) => /^ProATC-[a-z]/.test(name))
  .map((name) => `https://github.com/o/r/releases/latest/download/${name}`)
  .join('\n')

/** A release as it should be: the two names of an installer are the same file, and the lists have its sum. */
function release() {
  const files = Object.fromEntries(expected('1.2.3').map((name) => [name, Buffer.from(name.replace('-1.2.3', ''))]))
  const entry = (name) =>
    `version: 1.2.3\nfiles:\n  - url: ${name}\n    sha512: ${createHash('sha512').update(files[name]).digest('base64')}\n`
  files['latest.yml'] = Buffer.from(entry('ProATC-1.2.3-windows-x64-setup.exe'))
  files['latest-mac.yml'] = Buffer.from(entry('ProATC-1.2.3-mac-arm64.zip'))
  files['latest-linux.yml'] = Buffer.from(entry('ProATC-1.2.3-linux-x86_64.AppImage'))
  return files
}
const look = (files) => wrong('1.2.3', Object.keys(files), (name) => files[name], README)

describe('the files of a release', () => {
  it('are as they should be', () => expect(look(release())).toEqual([]))

  it.each([
    ['no installer', (files) => void delete files['ProATC-1.2.3-windows-x64-setup.exe'], 'is missing'],
    ['no macOS', (files) => void delete files['ProATC-mac-arm64.dmg'], 'the README links to'],
    ['another file', (files) => void (files['ProATC-1.2.3-mac-arm64.zip'] = Buffer.from('x')), 'is not the file'],
    ['an old copy', (files) => void (files['ProATC-linux-x86_64.AppImage'] = Buffer.from('x')), "another version's"],
    ['an old list', (files) => void (files['latest.yml'] = Buffer.from('version: 1.2.2\n')), 'is not of version']
  ])('are found wrong with %s', (_name, spoil, words) => {
    const files = release()
    spoil(files)
    expect(look(files).join('\n')).toContain(words)
  })
})
