// Checks the files of a published release: all of them are there, and each is the one the app's update list names.
//
// Usage: node scripts/check-release.mjs <folder with the release's files> <tag>

import { createHash } from 'node:crypto'
import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const LISTS = ['latest.yml', 'latest-mac.yml', 'latest-linux.yml']

export function expected(version) {
  return [
    `ProATC-${version}-windows-x64-setup.exe`,
    `ProATC-${version}-windows-x64-setup.exe.blockmap`,
    `ProATC-${version}-mac-arm64.dmg`,
    `ProATC-${version}-mac-arm64.zip`,
    `ProATC-${version}-linux-x86_64.AppImage`,
    'ProATC-windows-x64-setup.exe',
    'ProATC-mac-arm64.dmg',
    'ProATC-linux-x86_64.AppImage',
    ...LISTS
  ]
}

/** What is wrong with the files, in words. `read` gives the bytes of one. */
export function wrong(version, names, read, readme) {
  const found = expected(version)
    .filter((name) => !names.includes(name))
    .map((name) => `${name} is missing`)
  const sum = (name) => createHash('sha512').update(read(name)).digest('base64')
  for (const list of LISTS.filter((name) => names.includes(name))) {
    const text = read(list).toString('utf8')
    if (!text.includes(`version: ${version}\n`)) found.push(`${list} is not of version ${version}`)
    const files = [...text.matchAll(/url: (\S+)\s+sha512: (\S+)/g)]
    if (files.length === 0) found.push(`${list} names no file`)
    for (const [, name, sha512] of files) {
      if (!names.includes(name)) found.push(`${list} names ${name}, which is not there`)
      else if (sum(name) !== sha512) found.push(`${name} is not the file ${list} names`)
    }
  }
  for (const [name, versioned] of [
    ['ProATC-windows-x64-setup.exe', `ProATC-${version}-windows-x64-setup.exe`],
    ['ProATC-mac-arm64.dmg', `ProATC-${version}-mac-arm64.dmg`],
    ['ProATC-linux-x86_64.AppImage', `ProATC-${version}-linux-x86_64.AppImage`]
  ]) {
    if (names.includes(name) && names.includes(versioned) && sum(name) !== sum(versioned))
      found.push(`${name} is another version's`)
  }
  const links = [...readme.matchAll(/releases\/latest\/download\/([\w.-]+)/g)].map(([, name]) => name)
  if (links.length === 0) found.push('the README has no link to a download')
  for (const name of new Set(links))
    if (!names.includes(name)) found.push(`the README links to ${name}, which is not there`)
  return found
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const [folder, tag] = process.argv.slice(2)
  const readme = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'README.md'), 'utf8')
  const found = wrong(tag.replace(/^v/, ''), readdirSync(folder), (name) => readFileSync(join(folder, name)), readme)
  for (const each of found) console.error(each)
  if (found.length > 0) process.exit(1)
  console.log('Every file of the release is there, and is the one it should be.')
}
