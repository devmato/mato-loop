const IMAGE_TYPE = /^image\/(?:png|jpeg|gif|webp|svg\+xml)$/
const IMAGE_NAME = /\.(?:png|jpe?g|gif|webp|svg)$/i

export function isImage(item) {
  return IMAGE_TYPE.test(item.mimeType || '') || IMAGE_NAME.test(item.name)
}

export function isEditableText(item) {
  if (!item || item.isFolder || item.size > 1024 * 1024 || isImage(item)) return false
  const type = item.mimeType || ''
  return type.startsWith('text/')
    || /(?:json|xml|javascript|yaml|markdown|csv)$/.test(type)
    || /\.(?:txt|md|csv|json|xml|ya?ml|js|ts|py|html|css)$/i.test(item.name)
}

export function oneDrivePreviewKind(item) {
  if (!item || item.isFolder) return null
  if (isImage(item)) return 'image'
  if (isEditableText(item)) return 'text'
  if (item.mimeType === 'application/pdf' || /\.pdf$/i.test(item.name)) return 'pdf'
  if (/\.(?:docx?|docm|dotx?|odt|rtf|xlsx?|xlsm|ods|pptx?|pptm|ppsx?|odp)$/i.test(item.name)) return 'office'
  return null
}
