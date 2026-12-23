import ActivityKit
import AppIntents
import Foundation

// Shared with WidgetKit. No session identifiers, routing data, titles or chat content.
struct VoiceAttributes: ActivityAttributes {
    var id = UUID().uuidString

    struct ContentState: Codable, Hashable {
        let phase: String
        let muted: Bool
        let focus: Bool

        var status: String {
            if muted { return "Mikrofon stumm" }
            switch phase {
            case "speaking": return "MatoLoop spricht"
            case "thinking": return "Denke nach …"
            default: return "Ich höre zu"
            }
        }
    }
}

// LiveActivityIntent runs in the app process, not in the extension's sandbox.
struct VoiceControlIntent: LiveActivityIntent {
    static var title: LocalizedStringResource = "Sprachgespräch steuern"
    static var isDiscoverable: Bool { false }

    @Parameter(title: "Aktivität") var activityID: String
    @Parameter(title: "Aktion") var action: String

    init() {}
    init(_ id: String, _ action: String) {
        activityID = id
        self.action = action
    }

    @MainActor func perform() async throws -> some IntentResult {
        #if !VOICE_WIDGET
        VoiceCall.perform(action, id: activityID)
        #endif
        return .result()
    }
}
