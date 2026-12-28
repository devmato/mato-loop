import { reactive, watch } from 'vue'

const TEXT_PAUSE_MS = 1000
const MODEL_WAIT_MS = 15_000

export function useStreamActivity(store, runId) {
  const timing = reactive({ textPaused: false, modelWaitSeconds: 0 })
  const streamingText = () => store.running && store.activity.phase === 'streaming' && store.streamContent

  watch([streamingText, runId], ([text], _, onCleanup) => {
    timing.textPaused = false
    if (!text) return
    const timer = setTimeout(() => { timing.textPaused = true }, TEXT_PAUSE_MS)
    onCleanup(() => clearTimeout(timer))
  }, { immediate: true })

  const waitingSince = () => store.running && store.activity.phase === 'waiting_model' && store.activity.startedAt
  const reasoning = () => store.streamReasoning || store.activity.reasoningLabel
  let start
  watch([waitingSince, runId, streamingText, reasoning], ([since, id, text, progress], [prevSince, prevId], onCleanup) => {
    timing.modelWaitSeconds = 0
    if (!since && !text) return
    // A retry can clear reasoning without delivering any new model output.
    if (text || progress) start = Date.now()
    else if (since !== prevSince || id !== prevId) start = Date.parse(since) || Date.now()
    let timer
    function update() {
      const elapsed = Date.now() - start
      if (elapsed >= MODEL_WAIT_MS) timing.modelWaitSeconds = Math.floor(elapsed / 1000)
      timer = setTimeout(update, elapsed < MODEL_WAIT_MS ? MODEL_WAIT_MS - elapsed : 1000)
    }
    update()
    onCleanup(() => clearTimeout(timer))
  }, { immediate: true })

  return timing
}
