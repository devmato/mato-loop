export function codexWindowLabel(seconds) {
  if (seconds === 604800) return 'Woche'
  if (!seconds) return null
  if (seconds % 86400 === 0) return `${seconds / 86400} T.`
  if (seconds % 3600 === 0) return `${seconds / 3600} h`
  if (seconds % 60 === 0) return `${seconds / 60} Min.`
  return `${seconds} Sek.`
}
