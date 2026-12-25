import Foundation
import UserNotifications

final class NotificationService: UNNotificationServiceExtension {
    private let lock = NSLock()
    private var completion: ((UNNotificationContent?) -> Void)?

    override func didReceive(_ request: UNNotificationRequest,
                             withContentHandler contentHandler: @escaping (UNNotificationContent) -> Void) {
        let original = request.content
        lock.withLock {
            completion = { contentHandler($0 ?? original) }
        }
        guard let preview = PushPreview.decrypt(original.userInfo),
              let content = original.mutableCopy() as? UNMutableNotificationContent else {
            finish(nil)
            return
        }
        content.title = preview.title
        content.body = preview.body
        content.categoryIdentifier = preview.notificationCategory
        finish(content)
    }

    override func serviceExtensionTimeWillExpire() {
        finish(nil)
    }

    private func finish(_ content: UNNotificationContent?) {
        let handler = lock.withLock {
            defer { completion = nil }
            return completion
        }
        handler?(content)
    }
}
