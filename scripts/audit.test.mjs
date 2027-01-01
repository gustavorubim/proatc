import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { advisories, importsOf, packageOf, shipped, sources } from './audit.mjs'

describe('what ships in the app', () => {
  it('is known by what the code imports', () => {
    expect(packageOf('react-dom/client')).toBe('react-dom')
    expect(packageOf('@fontsource-variable/nunito')).toBe('@fontsource-variable/nunito')
    const code = `import a from './a'\nimport { join } from 'node:path'\nimport x from 'made-up/deep'\nimport 'styles-only'\nawait import('late')`
    expect(importsOf(code)).toEqual(['made-up', 'styles-only', 'late'])
    expect(importsOf(`const label = "Flight plan from", key = 'plan-from', other = 'x'`)).toEqual([]) // words, not imports
  })

  it('includes what the packages bring, at the version they bring, and nothing that only builds the app', () => {
    const lock = {
      packages: {
        'node_modules/electron': { dependencies: { downloader: '1' } },
        'node_modules/downloader': {},
        'node_modules/updater': { dependencies: { semver: '7' } },
        'node_modules/updater/node_modules/semver': { dependencies: { small: '1' } },
        'node_modules/semver': {},
        'node_modules/small': {},
        'node_modules/bundler': {}
      }
    }
    const places = shipped([`import { app } from 'electron'`], { updater: '1' }, lock)
    expect([...places].sort()).toEqual([
      'node_modules/electron', 'node_modules/small', 'node_modules/updater', 'node_modules/updater/node_modules/semver'
    ]) // prettier-ignore
    const via = [{ severity: 'high', title: 'a hole', url: 'x', range: '<2' }]
    const report = {
      vulnerabilities: {
        semver: { nodes: ['node_modules/semver'], via },
        small: { nodes: ['node_modules/small'], via },
        updater: { nodes: ['node_modules/updater'], via: ['small'] }
      }
    }
    expect(advisories(report, places)).toEqual(['small: high a hole x (affects <2)'])
  })

  it('has Electron, React and the PDF reader in it today', () => {
    const lock = JSON.parse(readFileSync(new URL('../package-lock.json', import.meta.url), 'utf8'))
    const { dependencies } = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
    const places = shipped(sources(), dependencies, lock)
    for (const name of ['electron', 'react', 'react-dom', 'pdfjs-dist', 'electron-updater'])
      expect(places).toContain(`node_modules/${name}`)
  })
})
