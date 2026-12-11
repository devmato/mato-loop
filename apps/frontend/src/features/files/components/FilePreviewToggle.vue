<template>
  <q-btn flat round dense :disable="disabled" :icon="active ? 'code' : 'visibility'"
    :color="active ? 'primary' : undefined" :aria-pressed="active"
    :aria-label="active && !label ? 'Quelltext anzeigen' : label || 'Vorschau anzeigen'"
    @click="$emit('toggle')">
    <q-tooltip>{{ active ? 'Quelltext anzeigen' : label || 'Vorschau anzeigen' }}</q-tooltip>
  </q-btn>
</template>

<script setup>
defineProps({ active: Boolean, disabled: Boolean, label: { type: String, default: '' } })
defineEmits(['toggle'])
</script>
