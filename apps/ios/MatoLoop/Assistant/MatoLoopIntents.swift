import AppIntents
import Combine
import Foundation

/// Observe in the native app root; a cold launch need not have a view ready when the intent runs.
@MainActor
final class AssistantIntentRouter: ObservableObject {
    enum Destination: Equatable { case voice, session(UUID) }
    struct Route: Identifiable, Equatable { let id = UUID(); let destination: Destination }

    static let shared = AssistantIntentRouter()
    @Published private(set) var pending: Route?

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
        let assistant = try await NativeAssistant.connect()
        var entities = try await assistant.recentSessions().map { AssistantSessionEntity(session: $0, scope: assistant.scope) }
        if let personal = try? await assistant.existingPersonalSession(),
           let session = try? await assistant.session(with: personal), !entities.contains(where: { $0.sessionId == personal }) {
            entities.insert(AssistantSessionEntity(session: session, scope: assistant.scope, title: "Persönlicher Chat"), at: 0)
        }
        return entities
    }

    func entities(matching string: String) async throws -> [AssistantSessionEntity] {
        try await suggestedEntities().filter { $0.title.localizedStandardContains(string) }
    }
}

private enum AskGate {
    @MainActor static var running = false
}

struct AskMatoLoopIntent: AppIntent {
    static let title: LocalizedStringResource = "MatoLoop fragen"
    static let description = IntentDescription("Stellt deinem persönlichen MatoLoop-Chat eine Frage.")
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresLocalDeviceAuthentication

    @Parameter(title: "Frage", requestValueDialog: "Was möchtest du MatoLoop fragen?")
    var question: String

    static var parameterSummary: some ParameterSummary { Summary("MatoLoop fragen: \(\.$question)") }

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        guard !AskGate.running else { return .result(dialog: "MatoLoop bearbeitet bereits eine Kurzbefehl-Anfrage.") }
        AskGate.running = true
        defer { AskGate.running = false }
        do {
            let text = question.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { throw NativeAssistant.Failure.empty }
            guard text.utf8.count <= 200_000 else { throw NativeAssistant.Failure.tooLong }
            let assistant = try await NativeAssistant.connect()
            let request = try await assistant.prepare()
            let outcome = try await assistant.send(request, text: text)
            if case .notConfirmed = outcome {
                return .result(dialog: "Das Senden konnte nicht bestätigt werden. Prüfe zuerst den persönlichen Chat in MatoLoop, bevor du die Frage erneut stellst.")
            }
            return .result(dialog: "\(outcome.text)")
        } catch {
            return .result(dialog: "\(NativeAssistant.message(for: error))")
        }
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

struct StartMatoLoopVoiceIntent: AppIntent {
    static let title: LocalizedStringResource = "Sprachmodus starten"
    static let openAppWhenRun = true
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresLocalDeviceAuthentication

    @MainActor
    func perform() async throws -> some IntentResult {
        AssistantIntentRouter.shared.open(.voice)
        return .result()
    }
}

struct MatoLoopShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: AskMatoLoopIntent(), phrases: ["Frage \(.applicationName)", "\(.applicationName) fragen"],
                    shortTitle: "MatoLoop fragen", systemImageName: "bubble.left")
        AppShortcut(intent: OpenMatoLoopSessionIntent(), phrases: ["Session in \(.applicationName) öffnen"],
                    shortTitle: "Session öffnen", systemImageName: "tray")
        AppShortcut(intent: StartMatoLoopVoiceIntent(), phrases: ["Sprachmodus in \(.applicationName) starten"],
                    shortTitle: "Sprachmodus starten", systemImageName: "mic")
    }
}
