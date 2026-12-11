// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
import Foundation
import ImageCaptureCore
@testable import CameraBridge

final class Camera: ICCameraDevice {
    var files: [CameraFile] = []
    var opens = 0
    var deviceName = "Test camera"
    override var name: String? { deviceName }
    override var mediaFiles: [ICCameraItem]? { files }
    override func requestOpenSession() { opens += 1 }
}

final class CameraFile: ICCameraFile {
    let filename: String
    override var name: String? { filename }
    var usbID: String { "root__" + filename }
    var onThumbnail: ((Data?, Error?) -> Void)?
    var onDownload: ((String?, Error?) -> Void)?
    var downloadURL: URL?

    init(_ filename: String) {
        self.filename = filename
        super.init()
    }

    override func requestThumbnailData(options: [ICCameraItemThumbnailOption: Any]?,
                                       completion: @escaping (Data?, Error?) -> Void) {
        onThumbnail = completion
    }

    override func requestDownload(options: [ICDownloadOption: Any]?,
                                  completion: @escaping (String?, Error?) -> Void) -> Progress? {
        let directory = options![.downloadsDirectoryURL] as! URL
        downloadURL = directory.appendingPathComponent(options![.saveAsFilename] as! String)
        onDownload = completion
        return nil
    }
}

let fm = FileManager.default
let daemon = USBCameraDaemon(baseDirPath: fm.currentDirectoryPath)
let originals = URL(fileURLWithPath: fm.currentDirectoryPath).appendingPathComponent("originals")

func check(_ passed: Bool, _ message: String, line: Int = #line) {
    if !passed {
        FileHandle.standardError.write(Data("line \(line): \(message)\n".utf8))
        exit(1)
    }
}

func drainMainQueue() {
    DispatchQueue.main.async { CFRunLoopStop(CFRunLoopGetMain()) }
    CFRunLoopRun()
}

func select(_ camera: Camera) -> ICCameraDeviceDelegate {
    daemon.deviceBrowser(daemon.browser, didAdd: camera, moreComing: false)
    return camera.delegate as! ICCameraDeviceDelegate
}

func json(_ file: URL) throws -> [String: Any] {
    try JSONSerialization.jsonObject(with: Data(contentsOf: file)) as! [String: Any]
}

func testCatalog() throws {
    let first = Camera(), second = Camera()
    first.deviceName = "A"
    second.deviceName = "B"
    first.files = [CameraFile("a.jpg")]
    second.files = [CameraFile("b.jpg")]
    let old = select(first)
    old.device(first, didOpenSessionWithError: nil)
    let current = select(second)
    current.device(second, didOpenSessionWithError: nil)
    func deliverLateReady() {
        old.deviceDidBecomeReady(withCompleteContentCatalog: first)
        current.deviceDidBecomeReady(withCompleteContentCatalog: first)
    }
    deliverLateReady()
    let before = try json(daemon.stateFile)
    check(before["device_name"] as? String == "B" && before["status"] as? String == "cataloging" &&
          before["catalog_complete"] as? Bool == false, "late A readiness changed B's cataloging state")
    check(((try? Data(contentsOf: daemon.catalogFile)) ?? Data()).isEmpty, "A's unpublished catalog appeared under B")

    current.deviceDidBecomeReady(withCompleteContentCatalog: second)
    second.files[0].onThumbnail?(nil, nil)
    drainMainQueue()
    let published = try Data(contentsOf: daemon.catalogFile)
    check(try json(daemon.catalogFile)["usb_id"] as? String == second.files[0].usbID, "B must publish its own catalog")
    deliverLateReady()
    let after = try json(daemon.stateFile)
    check(try Data(contentsOf: daemon.catalogFile) == published, "late A readiness replaced B's catalog")
    check(after["device_name"] as? String == "B" && after["status"] as? String == "ready" &&
          after["catalog_complete"] as? Bool == true && first.files[0].onThumbnail == nil,
          "late A readiness changed B's ready state or requested a thumbnail from A")
}

func testReconnect() throws {
    let camera = Camera()
    let oldFile = CameraFile("same.jpg")
    camera.files = [oldFile]
    let old = select(camera)
    old.deviceDidBecomeReady(withCompleteContentCatalog: camera)
    check(oldFile.onThumbnail != nil, "first session should have a thumbnail in flight")
    daemon.deviceBrowser(daemon.browser, didRemove: camera, moreGoing: false)
    check(try json(daemon.stateFile)["status"] as? String == "disconnected", "disconnect state")

    let newFile = CameraFile("same.jpg")
    camera.files = [newFile]
    let current = select(camera)
    current.device(camera, didOpenSessionWithError: nil)
    old.device(camera, didOpenSessionWithError: NSError(domain: "old", code: 1))
    old.cameraDeviceDidEnableAccessRestriction(camera)
    old.cameraDeviceDidRemoveAccessRestriction(camera)
    old.deviceDidBecomeReady(withCompleteContentCatalog: camera)
    old.device(camera, didCloseSessionWithError: nil)
    old.didRemove(camera)
    let state = try json(daemon.stateFile)
    check(camera.opens == 2, "an obsolete unlock requested another open on the reconnected camera")
    check(state["status"] as? String == "cataloging" && state["catalog_complete"] as? Bool == false,
          "callbacks from the previous connection changed the new session")

    current.deviceDidBecomeReady(withCompleteContentCatalog: camera)
    check(newFile.onThumbnail != nil, "reconnected camera should start its own thumbnail request")
    let png = Data(base64Encoded: "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC")!
    oldFile.onThumbnail!(png, nil)
    drainMainQueue()
    let thumbnail = daemon.thumbsDir.appendingPathComponent(newFile.usbID + ".jpg")
    check(!fm.fileExists(atPath: thumbnail.path), "obsolete thumbnail was published")
    check(try json(daemon.stateFile)["status"] as? String == "syncing_thumbs", "obsolete thumbnail ended the new queue")

    newFile.onThumbnail!(png, nil)
    drainMainQueue()
    let ready = try json(daemon.stateFile)
    check(fm.fileExists(atPath: thumbnail.path) && ready["status"] as? String == "ready" &&
          ready["thumbs_done"] as? Int == 1 && ready["thumbs_failed"] as? Int == 0,
          "new session should finish with exactly its own thumbnail")
}

func completeCatalog(_ files: [CameraFile]) -> Camera {
    let camera = Camera()
    camera.files = files
    select(camera).deviceDidBecomeReady(withCompleteContentCatalog: camera)
    for file in files { file.onThumbnail?(nil, nil) }
    drainMainQueue()
    return camera
}

func enqueue(_ id: String, _ usbIDs: [String]) throws {
    let payload: [String: Any] = ["request_id": id, "usb_ids": usbIDs, "out_dir": originals.path]
    try JSONSerialization.data(withJSONObject: payload).write(to: daemon.requestsDir.appendingPathComponent(id + ".json"))
    daemon.tick()
}

func testDownload() throws {
    let finished = CameraFile("finished.jpg"), pending = CameraFile("same.jpg"), queued = CameraFile("later.jpg")
    let first = completeCatalog([finished, pending, queued])
    try enqueue("first", [finished.usbID, "missing", pending.usbID, queued.usbID])
    check(finished.downloadURL != nil, "first download should start")
    try Data("first".utf8).write(to: finished.downloadURL!)
    finished.onDownload!(finished.downloadURL!.lastPathComponent, nil)
    drainMainQueue()
    check(pending.downloadURL != nil && queued.downloadURL == nil, "exactly the second transfer should be in flight")
    try Data("obsolete".utf8).write(to: pending.downloadURL!)

    let replacement = CameraFile("same.jpg")
    _ = completeCatalog([replacement])
    daemon.deviceBrowser(daemon.browser, didRemove: first, moreGoing: false)
    let response = daemon.responsesDir.appendingPathComponent("first.json")
    check(fm.fileExists(atPath: response.path), "switch must finish the interrupted IPC request immediately")
    let originalResponse = try Data(contentsOf: response)
    let result = try json(response)
    let finishedURL = originals.appendingPathComponent(finished.usbID)
    check(result["downloaded"] as? [String: String] == [finished.usbID: finishedURL.path], "completed download path")
    check(try Data(contentsOf: finishedURL) == Data("first".utf8), "completed original should survive the switch")
    check(result["errors"] as? [String: String] == [
        "missing": "not_found_in_catalog", pending.usbID: "camera_session_changed", queued.usbID: "camera_session_changed",
    ], "response must preserve prior errors and report every interrupted ID")

    try enqueue("second", [replacement.usbID])
    check(replacement.downloadURL != nil, "replacement camera should serve its own original with the same USB ID")
    pending.onDownload!(pending.downloadURL!.lastPathComponent, nil)
    drainMainQueue()
    let destination = originals.appendingPathComponent(replacement.usbID)
    check(try Data(contentsOf: response) == originalResponse, "late callback rewrote the completed IPC response")
    check(queued.downloadURL == nil && !fm.fileExists(atPath: destination.path), "late callback published an old original")
    try Data("replacement".utf8).write(to: replacement.downloadURL!)
    replacement.onDownload!(replacement.downloadURL!.lastPathComponent, nil)
    drainMainQueue()
    let second = try json(daemon.responsesDir.appendingPathComponent("second.json"))
    check(second["downloaded"] as? [String: String] == [replacement.usbID: destination.path], "replacement download path")
    check(try Data(contentsOf: destination) == Data("replacement".utf8), "replacement batch should publish its own bytes")
}

switch CommandLine.arguments[1] {
case "catalog": try testCatalog()
case "reconnect": try testReconnect()
case "download": try testDownload()
default: fatalError("unknown test")
}
