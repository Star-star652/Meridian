import AppKit
import SwiftUI

/// Strict local-clock editing: a nonexistent DST time is rejected rather than
/// normalized into another hour/day. During a repeated hour, retain the current
/// UTC offset when possible; otherwise use its first occurrence.
enum LocalClockSelection {
    static func applying(hour: Int, minute: Int, to selectedDate: Date, timeZone: TimeZone) -> Date? {
        guard (0...23).contains(hour), (0...59).contains(minute) else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timeZone
        guard let day = calendar.dateInterval(of: .day, for: selectedDate) else { return nil }
        let start = day.start
        let end = day.end
        var requested = DateComponents()
        requested.hour = hour
        requested.minute = minute
        requested.second = 0
        let candidates: [Date] = [Calendar.RepeatedTimePolicy.first, .last].compactMap { policy in
            guard let result = calendar.nextDate(after: start.addingTimeInterval(-1), matching: requested,
                                                matchingPolicy: .strict, repeatedTimePolicy: policy, direction: .forward),
                  result >= start, result < end, calendar.isDate(result, inSameDayAs: selectedDate),
                  calendar.component(.hour, from: result) == hour,
                  calendar.component(.minute, from: result) == minute else { return nil }
            return result
        }
        let originalOffset = timeZone.secondsFromGMT(for: selectedDate)
        return candidates.first { timeZone.secondsFromGMT(for: $0) == originalOffset } ?? candidates.first
    }

    static func index(atScrollOffset offset: CGFloat, rowHeight: CGFloat, count: Int) -> Int {
        guard count > 0, rowHeight > 0, offset.isFinite else { return 0 }
        return min(max(Int((offset / rowHeight).rounded()), 0), count - 1)
    }

    static func moved(_ value: Int, by delta: Int, count: Int) -> Int {
        min(max(value + delta, 0), max(0, count - 1))
    }
}

struct DateAndTimePicker: View {
    let label: String
    @Binding var selection: Date
    let timeZone: TimeZone
    @State private var showingClock = false
    @State private var hour = 0
    @State private var minute = 0
    @State private var clockError: String?

    private var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timeZone
        return calendar
    }

    var body: some View {
        HStack(spacing: 10) {
            DatePicker(label, selection: $selection, displayedComponents: .date)
                .environment(\.timeZone, timeZone)
                .environment(\.locale, Locale(identifier: "zh_CN"))
            Button {
                resetClock()
                showingClock = true
            } label: {
                HStack(spacing: 5) {
                    Text(clockText).monospacedDigit()
                    Image(systemName: "chevron.up.chevron.down").font(.system(size: 8, weight: .medium)).foregroundStyle(MeridianTheme.secondary)
                }
            }
            .help("选择小时和分钟")
            .accessibilityLabel("\(timeLabel)，\(clockText)")
            .popover(isPresented: $showingClock, arrowEdge: .bottom) {
                clockPopover
            }
        }
        .onChange(of: selection) { _ in
            if showingClock && clockError == nil { resetClock() }
        }
        .onChange(of: timeZone.identifier) { _ in showingClock = false; resetClock() }
    }

    private var clockText: String {
        String(format: "%02d:%02d", calendar.component(.hour, from: selection), calendar.component(.minute, from: selection))
    }

    private var timeLabel: String { label.hasSuffix("时间") ? label : label + "时间" }

    private var clockPopover: some View {
        VStack(spacing: 13) {
            Text(timeLabel).font(.callout.weight(.medium))
            HStack(spacing: 12) {
                wheel(value: Binding(get: { hour }, set: { value in hour = value; applyClock() }), count: 24, label: "小时", suffix: "时")
                Text(":").font(.system(size: 18, weight: .medium, design: .rounded)).foregroundStyle(MeridianTheme.secondary)
                    .padding(.top, 19)
                wheel(value: Binding(get: { minute }, set: { value in minute = value; applyClock() }), count: 60, label: "分钟", suffix: "分")
            }
            if let clockError {
                Text(clockError).font(.caption).foregroundStyle(.red)
                    .multilineTextAlignment(.center).fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Text(timeZone.identifier).font(.caption2).foregroundStyle(MeridianTheme.secondary).lineLimit(1)
                Spacer(minLength: 8)
                Button("完成") { showingClock = false }
                    .keyboardShortcut(.defaultAction)
                    .disabled(clockError != nil)
            }
        }
        .padding(16)
        .frame(width: 240)
    }

    private func wheel(value: Binding<Int>, count: Int, label: String, suffix: String) -> some View {
        VStack(spacing: 6) {
            Text(label).font(.caption).foregroundStyle(MeridianTheme.secondary)
            NativeClockWheel(value: value, count: count, label: label, suffix: suffix)
                .frame(width: 72, height: 140)
                .background(Color.primary.opacity(0.025), in: RoundedRectangle(cornerRadius: 8))
                .overlay(alignment: .center) {
                    RoundedRectangle(cornerRadius: 5).fill(Color.accentColor.opacity(0.10))
                        .frame(height: 28).allowsHitTesting(false)
                }
                .help("滚动或拖动选择\(label)，也可用方向键调整")
        }
    }

    private func resetClock() {
        hour = calendar.component(.hour, from: selection)
        minute = calendar.component(.minute, from: selection)
        clockError = nil
    }

    private func applyClock() {
        guard let date = LocalClockSelection.applying(hour: hour, minute: minute, to: selection, timeZone: timeZone) else {
            clockError = String(format: "当地这一天没有 %02d:%02d，原时间未变。", hour, minute)
            return
        }
        clockError = nil
        selection = date
    }
}

private struct NativeClockWheel: NSViewRepresentable {
    @Binding var value: Int
    let count: Int
    let label: String
    let suffix: String

    func makeCoordinator() -> Coordinator { Coordinator(parent: self) }

    func makeNSView(context: Context) -> ClockWheelScrollView {
        let view = ClockWheelScrollView(count: count, label: label, suffix: suffix)
        view.onChange = { [weak coordinator = context.coordinator] value in
            guard let coordinator, coordinator.parent.value != value else { return }
            coordinator.parent.value = value
        }
        view.select(value, notify: false)
        return view
    }

    func updateNSView(_ nsView: ClockWheelScrollView, context: Context) {
        context.coordinator.parent = self
        if nsView.selectedIndex != value { nsView.select(value, notify: false) }
    }

    static func dismantleNSView(_ nsView: ClockWheelScrollView, coordinator: Coordinator) {
        nsView.onChange = nil
        nsView.stopPendingSnap()
    }

    final class Coordinator {
        var parent: NativeClockWheel
        init(parent: NativeClockWheel) { self.parent = parent }
    }
}

/// A native scroll view with actual rows, click/drag tracking and delayed
/// row snapping. It remains keyboard- and VoiceOver-adjustable without a mouse.
private final class ClockWheelScrollView: NSScrollView {
    let rowHeight: CGFloat = 28
    let rowCount: Int
    private let fieldLabel: String
    private let suffix: String
    private let rows: ClockWheelRows
    private var boundsObserver: NSObjectProtocol?
    private var snapTimer: Timer?
    private var programmaticScroll = false
    private var dragging = false
    private var typedDigits = ""
    private var lastTypedAt = Date.distantPast
    private(set) var selectedIndex = -1
    var onChange: ((Int) -> Void)?
    override var acceptsFirstResponder: Bool { true }

    init(count: Int, label: String, suffix: String) {
        rowCount = count
        fieldLabel = label
        self.suffix = suffix
        rows = ClockWheelRows(count: count, rowHeight: 28)
        super.init(frame: NSRect(x: 0, y: 0, width: 72, height: 140))
        borderType = .noBorder
        drawsBackground = false
        hasVerticalScroller = false
        hasHorizontalScroller = false
        verticalScrollElasticity = .none
        horizontalScrollElasticity = .none
        verticalLineScroll = rowHeight
        focusRingType = .exterior
        documentView = rows
        rows.wheel = self
        contentView.postsBoundsChangedNotifications = true
        boundsObserver = NotificationCenter.default.addObserver(forName: NSView.boundsDidChangeNotification,
            object: contentView, queue: .main) { [weak self] _ in self?.scrolled() }
        setAccessibilityElement(true)
        setAccessibilityRole(.slider)
        setAccessibilityLabel(label)
        setAccessibilityMinValue(0)
        setAccessibilityMaxValue(count - 1)
    }

    required init?(coder: NSCoder) { nil }

    deinit {
        snapTimer?.invalidate()
        if let boundsObserver { NotificationCenter.default.removeObserver(boundsObserver) }
    }

    override func layout() {
        super.layout()
        rows.frame.size = NSSize(width: contentSize.width, height: CGFloat(rowCount) * rowHeight + rowHeight * 4)
        if !dragging, snapTimer == nil, selectedIndex >= 0 { scrollToRow(selectedIndex) }
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        rows.needsDisplay = true
    }

    func select(_ value: Int, notify: Bool) {
        stopPendingSnap()
        let next = LocalClockSelection.moved(value, by: 0, count: rowCount)
        let changed = next != selectedIndex
        selectedIndex = next
        rows.selectedIndex = next
        rows.needsDisplay = true
        setAccessibilityValue(NSNumber(value: next))
        setAccessibilityValueDescription(String(format: "%02d", next) + suffix)
        scrollToRow(next)
        if changed && notify { onChange?(next) }
    }

    func stopPendingSnap() { snapTimer?.invalidate(); snapTimer = nil }

    private func scrollToRow(_ index: Int) {
        programmaticScroll = true
        contentView.scroll(to: NSPoint(x: 0, y: CGFloat(index) * rowHeight))
        reflectScrolledClipView(contentView)
        programmaticScroll = false
    }

    private func scrolled() {
        guard !programmaticScroll else { return }
        let next = LocalClockSelection.index(atScrollOffset: contentView.bounds.origin.y, rowHeight: rowHeight, count: rowCount)
        if next != selectedIndex {
            selectedIndex = next
            rows.selectedIndex = next
            rows.needsDisplay = true
            setAccessibilityValue(NSNumber(value: next))
            setAccessibilityValueDescription(String(format: "%02d", next) + suffix)
            onChange?(next)
            NSAccessibility.post(element: self, notification: .valueChanged)
        }
        if !dragging { scheduleSnap() }
    }

    private func scheduleSnap() {
        stopPendingSnap()
        let timer = Timer(timeInterval: 0.14, repeats: false) { [weak self] _ in
            guard let self else { return }
            self.snapTimer = nil
            self.select(self.selectedIndex, notify: false)
        }
        snapTimer = timer
        RunLoop.main.add(timer, forMode: .common)
    }

    override func scrollWheel(with event: NSEvent) {
        window?.makeFirstResponder(self)
        super.scrollWheel(with: event)
        scheduleSnap()
    }

    override func mouseDown(with event: NSEvent) { trackDrag(from: event) }

    func trackDrag(from event: NSEvent) {
        guard let window else { return }
        window.makeFirstResponder(self)
        stopPendingSnap()
        dragging = true
        let initialY = event.locationInWindow.y
        let initialOffset = contentView.bounds.origin.y
        var moved = false
        while let next = window.nextEvent(matching: [.leftMouseDragged, .leftMouseUp], until: .distantFuture, inMode: .eventTracking, dequeue: true) {
            if next.type == .leftMouseDragged {
                let delta = next.locationInWindow.y - initialY
                if abs(delta) > 2 { moved = true }
                let offset = min(max(0, initialOffset + delta), CGFloat(rowCount - 1) * rowHeight)
                contentView.scroll(to: NSPoint(x: 0, y: offset))
                reflectScrolledClipView(contentView)
                scrolled()
                window.displayIfNeeded()
            } else {
                dragging = false
                if !moved {
                    let point = rows.convert(next.locationInWindow, from: nil)
                    let clicked = Int(floor((point.y - rowHeight * 2) / rowHeight))
                    select(clicked, notify: true)
                } else { select(selectedIndex, notify: false) }
                return
            }
        }
        dragging = false
        select(selectedIndex, notify: false)
    }

    override func keyDown(with event: NSEvent) {
        switch event.keyCode {
        case 126: select(selectedIndex - 1, notify: true)
        case 125: select(selectedIndex + 1, notify: true)
        case 116: select(selectedIndex - 5, notify: true)
        case 121: select(selectedIndex + 5, notify: true)
        case 115: select(0, notify: true)
        case 119: select(rowCount - 1, notify: true)
        default:
            if let text = event.charactersIgnoringModifiers, text.count == 1, let digit = Int(text) {
                let now = Date()
                typedDigits = now.timeIntervalSince(lastTypedAt) < 0.8 ? typedDigits + text : text
                if let combined = Int(typedDigits), combined < rowCount { select(combined, notify: true) }
                else { typedDigits = text; select(digit, notify: true) }
                lastTypedAt = now
            } else { super.keyDown(with: event) }
        }
    }

    override func accessibilityPerformIncrement() -> Bool {
        guard selectedIndex < rowCount - 1 else { return false }
        select(selectedIndex + 1, notify: true)
        return true
    }

    override func accessibilityPerformDecrement() -> Bool {
        guard selectedIndex > 0 else { return false }
        select(selectedIndex - 1, notify: true)
        return true
    }
}

private final class ClockWheelRows: NSView {
    let count: Int
    let rowHeight: CGFloat
    weak var wheel: ClockWheelScrollView?
    var selectedIndex = 0
    override var isFlipped: Bool { true }

    init(count: Int, rowHeight: CGFloat) {
        self.count = count
        self.rowHeight = rowHeight
        super.init(frame: NSRect(x: 0, y: 0, width: 72, height: CGFloat(count + 4) * rowHeight))
        setAccessibilityElement(false)
    }
    required init?(coder: NSCoder) { nil }

    override func mouseDown(with event: NSEvent) { wheel?.trackDrag(from: event) }

    override func draw(_ dirtyRect: NSRect) {
        let paragraph = NSMutableParagraphStyle()
        paragraph.alignment = .center
        for index in 0..<count {
            let row = NSRect(x: 0, y: CGFloat(index + 2) * rowHeight, width: bounds.width, height: rowHeight)
            guard row.intersects(dirtyRect) else { continue }
            let selected = index == selectedIndex
            let font = NSFont.monospacedDigitSystemFont(ofSize: selected ? 18 : 14, weight: selected ? .medium : .regular)
            let text = NSAttributedString(string: String(format: "%02d", index), attributes: [
                .font: font,
                .foregroundColor: selected ? NSColor(MeridianTheme.ink) : NSColor(MeridianTheme.secondary),
                .paragraphStyle: paragraph
            ])
            let textHeight = text.size().height
            text.draw(in: NSRect(x: 0, y: row.minY + (rowHeight - textHeight) / 2, width: row.width, height: textHeight))
        }
    }
}
