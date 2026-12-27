<template>
  <span class="session-status-indicator row items-center justify-center" role="status" :aria-label="status.label">
    <template v-if="status.kind === 'approval' || status.kind === 'question'">
      <q-icon :name="status.kind === 'question' ? 'help_outline' : 'pending_actions'" color="warning" size="16px" />
      <q-badge v-if="status.count > 1" floating rounded color="warning" text-color="dark" :label="status.count" />
    </template>
    <ActivityIndicator v-else-if="status.kind === 'active'" class="text-primary" :size="16" pulsing />
    <q-icon v-else name="fiber_manual_record" color="primary" size="12px" />
    <slot />
  </span>
</template>

<script setup>
import ActivityIndicator from 'src/shared/ui/ActivityIndicator.vue'

defineProps({ status: { type: Object, required: true } })
</script>

<style scoped>
.session-status-indicator {
  position: relative;
  width: 16px;
  height: 16px;
  flex: 0 0 16px;
}

.session-status-indicator :deep(.q-badge--floating) {
  top: -5px;
  right: -6px;
  min-width: 16px;
  min-height: 16px;
  padding: 1px 4px;
  font-size: 0.625rem;
  line-height: 1;
}
</style>
