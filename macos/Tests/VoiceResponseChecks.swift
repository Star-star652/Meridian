import Foundation

/// Exercise receipts and memory decisions without a synthesizer or memory transport.
enum VoiceResponseChecks {
    static func run() throws {
        let zone = TimeZone(identifier: "Asia/Shanghai")!
        func receipt(_ result: String, mode: String = "ptt", relation: String? = nil,
                     status: String = "processed", actions: [TranscriptAction]? = nil) -> CalendarTranscript {
            CalendarTranscript(id: "sample", text: "Example", mode: mode, status: status, result: result,
                               error: "", recordedAt: nil, createdAt: nil, actions: actions, relation: relation)
        }
        func say(_ t: CalendarTranscript, english: Bool = true) -> String {
            VoiceResponse.sentence(t, zone: zone, english: english)
        }
        let agenda = #"{"summary":"Your next event is a presentation.","event_title":"AI Presentation"}"#
        let query = receipt(agenda, relation: "agenda_read")
        precondition(say(query) == "Your next event is a presentation.")
        precondition(VoiceResponse.title(query) == "AI Presentation")
        precondition(VoiceResponse.title(receipt(agenda, mode: "passive", relation: "agenda_read")) == nil)
        precondition(VoiceResponse.title(receipt(agenda, relation: "agenda_read", status: "error")) == nil)
        precondition(VoiceResponse.title(receipt(agenda, relation: "target_check")) == nil)
        precondition(VoiceResponse.title(receipt("invalid", relation: "agenda_read")) == nil)
        let question = "Which event should I move?"
        precondition(say(receipt(question, relation: "target_check")) == question)

        func action(_ fields: String) throws -> TranscriptAction {
            try CalendarDates.decoder().decode(TranscriptAction.self, from: Data(fields.utf8))
        }
        let moved = try action(#"{"action":"update","title":"Team meeting","status":"active","start_at":"2030-04-04T12:00:00Z","end_at":"2030-04-04T13:00:00Z","remind_at":"2030-04-04T11:45:00Z"}"#)
        let updated = receipt("", actions: [moved])
        let en = say(updated), zh = say(updated, english: false)
        precondition(en.contains("Team meeting") && en.contains("8:00") && en.contains("9:00") && en.contains("7:45"))
        precondition(zh.contains("20:00") && zh.contains("21:00") && zh.contains("19:45"))
        precondition(!say(receipt("", status: "error", actions: [moved])).contains("Team meeting"))
        let draft = try action(#"{"action":"create","status":"needs_clarification","title":"Suggestion"}"#)
        let pending = say(receipt("", mode: "passive", actions: [draft]))
        precondition(pending.contains("Review") && pending.contains("No reminder"))
        var clips = PassiveReceipts()
        clips.track("proposal", language:"en")
        clips.track("answer", language:"en")
        var next = receipt("", mode:"passive", actions:[])
        next.idempotencyKey = "answer"
        var previous = receipt("", mode:"passive", actions:[draft])
        previous.idempotencyKey = "proposal"
        precondition(clips.take([next]) == nil)
        let resolved = clips.take([next,previous])
        precondition(resolved?.0.idempotencyKey == "proposal" && resolved?.1 == "en")
        precondition(clips.take([next,previous]) == nil)
        func cue(_ text: String, language: String = "en", demo: Bool = true) -> MeetingDemo? {
            var queue = PassiveReceipts()
            queue.track("local", language: language, demo: demo)
            queue.track("answer", language: language, demo: demo)
            let t = CalendarTranscript(id:"testID", text:text, mode:"passive", status:"processing",
                                       result:"", error:"", recordedAt:CalendarDates.parse("2030-04-04T17:00:00Z"),
                                       createdAt:nil, idempotencyKey:"local", actions:[])
            return queue.take([next,t], zone:zone)?.2
        }
        let plan = cue("What time? Well, should we have a project meeting tomorrow from like 7 to 8 p.m.? Fine.")
        precondition(plan?.quote == "should we have a project meeting tomorrow from like 7 to 8 p.m.?")
        precondition(plan?.start == CalendarDates.parse("2030-04-06T11:00:00Z"))
        precondition(plan?.end == CalendarDates.parse("2030-04-06T12:00:00Z"))
        precondition(plan?.arguments["status"] == "needs_clarification")
        precondition(plan?.arguments["source_transcript_id"] == "testID")
        precondition(cue("SHOULD WE") != nil && cue("should, we go?") != nil)
        precondition(cue("Should weather change?") == nil && cue("Should we?", demo:false) == nil)
        precondition(cue("Should we?", language:"zh") == nil)
        let repeated = try action(#"{"action":"existing","title":"Project meeting","status":"needs_clarification","start_at":"2030-04-05T11:00:00Z","end_at":"2030-04-05T12:00:00Z"}"#)
        let again = say(receipt("",mode:"passive",actions:[repeated]))
        precondition(again.contains("In Review") && again.contains("7:00") && again.contains("8:00"))

        let card = MemoryCard(kind: "event", label: "  ai    presentation ", detail: "Room B, open the slides.", confirmed: 1)
        func note(_ cards: [MemoryCard]?, enabled: Bool = true, title: String = "AI Presentation") -> String? {
            let status = MemoryStatus(enabled: enabled, learning: false, remaining: 0, processed: 1,
                                      confirmed: 1, candidates: 0, revision: 1, state: "idle")
            let response = MemoryResponse(status: status, missing: nil, cards: cards, evidence: nil)
            return VoiceResponse.note(title: title, response: response)
        }
        precondition(note([card]) == card.detail && note([card], enabled: false) == nil)
        precondition(note(nil) == nil && note([card, card]) == nil)
        var other = card
        other.confirmed = 0
        precondition(note([other]) == nil && note([other, card]) == card.detail)
        other = card
        other.kind = "preference"
        precondition(note([other]) == nil)
        other = card
        other.label = "AI Presentation rehearsal"
        precondition(note([other]) == nil)
        other.label = " \n"
        precondition(note([other], title: "\t") == nil)
        other = card
        other.detail = " \t\n"
        precondition(note([other]) == nil)
        for count in [0, 64, 65] {
            other = card
            other.detail = String(repeating: "a", count: count)
            precondition(note([other]) == (count == 64 ? other.detail : nil))
        }
        print("Voice replies and confirmed event memory checks passed")
    }
}
