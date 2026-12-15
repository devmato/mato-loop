import SwiftUI
import UserNotifications

@MainActor final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    func application(_ application: UIApplication, didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        Push.shared.received(token: deviceToken.map { String(format: "%02x", $0) }.joined())
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        Push.shared.status = "Die Registrierung bei Apple ist fehlgeschlagen."
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        guard let id = (notification.request.content.userInfo["subscriptionId"] as? String).flatMap(UUID.init(uuidString:)),
              await Push.shared.accepts(subscription: id) else { return [] }
        return [.banner, .list, .sound]
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse) async {
        let payload = response.notification.request.content.userInfo
        guard let id = (payload["subscriptionId"] as? String).flatMap(UUID.init(uuidString:)) else { return }
        let target = Push.path(for: payload["target"] as? [String: String] ?? [:])
        await Push.shared.open(subscription: id, path: target)
    }
}

@MainActor final class Push: ObservableObject {
    struct Route: Equatable { let id = UUID(); let path: String }
    static let shared = Push()
    @Published private(set) var pending: Route?
    @Published var status = ""
    @Published private(set) var enabled = UserDefaults.standard.bool(forKey: "MatoLoop.push.enabled")
    private let serverPath = "/api/notifications/native-push/subscriptions"
    private var token: String?
    private var serial: Task<Void, Never>?
    private var disconnecting = false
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

    func activate() async {
        guard enabled else { return }
        let permission = await UNUserNotificationCenter.current().notificationSettings().authorizationStatus
        if permission == .authorized || permission == .provisional || permission == .ephemeral {
            UIApplication.shared.registerForRemoteNotifications()
        } else {
            await disconnect()
            status = "Mitteilungen sind in den iOS-Einstellungen nicht erlaubt."
        }
    }

    func setEnabled(_ value: Bool) async {
        let granted: Bool
        if value {
            granted = (try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge])) ?? false
        } else { granted = false }
        enabled = value && granted
        UserDefaults.standard.set(enabled, forKey: "MatoLoop.push.enabled")
        if enabled { await activate() }
        else {
            UIApplication.shared.unregisterForRemoteNotifications()
            await disconnect()
            status = value ? "Mitteilungen sind in den iOS-Einstellungen nicht erlaubt." : "Apple Push ist auf diesem Gerät aus."
        }
    }

    func received(token: String) { self.token = token; sync() }

    func sync() {
        let previous = serial
        serial = Task {
            await previous?.value
            guard enabled, !disconnecting, let token, let instance = InstanceStore.current,
                  SessionCookie.read(instance) != nil else { return }
            do {
                let (_, response) = try await APIClient(origin: instance.origin).json(serverPath, method: "PUT",
                    body: ["token": token, "environment": environment])
                guard InstanceStore.current == instance,
                      let id = response.value(forHTTPHeaderField: "X-MatoLoop-Push-Subscription").flatMap(UUID.init(uuidString:)) else { return }
                registration = Registration(id: id, store: instance.storeID, token: token)
                status = "Für Apple Push registriert."
            } catch {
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
        registration = nil
        pending = nil
        UNUserNotificationCenter.current().removeAllDeliveredNotifications()
        guard let old, let instance = InstanceStore.current, old.store == instance.storeID else { return }
        _ = try? await APIClient(origin: instance.origin).json(serverPath, method: "DELETE",
            body: ["token": old.token, "environment": environment])
    }

    func open(subscription: UUID, path: String) {
        guard accepts(subscription: subscription) else { return }
        pending = Route(path: path)
    }

    func acknowledge(_ id: UUID) { if pending?.id == id { pending = nil } }
    func accepts(subscription: UUID) -> Bool {
        guard enabled, !disconnecting, let instance = InstanceStore.current, SessionCookie.read(instance) != nil,
              let registration else { return false }
        return subscription == registration.id && registration.store == instance.storeID
    }

    func cookieLost() { registration = nil; pending = nil; UNUserNotificationCenter.current().removeAllDeliveredNotifications() }

    nonisolated static func path(for target: [String: String]) -> String {
        func uuid(_ key: String) -> String? { target[key].flatMap(UUID.init(uuidString:))?.uuidString.lowercased() }
        switch target["type"] {
        case "session", "memoryApproval":
            if let id = uuid("sessionId") { return "/?session=\(id)" }
            if target["type"] == "memoryApproval", let id = uuid("approvalId") { return "/settings/memory?tab=dreaming&approval=\(id)" }
        case "automationRun":
            if let automation = uuid("automationId"), let run = uuid("runId") { return "/settings/automations/\(automation)?run=\(run)" }
        default: break
        }
        return "/?controlCenter=notifications"
    }
}
