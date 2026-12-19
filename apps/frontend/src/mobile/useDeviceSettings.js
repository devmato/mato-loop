import { onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { useQuasar } from 'quasar'
import { device } from './client'

export function useDeviceSettings() {
  const $q = useQuasar()
  const state = shallowRef(null)
  const failed = ref(false)
  const saving = ref(false)
  let revision = 0
  let listener

  async function refresh() {
    const request = ++revision
    try {
      const current = await device.getDeviceState()
      if (request !== revision) return
      state.value = current
      failed.value = false
    } catch {
      if (request === revision) failed.value = true
    }
  }

  async function change(action) {
    if (saving.value) return
    saving.value = true
    try {
      const current = await action()
      revision++
      state.value = current
      failed.value = false
    } catch {
      $q.notify({ type: 'negative', message: 'Die Geräteeinstellung konnte nicht geändert werden.' })
      await refresh()
    } finally {
      saving.value = false
    }
  }

  function foreground() {
    if (!document.hidden) void refresh()
  }

  onMounted(() => {
    if (!device) return
    listener = device.addListener('deviceStateChanged', refresh).catch(() => null)
    document.addEventListener('visibilitychange', foreground)
    void refresh()
  })
  onBeforeUnmount(() => {
    document.removeEventListener('visibilitychange', foreground)
    listener?.then(handle => handle?.remove()).catch(() => {})
  })

  return { state, failed, saving, refresh, change }
}
