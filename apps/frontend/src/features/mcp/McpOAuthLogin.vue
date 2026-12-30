<template>
  <span v-if="opened" role="status" class="text-body2">
    <q-spinner color="primary" /> Warte auf Anmeldung …
  </span>
  <q-btn unelevated no-caps color="primary" label="Anmeldung öffnen" :href="attempt.authorizationUrl"
    target="_blank" rel="noopener noreferrer" @click.once="waitForLogin" />
</template>

<script setup>
import { onBeforeUnmount, ref } from 'vue'
import { useMcpServerStore } from 'stores/mcp-servers'
import { notifyError } from 'src/utils/notifications'

const props = defineProps({ attempt: { type: Object, required: true } })
const emit = defineEmits(['finished', 'failed'])
const servers = useMcpServerStore()
const opened = ref(false)
const controller = new AbortController()
let finished = false

const expiry = setTimeout(() => {
  notifyError({ code: 'mcp.oauthExpired' })
  emit('failed')
}, props.attempt.expiresIn * 1000)

async function waitForLogin() {
  clearTimeout(expiry)
  opened.value = true
  try {
    await servers.completeOAuth(props.attempt.id, controller.signal)
    finished = true
    if (!controller.signal.aborted) emit('finished')
  } catch {
    if (!controller.signal.aborted) emit('failed')
  }
}

onBeforeUnmount(() => {
  clearTimeout(expiry)
  controller.abort()
  if (!finished) void servers.cancelOAuth(props.attempt.id).catch(() => {})
})
</script>
