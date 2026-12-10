import { describe, expect, it } from 'vitest'
import { oneDrivePreviewKind } from '../src/features/onedrive/preview'

describe('OneDrive preview', () => {
  it('shows small SVG files as images instead of XML text', () => {
    expect(oneDrivePreviewKind({ name: 'logo.svg', mimeType: 'image/svg+xml', size: 100 })).toBe('image')
  })
})
