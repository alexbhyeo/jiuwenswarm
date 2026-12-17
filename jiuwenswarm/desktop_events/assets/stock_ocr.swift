// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
//
// Reads text from one app's window for desktop_events' stock watch, all on this Mac.
//
//   desktop-events-ocr window <pid>   capture that process's largest on-screen window, OCR it
//   desktop-events-ocr image <path>   OCR an image file (tests)
//
// Prints one JSON object: {"permission": bool, "window": id|null, "lines": [{"text","x","y"}]}
// (x/y: the line's top-left in the image, 0..1, top-down). The capture goes to a private
// temporary file that is deleted before printing. Without screen-recording permission the
// capture shows no window content, so "lines" comes back empty and "permission" false.

import AppKit
import CoreGraphics
import Foundation
import Vision

struct Line: Codable { let text: String; let x: Double; let y: Double }
struct Result: Codable { let permission: Bool; let window: Int?; let lines: [Line]; let error: String? }

func emit(_ result: Result) -> Never {
    let data = try! JSONEncoder().encode(result)
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
    exit(0)
}

func recognize(_ image: CGImage) -> [Line] {
    let request = VNRecognizeTextRequest()
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    do { try VNImageRequestHandler(cgImage: image).perform([request]) } catch { return [] }
    return (request.results ?? []).compactMap { observation in
        guard let text = observation.topCandidates(1).first?.string else { return nil }
        let box = observation.boundingBox  // bottom-up, normalised
        return Line(text: text, x: Double(box.minX), y: Double(1 - box.maxY))
    }.sorted { ($0.y, $0.x) < ($1.y, $1.x) }
}

func loadImage(_ path: String) -> CGImage? {
    guard let image = NSImage(contentsOfFile: path) else { return nil }
    return image.cgImage(forProposedRect: nil, context: nil, hints: nil)
}

func largestWindow(pid: Int) -> Int? {
    let options: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
    guard let info = CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]] else { return nil }
    var best: (id: Int, area: Double)? = nil
    for window in info {
        guard (window[kCGWindowOwnerPID as String] as? Int) == pid,
              (window[kCGWindowLayer as String] as? Int) == 0,
              let id = window[kCGWindowNumber as String] as? Int,
              let bounds = window[kCGWindowBounds as String] as? [String: Double] else { continue }
        let area = (bounds["Width"] ?? 0) * (bounds["Height"] ?? 0)
        if area >= 200 * 150, area > (best?.area ?? 0) { best = (id, area) }
    }
    return best?.id
}

let arguments = CommandLine.arguments
guard arguments.count == 3 else {
    emit(Result(permission: false, window: nil, lines: [], error: "usage: window <pid> | image <path>"))
}
let permission = CGPreflightScreenCaptureAccess()

if arguments[1] == "image" {
    guard let image = loadImage(arguments[2]) else {
        emit(Result(permission: permission, window: nil, lines: [], error: "cannot read image"))
    }
    emit(Result(permission: permission, window: nil, lines: recognize(image), error: nil))
}

guard arguments[1] == "window", let pid = Int(arguments[2]) else {
    emit(Result(permission: permission, window: nil, lines: [], error: "usage: window <pid> | image <path>"))
}
if !permission {
    // Asks once: macOS adds the caller to System Settings > Privacy > Screen Recording.
    _ = CGRequestScreenCaptureAccess()
    emit(Result(permission: false, window: nil, lines: [], error: "screen recording not allowed"))
}
guard let window = largestWindow(pid: pid) else {
    emit(Result(permission: permission, window: nil, lines: [], error: "no window on screen"))
}
let directory = FileManager.default.temporaryDirectory.appendingPathComponent("desktop-events-ocr-\(getpid())")
try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                         attributes: [.posixPermissions: 0o700])
let file = directory.appendingPathComponent("window.png")
defer { try? FileManager.default.removeItem(at: directory) }
let capture = Process()
capture.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
capture.arguments = ["-x", "-o", "-l", String(window), file.path]
do { try capture.run(); capture.waitUntilExit() } catch {
    try? FileManager.default.removeItem(at: directory)
    emit(Result(permission: permission, window: window, lines: [], error: "screencapture failed"))
}
let lines = loadImage(file.path).map(recognize) ?? []
try? FileManager.default.removeItem(at: directory)
emit(Result(permission: permission, window: window, lines: lines, error: lines.isEmpty ? "no text" : nil))
