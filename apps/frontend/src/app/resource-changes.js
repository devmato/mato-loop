import { onScopeDispose } from 'vue'

const listeners = new Set()

export function useResourceChanges(listener) {
  listeners.add(listener)
  onScopeDispose(() => listeners.delete(listener))
}

export function dispatchResourceChanges(changes, all) {
  return Promise.allSettled([...listeners].map(async (listener) => listener(changes, all)))
}
