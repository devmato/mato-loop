import AVFoundation

/// Reserve before permission/network awaits. Only the owner may activate or release the process-wide session.
@MainActor final class VoiceSession {
    private static weak var owner: VoiceSession?
    private var active = false

    init?() {
        guard Self.owner == nil else { return nil }
        Self.owner = self
    }

    func activate(recordingMessage: Bool = false) throws {
        guard Self.owner === self, !active else { throw VoiceError.busy }
        let session = AVAudioSession.sharedInstance()
        var options: AVAudioSession.CategoryOptions = [.mixWithOthers, .allowBluetooth, .defaultToSpeaker]
        if recordingMessage { options.insert(.duckOthers) }
        try session.setCategory(.playAndRecord, mode: recordingMessage ? .default : .voiceChat, options: options)
        active = true
        try session.setActive(true)
    }

    func release() {
        guard Self.owner === self else { return }
        if active {
            let session = AVAudioSession.sharedInstance()
            try? session.setActive(false, options: .notifyOthersOnDeactivation)
            try? session.setCategory(.ambient)
            active = false
        }
        Self.owner = nil
    }
}

// One converter per unmuted interval. Only the input tap touches its buffered samples.
private final class VoiceCapture {
    private let converter: AVAudioConverter
    private let output: AVAudioFormat
    private var remainder = Data()
    private var quietFrames = 0
    private var preRoll: [Data] = []
    private let slots = DispatchSemaphore(value: 12)

    init?(_ format: AVAudioFormat) {
        guard format.channelCount > 0, format.sampleRate > 0,
              let output = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16_000,
                                         channels: 1, interleaved: false),
              let converter = AVAudioConverter(from: format, to: output) else { return nil }
        self.converter = converter
        self.output = output
    }

    func tap(_ deliver: @escaping @MainActor (Data?) -> Void) -> AVAudioNodeTapBlock {
        { [self] input, _ in
            let capacity = ceil(Double(input.frameLength) * output.sampleRate / converter.inputFormat.sampleRate) + 32
            guard input.format == converter.inputFormat,
                  let buffer = AVAudioPCMBuffer(pcmFormat: output, frameCapacity: AVAudioFrameCount(capacity)) else {
                DispatchQueue.main.async { deliver(nil) }
                return
            }
            var supplied = false
            let status = converter.convert(to: buffer, error: nil) { _, flag in
                if supplied { flag.pointee = .noDataNow; return nil }
                supplied = true
                flag.pointee = .haveData
                return input
            }
            guard status != .error, let samples = buffer.int16ChannelData else {
                DispatchQueue.main.async { deliver(nil) }
                return
            }
            remainder.append(Data(bytes: samples[0], count: Int(buffer.frameLength) * 2))
            // Exactly 20 ms of PCM16 LE per message. Drop late frames rather than replaying speech.
            let deadline = DispatchTime.now() + .milliseconds(250)
            while remainder.count >= 640 {
                let frame = remainder.prefix(640)
                remainder.removeFirst(640)
                // Gate only prolonged silence. Leave speech detection to backend VAD,
                // including its 600 ms end-of-turn tail and a short consonant pre-roll.
                let quiet = frame.withUnsafeBytes { (bytes: UnsafeRawBufferPointer) in
                    bytes.bindMemory(to: Int16.self).allSatisfy { -120...120 ~= $0 }
                }
                quietFrames = quiet ? quietFrames + 1 : 0
                if quietFrames > 35 {
                    if preRoll.count == 6 { preRoll.removeFirst() }
                    preRoll.append(frame)
                    continue
                }
                guard slots.wait(timeout: .now()) == .success else { continue }
                let leading = preRoll
                preRoll.removeAll()
                DispatchQueue.main.async { [slots = self.slots] in
                    defer { slots.signal() }
                    if DispatchTime.now() < deadline {
                        for sample in leading { deliver(sample) }
                        deliver(frame)
                    }
                }
            }
        }
    }
}

@MainActor final class VoiceAudio {
    private let engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private let output = AVAudioFormat(standardFormatWithSampleRate: 24_000, channels: 1)!
    private var capture: VoiceCapture?
    private var playbackEpoch = UUID()
    private var queuedSamples = 0
    private var queuedBuffers = 0
    private var playbackID: String?
    private var trace: (id: String, scheduled: Bool)?
    private var active = false
    var onFrame: ((Data?) -> Void)?
    var onStarted: ((String) -> Void)?
    var onDrained: ((String) -> Void)?
    var running: Bool { engine.isRunning }

    func start(muted: Bool) throws {
        active = true
        let input = engine.inputNode
        guard input.inputFormat(forBus: 0).channelCount > 0 else { throw VoiceError.microphone }
        try input.setVoiceProcessingEnabled(true)
        input.voiceProcessingOtherAudioDuckingConfiguration = .init(enableAdvancedDucking: true, duckingLevel: .default)
        engine.attach(player)
        engine.connect(player, to: engine.mainMixerNode, format: output)
        engine.prepare()
        try engine.start()
        try setMuted(muted)
    }

    func setMuted(_ muted: Bool) throws {
        if muted {
            guard capture != nil else { return }
            capture = nil
            engine.inputNode.removeTap(onBus: 0)
        } else if capture == nil {
            let input = engine.inputNode
            let format = input.outputFormat(forBus: 0)
            guard let source = VoiceCapture(format) else { throw VoiceError.microphone }
            capture = source
            input.installTap(onBus: 0, bufferSize: 1024, format: format, block: source.tap { [weak self, weak source] data in
                guard let self, let source, self.capture === source else { return }
                self.onFrame?(data)
            })
        }
    }

    func beginTrace(_ id: String) {
        guard trace == nil, queuedBuffers == 0, engine.isRunning else { return }
        trace = (id, false)
    }

    func cancelTrace() { trace = nil }

    func play(_ data: Data) throws {
        guard engine.isRunning, !data.isEmpty, data.count.isMultiple(of: 2) else { throw VoiceError.invalid }
        guard queuedSamples + data.count / 2 <= 30 * 24_000, queuedBuffers < 2_048 else { throw VoiceError.overflow }
        // dataPlayedBack fires at buffer end. Isolate the first PCM16 frame so the
        // trace measures output, not scheduling or the end of a whole packet.
        if let trace, !trace.scheduled {
            self.trace?.scheduled = true
            let first = try makeBuffer(data.prefix(2))
            let rest = data.count > 2 ? try makeBuffer(data.dropFirst(2)) : nil
            schedule(first, startID: trace.id)
            if let rest { schedule(rest) }
        } else {
            schedule(try makeBuffer(data))
        }
        if !player.isPlaying { player.play() }
    }

    private func makeBuffer(_ data: Data) throws -> AVAudioPCMBuffer {
        let count = data.count / 2
        guard let buffer = AVAudioPCMBuffer(pcmFormat: output, frameCapacity: AVAudioFrameCount(count)),
              let samples = buffer.floatChannelData?[0] else { throw VoiceError.playback }
        buffer.frameLength = AVAudioFrameCount(count)
        data.withUnsafeBytes { bytes in
            for i in 0..<count {
                let value = bytes.loadUnaligned(fromByteOffset: 2 * i, as: Int16.self)
                samples[i] = Float(Int16(littleEndian: value)) / 32768
            }
        }
        return buffer
    }

    private func schedule(_ buffer: AVAudioPCMBuffer, startID: String? = nil) {
        let count = Int(buffer.frameLength)
        queuedSamples += count
        queuedBuffers += 1
        let epoch = playbackEpoch
        player.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { [weak self] _ in
            DispatchQueue.main.async {
                guard let self, self.playbackEpoch == epoch else { return }
                self.queuedBuffers -= 1
                self.queuedSamples -= count
                if let startID, self.trace?.id == startID, self.engine.isRunning {
                    self.onStarted?(startID)
                }
                self.acknowledge()
            }
        }
    }

    func done(_ id: String) {
        playbackID = id
        acknowledge()
    }

    private func acknowledge() {
        guard queuedBuffers == 0, let id = playbackID, engine.isRunning else { return }
        playbackID = nil
        cancelTrace()
        onDrained?(id)
    }

    func clear() {
        playbackEpoch = UUID()
        playbackID = nil
        cancelTrace()
        queuedBuffers = 0
        queuedSamples = 0
        if player.isPlaying { player.stop() }
    }

    func stop() {
        guard active else { return }
        active = false
        try? setMuted(true)
        clear()
        engine.stop()
    }
}
