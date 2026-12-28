import AVFoundation
import Capacitor
import OSLog
import UIKit

@objc(MatoVoice)
final class MatoVoice: CAPPlugin, CAPBridgedPlugin {
    let identifier = "MatoVoice"
    let jsName = "MatoVoice"
    let pluginMethods: [CAPPluginMethod] = ["prepare", "start", "send", "setMuted", "stop", "state",
                                           "startRecording", "stopRecording", "readRecording", "cancelRecording"].map {
        CAPPluginMethod(name: $0, returnType: CAPPluginReturnPromise)
    }

    private let instance: Instance
    @MainActor private var active = true
    private struct Attempt {
        let id: UUID
        let session: UUID
        let cookie: SessionCookie
        let audioSession: VoiceSession
        var peer: VoicePeer?
        var prepared = false
    }
    @MainActor private var attempt: Attempt?
    @MainActor private var timeout: Task<Void, Never>?
    @MainActor private var attached: String?
    @MainActor private var recording: VoiceRecording?
    @MainActor private var pendingRead: CAPPluginCall?
    private let log = Logger(subsystem: "MatoLoop", category: "VoiceRecording")
    static let loginChanged = Notification.Name("MatoLoop.voice.loginChanged")

    @MainActor init(instance: Instance) {
        self.instance = instance
        super.init()
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(event(_:)), name: VoiceCall.control, object: nil)
        center.addObserver(self, selector: #selector(event(_:)), name: VoiceCall.ended, object: nil)
        center.addObserver(self, selector: #selector(background), name: UIApplication.didEnterBackgroundNotification, object: nil)
        center.addObserver(self, selector: #selector(resetPage), name: Self.loginChanged, object: nil)
        center.addObserver(self, selector: #selector(resetPage), name: UIApplication.willTerminateNotification, object: nil)
        center.addObserver(self, selector: #selector(deliverRecording), name: UIApplication.protectedDataDidBecomeAvailableNotification, object: nil)
        center.addObserver(self, selector: #selector(deliverRecording), name: UIScene.didActivateNotification, object: nil)
        VoiceCall.clearOrphans()
    }

    @MainActor private var local: Bool {
        active && InstanceStore.current == instance && isLocalPage(webView?.url)
    }

    @MainActor private func connection(_ call: CAPPluginCall) -> VoiceCall? {
        guard local, let voice = VoiceCall.current, voice.instance == instance,
              voice.connectionID == attached, call.getString("connectionId") == attached else { return nil }
        if voice.carPlay {
            guard webView?.window?.windowScene?.activationState == .foregroundActive,
                  UIApplication.shared.isProtectedDataAvailable, SessionCookie.read(instance) != nil,
                  voice.canRestore else { return nil }
        }
        return voice
    }

    @MainActor @objc private func background() {
        cancelAttempt()
        if recording?.started == true { recording?.interrupt() }
        else { discardRecording() }
    }

    @MainActor @objc func resetPage() {
        cancelAttempt()
        discardRecording()
    }

    @MainActor private func discardRecording() {
        recording?.discard()
        recording = nil
        pendingRead?.reject("recorder.failed")
        pendingRead = nil
    }

    @objc func startRecording(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            guard self.local, self.webView?.window?.windowScene?.activationState == .foregroundActive,
                  self.recording == nil, let cookie = SessionCookie.read(self.instance),
                  let id = call.getString("recordingId"), let duration = call.getInt("maxDurationMs"),
                  let message = VoiceRecording(id: id, cookie: cookie, durationMS: duration)
            else { call.reject("recorder.failed"); return }
            self.recording = message
            message.onEnd = { [weak self, weak message] reason in
                guard let self, let message, self.recording === message else { return }
                if reason == .error {
                    self.log.error("Voice message capture failed")
                    self.discardRecording()
                }
                if self.local { self.notifyListeners("recordingEnded", data: ["recordingId": id, "reason": reason.rawValue]) }
            }
            Task { @MainActor in
                guard self.recording === message else { call.reject("recorder.failed"); return }
                let allowed = await AVAudioApplication.requestRecordPermission()
                guard self.recording === message else { call.reject("recorder.failed"); return }
                guard allowed, self.local, SessionCookie.read(self.instance) == cookie,
                      let scene = self.webView?.window?.windowScene, scene.activationState == .foregroundActive else {
                    self.discardRecording()
                    call.reject(allowed ? "recorder.failed" : "recorder.denied")
                    return
                }
                do {
                    try message.start(in: scene)
                    call.resolve()
                } catch {
                    self.log.error("Voice message start failed: \((error as NSError).code, privacy: .public)")
                    self.discardRecording()
                    call.reject("recorder.failed")
                }
            }
        }
    }

    @objc func stopRecording(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            guard let message = self.recording, message.id == call.getString("recordingId"), self.pendingRead == nil
            else { call.reject("recorder.failed"); return }
            guard message.started else { self.discardRecording(); call.reject("recorder.failed"); return }
            // stop() closes the file. Interruptions do not guarantee a recorder delegate callback.
            message.finish()
            call.resolve()
        }
    }

    @objc func readRecording(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            guard let message = self.recording, message.id == call.getString("recordingId"), self.pendingRead == nil
            else { call.reject("recorder.failed"); return }
            self.pendingRead = call
            self.deliverRecording()
        }
    }

    // Locking can race the interruption callback. Neither WAV nor login is readable until unlock.
    @MainActor @objc private func deliverRecording() {
        guard let call = pendingRead, UIApplication.shared.isProtectedDataAvailable,
              webView?.window?.windowScene?.activationState == .foregroundActive else { return }
        guard let recording, local, SessionCookie.read(instance) == recording.cookie else {
            log.error("Voice message retrieval no longer authorized")
            discardRecording()
            return
        }
        do {
            let chunk = try recording.readPCM()
            pendingRead = nil
            if chunk.done { discardRecording() }
            call.resolve(["pcmBase64": chunk.base64, "done": chunk.done])
        } catch {
            log.error("Voice message export failed: \((error as NSError).code, privacy: .public)")
            discardRecording()
        }
    }

    @objc func cancelRecording(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            if let message = self.recording, message.id == call.getString("recordingId") { self.discardRecording() }
            call.resolve()
        }
    }

    @MainActor private func cancelAttempt() {
        timeout?.cancel()
        attempt?.peer?.stop()
        attempt?.audioSession.release()
        attempt = nil
    }

    @MainActor private func validate(_ id: UUID) throws {
        guard let attempt, attempt.id == id, local, VoiceCall.current == nil,
              webView?.window?.windowScene?.activationState == .foregroundActive,
              SessionCookie.read(instance) == attempt.cookie else { throw VoiceError.lost }
        guard AVAudioApplication.shared.recordPermission == .granted else { throw VoiceError.denied }
    }

    @MainActor @objc private func event(_ note: Notification) {
        guard let voice = note.object as? VoiceCall, voice.instance == instance,
              let data = note.userInfo as? [String: Any] else { return }
        guard local else { return }
        if note.name == VoiceCall.ended {
            if attached == voice.connectionID { attached = nil }
            notifyListeners("ended", data: data)
        } else {
            // CarPlay works without WebKit. Restore its state from the active login on unlock.
            if voice.carPlay && (!UIApplication.shared.isProtectedDataAvailable || SessionCookie.read(instance) == nil) { return }
            notifyListeners("control", data: data)
        }
    }

    @objc func prepare(_ call: CAPPluginCall) {
        Task { @MainActor in
            guard VoiceCall.current == nil, attempt == nil, let audioSession = VoiceSession()
            else { call.reject(VoiceError.busy.rawValue); return }
            guard local, webView?.window?.windowScene?.activationState == .foregroundActive,
                  let id = call.getString("attemptId").flatMap(UUID.init(uuidString:)),
                  let session = call.getString("sessionId").flatMap(UUID.init(uuidString:)),
                  let webrtc = call.getBool("webrtc"), let cookie = SessionCookie.read(instance)
            else { call.reject(VoiceError.invalid.rawValue); return }
            attempt = Attempt(id: id, session: session, cookie: cookie, audioSession: audioSession)
            timeout = Task { [weak self] in
                do { try await Task.sleep(for: .seconds(60)) } catch { return }
                if self?.attempt?.id == id { self?.cancelAttempt() }
            }
            do {
                guard await AVAudioApplication.requestRecordPermission() else { throw VoiceError.denied }
                try validate(id)
                var result: [String: Any] = [:]
                if webrtc {
                    let peer = try VoicePeer(attempt: id)
                    attempt?.peer = peer
                    result["sdpOffer"] = try await peer.offer()
                    try validate(id)
                }
                attempt?.prepared = true
                call.resolve(result)
            } catch {
                if attempt?.id == id { cancelAttempt() }
                call.reject((error as? VoiceError ?? .lost).rawValue)
            }
        }
    }

    @objc func start(_ call: CAPPluginCall) {
        Task { @MainActor in
            guard let pending = attempt, pending.prepared,
                  call.getString("attemptId") == pending.id.uuidString.lowercased(),
                  call.getString("sessionId") == pending.session.uuidString.lowercased(),
                  let connection = call.getString("connectionId").flatMap(UUID.init(uuidString:)),
                  call.getString("controlPath") == VoiceCall.path(pending.session, connection)
            else { call.reject(VoiceError.invalid.rawValue); return }
            attempt?.prepared = false
            do {
                try validate(pending.id)
                let media = try await VoicePeer.negotiated(pending.peer, answer: call.getString("sdpAnswer"))
                try validate(pending.id)
                let cookie = pending.cookie
                // Locking the phone makes the normal Keychain item unavailable. Keep only the
                // existing socket alive; never reconnect or relax the item's protection class.
                let voice = try VoiceCall(instance: instance, session: pending.session, connection: connection,
                                          audioSession: pending.audioSession, cookie: cookie, peer: media) { [instance] in
                    InstanceStore.current == instance && (cookie.expires.map { $0 > Date() } ?? true) &&
                        (!UIApplication.shared.isProtectedDataAvailable || SessionCookie.read(instance) == cookie)
                }
                timeout?.cancel()
                attempt = nil
                attached = voice.connectionID
                call.resolve()
            } catch {
                if attempt?.id == pending.id { cancelAttempt() }
                call.reject((error as? VoiceError ?? .lost).rawValue)
            }
        }
    }

    @objc func state(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            guard self.local, let voice = VoiceCall.current, voice.instance == self.instance,
                  SessionCookie.read(self.instance) != nil, voice.canRestore else { call.resolve(["active": false]); return }
            self.attached = voice.connectionID
            call.resolve(voice.state)
        }
    }

    @objc func send(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            guard let voice = self.connection(call), let message = call.getObject("message") else {
                call.reject(VoiceError.invalid.rawValue); return
            }
            do { try voice.send(message); call.resolve() }
            catch { call.reject((error as? VoiceError ?? .invalid).rawValue) }
        }
    }

    @objc func setMuted(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            guard let voice = self.connection(call), let value = call.getBool("muted") else {
                call.reject(VoiceError.invalid.rawValue); return
            }
            voice.mute(value)
            call.resolve()
        }
    }

    @objc func stop(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            if let attempt = self.attempt, call.getString("attemptId") == attempt.id.uuidString.lowercased() {
                self.cancelAttempt()
            }
            self.connection(call)?.stop()
            call.resolve()
        }
    }

    @MainActor func shutdown() {
        active = false
        resetPage()
        NotificationCenter.default.removeObserver(self)
        if VoiceCall.current?.instance == instance { VoiceCall.current?.stop() }
    }
}
