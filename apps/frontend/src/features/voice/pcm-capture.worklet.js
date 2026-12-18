/* global sampleRate */
const OUTPUT_RATE = 16_000
const FRAME_SAMPLES = 320 // 20 ms of mono PCM.
const MAX_IN_FLIGHT = 5

class VoicePcmCapture extends AudioWorkletProcessor {
  constructor() {
    super()
    this.inFlight = 0
    this.port.onmessage = ({ data }) => {
      if (data.credit) { this.inFlight -= 1; return }
      this.epoch = data.epoch
      this.frame = new DataView(new ArrayBuffer(FRAME_SAMPLES * 2))
      this.used = 0
      this.weight = 0
      this.sum = 0
    }
  }

  process(inputs) {
    const mono = inputs[0]?.[0]
    if (!mono || !this.epoch) return true

    // Average over each output sample's interval, including across render blocks.
    for (const sample of mono) {
      let remaining = OUTPUT_RATE
      while (remaining > 0) {
        const weight = Math.min(remaining, sampleRate - this.weight)
        this.weight += weight
        this.sum += sample * weight
        remaining -= weight
        if (this.weight !== sampleRate) continue
        const value = Math.max(-1, Math.min(1, this.sum / sampleRate))
        this.frame.setInt16(this.used * 2, Math.round(value * (value < 0 ? 32768 : 32767)), true)
        this.weight = this.sum = 0
        if (++this.used === FRAME_SAMPLES) {
          // Don't build up stale audio when the main thread is busy.
          if (this.inFlight < MAX_IN_FLIGHT) {
            const buffer = this.frame.buffer
            this.port.postMessage({ epoch: this.epoch, buffer }, [buffer])
            this.inFlight += 1
            this.frame = new DataView(new ArrayBuffer(FRAME_SAMPLES * 2))
          }
          this.used = 0
        }
      }
    }
    return true
  }
}

registerProcessor('voice-pcm-capture', VoicePcmCapture)
