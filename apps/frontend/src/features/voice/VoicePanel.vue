<template>
  <Teleport v-if="voice.active" :to="target" :disabled="!target">
    <section ref="view" tabindex="-1" aria-label="Sprachmodus"
      class="voice-view no-outline col-grow column no-wrap text-center q-px-md">
      <header>
        <h1 class="text-h5 text-weight-medium q-ma-none ellipsis">{{ identity.displayName }}</h1>
      </header>
      <div class="voice-stage col-grow flex flex-center" aria-hidden="true">
        <div ref="orb" class="voice-orb app-status-motion relative-position" :class="[`voice-orb--${visualPhase}`, { 'voice-orb--pending': pendingApproval }]">
          <span v-for="(color, phase) in orbColors" :key="phase" class="voice-orb__layer app-status-motion absolute-full border-radius-inherit"
            :style="{ color, opacity: phase === orbColorPhase ? 1 : 0 }" />
        </div>
      </div>
      <div class="app-sr-only" role="status">{{ phaseLabel }}</div>
      <SessionSettingsFields
        v-if="chat.current && chat.current.id === voice.sessionId && !chat.transcriptUnverified && !switching && !voice.carplay"
        :key="voice.sessionId"
        class="voice-settings justify-center q-mb-md"
        :session="chat.current"
        :disabled="settingsDisabled"
        :fields="['agent', 'model', 'reasoning']"
        compact
        @update="updateSettings"
      />
      <div class="row justify-center items-center q-gutter-sm">
        <q-btn round unelevated size="16px" :color="voice.muted ? 'primary' : undefined" class="app-surface-tonal"
          :icon="voice.muted ? 'mic_off' : 'mic'" :aria-label="voice.muted ? 'Mikrofon an' : 'Stummschalten'"
          :disable="!connected" @click="voice.toggleMute()" />
        <q-btn round unelevated size="16px" :color="voice.focus ? 'primary' : undefined" class="app-surface-tonal"
          icon="center_focus_strong" aria-label="Fokusmodus" :aria-pressed="voice.focus"
          :disable="!connected || Boolean(voice.pendingControl)" @click="voice.toggleFocus()" />
        <q-btn round flat size="16px" class="app-surface-tonal" icon="volume_off" aria-label="Sprache stoppen" :disable="!connected" @click="interrupt" />
        <q-btn round flat size="16px" class="app-surface-tonal" icon="keyboard" aria-label="Zum Textchat" :disable="voice.phase === 'closing'" @click="returnToChat" />
        <q-btn round unelevated size="16px" icon="call_end" color="negative" aria-label="Gespräch beenden" :disable="voice.phase === 'closing'" @click="voice.end()" />
      </div>
    </section>
  </Teleport>
</template>

<script setup>
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useChatStore } from 'src/features/chat/store'
import SessionSettingsFields from 'src/features/chat/components/SessionSettingsFields.vue'
import { useAgentIdentityStore } from 'stores/agent-identity'
import { useControlCenterStore } from 'stores/control-center'
import { preparePcmAudio } from './pcm'
import { nativePcmAvailable } from './native'
import { useVoiceStore, voiceViewKey } from './store'
import { notifyError } from 'src/utils/notifications'

const props = defineProps({ disabled: Boolean })
const emit = defineEmits(['return-to-chat'])
const chat = useChatStore(), voice = useVoiceStore(), identity = useAgentIdentityStore()
const { target, pendingApproval, openPersonalChat } = inject(voiceViewKey, {})
const view = ref(null)
watch(view, element => element?.focus({ preventScroll: true }), { flush: 'post' })
const starting = ref(false)
let pendingStart, disposed = false
const connected = computed(() => voice.connected)
const switching = computed(() => Boolean(voice.pendingControl?.type === 'session.switch' || voice.requestedSessionId))
const settingsDisabled = computed(() => props.disabled || !connected.value || switching.value || !voice.connectionId
  || chat.current?.id !== voice.sessionId || chat.sessionSettingsPending > 0)
function updateSettings(patch) {
  if (settingsDisabled.value) return
  // Voice uses the next session request, not a possibly unrelated text draft.
  return chat.updateCurrent(patch, { params: { voice_connection_id: voice.connectionId } })
}
const visualPhase = ref('listening')
const orb = ref(null)
const orbColors = { connecting: 'var(--q-primary)', listening: '#0cb7ad', thinking: '#9054e8', speaking: '#287cf5', muted: '#929292' }
const orbColorPhase = computed(() => connected.value ? visualPhase.value : 'connecting')
function renderLevel(level) {
  if (orb.value) orb.value.style.scale = String(1 + .14 * level)
}
let phaseTimer
watch(() => voice.muted ? 'muted' : voice.phase, (phase, previous, onCleanup) => {
  if (phase === visualPhase.value) return
  // A brief listening gap followed by more processing must not prolong the speaking state.
  if (phase === 'thinking' && previous !== 'speaking') visualPhase.value = 'listening'
  const returning = phase === 'listening' && ['speaking', 'thinking'].includes(visualPhase.value)
  if (phase === 'thinking' || returning) {
    phaseTimer = setTimeout(() => { visualPhase.value = phase }, phase === 'thinking' ? 400 : 160)
    onCleanup(() => clearTimeout(phaseTimer))
  } else visualPhase.value = phase
}, { immediate: true })
const phaseLabel = computed(() => visualPhase.value === 'muted' ? 'Mikrofon stumm' : ({
  starting: 'Verbindung wird aufgebaut', listening: 'Ich höre zu', thinking: 'Ich denke nach', speaking: `${identity.displayName} spricht`
})[visualPhase.value] || 'Verbindung wird beendet')

function interrupt() {
  clearTimeout(phaseTimer)
  if (!voice.muted) visualPhase.value = 'listening'
  voice.interrupt()
}
async function returnToChat() {
  await voice.end()
  await nextTick()
  if (!disposed) emit('return-to-chat')
}
async function start() {
  if (starting.value || voice.active || disposed) return
  starting.value = true
  // Creating a new chat may take longer than the browser's user activation.
  const attempt = { audio: nativePcmAvailable() ? null : preparePcmAudio() }
  pendingStart = attempt
  try {
    const session = chat.current || await (openPersonalChat?.(() => pendingStart === attempt)
      ?? chat.createEmptySession(useControlCenterStore()))
    if (!session || pendingStart !== attempt || chat.current?.id !== session.id) return
    pendingStart = null
    await voice.start(session.id, attempt.audio, renderLevel)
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
onBeforeUnmount(() => {
  disposed = true
  cancelPendingStart()
  document.removeEventListener('visibilitychange', onVisibilityChange)
  window.removeEventListener('pagehide', cancelPendingStart)
})
function onVisibilityChange() {
  if (document.hidden) cancelPendingStart()
}
onMounted(() => {
  document.addEventListener('visibilitychange', onVisibilityChange)
  window.addEventListener('pagehide', cancelPendingStart)
})
defineExpose({ start, starting })
</script>

<style scoped lang="scss">
.voice-view {
  padding-block: clamp(16px, 5dvh, 56px);
  overflow-wrap: anywhere;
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
  width: min(68cqw, 70cqh, 340px);
  aspect-ratio: 1;
  border-radius: 50%;
  outline: 2px solid transparent;
  outline-offset: 8px;
  transition: opacity .4s, outline-color .3s;
  animation: voice-breathe 5s ease-in-out infinite alternate;
}
.voice-orb__layer {
  --glow: color-mix(in srgb, currentColor 32%, transparent);
  background: radial-gradient(circle at 32% 24%, #fff9, transparent 38%),
    radial-gradient(ellipse at 68% 88%, color-mix(in srgb, currentColor, white 36%), transparent 58%),
    linear-gradient(145deg, color-mix(in srgb, currentColor, white 45%), currentColor 62%, color-mix(in srgb, currentColor, black 30%));
  box-shadow: inset 0 0 24px #fff7, 0 0 42px var(--glow), 0 2vh 100px var(--glow);
  transition: opacity .6s ease-in-out;
}
.voice-orb::after {
  content: '';
  position: absolute;
  inset: 3%;
  border-radius: inherit;
  background: radial-gradient(ellipse at 24% 72%, #fffa, transparent 40%),
    radial-gradient(ellipse at 80% 34%, #fff6, transparent 46%);
  animation: voice-drift 12s linear infinite paused;
  opacity: .6;
  transition: opacity .6s;
}
.voice-orb--thinking::after { animation-play-state: running; opacity: 1; }
.voice-orb--starting, .voice-orb--closing { opacity: .55; }
.voice-orb--muted { animation-play-state: paused; }
.voice-orb--pending { outline-color: #f58720; }
@keyframes voice-breathe { from { transform: scale(.96); } to { transform: scale(1.025); } }
@keyframes voice-drift { to { transform: rotate(1turn); } }
@media (prefers-reduced-motion: reduce) {
  .voice-orb, .voice-orb__layer, .voice-orb::after { animation: none; transition: none; }
  .voice-orb { scale: none !important; }
}
</style>
