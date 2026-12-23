import AVFoundation
import Capacitor
import UIKit

@objc(MatoVoice)
final class MatoVoice: CAPPlugin, CAPBridgedPlugin {
    let identifier = "MatoVoice"
    let jsName = "MatoVoice"
    let pluginMethods: [CAPPluginMethod] = ["start", "send", "setMuted", "stop", "state"].map {
        CAPPluginMethod(name: $0, returnType: CAPPluginReturnPromise)
    }

    private let instance: Instance
    @MainActor private var active = true
    @MainActor private var attempt: UUID?
    @MainActor private var attached: String?

    @MainActor init(instance: Instance) {
        self.instance = instance
        super.init()
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(event(_:)), name: VoiceCall.control, object: nil)
        center.addObserver(self, selector: #selector(event(_:)), name: VoiceCall.ended, object: nil)
        center.addObserver(self, selector: #selector(background), name: UIApplication.didEnterBackgroundNotification, object: nil)
        VoiceCall.clearOrphans()
    }

    @MainActor private var local: Bool {
        active && InstanceStore.current == instance && isLocalPage(webView?.url)
    }

    @MainActor private var connection: VoiceCall? {
        guard local, let voice = VoiceCall.current, voice.instance == instance,
              voice.connectionID == attached else { return nil }
        return voice
    }

    @MainActor @objc private func background() { attempt = nil }

    @MainActor @objc private func event(_ note: Notification) {
        guard local, let voice = note.object as? VoiceCall, voice.instance == instance,
              let data = note.userInfo as? [String: Any] else { return }
        if note.name == VoiceCall.ended {
            if attached == voice.connectionID { attached = nil }
            notifyListeners("ended", data: data)
        } else {
            notifyListeners("control", data: data)
        }
    }

    @objc func start(_ call: CAPPluginCall) {
        DispatchQueue.main.async { self.begin(call) }
    }

    @MainActor private func begin(_ call: CAPPluginCall) {
        guard VoiceCall.current == nil, attempt == nil else { call.reject(VoiceError.busy.rawValue); return }
        guard local, webView?.window?.windowScene?.activationState == .foregroundActive,
              let session = call.getString("sessionId").flatMap(UUID.init(uuidString:)),
              let connection = call.getString("connectionId").flatMap(UUID.init(uuidString:)),
              call.getString("controlPath") == VoiceCall.path(session, connection),
              let cookie = SessionCookie.read(instance) else { call.reject(VoiceError.invalid.rawValue); return }
        let id = UUID()
        attempt = id
        Task { @MainActor in
            let allowed = await AVAudioApplication.requestRecordPermission()
            guard attempt == id else { call.reject(VoiceError.lost.rawValue); return }
            attempt = nil
            guard allowed else { call.reject(VoiceError.denied.rawValue); return }
            guard local, webView?.window?.windowScene?.activationState == .foregroundActive,
                  SessionCookie.read(instance) == cookie else { call.reject(VoiceError.lost.rawValue); return }
            do {
                // Locking the phone makes the normal Keychain item unavailable. Keep only the
                // existing socket alive; never reconnect or relax the item's protection class.
                let voice = try VoiceCall(instance: instance, session: session, connection: connection,
                                          cookie: cookie) { [instance] in
                    InstanceStore.current == instance && (cookie.expires.map { $0 > Date() } ?? true) &&
                        (!UIApplication.shared.isProtectedDataAvailable || SessionCookie.read(instance) == cookie)
                }
                attached = voice.connectionID
                call.resolve()
            } catch { call.reject((error as? VoiceError ?? .lost).rawValue) }
        }
    }

    @objc func state(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            guard self.local, let voice = VoiceCall.current, voice.instance == self.instance,
                  SessionCookie.read(self.instance) != nil else { call.resolve(["active": false]); return }
            self.attached = voice.connectionID
            call.resolve(voice.state)
        }
    }

    @objc func send(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            guard let voice = self.connection, let message = call.getObject("message") else {
                call.reject(VoiceError.invalid.rawValue); return
            }
            do { try voice.send(message); call.resolve() }
            catch { call.reject((error as? VoiceError ?? .invalid).rawValue) }
        }
    }

    @objc func setMuted(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            guard let voice = self.connection, let value = call.getBool("muted") else {
                call.reject(VoiceError.invalid.rawValue); return
            }
            voice.mute(value)
            call.resolve()
        }
    }

    @objc func stop(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            self.attempt = nil
            self.connection?.stop()
            call.resolve()
        }
    }

    @MainActor func shutdown() {
        active = false
        attempt = nil
        NotificationCenter.default.removeObserver(self)
        if VoiceCall.current?.instance == instance { VoiceCall.current?.stop() }
    }
}
