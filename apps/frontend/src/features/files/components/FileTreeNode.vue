<template>
  <div
    class="file-tree-row relative-position row items-center no-wrap q-px-sm"
    :class="{
      'file-tree-row--selected': selected,
      'file-tree-row--session': entry.currentSession,
      'file-tree-row--drop-target': dropTarget
    }"
    role="treeitem"
    :tabindex="focusPath === entry.path ? 0 : -1"
    :data-file-path="entry.path"
    :draggable="draggable && !renaming"
    aria-level="1"
    :aria-label="entry.currentSession ? `${entry.name} – Diese Session` : entry.name"
    :aria-selected="selected"
    :aria-current="selected ? 'true' : undefined"
    @focus="emit('focus-entry', entry.path)"
  >
    <div class="file-tree-row__main col items-center">
      <q-icon
        class="file-tree-row__icon app-muted"
        :name="dropTarget ? 'folder_open' : icon"
        :color="iconColors[icon]"
        size="var(--file-icon-size, 20px)"
      >
        <q-tooltip v-if="entry.currentSession">Diese Session</q-tooltip>
      </q-icon>
      <div
        v-if="renaming"
        class="file-tree-row__rename"
        @pointerdown.stop
        @click.stop
        @dblclick.stop
        @contextmenu.stop
        @dragstart.stop.prevent
        @dragover.stop
        @drop.stop
        @keydown.stop="handleRenameKey"
        @keyup.stop
      >
        <q-input
          v-model="draft"
          autofocus
          outlined
          dense
          :readonly="busy"
          :aria-label="`Neuer Name für ${entry.name}`"
          @focus.once="selectName"
          @blur="cancelRename"
        />
      </div>
      <span v-else class="file-tree-row__name ellipsis ellipsis-2-lines non-selectable" :title="entry.name">{{ entry.name }}</span>
    </div>
    <span v-if="size && !renaming" class="file-tree-row__size app-muted text-caption text-no-wrap q-ml-sm q-mr-sm">{{ size }}</span>
    <q-checkbox
      v-if="multiSelect && !renaming"
      class="file-tree-row__check col-auto"
      size="var(--file-check-size, 32px)"
      :model-value="selected"
      :aria-label="`${entry.name} auswählen`"
      @pointerdown.stop
      @dblclick.stop
      @update:model-value="emit('toggle')"
    />
    <q-btn
      v-else-if="!renaming"
      flat
      round
      dense
      size="12px"
      icon="more_vert"
      class="file-tree-row__menu col-auto"
      :disable="busy"
      :aria-label="`Aktionen für ${entry.name}`"
      aria-haspopup="menu"
      @pointerdown.stop
      @click.stop="emit('menu', $event)"
      @dblclick.stop
      @keydown.stop
    />
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { attachmentIcon } from 'src/features/files/attachments'
import { formatByteSize } from 'src/utils/resource-metrics'

defineOptions({ name: 'FileTreeNode' })
const props = defineProps({
  entry: { type: Object, required: true },
  focusPath: { type: String, default: '.' },
  selected: Boolean,
  multiSelect: Boolean,
  renaming: Boolean,
  busy: Boolean,
  draggable: Boolean,
  dropTarget: Boolean
})
const emit = defineEmits(['focus-entry', 'menu', 'toggle', 'rename', 'cancel-rename'])
const draft = ref('')
const size = computed(() => props.entry.kind === 'file' ? formatByteSize(props.entry.size) : null)
const iconColors = {
  folder: 'primary', folder_special: 'primary', folder_zip: 'blue-grey-5',
  picture_as_pdf: 'negative', table_view: 'positive', article: 'primary'
}
const icon = computed(() => {
  if (props.entry.currentSession) return 'folder_special'
  if (props.entry.kind === 'file') return attachmentIcon({ filename: props.entry.name })
  return ({ directory: 'folder', symlink: 'link' })[props.entry.kind]
})

watch(() => props.renaming, (renaming) => {
  if (renaming) draft.value = props.entry.name
}, { immediate: true })

function selectName({ target }) {
  const suffix = props.entry.kind === 'file' ? target.value.lastIndexOf('.') : -1
  target.setSelectionRange(0, suffix > 0 ? suffix : target.value.length)
}

function cancelRename() {
  if (!props.busy) emit('cancel-rename')
}

function handleRenameKey(event) {
  if (event.isComposing || !['Enter', 'Escape'].includes(event.key)) return
  event.preventDefault()
  if (props.busy || event.repeat) return
  if (event.key === 'Enter') emit('rename', draft.value)
  else cancelRename()
}
</script>
