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
    private let voice = CarPlayVoice()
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
                     AVAudioSession.mediaServicesWereLostNotification] {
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
        let states = [("speaking", "MatoLoop spricht"), ("listening", "Ich höre zu"), ("waiting", "Bitte warten")]
        let template = CPVoiceControlTemplate(voiceControlStates: states.map { id, title in
            CPVoiceControlState(identifier: id, titleVariants: [title], image: nil, repeats: false)
        })
        template.trailingNavigationBarButtons = [CPBarButton(title: "Beenden") { [weak self] _ in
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
            speak("Wie kann ich dir helfen? Sag Stopp zum Beenden.", followUp: true)
        }
    }

    private func listen() {
        guard visible, CarPlayAccess.isEnabled else { stop(); return }
        control?.activateVoiceControlState(withIdentifier: "listening")
        do {
            try voice.listen { [weak self] phrase in
                guard let self else { return }
                guard let phrase, visible else { stop(); return }
                let command = phrase.lowercased().trimmingCharacters(in: .punctuationCharacters.union(.whitespacesAndNewlines))
                if ["stopp", "stop", "beenden", "abbrechen", "gespräch beenden", "tschüss", "danke das war's"].contains(command) {
                    stop()
                } else {
                    ask(phrase)
                }
            }
        } catch { stop("Spracherkennung nicht verfügbar") }
    }

    private func ask(_ phrase: String) {
        control?.activateVoiceControlState(withIdentifier: "waiting")
        request = Task { [weak self] in
            do {
                let outcome = try await CarPlayAccess.ask(phrase)
                guard !Task.isCancelled, let self else { return }
                switch outcome {
                case .answer(let answer):
                    speak(answer, followUp: true)
                case .approval: speak("Eine Freigabe ist nötig. Das Gespräch endet hier.")
                case .input: speak("Eine persönliche Eingabe ist nötig. Das Gespräch endet hier.")
                case .longAnswer: speak("Diese Antwort wird im Auto nicht vorgelesen.")
                case .continuing: speak("Die Anfrage läuft noch. Ich beende das Gespräch.")
                case .accepted, .statusUnknown, .cancelled, .failed, .notConfirmed: speak("Ich konnte die Anfrage nicht abschließen.")
                }
            } catch {
                guard !Task.isCancelled else { return }
                let issue = error as? CarPlayAccess.Failure ?? .network
                self?.speak(issue.errorDescription ?? "Verbindung unterbrochen.")
            }
        }
    }

    private func speak(_ text: String, followUp: Bool = false) {
        guard visible, CarPlayAccess.isEnabled else { stop(); return }
        control?.activateVoiceControlState(withIdentifier: "speaking")
        do {
            try voice.speak(text) { [weak self] finished in
                if finished && followUp { self?.listen() } else { self?.stop() }
            }
        } catch { stop("Sprachausgabe nicht verfügbar") }
    }

    private func stop(_ status: String? = nil, dismiss: Bool = true) {
        guard let template = control else { return }
        control = nil
        request?.cancel()
        request = nil
        voice.stop()
        if dismiss, controller?.presentedTemplate === template {
            controller?.dismissTemplate(animated: false, completion: nil)
        }
        refresh(status)
    }
}
