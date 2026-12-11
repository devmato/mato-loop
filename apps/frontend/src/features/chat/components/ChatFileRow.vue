<template>
  <div class="chat-files__row row no-wrap items-center text-caption">
    <q-icon :name="attachmentIcon(attachment)" class="app-muted col-auto" size="18px" />
    <span class="col ellipsis" :title="attachmentMetadata(attachment)">{{ attachment.filename || 'Datei' }}</span>
    <slot />
    <q-btn
      v-if="attachment.downloadUrl"
      flat round dense size="sm" icon="download"
      class="chat-files__action col-auto app-muted"
      :href="attachment.downloadUrl"
      :download="attachment.filename || 'datei'"
      :aria-label="`${attachment.filename || 'Datei'} herunterladen`"
    />
    <q-icon v-else name="link_off" class="app-muted" size="18px" aria-label="Keine sichere interne Downloadadresse verfügbar" />
  </div>
</template>

<script setup>
import { attachmentIcon, attachmentMetadata } from 'src/features/files/attachments'

defineProps({ attachment: { type: Object, required: true } })
</script>
