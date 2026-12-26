import AVFoundation
import CarPlay
import UIKit

@available(iOS 26.4, *)
@MainActor
final class CarPlaySceneDelegate: NSObject, CPTemplateApplicationSceneDelegate, CPInterfaceControllerDelegate {
    private weak var scene: CPTemplateApplicationScene?
    private var controller: CPInterfaceController?
    private var control: CPVoiceControlTemplate?
    private var request: Task<Void, Never>?
    private var voice: VoiceCall?
    private let start = CPListItem(text: "Gespräch starten", detailText: nil, image: UIImage(systemName: "mic.fill"))

    func templateApplicationScene(_ templateApplicationScene: CPTemplateApplicationScene,
                                  didConnect interfaceController: CPInterfaceController) {
        scene = templateApplicationScene
        controller = interfaceController
        interfaceController.delegate = self
        start.handler = { [weak self] _, completion in
            completion()
            self?.begin()
        }
        let root = CPListTemplate(title: "MatoLoop", sections: [CPListSection(items: [start])])
        interfaceController.setRootTemplate(root, animated: false, completion: nil)
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(accessChanged), name: CarPlayAccess.changed, object: nil)
        for name in [AVAudioSession.interruptionNotification, AVAudioSession.routeChangeNotification,
                     AVAudioSession.mediaServicesWereLostNotification, AVAudioSession.mediaServicesWereResetNotification] {
            center.addObserver(self, selector: #selector(audioChanged(_:)), name: name, object: nil)
        }
        refresh()
    }

    func templateApplicationScene(_ templateApplicationScene: CPTemplateApplicationScene,
                                  didDisconnectInterfaceController interfaceController: CPInterfaceController) {
        NotificationCenter.default.removeObserver(self)
        stop(dismiss: false)
        interfaceController.delegate = nil
        controller = nil
        scene = nil
    }

    func sceneDidBecomeActive(_ scene: UIScene) { refresh() }
    func sceneWillResignActive(_ scene: UIScene) { stop() }
    func sceneDidEnterBackground(_ scene: UIScene) { stop() }

    func templateWillDisappear(_ template: CPTemplate, animated: Bool) {
        if template === control { stop(dismiss: false) }
    }

    @objc private func accessChanged() {
        stop()
        refresh()
    }

    @objc private nonisolated func audioChanged(_ notification: Notification) {
        if notification.name == AVAudioSession.routeChangeNotification {
            let reason = notification.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt
            guard reason == AVAudioSession.RouteChangeReason.oldDeviceUnavailable.rawValue
                || reason == AVAudioSession.RouteChangeReason.noSuitableRouteForCategory.rawValue else { return }
        }
        Task { @MainActor [weak self] in self?.stop() }
    }

    private func refresh(_ status: String? = nil) {
        let ready = CarPlayAccess.isEnabled
        start.isEnabled = ready
        start.setDetailText(ready ? (status ?? "Persönlicher Chat") : "CarPlay-Zugang nicht aktiv")
    }

    private var visible: Bool {
        guard let control else { return false }
        return scene?.activationState == .foregroundActive && controller?.presentedTemplate === control
    }

    private func begin() {
        guard let controller, controller.presentedTemplate == nil, control == nil,
              scene?.activationState == .foregroundActive, CarPlayAccess.isEnabled else { refresh(); return }
        let states = [("waiting", "Bitte warten"), ("speaking", "MatoLoop spricht"),
                      ("listening", "Ich höre zu"), ("muted", "Mikrofon stumm")]
        let template = CPVoiceControlTemplate(voiceControlStates: states.map { id, title in
            CPVoiceControlState(identifier: id, titleVariants: [title], image: nil, repeats: false)
        })
        template.trailingNavigationBarButtons = [CPBarButton(title: "Beenden") { [weak self, weak template] _ in
            guard let template, self?.control === template else { return }
            self?.stop()
        }]
        control = template
        controller.presentTemplate(template, animated: true) { [weak self, weak template, weak controller] shown, _ in
            guard let self, let template, self.control === template else {
                if shown, controller?.presentedTemplate === template {
                    controller?.dismissTemplate(animated: false, completion: nil)
                }
                return
            }
            guard shown, visible else { stop(); return }
            connect()
        }
    }

    private func connect() {
        guard let template = control else { return }
        template.activateVoiceControlState(withIdentifier: "waiting")
        let visible = { [weak self, weak template] in
            guard let self, let template else { return false }
            return self.control === template && self.visible
        }
        request = Task { [weak self] in
            do {
                let call = try await CarPlayAccess.startVoice(visible: visible)
                guard !Task.isCancelled, let self, visible() else { call.stop(); return }
                guard VoiceCall.current === call else { stop("Verbindung unterbrochen"); return }
                voice = call
                call.onPhase = { [weak self, weak call] phase in
                    guard let self, let call, self.voice === call else { return }
                    guard visible() else { self.stop(); return }
                    let state = call.muted ? "muted" : (phase == "thinking" ? "waiting" : phase)
                    self.control?.activateVoiceControlState(withIdentifier: state)
                }
                call.onEnd = { [weak self, weak call] failed in
                    guard let self, let call, self.voice === call else { return }
                    self.stop(failed ? "Verbindung unterbrochen" : nil)
                }
                if call.phase != "starting" { call.onPhase?(call.phase) }
            } catch {
                guard !Task.isCancelled else { return }
                let issue = error as? CarPlayAccess.Failure ?? .network
                self?.stop(issue.errorDescription)
            }
        }
    }

    private func stop(_ status: String? = nil, dismiss: Bool = true) {
        guard let template = control else { return }
        control = nil
        request?.cancel()
        request = nil
        voice?.stop()
        voice = nil
        if dismiss, controller?.presentedTemplate === template {
            controller?.dismissTemplate(animated: false, completion: nil)
        }
        refresh(status)
    }
}
