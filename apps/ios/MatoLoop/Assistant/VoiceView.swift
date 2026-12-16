import AVFoundation
import Speech
import SwiftUI

@MainActor
struct VoiceView: View {
    let sessionId: UUID?
    let onOpenSession: (UUID) -> Void

    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var speech = VoiceSpeech()
    @State private var context: NativeAssistant.Session?
    @State private var contextScope: NativeAssistant.Scope?
    @State private var message = ""
    @State private var notice = ""
    @State private var answer: String?
    @State private var request: NativeAssistant.Request?
    @State private var lockedText: String?
    @State private var busy = false
    @State private var sendTask: Task<Void, Never>?

    init(sessionId: UUID? = nil, onOpenSession: @escaping (UUID) -> Void) {
        self.sessionId = sessionId
        self.onOpenSession = onOpenSession
    }

    var body: some View {
        Form {
            Section("Lokales Diktat") {
                Text(context?.label ?? (sessionId == nil ? "Persönlicher Chat" : "Ausgewählte Session"))
                Text("Das Mikrofon startet erst auf Knopfdruck. Prüfe den erkannten Text vor dem Senden.")
                    .font(.footnote)
                TextField("Frage", text: $message, axis: .vertical)
                    .lineLimit(2...5)
                    .disabled(busy || speech.listening || lockedText != nil)
                Button {
                    if speech.listening {
                        speech.finishRecording()
                    } else {
                        speech.begin { message = $0 }
                    }
                } label: {
                    Label(speech.listening ? "Aufnahme beenden" : "Mikrofon starten",
                          systemImage: speech.listening ? "stop.circle" : "mic")
                }
                .disabled(busy || lockedText != nil || (speech.pending && !speech.listening))
                if let problem = speech.problem { Text(problem).foregroundStyle(.secondary) }
                Button(lockedText == nil ? "Frage senden" : "Dieselbe Anfrage erneut versuchen", action: send)
                    .disabled(busy || speech.pending || message.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                if busy { ProgressView("MatoLoop antwortet …") }
            }
            if !notice.isEmpty {
                Section("MatoLoop") {
                    Text(notice).textSelection(.enabled)
                    if let answer {
                        Button("Antwort vorlesen") { speech.speak(answer) }.disabled(speech.pending)
                    }
                }
            }
            if let id = request?.sessionId ?? context?.id ?? sessionId {
                Button("Session öffnen") { speech.stop(); onOpenSession(id) }
                    .disabled(busy)
            }
        }
        .task(id: sessionId) { await loadContext() }
        .onChange(of: scenePhase) { _, phase in
            if phase == .background { speech.stop() }
            if phase == .inactive { speech.stopForInterruption() }
        }
        .onDisappear { speech.stop(); sendTask?.cancel() }
    }

    private func loadContext() async {
        do {
            let assistant = try await NativeAssistant.connect()
            try Task.checkCancellation()
            contextScope = assistant.scope
            if let sessionId {
                context = try await assistant.session(with: sessionId)
            } else if let id = try await assistant.existingPersonalSession() {
                context = try await assistant.session(with: id)
            }
        } catch { /* Context is optional; sending performs its own authenticated check. */ }
    }

    private func send() {
        guard !busy, !speech.pending else { return }
        busy = true
        speech.stop()
        answer = nil
        notice = ""
        let previous = request
        let isRetry = lockedText != nil
        let text = lockedText ?? message
        sendTask = Task {
            defer { busy = false }
            do {
                guard text.utf8.count <= 200_000 else { throw NativeAssistant.Failure.tooLong }
                let assistant = try await NativeAssistant.connect()
                if let contextScope, contextScope != assistant.scope { throw NativeAssistant.Failure.changedScope }
                let prepared: NativeAssistant.Request
                if isRetry, let previous { prepared = previous }
                else { prepared = try await assistant.prepare(sessionId: sessionId) }
                request = prepared
                lockedText = text
                let result = try await assistant.send(prepared, text: text, retry: isRetry) {
                    lockedText = nil
                    message = ""
                }
                if !Task.isCancelled {
                    notice = result.text
                    if case let .answer(text) = result { answer = text }
                }
            } catch {
                if !Task.isCancelled { notice = NativeAssistant.message(for: error) }
            }
        }
    }
}

@MainActor
private final class VoiceSpeech: ObservableObject {
    @Published private(set) var listening = false
    @Published private(set) var pending = false
    @Published private(set) var problem: String?

    private let engine = AVAudioEngine()
    private let synthesizer = AVSpeechSynthesizer()
    private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "de-DE"))
    private var capture: SFSpeechAudioBufferRecognitionRequest?
    private var recognition: SFSpeechRecognitionTask?
    private var cutoff: Task<Void, Never>?
    private var token: UUID?
    private var hasTap = false
    private var ownsRecordingSession = false

    func begin(onText: @escaping @MainActor @Sendable (String) -> Void) {
        guard !pending else { return }
        stop()
        problem = nil
        pending = true
        let id = UUID()
        token = id
        Task {
            let authorized = await withCheckedContinuation { continuation in
                SFSpeechRecognizer.requestAuthorization { continuation.resume(returning: $0 == .authorized) }
            }
            guard token == id else { return }
            guard authorized, await AVAudioApplication.requestRecordPermission() else {
                guard token == id else { return }
                stop()
                problem = "Mikrofon oder Spracherkennung ist nicht erlaubt. Du kannst die Frage eintippen."
                return
            }
            guard token == id else { return }
            guard let recognizer, recognizer.isAvailable, recognizer.supportsOnDeviceRecognition else {
                stop()
                problem = "Deutsche Spracherkennung auf diesem Gerät ist nicht verfügbar. Du kannst die Frage eintippen."
                return
            }
            do { try record(with: recognizer, id: id, onText: onText) }
            catch { stop(); problem = "Das Mikrofon ist gerade nicht verfügbar." }
        }
    }

    private func record(with recognizer: SFSpeechRecognizer, id: UUID,
                        onText: @escaping @MainActor @Sendable (String) -> Void) throws {
        let audio = AVAudioSession.sharedInstance()
        try audio.setCategory(.record, mode: .measurement)
        ownsRecordingSession = true
        try audio.setActive(true)
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else { throw CocoaError(.featureUnsupported) }
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.requiresOnDeviceRecognition = true
        request.shouldReportPartialResults = true
        capture = request
        input.installTap(onBus: 0, bufferSize: 1024, format: format, block: Self.makeTap(for: request))
        hasTap = true
        recognition = recognizer.recognitionTask(with: request, resultHandler: Self.makeHandler { [weak self] text, final, failed in
            guard let self, token == id else { return }
            if let text, !text.isEmpty { onText(text) }
            if final || failed { stop() }
            if failed { problem = "Die Spracherkennung wurde beendet. Prüfe den erkannten Text oder tippe weiter." }
        })
        engine.prepare()
        try engine.start()
        listening = true
        cutoff = Task { [weak self] in
            try? await Task.sleep(for: .seconds(45))
            guard !Task.isCancelled else { return }
            self?.finishRecording()
        }
    }

    private nonisolated static func makeTap(for request: SFSpeechAudioBufferRecognitionRequest) -> AVAudioNodeTapBlock {
        { buffer, _ in request.append(buffer) }
    }

    private nonisolated static func makeHandler(_ update: @escaping @MainActor @Sendable (String?, Bool, Bool) -> Void)
        -> (SFSpeechRecognitionResult?, Error?) -> Void {
        { result, error in
            let text = result?.bestTranscription.formattedString
            let final = result?.isFinal ?? false
            let failed = error != nil
            Task { @MainActor in update(text, final, failed) }
        }
    }

    func finishRecording() {
        guard listening else { return }
        endCapture()
        cutoff?.cancel()
        cutoff = Task { [weak self] in
            try? await Task.sleep(for: .seconds(2))
            guard !Task.isCancelled else { return }
            self?.stop()
        }
    }

    private func endCapture() {
        if engine.isRunning { engine.stop() }
        if hasTap { engine.inputNode.removeTap(onBus: 0); hasTap = false }
        capture?.endAudio()
        capture = nil
        listening = false
        if ownsRecordingSession {
            ownsRecordingSession = false
            let audio = AVAudioSession.sharedInstance()
            try? audio.setActive(false, options: .notifyOthersOnDeactivation)
            try? audio.setCategory(.ambient)
        }
    }

    func stop() {
        token = nil
        cutoff?.cancel()
        cutoff = nil
        endCapture()
        recognition?.cancel()
        recognition = nil
        pending = false
        synthesizer.stopSpeaking(at: .immediate)
    }

    func stopForInterruption() {
        // A system permission alert can make the scene inactive before capture starts.
        if listening || recognition != nil || synthesizer.isSpeaking { stop() }
    }

    func speak(_ text: String) {
        guard !pending else { return }
        synthesizer.stopSpeaking(at: .immediate)
        let utterance = AVSpeechUtterance(string: text)
        utterance.voice = AVSpeechSynthesisVoice(language: "de-DE")
        synthesizer.speak(utterance)
    }
}
