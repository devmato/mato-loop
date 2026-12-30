<template>
  <q-btn flat round dense icon="arrow_back" :aria-label="backLabel" :disable="disable" :to="to" />
  <slot name="avatar" />
  <div class="col q-px-sm">
    <nav class="row no-wrap items-center" aria-label="Seitenpfad">
      <template v-if="parent">
        <q-breadcrumbs-el class="app-muted text-body2 col-auto" :label="parent.label" :to="to" :disable="disable" />
        <q-icon class="app-muted q-mx-xs col-auto" name="chevron_right" aria-hidden="true" />
      </template>
      <h2 class="ellipsis text-h6 text-weight-bold q-my-none" aria-current="page">{{ title }}</h2>
    </nav>
    <div v-if="$slots.default" class="text-body2 app-muted"><slot /></div>
  </div>
</template>

<script setup>
import { computed, inject } from 'vue'
import { settingsSectionKey } from './navigation'

const props = defineProps({
  title: { type: String, required: true },
  backLabel: { type: String, required: true },
  to: { type: Object, required: true },
  disable: Boolean
})
const section = inject(settingsSectionKey, null)
const parent = computed(() => section?.value?.tabs.find(({ to }) =>
  to.name === props.to.name && to.query?.tab === props.to.query?.tab
))
</script>
