#!/usr/bin/env python3
# Desktop-Keeper – keeps Finder desktop icon positions stable for each display setup.
# Author: MacSteini
# Download: https://github.com/MacSteini/Desktop-Keeper
# Licence: MIT – see LICENCE
# Copyright (c) 2026 MacSteini

from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import json
import math
import os
import plistlib
import queue
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple
from xml.parsers.expat import ExpatError

MIN_PYTHON = (3, 9)
APP_NAME = "Desktop Keeper"
APP_VERSION = "1.0.0"  # Update before creating each release.
LAUNCH_AGENT_LABEL = "Desktop-Keeper"
APP_DIR = Path.home() / "Library" / "Application Support" / "Desktop-Keeper"
STORE_PATH = APP_DIR / "layouts.json"
SETTINGS_PATH = APP_DIR / "settings.json"
INSTALLED_SCRIPT_PATH = APP_DIR / "Desktop-Keeper.py"
LAUNCH_AGENT_PATH = (
    Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"
)
SYSTEM_PROFILER = "/usr/sbin/system_profiler"
DEFAULTS = "/usr/bin/defaults"
OSASCRIPT = "/usr/bin/osascript"
LAUNCHCTL = "/bin/launchctl"
PS = "/bin/ps"
DEFAULT_INTERVAL = 5.0
DEFAULT_RESTORE_DELAY = 2.0
DEFAULT_SAVE_DELAY = 8.0
STORE_LOCK_TIMEOUT = 10.0
DEFAULT_NOTIFICATION_LEVEL = "off"
NOTIFICATION_LEVEL_OPTIONS = (
    ("off", "Off — do not use notifications"),
    ("errors", "Errors — watcher problems that need attention"),
    ("important", "Important — errors and verified layout restores"),
    ("all", "All — errors, verified restores, saves, and layout checks"),
)
NOTIFICATION_LEVELS = tuple(level for level, _ in NOTIFICATION_LEVEL_OPTIONS)
NOTIFICATION_LEVEL_RANK = {
    level: rank for rank, level in enumerate(NOTIFICATION_LEVELS)
}
NOTIFICATION_EVENTS = {
    "errors": ("errors", "Errors requiring attention"),
    "restored": ("important", "Verified restores"),
    "initial-save": ("all", "Initial layout saves"),
    "autosave": ("all", "Autosaves"),
    "startup": ("all", "Startup layout checks"),
    "display-change": ("all", "Display or Finder grid layout checks"),
}
NOTIFICATION_ERROR_COOLDOWN = 30 * 60
UN_AUTHORIZATION_STATUS_AUTHORIZED = (
    2  # UNAuthorizationStatusAuthorized in the macOS SDK.
)
NOTIFICATION_TIMEOUT = 10
NOTIFICATION_AUTHORIZE_TIMEOUT = 50
NOTIFICATION_MAX_BYTES = 32768
NOTIFICATION_APP_NAME = "Desktop-Keeper"
NOTIFICATION_APP_PATH = Path.home() / "Applications" / f"{NOTIFICATION_APP_NAME}.app"
NOTIFICATION_BUNDLE_ID = "io.github.macsteini.desktopkeeper.notifications"
OPEN = "/usr/bin/open"
PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600
LAUNCHD_UMASK_PRIVATE = 0o077
NOTIFICATION_SWIFT_SOURCE = r"""
import Cocoa
import UserNotifications
import Darwin
import CoreFoundation

// These canonical roots are substituted by Python before compilation.
private let appRootPath = String(data: Data(base64Encoded: "__APP_ROOT_BASE64__")!, encoding: .utf8)!
private let requestRootPath = String(data: Data(base64Encoded: "__REQUEST_ROOT_BASE64__")!, encoding: .utf8)!
private let maximumBytes = 32768
private let identityPrefix = "desktop-keeper-"

private struct Request: Decodable {
    let version: Int
    let id: String
    let action: String
    let title: String
    let body: String
}

private enum RequestError: Error { case invalid }

private func canonicalPOSIXPath(_ path: String) -> String? {
    // Foundation standardizes /private/tmp to /tmp even without a symlink in
    // this path. Compare the actual POSIX spelling used by the Python caller.
    guard let resolved = realpath(path, nil) else { return nil }
    defer { free(resolved) }
    return String(cString: resolved)
}

private func canonicalDirectory() -> Bool {
    guard canonicalPOSIXPath(requestRootPath) == requestRootPath,
          requestRootPath == appRootPath + "/notifications/requests" else { return false }
    var current = requestRootPath
    while current == appRootPath || current.hasPrefix(appRootPath + "/") {
        var info = stat()
        guard lstat(current, &info) == 0, (info.st_mode & S_IFMT) == S_IFDIR,
              info.st_uid == getuid(), (info.st_mode & 0o777) == 0o700 else { return false }
        if current == appRootPath { return true }
        current = (current as NSString).deletingLastPathComponent
    }
    return false
}

private func safeRequestIdentity(_ path: String) throws -> (String, String) {
    guard canonicalDirectory(), (path as NSString).deletingLastPathComponent == requestRootPath,
          canonicalPOSIXPath(path) == path, path.hasSuffix(".json"), !path.hasSuffix(".reply.json") else { throw RequestError.invalid }
    let name = ((path as NSString).lastPathComponent as NSString).deletingPathExtension
    guard UUID(uuidString: name)?.uuidString.lowercased() == name else { throw RequestError.invalid }
    return (name, requestRootPath + "/" + name + ".reply.json")
}

private func readRequest(_ path: String) throws -> (Request, String) {
    let (name, reply) = try safeRequestIdentity(path)
    let descriptor = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
    guard descriptor >= 0 else { throw RequestError.invalid }
    defer { close(descriptor) }
    var info = stat()
    guard fstat(descriptor, &info) == 0, (info.st_mode & S_IFMT) == S_IFREG,
          info.st_uid == getuid(), info.st_nlink == 1, (info.st_mode & 0o777) == 0o600,
          info.st_size > 0, info.st_size <= maximumBytes else { throw RequestError.invalid }
    let handle = FileHandle(fileDescriptor: descriptor, closeOnDealloc: false)
    let data = handle.readData(ofLength: maximumBytes + 1)
    guard data.count <= maximumBytes,
          let object = try JSONSerialization.jsonObject(with: data) as? [String: Any],
          Set(object.keys) == Set(["version", "id", "action", "title", "body"]),
          let version = object["version"] as? NSNumber, CFGetTypeID(version) != CFBooleanGetTypeID(),
          version == 1 else { throw RequestError.invalid }
    let request = try JSONDecoder().decode(Request.self, from: data)
    guard request.version == 1, request.id == name,
          ["authorize", "send", "status", "clear"].contains(request.action),
          request.title.count <= 256, request.title.utf8.count <= 1024,
          request.body.count <= 4096, request.body.utf8.count <= 16384 else { throw RequestError.invalid }
    return (request, reply)
}

final class Delegate: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    let center = UNUserNotificationCenter.current()
    private var request: Request?
    private var replyPath: String?
    private var finished = false

    // Only the main queue writes a reply and terminates the application.
    private func finish(_ values: [String: Any] = [:], error: String? = nil) {
        DispatchQueue.main.async {
            guard !self.finished else { return }
            self.finished = true
            defer { NSApplication.shared.terminate(nil) }
            guard let request = self.request, let replyPath = self.replyPath, canonicalDirectory(),
                  FileManager.default.fileExists(atPath: requestRootPath + "/" + request.id + ".json") else { return }
            var reply = values
            reply["version"] = 1
            reply["id"] = request.id
            reply["ok"] = error == nil
            if let error = error { reply["error"] = String(error.prefix(1024)) }
            let temporary = requestRootPath + "/." + request.id + ".reply.tmp"
            guard var data = try? JSONSerialization.data(withJSONObject: reply, options: [.sortedKeys]) else { return }
            if data.count > maximumBytes {
                data = (try? JSONSerialization.data(withJSONObject: ["version": 1, "id": request.id, "ok": false,
                    "error": "Native notification helper reply exceeded the supported size."])) ?? Data()
            }
            let descriptor = open(temporary, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o600)
            guard descriptor >= 0 else { return }
            var complete = true
            data.withUnsafeBytes { buffer in
                var offset = 0
                while offset < buffer.count {
                    let count = write(descriptor, buffer.baseAddress!.advanced(by: offset), buffer.count - offset)
                    if count <= 0 { complete = false; break }
                    offset += count
                }
            }
            close(descriptor)
            if complete && canonicalDirectory() {
                // rename replaces a possible directory entry, never follows a symlink.
                if rename(temporary, replyPath) == 0 { return }
            }
            unlink(temporary)
        }
    }

    private func allowed(_ settings: UNNotificationSettings) -> Bool {
        settings.authorizationStatus == .authorized
    }

    private func permissionError(_ settings: UNNotificationSettings) -> String {
        if settings.authorizationStatus == .notDetermined {
            return "Notification permission has not been requested. Enable an event or run notifications --os authorize."
        }
        return "Notifications are denied. Allow Desktop Keeper in System Settings → Notifications."
    }

    private func collect(verifyEmpty: Bool = false) {
        center.getNotificationSettings { settings in
            self.center.getPendingNotificationRequests { pending in
                self.center.getDeliveredNotifications { delivered in
                    let ownPending = pending
                    let ownDelivered = delivered
                    // Report complete bodies while the combined JSON fits the bounded reply.
                    var remaining = 24000
                    func records(_ entries: [(String, String)]) -> [[String: String]] {
                        var result: [[String: String]] = []
                        for (id, body) in entries {
                            let entry = ["id": id, "body": body]
                            let size = (try? JSONSerialization.data(withJSONObject: entry).count) ?? maximumBytes
                            guard size <= remaining else { break }
                            remaining -= size
                            result.append(entry)
                        }
                        return result
                    }
                    let pendingRecords = records(ownPending.map { ($0.identifier, $0.content.body) })
                    let deliveredRecords = records(ownDelivered.map { ($0.request.identifier, $0.request.content.body) })
                    let values: [String: Any] = [
                        "authorization": settings.authorizationStatus.rawValue,
                        "alert": settings.alertSetting.rawValue,
                        "sound": settings.soundSetting.rawValue,
                        "alertStyle": settings.alertStyle.rawValue,
                        "pendingCount": ownPending.count,
                        "deliveredCount": ownDelivered.count,
                        "pending": pendingRecords,
                        "delivered": deliveredRecords,
                        "truncated": pendingRecords.count < ownPending.count || deliveredRecords.count < ownDelivered.count
                    ]
                    self.finish(values, error: verifyEmpty && (!ownPending.isEmpty || !ownDelivered.isEmpty)
                                ? "Notification cleanup is not yet empty; inspect status and retry clear." : nil)
                }
            }
        }
    }

    private func perform(_ request: Request) {
        switch request.action {
        case "status": collect()
        case "clear":
            center.getPendingNotificationRequests { pending in
                self.center.removePendingNotificationRequests(withIdentifiers: pending.map { $0.identifier })
                self.center.getDeliveredNotifications { delivered in
                    self.center.removeDeliveredNotifications(withIdentifiers: delivered.map { $0.request.identifier })
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { self.collect(verifyEmpty: true) }
                }
            }
        case "authorize":
            center.getNotificationSettings { settings in
                if self.allowed(settings) { self.finish(["authorization": settings.authorizationStatus.rawValue]); return }
                guard settings.authorizationStatus == .notDetermined else { self.finish(error: self.permissionError(settings)); return }
                self.center.requestAuthorization(options: [.alert, .sound]) { granted, error in
                    if let error = error { self.finish(error: error.localizedDescription); return }
                    guard granted else { self.finish(error: "Notification permission was not granted. Allow Desktop Keeper in System Settings → Notifications."); return }
                    self.center.getNotificationSettings { updated in
                        self.finish(["authorization": updated.authorizationStatus.rawValue], error: self.allowed(updated) ? nil : self.permissionError(updated))
                    }
                }
            }
        case "send":
            center.getNotificationSettings { settings in
                // Watcher delivery must never trigger a permission prompt.
                guard self.allowed(settings) else { self.finish(error: self.permissionError(settings)); return }
                let content = UNMutableNotificationContent()
                content.title = request.title
                content.body = request.body
                if settings.soundSetting == .enabled { content.sound = .default }
                let notification = UNNotificationRequest(identifier: identityPrefix + request.id, content: content, trigger: nil)
                self.center.add(notification) { error in
                    if let error = error { self.finish(error: error.localizedDescription); return }
                    self.finish(["scheduled": notification.identifier])
                }
            }
        default: finish(error: "Unsupported notification action")
        }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let arguments = Array(CommandLine.arguments.dropFirst())
        // A notification click or manual launch is inert, with no watcher action.
        guard arguments.count == 2, arguments[0] == "--request" else { finish(); return }
        do {
            let (request, reply) = try readRequest(arguments[1])
            self.request = request
            self.replyPath = reply
            DispatchQueue.main.asyncAfter(deadline: .now() + (request.action == "authorize" ? 45 : 8)) {
                self.finish(error: "Native notification helper operation timed out")
            }
            perform(request)
        } catch {
            if let (id, reply) = try? safeRequestIdentity(arguments[1]) {
                self.request = Request(version: 1, id: id, action: "status", title: "", body: "")
                self.replyPath = reply
                finish(error: "Invalid native notification request. Expected a private, bounded version-1 JSON request.")
            } else {
                // Unsafe/unidentifiable input has no safe reply destination.
                finish()
            }
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .list, .sound])
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        completionHandler()
        // A click neither opens a layout nor resubmits a notification.
        // An active JSON request must finish only through its own completion.
        if request == nil { finish() }
    }
}

let app = NSApplication.shared
let delegate = Delegate()
app.delegate = delegate
delegate.center.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
"""

FINDER_JSON_ESCAPE_APPLESCRIPT = r"""
    on hex_digit(value)
        return character (value + 1) of "0123456789abcdef"
    end hex_digit

    on json_escape(inputText)
        set escaped to ""
        repeat with i from 1 to length of inputText
            set c to character i of inputText
            set codePoint to id of c
            if class of codePoint is list then set codePoint to item 1 of codePoint
            if c is "\\" then
                set escaped to escaped & "\\\\"
            else if c is "\"" then
                set escaped to escaped & "\\\""
            else if codePoint < 32 then
                set escaped to escaped & "\\u00" & my hex_digit(codePoint div 16) & my hex_digit(codePoint mod 16)
            else
                set escaped to escaped & c
            end if
        end repeat
        return escaped
    end json_escape
"""

Icon = Dict[str, Any]
Display = Dict[str, str]
Store = Dict[str, Any]


class DisplaySnapshot(list):
    """Display details together with the Finder settings sampled for this setup."""

    def __init__(self, displays: List[Display], base_fingerprint: str, view: dict):
        super().__init__(displays)
        self.base_fingerprint = base_fingerprint
        self.view_settings = view


class KeeperError(RuntimeError):
    pass


class UnsafeRollbackError(KeeperError):
    pass


class UnsupportedStoreVersionError(KeeperError):
    pass


class TransientKeeperError(KeeperError):
    pass


class DisplayChangedError(TransientKeeperError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def run_command(
    argv: List[str], timeout: int = 30, *, umask: int = -1
) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            umask=umask,
        )
    except FileNotFoundError as exc:
        raise KeeperError(f"Required command not found: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise KeeperError(f"Command timed out: {argv[0]}") from exc
    except (OSError, ValueError) as exc:
        raise KeeperError(f"Could not start command {argv[0]}: {exc}") from exc


def is_transient_finder_error(text: str) -> bool:
    lowered = text.lower()
    return (
        "-15260" in lowered
        or "-1728" in lowered
        or "-609" in lowered
        or "finder is busy" in lowered
        or "finder ist beschäftigt" in lowered
        or "finder ist beschaeftigt" in lowered
        or "connection is invalid" in lowered
        or "verbindung ist ungültig" in lowered
        or "verbindung ist ungueltig" in lowered
    )


def run_osascript(
    script: str,
    args: Optional[List[str]] = None,
    timeout: int = 60,
    attempts: int = 4,
) -> subprocess.CompletedProcess:
    argv = [OSASCRIPT, "-e", script, "--", *(args or [])]
    for attempt in range(1, attempts + 1):
        proc = run_command(argv, timeout=timeout)
        if proc.returncode == 0:
            return proc
        if attempt == attempts or not is_transient_finder_error(
            f"{proc.stderr}\n{proc.stdout}"
        ):
            return proc
        time.sleep(min(5, attempt * 1.5))
    raise KeeperError("osascript did not run")


def require_safe_directory_path(path: Path, *, create: bool = False) -> None:
    """Check from root down, before using or creating a user-controlled path."""
    for parent in (*reversed(path.parents), path):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            if not create:
                return
            parent.mkdir(mode=0o755, exist_ok=True)
            info = parent.lstat()
        if (
            stat.S_ISLNK(info.st_mode)
            and info.st_uid == 0
            and parent in (Path("/var"), Path("/tmp"))
        ):
            require_safe_directory_path(
                parent.resolve(strict=True) / path.relative_to(parent), create=create
            )
            return
        # A sticky ancestor such as /private/tmp protects the owned child entry.
        sticky_ancestor = parent != path and info.st_mode & stat.S_ISVTX
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid not in (0, os.getuid())
            or (info.st_mode & 0o022 and not sticky_ancestor)
        ):
            raise KeeperError(
                f"Unsafe directory (type, owner or permissions): {parent}"
            )


def private_state_directory(path: Path, *, create: bool = True) -> Path:
    """Only the dedicated app directory and descendants receive private modes."""
    root = Path(os.path.abspath(APP_DIR))
    candidate = Path(os.path.abspath(path))
    try:
        parts = candidate.relative_to(root).parts
    except ValueError as exc:
        raise KeeperError(
            "State must stay inside Desktop Keeper's private directory"
        ) from exc
    require_safe_directory_path(root.parent, create=create)
    current = root
    for component in (None, *parts):
        if component is not None:
            current = current / component
        if current.is_symlink():
            raise KeeperError("Private state directories must not be symbolic links")
        if not current.exists():
            if not create:
                continue
            current.mkdir(mode=PRIVATE_DIR_MODE, parents=current == root, exist_ok=True)
        if current.exists():
            info = current.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                raise KeeperError("Private state directory is not owned by this user")
            if create:
                current.chmod(PRIVATE_DIR_MODE)
            elif stat.S_IMODE(info.st_mode) != PRIVATE_DIR_MODE:
                raise KeeperError(
                    "Notification directory is not private; enable notifications to prepare it"
                )
    return candidate.resolve()


def notification_request_directory() -> Path:
    return private_state_directory(APP_DIR / "notifications" / "requests")


def notification_receipt_path() -> Path:
    return (
        private_state_directory(APP_DIR / "notifications", create=False)
        / "helper-receipt.json"
    )


@contextmanager
def notification_install_lock() -> Iterator[None]:
    directory = private_state_directory(APP_DIR / "notifications")
    fd = os.open(
        directory / "install.lock",
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
        PRIVATE_FILE_MODE,
    )
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
        ):
            raise KeeperError("Unsafe native notification installation lock")
        os.fchmod(fd, PRIVATE_FILE_MODE)
        deadline = time.monotonic() + STORE_LOCK_TIMEOUT
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise KeeperError(
                        "Native notification installation is busy; retry when it finishes"
                    )
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def notification_bundle_info() -> Dict[str, Any]:
    return {
        "CFBundleIdentifier": NOTIFICATION_BUNDLE_ID,
        "CFBundleName": NOTIFICATION_APP_NAME,
        "CFBundleDisplayName": NOTIFICATION_APP_NAME,
        "CFBundleExecutable": "Notify",
        "CFBundlePackageType": "APPL",
        "CFBundleVersion": "1",
        "CFBundleShortVersionString": "1.0",
        "LSUIElement": True,
        "NSHighResolutionCapable": True,
    }


def notification_source_and_digest() -> Tuple[str, str]:
    root = private_state_directory(APP_DIR)
    requests = notification_request_directory()
    source = NOTIFICATION_SWIFT_SOURCE.replace(
        "__APP_ROOT_BASE64__", base64.b64encode(os.fsencode(root)).decode("ascii")
    ).replace(
        "__REQUEST_ROOT_BASE64__",
        base64.b64encode(os.fsencode(requests)).decode("ascii"),
    )
    contract = {
        "source": source,
        "bundle": notification_bundle_info(),
        "protocol": 1,
        "architecture": os.uname().machine,
    }
    digest = hashlib.sha256(
        json.dumps(contract, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return source, digest


def notification_file_hash(path: Path) -> str:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
        ):
            raise KeeperError("Native notification bundle contains an unsafe file")
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
        return digest.hexdigest()


def verify_notification_bundle(
    path: Path, receipt: Optional[Dict[str, Any]] = None
) -> Dict[str, str]:
    """Verify the dedicated owned bundle; never infer ownership from its name/ID."""
    absolute = Path(os.path.abspath(path))
    if absolute.resolve() != absolute:
        raise KeeperError(
            "Native notification app and its ancestors must not be symbolic links"
        )
    require_safe_directory_path(absolute.parent)
    if not absolute.is_dir():
        raise KeeperError(
            "Native notification helper is missing; enable notifications to prepare it"
        )
    for item in (absolute, *absolute.rglob("*")):
        info = item.lstat()
        if (
            info.st_uid != os.getuid()
            or info.st_mode & 0o022
            or stat.S_ISLNK(info.st_mode)
            or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)
            or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
        ):
            raise KeeperError(
                "Native notification app contains linked, shared-writable or unowned files"
            )
    plist_path = absolute / "Contents" / "Info.plist"
    executable = absolute / "Contents" / "MacOS" / "Notify"
    hashes = {
        "executable_sha256": notification_file_hash(executable),
        "plist_sha256": notification_file_hash(plist_path),
    }
    if plist_path.stat().st_size > 16384:
        raise KeeperError("Invalid native notification app metadata")
    try:
        metadata = plistlib.loads(plist_path.read_bytes())
    except (plistlib.InvalidFileException, ValueError, ExpatError) as exc:
        raise KeeperError("Invalid native notification app metadata") from exc
    if metadata != notification_bundle_info():
        raise KeeperError(
            "Native notification app metadata does not match Desktop Keeper"
        )
    if receipt is not None and any(
        receipt[key] != value for key, value in hashes.items()
    ):
        raise KeeperError(
            "Native notification app differs from its ownership receipt; it was left untouched"
        )
    proc = run_command(
        ["/usr/bin/codesign", "--verify", "--strict", str(absolute)], timeout=20
    )
    if proc.returncode != 0:
        raise KeeperError(
            "Native notification app signature verification failed; it was left untouched"
        )
    return hashes


def read_notification_receipt() -> Optional[Dict[str, Any]]:
    path = notification_receipt_path()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != PRIVATE_FILE_MODE
            or info.st_size > 4096
        ):
            raise KeeperError(
                "Invalid native notification ownership receipt; no app was changed"
            )
        try:
            receipt = json.loads(stream.read(4097))
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise KeeperError("Invalid native notification ownership receipt") from exc
    expected = {
        "version",
        "owner",
        "owner_uid",
        "app_path",
        "bundle_id",
        "app_root",
        "request_root",
        "source_digest",
        "executable_sha256",
        "plist_sha256",
    }
    if not isinstance(receipt, dict) or set(receipt) != expected:
        raise KeeperError("Invalid native notification ownership receipt")
    root = private_state_directory(APP_DIR, create=False)
    if (
        type(receipt["version"]) is not int
        or receipt["version"] != 1
        or receipt["owner"] != "desktop-keeper-native-notifications"
        or type(receipt["owner_uid"]) is not int
        or receipt["owner_uid"] != os.getuid()
        or receipt["app_path"] != str(Path(os.path.abspath(NOTIFICATION_APP_PATH)))
        or receipt["bundle_id"] != NOTIFICATION_BUNDLE_ID
        or receipt["app_root"] != str(root)
        or receipt["request_root"] != str(root / "notifications/requests")
        or any(
            not isinstance(receipt[key], str)
            or re.fullmatch(r"[0-9a-f]{64}", receipt[key]) is None
            for key in ("source_digest", "executable_sha256", "plist_sha256")
        )
    ):
        raise KeeperError(
            "Native notification ownership receipt does not match this installation"
        )
    return receipt


def require_owned_notification_helper() -> Dict[str, Any]:
    try:
        receipt = read_notification_receipt()
        if receipt is None:
            if NOTIFICATION_APP_PATH.exists() or NOTIFICATION_APP_PATH.is_symlink():
                raise KeeperError(
                    "An unrelated Desktop-Keeper.app already exists without an ownership receipt; it was left untouched"
                )
            raise KeeperError(
                "Native notification helper is missing; enable an event or run notifications --os authorize to prepare it"
            )
        verify_notification_bundle(NOTIFICATION_APP_PATH, receipt)
        return receipt
    except OSError as exc:
        raise KeeperError(
            f"Could not verify native notification ownership: {exc}"
        ) from exc


def write_notification_receipt(receipt: Dict[str, Any]) -> None:
    path = notification_receipt_path()
    if path.is_symlink():
        raise KeeperError("Refusing a symbolic-link notification ownership receipt")
    write_private_bytes(
        path, (json.dumps(receipt, sort_keys=True) + "\n").encode("utf-8")
    )


def build_notification_bundle(directory: Path, source: str) -> Path:
    selection = run_command(["/usr/bin/xcode-select", "-p"], timeout=10)
    developer = Path(selection.stdout.strip())
    compilers = (
        developer / "usr/bin/swiftc",
        developer / "Toolchains/XcodeDefault.xctoolchain/usr/bin/swiftc",
    )
    compiler = next(
        (path for path in compilers if path.is_file() and os.access(path, os.X_OK)),
        None,
    )
    sdks = (
        developer / "SDKs/MacOSX.sdk",
        developer / "Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk",
    )
    sdk = next((path for path in sdks if path.is_dir()), None)
    if (
        selection.returncode != 0
        or not developer.is_absolute()
        or compiler is None
        or sdk is None
    ):
        raise KeeperError(
            "Native notifications need installed Apple Command Line Tools. Install them separately, then enable notifications again; Desktop Keeper does not download tools"
        )
    cache = private_state_directory(APP_DIR / "notifications/cache/module-cache")
    temporary = directory / "tmp"
    temporary.mkdir(mode=PRIVATE_DIR_MODE)
    source_path = directory / "Notify.swift"
    write_private_bytes(source_path, source.encode("utf-8"))
    bundle = directory / f"{NOTIFICATION_APP_NAME}.app"
    executable = bundle / "Contents/MacOS/Notify"
    for folder in (bundle, bundle / "Contents", executable.parent):
        folder.mkdir(mode=PRIVATE_DIR_MODE)
    plist_path = bundle / "Contents/Info.plist"
    write_private_bytes(plist_path, plistlib.dumps(notification_bundle_info()))
    proc = run_command(
        [
            "/usr/bin/env",
            f"CLANG_MODULE_CACHE_PATH={cache}",
            f"SWIFT_MODULECACHE_PATH={cache}",
            f"TMPDIR={temporary}",
            str(compiler),
            "-sdk",
            str(sdk),
            "-swift-version",
            "5",
            "-module-cache-path",
            str(cache),
            "-framework",
            "Cocoa",
            "-framework",
            "UserNotifications",
            str(source_path),
            "-o",
            str(executable),
        ],
        timeout=120,
        umask=LAUNCHD_UMASK_PRIVATE,
    )
    if proc.returncode != 0:
        raise KeeperError(
            "Could not compile the native notification helper with the installed Apple tools: "
            + (proc.stderr.strip() or "swiftc failed")[:1024]
        )
    proc = run_command(
        ["/usr/bin/codesign", "--force", "--sign", "-", str(bundle)],
        timeout=30,
        umask=LAUNCHD_UMASK_PRIVATE,
    )
    if proc.returncode != 0:
        raise KeeperError("Could not ad-hoc sign the native notification helper")
    verify_notification_bundle(bundle)
    return bundle


def install_notification_bundle(
    bundle: Path, digest: str, previous: Optional[Dict[str, Any]]
) -> None:
    """Use same-parent renames, retaining the verified previous app until health succeeds."""
    app = Path(os.path.abspath(NOTIFICATION_APP_PATH))
    parent = app.parent
    if parent.resolve() != parent or parent.is_symlink():
        raise KeeperError("Applications directory must not be a symbolic link")
    require_safe_directory_path(parent)
    if not parent.exists():
        parent.mkdir(mode=PRIVATE_DIR_MODE)
    if not parent.is_dir() or parent.stat().st_uid != os.getuid():
        raise KeeperError("Applications directory must be owned by this user")
    hashes = verify_notification_bundle(bundle)
    transaction = Path(
        tempfile.mkdtemp(prefix=".desktop-keeper-notifications-", dir=parent)
    )
    staged = transaction / f"{NOTIFICATION_APP_NAME}.app"
    backup = transaction / "previous.app"
    previous_bytes = (
        notification_receipt_path().read_bytes() if previous is not None else None
    )
    moved_previous = False
    installed = False
    retain_transaction = False
    committed = False
    try:
        shutil.copytree(bundle, staged)
        verify_notification_bundle(staged, hashes)
        if app.exists() or app.is_symlink():
            if previous is None:
                raise KeeperError(
                    "Desktop-Keeper.app appeared during installation; it was left untouched"
                )
            verify_notification_bundle(app, previous)
            app.rename(backup)
            moved_previous = True
        receipt = {
            "version": 1,
            "owner": "desktop-keeper-native-notifications",
            "owner_uid": os.getuid(),
            "app_path": str(app),
            "bundle_id": NOTIFICATION_BUNDLE_ID,
            "app_root": str(private_state_directory(APP_DIR)),
            "request_root": str(notification_request_directory()),
            "source_digest": digest,
            **hashes,
        }
        # Publish ownership evidence before exposing the app. A retry can rebuild
        # a missing app after interruption and still verifies every existing app.
        write_notification_receipt(receipt)
        staged.rename(app)
        installed = True
        # No permission request or notification during installation health checking.
        notification_helper_request("status")
        committed = (
            True  # The verified, healthy new app and receipt are now authoritative.
        )
    except BaseException as original:
        rollback_errors = []
        try:
            if installed:
                verify_notification_bundle(app, hashes)
                shutil.rmtree(app)
            if moved_previous:
                verify_notification_bundle(backup, previous)
                backup.rename(app)
                moved_previous = False
            path = notification_receipt_path()
            if previous_bytes is None:
                path.unlink(missing_ok=True)
            else:
                write_private_bytes(path, previous_bytes)
        except BaseException as rollback_error:  # noqa: BLE001 - retain recovery evidence.
            rollback_errors.append(str(rollback_error))
        if rollback_errors:
            retain_transaction = True
            raise UnsafeRollbackError(
                f"Native notification installation failed: {original}. Recovery is incomplete: {'; '.join(rollback_errors)}. "
                f"Retained recovery files: {transaction}. Do not remove them before inspecting the installation."
            ) from original
        if isinstance(original, (KeeperError, KeyboardInterrupt, SystemExit)):
            raise
        raise KeeperError(
            f"Native notification installation failed; the previous app and receipt were restored: {original}"
        ) from original
    finally:
        if not retain_transaction and not committed:
            shutil.rmtree(transaction)
    # Destructive cleanup starts only after commit. A partial deletion cannot
    # justify deleting the healthy new app or trying to restore a damaged copy.
    try:
        if moved_previous:
            verify_notification_bundle(backup, previous)
            shutil.rmtree(backup)
        shutil.rmtree(transaction)
    except (KeeperError, OSError, KeyboardInterrupt) as cleanup_error:
        raise KeeperError(
            f"Native notifications were installed and checked successfully, but old-copy cleanup was incomplete: {cleanup_error}. "
            f"The healthy new app and receipt were kept. Retained cleanup path: {transaction}."
        ) from cleanup_error


def ensure_notification_helper() -> None:
    """Explicit preparation only; watcher delivery never enters this function."""
    try:
        with store_write_lock(), notification_install_lock():
            previous = read_notification_receipt()
            exists = (
                NOTIFICATION_APP_PATH.exists() or NOTIFICATION_APP_PATH.is_symlink()
            )
            if exists:
                if previous is None:
                    raise KeeperError(
                        "An unrelated Desktop-Keeper.app already exists without an ownership receipt; it was left untouched"
                    )
                verify_notification_bundle(NOTIFICATION_APP_PATH, previous)
            source, digest = notification_source_and_digest()
            if exists and previous is not None and previous["source_digest"] == digest:
                return
            build_parent = private_state_directory(APP_DIR / "notifications/builds")
            with tempfile.TemporaryDirectory(
                prefix="build-", dir=build_parent
            ) as temporary:
                bundle = build_notification_bundle(Path(temporary), source)
                install_notification_bundle(bundle, digest, previous)
    except OSError as exc:
        raise KeeperError(f"Could not prepare native notifications: {exc}") from exc


def prepare_notification_authorization() -> Dict[str, Any]:
    ensure_notification_helper()
    return notification_helper_request("authorize")


def remove_notification_helper() -> None:
    """Only this installation's positively verified owned bundle may be removed."""
    try:
        if (
            not NOTIFICATION_APP_PATH.exists()
            and not NOTIFICATION_APP_PATH.is_symlink()
            and not notification_receipt_path().exists()
            and not notification_receipt_path().is_symlink()
        ):
            return
        with notification_install_lock():
            receipt = read_notification_receipt()
            if NOTIFICATION_APP_PATH.exists() or NOTIFICATION_APP_PATH.is_symlink():
                if receipt is None:
                    raise KeeperError(
                        "Unrelated Desktop-Keeper.app was left untouched; native cleanup needs a valid ownership receipt"
                    )
                verify_notification_bundle(NOTIFICATION_APP_PATH, receipt)
                notification_helper_request("clear")
                verify_notification_bundle(NOTIFICATION_APP_PATH, receipt)
                shutil.rmtree(NOTIFICATION_APP_PATH)
            notification_receipt_path().unlink(missing_ok=True)
    except OSError as exc:
        raise KeeperError(
            f"Could not remove the owned native notification helper: {exc}"
        ) from exc


def notification_helper_request(
    action: str, *, title: str = "", body: str = ""
) -> Dict[str, Any]:
    """Exchange one bounded JSON request with the dedicated, short-lived app.

    A successful open command proves only launch. A matching helper reply proves
    authorization, scheduling or inspection; scheduling never proves visibility.
    """
    if action not in {"authorize", "send", "status", "clear"}:
        raise KeeperError("Unknown notification helper action")
    if (
        not isinstance(title, str)
        or len(title) > 256
        or len(title.encode("utf-8")) > 1024
        or not isinstance(body, str)
        or len(body) > 4096
        or len(body.encode("utf-8")) > 16384
    ):
        raise KeeperError("Notification text exceeds the supported size")
    require_owned_notification_helper()
    request_id = str(uuid.uuid4())
    request = {
        "version": 1,
        "id": request_id,
        "action": action,
        "title": title,
        "body": body,
    }
    content = json.dumps(request, ensure_ascii=False).encode("utf-8")
    if len(content) > NOTIFICATION_MAX_BYTES:
        raise KeeperError("Notification request exceeds the supported size")
    request_path: Optional[Path] = None
    reply_path: Optional[Path] = None
    owned_request = False
    try:
        directory = notification_request_directory()
        request_path = directory / f"{request_id}.json"
        reply_path = directory / f"{request_id}.reply.json"
        fd = os.open(
            request_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            PRIVATE_FILE_MODE,
        )
        owned_request = True
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        timeout = (
            NOTIFICATION_AUTHORIZE_TIMEOUT
            if action == "authorize"
            else NOTIFICATION_TIMEOUT
        )
        deadline = time.monotonic() + timeout
        proc = run_command(
            [
                OPEN,
                "-n",
                "-g",
                "-a",
                str(NOTIFICATION_APP_PATH),
                "--args",
                "--request",
                str(request_path),
            ],
            timeout=min(10, timeout),
        )
        if proc.returncode != 0:
            raise KeeperError(
                f"Could not launch notification helper (status {proc.returncode})"
            )
        while time.monotonic() < deadline:
            try:
                fd = os.open(reply_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except FileNotFoundError:
                time.sleep(0.05)
                continue
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.getuid()
                    or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != PRIVATE_FILE_MODE
                    or info.st_size > NOTIFICATION_MAX_BYTES
                ):
                    raise KeeperError("Unsafe notification helper reply")
                raw = stream.read(NOTIFICATION_MAX_BYTES + 1)
            try:
                reply = json.loads(raw)
            except (ValueError, UnicodeError, RecursionError) as exc:
                raise KeeperError("Malformed notification helper reply") from exc
            if (
                len(raw) > NOTIFICATION_MAX_BYTES
                or not isinstance(reply, dict)
                or type(reply.get("version")) is not int
                or reply["version"] != 1
                or reply.get("id") != request_id
                or type(reply.get("ok")) is not bool
            ):
                raise KeeperError("Mismatched or malformed notification helper reply")
            if not reply["ok"]:
                error = reply.get("error")
                if not isinstance(error, str) or not error or len(error) > 1024:
                    raise KeeperError("Malformed notification helper error reply")
                raise KeeperError(error)
            if (
                action == "send"
                and reply.get("scheduled") != "desktop-keeper-" + request_id
            ):
                raise KeeperError("Notification helper did not confirm scheduling")
            if action == "authorize" and (
                type(reply.get("authorization")) is not int
                or reply["authorization"] != UN_AUTHORIZATION_STATUS_AUTHORIZED
            ):
                raise KeeperError("Notification helper did not confirm authorisation")
            if action in {"status", "clear"}:
                counts = (reply.get("pendingCount"), reply.get("deliveredCount"))
                if (
                    type(reply.get("authorization")) is not int
                    or any(type(count) is not int or count < 0 for count in counts)
                    or (action == "clear" and any(counts))
                ):
                    raise KeeperError(
                        "Notification helper did not confirm notification state"
                    )
            return reply
        raise KeeperError("Notification helper timed out waiting for its reply")
    except OSError as exc:
        raise KeeperError(
            f"Could not exchange notification helper request: {exc.strerror}"
        ) from exc
    finally:
        # Only this invocation's UUID files; never enumerate or clear a queue.
        if owned_request and request_path is not None and reply_path is not None:
            for path in (request_path, reply_path):
                try:
                    if path.parent.resolve() == path.parent:
                        path.unlink(missing_ok=True)
                except (KeeperError, OSError):
                    pass


def send_macos_notification(message: str) -> str | None:
    try:
        notification_helper_request("send", title=APP_NAME, body=message)
        return None
    except Exception as exc:  # noqa: BLE001 - notification failure is non-fatal.
        return str(exc)


def raise_osascript_error(action: str, proc: subprocess.CompletedProcess) -> None:
    if is_transient_finder_error(f"{proc.stderr}\n{proc.stdout}"):
        raise TransientKeeperError("Finder is busy; retrying.")
    details = proc.stderr.strip() or proc.stdout.strip()
    raise KeeperError(
        f"Could not {action}. Allow Automation access for Terminal/Python to control Finder."
        + (f"\n{details}" if details else "")
    )


def display_items_from_profiler(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    displays: List[Dict[str, Any]] = []
    for gpu in data.get("SPDisplaysDataType", []):
        for display in gpu.get("spdisplays_ndrvs", []) or []:
            if display.get("spdisplays_online") == "spdisplays_no":
                continue
            displays.append(display)
    return displays


def display_name_summary(displays: Iterable[Display]) -> str:
    names = [str(display.get("name") or "Unknown display") for display in displays]
    return " + ".join(names)


def display_fingerprint_from_details(displays: Iterable[Display]) -> str:
    identity = [
        {
            key: (
                re.sub(
                    r"\s*@\s*\d+(?:\.\d+)?\s*Hz\s*$",
                    "",
                    value,
                    flags=re.IGNORECASE,
                )
                if key in {"pixels", "resolution"}
                else value
            )
            for key, value in display.items()
        }
        for display in displays
    ]
    identity.sort(key=lambda display: json.dumps(display, sort_keys=True))
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def display_fingerprint_from_items(
    items: Iterable[Dict[str, Any]],
) -> Tuple[str, str, List[Display]]:
    normalised: List[Display] = []
    for item in items:
        entry = {
            "name": str(item.get("_name", "Unknown display")),
            "vendor": str(item.get("_spdisplays_display-vendor-id", "")),
            "product": str(item.get("_spdisplays_display-product-id", "")),
            "display_id": str(item.get("_spdisplays_displayID", "")),
            "pixels": str(
                item.get("_spdisplays_pixels", item.get("spdisplays_resolution", ""))
            ),
            "resolution": str(
                item.get(
                    "spdisplays_resolution", item.get("_spdisplays_resolution", "")
                )
            ),
            "main": "yes" if item.get("spdisplays_main") == "spdisplays_yes" else "no",
            "mirror": str(item.get("spdisplays_mirror", "")),
        }
        normalised.append(entry)

    normalised.sort(
        key=lambda d: (
            d["name"],
            d["vendor"],
            d["product"],
            d["display_id"],
            d["pixels"],
        )
    )
    digest = display_fingerprint_from_details(normalised)
    summary = display_name_summary(normalised) or "No active displays detected"
    return digest, summary, normalised


def finite_number(value: Any) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def desktop_view_settings() -> Dict[str, float]:
    proc = run_command([DEFAULTS, "export", "com.apple.finder", "-"], timeout=10)
    if proc.returncode != 0:
        raise TransientKeeperError("Finder desktop view settings are unavailable.")
    try:
        view = plistlib.loads(proc.stdout.encode("utf-8"))["DesktopViewSettings"][
            "IconViewSettings"
        ]
        icon_size, grid_spacing = view["iconSize"], view["gridSpacing"]
        if any(
            not finite_number(value) or value <= 0
            for value in (icon_size, grid_spacing)
        ):
            raise ValueError("invalid desktop view setting")
    except (
        KeyError,
        TypeError,
        ValueError,
        ExpatError,
        plistlib.InvalidFileException,
    ) as exc:
        raise TransientKeeperError("Finder desktop view settings are invalid.") from exc
    return {"icon_size": float(icon_size), "grid_spacing": float(grid_spacing)}


def desktop_profile_fingerprint(base: str, view: Dict[str, float]) -> str:
    canonical = json.dumps(view, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"{base}-{digest}"


def current_display_profile() -> Tuple[str, str, List[Display]]:
    view = desktop_view_settings()
    proc = run_command([SYSTEM_PROFILER, "SPDisplaysDataType", "-json"], timeout=45)
    if proc.returncode != 0:
        raise KeeperError(proc.stderr.strip() or "system_profiler failed")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise KeeperError("system_profiler returned invalid JSON") from exc
    base, summary, displays = display_fingerprint_from_items(
        display_items_from_profiler(data)
    )
    if not displays:
        raise TransientKeeperError("No active displays detected; skipping this sample.")
    if desktop_view_settings() != view:
        raise DisplayChangedError(
            "Finder desktop view settings changed during a sample."
        )
    return (
        desktop_profile_fingerprint(base, view),
        summary,
        DisplaySnapshot(displays, base, view),
    )


def require_display_profile(fingerprint: str) -> None:
    current, _, _ = current_display_profile()
    if current != fingerprint:
        raise DisplayChangedError("Display setup changed during a sample; retrying.")


def profile_is_deleted(fingerprint: str, store: Store) -> bool:
    return fingerprint in store["deleted_fingerprints"]


def empty_store() -> Store:
    return {"version": 1, "profiles": {}, "deleted_fingerprints": []}


def ensure_private_app_dir() -> None:
    try:
        private_state_directory(APP_DIR)
    except OSError as exc:
        raise KeeperError(
            f"Could not prepare private directory {APP_DIR}: {exc}"
        ) from exc


@contextmanager
def store_write_lock(*, create_app_dir: bool = True) -> Iterator[bool]:
    parent_fd: Optional[int] = None
    try:
        try:
            require_safe_directory_path(APP_DIR.parent, create=True)
            parent_fd = os.open(APP_DIR.parent, os.O_RDONLY)
            deadline = time.monotonic() + STORE_LOCK_TIMEOUT
            while True:
                try:
                    fcntl.flock(parent_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise KeeperError(
                            "Desktop Keeper state is busy; wait for the current operation and try again."
                        )
                    time.sleep(min(0.05, remaining))
            app_dir_existed = APP_DIR.exists()
            if not create_app_dir:
                require_safe_directory_path(APP_DIR)
            if create_app_dir:
                ensure_private_app_dir()
        except OSError as exc:
            raise KeeperError(
                f"Could not lock private state for {APP_DIR}: {exc}"
            ) from exc
        yield app_dir_existed
    finally:
        if parent_fd is not None:
            try:
                os.close(parent_fd)
            except OSError:
                pass


def private_file_opener(name: str, flags: int) -> int:
    """Open existing state without following links or mutating an unchecked file."""
    require_safe_directory_path(Path(name).parent)
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
        ):
            raise KeeperError(f"Expected an owned, unlinked regular file: {name}")
        if stat.S_IMODE(info.st_mode) != PRIVATE_FILE_MODE:
            os.fchmod(fd, PRIVATE_FILE_MODE)
        return fd
    except BaseException:
        os.close(fd)
        raise


def write_private_bytes(path: Path, content: bytes) -> None:
    temporary_path: Optional[Path] = None
    fd: Optional[int] = None
    try:
        require_safe_directory_path(path.parent, create=True)
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
        temporary_path = Path(temporary_name)
        os.fchmod(fd, PRIVATE_FILE_MODE)
        with os.fdopen(fd, "wb") as f:
            fd = None
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary_path, path)
        temporary_path = None
    except OSError as exc:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
        raise KeeperError(f"Could not write private file {path}: {exc}") from exc


def validate_icon(icon: Any, profile_id: str, index: int) -> Icon:
    if not isinstance(icon, dict):
        raise KeeperError(
            f"Invalid icon #{index} in saved layout {profile_id}: expected object"
        )
    name = icon.get("name")
    if not isinstance(name, str) or not name or "\x00" in name:
        raise KeeperError(
            f"Invalid icon #{index} in saved layout {profile_id}: missing name"
        )
    try:
        x = float(icon.get("x"))
        y = float(icon.get("y"))
    except (TypeError, ValueError, OverflowError) as exc:
        message = f"Invalid icon #{index} in saved layout {profile_id}: bad position"
        raise KeeperError(message) from exc
    if not math.isfinite(x) or not math.isfinite(y):
        raise KeeperError(
            f"Invalid icon #{index} in saved layout {profile_id}: bad position"
        )
    return {"name": name, "x": x, "y": y}


def validate_display_detail(detail: Any, profile_id: str, index: int) -> Display:
    if not isinstance(detail, dict):
        raise KeeperError(
            f"Invalid display #{index} in saved layout {profile_id}: expected object"
        )
    return {str(key): str(value) for key, value in detail.items()}


def validate_profile(profile_id: str, profile: Any) -> Dict[str, Any]:
    if not isinstance(profile, dict):
        raise KeeperError(f"Invalid saved layout {profile_id}: expected object")
    icons = profile.get("icons", [])
    if not isinstance(icons, list):
        raise KeeperError(f"Invalid saved layout {profile_id}: icons must be a list")
    displays = profile.get("display_details", [])
    if not isinstance(displays, list):
        raise KeeperError(
            f"Invalid saved layout {profile_id}: display_details must be a list"
        )
    cleaned = dict(profile)
    cleaned["icons"] = [
        validate_icon(icon, profile_id, i + 1) for i, icon in enumerate(icons)
    ]
    cleaned["display_details"] = [
        validate_display_detail(display, profile_id, i + 1)
        for i, display in enumerate(displays)
    ]
    for field in ["label", "display_summary", "display_fingerprint", "saved_at"]:
        if (
            field in cleaned
            and cleaned[field] is not None
            and not isinstance(cleaned[field], str)
        ):
            cleaned[field] = str(cleaned[field])
    return cleaned


def canonical_fingerprint(fingerprint: str) -> str:
    if re.fullmatch(r"v1-[0-9a-f]{16}-[0-9a-f]{16}", fingerprint):
        return fingerprint[3:]
    return fingerprint


def validate_store(data: Any) -> Store:
    if not isinstance(data, dict):
        raise KeeperError(f"Unsupported store format in {STORE_PATH}")
    version = data.get("version")
    if type(version) is not int or version != 1:
        raise UnsupportedStoreVersionError(
            f"Unsupported store version in {STORE_PATH}: {version!r}"
        )
    if not isinstance(data.get("profiles"), dict):
        raise KeeperError(f"Unsupported store format in {STORE_PATH}")
    profiles = {}
    original_keys = {}
    for profile_id, profile in data["profiles"].items():
        original = str(profile_id)
        canonical = canonical_fingerprint(original)
        if canonical in profiles:
            raise KeeperError(
                f"Conflicting saved layouts for fingerprint {canonical} in {STORE_PATH}"
            )
        cleaned = validate_profile(original, profile)
        if cleaned.get("display_fingerprint") == original:
            cleaned["display_fingerprint"] = canonical
        profiles[canonical] = cleaned
        original_keys[canonical] = original
    deleted_fingerprints = data.get("deleted_fingerprints")
    if not isinstance(deleted_fingerprints, list) or any(
        not isinstance(fingerprint, str) or not fingerprint
        for fingerprint in deleted_fingerprints
    ):
        raise KeeperError(f"Invalid deleted_fingerprints list in {STORE_PATH}")
    for fingerprint in deleted_fingerprints:
        canonical = canonical_fingerprint(fingerprint)
        if canonical in original_keys and fingerprint != original_keys[canonical]:
            raise KeeperError(
                f"Conflicting saved layout and deletion marker for fingerprint {canonical} in {STORE_PATH}"
            )
    deleted = sorted(
        {
            canonical_fingerprint(fingerprint)
            for fingerprint in deleted_fingerprints
            if canonical_fingerprint(fingerprint) not in profiles
        }
    )
    return {
        "version": version,
        "profiles": profiles,
        "deleted_fingerprints": deleted,
    }


def load_store() -> Store:
    try:
        return validate_store(read_private_json(STORE_PATH))
    except FileNotFoundError:
        return empty_store()


def read_private_json(path: Path) -> Any:
    try:
        with open(path, encoding="utf-8", opener=private_file_opener) as stream:
            return json.load(stream)
    except FileNotFoundError:
        raise
    except UnicodeError as exc:
        raise KeeperError(f"Invalid UTF-8 in {path}: {exc}") from exc
    except (ValueError, RecursionError) as exc:
        raise KeeperError(f"Invalid JSON in {path}: {exc}") from exc
    except OSError as exc:
        raise KeeperError(f"Could not read {path}: {exc}") from exc


def save_store(data: Store) -> None:
    ensure_private_app_dir()
    data = validate_store(data)
    content = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    write_private_bytes(STORE_PATH, content)


def validate_notification_level(level: Any) -> str:
    if not isinstance(level, str) or level not in NOTIFICATION_LEVELS:
        allowed = ", ".join(NOTIFICATION_LEVELS)
        raise KeeperError(f"Invalid notification level; choose one of: {allowed}")
    return level


def load_settings() -> Dict[str, Any]:
    try:
        data = read_private_json(SETTINGS_PATH)
    except FileNotFoundError:
        return {"version": 1, "notifications": DEFAULT_NOTIFICATION_LEVEL}
    if (
        not isinstance(data, dict)
        or type(data.get("version")) is not int
        or data.get("version") != 1
    ):
        raise KeeperError(f"Unsupported notification settings in {SETTINGS_PATH}")
    validate_notification_level(data.get("notifications"))
    events = data.get("notification_events", {})
    if (
        not isinstance(events, dict)
        or any(key not in NOTIFICATION_EVENTS for key in events)
        or any(type(value) is not bool for value in events.values())
    ):
        raise KeeperError(f"Invalid notification event settings in {SETTINGS_PATH}")
    legacy = data.pop("indicators", {})
    if (
        not isinstance(legacy, dict)
        or any(key not in {"startup", "display-change"} for key in legacy)
        or any(type(value) is not bool for value in legacy.values())
    ):
        raise KeeperError(
            f"Invalid legacy notification occasion setting in {SETTINGS_PATH}"
        )
    if legacy:
        events = dict(events)
        for key, value in legacy.items():
            events.setdefault(key, value)
        data["notification_events"] = events
    return data


def load_notification_level() -> str:
    return load_settings()["notifications"]


def save_settings_locked(data: Dict[str, Any]) -> None:
    data.pop("indicators", None)  # Retired panel settings have no notification meaning.
    ensure_private_app_dir()
    content = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    write_private_bytes(SETTINGS_PATH, content)


def save_notification_level_locked(level: str) -> None:
    level = validate_notification_level(level)
    data = load_settings()
    data["notifications"] = level
    data.pop("notification_events", None)
    save_settings_locked(data)


def save_notification_level(level: str) -> None:
    with store_write_lock():
        save_notification_level_locked(level)


def notification_event_enabled(settings: Dict[str, Any], event: str) -> bool:
    override = settings.get("notification_events", {}).get(event)
    if override is not None:
        return override
    required_level = NOTIFICATION_EVENTS[event][0]
    return (
        NOTIFICATION_LEVEL_RANK[settings["notifications"]]
        >= NOTIFICATION_LEVEL_RANK[required_level]
    )


class NotificationManager:
    def __init__(
        self,
        clock: Callable[[], float] | None = None,
        synchronous: bool = False,
    ) -> None:
        self.clock = clock or time.time
        self.active_errors: set[str] = set()
        self.last_error_notifications: dict[str, float] = {}
        self.last_failure_logs: dict[str, float] = {}
        self.synchronous = synchronous
        self.notification_queue: (
            queue.SimpleQueue[tuple[str, str, str | None, float | None]] | None
        ) = None
        if not synchronous:
            try:
                self.notification_queue = queue.SimpleQueue()
                threading.Thread(
                    target=self._worker_loop,
                    name="DesktopKeeperNotifications",
                    daemon=True,
                ).start()
            except Exception as exc:  # noqa: BLE001 - watcher startup must continue.
                self.notification_queue = None
                self._log_failure(
                    "worker-start",
                    f"internal notification worker error: {self._error_text(exc)}",
                )

    @staticmethod
    def _error_text(exc: Exception) -> str:
        try:
            return str(exc)
        except Exception:  # noqa: BLE001 - failure reporting must remain no-throw.
            return type(exc).__name__

    def _now(self) -> float:
        return float(self.clock())

    def _log_failure(self, key: str, message: str) -> None:
        try:
            try:
                now = self._now()
            except Exception:  # noqa: BLE001 - use an independent throttle clock.
                now = time.monotonic()
            last = self.last_failure_logs.get(key)
            if last is not None and now - last < NOTIFICATION_ERROR_COOLDOWN:
                return
            self.last_failure_logs[key] = now
        except Exception:  # noqa: BLE001 - logging must never reach the watcher.
            return
        try:
            timestamp = utc_now()
        except Exception:  # noqa: BLE001 - keep the final log attempt independent.
            timestamp = "unknown time"
        try:
            print(
                f"{timestamp}  notification skipped: {message}",
                file=sys.stderr,
                flush=True,
            )
        except Exception:  # noqa: BLE001 - notification logging is best-effort.
            return

    def _enabled(self, event: str) -> bool:
        try:
            settings = load_settings()
        except Exception as exc:  # noqa: BLE001 - settings cannot affect the watcher.
            error = self._error_text(exc)
            self._log_failure(f"settings:{type(exc).__name__}:{error}", error)
            return False
        return notification_event_enabled(settings, event)

    def _process_notification(
        self,
        event: str,
        message: str,
        error_key: str | None = None,
        occurred_at: float | None = None,
    ) -> None:
        if error_key is not None and occurred_at is not None:
            last = self.last_error_notifications.get(error_key)
            if last is not None and occurred_at - last < NOTIFICATION_ERROR_COOLDOWN:
                return
        if not self._enabled(event):
            return
        if error_key is not None and occurred_at is not None:
            self.last_error_notifications[error_key] = occurred_at
        try:
            failure = send_macos_notification(message)
        except Exception as exc:  # noqa: BLE001 - delivery cannot affect the event.
            failure = self._error_text(exc)
        if failure is None:
            return
        self._log_failure(f"delivery:{failure}", f"delivery failed: {failure}")

    def _worker_loop(self) -> None:
        while self.notification_queue is not None:
            try:
                event, message, error_key, occurred_at = self.notification_queue.get()
                self._process_notification(
                    event,
                    message,
                    error_key=error_key,
                    occurred_at=occurred_at,
                )
            except Exception as exc:  # noqa: BLE001 - keep the worker available.
                self._log_failure(
                    f"internal:{type(exc).__name__}",
                    f"internal notification error: {self._error_text(exc)}",
                )

    def _dispatch(
        self,
        event: str,
        message: str,
        error_key: str | None = None,
        occurred_at: float | None = None,
    ) -> bool:
        try:
            if self.synchronous:
                self._process_notification(
                    event,
                    message,
                    error_key=error_key,
                    occurred_at=occurred_at,
                )
                return True
            if self.notification_queue is None:
                return False
            self.notification_queue.put((event, message, error_key, occurred_at))
            return True
        except Exception as exc:  # noqa: BLE001 - dispatch must remain no-throw.
            self._log_failure(
                f"internal:{type(exc).__name__}",
                f"internal notification error: {self._error_text(exc)}",
            )
            return False

    def notify_event(self, event: str, message: str) -> None:
        try:
            self._dispatch(event, message)
        except Exception as exc:  # noqa: BLE001 - notifications are best-effort.
            self._log_failure(
                f"internal:{type(exc).__name__}",
                f"internal notification error: {self._error_text(exc)}",
            )

    def notify_error(self, key: str, message: str) -> None:
        try:
            if key in self.active_errors:
                return
            self.active_errors.add(key)
            now = self._now()
            last = self.last_error_notifications.get(key)
            if last is not None and now - last < NOTIFICATION_ERROR_COOLDOWN:
                return
            self._dispatch(
                "errors",
                message,
                error_key=key,
                occurred_at=now,
            )
        except Exception as exc:  # noqa: BLE001 - notifications are best-effort.
            self._log_failure(
                f"internal:{type(exc).__name__}",
                f"internal notification error: {self._error_text(exc)}",
            )

    def recover_error(self, key: str) -> None:
        try:
            self.active_errors.discard(key)
        except Exception as exc:  # noqa: BLE001 - recovery is best-effort.
            self._log_failure(
                f"internal:{type(exc).__name__}",
                f"internal notification error: {self._error_text(exc)}",
            )


def layout_signature(icons: List[Icon]) -> str:
    compact = [
        {
            "name": str(i.get("name", "")),
            "x": float(i.get("x", 0)),
            "y": float(i.get("y", 0)),
        }
        for i in icons
    ]
    compact.sort(key=lambda i: i["name"])
    canonical = json.dumps(compact, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def saved_positions_match(saved_icons: List[Icon], current_icons: List[Icon]) -> bool:
    if not saved_icons:
        return not current_icons
    saved_positions = {
        str(icon.get("name", "")): (
            float(icon.get("x", 0)),
            float(icon.get("y", 0)),
        )
        for icon in saved_icons
    }
    current_positions = {
        str(icon.get("name", "")): (
            float(icon.get("x", 0)),
            float(icon.get("y", 0)),
        )
        for icon in current_icons
    }
    shared_names = saved_positions.keys() & current_positions.keys()
    return bool(shared_names) and all(
        saved_positions[name] == current_positions[name] for name in shared_names
    )


def complete_finder_layout(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    icons = payload.get("icons")
    total = payload.get("total")
    if (
        not isinstance(icons, list)
        or type(total) is not int
        or total != len(icons)
        or type(payload.get("skipped")) is not int
        or payload["skipped"] != 0
    ):
        return False
    names = []
    for icon in icons:
        if not isinstance(icon, dict):
            return False
        name = icon.get("name")
        if not isinstance(name, str) or not name or "\x00" in name:
            return False
        if not all(finite_number(icon.get(key)) for key in ("x", "y")):
            return False
        names.append(name)
    return (
        len(set(names)) == total
        and payload.get("names_before") == names
        and payload.get("names_after") == names
    )


def fetch_desktop_layout() -> List[Icon]:
    # Finder does not promise an atomic snapshot. Bracket the paired properties
    # with exact membership/order checks; reject rather than save partial data.
    script = (
        FINDER_JSON_ESCAPE_APPLESCRIPT
        + r"""
        on json_names(namesList)
            if class of namesList is not list then error "invalid names"
            set output to "["
            repeat with i from 1 to count of namesList
                if class of (item i of namesList) is not text then error "invalid name"
                if i > 1 then set output to output & ","
                set output to output & "\"" & my json_escape(item i of namesList as text) & "\""
            end repeat
            return output & "]"
        end json_names

        tell application "Finder"
            set namesBefore to name of every item of desktop
            set bothLists to {name, desktop position} of every item of desktop
            set namesAfter to name of every item of desktop
        end tell
        try
            if class of bothLists is not list then error "invalid properties"
            if (count of bothLists) is not 2 then error "incomplete properties"
            set namesList to item 1 of bothLists
            set positionsList to item 2 of bothLists
            if class of namesList is not list then error "invalid names"
            if class of positionsList is not list then error "invalid positions"
            set totalCount to count of namesList
            if (count of positionsList) is not totalCount then error "incomplete positions"
            set output to "{\"icons\":["
            repeat with i from 1 to totalCount
                if class of (item i of namesList) is not text then error "invalid name"
                set nm to my json_escape(item i of namesList as text)
                set pos to item i of positionsList
                if class of pos is not list then error "invalid position"
                if (count of pos) is not 2 then error "incomplete position"
                if class of (item 1 of pos) is not integer and class of (item 1 of pos) is not real then error "invalid x"
                if class of (item 2 of pos) is not integer and class of (item 2 of pos) is not real then error "invalid y"
                if i > 1 then set output to output & ","
                set output to output & "{\"name\":\"" & nm & "\","
                set output to output & "\"x\":" & (item 1 of pos) & ",\"y\":" & (item 2 of pos) & "}"
            end repeat
            set output to output & "],\"skipped\":0,\"total\":" & totalCount
            set output to output & ",\"names_before\":" & my json_names(namesBefore)
            set output to output & ",\"names_after\":" & my json_names(namesAfter) & "}"
            return output
        on error
            return "{\"icons\":[],\"skipped\":1,\"total\":0}"
        end try
    """
    )
    for attempt in range(1, 5):
        proc = run_osascript(script, timeout=60)
        if proc.returncode != 0:
            raise_osascript_error("read Finder desktop positions", proc)
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise KeeperError(f"Could not parse Finder layout JSON: {exc}") from exc
        if complete_finder_layout(payload):
            return payload["icons"]
        if attempt < 4:
            time.sleep(min(5, attempt * 1.5))
    raise TransientKeeperError(
        "Finder returned an incomplete or changing desktop layout; retrying later."
    )


def restore_desktop_layout(icons: List[Icon], *, retry: bool = True) -> Tuple[int, int]:
    if not icons:
        return 0, 0
    script = r"""
        on is_transient_error(errMsg, errNum)
            if errNum is -15260 or errNum is -609 then return true
            if errMsg contains "Finder is busy" or errMsg contains "finder is busy" then return true
            if errMsg contains "Finder ist beschäftigt" then return true
            if errMsg contains "finder ist beschäftigt" then return true
            if errMsg contains "connection is invalid" then return true
            if errMsg contains "Connection is invalid" then return true
            if errMsg contains "Verbindung ist ungültig" then return true
            if errMsg contains "verbindung ist ungültig" then return true
            return false
        end is_transient_error

        on run argv
            set argc to count of argv
            if (argc mod 3) is not 0 then error "invalid icon triple arguments"
            set failedCount to 0
            set transientCount to 0
            tell application "Finder"
                repeat with i from 1 to argc by 3
                    try
                        set itemName to item i of argv
                        set px to item (i + 1) of argv as real
                        set py to item (i + 2) of argv as real
                        set desktop position of item itemName of desktop to {px, py}
                    on error errMsg number errNum
                        if my is_transient_error(errMsg, errNum) then
                            set transientCount to transientCount + 1
                        else
                            set failedCount to failedCount + 1
                        end if
                    end try
                end repeat
                update every item of desktop
            end tell
            return "{\"failed\":" & failedCount & ",\"transient\":" & transientCount & "}"
        end run
    """
    args: List[str] = []
    for icon in icons:
        args.extend(
            [str(icon.get("name", "")), str(icon.get("x", 0)), str(icon.get("y", 0))]
        )
    last_transient = 0
    attempts = 4 if retry else 1
    for attempt in range(1, attempts + 1):
        proc = run_osascript(script, args=args, timeout=120, attempts=attempts)
        if proc.returncode != 0:
            raise_osascript_error("restore Finder desktop positions", proc)
        try:
            payload = json.loads(proc.stdout)
            failed, transient = payload["failed"], payload["transient"]
        except (ValueError, KeyError, TypeError) as exc:
            raise KeeperError("Invalid Finder restore result") from exc
        if (
            type(failed) is not int
            or type(transient) is not int
            or min(failed, transient) < 0
            or failed + transient > len(icons)
        ):
            raise KeeperError("Invalid Finder restore counts")
        if not transient:
            return len(icons) - failed, failed
        last_transient = transient
        if attempt < attempts:
            time.sleep(min(5, attempt * 1.5))
    raise TransientKeeperError(
        f"Finder reported {last_transient} transient restore error(s); retrying later."
    )


def profile_record(
    fingerprint: str,
    summary: str,
    displays: List[Display],
    icons: List[Icon],
    label: Optional[str] = None,
    previous: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    previous = previous or {}
    previous_label = previous.get("label")
    preserved_label = (
        previous_label
        if previous_label and previous.get("label_is_custom") is True
        else None
    )
    record = {
        "label": label or preserved_label or summary,
        "display_summary": summary,
        "display_fingerprint": fingerprint,
        "display_details": displays,
        "saved_at": utc_now(),
        "layout_signature": layout_signature(icons),
        "icons": icons,
    }
    if isinstance(displays, DisplaySnapshot):
        record["desktop_view_settings"] = dict(displays.view_settings)
        record["display_setup_fingerprint"] = displays.base_fingerprint
    if label or preserved_label:
        record["label_is_custom"] = True
    return record


def profile_label(profile: Dict[str, Any], fallback: str) -> str:
    return str(profile.get("label") or fallback)


def profile_list_description(profile: Dict[str, Any], fallback: str) -> str:
    label = profile.get("label")
    details = []
    for display in profile.get("display_details", []):
        name = str(display.get("name") or "Unknown display")
        resolution = str(display.get("pixels") or display.get("resolution") or "")
        main = ", main display" if display.get("main") == "yes" else ""
        if resolution:
            details.append(f"{name} ({resolution}{main})")
        else:
            details.append(f"{name}{' (main display)' if main else ''}")
    monitors = " + ".join(details)
    custom = bool(label and profile.get("label_is_custom") is True)
    description = str(label) if custom else monitors or profile_label(profile, fallback)
    if monitors and custom:
        description += f" — {monitors}"
    view = profile.get("desktop_view_settings")
    if isinstance(view, dict):
        icon, grid = view.get("icon_size"), view.get("grid_spacing")
        if all(finite_number(value) for value in (icon, grid)):
            description += f" [icon {icon:g}, grid {grid:g}]"
    return " ".join(description.splitlines())


def profile_details(profile: Dict[str, Any], fingerprint: str) -> str:
    description = profile_list_description(profile, fingerprint)
    saved_at = " ".join(str(profile.get("saved_at", "unknown time")).splitlines())
    return f"{description} ({len(profile.get('icons', []))} items, saved {saved_at})"


def save_profile_locked(
    fingerprint: str,
    summary: str,
    displays: list[Display],
    icons: list[Icon],
    label: str | None = None,
    reactivate_deleted: bool = False,
    expected_profile: Dict[str, Any] | None = None,
    require_absent: bool = False,
) -> bool:
    store = load_store()
    deleted = set(store.get("deleted_fingerprints", []))
    if fingerprint in deleted and not reactivate_deleted:
        return False
    profiles = store.setdefault("profiles", {})
    if require_absent and fingerprint in profiles:
        return False
    if expected_profile is not None and profiles.get(fingerprint) != expected_profile:
        return False
    if isinstance(displays, DisplaySnapshot):
        require_display_profile(fingerprint)
    profiles[fingerprint] = profile_record(
        fingerprint,
        summary,
        displays,
        icons,
        label,
        profiles.get(fingerprint),
    )
    if reactivate_deleted:
        deleted.discard(fingerprint)
    store["deleted_fingerprints"] = sorted(deleted)
    save_store(store)
    return True


def save_profile(
    fingerprint: str,
    summary: str,
    displays: List[Display],
    icons: List[Icon],
    label: Optional[str] = None,
    reactivate_deleted: bool = False,
    expected_profile: Dict[str, Any] | None = None,
    require_absent: bool = False,
) -> bool:
    with store_write_lock():
        return save_profile_locked(
            fingerprint,
            summary,
            displays,
            icons,
            label,
            reactivate_deleted=reactivate_deleted,
            expected_profile=expected_profile,
            require_absent=require_absent,
        )


def save_current_profile_locked(
    label: str | None = None, *, preserve_existing: bool = False
) -> tuple[str, str, int]:
    fingerprint, summary, displays = current_display_profile()
    if preserve_existing:
        store = load_store()
        if fingerprint in store.get("profiles", {}) or fingerprint in store.get(
            "deleted_fingerprints", []
        ):
            raise KeeperError(
                "A layout or deletion marker already exists for this display setup; setup did not replace it."
            )
    icons = fetch_desktop_layout()
    require_display_profile(fingerprint)
    save_profile_locked(
        fingerprint,
        summary,
        displays,
        icons,
        label,
        reactivate_deleted=True,
    )
    return fingerprint, summary, len(icons)


def save_current_profile(label: Optional[str] = None) -> Tuple[str, str, int]:
    with store_write_lock():
        return save_current_profile_locked(label)


def configured_launch_agent_timings() -> tuple[float, float, float] | None:
    if not os.path.lexists(LAUNCH_AGENT_PATH):
        return None
    try:
        with open(LAUNCH_AGENT_PATH, "rb", opener=private_file_opener) as f:
            plist = plistlib.load(f)
        if not isinstance(plist, dict):
            raise TypeError("LaunchAgent plist root is invalid")
        arguments = plist.get("ProgramArguments")
        if not isinstance(arguments, list) or any(
            not isinstance(argument, str) for argument in arguments
        ):
            raise TypeError("ProgramArguments is missing or invalid")

        def option_value(name: str, *, allow_zero: bool) -> float:
            if arguments.count(name) != 1:
                raise ValueError(f"{name} is missing or repeated")
            index = arguments.index(name)
            if index + 1 >= len(arguments):
                raise ValueError(f"{name} has no value")
            value = float(arguments[index + 1])
            if not math.isfinite(value) or value < 0 or (not allow_zero and value == 0):
                raise ValueError(f"{name} has an invalid value")
            return value

        return (
            option_value("--interval", allow_zero=False),
            option_value("--restore-delay", allow_zero=True),
            option_value("--save-delay", allow_zero=True),
        )
    except (
        OSError,
        plistlib.InvalidFileException,
        ExpatError,
        TypeError,
        ValueError,
    ) as exc:
        raise KeeperError(
            "Could not read the configured LaunchAgent timing; run "
            "`./Desktop-Keeper.py doctor`."
        ) from exc


def private_runtime_state() -> str:
    if not LAUNCH_AGENT_PATH.exists():
        return "not installed"
    try:
        with open(LAUNCH_AGENT_PATH, "rb", opener=private_file_opener) as stream:
            args = plistlib.load(stream)["ProgramArguments"]
        runtime = Path(args[2]).resolve(strict=True)
        if insecure_script_path_reason(runtime):
            return "unavailable; run `./Desktop-Keeper.py doctor`"
        return "current" if runtime == Path(__file__).resolve() else "update required"
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        plistlib.InvalidFileException,
        ExpatError,
    ):
        return "unavailable; run `./Desktop-Keeper.py doctor`"


def format_seconds(value: float) -> str:
    return f"{value:g}s"


def command_status(_: argparse.Namespace) -> int:
    try:
        fingerprint, summary, displays = current_display_profile()
        display_warning: Optional[str] = None
    except TransientKeeperError as exc:
        fingerprint = None
        summary = "temporarily unavailable"
        displays = []
        display_warning = str(exc)

    store = load_store()
    profiles = store.get("profiles", {})
    match = profiles.get(fingerprint) if fingerprint else None
    deleted_fingerprints = set(store.get("deleted_fingerprints", []))
    current_deleted = bool(fingerprint and profile_is_deleted(fingerprint, store))
    loaded, agent_state = launch_agent_status()
    notification_level = load_notification_level()
    runtime_state = private_runtime_state()
    try:
        agent_timings = configured_launch_agent_timings()
        timing_warning = False
    except KeeperError:
        agent_timings = None
        timing_warning = True
    _, error_log = log_paths()
    has_errors = error_log.exists() and error_log.stat().st_size > 0

    print(f"{APP_NAME} v{APP_VERSION} status")
    print(f"Agent: {agent_state}")
    print(
        f"Notifications: {notification_level} (preset; run notifications for individual settings)"
    )
    print(f"Installed helper: {runtime_state}")
    if agent_timings:
        interval, restore_delay, save_delay = agent_timings
        print(
            "LaunchAgent timing: "
            f"check {format_seconds(interval)}; "
            f"restore delay {format_seconds(restore_delay)}; "
            f"autosave delay {format_seconds(save_delay)}"
        )
    elif timing_warning:
        print("LaunchAgent timing: unavailable; run `./Desktop-Keeper.py doctor`")
    else:
        print("LaunchAgent timing: not configured")
    print(f"Current display: {summary}")
    print(f"Current fingerprint: {fingerprint or 'unavailable'}")
    if isinstance(displays, DisplaySnapshot):
        view = displays.view_settings
        print(
            f"Desktop view: icon {view['icon_size']:g}; grid {view['grid_spacing']:g}"
        )
    if display_warning:
        print(f"Display warning: {display_warning}")
    print(f"Saved layouts: {len(profiles)}")
    print(f"Deleted display setups: {len(deleted_fingerprints)}")

    if match:
        print(
            f"Matching layout: yes ({profile_label(match, fingerprint or 'unknown')})"
        )
        print(f"Last saved: {match.get('saved_at', 'unknown')}")
        print(f"Desktop items: {len(match.get('icons', []))}")
    elif current_deleted:
        print("Matching layout: no (deleted; this display setup is not managed)")
    else:
        print("Matching layout: no")

    store_state = "exists" if STORE_PATH.exists() else "not created yet"
    print(f"Store: {store_state} ({STORE_PATH})")
    print(f"Error log: {'has entries' if has_errors else 'empty'}")

    if displays:
        print("\nDisplays:")
        for d in displays:
            main = " main" if d.get("main") == "yes" else ""
            print(f"- {d.get('name')} {d.get('pixels') or d.get('resolution')}{main}")

    agent_unhealthy = loaded and agent_state != "running"
    runtime_attention = runtime_state.startswith(("update required", "unavailable"))
    if (
        display_warning
        or agent_unhealthy
        or not loaded
        or not match
        or has_errors
        or runtime_attention
    ):
        print("\nSuggested next step:")
        if display_warning:
            print("- Wait a few seconds and run `./Desktop-Keeper.py status` again.")
        elif has_errors or agent_unhealthy:
            print("- Run `./Desktop-Keeper.py doctor` and inspect watch.err.log.")
        elif not loaded and not profiles:
            print(
                "- Run `./Desktop-Keeper.py setup` to configure and start the helper."
            )
        elif not loaded:
            print("- Run `./Desktop-Keeper.py start` to start the background helper.")
        elif runtime_state == "update required":
            print(
                "- Run `./Desktop-Keeper.py restart` to configure the background helper "
                "to use this script."
            )
        elif runtime_state.startswith("unavailable"):
            print(
                "- Run `./Desktop-Keeper.py doctor` to inspect the configured runtime."
            )
        elif current_deleted:
            print(
                "- No action is required. The helper continues managing other display "
                "setups."
            )
            print(
                "- Run `./Desktop-Keeper.py save` only if you want Desktop Keeper to "
                "manage this display setup again."
            )
        elif not match:
            print("- Run `./Desktop-Keeper.py save` to save this display setup.")

    return 0


def print_profile_option(index: int, fingerprint: str, profile: Dict[str, Any]) -> None:
    print(f"{index}. {profile_details(profile, fingerprint)}")
    print(f"   Fingerprint: {' '.join(fingerprint.splitlines())}")


def command_list(_: argparse.Namespace) -> int:
    store = load_store()
    profiles = store.get("profiles", {})
    if not profiles:
        print(f"No saved layouts. Store: {STORE_PATH}")
        return 0
    ordered = sorted(profiles.items(), key=lambda item: profile_label(item[1], item[0]))
    for index, (fingerprint, profile) in enumerate(ordered, start=1):
        print_profile_option(index, fingerprint, profile)
    return 0


def store_with_deleted_profile(store: Store, fingerprint: str) -> Store:
    profiles = store.get("profiles", {})
    if fingerprint not in profiles:
        raise KeeperError(f"No saved layout for fingerprint {fingerprint}.")
    updated_store = dict(store)
    updated_profiles = dict(profiles)
    del updated_profiles[fingerprint]
    deleted = set(store.get("deleted_fingerprints", []))
    deleted.add(fingerprint)
    updated_store["profiles"] = updated_profiles
    updated_store["deleted_fingerprints"] = sorted(deleted)
    return updated_store


def delete_saved_profile(
    fingerprint: str, expected_profile: Optional[Store] = None
) -> bool:
    with store_write_lock():
        return delete_saved_profile_locked(fingerprint, expected_profile)


def delete_saved_profile_locked(
    fingerprint: str, expected_profile: Optional[Store] = None
) -> bool:
    store = load_store()
    if (
        expected_profile is not None
        and store.get("profiles", {}).get(fingerprint) != expected_profile
    ):
        raise KeeperError(
            "The saved layout changed or was deleted; review it before trying again."
        )
    was_loaded = agent_loaded()
    if LAUNCH_AGENT_PATH.exists():
        try:
            with open(LAUNCH_AGENT_PATH, "rb", opener=private_file_opener) as stream:
                configured = plistlib.load(stream)["ProgramArguments"][2]
            if Path(configured).resolve() == INSTALLED_SCRIPT_PATH.resolve():
                raise KeeperError(
                    "Run `./Desktop-Keeper.py restart` to migrate the helper before deleting a layout."
                )
        except (
            OSError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            plistlib.InvalidFileException,
            ExpatError,
        ) as exc:
            raise KeeperError(
                f"Cannot inspect the helper configuration before deleting a layout: {exc}"
            ) from exc
    target_is_current = False
    if was_loaded:
        try:
            current_fingerprint, _, _ = current_display_profile()
            target_is_current = current_fingerprint == fingerprint
        except KeeperError:
            # If the display state cannot be read reliably, restart the helper so
            # no in-flight watcher action can recreate the deleted layout.
            target_is_current = True

    restart_running_agent = was_loaded and target_is_current
    if restart_running_agent and not LAUNCH_AGENT_PATH.exists():
        raise KeeperError(
            "The loaded LaunchAgent has no plist to restore. Restore its plist or "
            "explicitly stop the helper before deleting this layout."
        )
    updated_store = store_with_deleted_profile(store, fingerprint)
    stop_attempted = False
    stopped = False
    store_write_attempted = False
    bootstrap_attempted = False
    try:
        if restart_running_agent:
            stop_attempted = True
            stop_agent()
            stopped = True
        store_write_attempted = True
        save_store(updated_store)
        if restart_running_agent:
            bootstrap_attempted = True
            bootstrap_agent(delete_plist_on_failure=False)
    except BaseException as exc:
        rollback_errors: List[str] = []
        if store_write_attempted:
            try:
                save_store(store)
            except BaseException as rollback_error:  # noqa: BLE001 - report interrupted rollback
                rollback_errors.append(f"Store restore failed: {rollback_error}")
        if was_loaded and stop_attempted:
            try:
                if stopped or bootstrap_attempted or not agent_loaded():
                    stop_agent(ignore_errors=True)
                    bootstrap_agent(delete_plist_on_failure=False)
            except BaseException as rollback_error:  # noqa: BLE001 - report interrupted rollback
                rollback_errors.append(
                    f"previous helper restore failed: {rollback_error}"
                )
        if rollback_errors:
            detail = "; ".join(rollback_errors)
            raise KeeperError(
                f"Could not delete saved layout: {exc}. Rollback was incomplete: "
                f"{detail}. Run `./Desktop-Keeper.py doctor` before making more "
                "changes."
            ) from exc
        if store_write_attempted or stop_attempted:
            raise KeeperError(
                f"Could not delete saved layout: {exc}. The saved layout was preserved or restored; "
                "no layout was deleted. Check helper status before continuing."
            ) from exc
        if isinstance(exc, KeeperError):
            raise
        raise KeeperError(f"Could not delete saved layout: {exc}") from exc
    return was_loaded


def command_delete(args: argparse.Namespace) -> int:
    current_fingerprint: Optional[str] = None
    if args.current:
        current_fingerprint, _, _ = current_display_profile()
        target = current_fingerprint
    else:
        target = canonical_fingerprint(args.fingerprint)

    store = load_store()
    profile = store.get("profiles", {}).get(target)
    if not profile:
        print(f"No saved layout for fingerprint {target}.", file=sys.stderr)
        return 2

    loaded = agent_loaded()
    label = profile_label(profile, target)

    print(f"Saved layout: {label}")
    print(f"Fingerprint: {target}")
    if loaded:
        print("Desktop Keeper will restart the loaded background helper if required.")
        print(
            "Other saved layouts remain available. This display "
            "setup will remain unmanaged until you save it again."
        )

    if not args.yes:
        if not sys.stdin.isatty():
            print(
                "Deletion requires --yes when standard input is not an interactive terminal.",
                file=sys.stderr,
            )
            return 2
        if not confirm("Delete this saved layout?"):
            print("Cancelled.")
            return 0

    was_loaded = delete_saved_profile(target, profile)
    print(f"Deleted saved layout: {label} ({target})")
    print("Automatic saving is now off for this display setup.")
    print(
        "To turn it back on, use this display setup and choose 'Save current layout' "
        "or run `./Desktop-Keeper.py save`."
    )
    if was_loaded:
        try:
            loaded_now, state = launch_agent_status()
        except KeeperError:
            print(
                "Background helper state could not be verified; run `./Desktop-Keeper.py doctor`."
            )
        else:
            if loaded_now and state == "running":
                print("Background helper: running. No action is required now.")
            else:
                print(f"Background helper: {state}; run `./Desktop-Keeper.py doctor`.")
    else:
        print("No action is required now.")
    return 0


def command_save(args: argparse.Namespace) -> int:
    fingerprint, summary, count = save_current_profile(args.label)
    print(f"Saved {count} desktop items for: {summary}")
    print(f"Fingerprint: {fingerprint}")
    return 0


def command_notifications(args: argparse.Namespace) -> int:
    helper_action = getattr(args, "helper_action", None)
    if helper_action is not None:
        if (
            args.level is not None
            or getattr(args, "event", None)
            or getattr(args, "mode", None)
        ):
            raise KeeperError(
                "Choose an OS notification action or event settings, not both."
            )
        if helper_action == "test":
            prepare_notification_authorization()
            reply = notification_helper_request(
                "send",
                title=APP_NAME,
                body="Desktop Keeper notification test. No layout action was run.",
            )
        elif helper_action == "authorize":
            reply = prepare_notification_authorization()
        else:
            reply = notification_helper_request(helper_action)
        print(json.dumps(reply, ensure_ascii=False, sort_keys=True))
        return 0
    event = getattr(args, "event", None)
    mode = getattr(args, "mode", None)
    if mode is not None and event is None:
        raise KeeperError("Choose --event when using --mode.")
    if args.level is not None and event is not None:
        raise KeeperError("Choose a level or an individual event, not both.")
    if args.level is not None:
        save_notification_level(args.level)
    if mode is not None:
        with store_write_lock():
            settings = load_settings()
            events = settings.setdefault("notification_events", {})
            if mode == "default":
                events.pop(event, None)
            else:
                events[event] = mode == "on"
            if not events:
                settings.pop("notification_events", None)
            save_settings_locked(settings)
    settings = load_settings()
    print(f"Notifications: {settings['notifications']}")
    for key in NOTIFICATION_EVENTS if event is None else (event,):
        enabled = notification_event_enabled(settings, key)
        source = (
            "override" if key in settings.get("notification_events", {}) else "preset"
        )
        print(f"  {key}: {'on' if enabled else 'off'} ({source})")
    enabling = args.level is not None and args.level != "off"
    enabling = enabling or (
        mode in {"on", "default"}
        and event is not None
        and notification_event_enabled(settings, event)
    )
    if enabling:
        try:
            prepare_notification_authorization()
        except KeeperError as exc:
            print(
                f"Event settings saved. macOS permission unavailable: {exc}",
                file=sys.stderr,
            )
            return 1
        print(
            "macOS notification permission is allowed. Appearance and sound are controlled in System Settings."
        )
    return 0


def command_restore(
    args: argparse.Namespace,
    *,
    selected_profile: Optional[Store] = None,
    display_to_verify: Optional[str] = None,
) -> int:
    summary: Optional[str] = None
    if args.fingerprint:
        target = canonical_fingerprint(args.fingerprint)
    else:
        fingerprint, summary, _ = current_display_profile()
        target = fingerprint

    profile = selected_profile
    if profile is None:
        profile = load_store().get("profiles", {}).get(target)
    if not profile:
        print(f"No saved layout for fingerprint {target}.", file=sys.stderr)
        return 2

    label = profile_label(profile, target)
    icon_count = len(profile.get("icons", []))
    if args.dry_run:
        print(f"Would restore {icon_count} items for saved layout: {label} ({target})")
        print("Preview does not check whether individual items can be moved.")
        return 0

    if display_to_verify is None:
        display_to_verify = current_display_profile()[0] if args.fingerprint else target
    restore_started = False
    try:
        for attempt in range(1, 5):
            with store_write_lock():
                current = load_store().get("profiles", {}).get(target)
                if current != profile:
                    raise KeeperError(
                        "The saved layout changed or was deleted; review it before trying again."
                    )
                require_display_profile(display_to_verify)
                try:
                    restore_started = True
                    restored, failed = restore_desktop_layout(
                        profile.get("icons", []), retry=False
                    )
                    break
                except TransientKeeperError:
                    if attempt == 4:
                        raise
            time.sleep(min(5, attempt * 1.5))
    except KeeperError as exc:
        if restore_started:
            raise KeeperError(
                f"{exc} Some items may already have moved; inspect the desktop before retrying."
            ) from exc
        raise
    except KeyboardInterrupt:
        if restore_started:
            print(
                "Some items may already have moved; inspect the desktop before retrying.",
                file=sys.stderr,
            )
        raise
    print(f"Restored {restored} desktop items from saved layout: {label} ({target})")
    if summary:
        print(f"Current display: {summary}")
    if failed:
        print(f"Skipped {failed} missing/unavailable desktop items.")
    return 0


def command_watch(args: argparse.Namespace) -> int:
    return watch_layouts(args)


def watch_layouts(args: argparse.Namespace) -> int:
    notifications = NotificationManager()

    print(
        f"{APP_NAME} is running in foreground watch mode. Known layouts are restored "
        f"after startup or display changes and verified for {args.save_delay:.0f}s "
        f"before autosave is enabled. Later changes are autosaved after "
        f"{args.save_delay:.0f}s of stability."
    )
    print(
        "If this display setup has no saved layout yet and was not explicitly "
        "deleted, the current desktop will be saved as its baseline. A deleted "
        "display setup remains unmanaged until you save it again. This does not "
        "install the background LaunchAgent; use `setup` for that."
    )
    last_fp: Optional[str] = None
    last_sig: Optional[str] = None
    pending_sig: Optional[str] = None
    pending_icons: Optional[List[Dict[str, Any]]] = None
    pending_profile: Optional[Dict[str, Any]] = None
    pending_since = 0.0
    suppress_save_until = 0.0
    restore_verified_since: Optional[float] = None
    verification_pause_reported = False
    profile_expected = False
    expected_fingerprints: set[str] = set()
    profile_missing_reported = False
    uncertain_pending_fp: Optional[str] = None
    paused_fingerprints: set[str] = set()
    uncertain_stable_since: Optional[float] = None
    uncertain_diverged = False
    observed_fp: Optional[str] = None
    observed_since = 0.0
    notification_fingerprint: Optional[str] = None

    def invalidate_display_state() -> None:
        nonlocal last_fp, last_sig, restore_verified_since, uncertain_pending_fp
        nonlocal uncertain_stable_since
        if last_fp is not None and pending_sig is not None:
            uncertain_pending_fp = last_fp
        last_fp = None
        last_sig = None
        restore_verified_since = None
        uncertain_stable_since = None

    def verify_display_profile(fingerprint: str) -> None:
        nonlocal observed_fp
        try:
            require_display_profile(fingerprint)
        except KeeperError:
            observed_fp = None
            invalidate_display_state()
            raise

    def restore_if_unchanged(
        fingerprint: str, expected: Store
    ) -> Optional[Tuple[int, int]]:
        with store_write_lock():
            store = load_store()
            if store.get("profiles", {}).get(fingerprint) != expected:
                return None
            verify_display_profile(fingerprint)
            # Release the shared lock between Finder attempts; the next watcher
            # poll rechecks the profile and display before trying again.
            return restore_desktop_layout(expected.get("icons", []), retry=False)

    while True:
        try:
            try:
                fp, summary, displays = current_display_profile()
            except KeeperError:
                observed_fp = None
                invalidate_display_state()
                raise
            if fp != notification_fingerprint:
                occasion = (
                    "startup" if notification_fingerprint is None else "display-change"
                )
                notification_fingerprint = fp
                notifications.notify_event(
                    occasion,
                    f"Checking desktop layout for “{summary}”"
                    + (
                        " after startup."
                        if occasion == "startup"
                        else " after a display or Finder grid change."
                    ),
                )
            if isinstance(displays, DisplaySnapshot):
                now = time.monotonic()
                if fp != observed_fp:
                    observed_fp = fp
                    observed_since = now
                    if last_fp is not None and fp != last_fp:
                        last_fp = None
                        last_sig = None
                        pending_sig = None
                        pending_icons = None
                        pending_profile = None
                        restore_verified_since = None
                if now - observed_since < max(args.save_delay, args.interval):
                    time.sleep(args.interval)
                    continue
            store = load_store()
            profile = store.get("profiles", {}).get(fp)
            current_deleted = profile_is_deleted(fp, store)
            expected_fingerprints.update(store.get("profiles", {}))
            expected_fingerprints.difference_update(
                store.get("deleted_fingerprints", [])
            )
            icons: Optional[List[Icon]] = None
            restore_attempted = False

            if fp in paused_fingerprints:
                time.sleep(args.interval)
                continue
            if uncertain_pending_fp == fp:
                if not uncertain_diverged:
                    if (
                        current_deleted
                        or pending_profile is None
                        or profile != pending_profile
                    ):
                        uncertain_diverged = True
                    else:
                        icons = fetch_desktop_layout()
                        verify_display_profile(fp)
                        if layout_signature(icons) != pending_sig:
                            uncertain_diverged = True
                        else:
                            sampled_at = time.monotonic()
                            if uncertain_stable_since is None:
                                uncertain_stable_since = sampled_at
                            if sampled_at - uncertain_stable_since >= args.save_delay:
                                saved = save_profile(
                                    fp,
                                    summary,
                                    displays,
                                    icons,
                                    expected_profile=pending_profile,
                                )
                                if saved:
                                    last_fp = fp
                                    last_sig = pending_sig
                                    pending_sig = None
                                    pending_icons = None
                                    pending_profile = None
                                    uncertain_pending_fp = None
                                    uncertain_stable_since = None
                                    print(
                                        f"{utc_now()}  autosaved layout for {summary} "
                                        f"({len(icons)} items)"
                                    )
                                    notifications.notify_event(
                                        "autosave",
                                        f"Autosaved “{summary}” ({len(icons)} items).",
                                    )
                                else:
                                    uncertain_diverged = True
                if uncertain_diverged:
                    paused_fingerprints.add(fp)
                    print(
                        f"{utc_now()}  monitoring paused for {summary}: the display "
                        "or saved layout changed while an icon change was pending. "
                        "Check the intended layout, save it, then restart monitoring."
                    )
                    notifications.notify_error(
                        "uncertain-pending-layout",
                        "Monitoring paused because a pending icon change conflicts "
                        "with the display or saved layout. Check the intended layout, "
                        "save it, then restart monitoring.",
                    )
                time.sleep(args.interval)
                continue
            if uncertain_pending_fp is not None:
                if uncertain_diverged:
                    paused_fingerprints.add(uncertain_pending_fp)
                uncertain_pending_fp = None
                uncertain_stable_since = None
                uncertain_diverged = False
                notifications.recover_error("uncertain-pending-layout")

            if fp != last_fp:
                if last_fp is not None:
                    notifications.recover_error(f"missing-profile:{last_fp}")
                pending_sig = None
                pending_icons = None
                pending_profile = None
                suppress_save_until = 0.0
                restore_verified_since = None
                verification_pause_reported = False
                profile_expected = fp in expected_fingerprints
                profile_missing_reported = False
                last_fp = fp
                last_sig = None
                if current_deleted:
                    print(
                        f"{utc_now()}  saved layout for {summary} was deleted; this "
                        "display setup remains unmanaged until it is saved again"
                    )
                elif profile:
                    # Display stabilisation already consumed part (usually all)
                    # of the minimum restore delay. Keep any remaining wait.
                    elapsed = (
                        time.monotonic() - observed_since
                        if isinstance(displays, DisplaySnapshot)
                        else 0.0
                    )
                    remaining = max(0.0, args.restore_delay - elapsed)
                    if remaining:
                        time.sleep(remaining)
                    result = restore_if_unchanged(fp, profile)
                    if result is None:
                        time.sleep(args.interval)
                        continue
                    restored, failed = result
                    restore_attempted = True
                    icons = fetch_desktop_layout()
                    verify_display_profile(fp)
                    msg = (
                        f"restored {restored} items for {summary}; verifying positions "
                        "before autosave"
                    )
                    if failed:
                        msg += f" ({failed} skipped)"
                    print(f"{utc_now()}  {msg}")
            if current_deleted:
                pending_sig = None
                pending_icons = None
                restore_verified_since = None
                verification_pause_reported = False
                profile_expected = False
                profile_missing_reported = False
                last_sig = None
                notifications.recover_error("watcher-error")
                time.sleep(args.interval)
                continue
            if profile is not None:
                profile_expected = True
                profile_missing_reported = False
                notifications.recover_error(f"missing-profile:{fp}")

            if profile is None:
                if profile_expected:
                    last_sig = None
                    pending_sig = None
                    pending_icons = None
                    pending_profile = None
                    restore_verified_since = None
                    if not profile_missing_reported:
                        print(
                            f"{utc_now()}  autosave paused because the saved layout "
                            f"for {summary} is unavailable; run status and doctor "
                            "before restoring or saving the intended layout"
                        )
                        notifications.notify_error(
                            f"missing-profile:{fp}",
                            f"Saved layout for “{summary}” is unavailable. "
                            "Run status and doctor.",
                        )
                        profile_missing_reported = True
                else:
                    icons = fetch_desktop_layout()
                    verify_display_profile(fp)
                    saved = save_profile(
                        fp,
                        summary,
                        displays,
                        icons,
                        require_absent=True,
                    )
                    if not saved:
                        print(
                            f"{utc_now()}  initial baseline skipped because the saved "
                            f"layout for {summary} already exists or was deleted"
                        )
                        last_sig = None
                        notifications.recover_error("watcher-error")
                        time.sleep(args.interval)
                        continue
                    expected_fingerprints.add(fp)
                    profile_expected = True
                    last_sig = layout_signature(icons)
                    suppress_save_until = time.monotonic() + args.save_delay
                    print(
                        f"{utc_now()}  saved initial layout for {summary} ({len(icons)} items)"
                    )
                    notifications.notify_event(
                        "initial-save",
                        f"Saved an initial layout for “{summary}” ({len(icons)} items).",
                    )
            elif profile and last_sig is None:
                if icons is None:
                    icons = fetch_desktop_layout()
                    verify_display_profile(fp)
                sampled_at = time.monotonic()
                if saved_positions_match(profile.get("icons", []), icons):
                    if restore_verified_since is None:
                        restore_verified_since = sampled_at
                    if sampled_at - restore_verified_since >= args.save_delay:
                        last_sig = layout_signature(icons)
                        restore_verified_since = None
                        verification_pause_reported = False
                        pending_sig = None
                        pending_icons = None
                        print(
                            f"{utc_now()}  verified restored layout for {summary}; "
                            "autosave enabled"
                        )
                        notifications.notify_event(
                            "restored",
                            f"Restored and verified “{summary}”.",
                        )
                else:
                    restore_verified_since = None
                    if (
                        not restore_attempted
                        and restore_if_unchanged(fp, profile) is None
                    ):
                        time.sleep(args.interval)
                        continue
                    if not verification_pause_reported:
                        print(
                            f"{utc_now()}  autosave paused until restored positions "
                            f"are verified for {summary}"
                        )
                        verification_pause_reported = True
            elif last_sig is not None:
                if icons is None:
                    icons = fetch_desktop_layout()
                    verify_display_profile(fp)
                sig = layout_signature(icons)
                sampled_at = time.monotonic()
                if sig != last_sig and sampled_at >= suppress_save_until:
                    if pending_sig != sig:
                        pending_sig = sig
                        pending_icons = icons
                        pending_profile = profile
                        pending_since = sampled_at
                    elif (
                        sampled_at - pending_since >= args.save_delay
                        and pending_icons is not None
                    ):
                        saved = pending_profile is not None and save_profile(
                            fp,
                            summary,
                            displays,
                            pending_icons,
                            expected_profile=pending_profile,
                        )
                        if not saved:
                            print(
                                f"{utc_now()}  autosave skipped because the saved layout "
                                f"for {summary} changed or was deleted"
                            )
                            last_sig = None
                            uncertain_pending_fp = fp
                            uncertain_diverged = True
                            notifications.recover_error("watcher-error")
                            time.sleep(args.interval)
                            continue
                        last_sig = sig
                        pending_sig = None
                        pending_icons = None
                        print(
                            f"{utc_now()}  autosaved layout for {summary} ({len(icons)} items)"
                        )
                        notifications.notify_event(
                            "autosave",
                            f"Autosaved “{summary}” ({len(icons)} items).",
                        )
                elif sig == last_sig:
                    pending_sig = None
                    pending_icons = None

            notifications.recover_error("watcher-error")
            time.sleep(args.interval)
        except KeyboardInterrupt:
            print("Stopped.", flush=True)
            return 0
        except TransientKeeperError as exc:
            observed_fp = None
            invalidate_display_state()
            if uncertain_pending_fp is not None:
                uncertain_stable_since = None
            if last_sig is None:
                restore_verified_since = None
            print(f"{utc_now()}  skipped transient sample: {exc}", flush=True)
            time.sleep(args.interval)
        except KeeperError as exc:
            if pending_sig is not None and uncertain_pending_fp is None:
                invalidate_display_state()
            if uncertain_pending_fp is not None:
                uncertain_stable_since = None
            if last_sig is None:
                restore_verified_since = None
            print(f"{utc_now()}  Error: {exc}", file=sys.stderr, flush=True)
            notifications.notify_error(
                "watcher-error",
                "Layout monitoring needs attention. Run doctor and check the error log.",
            )
            time.sleep(args.interval)


def log_paths() -> Tuple[Path, Path]:
    return APP_DIR / "watch.log", APP_DIR / "watch.err.log"


def launch_agent_plist(
    python_path: Path,
    script_path: Path,
    interval: float,
    restore_delay: float,
    save_delay: float,
) -> Dict[str, Any]:
    ensure_private_app_dir()
    activity_log, error_log = log_paths()
    return {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": [
            str(python_path),
            "-u",
            str(script_path),
            "watch",
            "--interval",
            str(interval),
            "--restore-delay",
            str(restore_delay),
            "--save-delay",
            str(save_delay),
        ],
        "RunAtLoad": True,
        "KeepAlive": True,
        "Umask": LAUNCHD_UMASK_PRIVATE,
        "StandardOutPath": str(activity_log),
        "StandardErrorPath": str(error_log),
        "WorkingDirectory": str(script_path.parent),
    }


def write_launch_agent(
    interval: float, restore_delay: float, save_delay: float
) -> None:
    python_path = launch_agent_python_executable()
    source_path, _ = trusted_runtime_source()
    plist = launch_agent_plist(
        python_path, source_path, interval, restore_delay, save_delay
    )
    content = plistlib.dumps(plist)
    write_private_bytes(LAUNCH_AGENT_PATH, content)


def launchctl_domain() -> str:
    return f"gui/{os.getuid()}"


def launchctl_service() -> str:
    return f"{launchctl_domain()}/{LAUNCH_AGENT_LABEL}"


def launch_agent_status() -> tuple[bool, str]:
    state = run_command([LAUNCHCTL, "print", launchctl_service()], timeout=10)
    if state.returncode == 113:
        return False, "not loaded"
    if state.returncode != 0:
        raise KeeperError(
            f"Cannot determine the {LAUNCH_AGENT_LABEL} helper state: {state.stderr.strip() or 'launchctl print failed'}"
        )
    if launch_agent_unhealthy(state.stdout):
        return True, "loaded but unhealthy"
    for line in state.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("state ="):
            value = stripped.partition("=")[2].strip()
            return True, value or "loaded"
    return True, "loaded"


def agent_loaded() -> bool:
    loaded, _ = launch_agent_status()
    return loaded


def is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def protected_location_reason(path: Path) -> Optional[str]:
    home = Path.home()
    protected = {
        home / "Desktop": "Desktop",
        home / "Documents": "Documents",
        home / "Downloads": "Downloads",
        home / "Library" / "Mobile Documents": "iCloud Drive",
    }
    for folder, label in protected.items():
        if is_within(path, folder):
            return label
    if is_within(path, Path("/Volumes")):
        return "/Volumes"
    return None


def insecure_file_path_reason(path: Path, description: str) -> Optional[str]:
    try:
        script_stat = path.lstat()
    except OSError as exc:
        return f"could not inspect the {description} path: {exc}"

    trusted_owners = {0, os.getuid()}
    if not stat.S_ISREG(script_stat.st_mode):
        return f"the {description} path is not a regular file"
    if script_stat.st_uid not in trusted_owners:
        return f"the {description} is not owned by root or the current user"
    if script_stat.st_mode & 0o022:
        return f"the {description} is writable by group or other users"

    for parent in path.parents:
        try:
            parent_stat = parent.lstat()
        except OSError as exc:
            return f"could not inspect parent directory {parent}: {exc}"
        if not stat.S_ISDIR(parent_stat.st_mode):
            return f"a parent path is not a directory: {parent}"
        if parent_stat.st_uid not in trusted_owners:
            return (
                f"a parent directory is not owned by root or the current user: {parent}"
            )
        if parent_stat.st_mode & 0o022:
            return f"a parent directory is writable by group or other users: {parent}"
    return None


def insecure_script_path_reason(path: Path) -> Optional[str]:
    return insecure_file_path_reason(path, "script")


UNVERIFIED_PYTHON_VERSION = "version unverified; run the configured Python with --version and check for 3.9 or later"


def python_interpreter_reason(path: Path) -> Optional[str]:
    if not path.is_absolute():
        return "the Python interpreter path is not absolute"
    insecure_reason = insecure_file_path_reason(path, "Python interpreter")
    if insecure_reason:
        return insecure_reason
    if not os.access(path, os.X_OK):
        return "the Python interpreter is not executable"
    if path == Path(sys.executable).resolve():
        return (
            None
            if sys.version_info >= MIN_PYTHON
            else "Python 3.9 or later is required"
        )
    # Only run recognised interpreter candidates. A plist may name any executable.
    for candidate in python_candidates():
        if candidate:
            try:
                if path.samefile(candidate):
                    break
            except OSError:
                continue
    else:
        return UNVERIFIED_PYTHON_VERSION
    try:
        probe = run_command(
            [
                str(path),
                "-I",
                "-S",
                "-c",
                f"import sys; print(int(sys.version_info >= {MIN_PYTHON!r}))",
            ],
            timeout=10,
        )
    except KeeperError as exc:
        return str(exc)
    if probe.returncode != 0 or probe.stdout.strip() != "1":
        return "Python 3.9 or later is required"
    return None


def python_candidates() -> tuple[str, Optional[str], str]:
    return (sys.executable, shutil.which("python3"), "/usr/bin/python3")


def launch_agent_python_executable() -> Path:
    checked: Dict[str, str] = {}
    for raw_candidate in python_candidates():
        if not raw_candidate:
            continue
        candidate = Path(raw_candidate).expanduser()
        if not candidate.is_absolute():
            resolved_command = shutil.which(raw_candidate)
            if resolved_command:
                candidate = Path(resolved_command)
        candidate = candidate.absolute()
        candidate_text = str(candidate)
        if candidate_text in checked:
            continue
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            checked[candidate_text] = str(exc)
            continue
        insecure_reason = python_interpreter_reason(resolved)
        if insecure_reason is None:
            return resolved
        checked[candidate_text] = insecure_reason

    detail = "; ".join(f"{path}: {reason}" for path, reason in checked.items())
    if not detail:
        detail = "no Python 3 interpreter candidates were found"
    raise KeeperError(
        "Could not find a trusted Python 3 interpreter for the LaunchAgent. "
        f"Checked {detail}. Install Python 3 from python.org or run setup with an "
        "interpreter in a private, trusted location."
    )


def trusted_runtime_source() -> Tuple[Path, bytes]:
    source_path = Path(__file__).resolve()
    insecure_reason = insecure_script_path_reason(source_path)
    if insecure_reason:
        raise KeeperError(
            "Refusing to install the LaunchAgent from an insecure script location: "
            f"{insecure_reason}. Move Desktop Keeper to a private folder and try again."
        )
    try:
        content = source_path.read_bytes()
    except OSError as exc:
        raise KeeperError(f"Could not read the runtime script: {exc}") from exc
    return source_path, content


def tail_text(path: Path, lines: int = 5, *, strict: bool = False) -> str:
    if not path.exists():
        return ""
    try:
        recent: deque[str] = deque(maxlen=lines)
        with open(
            path, encoding="utf-8", errors="replace", opener=private_file_opener
        ) as log_file:
            for line in log_file:
                recent.extend(line.splitlines())
        return "\n".join(recent)
    except (OSError, KeeperError) as exc:
        if strict:
            raise KeeperError(f"Could not read {path}: {exc}") from exc
        return f"Could not read {path}: {exc}"


def print_log_file(path: Path, lines: int) -> bool:
    print(f"== {path} ==")
    if not path.exists():
        print("Log file does not exist yet.")
        return False
    if path.stat().st_size == 0:
        print("Log file is empty.")
        return False
    print(tail_text(path, lines=lines, strict=True))
    return True


def selected_log_paths(
    args: argparse.Namespace, default_both: bool = False
) -> List[Path]:
    activity_log, error_log = log_paths()
    if args.errors and args.activity:
        return [error_log, activity_log]
    if args.errors:
        return [error_log]
    if args.activity:
        return [activity_log]
    if default_both:
        return [error_log, activity_log]
    if error_log.exists() and error_log.stat().st_size > 0:
        return [error_log]
    return [activity_log]


def clear_log_file(path: Path) -> bool:
    if not path.exists():
        print(f"Log file does not exist yet: {path}")
        return False
    try:
        with open(path, "r+b", opener=private_file_opener) as log_file:
            log_file.truncate(0)
    except OSError as exc:
        raise KeeperError(f"Could not clear {path}: {exc}") from exc
    print(f"Cleared: {path}")
    return True


def rotated_log_path(path: Path, timestamp: str) -> Path:
    if path.name == "watch.err.log":
        return path.with_name(f"watch-{timestamp}.err.log")
    if path.name == "watch.log":
        return path.with_name(f"watch-{timestamp}.log")
    return path.with_name(f"{path.stem}-{timestamp}{path.suffix}")


def rotate_log_file(path: Path, timestamp: str) -> bool:
    if not path.exists():
        print(f"Log file does not exist yet: {path}")
        return False
    try:
        with open(path, "rb", opener=private_file_opener) as log_file:
            if os.fstat(log_file.fileno()).st_size == 0:
                print(f"Log file is empty, nothing to rotate: {path}")
                return False
            archive = rotated_log_path(path, timestamp)
            suffix = 1
            while os.path.lexists(archive):
                archive = rotated_log_path(path, f"{timestamp}-{suffix}")
                suffix += 1
            # Keep the original inode, including writes from an open descriptor.
            os.close(
                os.open(
                    archive, os.O_CREAT | os.O_EXCL | os.O_WRONLY, PRIVATE_FILE_MODE
                )
            )
            try:
                path.replace(archive)
            except OSError:
                archive.unlink()
                raise
            write_private_bytes(path, b"")
    except OSError as exc:
        raise KeeperError(f"Could not rotate {path}: {exc}") from exc
    print(f"Rotated: {path} -> {archive}")
    return True


def command_log(args: argparse.Namespace) -> int:
    if args.clear and args.rotate:
        raise KeeperError("Choose either --clear or --rotate, not both.")

    activity_log, error_log = log_paths()

    if args.clear or args.rotate:
        with store_write_lock(create_app_dir=False):
            if args.rotate and agent_loaded():
                raise KeeperError(
                    "Stop the background helper before rotating its logs."
                )
            targets = selected_log_paths(args, default_both=True)
            any_changed = False
            timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            for path in targets:
                if args.rotate:
                    any_changed = rotate_log_file(path, timestamp) or any_changed
                else:
                    any_changed = clear_log_file(path) or any_changed
        if not any_changed and not APP_DIR.exists():
            print(
                f"No log directory yet. Run `./Desktop-Keeper.py setup` first: {APP_DIR}"
            )
        return 0

    if args.paths:
        print(f"Activity log: {activity_log}")
        print(f"Error log: {error_log}")
        return 0

    targets = selected_log_paths(args)

    any_content = False
    for index, path in enumerate(targets):
        if index:
            print()
        try:
            any_content = print_log_file(path, lines=args.lines) or any_content
        except (KeeperError, OSError) as exc:
            print(f"Error reading log: {exc}", file=sys.stderr)
            return 1

    if not any_content and not APP_DIR.exists():
        print(
            f"\nNo log directory yet. Run `./Desktop-Keeper.py setup` first: {APP_DIR}"
        )
    return 0


def command_doctor(_: argparse.Namespace) -> int:
    results: List[str] = []

    def report(level: str, check: str, detail: str) -> None:
        results.append(level)
        print(f"[{level}] {check}: {detail}")

    print(f"{APP_NAME} doctor")
    print(
        "Trust checks cover ownership and POSIX write modes; macOS ACLs are not "
        "checked automatically."
    )

    script_path = Path(__file__).resolve()
    if script_path.exists() and os.access(script_path, os.R_OK):
        executable = ", executable" if os.access(script_path, os.X_OK) else ""
        report("OK", "Script", f"{script_path}{executable}")
    else:
        report("FAIL", "Script", f"Cannot read {script_path}")

    protected_reason = protected_location_reason(script_path)
    if protected_reason:
        report(
            "WARN",
            "Script location",
            f"inside {protected_reason}; LaunchAgents may not inherit Terminal file access",
        )
    else:
        report("OK", "Script location", "not inside a common protected folder")

    insecure_reason = insecure_script_path_reason(script_path)
    if insecure_reason:
        report("FAIL", "Script owner/mode", insecure_reason)
    else:
        report(
            "OK", "Script owner/mode", "ownership and POSIX write-mode checks passed"
        )

    for name, path in [
        ("system_profiler", SYSTEM_PROFILER),
        ("osascript", OSASCRIPT),
        ("launchctl", LAUNCHCTL),
    ]:
        report("OK" if Path(path).exists() else "FAIL", name, path)

    try:
        python_path = launch_agent_python_executable()
        report("OK", "Python interpreter", f"{python_path} (selected for LaunchAgent)")
    except KeeperError as exc:
        report("FAIL", "Python interpreter", str(exc))

    current_fp: Optional[str] = None
    try:
        current_fp, summary, _ = current_display_profile()
        report("OK", "Display detection", f"{summary} ({current_fp})")
    except TransientKeeperError as exc:
        report("WARN", "Display detection", str(exc))
    except KeeperError as exc:
        report("FAIL", "Display detection", str(exc))

    try:
        icons = fetch_desktop_layout()
        report("OK", "Finder automation", f"read {len(icons)} desktop items")
    except TransientKeeperError as exc:
        report("WARN", "Finder automation", str(exc))
    except KeeperError as exc:
        report("FAIL", "Finder automation", str(exc).splitlines()[0])

    if APP_DIR.exists() or APP_DIR.is_symlink():
        try:
            ensure_private_app_dir()
            writable = os.access(APP_DIR, os.W_OK)
            report("OK" if writable else "FAIL", "App support", f"{APP_DIR} (mode 700)")
        except KeeperError as exc:
            report("FAIL", "App support", str(exc))
    else:
        report("WARN", "App support", f"missing; setup creates {APP_DIR}")

    try:
        store = load_store()
        profiles = store.get("profiles", {})
        match = bool(current_fp and current_fp in profiles)
        detail = f"{len(profiles)} saved profile(s)"
        if current_fp:
            detail += f", current display match: {'yes' if match else 'no'}"
        report("OK" if profiles else "WARN", "Saved layouts", detail)
    except KeeperError as exc:
        report("FAIL", "Saved layouts", str(exc))

    if LAUNCH_AGENT_PATH.exists():
        try:
            with open(LAUNCH_AGENT_PATH, "rb", opener=private_file_opener) as f:
                plist = plistlib.load(f)
            label_ok = plist.get("Label") == LAUNCH_AGENT_LABEL
            args = plist.get("ProgramArguments", [])
            workdir = Path(plist.get("WorkingDirectory", ""))
            report(
                "OK" if label_ok else "FAIL",
                "LaunchAgent label",
                str(plist.get("Label")),
            )
            report("OK" if args else "FAIL", "LaunchAgent command", json.dumps(args))
            python_arg = args[0] if args and isinstance(args[0], str) else None
            python_path = Path(python_arg) if python_arg else None
            python_reason = (
                python_interpreter_reason(python_path)
                if python_path
                else "missing from ProgramArguments"
            )
            if python_reason == UNVERIFIED_PYTHON_VERSION:
                report("WARN", "LaunchAgent Python", f"{python_path}: {python_reason}")
            else:
                report(
                    "OK" if python_reason is None else "FAIL",
                    "LaunchAgent Python",
                    str(python_path) if python_reason is None else str(python_reason),
                )
            runtime_path = Path(args[2]).resolve() if len(args) > 2 else None
            runtime_reason = (
                insecure_script_path_reason(runtime_path) if runtime_path else "missing"
            )
            expected_runtime = Path(__file__).resolve()
            runtime_ok = runtime_path == expected_runtime and runtime_reason is None
            if runtime_path is None:
                runtime_detail = "missing from ProgramArguments"
            elif runtime_path != expected_runtime:
                runtime_detail = f"expected {expected_runtime}, found {runtime_path}"
            else:
                runtime_detail = str(runtime_reason)
            report(
                "OK" if runtime_ok else "FAIL",
                "LaunchAgent runtime",
                str(runtime_path) if runtime_ok else runtime_detail,
            )
            report(
                "OK" if workdir.exists() else "FAIL",
                "LaunchAgent workdir",
                str(workdir),
            )
        except Exception as exc:  # noqa: BLE001 - report plist diagnostic failures
            report(
                "FAIL",
                "LaunchAgent plist",
                f"Could not parse {LAUNCH_AGENT_PATH}: {exc}",
            )
    else:
        report(
            "WARN", "LaunchAgent plist", f"missing; setup creates {LAUNCH_AGENT_PATH}"
        )

    try:
        loaded, state = launch_agent_status()
        status = (
            "FAIL" if state == "loaded but unhealthy" else "OK" if loaded else "WARN"
        )
        report(status, "LaunchAgent state", state)
    except KeeperError as exc:
        report("FAIL", "LaunchAgent state", str(exc))

    stdout_log, stderr_log = log_paths()
    for log_path in [stdout_log, stderr_log]:
        try:
            if log_path.exists() or log_path.is_symlink():
                with open(log_path, "rb", opener=private_file_opener):
                    pass
        except (OSError, KeeperError) as exc:
            report("FAIL", "Log file", str(exc))
    if stderr_log.exists() and stderr_log.stat().st_size:
        report(
            "WARN",
            "Error log",
            f"{stderr_log}: {tail_text(stderr_log, lines=3)}",
        )
    else:
        report("OK", "Error log", f"{stderr_log} (empty or not created)")
    if stdout_log.exists():
        report(
            "OK", "Activity log", f"{stdout_log} ({stdout_log.stat().st_size} bytes)"
        )
    else:
        report(
            "WARN",
            "Activity log",
            f"{stdout_log} (missing until the background helper writes output)",
        )

    print("\nSummary:")
    print(
        f"OK: {results.count('OK')}, "
        f"WARN: {results.count('WARN')}, "
        f"FAIL: {results.count('FAIL')}"
    )
    return 1 if "FAIL" in results else 0


def launch_agent_unhealthy(stdout: str) -> bool:
    if "active count = 0" not in stdout:
        return False
    if "state = spawn scheduled" in stdout or "state = waiting" in stdout:
        return True
    return (
        "last exit code =" in stdout and "last exit code = (never exited)" not in stdout
    )


def immediate_exit_message() -> str:
    return (
        "LaunchAgent started but exited immediately. Its Python interpreter may be "
        "unavailable, or macOS may be blocking the background process. Run "
        "`./Desktop-Keeper.py doctor` and inspect watch.err.log. If doctor reports "
        "LaunchAgent Python as FAIL, run setup again with an installed Python 3 "
        "interpreter. Otherwise grant the Python runtime access in macOS Privacy "
        "settings or move the project out of protected folders such as Desktop, "
        "Documents, Downloads, iCloud Drive, network volumes, or removable drives."
    )


def bootstrap_agent(delete_plist_on_failure: bool = True) -> None:
    # launchd opens these pathnames itself. Check existing targets before handing them over.
    for path in log_paths():
        try:
            with open(path, "rb", opener=private_file_opener):
                pass
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise KeeperError(f"Cannot open LaunchAgent log {path}: {exc}") from exc
    proc = run_command(
        [LAUNCHCTL, "bootstrap", launchctl_domain(), str(LAUNCH_AGENT_PATH)],
        timeout=20,
    )
    if proc.returncode != 0:
        raise KeeperError(proc.stderr.strip() or "launchctl bootstrap failed")
    time.sleep(2)
    state = run_command([LAUNCHCTL, "print", launchctl_service()], timeout=10)
    if state.returncode != 0:
        raise KeeperError(
            state.stderr.strip() or "launchctl print failed after bootstrap"
        )
    if launch_agent_unhealthy(state.stdout):
        stop_agent()
        if delete_plist_on_failure and LAUNCH_AGENT_PATH.exists():
            LAUNCH_AGENT_PATH.unlink()
        raise KeeperError(immediate_exit_message())


def stop_agent(ignore_errors: bool = False) -> None:
    failure = "launchctl bootout failed"
    try:
        first = run_command(
            [LAUNCHCTL, "bootout", launchctl_domain(), str(LAUNCH_AGENT_PATH)],
            timeout=20,
        )
        if first.returncode != 0:
            second = run_command(
                [LAUNCHCTL, "bootout", launchctl_service()], timeout=20
            )
            failure = second.stderr.strip() or first.stderr.strip() or failure
    except KeeperError as exc:
        failure = str(exc)
    try:
        loaded, _ = agent_service_state(LAUNCH_AGENT_LABEL)
        if not loaded:
            return
        failure = f"{failure}; the helper is still loaded"
    except KeeperError as exc:
        failure = f"{failure}; {exc}"
    if not ignore_errors:
        raise KeeperError(failure)


def restore_private_file(
    path: Path, previous_content: Optional[bytes], description: str
) -> str:
    if previous_content is None:
        if path.exists():
            path.unlink()
        return f"removed the {description} written by this attempt"
    write_private_bytes(path, previous_content)
    return f"restored the previous {description}"


def read_private_file_if_exists(path: Path, description: str) -> bytes | None:
    if not path.exists():
        return None
    try:
        with open(path, "rb", opener=private_file_opener) as stream:
            return stream.read()
    except OSError as exc:
        raise KeeperError(f"Could not read the {description} at {path}: {exc}") from exc


def restore_previous_agent_if_needed(
    was_loaded: bool, previous_plist: Optional[bytes]
) -> str:
    if not was_loaded or previous_plist is None:
        return ""
    bootstrap_agent(delete_plist_on_failure=False)
    return "restarted the previously running LaunchAgent"


def rollback_agent_install_state(
    previous_plist: bytes | None,
    previous_runtime: bytes | None,
    was_loaded: bool,
    *,
    stop_current: bool,
) -> str:
    completed: list[str] = []
    failures: list[str] = []

    def attempt(description: str, action: Callable[[], str | None]) -> None:
        try:
            result = action()
            if result:
                completed.append(result)
        except (
            BaseException  # noqa: BLE001 - complete all rollback steps after interruption
        ) as exc:  # Every recovery step must run even after interruption.
            failures.append(f"{description}: {exc}")

    if stop_current:
        try:
            stop_agent()
            if agent_service_state(LAUNCH_AGENT_LABEL)[0]:
                raise KeeperError("the helper is still loaded")
        except BaseException as exc:
            raise UnsafeRollbackError(
                f"Rollback was incomplete: cannot confirm the helper is stopped: {exc}. "
                "Files were left in place; check the helper before proceeding."
            ) from exc
    attempt(
        "restore LaunchAgent plist",
        lambda: restore_private_file(
            LAUNCH_AGENT_PATH,
            previous_plist,
            "LaunchAgent plist",
        ),
    )
    attempt(
        "restore private runtime",
        lambda: restore_private_file(
            INSTALLED_SCRIPT_PATH,
            previous_runtime,
            "private runtime",
        ),
    )
    if stop_current and not failures:
        if was_loaded and previous_plist is None:
            failures.append(
                "restart previous LaunchAgent: previous LaunchAgent was loaded but "
                "no plist snapshot is available"
            )
        else:
            attempt(
                "restart previous LaunchAgent",
                lambda: restore_previous_agent_if_needed(was_loaded, previous_plist),
            )

    summary = "; ".join(completed) or "no recovery action completed"
    if failures:
        return (
            f"{summary}. Rollback was incomplete: {'; '.join(failures)}. "
            "Run `./Desktop-Keeper.py doctor` before making more changes."
        )
    return f"{summary}."


def install_and_start_agent(args: argparse.Namespace) -> None:
    with store_write_lock():
        install_and_start_agent_locked(args)


def install_and_start_agent_locked(args: argparse.Namespace) -> None:
    args = resolve_agent_timings(args)
    previous_plist = read_private_file_if_exists(LAUNCH_AGENT_PATH, "LaunchAgent plist")
    previous_runtime = read_private_file_if_exists(
        INSTALLED_SCRIPT_PATH, "private runtime"
    )
    was_loaded = agent_loaded()
    if was_loaded and previous_plist is None:
        raise KeeperError(
            "The loaded LaunchAgent has no plist to restore. Restore its plist from "
            "backup or explicitly stop the helper before starting a replacement."
        )
    try:
        write_launch_agent(args.interval, args.restore_delay, args.save_delay)
    except BaseException as exc:
        recovery = rollback_agent_install_state(
            previous_plist,
            previous_runtime,
            was_loaded,
            stop_current=False,
        )
        raise KeeperError(
            f"{exc} To avoid leaving persistence behind: {recovery}"
        ) from exc
    try:
        if agent_loaded():
            stop_agent()
        bootstrap_agent()
    except BaseException as exc:
        recovery = rollback_agent_install_state(
            previous_plist,
            previous_runtime,
            was_loaded,
            stop_current=True,
        )
        raise KeeperError(
            f"{exc} To avoid leaving persistence behind: {recovery}"
        ) from exc


def agent_service_state(label: str) -> tuple[bool, Optional[int]]:
    state = run_command(
        [LAUNCHCTL, "print", f"{launchctl_domain()}/{label}"], timeout=10
    )
    if state.returncode == 113:
        return False, None
    if state.returncode != 0:
        raise KeeperError(f"Cannot determine the {label} helper state.")
    match = re.search(r"^\s*pid\s*=\s*(\d+)\s*$", state.stdout, re.MULTILINE)
    return True, int(match.group(1)) if match else None


def command_setup(args: argparse.Namespace) -> int:
    notification_level = getattr(args, "notification_level", None)
    if notification_level is not None:
        validate_notification_level(notification_level)
        if notification_level != "off":
            # Permission is an explicit setup choice, before any snapshot/agent work.
            load_store()
            resolve_agent_timings(args)  # Validate before asking for permission.
            try:
                prepare_notification_authorization()
            except KeeperError as exc:
                raise KeeperError(
                    f"Setup was not started because native notification preparation failed: {exc}. "
                    "Existing layout and event settings were not changed."
                ) from exc
    with store_write_lock(create_app_dir=False) as app_dir_existed:
        load_store()
        args = resolve_agent_timings(args)
        return command_setup_locked(args, app_dir_existed)


def command_setup_locked(args: argparse.Namespace, app_dir_existed: bool) -> int:
    notification_level = getattr(args, "notification_level", None)
    if notification_level is not None:
        notification_level = validate_notification_level(notification_level)
    ensure_private_app_dir()
    load_store()
    args = resolve_agent_timings(args)
    previous_store = read_private_file_if_exists(STORE_PATH, "layout Store")
    previous_settings = read_private_file_if_exists(
        SETTINGS_PATH, "notification settings"
    )
    try:
        if notification_level is not None:
            save_notification_level_locked(notification_level)
        fingerprint, summary, count = save_current_profile_locked(
            args.label, preserve_existing=True
        )
        install_and_start_agent_locked(args)
    except BaseException as original_error:
        if isinstance(original_error, UnsafeRollbackError):
            raise
        rollback_errors: list[str] = []
        for path, content, description in [
            (STORE_PATH, previous_store, "layout Store"),
            (SETTINGS_PATH, previous_settings, "notification settings"),
        ]:
            try:
                restore_private_file(path, content, description)
            except BaseException as rollback_error:  # noqa: BLE001 - collect interrupted rollback
                rollback_errors.append(f"{description}: {rollback_error}")
        if not app_dir_existed and APP_DIR.exists():
            try:
                shutil.rmtree(APP_DIR)
            except BaseException as rollback_error:  # noqa: BLE001 - report interrupted cleanup
                rollback_errors.append(f"new private state directory: {rollback_error}")
        if rollback_errors:
            detail = "; ".join(rollback_errors)
            raise KeeperError(
                f"Setup failed: {original_error}. Rollback was incomplete: {detail}. "
                "Run `./Desktop-Keeper.py doctor` before making more changes."
            ) from original_error
        if isinstance(original_error, KeeperError):
            raise
        raise KeeperError(
            f"Setup failed: {original_error}. The previous layout Store and "
            "notification settings were restored."
        ) from original_error
    print("Setup complete. Started background keeper.")
    print(f"Setup snapshot: {summary} ({count} items)")
    print(f"Fingerprint: {fingerprint}")
    if notification_level is not None:
        print(
            f"Notifications: {notification_level} (preset; run notifications for individual settings)"
        )
    print(f"LaunchAgent: {LAUNCH_AGENT_PATH}")
    return 0


def command_start(args: argparse.Namespace) -> int:
    install_and_start_agent(args)
    print(f"Started {APP_NAME} in the background.")
    return 0


def command_stop(_: argparse.Namespace) -> int:
    with store_write_lock():
        stop_agent()
    print(f"Stopped {APP_NAME} background agent if it was running.")
    return 0


def command_restart(args: argparse.Namespace) -> int:
    install_and_start_agent(args)
    print(f"Restarted {APP_NAME} background agent.")
    return 0


def command_uninstall(_: argparse.Namespace) -> int:
    with store_write_lock(create_app_dir=False):
        stop_agent()
        try:
            remove_notification_helper()
        except KeeperError as exc:
            raise KeeperError(
                f"The watcher was stopped, but native notification cleanup failed: {exc}. "
                "Saved layouts, settings and the LaunchAgent file were retained; resolve the ownership or permission problem before retrying uninstall."
            ) from exc
        if LAUNCH_AGENT_PATH.exists():
            LAUNCH_AGENT_PATH.unlink()
        if APP_DIR.exists():
            shutil.rmtree(APP_DIR)
    print(f"Removed this tool's LaunchAgent and deleted: {APP_DIR}")
    print(
        f"An inactive {NOTIFICATION_APP_NAME} row may remain in macOS Notification settings."
    )
    return 0


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return parsed


def finite_float(value: str, invalid: Any, error: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed) or invalid(parsed):
        raise argparse.ArgumentTypeError(error)
    return parsed


def positive_float(value: str) -> float:
    return finite_float(
        value, lambda parsed: parsed <= 0, "must be a finite number greater than 0"
    )


def non_negative_float(value: str) -> float:
    return finite_float(
        value,
        lambda parsed: parsed < 0,
        "must be a finite number greater than or equal to 0",
    )


def add_agent_timing_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--interval",
        type=positive_float,
        help="Polling interval in seconds; must be finite and greater than 0. Default: 5.",
    )
    parser.add_argument(
        "--restore-delay",
        type=non_negative_float,
        help=(
            "Minimum delay after display change before restore, overlapping display "
            "stabilisation; must be finite and 0 or greater. "
            "Default: 2."
        ),
    )
    parser.add_argument(
        "--save-delay",
        type=non_negative_float,
        help=(
            "Seconds a changed layout must stay stable before autosave; must be finite "
            "and 0 or greater. Default: 8."
        ),
    )


def add_command(
    subparsers: Any,
    name: str,
    help_text: str,
    func: Any,
    timing_args: bool = False,
) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(name, help=help_text)
    if timing_args:
        add_agent_timing_args(parser)
        if name != "watch":
            parser.epilog = (
                "Omitted timings retain installed values, or use defaults on first "
                "installation. If installed timings cannot be read, supply all three."
            )
    parser.set_defaults(func=func)
    return parser


def prompt_text(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{prompt}{suffix}: ").strip()
    return value or default


def prompt_choice(prompt: str, choices: Iterable[str]) -> str:
    valid = set(choices)
    while True:
        value = input(prompt).strip()
        if value in valid:
            return value
        print(f"Please choose one of: {', '.join(sorted(valid))}")


def confirm(prompt: str) -> bool:
    return input(f"{prompt} [y/N]: ").strip().lower() in {"y", "yes"}


def prompt_optional_label() -> Optional[str]:
    value = input("Optional label [automatic]: ").strip()
    return value or None


def confirm_uninstall() -> bool:
    value = input(
        "Type 'uninstall' to delete saved layouts, notification settings, logs, "
        "and the LaunchAgent: "
    ).strip()
    return value == "uninstall"


def empty_args() -> argparse.Namespace:
    return argparse.Namespace()


def label_args(label: Optional[str]) -> argparse.Namespace:
    return argparse.Namespace(label=label or None)


def timing_args() -> argparse.Namespace:
    return argparse.Namespace(
        interval=None,
        restore_delay=None,
        save_delay=None,
    )


def resolve_agent_timings(args: argparse.Namespace) -> argparse.Namespace:
    names = ("interval", "restore_delay", "save_delay")
    supplied = tuple(getattr(args, name) for name in names)
    if all(value is not None for value in supplied):
        return args
    existing = configured_launch_agent_timings()
    defaults = (DEFAULT_INTERVAL, DEFAULT_RESTORE_DELAY, DEFAULT_SAVE_DELAY)
    inherited = existing if existing is not None else defaults
    resolved = vars(args).copy()
    resolved.update(
        (name, value if value is not None else previous)
        for name, value, previous in zip(names, supplied, inherited)
    )
    return argparse.Namespace(**resolved)


def setup_args(label: Optional[str]) -> argparse.Namespace:
    args = timing_args()
    args.label = label or None
    return args


def menu_restore() -> int:
    print("\nRestore")
    profiles = load_store().get("profiles", {})
    ordered = sorted(profiles.items(), key=lambda item: profile_label(item[1], item[0]))
    try:
        current, summary, displays = current_display_profile()
        current_profile = profiles.get(current)
        print("1. Current display configuration")
        details = profile_list_description(
            {"display_details": displays, "label": summary}, summary
        )
        print(f"   Displays: {details}")
        view = displays.view_settings
        print(
            f"   Finder settings: icon {view['icon_size']:g}, grid {view['grid_spacing']:g}"
        )
        print(f"   Fingerprint: {current}")
        if current_profile:
            print(
                f"   Matching saved layout: {profile_details(current_profile, current)}"
            )
        else:
            print("   No saved layout matches this configuration.")
    except KeeperError as exc:
        current = None
        current_profile = None
        print(f"1. Current display configuration unavailable: {exc}")
        print("Saved layouts can be previewed; restore requires display detection.")
    for index, (fingerprint, profile) in enumerate(ordered, start=2):
        print_profile_option(index, fingerprint, profile)
    print("0. Back")
    choice = prompt_choice(
        "Choose a layout: ", {str(i) for i in range(len(ordered) + 2)}
    )
    if choice == "0":
        return 0
    fingerprint = current if choice == "1" else ordered[int(choice) - 2][0]
    if choice == "1" and current_profile is None:
        if current is None:
            print("Current display configuration is unavailable; try again.")
        else:
            print("No saved layout matches the current display configuration.")
        return 2
    print("1. Preview")
    print("2. Restore")
    print("0. Back")
    action = prompt_choice("Choose: ", {"0", "1", "2"})
    if action == "0":
        return 0
    dry_run = action == "1"
    if not dry_run and not confirm("This will move Finder desktop icons. Continue?"):
        print("Cancelled.")
        return 0
    return command_restore(
        argparse.Namespace(fingerprint=fingerprint, dry_run=dry_run),
        selected_profile=profiles[fingerprint],
        display_to_verify=current,
    )


def choose_saved_layout(title: str) -> Optional[str]:
    profiles = load_store().get("profiles", {})
    print(f"\n{title}")
    if not profiles:
        print(f"No saved layouts. Store: {STORE_PATH}")
        return None
    ordered = sorted(profiles.items(), key=lambda item: profile_label(item[1], item[0]))
    for index, (fingerprint, profile) in enumerate(ordered, start=1):
        print_profile_option(index, fingerprint, profile)
    print("0. Back")
    choice = prompt_choice(
        "Choose one saved layout: ", {str(i) for i in range(len(ordered) + 1)}
    )
    return None if choice == "0" else ordered[int(choice) - 1][0]


def menu_delete() -> int:
    fingerprint = choose_saved_layout("Delete saved layout")
    if fingerprint is None:
        return 0
    return command_delete(
        argparse.Namespace(fingerprint=fingerprint, current=False, yes=False)
    )


def menu_rename() -> int:
    fingerprint = choose_saved_layout("Rename saved layout")
    if fingerprint is None:
        return 0
    label = input("New name (leave blank to cancel): ").strip()
    if not label:
        print("Cancelled.")
        return 0
    with store_write_lock():
        store = load_store()
        profile = store.get("profiles", {}).get(fingerprint)
        if profile is None:
            raise KeeperError(f"Saved layout {fingerprint} no longer exists.")
        if label == profile.get("display_summary"):
            raise KeeperError(
                "Choose a name different from the automatic display summary."
            )
        profile["label"] = label
        profile["label_is_custom"] = True
        save_store(store)
    print(f"Renamed saved layout: {label} ({fingerprint})")
    return 0


def menu_logs() -> int:
    print("\nLogs")
    print("1. Default log view")
    print("2. Error log")
    print("3. Activity log")
    print("4. Error and activity logs")
    print("5. Log file paths")
    print("6. Clear error log")
    print("7. Clear activity log")
    print("8. Clear both logs")
    print("9. Rotate error log")
    print("10. Rotate activity log")
    print("11. Rotate both logs")
    print("0. Back")
    choices = {"0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11"}
    choice = prompt_choice("Choose: ", choices)
    if choice == "0":
        return 0
    clear = choice in {"6", "7", "8"}
    rotate = choice in {"9", "10", "11"}
    if clear and not confirm("This will clear selected Desktop Keeper logs. Continue?"):
        print("Cancelled.")
        return 0
    if rotate:
        prompt = "This will archive and clear selected Desktop Keeper logs. Continue?"
        if not confirm(prompt):
            print("Cancelled.")
            return 0
    args = argparse.Namespace(
        errors=choice in {"2", "4", "6", "8", "9", "11"},
        activity=choice in {"3", "4", "7", "8", "10", "11"},
        paths=choice == "5",
        clear=clear,
        rotate=rotate,
        lines=50,
    )
    return command_log(args)


def choose_notification_level(
    cancel_label: str, *, individual: bool = False
) -> str | None:
    current_level = load_notification_level()
    print("\nNotifications")
    print(f"Current level: {current_level}")
    print("Choose whether Desktop Keeper should use watcher notifications:")
    print("Choosing a level replaces individual notification settings.")
    choices = {"0"}
    for index, (_, label) in enumerate(NOTIFICATION_LEVEL_OPTIONS, start=1):
        choice = str(index)
        choices.add(choice)
        print(f"{choice}. {label}")
    print(f"0. {cancel_label}")
    if individual:
        print("5. Individual occasions")
        print(
            "6. macOS permission status\n7. Allow macOS notifications\n8. Send test notification"
        )
        choices.update({"5", "6", "7", "8"})
    choice = prompt_choice("Choose: ", choices)
    if choice == "0":
        return None
    if individual and choice in {"5", "6", "7", "8"}:
        return {
            "5": "individual",
            "6": "os-status",
            "7": "os-authorize",
            "8": "os-test",
        }[choice]
    return NOTIFICATION_LEVEL_OPTIONS[int(choice) - 1][0]


def menu_setup() -> int:
    label = prompt_optional_label()
    notification_level = choose_notification_level("Cancel setup")
    if notification_level is None:
        print("Cancelled.")
        return 0
    prompt = (
        "This will save the current layout and start the background helper. "
        f"Notification level: {notification_level}. Continue?"
    )
    if not confirm(prompt):
        print("Cancelled.")
        return 0
    args = setup_args(label)
    args.notification_level = notification_level
    return command_setup(args)


def menu_notifications() -> int:
    notification_level = choose_notification_level("Back", individual=True)
    if notification_level is None:
        return 0
    if notification_level.startswith("os-"):
        return command_notifications(
            argparse.Namespace(level=None, helper_action=notification_level[3:])
        )
    if notification_level == "individual":
        command_notifications(argparse.Namespace(level=None))
        for index, (_, label) in enumerate(NOTIFICATION_EVENTS.values(), 1):
            print(f"{index}. {label}")
        print("0. Back")
        choice = prompt_choice(
            "Choose: ", {str(i) for i in range(len(NOTIFICATION_EVENTS) + 1)}
        )
        if choice == "0":
            return 0
        event = tuple(NOTIFICATION_EVENTS)[int(choice) - 1]
        print("1. On\n2. Off\n3. Use preset\n0. Back")
        choice = prompt_choice("Choose: ", {"0", "1", "2", "3"})
        if choice == "0":
            return 0
        mode = {"1": "on", "2": "off", "3": "default"}[choice]
        return command_notifications(
            argparse.Namespace(level=None, event=event, mode=mode)
        )
    return command_notifications(argparse.Namespace(level=notification_level))


def menu_background_agent() -> int:
    print("\nBackground helper")
    print("1. Start or update")
    print("2. Stop")
    print("3. Restart")
    print("0. Back")
    choice = prompt_choice("Choose: ", {"0", "1", "2", "3"})
    if choice == "0":
        return 0
    if choice == "1":
        if not confirm(
            "This will install or update and start the background helper. Continue?"
        ):
            print("Cancelled.")
            return 0
        return command_start(timing_args())
    if choice == "2":
        if not confirm("This will stop the background helper. Continue?"):
            print("Cancelled.")
            return 0
        return command_stop(empty_args())
    if not confirm("This will restart the background helper. Continue?"):
        print("Cancelled.")
        return 0
    return command_restart(timing_args())


def menu_layouts() -> int:
    while True:
        print("\nLayouts")
        print("1. Save current layout")
        print("2. List saved layouts")
        print("3. Delete saved layout")
        print("4. Restore layout")
        print("5. Rename saved layout")
        print("0. Back")
        choice = prompt_choice("Choose: ", {"0", "1", "2", "3", "4", "5"})
        if choice == "0":
            return 0
        if choice == "1":
            label = prompt_optional_label()
            if confirm(
                "This will save or update the layout for this display setup. Continue?"
            ):
                result = command_save(label_args(label))
            else:
                print("Cancelled.")
                result = 0
        elif choice == "2":
            result = command_list(empty_args())
        elif choice == "3":
            result = menu_delete()
        elif choice == "4":
            result = menu_restore()
        else:
            result = menu_rename()
        if result:
            return int(result)


def command_menu() -> int:
    last_rc = 0
    try:
        while True:
            print(f"\n{APP_NAME} v{APP_VERSION}")
            print("1. Status")
            print("2. Setup")
            print("3. Layouts")
            print("4. Logs")
            print("5. Doctor")
            print("6. Background helper")
            print("7. Foreground watch")
            print("8. Uninstall")
            print("9. Notifications")
            print("0. Quit")
            choice = prompt_choice("Choose: ", {str(i) for i in range(10)})
            try:
                if choice == "0":
                    return last_rc
                if choice == "1":
                    last_rc = int(command_status(empty_args()))
                elif choice == "2":
                    last_rc = int(menu_setup())
                elif choice == "3":
                    last_rc = int(menu_layouts())
                elif choice == "4":
                    last_rc = int(menu_logs())
                elif choice == "5":
                    last_rc = int(command_doctor(empty_args()))
                elif choice == "6":
                    last_rc = int(menu_background_agent())
                elif choice == "7":
                    print("Foreground watch runs until you press Ctrl-C.")
                    if confirm("Start foreground watch?"):
                        last_rc = int(
                            command_watch(
                                argparse.Namespace(
                                    interval=DEFAULT_INTERVAL,
                                    restore_delay=DEFAULT_RESTORE_DELAY,
                                    save_delay=DEFAULT_SAVE_DELAY,
                                )
                            )
                        )
                    else:
                        print("Cancelled.")
                        last_rc = 0
                elif choice == "8":
                    if confirm_uninstall():
                        last_rc = int(command_uninstall(empty_args()))
                    else:
                        print("Cancelled.")
                        last_rc = 0
                elif choice == "9":
                    last_rc = int(menu_notifications())
            except KeeperError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                last_rc = 1
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled.")
        return 130


def should_show_menu(argv: List[str]) -> bool:
    return not argv and sys.stdin.isatty() and sys.stdout.isatty()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="Desktop-Keeper.py",
        description=(
            "Keep macOS Finder desktop icon positions saved and restored per display setup."
        ),
        epilog=(
            "Run without arguments in an interactive terminal to open the optional text menu."
        ),
    )
    sub = parser.add_subparsers(dest="command")

    setup = add_command(
        sub,
        "setup",
        "Save the current layout, configure the current setup, and start the helper.",
        command_setup,
        timing_args=True,
    )
    setup.add_argument("--label", help="Optional label for the current display setup.")

    for name, help_text, func in [
        (
            "status",
            "Show version, display, agent health/timing, helper path, and notifications.",
            command_status,
        ),
        (
            "doctor",
            "Check permissions, paths, LaunchAgent, saved layouts, and logs.",
            command_doctor,
        ),
    ]:
        add_command(sub, name, help_text, func)

    log = add_command(sub, "log", "Show activity and error logs.", command_log)
    log.add_argument(
        "--errors", action="store_true", help="Include watch.err.log output."
    )
    log.add_argument(
        "--activity", action="store_true", help="Include watch.log output."
    )
    log_action = log.add_mutually_exclusive_group()
    log_action.add_argument(
        "--paths", action="store_true", help="Show log file paths only."
    )
    log_action.add_argument(
        "--clear",
        action="store_true",
        help="Clear selected logs instead of showing them.",
    )
    log_action.add_argument(
        "--rotate",
        action="store_true",
        help="Archive and clear selected logs instead of showing them.",
    )
    log.add_argument(
        "--lines",
        type=positive_int,
        default=50,
        help="Number of lines to show. Default: 50.",
    )

    notifications = add_command(
        sub,
        "notifications",
        "Show or change the watcher notification level.",
        command_notifications,
    )
    notifications.add_argument(
        "level",
        nargs="?",
        choices=NOTIFICATION_LEVELS,
        help="New level: off, errors, important, or all. Omit to show the current level.",
    )
    notifications.add_argument(
        "--event",
        choices=tuple(NOTIFICATION_EVENTS),
        help="Inspect or change one occasion independently.",
    )
    notifications.add_argument(
        "--mode",
        choices=("on", "off", "default"),
        help="Override the chosen event, or use its preset. Requires --event.",
    )

    notifications.add_argument(
        "--os",
        dest="helper_action",
        choices=("authorize", "status", "test"),
        help="Authorize, inspect macOS permission, or send a harmless test; separate from event settings.",
    )

    add_command(sub, "list", "List saved display profiles.", command_list)

    save = add_command(
        sub,
        "save",
        "Manually save current desktop positions for the current display setup.",
        command_save,
    )
    save.add_argument("--label", help="Optional human-readable profile label.")

    delete = add_command(
        sub,
        "delete",
        "Delete one saved layout without changing Desktop items.",
        command_delete,
    )
    delete_selector = delete.add_mutually_exclusive_group(required=True)
    delete_selector.add_argument(
        "--fingerprint",
        help="Delete the saved layout with this fingerprint.",
    )
    delete_selector.add_argument(
        "--current",
        action="store_true",
        help="Delete the saved layout for the current display setup.",
    )
    delete.add_argument(
        "--yes",
        action="store_true",
        help="Confirm deletion without an interactive prompt.",
    )

    restore = add_command(
        sub,
        "restore",
        "Manually restore positions for the current display setup.",
        command_restore,
    )
    restore.add_argument(
        "--fingerprint",
        help="Restore a specific saved fingerprint instead of the current display fingerprint.",
    )
    restore.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would be restored without changing Finder icon positions.",
    )

    for name, help_text, func, timing_args in [
        (
            "watch",
            "Run the helper in the foreground; saves a missing baseline if needed.",
            command_watch,
            True,
        ),
        (
            "start",
            "Install/update and start the background LaunchAgent.",
            command_start,
            True,
        ),
        ("stop", "Stop the background LaunchAgent.", command_stop, False),
        ("restart", "Restart the background LaunchAgent.", command_restart, True),
        (
            "uninstall",
            "Stop and remove the LaunchAgent, saved layouts, notification settings, and logs.",
            command_uninstall,
            False,
        ),
    ]:
        command_parser = add_command(
            sub, name, help_text, func, timing_args=timing_args
        )
        if name == "watch":
            command_parser.set_defaults(
                interval=DEFAULT_INTERVAL,
                restore_delay=DEFAULT_RESTORE_DELAY,
                save_delay=DEFAULT_SAVE_DELAY,
            )

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    if sys.version_info < MIN_PYTHON:
        print("Desktop-Keeper requires Python 3.9 or later.", file=sys.stderr)
        return 1
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if should_show_menu(argv):
        return command_menu()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help(sys.stderr)
        return 2
    try:
        return int(args.func(args))
    except KeeperError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
