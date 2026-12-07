<template>
  <div class="shell-tool-output rounded-borders overflow-hidden" role="region" aria-label="Shell-Befehl und Ausgabe">
    <div v-if="jobId && connectionState" class="text-caption q-px-sm q-pt-xs" role="status">
      {{ connectionLabels[connectionState] }}
      <q-btn v-if="connectionState === 'unavailable'" flat dense no-caps label="Erneut laden" @click="retry++" />
    </div>
    <div class="shell-tool-output__viewport q-pa-sm">
      <div ref="host" class="fit" />
    </div>
    <div v-if="exitCode != null || output.truncated" class="text-caption q-px-sm q-pb-xs">
      <template v-if="exitCode != null">Exit-Code {{ exitCode }}</template>
      <template v-if="exitCode != null && output.truncated"> · </template>
      <template v-if="output.truncated">Ausgabe gekürzt.</template>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import '@xterm/xterm/css/xterm.css'
import { emptyShellJobOutput, openShellJobOutput } from 'src/features/chat/shell-jobs'

const props = defineProps({
  command: { type: String, required: true },
  output: { type: Object, default: () => emptyShellJobOutput },
  sessionId: { type: String, default: null },
  jobId: { type: String, default: null },
  exitCode: { type: Number, default: null }
})
const snapshot = shallowRef(null)
const output = computed(() => snapshot.value || props.output)
const connectionState = ref(null)
const retry = ref(0)
const connectionLabels = {
  loading: 'Ausgabe wird geladen …', reconnecting: 'Verbindung wird wiederhergestellt …',
  unavailable: 'Ausgabe nicht verfügbar.'
}
watch([() => props.sessionId, () => props.jobId, retry], ([sessionId, jobId], previous, onCleanup) => {
  if (sessionId !== previous?.[0] || jobId !== previous?.[1]) snapshot.value = null
  if (!sessionId || !jobId) return
  connectionState.value = 'loading'
  onCleanup(openShellJobOutput(sessionId, jobId, value => {
    snapshot.value = value
    connectionState.value = null
  }, state => { connectionState.value = state }))
}, { immediate: true })
const host = ref(null)
let terminal
let observer
let previous = ['', '', '']

function updateOutput() {
  if (!terminal) return
  const next = [props.command, output.value.stdout || '', output.value.stderr || '']
  if (next[0] !== previous[0] || next.slice(1).some((text, index) => !text.startsWith(previous[index + 1]))) {
    terminal.write(`\x1bc\x1b[?25l$ ${next[0]}\r\n`)
    previous = [next[0], '', '']
  }
  // shortcut: snapshots group stdout before stderr; replay chronologically when stored results include ordered chunks.
  for (let index = 1; index < next.length; index++) {
    const delta = next[index].slice(previous[index].length)
    if (delta) terminal.write(delta)
  }
  previous = next
}

onMounted(() => {
  terminal = new Terminal({
    convertEol: true,
    disableStdin: true,
    cursorInactiveStyle: 'none',
    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
    fontSize: 14,
    minimumContrastRatio: 4.5,
    screenReaderMode: true,
    scrollback: 50000,
    theme: { background: '#111318', foreground: '#f1f3f5', cursor: '#f1f3f5' }
  })
  const fitAddon = new FitAddon()
  terminal.loadAddon(fitAddon)
  terminal.open(host.value)
  terminal.textarea?.setAttribute('aria-label', 'Shell-Ausgabe (schreibgeschützt)')
  fitAddon.fit()
  updateOutput()
  observer = new ResizeObserver(() => fitAddon.fit())
  observer.observe(host.value)
})
watch(() => [props.command, output.value.stdout, output.value.stderr], updateOutput)
onBeforeUnmount(() => {
  observer?.disconnect()
  terminal?.dispose()
})
</script>

<style scoped>
.shell-tool-output {
  min-width: 0;
  background: #111318;
  color: #f1f3f5;
}

.shell-tool-output__viewport {
  height: min(20rem, 50vh);
}

:deep(.xterm) {
  height: 100%;
}
</style>
