// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
//
// Reads text from one app's window for desktop_events' stock watch, all on this Mac.
//
//   desktop-events-ocr window <pid> [<languages>]   capture that process's front (main-sized) on-screen
//                                                   window, OCR it
//   desktop-events-ocr image <path> [<languages>]   OCR an image file (tests)
//   desktop-events-ocr capture <pid> <out.png> <x,y,w,h>   save only that part of the window
//                                                   (fractions from its top-left) as a PNG,
//                                                   for the code watch's vision review
//
// <languages>: comma-separated recognition languages in order of preference, default
// zh-Hans,en-US (the stock watch); the code watch passes en-US, which reads symbols better.
//
// Prints one JSON object: {"permission": bool, "window": id|null, "lines": [{"text","x","y","w","h"}]}
// (x/y: the line's top-left in the image, 0..1, top-down; w/h: its size, same units). The capture goes to a private
// temporary file that is deleted before printing. Without screen-recording permission the
// capture shows no window content, so "lines" comes back empty and "permission" false.

import AppKit
import CoreGraphics
import Foundation
import ImageIO
import Vision

struct Line: Codable { let text: String; let x: Double; let y: Double; let w: Double; let h: Double }
struct Result: Codable { let permission: Bool; let window: Int?; let lines: [Line]; let error: String? }

func emit(_ result: Result) -> Never {
    let data = try! JSONEncoder().encode(result)
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
    exit(0)
}

func recognize(_ image: CGImage, _ languages: [String]) -> [Line] {
    let request = VNRecognizeTextRequest()
    request.recognitionLanguages = languages
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    do { try VNImageRequestHandler(cgImage: image).perform([request]) } catch { return [] }
    return (request.results ?? []).compactMap { observation in
        guard let text = observation.topCandidates(1).first?.string else { return nil }
        let box = observation.boundingBox  // bottom-up, normalised
        return Line(text: text, x: Double(box.minX), y: Double(1 - box.maxY), w: Double(box.width),
                    h: Double(box.height))
    }.sorted { ($0.y, $0.x) < ($1.y, $1.x) }
}

func loadImage(_ path: String) -> CGImage? {
    guard let image = NSImage(contentsOfFile: path) else { return nil }
    return image.cgImage(forProposedRect: nil, context: nil, hints: nil)
}

func largestWindow(pid: Int) -> Int? {
    let options: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
    guard let info = CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]] else { return nil }
    // The list runs front to back. Take the frontmost window that is at least half the size of
    // the largest: the one in use when an app has several (two VS Code windows), never a small
    // dialog in front of the main window (the trading app's).
    var windows: [(id: Int, area: Double)] = []
    for window in info {
        guard (window[kCGWindowOwnerPID as String] as? Int) == pid,
              (window[kCGWindowLayer as String] as? Int) == 0,
              let id = window[kCGWindowNumber as String] as? Int,
              let bounds = window[kCGWindowBounds as String] as? [String: Double] else { continue }
        let area = (bounds["Width"] ?? 0) * (bounds["Height"] ?? 0)
        if area >= 200 * 150 { windows.append((id, area)) }
    }
    let largest = windows.map { $0.area }.max() ?? 0
    return windows.first { $0.area >= largest / 2 }?.id
}

let arguments = CommandLine.arguments
let usage = "usage: window <pid> [<languages>] | image <path> [<languages>] | capture <pid> <out.png> <x,y,w,h>"
let capturing = arguments.count == 5 && arguments[1] == "capture"
guard arguments.count == 3 || arguments.count == 4 || capturing else {
    emit(Result(permission: false, window: nil, lines: [], error: usage))
}
let languages = arguments.count == 4 ? arguments[3].split(separator: ",").map(String.init) : ["zh-Hans", "en-US"]
let permission = CGPreflightScreenCaptureAccess()

if arguments[1] == "image" {
    guard let image = loadImage(arguments[2]) else {
        emit(Result(permission: permission, window: nil, lines: [], error: "cannot read image"))
    }
    emit(Result(permission: permission, window: nil, lines: recognize(image, languages), error: nil))
}

guard arguments[1] == "window" || capturing, let pid = Int(arguments[2]) else {
    emit(Result(permission: permission, window: nil, lines: [], error: usage))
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
if capturing {
    // Only the asked part of the window, written where the caller said, then nothing else.
    let crop = arguments[4].split(separator: ",").compactMap { Double($0) }
    guard crop.count == 4, let image = loadImage(file.path) else {
        emit(Result(permission: permission, window: window, lines: [], error: "cannot crop the capture"))
    }
    let width = Double(image.width), height = Double(image.height)
    let rect = CGRect(x: crop[0] * width, y: crop[1] * height, width: crop[2] * width, height: crop[3] * height).integral
    let out = URL(fileURLWithPath: arguments[3])
    guard let part = image.cropping(to: rect),
          let destination = CGImageDestinationCreateWithURL(out as CFURL, "public.png" as CFString, 1, nil) else {
        emit(Result(permission: permission, window: window, lines: [], error: "cannot crop the capture"))
    }
    CGImageDestinationAddImage(destination, part, nil)
    let written = CGImageDestinationFinalize(destination)
    try? FileManager.default.removeItem(at: directory)
    emit(Result(permission: permission, window: window, lines: [], error: written ? nil : "cannot write the crop"))
}
let lines = loadImage(file.path).map { recognize($0, languages) } ?? []
try? FileManager.default.removeItem(at: directory)
emit(Result(permission: permission, window: window, lines: lines, error: lines.isEmpty ? "no text" : nil))
