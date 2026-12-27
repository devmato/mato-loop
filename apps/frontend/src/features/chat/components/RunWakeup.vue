<template>
  <div class="row items-center q-px-xs text-caption">
    <div class="work-history__activity-title q-mr-sm">
      <template v-if="label">{{ label }} · </template>
      <span role="timer" class="text-no-wrap">Wecker in {{ remaining }}</span>
      <span v-if="wakeup.reason" class="app-muted text-weight-regular"> · {{ wakeup.reason }}</span>
    </div>
    <template v-if="!chat.current?.readOnly">
      <q-btn
        flat dense no-caps no-wrap class="col-auto" color="primary" label="Jetzt fortsetzen"
        :loading="pending === 'resume'" :disable="!!pending" @click="control('resume')"
      />
      <q-btn
        flat dense no-caps no-wrap class="col-auto" label="Wecker abbrechen"
        :loading="pending === 'cancel'" :disable="!!pending" @click="control('cancel')"
      />
    </template>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useConfirm } from 'src/composables/confirm'
import { formatActivityDuration } from 'src/features/chat/agent-activity'
import { useChatStore } from 'src/features/chat/store'

const props = defineProps({
  wakeup: { type: Object, required: true },
  label: { type: String, default: '' }
})
const chat = useChatStore()
const { confirm } = useConfirm()
const pending = ref(null)
const now = ref(Date.now())
const dueAt = computed(() => Date.parse(props.wakeup.dueAt))
const remaining = computed(() => formatActivityDuration(Math.ceil((dueAt.value - now.value) / 1000) * 1000))
let timer
onMounted(() => { timer = setInterval(() => { now.value = Date.now() }, 1000) })
onBeforeUnmount(() => clearInterval(timer))

async function control(action) {
  const { id } = props.wakeup
  if (pending.value) return
  if (action === 'cancel' && !await confirm('Wenn der Agent nur auf den Wecker wartet, endet der Lauf.', 'Wecker abbrechen?', {
    okLabel: 'Wecker abbrechen', cancelLabel: 'Behalten'
  })) return
  pending.value = action
  try {
    await chat.controlWakeup(id, action)
  } catch { /* Central API toast. */ }
  finally { pending.value = null }
}
</script>
