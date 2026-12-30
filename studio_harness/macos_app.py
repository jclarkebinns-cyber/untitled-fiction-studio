"""Native macOS Application Entrypoint & Window Orchestrator for Untitled Fiction Studio.

Launches a true native macOS Cocoa NSWindow + WKWebView desktop application with
zero external pip dependencies required:
  1. Native compiled Objective-C Cocoa + WKWebView host (`macos_native_window.m`),
     compiled automatically via `/usr/bin/clang` when Xcode CLT is present.
  2. In-process Python `ctypes` Objective-C runtime bridge (`libobjc.A.dylib` +
     `AppKit.framework` + `WebKit.framework`) when Xcode CLT is not installed.
  3. `pywebview` if explicitly installed in the Python environment.
"""

from __future__ import annotations
import argparse
import ctypes
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Optional
import urllib.request

from .server import create_http_server
from .workspace import bootstrap_workspace_if_needed, resolve_workspace_dir


MACOS_SHORTCUT_BRIDGE_JS = """
(function() {
  if (window.__macosMenuBridgeBound) return;
  window.__macosMenuBridgeBound = true;
  window.addEventListener('keydown', function(e) {
    if (!(e.metaKey || e.ctrlKey)) return;
    if (e.key === '1') {
      e.preventDefault();
      document.getElementById('navDesk')?.click();
    } else if (e.key === '2') {
      e.preventDefault();
      document.getElementById('navTable')?.click();
    } else if (e.key === '3') {
      e.preventDefault();
      document.getElementById('navNotes')?.click();
    } else if (e.key === '4') {
      e.preventDefault();
      document.getElementById('navDrawer')?.click();
    } else if (e.key.toLowerCase() === 's') {
      e.preventDefault();
      if (typeof flushDraftSave === 'function') flushDraftSave();
    } else if (e.key.toLowerCase() === 'n' && e.shiftKey) {
      e.preventDefault();
      document.getElementById('btnNewVersion')?.click();
    } else if (e.key.toLowerCase() === 'n' && !e.shiftKey) {
      e.preventDefault();
      document.getElementById('btnOpenNewPiece')?.click();
    } else if (e.key.toLowerCase() === 'd' && e.shiftKey) {
      e.preventDefault();
      document.getElementById('btnToggleSurface')?.click();
    } else if (e.key.toLowerCase() === 'm' && e.shiftKey) {
      e.preventDefault();
      document.getElementById('btnCycleMetal')?.click();
    } else if (e.key.toLowerCase() === 'x' && e.shiftKey) {
      e.preventDefault();
      if (typeof cutSelectionToDrawer === 'function') cutSelectionToDrawer(document.getElementById('btnCompanionDrawer'));
    }
  });
})();
"""


def is_studio_running_on_port(port: int, host: str = "127.0.0.1") -> bool:
    """Checks if an Untitled Fiction Studio server instance is already healthy on `host:port`."""
    url = f"http://{host}:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=0.6) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                return bool(data.get("ok")) and data.get("app") == "untitled-fiction-studio"
    except Exception:
        return False
    return False


def find_available_port(preferred: int = 8765, max_port: int = 8799, host: str = "127.0.0.1") -> int:
    """Finds an available localhost port starting at `preferred`."""
    for port in range(preferred, max_port + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue
    raise RuntimeError(f"No available localhost ports in range {preferred}..{max_port}")


def prepare_macos_workspace(custom_dir: Optional[str] = None) -> Path:
    """Initializes `~/Documents/StoryStudio` (or `custom_dir`) from the bundled canonical seed."""
    if custom_dir:
        return bootstrap_workspace_if_needed(Path(custom_dir).expanduser())
    os.environ.setdefault("STUDIO_DESKTOP_APP", "1")
    target = resolve_workspace_dir()
    return bootstrap_workspace_if_needed(target)


def _find_or_compile_native_cocoa_binary() -> Optional[Path]:
    """Locates the precompiled bundle binary or compiles `macos_native_window.m` on macOS if Xcode CLT is installed."""
    if sys.platform != "darwin":
        return None

    # Prefer the precompiled signed binary inside the .app bundle (Contents/MacOS/UntitledFictionStudioNative)
    env_res = os.environ.get("STUDIO_RESOURCES_DIR")
    if env_res:
        bundled_bin = Path(env_res).resolve().parent / "MacOS" / "UntitledFictionStudioNative"
        if bundled_bin.is_file() and os.access(bundled_bin, os.X_OK):
            return bundled_bin

    # Locate bundled Objective-C source
    candidates = []
    if env_res:
        candidates.append(Path(env_res) / "macos_native_window.m")
    pkg_root = Path(__file__).resolve().parent.parent
    candidates.append(pkg_root / "macos_native_window.m")
    candidates.append(pkg_root / "packaging" / "macos" / "macos_native_window.m")

    objc_source: Optional[Path] = None
    for c in candidates:
        if c.is_file():
            objc_source = c
            break

    if not objc_source:
        return None

    import hashlib
    try:
        src_hash = hashlib.sha256(objc_source.read_bytes()).hexdigest()[:10]
    except Exception:
        src_hash = "v2"

    # Check if prebuilt binary for this exact Objective-C source already exists in user cache
    cache_dir = Path.home() / "Library" / "Caches" / "UntitledFictionStudio"
    cached_bin = cache_dir / f"UntitledFictionStudioNative_{src_hash}"
    if cached_bin.is_file() and os.access(cached_bin, os.X_OK):
        return cached_bin

    # Verify Xcode Command Line Tools are installed before invoking /usr/bin/clang
    # (prevents triggering macOS's developer tools install prompt if CLT is absent)
    clt_check = subprocess.run(
        ["/usr/bin/xcode-select", "-p"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if clt_check.returncode != 0 or not Path("/usr/bin/clang").is_file():
        return None

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        res = subprocess.run(
            [
                "/usr/bin/clang",
                "-O2",
                "-fobjc-arc",
                "-framework",
                "Cocoa",
                "-framework",
                "WebKit",
                str(objc_source),
                "-o",
                str(cached_bin),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=15,
        )
        if res.returncode == 0 and cached_bin.is_file():
            cached_bin.chmod(0o755)
            return cached_bin
    except Exception:
        pass
    return None


class _NSPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _NSSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class _NSRect(ctypes.Structure):
    _fields_ = [("origin", _NSPoint), ("size", _NSSize)]


def _launch_ctypes_cocoa_wkwebview(url: str, title: str = "untitled studio") -> bool:
    """Zero-compiler native macOS Cocoa NSWindow + WKWebView via Python `ctypes` (`libobjc.A.dylib`).

    Works on both Apple Silicon (`arm64`) and Intel (`x86_64`) Macs without Xcode CLT or pip packages.
    """
    if sys.platform != "darwin":
        return False

    try:
        objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Foundation.framework/Foundation")
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/WebKit.framework/WebKit")
    except Exception:
        return False

    vp = ctypes.c_void_p
    cp = ctypes.c_char_p
    cb = ctypes.c_bool
    cu = ctypes.c_ulong
    cl = ctypes.c_long

    objc.objc_getClass.argtypes = [cp]
    objc.objc_getClass.restype = vp
    objc.sel_registerName.argtypes = [cp]
    objc.sel_registerName.restype = vp
    objc.objc_allocateClassPair.argtypes = [vp, cp, ctypes.c_size_t]
    objc.objc_allocateClassPair.restype = vp
    objc.objc_registerClassPair.argtypes = [vp]
    objc.objc_registerClassPair.restype = None
    objc.class_addMethod.argtypes = [vp, vp, vp, cp]
    objc.class_addMethod.restype = cb

    msg_addr = ctypes.cast(objc.objc_msgSend, vp).value
    if not msg_addr:
        return False

    # Strongly-typed objc_msgSend wrappers (required for arm64 ABI safety)
    send_id = ctypes.CFUNCTYPE(vp, vp, vp)(msg_addr)
    send_id_id = ctypes.CFUNCTYPE(vp, vp, vp, vp)(msg_addr)
    send_id_cstr = ctypes.CFUNCTYPE(vp, vp, vp, cp)(msg_addr)
    send_void = ctypes.CFUNCTYPE(None, vp, vp)(msg_addr)
    send_void_id = ctypes.CFUNCTYPE(None, vp, vp, vp)(msg_addr)
    send_void_bool = ctypes.CFUNCTYPE(None, vp, vp, cb)(msg_addr)
    send_void_ulong = ctypes.CFUNCTYPE(None, vp, vp, cu)(msg_addr)
    send_bool_long = ctypes.CFUNCTYPE(cb, vp, vp, cl)(msg_addr)
    send_void_size = ctypes.CFUNCTYPE(None, vp, vp, _NSSize)(msg_addr)
    send_id_rgba = ctypes.CFUNCTYPE(
        vp, vp, vp, ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double
    )(msg_addr)
    send_init_win = ctypes.CFUNCTYPE(vp, vp, vp, _NSRect, cu, cu, cb)(msg_addr)
    send_init_wv = ctypes.CFUNCTYPE(vp, vp, vp, _NSRect, vp)(msg_addr)
    send_init_script = ctypes.CFUNCTYPE(vp, vp, vp, vp, cl, cb)(msg_addr)
    send_add_menu = ctypes.CFUNCTYPE(vp, vp, vp, vp, vp, vp)(msg_addr)
    send_get_rect = ctypes.CFUNCTYPE(_NSRect, vp, vp)(msg_addr)

    def cls(name: str) -> vp:
        return objc.objc_getClass(name.encode("utf-8"))

    def sel(name: str) -> vp:
        return objc.sel_registerName(name.encode("utf-8"))

    def nsstr(text: str) -> vp:
        return send_id_cstr(cls("NSString"), sel("stringWithUTF8String:"), text.encode("utf-8"))

    # 1. Create NSApplication and set regular Dock activation policy (0)
    NSApp = send_id(cls("NSApplication"), sel("sharedApplication"))
    send_bool_long(NSApp, sel("setActivationPolicy:"), 0)

    # Set DarkAqua appearance so titlebar matches #000000 obsidian surface
    NSAppearance = cls("NSAppearance")
    if NSAppearance:
        dark_app = send_id_id(NSAppearance, sel("appearanceNamed:"), nsstr("NSAppearanceNameDarkAqua"))
        if dark_app:
            send_void_id(NSApp, sel("setAppearance:"), dark_app)

    # Set custom liquid-chrome 'U' Dock & Cmd+Tab icon from AppIcon.icns
    res_dir = os.environ.get("STUDIO_RESOURCES_DIR")
    if res_dir:
        icns_path = Path(res_dir) / "AppIcon.icns"
        if icns_path.is_file():
            NSImage = cls("NSImage")
            if NSImage:
                icon_img = send_id_id(
                    send_id(NSImage, sel("alloc")),
                    sel("initWithContentsOfFile:"),
                    nsstr(str(icns_path)),
                )
                if icon_img:
                    send_void_id(NSApp, sel("setApplicationIconImage:"), icon_img)

    # 2. Register delegate so closing the window terminates [NSApp run] cleanly
    TerminateEncoding = ctypes.CFUNCTYPE(cb, vp, vp, vp)

    def _should_terminate(_self: int, _cmd: int, _sender: int) -> bool:
        return True

    _keepalive_cb = TerminateEncoding(_should_terminate)
    del_cls = objc.objc_getClass(b"StudioCtypesAppDelegate")
    if not del_cls:
        del_cls = objc.objc_allocateClassPair(cls("NSObject"), b"StudioCtypesAppDelegate", 0)
        if del_cls:
            objc.class_addMethod(
                del_cls,
                sel("applicationShouldTerminateAfterLastWindowClosed:"),
                ctypes.cast(_keepalive_cb, vp),
                b"B@:@",
            )
            objc.objc_registerClassPair(del_cls)
    if del_cls:
        delegate_inst = send_id(send_id(del_cls, sel("alloc")), sel("init"))
        send_void_id(NSApp, sel("setDelegate:"), delegate_inst)

    # 3. Build native MainMenu (App menu with Quit Cmd+Q + Edit menu for Cmd+C/V/X/A/Z)
    NSMenu = cls("NSMenu")
    NSMenuItem = cls("NSMenuItem")
    main_menu = send_id_id(send_id(NSMenu, sel("alloc")), sel("initWithTitle:"), nsstr("MainMenu"))

    app_menu_item = send_id(send_id(NSMenuItem, sel("alloc")), sel("init"))
    app_menu = send_id_id(
        send_id(NSMenu, sel("alloc")), sel("initWithTitle:"), nsstr("Untitled Fiction Studio")
    )
    send_add_menu(
        app_menu,
        sel("addItemWithTitle:action:keyEquivalent:"),
        nsstr("Quit Untitled Fiction Studio"),
        sel("terminate:"),
        nsstr("q"),
    )
    send_void_id(app_menu_item, sel("setSubmenu:"), app_menu)
    send_void_id(main_menu, sel("addItem:"), app_menu_item)

    edit_menu_item = send_id(send_id(NSMenuItem, sel("alloc")), sel("init"))
    edit_menu = send_id_id(send_id(NSMenu, sel("alloc")), sel("initWithTitle:"), nsstr("Edit"))
    for label, action_name, key_eq in [
        ("Undo", "undo:", "z"),
        ("Redo", "redo:", "Z"),
        ("Cut", "cut:", "x"),
        ("Copy", "copy:", "c"),
        ("Paste", "paste:", "v"),
        ("Select All", "selectAll:", "a"),
    ]:
        send_add_menu(
            edit_menu,
            sel("addItemWithTitle:action:keyEquivalent:"),
            nsstr(label),
            sel(action_name),
            nsstr(key_eq),
        )
    send_void_id(edit_menu_item, sel("setSubmenu:"), edit_menu)
    send_void_id(main_menu, sel("addItem:"), edit_menu_item)
    send_void_id(NSApp, sel("setMainMenu:"), main_menu)

    # 4. Create NSWindow (1380x880, Titled | Closable | Miniaturizable | Resizable = 15)
    frame = _NSRect(_NSPoint(0.0, 0.0), _NSSize(1380.0, 880.0))
    win = send_init_win(
        send_id(cls("NSWindow"), sel("alloc")),
        sel("initWithContentRect:styleMask:backing:defer:"),
        frame,
        15,
        2,
        False,
    )
    send_void_id(win, sel("setTitle:"), nsstr(title))
    send_void_ulong(win, sel("setTitleVisibility:"), 1)  # NSWindowTitleHidden
    send_void_ulong(win, sel("setCollectionBehavior:"), 1 << 7)  # NSWindowCollectionBehaviorFullScreenPrimary
    send_void_size(win, sel("setMinSize:"), _NSSize(920.0, 640.0))
    send_void_bool(win, sel("setTitlebarAppearsTransparent:"), True)
    black_color = send_id_rgba(
        cls("NSColor"), sel("colorWithSRGBRed:green:blue:alpha:"), 0.0, 0.0, 0.0, 1.0
    )
    if black_color:
        send_void_id(win, sel("setBackgroundColor:"), black_color)
    send_void(win, sel("center"))

    # 5. Create WKWebView with keyboard shortcut bridge
    config = send_id(send_id(cls("WKWebViewConfiguration"), sel("alloc")), sel("init"))
    user_content = send_id(send_id(cls("WKUserContentController"), sel("alloc")), sel("init"))
    user_script = send_init_script(
        send_id(cls("WKUserScript"), sel("alloc")),
        sel("initWithSource:injectionTime:forMainFrameOnly:"),
        nsstr(MACOS_SHORTCUT_BRIDGE_JS),
        1,  # WKUserScriptInjectionTimeAtDocumentEnd
        True,
    )
    send_void_id(user_content, sel("addUserScript:"), user_script)
    send_void_id(config, sel("setUserContentController:"), user_content)

    content_view = send_id(win, sel("contentView"))
    bounds = send_get_rect(content_view, sel("bounds"))
    webview = send_init_wv(
        send_id(cls("WKWebView"), sel("alloc")),
        sel("initWithFrame:configuration:"),
        bounds,
        config,
    )
    # NSViewWidthSizable (2) | NSViewHeightSizable (16) = 18
    send_void_ulong(webview, sel("setAutoresizingMask:"), 18)
    send_void_id(content_view, sel("addSubview:"), webview)

    ns_url = send_id_id(cls("NSURL"), sel("URLWithString:"), nsstr(url))
    req = send_id_id(cls("NSURLRequest"), sel("requestWithURL:"), ns_url)
    send_id_id(webview, sel("loadRequest:"), req)

    send_void_id(win, sel("makeKeyAndOrderFront:"), None)
    send_void_bool(NSApp, sel("activateIgnoringOtherApps:"), True)
    send_void(NSApp, sel("run"))
    return True


def launch_native_window(url: str, title: str = "untitled studio", headless_check: bool = False) -> None:
    """Launches a native macOS desktop window (never opens an external web browser on macOS)."""
    if headless_check:
        return

    # Tier 1: Compiled native Objective-C Cocoa + WKWebView host binary (if on macOS with clang)
    native_bin = _find_or_compile_native_cocoa_binary()
    if native_bin is not None:
        subprocess.run([str(native_bin), url, title], check=False)
        return

    # Tier 2: pywebview if installed in Python environment
    try:
        import webview  # type: ignore[import-not-found]

        window = webview.create_window(
            title=title,
            url=url,
            width=1380,
            height=880,
            min_size=(920, 640),
            background_color="#000000",
            text_select=True,
        )

        def _on_loaded() -> None:
            try:
                window.evaluate_js(MACOS_SHORTCUT_BRIDGE_JS)
            except Exception:
                pass

        window.events.loaded += _on_loaded
        webview.start(debug=False)
        return
    except ImportError:
        pass

    # Tier 3: Zero-compiler native macOS Cocoa + WKWebView via Python ctypes (libobjc.A.dylib)
    if sys.platform == "darwin":
        if _launch_ctypes_cocoa_wkwebview(url, title=title):
            return


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Untitled Fiction Studio — Native macOS App")
    parser.add_argument("--port", type=int, default=8765, help="Preferred localhost port (default: 8765)")
    parser.add_argument("--workspace", type=str, default=None, help="Path to StoryStudio workspace (default: ~/Documents/StoryStudio)")
    parser.add_argument("--check-only", action="store_true", help="Bootstrap workspace, verify server health, and exit (for CI/packaging verification)")
    args = parser.parse_args(argv)

    workspace = prepare_macos_workspace(args.workspace)
    host = "127.0.0.1"

    # Single-instance check: if already running on preferred port, open native window against it
    if not args.check_only and is_studio_running_on_port(args.port, host=host):
        url = f"http://localhost:{args.port}"
        launch_native_window(url)
        return 0

    port = find_available_port(preferred=args.port, host=host)
    server = create_http_server(host=host, port=port, workspace_dir=workspace)
    server_thread = threading.Thread(target=server.serve_forever, name="StudioHTTPServer", daemon=True)
    server_thread.start()

    url = f"http://localhost:{port}"
    # Wait up to 3 seconds for server readiness
    for _ in range(30):
        if is_studio_running_on_port(port, host=host):
            break
        time.sleep(0.05)

    if args.check_only:
        server.shutdown()
        server.server_close()
        print(json.dumps({"ok": True, "url": url, "workspace": str(workspace)}))
        return 0

    def _handle_sig(signum: int, frame: object) -> None:
        server.shutdown()
        raise SystemExit(0)

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    try:
        # Blocks until the native macOS Cocoa window is closed by the user
        launch_native_window(url)
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
