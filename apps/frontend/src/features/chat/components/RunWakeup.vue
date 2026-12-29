<template>
  <div class="text-caption">
    <div class="text-weight-medium">
      Automatische Fortsetzung um <time :datetime="wakeup.dueAt">{{ dueTime }} Uhr</time>
    </div>
    <div v-if="wakeup.reason" class="app-muted wakeup-reason">{{ wakeup.reason }}</div>
    <div v-if="!chat.current?.readOnly" class="row q-mt-xs">
      <q-btn
        flat dense no-caps no-wrap class="col-auto" color="primary" label="Jetzt fortsetzen"
        :loading="pending === 'resume'" :disable="!!pending" @click="control('resume')"
      />
      <q-btn
        flat dense no-caps no-wrap class="col-auto" label="Fortsetzung abbrechen"
        :loading="pending === 'cancel'" :disable="!!pending" @click="control('cancel')"
      />
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { useConfirm } from 'src/composables/confirm'
import { useChatStore } from 'src/features/chat/store'

const props = defineProps({
  wakeup: { type: Object, required: true }
})
const chat = useChatStore()
const { confirm } = useConfirm()
const pending = ref(null)
const dueTime = computed(() => new Date(props.wakeup.dueAt).toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' }))

async function control(action) {
  const { id } = props.wakeup
  if (pending.value) return
  if (action === 'cancel' && !await confirm('Wenn der Agent nur auf die automatische Fortsetzung wartet, endet der Lauf.', 'Fortsetzung abbrechen?', {
    okLabel: 'Fortsetzung abbrechen', cancelLabel: 'Behalten'
  })) return
  pending.value = action
  try {
    await chat.controlWakeup(id, action)
  } catch { /* Central API toast. */ }
  finally { pending.value = null }
}
</script>

<style scoped>
.wakeup-reason {
  overflow-wrap: anywhere;
}
</style>
