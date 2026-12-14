import { expect, it } from 'vitest'
import { automationStatus, automationTiming } from '../src/features/automations/status'

it('distinguishes manual, paused, exhausted and scheduled definitions from running work', () => {
  const automation = { enabled: true, scheduleCount: 0, effectiveState: { enabled: false, activeRunStatus: null, nextRunAt: null } }
  expect(automationStatus(automation).label).toBe('Manuell startbar')
  expect(automationStatus({ ...automation, effectiveState: { enabled: true, nextRunAt: null } }).label).toBe('Wartet auf Webhook')
  automation.scheduleCount = 1
  expect(automationStatus(automation).label).toBe('Keine weiteren Termine')
  automation.effectiveState = { enabled: true, nextRunAt: '2027-01-01T08:00:00Z' }
  expect(automationStatus(automation).label).toBe('Geplant')
  automation.enabled = false
  automation.effectiveState.activeRunStatus = 'running'
  expect(automationStatus(automation).label).toBe('Läuft')
  expect(automationTiming(automation)).toContain('deaktiviert')
  automation.effectiveState.activeRunStatus = 'waiting_approval'
  expect(automationStatus(automation).label).toBe('Freigabe erforderlich')
  automation.effectiveState.activeRunStatus = null
  expect(automationStatus(automation).label).toBe('Deaktiviert')
  automation.enabled = true
  automation.triggers = ['agent_response']
  expect(automationStatus(automation).label).toBe('Wartet auf Ereignisse')
})

it('accepts full definitions after saving without requiring a status round trip', () => {
  expect(automationStatus({ enabled: true, schedules: [] }).label).toBe('Manuell startbar')
  expect(automationStatus({ enabled: false, schedules: [{}] }).label).toBe('Deaktiviert')
})
