import { reactive, watch } from 'vue'

const TEXT_PAUSE_MS = 1000

export function useStreamActivity(store, runId) {
  const timing = reactive({ textPaused: false, modelWaitSeconds: null })
  const streamingText = () => store.running && store.activity.phase === 'streaming' && store.streamContent

  watch([streamingText, runId], ([text], _, onCleanup) => {
    timing.textPaused = false
    if (!text) return
    const timer = setTimeout(() => { timing.textPaused = true }, TEXT_PAUSE_MS)
    onCleanup(() => clearTimeout(timer))
  }, { immediate: true })

  const recovering = () => store.running && (
    store.reconnecting || store.activity.phase === 'reconnecting' || (
      store.activity.phase === 'waiting_model' && store.activity.providerAttempt > 1
      && !store.streamReasoning && !store.activity.reasoningLabel
    )
  )
  watch([recovering, runId], ([waiting], _, onCleanup) => {
    timing.modelWaitSeconds = waiting ? 0 : null
    if (!waiting) return
    const start = Date.now()
    const timer = setInterval(() => {
      timing.modelWaitSeconds = Math.floor((Date.now() - start) / 1000)
    }, 1000)
    onCleanup(() => clearInterval(timer))
  }, { immediate: true })

  return timing
}
