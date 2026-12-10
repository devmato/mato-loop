import { computed, onScopeDispose, ref, watch } from 'vue'
import { useResourceChanges } from 'src/app/resource-changes'
import { useAuthStore } from 'stores/auth'
import { useProviderStore } from './store'

export function quotaWindowLabel(seconds) {
  if (seconds === 604800) return 'Woche'
  if (!seconds) return null
  if (seconds % 86400 === 0) return `${seconds / 86400} T.`
  if (seconds % 3600 === 0) return `${seconds / 3600} h`
  if (seconds % 60 === 0) return `${seconds / 60} Min.`
  return `${seconds} Sek.`
}

export function useAccountQuota(providerId, sessionId = () => null, { keepExpiredWindows = false } = {}) {
  const providers = useProviderStore()
  const auth = useAuthStore()
  const entry = computed(() => providers.accountQuota(providerId.value))
  const now = ref(Date.now())
  let timer
  watch([providerId, () => auth.userId, sessionId], ([id, owner]) => {
    if (id && owner) void providers.fetchAccountQuota(id)
  }, { immediate: true })
  useResourceChanges((changes, all) => {
    const id = providerId.value
    if (id && (all || changes.some(change => change.providerId === id
      && (change.resource === 'provider_quota' || change.resource === 'provider_quota_connection')))) {
      return providers.fetchAccountQuota(id)
    }
  })
  watch(() => entry.value?.data, function tick(data) {
    window.clearTimeout(timer)
    now.value = Date.now()
    if (!data) return
    const deadlines = [Date.parse(data.freshUntil), ...data.windows.map(item => item.resetAt * 1000)]
    const next = Math.min(...deadlines.filter(time => time > now.value))
    if (Number.isFinite(next)) timer = window.setTimeout(() => tick(data), Math.min(next - now.value, 2147483647))
  }, { immediate: true, flush: 'sync' })
  onScopeDispose(() => window.clearTimeout(timer))

  return computed(() => {
    const current = entry.value
    if (!current?.data) return current
    const { data } = current
    return { ...current, data: {
      ...data,
      stale: data.stale || now.value >= Date.parse(data.freshUntil),
      windows: data.windows.flatMap(item => !item.resetAt || item.resetAt * 1000 > now.value
        ? [item] : keepExpiredWindows ? [{ ...item, remainingPercent: null }] : [])
    } }
  })
}
