<template>
  <SidebarNavItem icon="edit" label="Automation bearbeiten" v-close-popup @click="emit('edit', automation)" />
  <SidebarNavItem icon="delete_outline" label="Automation löschen" v-close-popup class="text-negative" @click="remove" />
</template>

<script setup>
import { useRoute, useRouter } from 'vue-router'
import SidebarNavItem from 'src/shared/ui/SidebarNavItem.vue'
import { useConfirm } from 'src/composables/confirm'
import { withRemovalNotice } from 'src/utils/notifications'
import { useAutomationStore } from 'stores/automations'

const props = defineProps({ automation: { type: Object, required: true } })
const emit = defineEmits(['edit'])
const route = useRoute()
const router = useRouter()
const automations = useAutomationStore()
const { confirm } = useConfirm()

async function remove() {
  const automation = props.automation
  const query = route.query
  if (automations.pendingRemovals.has(automation.id)) return
  if (!await confirm(`„${automation.name}“ mit allen Zeitplänen und dem zugehörigen Webhook löschen? Die Session und ihre Nachrichten bleiben erhalten.`, 'Automation löschen?', { okLabel: 'Löschen' })
    || route.query !== query) return
  try {
    if (await automations.removeSelectedFromMenu?.(automation)) return
    if (route.query !== query) return
    const removed = await withRemovalNotice(() => automations.deleteAutomation(automation.id, automation.revision), { success: 'Automation gelöscht' })
    if (removed && route.query.session === automation.executionSessionId && route.query.automation === automation.id) {
      await router.replace({ query: { ...route.query, automation: undefined, run: undefined } })
    }
  } catch {
    // The central Axios interceptor displays the error.
  }
}
</script>
