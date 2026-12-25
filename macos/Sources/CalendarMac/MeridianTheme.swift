import AppKit
import SwiftUI

/// Shared, appearance-aware surfaces keep every window in the same visual system.
enum MeridianTheme {
    static let canvas = adaptive(0xF5F5F2, 0x191A1C)
    static let sidebar = adaptive(0xECEDEA, 0x141517)
    static let surface = adaptive(0xFCFCF9, 0x212326)
    static let inset = adaptive(0xE5E7E3, 0x2D2F32)
    static let ink = adaptive(0x222426, 0xF3F0E8)
    static let secondary = adaptive(0x62666A, 0xB4B7BA)
    static let line = adaptive(0xD3D6D2, 0x3A3D41)
    static let accent = adaptive(0x9E5029, 0xD18C62)
    static let onAccent = adaptive(0xFFF9F0, 0x211A15)
    static let heading = Font.system(size: 28, weight: .semibold)

    private static func adaptive(_ light: UInt32, _ dark: UInt32) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            let value = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? dark : light
            return NSColor(srgbRed: CGFloat((value >> 16) & 255) / 255,
                           green: CGFloat((value >> 8) & 255) / 255,
                           blue: CGFloat(value & 255) / 255, alpha: 1)
        })
    }
}

struct MeridianRule: View {
    var body: some View {
        Rectangle().fill(MeridianTheme.line).frame(height: 1).accessibilityHidden(true)
    }
}

struct MeridianSectionLabel: View {
    let title: String
    var count: Int? = nil
    var body: some View {
        HStack(spacing: 8) {
            Text(title).font(.system(size: 12, weight: .medium))
            if let count {
                Text(String(count)).font(.system(size: 11, weight: .medium, design: .monospaced))
                    .padding(.horizontal, 6).padding(.vertical, 2)
                    .background(MeridianTheme.inset, in: RoundedRectangle(cornerRadius: 4))
            }
        }.foregroundStyle(MeridianTheme.secondary)
    }
}

struct MeridianStatus: View {
    let text: String
    var color: Color = MeridianTheme.secondary
    var body: some View {
        HStack(spacing: 6) {
            Circle().fill(color).frame(width: 5, height: 5).accessibilityHidden(true)
            Text(text).font(.system(size: 11, weight: .medium))
        }
        .foregroundStyle(color)
        .padding(.horizontal, 9).padding(.vertical, 5)
        .background(color.opacity(0.08), in: RoundedRectangle(cornerRadius: 5))
    }
}

struct MeridianNavigationStyle: ButtonStyle {
    var selected = false
    @State private var hovering = false
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .foregroundStyle(MeridianTheme.ink)
            .padding(.horizontal, 12).padding(.vertical, 10)
            .background(selected || hovering || configuration.isPressed ? MeridianTheme.inset : Color.clear,
                        in: RoundedRectangle(cornerRadius: 7))
            .overlay(alignment: .leading) {
                if selected {
                    RoundedRectangle(cornerRadius: 1).fill(MeridianTheme.accent)
                        .frame(width: 2, height: 16).padding(.leading, 1)
                }
            }
            .contentShape(RoundedRectangle(cornerRadius: 7))
            .onHover { hovering = $0 }
    }
}

struct MeridianActionStyle: ButtonStyle {
    var prominent = false
    @Environment(\.isEnabled) private var enabled
    @State private var hovering = false
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12, weight: .medium))
            .foregroundStyle(prominent ? MeridianTheme.onAccent : MeridianTheme.ink)
            .padding(.horizontal, 12).padding(.vertical, 8)
            .background(prominent ? MeridianTheme.accent : hovering ? MeridianTheme.line : MeridianTheme.inset,
                        in: RoundedRectangle(cornerRadius: 6))
            .opacity(enabled ? (configuration.isPressed ? 0.75 : 1) : 0.4)
            .contentShape(RoundedRectangle(cornerRadius: 6))
            .onHover { hovering = $0 }
    }
}

extension View {
    func meridianSurface(radius: CGFloat = 10) -> some View {
        background(MeridianTheme.surface, in: RoundedRectangle(cornerRadius: radius))
            .overlay(RoundedRectangle(cornerRadius: radius).strokeBorder(MeridianTheme.line.opacity(0.65), lineWidth: 1))
    }
}
