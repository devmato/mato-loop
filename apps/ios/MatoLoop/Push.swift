import CryptoKit
import SwiftUI
import UserNotifications

@MainActor final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    func application(_ application: UIApplication, didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        UNUserNotificationCenter.current().setNotificationCategories(Push.categories)
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        Push.shared.received(token: deviceToken.map { String(format: "%02x", $0) }.joined())
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        Push.shared.registrationFailed()
    }

    func application(_ application: UIApplication, didReceiveRemoteNotification userInfo: [AnyHashable: Any]) async -> UIBackgroundFetchResult {
        guard userInfo["sync"] as? Bool == true,
              let id = (userInfo["subscriptionId"] as? String).flatMap(UUID.init(uuidString:)),
              let task = Push.shared.refreshState(for: id, immediate: true) else { return .noData }
        return await task.value ? .newData : .failed
    }

    func applicationProtectedDataDidBecomeAvailable(_ application: UIApplication) {
        Push.shared.resumeRefresh()
    }

    // The async delegate bridge can call UIKit's completion off the main thread on resume.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                           withCompletionHandler completionHandler: @escaping @Sendable (UNNotificationPresentationOptions) -> Void) {
        // A push already in transit can arrive after the app regained focus.
        Task { @MainActor in completionHandler([]) }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                           withCompletionHandler completionHandler: @escaping @Sendable () -> Void) {
        Task { @MainActor in
            await self.handle(response)
            completionHandler()
        }
    }

    private func handle(_ response: UNNotificationResponse) async {
        let payload = response.notification.request.content.userInfo
        guard let id = (payload["subscriptionId"] as? String).flatMap(UUID.init(uuidString:)) else { return }
        let preview = PushPreview.decrypt(payload)
        // Older deliveries kept routing metadata outside the encrypted envelope.
        let target = preview?.target ?? (payload["target"] as? [String: String])
        if response.actionIdentifier == UNNotificationDefaultActionIdentifier {
            Push.shared.open(subscription: id, path: Push.path(for: target ?? [:]))
            return
        }
        let action = response.actionIdentifier
        if let preview, action == preview.notificationCategory + ".review",
           preview.notificationCategory == response.notification.request.content.categoryIdentifier {
            Push.shared.open(subscription: id, path: Push.path(for: target ?? [:]))
            return
        }
        guard action != UNNotificationDismissActionIdentifier, !action.hasSuffix(".later"),
              let content = preview, let refs = content.refs ?? (payload["refs"] as? [String]),
              content.category == content.notificationCategory,
              content.category == response.notification.request.content.categoryIdentifier,
              let ticket = content.action, action.hasPrefix(content.category + ".") else { return }
        let decision = String(action.dropFirst(content.category.count + 1))
        let text = (response as? UNTextInputNotificationResponse)?.userText
        await Push.shared.perform(subscription: id, action: decision,
                                  refs: refs, ticket: ticket, text: text, target: target)
    }
}

@MainActor final class Push: ObservableObject {
    struct Route: Equatable { let id = UUID(); let subscription: UUID; let path: String }
    static let shared = Push()
    static var categories: Set<UNNotificationCategory> {
        func category(_ name: String, _ hint: String, _ actions: [(String, String, String)]) -> UNNotificationCategory {
            let buttons: [UNNotificationAction] = actions.map { kind, title, symbol in
                let id = name + "." + kind
                let icon = UNNotificationActionIcon(systemImageName: symbol)
                if kind == "reply" || kind == "answer" {
                    return UNTextInputNotificationAction(identifier: id, title: title, options: [.authenticationRequired],
                                                         icon: icon, textInputButtonTitle: "Senden", textInputPlaceholder: "Antwort")
                }
                if kind == "review" {
                    return UNNotificationAction(identifier: id, title: title, options: [.foreground, .authenticationRequired], icon: icon)
                }
                return UNNotificationAction(identifier: id, title: title,
                    options: kind == "deny" ? [.authenticationRequired, .destructive] : [.authenticationRequired], icon: icon)
            }
            return UNNotificationCategory(identifier: name, actions: buttons, intentIdentifiers: [],
                                           hiddenPreviewsBodyPlaceholder: hint, categorySummaryFormat: nil, options: [])
        }
        let read = ("read", "Als gelesen markieren", "envelope.open")
        // Apple Watch Double Tap selects the first nondestructive action. Never consent by gesture.
        let later = ("later", "Später im Chat prüfen", "clock")
        let review = ("review", "Details prüfen", "text.bubble")
        let allowRun = ("allow_once", "Für diesen Lauf erlauben", "checkmark")
        let allowSession = ("allow_session", "Für diese Session erlauben", "checkmark.circle")
        let deny = ("deny", "Ablehnen", "xmark")
        let choices = (1...3).map { ("option\($0)", "Option \($0)", "\($0).circle") }
        return [category("ML_MESSAGE", "Neue Antwort", [("reply", "Antworten", "arrowshape.turn.up.left"), read]),
                category("ML_READ", "Neuer Hinweis", [read]),
                category("ML_QUESTION", "Rückfrage", [("answer", "Antworten", "text.bubble")]),
                category("ML_YESNO", "Rückfrage", [later, ("yes", "Ja", "checkmark"), ("no", "Nein", "xmark")]),
                category("ML_CHOICE_2", "Rückfrage", [later, choices[0], choices[1]]),
                category("ML_CHOICE_3", "Rückfrage", [later] + choices),
                category("ML_APPROVAL", "Freigabe erforderlich", [review, allowRun, deny]),
                category("ML_APPROVAL_SESSION", "Freigabe erforderlich", [review, allowRun, allowSession, deny]),
                category("ML_APPROVAL_SESSION_ONLY", "Freigabe erforderlich", [review, allowSession, deny]),
                category("ML_APPROVAL_MEMORY", "Memory-Vorschlag", [review, ("approve", "Genehmigen", "checkmark"), deny]),
                category("ML_APPROVAL_REVIEW", "Freigabe erforderlich", [review])]
    }
    @Published private(set) var pending: Route?
    static let changed = Notification.Name("MatoLoop.pushChanged")
    private var status = "" {
        didSet { NotificationCenter.default.post(name: Self.changed, object: nil) }
    }
    private(set) var enabled = UserDefaults.standard.bool(forKey: "MatoLoop.push.enabled")
    private var acceptingTokens = false
    private var confirmed = false
    private let serverPath = "/api/notifications/native-push/subscriptions"
    private var token: String?
    private var serial: Task<Void, Never>?
    private var disconnecting = false
    private var refresh: Task<Bool, Never>?
    private var refreshPending = false
    private var generation = 0
    private struct Registration: Codable {
        let id: UUID
        let store: UUID
        let token: String
    }
    private var registration: Registration? {
        get { UserDefaults.standard.data(forKey: "MatoLoop.push.registration").flatMap { try? JSONDecoder().decode(Registration.self, from: $0) } }
        set { UserDefaults.standard.set(newValue.flatMap { try? JSONEncoder().encode($0) }, forKey: "MatoLoop.push.registration") }
    }
    private var environment: String { Bundle.main.object(forInfoDictionaryKey: "MatoLoopPushEnvironment") as? String ?? "sandbox" }

    func siriReplyTarget(for origin: URL) async -> String {
        let permission = await UNUserNotificationCenter.current().notificationSettings().authorizationStatus
        guard permission == .authorized || permission == .provisional || permission == .ephemeral,
              enabled, !disconnecting, let instance = InstanceStore.current, instance.origin == origin,
              let registration, registration.store == instance.storeID,
              token == nil || registration.token == token else { return "off" }
        return registration.id.uuidString.lowercased()
    }

    // A cached subscription is useful for opening a notification on cold launch,
    // but it does not confirm delivery for the current login or APNs token.
    var registered: Bool {
        guard confirmed, UIApplication.shared.isRegisteredForRemoteNotifications,
              let registration, registration.token == token else { return false }
        return accepts(subscription: registration.id)
    }

    func permission() async -> String {
        switch await UNUserNotificationCenter.current().notificationSettings().authorizationStatus {
        case .authorized, .provisional, .ephemeral: return "granted"
        case .notDetermined: return "prompt"
        default: return "denied"
        }
    }

    func message(permission: String) -> String {
        guard enabled else { return "Apple Push ist auf diesem Gerät aus." }
        if permission == "denied" { return "Mitteilungen sind in den iOS-Einstellungen nicht erlaubt." }
        if permission == "prompt" { return "Erlaube Mitteilungen auf diesem Gerät." }
        guard let instance = InstanceStore.current, SessionCookie.read(instance) != nil else {
            return "Melde dich zuerst bei MatoLoop an."
        }
        return status.isEmpty || (confirmed && !registered) ? "Apple Push wird eingerichtet …" : status
    }

    func activate() async {
        guard enabled else { return }
        let permission = await permission()
        guard enabled, !disconnecting else { return }
        acceptingTokens = permission == "granted"
        if acceptingTokens {
            refreshState(immediate: true)
            if !registered { status = "" }
            UIApplication.shared.registerForRemoteNotifications()
        } else {
            token = nil
            await disconnect()
        }
    }

    func setEnabled(_ value: Bool) async {
        enabled = value
        UserDefaults.standard.set(value, forKey: "MatoLoop.push.enabled")
        if value {
            _ = try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge])
            await activate()
        } else {
            acceptingTokens = false
            token = nil
            UIApplication.shared.unregisterForRemoteNotifications()
            await disconnect()
        }
    }

    func registrationFailed() {
        guard acceptingTokens, enabled else { return }
        token = nil
        confirmed = false
        status = "Die Registrierung bei Apple ist fehlgeschlagen."
    }

    func received(token: String) {
        guard acceptingTokens, enabled else { return }
        if self.token != token {
            self.token = token
            confirmed = false
            status = ""
        }
        sync()
    }

    func sync() {
        let previous = serial
        serial = Task {
            await previous?.value
            guard enabled, !disconnecting, let token, let instance = InstanceStore.current,
                  SessionCookie.read(instance) != nil else { return }
            let version = generation
            do {
                let key = registration.flatMap { PushPreview.key(for: $0.id) }
                    ?? SymmetricKey(size: .bits256).withUnsafeBytes { Data($0) }
                let body: [String: Any] = ["token": token, "environment": environment, "interactive": true,
                                           "previewKey": key.base64EncodedString()]
                let api = APIClient(origin: instance.origin)
                let response: HTTPURLResponse
                do {
                    response = try await api.json(serverPath, method: "PUT", body: body).1
                } catch APIClient.Failure.http(422) {
                    // Keep basic delivery on servers that predate interactive registration.
                    response = try await api.json(serverPath, method: "PUT", body: ["token": token, "environment": environment]).1
                }
                guard InstanceStore.current == instance,
                      let id = response.value(forHTTPHeaderField: "X-MatoLoop-Push-Subscription").flatMap(UUID.init(uuidString:)) else {
                    throw APIClient.Failure.incompatible
                }
                guard version == generation else { return }
                registration = Registration(id: id, store: instance.storeID, token: token)
                guard enabled, !disconnecting, self.token == token else { return }
                confirmed = true
                guard response.value(forHTTPHeaderField: "X-MatoLoop-Push-Version") == "1" else {
                    PushPreview.clear()
                    status = "Apple Push ist aktiv. Für Vorschauen und Aktionen ist ein Serverupdate nötig."
                    return
                }
                let needsKey = PushPreview.key(for: id) != key
                if needsKey {
                    do { try PushPreview.save(key: key, subscription: id) }
                    catch {
                        PushPreview.clear()
                        status = "Der Schlüssel für die Vorschau konnte nicht gespeichert werden."
                        return
                    }
                }
                status = "Verschlüsselte Vorschauen und Direktaktionen sind aktiv."
                if needsKey { refreshState() }
                else { resumeRefresh() }
            } catch {
                guard version == generation, enabled, !disconnecting, self.token == token else { return }
                confirmed = false
                status = "Apple Push ist auf diesem Server nicht verfügbar oder noch nicht eingerichtet."
            }
        }
    }

    func disconnect() async {
        guard !disconnecting else { return }
        disconnecting = true
        defer { disconnecting = false }
        await serial?.value
        let old = registration
        cookieLost()
        guard let old, let instance = InstanceStore.current, old.store == instance.storeID else { return }
        _ = try? await APIClient(origin: instance.origin).json(serverPath, method: "DELETE",
            body: ["token": old.token, "environment": environment])
    }

    func open(subscription: UUID, path: String) {
        // A tap may arrive before the login keychain is unlocked. Recheck it at delivery.
        guard enabled, !disconnecting, let registration, registration.id == subscription,
              registration.store == InstanceStore.current?.storeID else { return }
        pending = Route(subscription: subscription, path: path)
    }

    func finishOpen(_ id: UUID) { if pending?.id == id { pending = nil } }
    func accepts(subscription: UUID) -> Bool {
        guard enabled, !disconnecting, let instance = InstanceStore.current, SessionCookie.read(instance) != nil,
              let registration else { return false }
        return subscription == registration.id && registration.store == instance.storeID
    }

    func cookieLost() {
        refresh?.cancel()
        refresh = nil
        refreshPending = false
        confirmed = false
        registration = nil
        pending = nil
        generation += 1
        status = ""
        PushPreview.clear()
        let center = UNUserNotificationCenter.current()
        center.removeAllDeliveredNotifications()
        center.setBadgeCount(0, withCompletionHandler: nil)
    }

    func perform(subscription: UUID, action: String, refs: [String], ticket: String, text: String?,
                 target: [String: String]?) async {
        guard accepts(subscription: subscription), PushPreview.key(for: subscription) != nil,
              let instance = InstanceStore.current else { return }
        var body: [String: Any] = ["subscription": subscription.uuidString, "refs": refs, "ticket": ticket, "action": action]
        if let text { body["text"] = text }
        do {
            _ = try await APIClient(origin: instance.origin).post(serverPath + "/action", body: body)
            _ = await refreshState(for: subscription, immediate: true)?.value
        } catch {
            guard accepts(subscription: subscription) else { return }
            // A timeout may follow acceptance. Never replay a decision or a message.
            let note = UNMutableNotificationContent()
            note.body = "Aktion nicht bestätigt. Prüfe den aktuellen Stand in MatoLoop."
            note.userInfo = ["subscriptionId": subscription.uuidString, "target": target ?? [:]]
            try? await UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString,
                                                                                   content: note, trigger: nil))
        }
    }

    func resumeRefresh() {
        if refreshPending && refresh == nil { refreshState(immediate: true, retry: false) }
    }

    // Merge bursts before starting, then allow one follow-up for changes during the request.
    // A background callback waits for one request only, not a chain of network timeouts.
    @discardableResult
    func refreshState(for subscription: UUID? = nil, immediate: Bool = false, retry: Bool = true) -> Task<Bool, Never>? {
        guard enabled, !disconnecting, let id = registration?.id, subscription == nil || subscription == id else { return nil }
        refreshPending = true
        guard UIApplication.shared.isProtectedDataAvailable, accepts(subscription: id) else { return nil }
        if let refresh { return refresh }
        refresh = Task {
            if !immediate { try? await Task.sleep(for: .milliseconds(350)) }
            // Registration may have rotated while a local refresh was queued.
            guard !Task.isCancelled, let current = registration?.id else { return false }
            refreshPending = false
            let success = await reconcile(current)
            guard !Task.isCancelled else { return false }
            refresh = nil
            if refreshPending { refreshState() }
            else if !success { refreshPending = retry || !UIApplication.shared.isProtectedDataAvailable }
            return success
        }
        return refresh
    }

    private func reconcile(_ id: UUID) async -> Bool {
        struct State: Decodable { let unread: Int; let active: Set<UUID> }
        let center = UNUserNotificationCenter.current()
        let delivered = await center.deliveredNotifications()
        guard accepts(subscription: id), let instance = InstanceStore.current else { return false }
        var groups = [String: Set<UUID>]()
        for item in delivered {
            let info = item.request.content.userInfo
            guard let raw = info["subscriptionId"] as? String else { continue }
            if UUID(uuidString: raw) != id {
                center.removeDeliveredNotifications(withIdentifiers: [item.request.identifier])
            } else if let refs = PushPreview.decrypt(info)?.refs ?? (info["refs"] as? [String]), !refs.isEmpty {
                groups[item.request.identifier] = Set(refs.compactMap(UUID.init(uuidString:)))
            }
        }
        let refs = Set(groups.values.flatMap { $0 }).map(\.uuidString)
        guard let data = try? await APIClient(origin: instance.origin).post(serverPath + "/state",
            body: ["subscription": id.uuidString, "refs": refs]),
              let state = try? JSONDecoder().decode(State.self, from: data), !Task.isCancelled,
              accepts(subscription: id) else { return false }
        center.removeDeliveredNotifications(withIdentifiers: groups.compactMap { key, ids in
            ids.isDisjoint(with: state.active) ? key : nil
        })
        // Clearing the badge can also clear delivered alerts. A focused chat may
        // have a pending request without any corresponding unread inbox item.
        if state.unread > 0 || state.active.isEmpty {
            try? await center.setBadgeCount(state.unread)
        }
        return true
    }

    nonisolated static func path(for target: [String: String]) -> String {
        func uuid(_ key: String) -> String? { target[key].flatMap(UUID.init(uuidString:))?.uuidString.lowercased() }
        switch target["type"] {
        case "session", "memoryApproval":
            if let id = uuid("sessionId") {
                let path = "/?session=\(id)"
                if let approval = uuid("approvalId") { return path + "&approval=\(approval)" }
                if let question = uuid("questionId") { return path + "&question=\(question)" }
                return path
            }
            if target["type"] == "memoryApproval", let id = uuid("approvalId") { return "/settings/memory?tab=dreaming&approval=\(id)" }
        case "automationRun":
            if let automation = uuid("automationId"), let run = uuid("runId") { return "/settings/automations/\(automation)?run=\(run)" }
        default: break
        }
        return "/?controlCenter=notifications"
    }
}
