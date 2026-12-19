import AppIntents
import Combine
import Foundation
import UIKit

/// Observe in the native app root; a cold launch need not have a view ready when the intent runs.
@MainActor
final class AssistantIntentRouter: NSObject, ObservableObject {
    enum Destination: Equatable { case session(UUID), newChat, conversation(NativeAssistant.Request) }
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

@MainActor private struct ShortcutChat {
    private static var running = false
    let assistant: NativeAssistant
    let sessionId: UUID

    init(_ input: String? = nil, session: AssistantSessionEntity? = nil) async throws {
        do {
            try Task.checkCancellation()
            if let input {
                let text = input.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !text.isEmpty else { throw NativeAssistant.Failure.empty }
                guard text.utf8.count <= 200_000 else { throw NativeAssistant.Failure.tooLong }
            }
            let client = try await NativeAssistant.connect()
            try Task.checkCancellation()
            assistant = client
            if let session {
                sessionId = try await session.resolve(in: client)
            } else {
                sessionId = try await client.prepare().sessionId
            }
        } catch is CancellationError { throw CancellationError() }
        catch { throw ShortcutFailure(message: NativeAssistant.message(for: error)) }
    }

    func send(_ input: String, delivery: NativeAssistant.Delivery) async throws -> NativeAssistant.Outcome {
        guard !Self.running else { throw ShortcutFailure(message: "MatoLoop bearbeitet bereits eine Kurzbefehl-Anfrage.") }
        Self.running = true
        defer { Self.running = false }
        let outcome: NativeAssistant.Outcome
        do {
            let request = try await assistant.prepare(sessionId: sessionId)
            outcome = try await assistant.send(request, text: input, delivery: delivery)
            try Task.checkCancellation()
        } catch is CancellationError { throw CancellationError() }
        catch {
            throw ShortcutFailure(message: NativeAssistant.message(for: error))
        }
        switch outcome {
        case .notConfirmed: throw ShortcutFailure(message: "Das Senden konnte nicht bestätigt werden. Prüfe zuerst den Chat in MatoLoop, bevor du die Nachricht erneut sendest.")
        case .failed, .cancelled: throw ShortcutFailure(message: outcome.text)
        default: return outcome
        }
    }

    static func spoken(_ answer: String) -> String {
        answer.count <= 500 ? answer : "\(answer.prefix(300)) … Die vollständige Antwort findest du im Chat."
    }

    func submit(_ input: String) async throws -> String {
        let command = input.lowercased().split { !$0.isLetter && !$0.isNumber }.joined(separator: " ")
        if ["", "stopp", "stop", "beenden", "abbrechen", "gespräch beenden", "tschüss", "nein", "nein danke",
            "danke das war s", "danke das wars", "das war s", "das wars"].contains(command) {
            return "Alles klar."
        }
        return try await send(input, delivery: .task).text
    }
}

// Keep the installed intent identifier separate from the text-returning Shortcuts action.
struct MatoLoopDialogIntent: AppIntent {
    static let title: LocalizedStringResource = "Frage an MatoLoop senden"
    static let description = IntentDescription("Sendet eine Frage an den persönlichen Chat und bestätigt die Annahme.")
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresLocalDeviceAuthentication

    @Parameter(title: "Frage", requestValueDialog: "Was möchtest du MatoLoop fragen?")
    var question: String

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let reply = try await ShortcutChat(question).submit(question)
        return .result(dialog: "\(reply)")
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
        let result = try await ShortcutChat(question, session: session).send(question, delivery: .question)
        guard case let .answer(text) = result else {
            return .result(value: String?.none, dialog: "\(result.text)")
        }
        return .result(value: Optional(text), dialog: "\(ShortcutChat.spoken(text))")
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
        let result = try await ShortcutChat(task, session: session).send(task, delivery: .task)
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

struct StartMatoLoopConversationIntent: AppIntent {
    static let title: LocalizedStringResource = "Sprachgespräch starten"
    static let description = IntentDescription("Startet im persönlichen Chat ein Echtzeitgespräch. Dein Mikrofon-Audio geht direkt an den eingerichteten Provider.")
    @available(iOS 26.0, *)
    static let supportedModes: IntentModes = [.background, .foreground(.dynamic)]
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresLocalDeviceAuthentication

    @Parameter(title: "Alternative Frage für den Chat")
    var fallbackQuestion: String?

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let router = AssistantIntentRouter.shared
        let id = router.beginConversation()
        var handedOff = false
        defer { if !handedOff && router.conversationID == id { router.cancelConversation() } }
        let chat = try await ShortcutChat()
        let available: Bool
        do {
            available = try await chat.assistant.canStartConversation(in: chat.sessionId)
        } catch is CancellationError { throw CancellationError() }
        catch { throw ShortcutFailure(message: NativeAssistant.message(for: error)) }
        try Task.checkCancellation()
        guard router.conversationID == id else { throw CancellationError() }
        guard available else {
            router.cancelConversation()
            let offer: IntentDialog = "Kein Echtzeitmodell verfügbar. Möchtest du stattdessen eine Frage an den Chat schicken?"
            guard try await $fallbackQuestion.requestConfirmation(for: "Frage senden", dialog: offer) else {
                return .result(dialog: "Alles klar.")
            }
            try Task.checkCancellation()
            let question = try await $fallbackQuestion.requestValue("Was möchtest du MatoLoop fragen?")
            let reply = try await chat.submit(question)
            return .result(dialog: "\(reply)")
        }

        let launch: IntentDialog = "MatoLoop für den Live-Sprachchat öffnen?"
        if #available(iOS 26.0, *) {
            if systemContext.currentMode == .background {
                guard systemContext.currentMode.canContinueInForeground else {
                    return .result(dialog: "Öffne MatoLoop auf dem iPhone, um den Live-Sprachchat zu starten.")
                }
                try await continueInForeground(launch, alwaysConfirm: false)
            }
        } else {
            try await requestToContinueInForeground(launch)
        }
        let request = try await chat.assistant.prepare(sessionId: chat.sessionId, runId: id)
        try Task.checkCancellation()
        guard router.conversationID == id else { throw CancellationError() }
        router.open(.conversation(request))
        handedOff = true
        return .result(dialog: "Live-Sprachchat wird geöffnet.")
    }
}

@available(iOS, deprecated: 26.0)
extension StartMatoLoopConversationIntent: ForegroundContinuableIntent {}

struct MatoLoopShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: MatoLoopDialogIntent(), phrases: [
            "Frage \(.applicationName)", "\(.applicationName) fragen",
            "Frag \(.applicationName)", "Frag mal \(.applicationName)",
            "Eine Frage an \(.applicationName)", "Ich habe eine Frage an \(.applicationName)",
            "Stelle \(.applicationName) eine Frage", "Kannst du \(.applicationName) mal was fragen"
        ], shortTitle: "Frage an MatoLoop senden", systemImageName: "bubble.left")
        AppShortcut(intent: StartMatoLoopConversationIntent(), phrases: [
            "Sprich mit \(.applicationName)", "Sprachgespräch in \(.applicationName) starten",
            "Starte ein Sprachgespräch mit \(.applicationName)", "Ich möchte mit \(.applicationName) sprechen",
            "Starte einen Live-Sprachchat mit \(.applicationName)", "Starte den Sprachassistenten von \(.applicationName)"
        ], shortTitle: "Sprachgespräch starten", systemImageName: "waveform")
        AppShortcut(intent: SubmitMatoLoopTaskIntent(), phrases: [
            "Gib \(.applicationName) eine Aufgabe", "Aufgabe an \(.applicationName) übergeben",
            "Ich habe eine Aufgabe für \(.applicationName)", "Gib \(.applicationName) einen Auftrag"
        ], shortTitle: "Aufgabe übergeben", systemImageName: "checklist")
        AppShortcut(intent: NewMatoLoopChatIntent(), phrases: [
            "Starte einen neuen Chat in \(.applicationName)", "Neuer Chat in \(.applicationName)",
            "Erstelle einen neuen Chat in \(.applicationName)"
        ], shortTitle: "Neuen Chat starten", systemImageName: "square.and.pencil")
        AppShortcut(intent: OpenMatoLoopSessionIntent(), phrases: [
            "Session in \(.applicationName) öffnen", "Öffne einen Chat in \(.applicationName)",
            "Öffne eine Session in \(.applicationName)"
        ], shortTitle: "Session öffnen", systemImageName: "tray")
    }
}
