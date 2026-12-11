import { useConfirm } from 'src/composables/confirm'

export function useHtmlPreviewPermission() {
  const { confirm } = useConfirm()
  let approved
  let pending = false

  return async function allowHtmlPreview(key, skipWarning) {
    if (skipWarning || approved === key) return true
    if (pending) return false
    pending = true
    try {
      const allowed = await confirm(
        'Die Vorschau führt JavaScript aus. Sie ist von MatoLoop isoliert, aber nicht vollständig vom Netzwerk getrennt. Öffne nur Dateien aus vertrauenswürdigen Quellen.',
        'Interaktive Vorschau ausführen?',
        { okLabel: 'Ausführen', okColor: 'primary' }
      )
      if (allowed) approved = key
      return allowed
    } finally {
      pending = false
    }
  }
}
