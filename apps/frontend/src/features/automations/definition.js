import { scheduleDraft, schedulePayload } from './schedules'

export function automationDraft(value) {
  return {
    name: value?.name || '', task: value?.task || '', enabled: value?.enabled ?? true,
    action: value?.action ?? 'agent', overlap: value?.overlap ?? 'skip',
    modelId: value?.modelId ?? null, notificationMode: value?.notificationMode ?? 'agent',
    schedules: value?.schedules?.map(scheduleDraft) || []
  }
}

export function automationPayload(form) {
  return {
    name: form.name.trim(), task: form.task.trim(), enabled: form.enabled,
    action: form.action, overlap: form.overlap,
    modelId: form.action === 'notify' ? null : form.modelId,
    notificationMode: form.notificationMode, schedules: form.schedules.map(schedulePayload)
  }
}

export function enabledPayload(saved, enabled) {
  return { ...automationPayload(automationDraft(saved)), enabled, expectedRevision: saved.revision }
}
