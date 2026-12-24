// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
//
// Reads text from one app's window for desktop_events' stock watch, all on this Mac.
//
//   desktop-events-ocr window <pid> [<languages>]   capture that process's front (main-sized) window,
//                                                   OCR it; covered windows count, and when none is on
//                                                   this desktop, its main window on another desktop
//   desktop-events-ocr image <path> [<languages>]   OCR an image file (tests)
//   desktop-events-ocr windows <pid>                 list that process's main-sized windows on this
//                                                   desktop, front to back (the code watch captures
//                                                   each itself): {"permission", "windows": [id]}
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

// Off-screen windows count only from this size up: apps keep small ones they no longer show
// (同花顺 keeps its login window and a 500x500 placeholder after logging in), and reading a
// stale login window would look like being logged out.
let offScreenMinWidth = 600.0
let offScreenMinHeight = 400.0

func appWindows(pid: Int, _ options: CGWindowListOption) -> [(id: Int, width: Double, height: Double)] {
    guard let info = CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]] else { return [] }
    var windows: [(id: Int, width: Double, height: Double)] = []
    for window in info {
        guard (window[kCGWindowOwnerPID as String] as? Int) == pid,
              (window[kCGWindowLayer as String] as? Int) == 0,
              let id = window[kCGWindowNumber as String] as? Int,
              let bounds = window[kCGWindowBounds as String] as? [String: Double] else { continue }
        windows.append((id, bounds["Width"] ?? 0, bounds["Height"] ?? 0))
    }
    return windows
}

func mainWindows(pid: Int) -> [Int] {
    // Every window on this desktop at least half the size of the largest, front to back.
    let shown = appWindows(pid: pid, [.optionOnScreenOnly, .excludeDesktopElements])
        .filter { $0.width * $0.height >= 200 * 150 }
    let largest = shown.map { $0.width * $0.height }.max() ?? 0
    return shown.filter { $0.width * $0.height >= largest / 2 }.map { $0.id }
}

func largestWindow(pid: Int) -> Int? {
    // The list runs front to back. Take the frontmost window that is at least half the size of
    // the largest: the one in use when an app has several (two VS Code windows), never a small
    // dialog in front of the main window (the trading app's).
    let shown = appWindows(pid: pid, [.optionOnScreenOnly, .excludeDesktopElements])
        .filter { $0.width * $0.height >= 200 * 150 }
    let largest = shown.map { $0.width * $0.height }.max() ?? 0
    if let front = shown.first(where: { $0.width * $0.height >= largest / 2 }) { return front.id }
    // None on this desktop: the app's main window may be on another desktop (Space), behind
    // another app's full screen, or minimised. screencapture -l still draws it from the
    // window's own buffer (a minimised one as it last looked).
    let away = appWindows(pid: pid, [.optionAll, .excludeDesktopElements])
        .filter { $0.width >= offScreenMinWidth && $0.height >= offScreenMinHeight }
    return away.max { $0.width * $0.height < $1.width * $1.height }?.id
}

// Run in the background band (low CPU priority, throttled disk): the reading happens while the
// user works in other apps (browser, editor), and must never slow them down.
setpriority(PRIO_DARWIN_PROCESS, 0, PRIO_DARWIN_BG)

let arguments = CommandLine.arguments
let usage = "usage: window <pid> [<languages>] | image <path> [<languages>] | capture <pid> <out.png> <x,y,w,h> | windows <pid>"

if arguments.count == 3 && arguments[1] == "windows" {
    struct Windows: Codable { let permission: Bool; let windows: [Int]; let error: String? }
    let allowed = CGPreflightScreenCaptureAccess()
    let found = Int(arguments[2]).map { mainWindows(pid: $0) } ?? []
    let data = try! JSONEncoder().encode(Windows(permission: allowed, windows: found,
                                                 error: allowed ? nil : "screen recording not allowed"))
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
    exit(0)
}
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
