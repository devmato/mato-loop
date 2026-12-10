<template>
  <div class="q-gutter-sm">
    <div class="text-subtitle2">Freigegebene OneDrive-Ordner</div>
    <div class="text-caption app-muted">Hake die Ordner an, auf die MatoLoop zugreifen darf. Unterordner sind eingeschlossen.</div>
    <div v-if="modelValue.length" class="row q-gutter-xs" aria-label="Ausgewählte Ordner">
      <q-chip
        v-for="path in modelValue"
        :key="path"
        dense removable icon="folder"
        :label="path"
        @remove="remove(path)"
      />
    </div>
    <div v-else class="text-caption text-negative" role="alert">Mindestens einen Ordner auswählen.</div>
    <div v-if="!available" class="text-caption app-muted">
      Speichere den OneDrive-Lesezugriff und melde dich bei Microsoft an. Danach kannst du die Ordner hier auswählen.
    </div>
    <div v-else-if="loadFailed" class="row items-center q-gutter-sm">
      <span class="text-body2">Die Ordner konnten nicht geladen werden.</span>
      <q-btn flat dense no-caps color="primary" label="Erneut laden" @click="loadRoot" />
    </div>
    <div v-else-if="loading" class="row justify-center q-pa-sm"><q-spinner size="24px" /></div>
    <div v-else-if="!nodes.length" class="text-caption app-muted">Dein OneDrive enthält keine Ordner.</div>
    <q-tree
      v-else
      v-model:ticked="ticked"
      v-model:expanded="expanded"
      :nodes="nodes"
      node-key="key"
      label-key="label"
      tick-strategy="strict"
      no-transition
      class="onedrive-folder-tree"
      @lazy-load="loadChildren"
    />
    <div v-if="truncated" class="text-caption app-muted">Es werden nicht alle Ordner angezeigt.</div>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { useOneDriveStore } from 'stores/onedrive'

const props = defineProps({
  accountId: { type: String, required: true },
  available: { type: Boolean, default: false },
  modelValue: { type: Array, default: () => [] }
})
const emit = defineEmits(['update:modelValue'])

const onedrive = useOneDriveStore()
const nodes = ref([])
const expanded = ref([])
const loading = ref(false)
const loadFailed = ref(false)
const truncated = ref(false)
let loadVersion = 0

const ticked = computed({
  get: () => props.modelValue,
  set: (value) => emit('update:modelValue', value)
})

function toNodes(items) {
  return items.map((item) => ({
    key: item.path.replace(/^\/+/, ''),
    label: item.name,
    icon: 'folder',
    lazy: item.hasChildren
  }))
}

async function loadRoot() {
  const version = ++loadVersion
  loading.value = true
  loadFailed.value = false
  try {
    const data = await onedrive.fetchFolders(props.accountId, '/')
    if (version !== loadVersion) return
    nodes.value = toNodes(data.items || [])
    truncated.value = Boolean(data.truncated)
  } catch {
    if (version === loadVersion) loadFailed.value = true
  } finally {
    if (version === loadVersion) loading.value = false
  }
}

async function loadChildren({ node, done, fail }) {
  try {
    const data = await onedrive.fetchFolders(props.accountId, `/${node.key}`)
    truncated.value = truncated.value || Boolean(data.truncated)
    done(toNodes(data.items || []))
  } catch {
    fail()
  }
}

function remove(path) {
  emit('update:modelValue', props.modelValue.filter((item) => item !== path))
}

watch(() => [props.accountId, props.available], () => {
  nodes.value = []
  expanded.value = []
  if (props.available) loadRoot()
}, { immediate: true })
</script>

<style scoped>
.onedrive-folder-tree {
  max-height: 360px;
  overflow: auto;
}
</style>
