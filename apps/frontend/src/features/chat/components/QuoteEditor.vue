<template>
  <div class="chat-quote-typography" :class="{ 'chat-messages--small': messageSize === 'small' }" @keydown.esc.stop.prevent="$emit('cancel')">
    <q-input
      v-if="showText" v-model="text" outlined dense autogrow type="textarea" label="Zitat"
      input-class="chat-quote-editor__input" :disable="disabled"
    />
    <q-input
      v-model="comment" outlined dense autogrow autofocus type="textarea" rows="1" :label="commentRequired ? 'Kommentar' : 'Kommentar (optional)'" :maxlength="commentMaxLength"
      :class="{ 'q-mt-sm': showText }" input-class="chat-quote-editor__input" :disable="disabled"
      :aria-label="commentRequired ? 'Kommentar' : 'Kommentar zum Zitat'" @keydown.enter.exact.stop.prevent="save"
    />
    <div class="row justify-end q-gutter-xs q-mt-xs">
      <q-btn flat round icon="close" type="button" :aria-label="cancelLabel" :disable="disabled" @click="$emit('cancel')" />
      <q-btn v-if="secondarySaveLabel" flat round icon="save" type="button" :aria-label="secondarySaveLabel" :disable="!canSave" @click="saveSecondary">
        <q-tooltip>{{ secondarySaveLabel }}</q-tooltip>
      </q-btn>
      <q-btn flat round color="primary" :icon="saveIcon" type="button" :disable="!canSave" :aria-label="saveLabel" @click="save">
        <q-tooltip v-if="commentRequired">{{ saveLabel }}</q-tooltip>
      </q-btn>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  quote: { type: Object, required: true },
  showText: Boolean,
  disabled: Boolean,
  commentRequired: Boolean,
  commentMaxLength: { type: Number, default: undefined },
  cancelLabel: { type: String, default: 'Zitieren abbrechen' },
  saveLabel: { type: String, default: 'Zitat in den Entwurf übernehmen' },
  saveIcon: { type: String, default: 'check' },
  secondarySaveLabel: { type: String, default: '' },
  messageSize: { type: String, default: 'standard' }
})
const emit = defineEmits(['save', 'secondary-save', 'cancel'])
const text = ref(props.quote.text)
const comment = ref(props.quote.comment || '')
const canSave = computed(() => !props.disabled && Boolean(text.value.trim()) && (!props.commentRequired || Boolean(comment.value.trim())))
function save(event) {
  if (event?.isComposing || !canSave.value) return
  emit('save', { text: text.value, comment: comment.value })
}
function saveSecondary() {
  if (canSave.value) emit('secondary-save', { text: text.value, comment: comment.value })
}
</script>
