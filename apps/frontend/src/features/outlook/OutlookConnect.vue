<template>
  <main class="q-pa-md column q-gutter-sm">
    <h1 class="text-h6 q-my-none">MatoLoop mit Outlook verbinden</h1>
    <q-banner v-if="error" class="text-negative" role="alert">{{ error }}</q-banner>
    <p v-else role="status">Die Verbindung wird hergestellt.</p>
  </main>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { api } from 'boot/axios'
import { apiErrorMessage } from 'src/utils/api-errors'
import { dialogTarget, loadOffice } from './office'

const error = ref('')

onMounted(async () => {
  let office
  try {
    office = await loadOffice()
    if (!office.context?.ui?.messageParent) throw new Error('Office dialog unavailable')
  } catch {
    error.value = 'Öffne diese Seite über die MatoLoop-Seitenleiste in Outlook.'
    return
  }
  try {
    const { data } = await api.post('/outlook/token', null, { suppressErrorToast: true })
    office.context.ui.messageParent(JSON.stringify({ type: 'token', token: data.token }), dialogTarget())
  } catch (err) {
    error.value = apiErrorMessage(err, 'Die Verbindung zu MatoLoop konnte nicht hergestellt werden.')
  }
})
</script>
