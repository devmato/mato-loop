import { ref, watch } from 'vue'

const TEXT_PAUSE_MS = 1000

export function useStreamActivity(store, runId) {
  const textPaused = ref(false)
  const streamingText = () => store.running && store.activity.phase === 'streaming' && store.streamContent

  watch([streamingText, runId], ([text], _, onCleanup) => {
    textPaused.value = false
    if (!text) return
    const timer = setTimeout(() => { textPaused.value = true }, TEXT_PAUSE_MS)
    onCleanup(() => clearTimeout(timer))
  }, { immediate: true })

  return textPaused
}
