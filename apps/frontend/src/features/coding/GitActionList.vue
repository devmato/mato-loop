<template>
  <q-list aria-label="Agentenaufträge">
    <q-item v-if="catalog.loading && !catalog.items.length" dense><q-item-section>Wird geladen …</q-item-section></q-item>
    <q-item v-if="catalog.failed" dense clickable @click="$emit('refresh')"><q-item-section>Befehle erneut laden</q-item-section></q-item>
    <template v-for="group in groups" :key="group.title">
      <q-item-label v-if="group.title" header class="q-py-sm">{{ group.title }}</q-item-label>
      <q-item v-for="command in group.items" :key="command.name" dense clickable :disable="busy" @click="run(command)">
        <q-item-section avatar><q-icon :name="command.icon" color="primary" /></q-item-section>
        <q-item-section>
          <q-item-label>{{ command.label }}</q-item-label>
          <q-item-label caption>{{ description(command) }}</q-item-label>
        </q-item-section>
        <q-item-section side><q-icon name="play_arrow" /></q-item-section>
      </q-item>
      <p v-if="group.title === 'Veröffentlichen'"
        class="text-caption app-muted q-mx-md q-mt-xs q-mb-sm">Jeder Schritt schließt seine noch offenen Vorstufen ein.</p>
    </template>
    <q-separator v-if="groups.length && individual.length" />
    <q-expansion-item v-if="individual.length" dense label="Einzelaktionen">
      <q-item v-for="command in individual" :key="command.name" dense clickable :disable="busy" @click="run(command)">
        <q-item-section avatar><q-icon :name="command.icon" color="primary" /></q-item-section>
        <q-item-section><q-item-label>{{ command.label }}</q-item-label></q-item-section>
        <q-item-section side><q-icon name="play_arrow" /></q-item-section>
      </q-item>
    </q-expansion-item>
  </q-list>
</template>

<script setup>
import { computed } from 'vue'
import { useCommandStore } from 'src/features/commands/store'
import { useGitActionStore } from './git-actions-store'

const props = defineProps({ disabled: Boolean, missingRepository: Boolean, targetBranch: String, remote: String })
defineEmits(['refresh'])
const catalog = useCommandStore(), actions = useGitActionStore()
const items = computed(() => catalog.items.filter(command => command.source === 'git'))
const commands = names => names.map(name => items.value.find(command => command.name === name)).filter(Boolean)
const groups = computed(() => (props.missingRepository ? [{ title: '', items: commands(['git-init']) }] : [
  { title: '', items: commands(['git-plan', 'git-implement', 'git-check', 'git-complete']) },
  { title: 'Veröffentlichen', items: commands(['git-publish', 'git-publish-pr']) }
]).filter(group => group.items.length))
const individual = computed(() => props.missingRepository ? [] : commands(['git-explore', 'git-review', 'git-commit', 'git-merge', 'git-push', 'git-sync']))
const busy = computed(() => props.disabled || (catalog.loading && !catalog.loaded) || actions.messageDisabled)
function description(command) {
  if (command.name === 'git-complete' && props.targetBranch) return `${command.description} Zielbranch: ${props.targetBranch}.`
  if (command.name === 'git-publish' && props.remote && props.targetBranch) return `${command.description} Remote-Ziel: ${props.remote}/${props.targetBranch}.`
  return command.description
}
async function run(command) {
  if (busy.value) return
  try { await actions.run(command.name) } catch { /* Central API toast. */ }
}
</script>
