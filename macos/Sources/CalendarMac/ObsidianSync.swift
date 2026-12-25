import AppKit
import Combine
import Foundation
import SwiftUI

@MainActor
final class ObsidianSync: ObservableObject {
    @Published private(set) var isEnabled: Bool
    @Published private(set) var vaultName: String?
    @Published private(set) var statusText = "尚未选择笔记库"
    @Published var noteActionError: String?
    @Published private var noteFiles: [String: URL] = [:]
    var calendarRelativePath: String { "Meridian/" + ObsidianCalendar.filename }

    private struct Source: Equatable {
        let service: String
        let items: [CalendarItem]
    }

    private static let bookmarkKey = "Meridian.obsidian.vaultBookmark"
    private static let enabledKey = "Meridian.obsidian.enabled"
    private let defaults: UserDefaults
    private let openURL: (URL) -> Bool
    private var vault: URL?
    private var latest: Source?
    private var published: Source?
    private var service = ""
    private var connected = false
    private var requestedNotes = Set<String>()
    private var forceRefresh = false
    private var retryAfter = Date.distantPast
    private var generation = 0
    private var worker: Task<Void, Never>?

    init(defaults: UserDefaults = .standard, openURL: @escaping (URL) -> Bool = { NSWorkspace.shared.open($0) }) {
        self.defaults = defaults
        self.openURL = openURL
        isEnabled = defaults.bool(forKey: Self.enabledKey)
        guard let bookmark = defaults.data(forKey: Self.bookmarkKey) else { return }
        do {
            var stale = false
            let url = try URL(resolvingBookmarkData: bookmark, options: [.withoutUI, .withoutMounting],
                              relativeTo: nil, bookmarkDataIsStale: &stale)
            if stale { try saveBookmark(url) }
            vault = url
            vaultName = url.lastPathComponent
            statusText = isEnabled ? "等待连接日程服务" : "已暂停"
        } catch {
            isEnabled = false
            statusText = "找不到上次选择的笔记库，请重新选择"
        }
    }

    func chooseVault() {
        let panel = NSOpenPanel()
        panel.title = "选择 Obsidian 笔记库"
        panel.prompt = "使用此文件夹"
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false
        panel.directoryURL = vault
        guard panel.runModal() == .OK, let url = panel.url else { return }
        do { try selectVault(url) } catch { statusText = error.localizedDescription }
    }

    func selectVault(_ url: URL) throws {
        let url = url.standardizedFileURL
        guard url.isFileURL, try url.resourceValues(forKeys: [.isDirectoryKey]).isDirectory == true else {
            throw CocoaError(.fileReadInvalidFileName)
        }
        try saveBookmark(url)
        vault = url
        vaultName = url.lastPathComponent
        setEnabled(true)
    }

    private func saveBookmark(_ url: URL) throws {
        // This locally built Mac app runs outside App Sandbox. A file bookmark also tracks vault renames.
        let data = try url.bookmarkData(options: [], includingResourceValuesForKeys: nil, relativeTo: nil)
        defaults.set(data, forKey: Self.bookmarkKey)
    }

    func setEnabled(_ enabled: Bool) {
        guard !enabled || vault != nil else { chooseVault(); return }
        resetPublication()
        isEnabled = enabled
        defaults.set(enabled, forKey: Self.enabledKey)
        if enabled { refresh() } else { statusText = "已暂停" }
    }

    func update(items: [CalendarItem]?, service: String) {
        if self.service != service {
            resetPublication()
            latest = nil
            self.service = service
        }
        let wasConnected = connected
        connected = items != nil
        if let items { latest = Source(service: service, items: items) }
        guard isEnabled, vault != nil else { return }
        if connected {
            if !wasConnected { forceRefresh = true; retryAfter = .distantPast }
            schedulePublication()
        } else if wasConnected || latest == nil {
            statusText = "等待连接日程服务"
        }
    }

    func refresh() {
        guard isEnabled, vault != nil else { return }
        forceRefresh = true
        retryAfter = .distantPast
        guard connected else { statusText = "等待连接日程服务"; return }
        schedulePublication()
    }

    func hasNote(for item: CalendarItem) -> Bool { noteFiles[item.id] != nil }

    func offersNote(for item: CalendarItem) -> Bool {
        isEnabled && (hasNote(for: item) || (item.targetDate != nil && item.status != "needs_clarification"))
    }

    func createNote(for item: CalendarItem) {
        guard isEnabled, vault != nil else { return }
        guard connected, latest?.items.contains(where: { $0.id == item.id }) == true else {
            noteActionError = "连接日程服务后可创建笔记"
            return
        }
        noteActionError = nil
        requestedNotes.insert(item.id)
        retryAfter = .distantPast
        schedulePublication()
    }

    func openNote(for item: CalendarItem) {
        guard let vault, isEnabled, hasNote(for: item) else { return }
        let currentGeneration = generation
        let notes = ObsidianNotes(vault: vault, service: service)
        noteActionError = nil
        Task {
            do {
                let file = try await Task.detached { try notes.existingNote(for: item) }.value
                guard generation == currentGeneration else { return }
                guard let file else {
                    noteFiles[item.id] = nil
                    noteActionError = "找不到这篇笔记，可重新创建"
                    refresh()
                    return
                }
                noteFiles[item.id] = file
                if !openURL(ObsidianNotes.openURL(for: file)) {
                    noteActionError = "无法打开 Obsidian。笔记已保存在所选文件夹。"
                }
            } catch {
                if generation == currentGeneration { noteActionError = error.localizedDescription }
            }
        }
    }

    private func resetPublication() {
        generation += 1
        published = nil
        noteFiles = [:]
        noteActionError = nil
        requestedNotes.removeAll()
        retryAfter = .distantPast
        forceRefresh = false
    }

    private var needsPublication: Bool {
        isEnabled && connected && vault != nil && latest != nil && Date() >= retryAfter
            && (forceRefresh || published != latest || !requestedNotes.isEmpty)
    }

    private func schedulePublication() {
        guard worker == nil, needsPublication else { return }
        worker = Task { await publishChanges() }
    }

    private func publishChanges() async {
        defer { worker = nil }
        while needsPublication, let source = latest, let vault {
            let currentGeneration = generation
            let requested = requestedNotes
            requestedNotes.removeAll()
            forceRefresh = false
            statusText = "正在同步"
            do {
                let (files, calendarWrite) = try await Task.detached(priority: .utility) {
                    let notes = ObsidianNotes(vault: vault, service: source.service)
                    for item in source.items where requested.contains(item.id) {
                        _ = try notes.ensureNote(for: item)
                    }
                    let files = try notes.refresh(items: source.items)
                    let data = ObsidianCalendar.render(items: source.items) { item in
                        files[item.id].map(ObsidianNotes.openURL(for:))
                    }
                    let write = Result { try ObsidianCalendar.write(data, in: notes.integrationDirectory()) }
                    return (files, write)
                }.value
                guard currentGeneration == generation else { continue }
                noteFiles = files
                try calendarWrite.get()
                published = source
                statusText = connected ? "已同步" : "等待连接日程服务"
            } catch {
                guard currentGeneration == generation else { continue }
                requestedNotes.formUnion(requested)
                forceRefresh = true
                retryAfter = Date().addingTimeInterval(30)
                statusText = error.localizedDescription
                if !requested.isEmpty { noteActionError = error.localizedDescription }
            }
        }
    }

    func waitForPublication() async { await worker?.value }
}

struct ObsidianNoteButton: View {
    @EnvironmentObject private var obsidian: ObsidianSync
    @EnvironmentObject private var store: CalendarStore
    let item: CalendarItem

    var body: some View {
        if obsidian.hasNote(for: item) {
            Button { obsidian.openNote(for: item) } label: { Label("打开笔记", systemImage: "book") }
        } else {
            Button { obsidian.createNote(for: item) } label: { Label("创建笔记", systemImage: "square.and.pencil") }
                .disabled(!store.isConnected)
        }
    }
}
