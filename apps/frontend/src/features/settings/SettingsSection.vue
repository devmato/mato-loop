<template>
  <header v-if="title" class="settings-section-header">
    <div>
      <h2 class="text-h6 text-weight-bold q-my-none">{{ title }}</h2>
      <p v-if="description" class="text-body2 app-muted q-mb-none q-mt-xs">{{ description }}</p>
    </div>
    <slot name="actions" />
  </header>
  <q-tabs
    v-if="$slots.default"
    dense no-caps align="left" active-color="primary" indicator-color="primary"
    mobile-arrows outside-arrows :aria-label="title" :class="{ 'q-mb-lg': !dialog }"
    v-bind="$attrs"
  >
    <slot />
  </q-tabs>
</template>

<script setup>
defineOptions({ inheritAttrs: false })
defineProps({ title: String, description: String, dialog: Boolean })
</script>
