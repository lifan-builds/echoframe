// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
// Read-only macOS ImageCaptureCore iPhone USB catalog, 640px thumbnail, and 2048px original bridge.
// Contains zero delete calls — strictly non-destructive access to a USB-connected iPhone.
//
// Build:
//   swiftc -O swift/USBCameraBridge.swift -o data/bin/USBCameraBridge
// Run:
//   ./data/bin/USBCameraBridge ./data/usb_daemon

import Foundation
import ImageCaptureCore
import ImageIO
import UniformTypeIdentifiers

final class USBCameraDaemon: NSObject, ICDeviceBrowserDelegate {
    let baseDir: URL
    let thumbsDir: URL
    let requestsDir: URL
    let responsesDir: URL
    let stateFile: URL
    let catalogFile: URL

    let browser = ICDeviceBrowser()
    private var session: CameraSession?
    private(set) var sessionGeneration = 0
    let isoFmt: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    init(baseDirPath: String) {
        self.baseDir = URL(fileURLWithPath: baseDirPath, isDirectory: true)
        self.thumbsDir = baseDir.appendingPathComponent("thumbs", isDirectory: true)
        self.requestsDir = baseDir.appendingPathComponent("requests", isDirectory: true)
        self.responsesDir = baseDir.appendingPathComponent("responses", isDirectory: true)
        self.stateFile = baseDir.appendingPathComponent("state.json")
        self.catalogFile = baseDir.appendingPathComponent("catalog.jsonl")
        super.init()

        let fm = FileManager.default
        try? fm.createDirectory(at: thumbsDir, withIntermediateDirectories: true)
        try? fm.createDirectory(at: requestsDir, withIntermediateDirectories: true)
        try? fm.createDirectory(at: responsesDir, withIntermediateDirectories: true)
    }

    func start() {
        writeState()
        browser.delegate = self
        browser.browsedDeviceTypeMask = ICDeviceTypeMask(
            rawValue: ICDeviceTypeMask.camera.rawValue | ICDeviceLocationTypeMask.local.rawValue
        )!
        browser.start()

        Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            self?.tick()
        }
    }

    func writeState() {
        let camera = session?.camera
        let dict: [String: Any] = [
            "updated_at": isoFmt.string(from: Date()),
            "status": session?.status ?? (sessionGeneration == 0 ? "searching_usb" : "disconnected"),
            "device_name": camera?.name ?? "",
            "icloud_photos": camera?.iCloudPhotosEnabled ?? false,
            "access_restricted": camera?.isAccessRestrictedAppleDevice ?? true,
            "catalog_pct": camera?.contentCatalogPercentCompleted ?? 0,
            "media_count": session?.fileMap?.count ?? camera?.mediaFiles?.count ?? 0,
            "catalog_complete": session?.fileMap != nil,
            "thumbs_done": session?.thumbsDone ?? 0,
            "thumbs_failed": session?.thumbsFailed ?? 0,
            "last_error": session?.lastError ?? ""
        ]
        if let data = try? JSONSerialization.data(withJSONObject: dict, options: [.prettyPrinted, .sortedKeys]) {
            let tmp = baseDir.appendingPathComponent("state.json.tmp")
            try? data.write(to: tmp, options: .atomic)
            try? FileManager.default.removeItem(at: stateFile)
            try? FileManager.default.moveItem(at: tmp, to: stateFile)
        }
    }

    func tick() {
        session?.tick()
        writeState()
    }

    func deviceBrowser(_ browser: ICDeviceBrowser, didAdd device: ICDevice, moreComing: Bool) {
        guard let camera = device as? ICCameraDevice, camera !== session?.camera else { return }
        let previous = session
        sessionGeneration += 1
        let next = CameraSession(camera: camera, generation: sessionGeneration, daemon: self)
        session = next
        previous?.end()
        guard next.generation == sessionGeneration else { return }
        camera.delegate = next
        writeState()
        camera.requestOpenSession()
    }

    func deviceBrowser(_ browser: ICDeviceBrowser, didRemove device: ICDevice, moreGoing: Bool) {
        guard let session, device === session.camera else { return }
        disconnect(session)
    }

    func disconnect(_ ended: CameraSession) {
        sessionGeneration += 1
        session = nil
        ended.end()
        writeState()
    }
}

final class CameraSession: NSObject, ICCameraDeviceDelegate {
    let camera: ICCameraDevice
    let generation: Int
    unowned let daemon: USBCameraDaemon
    var status: String
    var lastError = ""
    var fileMap: [String: ICCameraFile]?
    var thumbsDone = 0
    var thumbsFailed = 0
    var thumbQueue: [(String, ICCameraFile)] = []
    var thumbNextIdx = 0
    var thumbActive = 0
    var cancelDownload: (() -> Void)?

    init(camera: ICCameraDevice, generation: Int, daemon: USBCameraDaemon) {
        self.camera = camera
        self.generation = generation
        self.daemon = daemon
        status = camera.isAccessRestrictedAppleDevice ? "waiting_for_unlock" : "opening_session"
    }

    func end() {
        camera.delegate = nil
        if camera.hasOpenSession { camera.requestCloseSession() }
        cancelDownload?()
    }

    func accepts(_ device: ICDevice) -> Bool {
        device === camera && generation == daemon.sessionGeneration
    }

    func tick() {
        if !camera.hasOpenSession && !camera.isAccessRestrictedAppleDevice && status == "waiting_for_unlock" {
            status = "opening_session"
            camera.requestOpenSession()
        } else if let fileMap, cancelDownload == nil {
            pollDownloadRequests(files: fileMap)
        }
    }

    func sanitize(_ s: String) -> String {
        let allowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "._-"))
        return String(s.unicodeScalars.map { allowed.contains($0) ? Character($0) : "_" })
    }

    func makeUSBID(for file: ICCameraFile, index: Int) -> String {
        let folder = sanitize(file.parentFolder?.name ?? "root")
        let name = sanitize(file.name ?? "item_\(index)")
        return "\(folder)__\(name)"
    }

    func device(_ device: ICDevice, didOpenSessionWithError error: (any Error)?) {
        guard accepts(device) else { return }
        if let err = error as NSError? {
            lastError = err.localizedDescription
            status = (err.code == -9943 || camera.isAccessRestrictedAppleDevice) ? "waiting_for_unlock" : "session_error"
            daemon.writeState()
            return
        }
        lastError = ""
        status = "cataloging"
        daemon.writeState()
    }

    func cameraDeviceDidRemoveAccessRestriction(_ device: ICDevice) {
        guard accepts(device) else { return }
        lastError = ""
        status = "opening_session"
        daemon.writeState()
        camera.requestOpenSession()
    }

    func cameraDeviceDidEnableAccessRestriction(_ device: ICDevice) {
        guard accepts(device), fileMap == nil else { return }
        status = "waiting_for_unlock"
        daemon.writeState()
    }

    func deviceDidBecomeReady(withCompleteContentCatalog device: ICCameraDevice) {
        guard accepts(device) else { return }
        let rawFiles = (device.mediaFiles ?? []).compactMap { $0 as? ICCameraFile }
        var seen: [String: Int] = [:]
        var files: [String: ICCameraFile] = [:]
        var orderedFiles: [(String, ICCameraFile)] = []

        var lines: [String] = []
        lines.reserveCapacity(rawFiles.count)

        for (idx, f) in rawFiles.enumerated() {
            var uid = makeUSBID(for: f, index: idx)
            if let c = seen[uid] {
                seen[uid] = c + 1
                uid = "\(uid)__\(c + 1)"
            } else {
                seen[uid] = 1
            }
            files[uid] = f
            orderedFiles.append((uid, f))

            let name = f.name ?? ""
            let ext = (name as NSString).pathExtension.lowercased()
            let row: [String: Any] = [
                "usb_id": uid,
                "name": name,
                "folder": f.parentFolder?.name ?? "",
                "ext": ext,
                "uti": f.uti ?? "",
                "file_size": Int64(f.fileSize),
                "width": f.width,
                "height": f.height,
                "duration": f.duration,
                "orientation": Int(f.orientation.rawValue),
                "creation_date": f.creationDate != nil ? daemon.isoFmt.string(from: f.creationDate!) : "",
                "modification_date": f.modificationDate != nil ? daemon.isoFmt.string(from: f.modificationDate!) : "",
                "burst_uuid": f.burstUUID ?? "",
                "burst_picked": f.burstPicked,
                "burst_favorite": f.burstFavorite,
                "related_uuid": f.relatedUUID ?? "",
                "group_uuid": f.groupUUID ?? "",
                "created_filename": f.createdFilename ?? "",
                "original_filename": f.originalFilename ?? "",
                "high_framerate": f.highFramerate,
                "time_lapse": f.timeLapse
            ]
            if let d = try? JSONSerialization.data(withJSONObject: row),
               let s = String(data: d, encoding: .utf8) {
                lines.append(s)
            }
        }

        let joined = lines.isEmpty ? "" : lines.joined(separator: "\n") + "\n"
        try? joined.write(to: daemon.catalogFile, atomically: true, encoding: .utf8)
        fileMap = files
        status = "syncing_thumbs"
        daemon.writeState()
        startThumbnailSync(orderedFiles)
    }

    func normalizeToJPEG(_ rawData: Data) -> Data? {
        guard let src = CGImageSourceCreateWithData(rawData as CFData, nil) else { return nil }
        let opts: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: 640
        ]
        guard let cgImg = CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary) else { return rawData }
        let out = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(out, UTType.jpeg.identifier as CFString, 1, nil) else { return rawData }
        let destOpts: [CFString: Any] = [kCGImageDestinationLossyCompressionQuality: 0.84]
        CGImageDestinationAddImage(dest, cgImg, destOpts as CFDictionary)
        return CGImageDestinationFinalize(dest) ? (out as Data) : rawData
    }

    func startThumbnailSync(_ orderedFiles: [(String, ICCameraFile)]) {
        guard thumbActive == 0 else { return }
        let fm = FileManager.default
        let supportedExts: Set<String> = ["heic", "heif", "jpg", "jpeg", "png", "webp", "tif", "tiff", "dng", "mov", "mp4", "m4v"]

        var queue: [(String, ICCameraFile)] = []
        var preExisting = 0
        for (uid, f) in orderedFiles {
            let ext = ((f.name ?? "") as NSString).pathExtension.lowercased()
            if !supportedExts.contains(ext) { continue }
            let outURL = daemon.thumbsDir.appendingPathComponent("\(uid).jpg")
            if fm.fileExists(atPath: outURL.path) {
                preExisting += 1
            } else {
                queue.append((uid, f))
            }
        }
        thumbQueue = queue
        thumbNextIdx = 0
        thumbsDone = preExisting
        thumbsFailed = 0
        daemon.writeState()
        pumpThumbnails()
    }

    func pumpThumbnails() {
        let maxConcurrency = 6
        while thumbActive < maxConcurrency && thumbNextIdx < thumbQueue.count {
            let (uid, file) = thumbQueue[thumbNextIdx]
            thumbNextIdx += 1
            thumbActive += 1
            let outURL = daemon.thumbsDir.appendingPathComponent("\(uid).jpg")
            let opts: [ICCameraItemThumbnailOption: Any] = [.imageSourceThumbnailMaxPixelSize: 640]
            file.requestThumbnailData(options: opts) { [weak self] data, _ in
                DispatchQueue.main.async {
                    guard let self, self.generation == self.daemon.sessionGeneration else { return }
                    self.thumbActive -= 1
                    if let raw = data, let jpg = self.normalizeToJPEG(raw) {
                        try? jpg.write(to: outURL, options: .atomic)
                        self.thumbsDone += 1
                    } else {
                        self.thumbsFailed += 1
                    }
                    if (self.thumbsDone + self.thumbsFailed) % 50 == 0 {
                        self.daemon.writeState()
                    }
                    self.pumpThumbnails()
                }
            }
        }
        if thumbNextIdx == thumbQueue.count && thumbActive == 0 {
            status = "ready"
            daemon.writeState()
        }
    }

    func pollDownloadRequests(files: [String: ICCameraFile]) {
        let fm = FileManager.default
        guard let entries = try? fm.contentsOfDirectory(at: daemon.requestsDir, includingPropertiesForKeys: nil) else { return }
        let jsonFiles = entries.filter { $0.pathExtension == "json" }.sorted { $0.lastPathComponent < $1.lastPathComponent }
        guard let reqFile = jsonFiles.first else { return }

        guard let raw = try? Data(contentsOf: reqFile),
              let obj = try? JSONSerialization.jsonObject(with: raw) as? [String: Any],
              let reqID = obj["request_id"] as? String,
              let usbIDs = obj["usb_ids"] as? [String],
              let outDirStr = obj["out_dir"] as? String else {
            try? fm.removeItem(at: reqFile)
            return
        }
        try? fm.removeItem(at: reqFile)

        let outDir = URL(fileURLWithPath: outDirStr, isDirectory: true)
        // ImageCaptureCore writes before calling back. Only an accepted completion may publish a file.
        let stagingDir = outDir.appendingPathComponent(".echoframe-\(UUID().uuidString)", isDirectory: true)

        var downloaded: [String: String] = [:]
        var errors: [String: String] = [:]
        var idx = 0
        var progress: Progress?

        func finish() {
            cancelDownload = nil
            let resp: [String: Any] = [
                "request_id": reqID,
                "downloaded": downloaded,
                "errors": errors,
                "completed_at": daemon.isoFmt.string(from: Date())
            ]
            if let data = try? JSONSerialization.data(withJSONObject: resp, options: [.prettyPrinted]) {
                try? data.write(to: daemon.responsesDir.appendingPathComponent("\(reqID).json"), options: .atomic)
            }
            try? fm.removeItem(at: stagingDir)
        }

        cancelDownload = {
            for uid in usbIDs where downloaded[uid] == nil && errors[uid] == nil {
                errors[uid] = "camera_session_changed"
            }
            finish()
            progress?.cancel()
        }

        func downloadNext() {
            while idx < usbIDs.count {
                let uid = usbIDs[idx]
                idx += 1
                guard let file = files[uid] else {
                    errors[uid] = "not_found_in_catalog"
                    continue
                }
                let ext = ((file.name ?? "") as NSString).pathExtension
                let saveName = ext.isEmpty ? uid : (uid.lowercased().hasSuffix(".\(ext.lowercased())") ? uid : "\(uid).\(ext)")
                let targetPath = outDir.appendingPathComponent(saveName)
                if fm.fileExists(atPath: targetPath.path) {
                    downloaded[uid] = targetPath.path
                    continue
                }
                do {
                    try fm.createDirectory(at: stagingDir, withIntermediateDirectories: true)
                } catch {
                    errors[uid] = error.localizedDescription
                    continue
                }
                let opts: [ICDownloadOption: Any] = [
                    .downloadsDirectoryURL: stagingDir,
                    .saveAsFilename: saveName,
                    .overwrite: true
                ]
                progress = file.requestDownload(options: opts) { savedFilename, err in
                    DispatchQueue.main.async {
                        guard self.generation == self.daemon.sessionGeneration else {
                            try? fm.removeItem(at: stagingDir)
                            return
                        }
                        progress = nil
                        if let err {
                            errors[uid] = err.localizedDescription
                        } else {
                            let name = savedFilename ?? saveName
                            let destination = outDir.appendingPathComponent(name)
                            do {
                                try fm.moveItem(at: stagingDir.appendingPathComponent(name), to: destination)
                                downloaded[uid] = destination.path
                            } catch {
                                errors[uid] = error.localizedDescription
                            }
                        }
                        downloadNext()
                    }
                }
                return
            }
            finish()
        }
        downloadNext()
    }

    func device(_ device: ICDevice, didCloseSessionWithError error: (any Error)?) {
        guard accepts(device) else { return }
        daemon.disconnect(self)
    }

    func didRemove(_ device: ICDevice) {
        guard accepts(device) else { return }
        daemon.disconnect(self)
    }

    func cameraDevice(_ camera: ICCameraDevice, didAdd items: [ICCameraItem]) {}
    func cameraDevice(_ camera: ICCameraDevice, didRemove items: [ICCameraItem]) {}
    func cameraDevice(_ camera: ICCameraDevice, didRenameItems items: [ICCameraItem]) {}
    func cameraDevice(_ camera: ICCameraDevice, didCompleteDeleteFilesWithError error: (any Error)?) {}
    func cameraDeviceDidChangeCapability(_ camera: ICCameraDevice) {}
    func cameraDevice(_ camera: ICCameraDevice, didReceiveThumbnail thumbnail: CGImage?, for item: ICCameraItem, error: (any Error)?) {}
    func cameraDevice(_ camera: ICCameraDevice, didReceiveMetadata metadata: [AnyHashable : Any]?, for item: ICCameraItem, error: (any Error)?) {}
    func cameraDevice(_ camera: ICCameraDevice, didReceivePTPEvent eventData: Data) {}
}

let basePath = CommandLine.arguments.count > 1
    ? CommandLine.arguments[1]
    : (FileManager.default.currentDirectoryPath + "/data/usb_daemon")

let daemon = USBCameraDaemon(baseDirPath: basePath)
daemon.start()
RunLoop.main.run()
