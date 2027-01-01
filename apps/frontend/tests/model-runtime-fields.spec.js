// @vitest-environment jsdom
import { createApp, h, nextTick, reactive } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import { Quasar, QForm } from 'quasar'
import { quasarOptions } from './quasar-options'

vi.mock('quasar', () => import('quasar/dist/quasar.client.js'))

import ModelRuntimeFields from '../src/features/providers/ModelRuntimeFields.vue'
import { modelRuntimeForm, modelRuntimePayload } from '../src/features/providers/model-runtime'

let app, root
afterEach(() => { app?.unmount(); root?.remove() })

it('keeps pseudonymization active with private models when the trust selector is hidden', async () => {
  const form = reactive(modelRuntimeForm({ trustLevel: 'private', pseudonymizationEnabled: true }))
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(ModelRuntimeFields, { modelValue: form, modelTrustEnabled: false }) })
  app.use(Quasar, quasarOptions)
  app.mount(root)
  root.querySelector('.q-expansion-item .q-item').click()
  await nextTick()
  expect(root.textContent).toMatch(/Schutz von Kennungen und Secrets.*Effektiv: Aktiv/s)
})

const contextPresets = [
  '1M (1.000.000)', '512K (524.288)', '256K (262.144)', '128K (131.072)', '64K (65.536)',
  '32K (32.768)', '16K (16.384)', '8K (8.192)', '4K (4.096)'
]

it.each([
  [2048, 4096, ['Standard (2.048)', 'Maximal (4.096)', 'Eigener Wert']],
  [8192, 20000, ['Standard (8.192)', 'Maximal (20.000)', '16K (16.384)', '4K (4.096)', 'Eigener Wert']],
  [null, 4096, ['Maximal (4.096)', 'Eigener Wert']],
  [2048, null, ['Standard', ...contextPresets, 'Eigener Wert']],
  [null, null, [...contextPresets, 'Eigener Wert']],
  [4096, 4096, ['Standard (4.096)', 'Eigener Wert']]
])('offers only distinct provider windows (%s, %s)', async (recommended, maximum, expected) => {
  const form = reactive(modelRuntimeForm({
    recommendedContextWindowTokens: recommended,
    discoveredContextWindowTokens: maximum,
    contextWindowMode: recommended != null && recommended !== maximum ? 'recommended' : maximum != null ? 'maximum' : 'custom'
  }))
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(ModelRuntimeFields, { modelValue: form }) })
  app.use(Quasar, quasarOptions)
  app.mount(root)
  root.querySelector('.q-expansion-item .q-item').click()
  await nextTick()
  const contextField = root.querySelector('.model-runtime-context-field')
  expect(contextField.querySelector('input[type="number"]').readOnly).toBe(form.contextWindowMode !== 'custom')
  contextField.querySelector('.q-select input').click()
  const options = () => [...document.querySelectorAll('[role="option"] .q-item__label')]
    .map(item => item.textContent.trim())
  await vi.waitFor(() => expect(options()).toEqual(expected))
})

it('toggles Auto, validates manual ceilings independently and never edits them on context changes', async () => {
  const form = reactive(modelRuntimeForm({ discoveredContextWindowTokens: 8192, recommendedContextWindowTokens: 2048 }))
  let qform
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(QForm, { ref: (value) => { qform = value } }, {
    default: () => h(ModelRuntimeFields, { modelValue: form })
  }) })
  app.use(Quasar, quasarOptions)
  app.mount(root)
  root.querySelector('.q-expansion-item .q-item').click()
  await nextTick()
  const toggle = [...root.querySelectorAll('.q-toggle')].find((item) => item.textContent.includes('Ausgabelimit: Auto'))
  expect(toggle.getAttribute('aria-checked')).toBe('true')
  expect(root.textContent).toContain('Provider-Ausgabelimit unbekannt')
  toggle.click()
  await nextTick()
  expect(form.maxOutputTokens).toBe(128000)
  form.maxOutputTokens = 64000
  const input = root.querySelector('.model-runtime-context-field input[type="number"]')
  input.value = '4096'
  input.dispatchEvent(new Event('input'))
  await nextTick()
  expect(input.readOnly).toBe(false)
  async function selectWindow(label) {
    root.querySelector('.model-runtime-context-field .q-select input').click()
    const option = await vi.waitUntil(() => [...document.querySelectorAll('[role="option"] .q-item__label')]
      .find((item) => item.textContent === label))
    option.click()
    await vi.waitUntil(() => !option.isConnected)
  }
  await selectWindow('Standard (2.048)')
  expect(form.contextWindowMode).toBe('recommended')
  expect(input.value).toBe('2048')
  await selectWindow('Maximal (8.192)')
  expect(input.value).toBe('8192')
  expect(form.maxOutputTokens).toBe(64000)
  expect(await qform.validate()).toBe(true)
  await selectWindow('4K (4.096)')
  expect(input.value).toBe('4096')
  expect(input.readOnly).toBe(true)
  expect(modelRuntimePayload(form)).toMatchObject({ context_window_mode: 'custom', context_window_tokens: 4096 })
  form.maxOutputTokens = 0
  await nextTick()
  expect(await qform.validate()).toBe(false)
  expect(root.textContent).toContain('Bitte gib eine positive ganze Zahl ein.')
  toggle.click()
  form.discoveredMaxOutputTokens = 8192
  await nextTick()
  expect(modelRuntimePayload(form).max_output_tokens).toBeNull()
  expect(await qform.validate()).toBe(true)
  expect(root.textContent).toContain('Gemeldetes Provider-Ausgabelimit: 8.192 Tokens.')
  toggle.click()
  await nextTick()
  expect(form.maxOutputTokens).toBe(8192)
  await selectWindow('Eigener Wert')
  expect(input.readOnly).toBe(false)
  form.contextWindowTokens = 1
  form.maxOutputTokens = null
  await nextTick()
  expect(await qform.validate()).toBe(false)
  expect(root.textContent).toContain('Das Kontextfenster muss mindestens 2 Tokens umfassen.')
  form.contextWindowTokens = 2
  await nextTick()
  expect(await qform.validate()).toBe(true)
  form.maxOutputTokens = 1
  await nextTick()
  expect(await qform.validate()).toBe(true)
})

it('shows the transport omission hint only when explicitly enabled without changing serialization', async () => {
  const form = reactive(modelRuntimeForm())
  const presentation = reactive({ reasoningSummaryForced: true })
  root = document.createElement('div')
  document.body.append(root)
  app = createApp({ render: () => h(ModelRuntimeFields, { modelValue: form, ...presentation }) })
  app.use(Quasar, quasarOptions)
  app.mount(root)
  root.querySelector('.q-expansion-item .q-item').click()
  await nextTick()
  const codexHint = 'Bei ChatGPT Codex wird kein Ausgabelimit übertragen. Die Einstellung beeinflusst nur die interne Kontextplanung; die Ausgabe begrenzt der Provider.'
  expect(root.textContent).not.toContain(codexHint)
  for (const cap of [null, 1024]) {
    form.maxOutputTokens = cap
    const payload = modelRuntimePayload(form)
    for (const omitted of [true, false]) {
      presentation.generationOptionsOmitted = omitted
      presentation.reasoningSummaryForced = !omitted
      await nextTick()
      expect(root.textContent.includes(codexHint)).toBe(omitted)
      expect(root.textContent.includes('Auto verwendet ein gemeldetes Providerlimit')).toBe(!omitted)
      expect(root.textContent.includes('Provider-Ausgabelimit unbekannt')).toBe(!omitted)
      if (cap !== null) {
        expect(root.textContent.includes('dient nur der internen Kontextplanung.')).toBe(omitted)
      }
      expect(modelRuntimePayload(form)).toEqual(payload)
      expect(modelRuntimePayload(form).max_output_tokens).toBe(cap)
    }
  }
})
