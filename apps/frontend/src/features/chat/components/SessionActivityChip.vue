<template>
  <div class="session-activity__chip-frame row no-wrap items-center" :class="{ 'session-activity__chip-frame--expanded': expanded }">
    <span v-if="status" v-bind="$attrs" role="status" class="session-activity__chip row no-wrap items-center q-gutter-x-xs text-caption">
      <slot />
    </span>
    <q-btn v-else v-bind="$attrs" type="button" dense no-caps no-wrap flat rounded class="session-activity__chip text-caption" :aria-expanded="expanded">
      <slot />
    </q-btn>
    <slot name="action" />
  </div>
</template>

<script setup>
defineOptions({ inheritAttrs: false })
defineProps({ expanded: Boolean, status: Boolean })
</script>

<style scoped>
.session-activity__chip-frame {
  pointer-events: auto;
  border: 1px solid var(--app-surface-border);
  border-radius: 28px;
  background: var(--app-surface);
  color: var(--app-text);
}

.session-activity__chip-frame--expanded {
  border-color: var(--q-primary);
}

.session-activity__chip {
  min-width: 0;
  min-height: 28px;
  padding-inline: 7px;
}

.session-activity__chip :deep(.q-btn__content) {
  min-width: 0;
  gap: 4px;
}

.session-activity__chip :deep(.q-icon.on-left) {
  flex-shrink: 0;
  margin-right: 0;
}
</style>
