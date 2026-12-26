import { afterEach, expect, it, vi } from 'vitest'
import { createAudioRecorder, encodePcmWav, recorderErrorMessage } from '../src/features/chat/audio-recorder'

const plugin = vi.hoisted(() => ({
  addListener: vi.fn(), startRecording: vi.fn().mockResolvedValue(),
  stopRecording: vi.fn(), cancelRecording: vi.fn().mockResolvedValue()
}))
const remove = vi.fn().mockResolvedValue()
plugin.addListener.mockResolvedValue({ remove })
vi.mock('src/mobile/client', () => ({ mobile: true }))
vi.mock('@capacitor/core', () => ({
  Capacitor: { isPluginAvailable: name => name === 'MatoVoice' }, registerPlugin: () => plugin
}))

afterEach(() => vi.clearAllMocks())

it.each(['limit', 'interrupted'])('retains the native WAV once after %s, even during navigation', async reason => {
  const wav = encodePcmWav(new Float32Array([0.75]), 16_000)
  plugin.stopRecording.mockResolvedValueOnce({ wavBase64: btoa(String.fromCharCode(...new Uint8Array(wav))) })
  const onAutoStopped = vi.fn()
  const recorder = createAudioRecorder({ onAutoStopped })
  await recorder.startRecording()
  const [{ recordingId, maxDurationMs }] = plugin.startRecording.mock.calls[0]
  const [event, ended] = plugin.addListener.mock.calls[0]
  expect(event).toBe('recordingEnded')
  expect(maxDurationMs).toBe(300_000)
  ended({ recordingId, reason })
  ended({ recordingId, reason })
  const pending = recorder.stopRecording()
  await recorder.dispose()
  const file = await pending
  expect(plugin.stopRecording).toHaveBeenCalledExactlyOnceWith({ recordingId })
  expect(remove).toHaveBeenCalledOnce()
  expect(recorder.limitReached.value).toBe(reason === 'limit')
  expect(onAutoStopped).toHaveBeenCalledExactlyOnceWith(file)
  expect(await file.arrayBuffer()).toEqual(wav)
})

it('cancels a pending permission request and ignores its late start and events', async () => {
  const permission = Promise.withResolvers()
  plugin.startRecording.mockReturnValueOnce(permission.promise)
  const recorder = createAudioRecorder()
  const pending = recorder.startRecording()
  await vi.waitFor(() => expect(plugin.startRecording).toHaveBeenCalledOnce())
  const [{ recordingId }] = plugin.startRecording.mock.calls[0]
  await recorder.cancelRecording()
  expect(plugin.cancelRecording).toHaveBeenCalledWith({ recordingId })
  await recorder.startRecording()
  permission.resolve()
  await expect(pending).resolves.toBe(false)
  for (const [, ended] of plugin.addListener.mock.calls) ended({ recordingId, reason: 'limit' })
  expect(recorder.recording.value).toBe(true)
  await recorder.dispose()
  expect(remove).toHaveBeenCalledTimes(2)
})

it('reports native permission denial without trying the browser microphone', async () => {
  const getUserMedia = vi.fn()
  plugin.startRecording.mockRejectedValueOnce(new Error('recorder.denied'))
  const recorder = createAudioRecorder({ mediaDevices: { getUserMedia }, AudioContextClass: vi.fn() })
  await expect(recorder.startRecording().catch(recorderErrorMessage)).resolves.toBe('Der Mikrofonzugriff wurde nicht erlaubt.')
  expect(getUserMedia).not.toHaveBeenCalled()
  expect(remove).toHaveBeenCalledOnce()
})

it('reports a capture error without attempting to attach a recording', async () => {
  const onAutoStopError = vi.fn()
  const recorder = createAudioRecorder({ onAutoStopError })
  await recorder.startRecording()
  const [{ recordingId }] = plugin.startRecording.mock.calls[0]
  plugin.addListener.mock.calls[0][1]({ recordingId, reason: 'error' })
  expect(onAutoStopError).toHaveBeenCalledOnce()
  expect(recorder.recording.value).toBe(false)
  expect(plugin.stopRecording).not.toHaveBeenCalled()
})
