import { describe, expect, it } from 'vitest'
import type { PlanFile, PlanFiles } from '../../shared/protocol'
import { enRoute, planCycle, planGroups, rememberPlanFrom, savedPlanFrom, whenSaved } from './planFiles'

const file = (name: string, origin: string, destination: string, more: Partial<PlanFile> = {}): PlanFile => ({
  file: name,
  name: `${name}.fms`,
  saved: 0,
  origin,
  destination,
  ...more
})

describe('the plan files', () => {
  it('say when they were saved as a person would', () => {
    const now = new Date(2027, 0, 1, 15, 0)
    const at = (...when: [number, number, number, number, number]): string =>
      whenSaved(new Date(...when).getTime() / 1000, now)
    expect(at(2027, 0, 1, 9, 5)).toBe('today 09:05')
    expect(at(2026, 11, 31, 23, 59)).toBe('yesterday 23:59') // over the turn of the year
    expect(at(2026, 11, 28, 12, 0)).toBe('28 Dec')
    expect(at(2026, 4, 2, 12, 0)).toBe('2 May 2026')
    expect(whenSaved(new Date(2027, 2, 3, 12, 0).getTime() / 1000, new Date(2027, 5, 1))).toBe('3 Mar')
  })

  it('leaving from where the aircraft is come first, and are found by airport and by name', () => {
    const files: PlanFiles = {
      type: 'plan_files',
      folder: true,
      more: 0,
      at: 'KJAX',
      files: [file('a', 'EGLL', 'EHAM'), file('b', 'KJAX', 'KMIA', { here: true }), file('trip', 'KATL', 'KMIA')]
    }
    const found = (typed: string): string[][] =>
      planGroups(files, typed).map((group) => [group.title, ...group.files.map((each) => each.file)])
    expect(found('')).toEqual([
      ['From KJAX, where the aircraft is', 'b'],
      ['Other plans', 'a', 'trip']
    ])
    expect(found(' kmia ')).toEqual([
      ['From KJAX, where the aircraft is', 'b'],
      ['Other plans', 'trip']
    ])
    expect(found('katl kmia')).toEqual([['', 'trip']])
    expect(found('trip.fms')).toEqual([['', 'trip']])
    expect(found('zzzz')).toEqual([])
    expect(planGroups(null, '')).toEqual([])
  })

  it('name the cycle they were made on, and how it stands to the sim’s', () => {
    expect(planCycle(undefined, '2612')).toBe('')
    expect(planCycle('2612', '2612')).toBe('AIRAC 2612')
    expect(planCycle('2612', '')).toBe('AIRAC 2612')
    expect(planCycle('2513', '2601')).toBe('AIRAC 2513, older than the sim’s')
    expect(planCycle('2613', '2612')).toBe('AIRAC 2613, newer than the sim’s')
  })

  it('show the route without the departure and the arrival, which have lines of their own', () => {
    expect(enRoute(file('a', 'A', 'B', { route: 'SID1 FIX J1 END STAR2', sid: 'SID1', star: 'STAR2' }))).toBe(
      'FIX J1 END'
    )
    expect(enRoute(file('a', 'A', 'B', { route: 'SID1 STAR2', sid: 'SID1', star: 'STAR2' }))).toBe('direct')
    expect(enRoute(file('a', 'A', 'B'))).toBe('direct')
  })
})

describe('where plans come from', () => {
  it('is SimBrief, also where nothing can be remembered', () => {
    expect(savedPlanFrom()).toBe('simbrief') // no storage here
    expect(() => rememberPlanFrom('file')).not.toThrow()
  })
})
