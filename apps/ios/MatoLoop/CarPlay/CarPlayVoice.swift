import AVFoundation
import Speech

/// Half-duplex audio. Release the session during recognition finalization and network waits.
@MainActor
final class CarPlayVoice: NSObject, AVSpeechSynthesizerDelegate {
    private let audio = AVAudioSession.sharedInstance()
    private let synthesizer = AVSpeechSynthesizer()
    private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "de-DE"))
    private var engine: AVAudioEngine?
    private var capture: SFSpeechAudioBufferRecognitionRequest?
    private var recognition: SFSpeechRecognitionTask?
    private var listeningID: UUID?
    private var utterance: AVSpeechUtterance?
    private var spoken: ((Bool) -> Void)?
    private var timeout: Task<Void, Never>?
    private var silence: Task<Void, Never>?
    private var active = false

    private func activate(_ category: AVAudioSession.Category, mode: AVAudioSession.Mode) throws {
        try audio.setCategory(category, mode: mode, options: category == .playback ? [.duckOthers] : [])
        try audio.setActive(true)
        active = true
    }

    private func releaseAudio() {
        guard active else { return }
        active = false
        try? audio.setActive(false, options: .notifyOthersOnDeactivation)
        try? audio.setCategory(.ambient)
    }

    func stop() {
        listeningID = nil
        timeout?.cancel()
        timeout = nil
        endCapture()
        recognition?.cancel()
        recognition = nil
        spoken = nil
        utterance = nil
        synthesizer.stopSpeaking(at: .immediate)
        releaseAudio()
    }

    private func endCapture() {
        silence?.cancel()
        silence = nil
        guard let engine else { return }
        engine.stop()
        engine.inputNode.removeTap(onBus: 0)
        self.engine = nil
        capture?.endAudio()
        capture = nil
        releaseAudio()
    }

    // Audio taps and recognizer callbacks run off the main actor. Only pass value snapshots back.
    private nonisolated static func tap(_ request: SFSpeechAudioBufferRecognitionRequest) -> AVAudioNodeTapBlock {
        { buffer, _ in request.append(buffer) }
    }

    private nonisolated static func handler(_ update: @escaping @MainActor @Sendable (String, Bool, Bool) -> Void)
        -> (SFSpeechRecognitionResult?, Error?) -> Void {
        { result, error in
            let text = result?.bestTranscription.formattedString ?? ""
            let final = result?.isFinal ?? false
            let failed = error != nil
            Task { @MainActor in update(text, final, failed) }
        }
    }

    private func after(_ duration: Duration, _ action: @escaping @MainActor () -> Void) -> Task<Void, Never> {
        Task {
            try? await Task.sleep(for: duration)
            if !Task.isCancelled { action() }
        }
    }

    func listen(_ completion: @escaping (String?) -> Void) throws {
        guard AVAudioApplication.shared.recordPermission == .granted,
              SFSpeechRecognizer.authorizationStatus() == .authorized,
              let recognizer, recognizer.supportsOnDeviceRecognition, recognizer.isAvailable else {
            throw CarPlayAccess.Failure.unavailable
        }
        try activate(.playAndRecord, mode: .voiceChat)
        let engine = AVAudioEngine()
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else { throw CarPlayAccess.Failure.unavailable }
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.requiresOnDeviceRecognition = true
        request.shouldReportPartialResults = true
        request.taskHint = .dictation
        let id = UUID()
        listeningID = id
        capture = request
        self.engine = engine
        input.installTap(onBus: 0, bufferSize: 1024, format: format, block: Self.tap(request))
        let expire = { [weak self] in
            guard let self, self.listeningID == id else { return }
            self.stop()
            completion(nil)
        }
        timeout = after(.seconds(10), expire)
        recognition = recognizer.recognitionTask(with: request, resultHandler: Self.handler { [weak self] text, final, failed in
            guard let self, self.listeningID == id else { return }
            if final || failed {
                stop()
                let phrase = text.trimmingCharacters(in: .whitespacesAndNewlines)
                completion(final && !failed && !phrase.isEmpty ? phrase : nil)
                return
            }
            guard capture != nil, !text.isEmpty else { return }
            if silence == nil {
                timeout?.cancel()
                timeout = after(.seconds(30), expire)
            }
            silence?.cancel()
            silence = after(.milliseconds(1700)) { [weak self] in
                guard let self, self.listeningID == id else { return }
                endCapture()
                // Never send a partial transcript, even if the recognizer times out.
                timeout?.cancel()
                timeout = after(.seconds(4), expire)
            }
        })
        engine.prepare()
        try engine.start()
    }

    func speak(_ text: String, completion: @escaping (Bool) -> Void) throws {
        guard let voice = AVSpeechSynthesisVoice(language: "de-DE") else { throw CarPlayAccess.Failure.unavailable }
        let phrase = AVSpeechUtterance(string: text)
        phrase.voice = voice
        try activate(.playback, mode: .voicePrompt)
        synthesizer.delegate = self
        synthesizer.usesApplicationAudioSession = true
        utterance = phrase
        spoken = completion
        timeout = after(.seconds(90)) { [weak self] in
            self?.stop()
            completion(false)
        }
        synthesizer.speak(phrase)
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        finished(ObjectIdentifier(utterance), success: true)
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        finished(ObjectIdentifier(utterance), success: false)
    }

    private nonisolated func finished(_ id: ObjectIdentifier, success: Bool) {
        Task { @MainActor [weak self] in
            guard let self, let utterance = self.utterance, ObjectIdentifier(utterance) == id else { return }
            let done = spoken
            stop()
            done?(success)
        }
    }
}
