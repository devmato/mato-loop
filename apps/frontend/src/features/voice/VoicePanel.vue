<template>
  <Teleport :to="target" :disabled="!voice.active || !target">
    <section v-if="voice.active" ref="view" tabindex="-1" aria-label="Sprachmodus"
      class="voice-view no-outline col-grow column no-wrap text-center q-px-md">
      <header>
        <h1 class="text-h5 text-weight-medium q-ma-none ellipsis">{{ identity.displayName }}</h1>
        <div class="text-caption app-muted q-mt-xs">
          <span v-if="connected" class="voice-dot bg-positive q-mr-xs" aria-hidden="true" />
          {{ connected ? 'Verbunden' : 'Sprachgespräch' }}
        </div>
      </header>
      <div class="voice-stage col-grow flex flex-center" aria-hidden="true">
        <div class="voice-orb relative-position" :class="[`voice-orb--${voice.muted ? 'muted' : voice.phase}`, { 'voice-orb--pending': approvalPending }]"
          :style="{ '--level': voice.micLevel }" />
      </div>
      <div class="text-subtitle1 text-weight-medium q-mb-md" role="status">{{ phaseLabel }}</div>
      <div class="row justify-center items-center q-gutter-md">
        <q-btn round unelevated size="16px" :color="voice.muted ? 'primary' : undefined" class="app-surface-tonal"
          :icon="voice.muted ? 'mic_off' : 'mic'" :aria-label="voice.muted ? 'Mikrofon an' : 'Stummschalten'"
          :disable="!connected" @click="voice.toggleMute()" />
        <q-btn round flat size="16px" class="app-surface-tonal" icon="volume_off" aria-label="Sprache stoppen" :disable="!connected" @click="voice.interrupt()" />
        <q-btn round flat size="16px" class="app-surface-tonal" icon="keyboard" aria-label="Zum Textchat" :disable="voice.phase === 'closing'" @click="returnToChat" />
        <q-btn round unelevated size="16px" icon="call_end" color="negative" aria-label="Gespräch beenden" :disable="voice.phase === 'closing'" @click="voice.end()" />
      </div>
    </section>
    <div v-if="taskHints.length || activeTask?.runId" :class="voice.active ? 'text-center q-px-md q-mb-sm' : 'row items-center justify-end q-mb-sm'">
      <div v-if="taskHints.length" class="text-caption" :class="{ col: !voice.active }" role="status">
        <div v-for="hint in taskHints" :key="hint">{{ hint }}</div>
      </div>
      <q-btn v-if="activeTask?.runId" flat dense no-caps color="negative" label="Aufgabe stoppen" @click="stopTask(activeTask)" />
    </div>
  </Teleport>
</template>

<script setup>
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api } from 'src/boot/axios'
import { useResourceChanges } from 'src/app/resource-changes'
import { useConfirm } from 'src/composables/confirm'
import { useChatStore } from 'src/features/chat/store'
import { useAgentIdentityStore } from 'stores/agent-identity'
import { useControlCenterStore } from 'stores/control-center'
import { preparePcmAudio } from './pcm'
import { useVoiceStore, voiceViewKey } from './store'
import { notifyError } from 'src/utils/notifications'

const emit = defineEmits(['return-to-chat'])
const chat = useChatStore(), voice = useVoiceStore(), identity = useAgentIdentityStore()
const { target, pendingApproval } = inject(voiceViewKey, {})
const view = ref(null)
watch(view, element => element?.focus({ preventScroll: true }), { flush: 'post' })
const { confirm } = useConfirm()
const starting = ref(false), storedTasks = ref([])
let taskRequest, pendingStart, refreshWhenVisible = false, disposed = false
const taskSessionId = computed(() => chat.sessionVerifying || chat.current?.archived || chat.current?.readOnly ? null : chat.current?.id)
const tasks = computed(() => voice.active && voice.sessionId === chat.current?.id ? voice.tasks : storedTasks.value)
const activeTask = computed(() => tasks.value.find((task) => task.active && task.sessionId === chat.current?.id))
const approvalPending = computed(() => pendingApproval?.value || tasks.value.some(task => task.status === 'waiting_approval'))
const canStartWhileRunning = computed(() => Boolean(activeTask.value))
const taskHints = computed(() => {
  const hints = new Set()
  for (const task of tasks.value) {
    if (task.status === 'waiting_approval') {
      hints.add(voice.active && task.approvalVoiceAllowed && !task.requiresUi
        ? 'Über diese Freigabe kannst du per Sprache oder im Chat entscheiden.'
        : 'Entscheide über diese Freigabe im Chat.')
    } else if (task.status === 'waiting_input') {
      hints.add('Beantworte die Rückfrage hier im Chat.')
    } else if (task.status === 'failed') {
      hints.add('Eine Aufgabe ist fehlgeschlagen. Prüfe den Chat.')
    } else if (task.status === 'outcome_unknown') {
      hints.add('Der Ausgang einer Aufgabe ist unklar. Prüfe den Chat, bevor du sie wiederholst.')
    }
  }
  return [...hints]
})
const connected = computed(() => voice.phase !== 'starting' && voice.phase !== 'closing')
const phaseLabel = computed(() => voice.muted ? 'Mikrofon stumm' : ({
  starting: 'Verbindung wird aufgebaut', listening: 'Ich höre zu', thinking: 'Ich denke nach', speaking: `${identity.displayName} spricht`
})[voice.phase] || 'Verbindung wird beendet')

async function returnToChat() {
  await voice.end()
  await nextTick()
  if (!disposed) emit('return-to-chat')
}
async function start() {
  if (starting.value || voice.active || disposed) return
  starting.value = true
  // Creating a new chat may take longer than the browser's user activation.
  const attempt = { audio: preparePcmAudio() }
  pendingStart = attempt
  try {
    const session = chat.current || await chat.createEmptySession(useControlCenterStore())
    if (!session || pendingStart !== attempt || chat.current?.id !== session.id) return
    pendingStart = null
    await voice.start(session.id, attempt.audio)
  } catch (error) {
    if (!error?.isAxiosError) notifyError(error)
  } finally {
    if (pendingStart === attempt) cancelPendingStart()
    starting.value = false
  }
}
function cancelPendingStart() {
  pendingStart?.audio?.close()
  pendingStart = null
}
async function stopTask(task) {
  if (!await confirm('Soll der Sprachauftrag gestoppt werden? Bereits ausgeführte Aktionen werden nicht rückgängig gemacht.', 'Aufgabe stoppen', { okLabel: 'Stoppen', okColor: 'negative' })) return
  await api.post(`/sessions/${task.sessionId}/runs/${task.runId}/cancel`)
}
async function refreshTasks(config = {}) {
  const id = taskSessionId.value
  if (disposed || starting.value || voice.active || !id) return
  refreshWhenVisible = document.hidden
  if (refreshWhenVisible) return
  taskRequest?.abort()
  const request = new AbortController()
  taskRequest = request
  try {
    const { data } = await api.get(`/sessions/${id}/voice/tasks`, { ...config, signal: request.signal })
    if (request.signal.aborted || taskSessionId.value !== id || voice.active) return
    storedTasks.value = data.tasks
  } catch (error) {
    if (request.signal.aborted || taskSessionId.value !== id || voice.active) return
    if (!error?.isAxiosError) notifyError(error)
  } finally {
    if (taskRequest === request) taskRequest = null
  }
}
watch(() => chat.current?.id, (id) => {
  if (voice.active && voice.sessionId !== id) void voice.end()
  storedTasks.value = []
}, { immediate: true })
watch([taskSessionId, () => voice.active, starting], ([id, active, isStarting]) => {
  taskRequest?.abort()
  if (id && !active && !isStarting) void refreshTasks({ suppressErrorToast: true })
}, { immediate: true })
useResourceChanges((changes, all) => {
  if (all || changes.some((change) => change.resource === 'voice_tasks' && change.sessionId === taskSessionId.value)) {
    return refreshTasks({ suppressErrorToast: true })
  }
})
onBeforeUnmount(() => {
  disposed = true
  cancelPendingStart()
  document.removeEventListener('visibilitychange', onVisibilityChange)
  window.removeEventListener('pagehide', cancelPendingStart)
  taskRequest?.abort()
  if (voice.active) void voice.end()
})
function onVisibilityChange() {
  if (document.hidden) cancelPendingStart()
  else if (refreshWhenVisible) void refreshTasks({ suppressErrorToast: true })
}
onMounted(() => {
  document.addEventListener('visibilitychange', onVisibilityChange)
  window.addEventListener('pagehide', cancelPendingStart)
})
defineExpose({ start, starting, canStartWhileRunning })
</script>

<style scoped lang="scss">
.voice-view {
  padding-block: clamp(16px, 5dvh, 56px);
  overflow-wrap: anywhere;
}
.voice-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 50%;
}
.voice-stage {
  container-type: size;
  min-height: 80px;
}
@media (max-height: 740px) {
  .voice-view { padding-block: 1.5dvh; }
}
@media (max-height: 620px) {
  .voice-view:has(.voice-orb--pending) header { display: none; }
}
.voice-orb {
  --tone: var(--q-primary);
  --glow: color-mix(in srgb, var(--tone) 32%, transparent);
  width: min(68cqw, 70cqh, 340px);
  aspect-ratio: 1;
  border-radius: 50%;
  background: radial-gradient(circle at 32% 24%, #fff9, transparent 38%),
    radial-gradient(ellipse at 68% 88%, color-mix(in srgb, var(--tone), #bf9bff 65%), transparent 58%),
    linear-gradient(145deg, color-mix(in srgb, var(--tone), #7fffea 68%), var(--tone) 62%, color-mix(in srgb, var(--tone), #18134a 45%));
  box-shadow: inset 0 0 24px #fff7, 0 0 42px var(--glow), 0 2vh 100px var(--glow);
  scale: calc(1 + .14 * var(--level));
  transition: scale 130ms ease-out, opacity .4s, filter .4s;
  animation: voice-breathe 5s ease-in-out infinite alternate;
}
.voice-orb::before {
  content: '';
  position: absolute;
  inset: 3%;
  border-radius: inherit;
  background: radial-gradient(ellipse at 24% 72%, #fffa, transparent 40%),
    radial-gradient(ellipse at 80% 34%, #fff6, transparent 46%);
  animation: voice-drift 24s linear infinite;
}
.voice-orb--thinking::before { animation-duration: 8s; }
.voice-orb--speaking { animation: voice-speak 1.65s ease-in-out infinite; }
.voice-orb--starting, .voice-orb--closing { opacity: .55; }
.voice-orb--muted {
  filter: saturate(.12);
  opacity: .7;
  &, &::before { animation-play-state: paused; }
}
.voice-orb--pending {
  --tone: var(--q-warning);
  outline: 2px solid var(--glow);
  outline-offset: 8px;
}
@keyframes voice-breathe { from { transform: scale(.96); } to { transform: scale(1.025); } }
@keyframes voice-drift { to { transform: rotate(1turn); } }
@keyframes voice-speak {
  0%, 100% { transform: scale(.98); }
  22% { transform: scale(1.055, 1.09); }
  44% { transform: scale(1, .99); }
  68% { transform: scale(1.06, 1.035); }
}
@media (prefers-reduced-motion: reduce) {
  .voice-orb, .voice-orb::before { animation: none; transition: none; scale: none; }
}
</style>
