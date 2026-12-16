import AppIntents
import Combine
import Foundation
import UIKit

/// Observe in the native app root; a cold launch need not have a view ready when the intent runs.
@MainActor
final class AssistantIntentRouter: NSObject, ObservableObject {
    enum Destination: Equatable { case voice, session(UUID), newChat, conversation(NativeAssistant.Request) }
    struct Route: Identifiable, Equatable { let id = UUID(); let destination: Destination }

    static let shared = AssistantIntentRouter()
    @Published private(set) var pending: Route?
    private(set) var conversationID: UUID?

    private override init() {
        super.init()
        NotificationCenter.default.addObserver(self, selector: #selector(cancelConversation(_:)),
                                               name: UIApplication.didEnterBackgroundNotification, object: nil)
    }

    func beginConversation() -> UUID {
        let id = UUID()
        conversationID = id
        return id
    }

    @objc func cancelConversation(_ notification: Notification? = nil) {
        conversationID = nil
        if case .conversation = pending?.destination { pending = nil }
    }

    func consumeConversation(_ id: UUID) -> Bool {
        guard id == conversationID else { return false }
        conversationID = nil
        return UIApplication.shared.applicationState != .background
    }

    func open(_ destination: Destination) { pending = Route(destination: destination) }
    func acknowledge(_ id: UUID) { if pending?.id == id { pending = nil } }
}

struct AssistantSessionEntity: AppEntity {
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "MatoLoop-Session"
    static let defaultQuery = AssistantSessionQuery()

    // Saved Shortcuts must not silently retarget a different instance or account.
    let id: String
    let sessionId: UUID
    let title: String

    var displayRepresentation: DisplayRepresentation { DisplayRepresentation(title: "\(title)") }

    init(session: NativeAssistant.Session, scope: NativeAssistant.Scope, title: String? = nil) {
        id = "\(scope.origin.absoluteString)|\(scope.userId.uuidString)|\(session.id.uuidString)"
        sessionId = session.id
        self.title = title ?? session.label
    }

    @MainActor
    func resolve(in assistant: NativeAssistant) async throws -> UUID {
        guard id == "\(assistant.scope.origin.absoluteString)|\(assistant.scope.userId.uuidString)|\(sessionId.uuidString)" else {
            throw NativeAssistant.Failure.changedScope
        }
        return try await assistant.session(with: sessionId).id
    }
}

struct AssistantSessionQuery: EntityStringQuery {
    @MainActor
    func entities(for identifiers: [AssistantSessionEntity.ID]) async throws -> [AssistantSessionEntity] {
        let assistant = try await NativeAssistant.connect()
        let prefix = "\(assistant.scope.origin.absoluteString)|\(assistant.scope.userId.uuidString)|"
        let ids = identifiers.prefix(30).compactMap { id in
            id.hasPrefix(prefix) ? UUID(uuidString: String(id.dropFirst(prefix.count))) : nil
        }
        guard !ids.isEmpty else { return [] }
        let items = try await assistant.sessions(with: ids)
        let entities = items.map { AssistantSessionEntity(session: $0, scope: assistant.scope) }
        return identifiers.compactMap { id in entities.first { $0.id == id } }
    }

    @MainActor
    func suggestedEntities() async throws -> [AssistantSessionEntity] {
        try await entities(matching: "")
    }

    @MainActor
    func entities(matching string: String) async throws -> [AssistantSessionEntity] {
        let assistant = try await NativeAssistant.connect()
        let term = string.trimmingCharacters(in: .whitespacesAndNewlines)
        let sessions = try await term.isEmpty ? assistant.recentSessions() : assistant.sessions(matching: term)
        var entities = sessions.map { AssistantSessionEntity(session: $0, scope: assistant.scope) }
        let title = "Persönlicher Chat"
        if (term.isEmpty || title.localizedStandardContains(term)), let personal = try? await assistant.existingPersonalSession() {
            if let index = entities.firstIndex(where: { $0.sessionId == personal }) {
                entities.remove(at: index)
                entities.insert(AssistantSessionEntity(session: sessions[index], scope: assistant.scope, title: title), at: 0)
            } else if let session = try? await assistant.session(with: personal) {
                entities.insert(AssistantSessionEntity(session: session, scope: assistant.scope, title: title), at: 0)
            }
        }
        return entities
    }
}

private struct ShortcutFailure: LocalizedError, CustomLocalizedStringResourceConvertible {
    let message: String
    var localizedStringResource: LocalizedStringResource { "\(message)" }
    var errorDescription: String? { message }
}

@MainActor private enum ShortcutMessage {
    private static var running = false

    static func send(_ input: String, to session: AssistantSessionEntity?, delivery: NativeAssistant.Delivery) async throws -> NativeAssistant.Outcome {
        guard !running else { throw ShortcutFailure(message: "MatoLoop bearbeitet bereits eine Kurzbefehl-Anfrage.") }
        running = true
        defer { running = false }
        let outcome: NativeAssistant.Outcome
        do {
            let text = input.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { throw NativeAssistant.Failure.empty }
            guard text.utf8.count <= 200_000 else { throw NativeAssistant.Failure.tooLong }
            let assistant = try await NativeAssistant.connect()
            let target = try await session?.resolve(in: assistant)
            let request = try await assistant.prepare(sessionId: target)
            outcome = try await assistant.send(request, text: text, delivery: delivery)
        } catch {
            throw ShortcutFailure(message: NativeAssistant.message(for: error))
        }
        switch outcome {
        case .notConfirmed: throw ShortcutFailure(message: "Das Senden konnte nicht bestätigt werden. Prüfe zuerst den Chat in MatoLoop, bevor du die Nachricht erneut sendest.")
        case .failed, .cancelled: throw ShortcutFailure(message: outcome.text)
        default: return outcome
        }
    }
}

struct AskMatoLoopIntent: AppIntent {
    static let title: LocalizedStringResource = "MatoLoop fragen"
    static let description = IntentDescription("Fragt im persönlichen oder ausgewählten Chat. Gibt die fertige Antwort als Text zurück.")
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresLocalDeviceAuthentication

    @Parameter(title: "Frage", requestValueDialog: "Was möchtest du MatoLoop fragen?")
    var question: String

    @Parameter(title: "Session (sonst persönlicher Chat)")
    var session: AssistantSessionEntity?

    static var parameterSummary: some ParameterSummary { Summary("MatoLoop fragen: \(\.$question)") { \.$session } }

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog & ReturnsValue<String?> {
        let result = try await ShortcutMessage.send(question, to: session, delivery: .question)
        guard case let .answer(text) = result else {
            return .result(value: String?.none, dialog: "\(result.text)")
        }
        let spoken = text.count <= 500 ? text : "\(text.prefix(300)) … Die vollständige Antwort findest du im Chat."
        return .result(value: Optional(text), dialog: "\(spoken)")
    }
}

struct SubmitMatoLoopTaskIntent: AppIntent {
    static let title: LocalizedStringResource = "Aufgabe übergeben"
    static let description = IntentDescription("Sendet eine Aufgabe, ohne auf das Ergebnis zu warten. Für Hinweise aktiviere Apple Push in MatoLoop.")
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresLocalDeviceAuthentication

    @Parameter(title: "Aufgabe", requestValueDialog: "Was soll MatoLoop erledigen?")
    var task: String
    @Parameter(title: "Session (sonst persönlicher Chat)")
    var session: AssistantSessionEntity?

    static var parameterSummary: some ParameterSummary { Summary("An MatoLoop übergeben: \(\.$task)") { \.$session } }

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let result = try await ShortcutMessage.send(task, to: session, delivery: .task)
        return .result(dialog: "\(result.text)")
    }
}

struct NewMatoLoopChatIntent: AppIntent {
    static let title: LocalizedStringResource = "Neuen Chat starten"
    static let openAppWhenRun = true
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresLocalDeviceAuthentication

    @MainActor
    func perform() async throws -> some IntentResult {
        AssistantIntentRouter.shared.open(.newChat)
        return .result()
    }
}

struct OpenMatoLoopSessionIntent: AppIntent {
    static let title: LocalizedStringResource = "Session öffnen"
    static let openAppWhenRun = true
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresLocalDeviceAuthentication

    @Parameter(title: "Session", requestValueDialog: "Welche Session möchtest du öffnen?")
    var session: AssistantSessionEntity

    static var parameterSummary: some ParameterSummary { Summary("\(\.$session) öffnen") }

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        do {
            let matches = try await AssistantSessionQuery().entities(for: [session.id])
            guard let match = matches.first else { return .result(dialog: "Diese Session ist nicht verfügbar.") }
            AssistantIntentRouter.shared.open(.session(match.sessionId))
            return .result(dialog: "Session wird geöffnet.")
        } catch { return .result(dialog: "\(NativeAssistant.message(for: error))") }
    }
}

// Existing saved shortcuts must not start transmitting audio after an update.
struct StartMatoLoopVoiceIntent: AppIntent {
    static let title: LocalizedStringResource = "Lokales Diktat öffnen"
    static let openAppWhenRun = true
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresLocalDeviceAuthentication

    @MainActor
    func perform() async throws -> some IntentResult {
        AssistantIntentRouter.shared.open(.voice)
        return .result()
    }
}

struct StartMatoLoopConversationIntent: AppIntent {
    static let title: LocalizedStringResource = "Sprachgespräch starten"
    static let description = IntentDescription("Startet im persönlichen Chat ein Echtzeitgespräch. Dein Mikrofon-Audio geht direkt an den eingerichteten Provider.")
    static let openAppWhenRun = true
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresLocalDeviceAuthentication

    @MainActor
    func perform() async throws -> some IntentResult {
        let router = AssistantIntentRouter.shared
        let id = router.beginConversation()
        do {
            let assistant = try await NativeAssistant.connect()
            guard router.conversationID == id else { throw CancellationError() }
            let request = try await assistant.prepare(runId: id)
            try Task.checkCancellation()
            guard router.conversationID == id else { throw CancellationError() }
            router.open(.conversation(request))
            return .result()
        } catch {
            if router.conversationID == id { router.cancelConversation() }
            if error is CancellationError { throw error }
            throw ShortcutFailure(message: NativeAssistant.message(for: error))
        }
    }
}

struct MatoLoopShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: AskMatoLoopIntent(), phrases: ["Frage \(.applicationName)", "\(.applicationName) fragen"],
                    shortTitle: "MatoLoop fragen", systemImageName: "bubble.left")
        AppShortcut(intent: StartMatoLoopConversationIntent(), phrases: ["Sprich mit \(.applicationName)", "Sprachgespräch in \(.applicationName) starten"],
                    shortTitle: "Sprachgespräch starten", systemImageName: "waveform")
        AppShortcut(intent: SubmitMatoLoopTaskIntent(), phrases: ["Gib \(.applicationName) eine Aufgabe", "Aufgabe an \(.applicationName) übergeben"],
                    shortTitle: "Aufgabe übergeben", systemImageName: "checklist")
        AppShortcut(intent: NewMatoLoopChatIntent(), phrases: ["Starte einen neuen Chat in \(.applicationName)", "Neuer Chat in \(.applicationName)"],
                    shortTitle: "Neuen Chat starten", systemImageName: "square.and.pencil")
        AppShortcut(intent: OpenMatoLoopSessionIntent(), phrases: ["Session in \(.applicationName) öffnen", "Öffne einen Chat in \(.applicationName)"],
                    shortTitle: "Session öffnen", systemImageName: "tray")
        AppShortcut(intent: StartMatoLoopVoiceIntent(), phrases: ["Sprachmodus in \(.applicationName) starten", "Diktat in \(.applicationName) öffnen"],
                    shortTitle: "Lokales Diktat öffnen", systemImageName: "mic")
    }
}
