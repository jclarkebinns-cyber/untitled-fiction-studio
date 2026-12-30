// =============================================================================
// Untitled Fiction Studio — Native macOS Cocoa + WKWebView Application Host
// Compiles cleanly on any macOS system with:
//   clang -O2 -fobjc-arc -framework Cocoa -framework WebKit macos_native_window.m -o UntitledFictionStudioNative
// =============================================================================

#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

static NSString *const kShortcutBridgeJS =
    @"(function() {"
    @"  if (window.__macosMenuBridgeBound) return;"
    @"  window.__macosMenuBridgeBound = true;"
    @"  window.addEventListener('keydown', function(e) {"
    @"    if (!(e.metaKey || e.ctrlKey)) return;"
    @"    if (e.key === '1') { e.preventDefault(); document.getElementById('navDesk')?.click(); }"
    @"    else if (e.key === '2') { e.preventDefault(); document.getElementById('navTable')?.click(); }"
    @"    else if (e.key === '3') { e.preventDefault(); document.getElementById('navNotes')?.click(); }"
    @"    else if (e.key === '4') { e.preventDefault(); document.getElementById('navDrawer')?.click(); }"
    @"    else if (e.key.toLowerCase() === 's') { e.preventDefault(); if (typeof flushDraftSave === 'function') flushDraftSave(); }"
    @"    else if (e.key.toLowerCase() === 'n' && e.shiftKey) { e.preventDefault(); document.getElementById('btnNewVersion')?.click(); }"
    @"    else if (e.key.toLowerCase() === 'n' && !e.shiftKey) { e.preventDefault(); document.getElementById('btnOpenNewPiece')?.click(); }"
    @"    else if (e.key.toLowerCase() === 'd' && e.shiftKey) { e.preventDefault(); document.getElementById('btnToggleSurface')?.click(); }"
    @"    else if (e.key.toLowerCase() === 'm' && e.shiftKey) { e.preventDefault(); document.getElementById('btnCycleMetal')?.click(); }"
    @"  });"
    @"})();";

@interface StudioAppDelegate : NSObject <NSApplicationDelegate, NSWindowDelegate, WKUIDelegate, WKNavigationDelegate>
@property (nonatomic, strong) NSWindow *window;
@property (nonatomic, strong) WKWebView *webView;
@property (nonatomic, copy) NSString *targetURL;
@property (nonatomic, copy) NSString *windowTitle;
@end

@implementation StudioAppDelegate

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    if (@available(macOS 10.14, *)) {
        [NSApp setAppearance:[NSAppearance appearanceNamed:NSAppearanceNameDarkAqua]];
    }

    NSString *resDir = [[[NSProcessInfo processInfo] environment] objectForKey:@"STUDIO_RESOURCES_DIR"];
    if (resDir) {
        NSString *iconPath = [resDir stringByAppendingPathComponent:@"AppIcon.icns"];
        NSImage *iconImg = [[NSImage alloc] initWithContentsOfFile:iconPath];
        if (iconImg) {
            [NSApp setApplicationIconImage:iconImg];
        }
    }

    [self setupMenuBar];

    NSRect frame = NSMakeRect(0, 0, 1380, 880);
    NSUInteger styleMask = NSWindowStyleMaskTitled |
                           NSWindowStyleMaskClosable |
                           NSWindowStyleMaskMiniaturizable |
                           NSWindowStyleMaskResizable;

    self.window = [[NSWindow alloc] initWithContentRect:frame
                                              styleMask:styleMask
                                                backing:NSBackingStoreBuffered
                                                  defer:NO];
    [self.window setTitle:self.windowTitle ?: @"untitled studio"];
    [self.window setTitleVisibility:NSWindowTitleHidden];
    [self.window setMinSize:NSMakeSize(920, 640)];
    [self.window setBackgroundColor:[NSColor colorWithSRGBRed:0.0 green:0.0 blue:0.0 alpha:1.0]];
    [self.window setTitlebarAppearsTransparent:YES];
    [self.window setCollectionBehavior:NSWindowCollectionBehaviorFullScreenPrimary];
    [self.window setDelegate:self];
    [self.window center];

    WKWebViewConfiguration *config = [[WKWebViewConfiguration alloc] init];
    WKUserContentController *userContent = [[WKUserContentController alloc] init];
    WKUserScript *bridgeScript = [[WKUserScript alloc] initWithSource:kShortcutBridgeJS
                                                        injectionTime:WKUserScriptInjectionTimeAtDocumentEnd
                                                     forMainFrameOnly:YES];
    [userContent addUserScript:bridgeScript];
    config.userContentController = userContent;

    NSView *contentView = [self.window contentView];
    self.webView = [[WKWebView alloc] initWithFrame:[contentView bounds]
                                      configuration:config];
    [self.webView setUIDelegate:self];
    [self.webView setNavigationDelegate:self];

    // Prevent white flash prior to obsidian CSS paint
    @try {
        [self.webView setValue:@(NO) forKey:@"drawsBackground"];
    } @catch (NSException *exception) {
    }

    [contentView addSubview:self.webView];

    // Pin WKWebView to window.contentLayoutGuide so macOS titlebar, notch, and
    // Full Screen menu bar container never overlap or clip the top of the page.
    id layoutGuide = [self.window contentLayoutGuide];
    if (layoutGuide && [layoutGuide respondsToSelector:@selector(topAnchor)]) {
        [self.webView setTranslatesAutoresizingMaskIntoConstraints:NO];
        [NSLayoutConstraint activateConstraints:@[
            [[self.webView topAnchor] constraintEqualToAnchor:[layoutGuide topAnchor]],
            [[self.webView bottomAnchor] constraintEqualToAnchor:[contentView bottomAnchor]],
            [[self.webView leadingAnchor] constraintEqualToAnchor:[contentView leadingAnchor]],
            [[self.webView trailingAnchor] constraintEqualToAnchor:[contentView trailingAnchor]],
        ]];
    } else {
        [self.webView setAutoresizingMask:(NSViewWidthSizable | NSViewHeightSizable)];
    }

    NSURL *url = [NSURL URLWithString:self.targetURL];
    if (url) {
        NSURLRequest *request = [NSURLRequest requestWithURL:url
                                                 cachePolicy:NSURLRequestReloadIgnoringLocalCacheData
                                             timeoutInterval:30.0];
        [self.webView loadRequest:request];
    }

    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

- (void)windowDidEnterFullScreen:(NSNotification *)notification {
    [self evalJS:@"document.documentElement.classList.add('macos-fullscreen'); window.scrollTo(0, 0); window.dispatchEvent(new Event('resize'));"];
}

- (void)windowDidExitFullScreen:(NSNotification *)notification {
    [self evalJS:@"document.documentElement.classList.remove('macos-fullscreen'); window.scrollTo(0, 0); window.dispatchEvent(new Event('resize'));"];
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)sender {
    return YES;
}

- (void)evalJS:(NSString *)js {
    if (self.webView) {
        [self.webView evaluateJavaScript:js completionHandler:nil];
    }
}

- (void)newPieceAction:(id)sender {
    [self evalJS:@"document.getElementById('btnOpenNewPiece')?.click();"];
}

- (void)newVersionAction:(id)sender {
    [self evalJS:@"document.getElementById('btnNewVersion')?.click();"];
}

- (void)saveDraftAction:(id)sender {
    [self evalJS:@"if (typeof flushDraftSave === 'function') flushDraftSave();"];
}

- (void)viewDeskAction:(id)sender {
    [self evalJS:@"document.getElementById('navDesk')?.click();"];
}

- (void)viewTableAction:(id)sender {
    [self evalJS:@"document.getElementById('navTable')?.click();"];
}

- (void)viewNotesAction:(id)sender {
    [self evalJS:@"document.getElementById('navNotes')?.click();"];
}

- (void)viewDrawerAction:(id)sender {
    [self evalJS:@"document.getElementById('navDrawer')?.click();"];
}

- (void)putOnTableAction:(id)sender {
    [self evalJS:@"document.getElementById('btnPutOnTable')?.click();"];
}

- (void)toggleSurfaceAction:(id)sender {
    [self evalJS:@"document.getElementById('btnToggleSurface')?.click();"];
}

- (void)cycleMetalAction:(id)sender {
    [self evalJS:@"document.getElementById('btnCycleMetal')?.click();"];
}

- (void)setupMenuBar {
    NSMenu *mainMenu = [[NSMenu alloc] initWithTitle:@"MainMenu"];

    // 1. Application Menu
    NSMenuItem *appMenuItem = [[NSMenuItem alloc] initWithTitle:@"" action:nil keyEquivalent:@""];
    NSMenu *appMenu = [[NSMenu alloc] initWithTitle:@"Untitled Fiction Studio"];
    [appMenu addItemWithTitle:@"About Untitled Fiction Studio" action:@selector(orderFrontStandardAboutPanel:) keyEquivalent:@""];
    [appMenu addItem:[NSMenuItem separatorItem]];
    [appMenu addItemWithTitle:@"Hide Untitled Fiction Studio" action:@selector(hide:) keyEquivalent:@"h"];
    NSMenuItem *hideOthers = [appMenu addItemWithTitle:@"Hide Others" action:@selector(hideOtherApplications:) keyEquivalent:@"h"];
    [hideOthers setKeyEquivalentModifierMask:(NSEventModifierFlagCommand | NSEventModifierFlagOption)];
    [appMenu addItemWithTitle:@"Show All" action:@selector(unhideAllApplications:) keyEquivalent:@""];
    [appMenu addItem:[NSMenuItem separatorItem]];
    [appMenu addItemWithTitle:@"Quit Untitled Fiction Studio" action:@selector(terminate:) keyEquivalent:@"q"];
    [appMenuItem setSubmenu:appMenu];
    [mainMenu addItem:appMenuItem];

    // 2. File Menu
    NSMenuItem *fileMenuItem = [[NSMenuItem alloc] initWithTitle:@"File" action:nil keyEquivalent:@""];
    NSMenu *fileMenu = [[NSMenu alloc] initWithTitle:@"File"];
    [fileMenu addItemWithTitle:@"New Piece…" action:@selector(newPieceAction:) keyEquivalent:@"n"];
    NSMenuItem *newVerItem = [fileMenu addItemWithTitle:@"New Version" action:@selector(newVersionAction:) keyEquivalent:@"N"];
    [newVerItem setKeyEquivalentModifierMask:(NSEventModifierFlagCommand | NSEventModifierFlagShift)];
    [fileMenu addItemWithTitle:@"Save Draft" action:@selector(saveDraftAction:) keyEquivalent:@"s"];
    [fileMenu addItem:[NSMenuItem separatorItem]];
    [fileMenu addItemWithTitle:@"Close Window" action:@selector(performClose:) keyEquivalent:@"w"];
    [fileMenuItem setSubmenu:fileMenu];
    [mainMenu addItem:fileMenuItem];

    // 3. Edit Menu (Required by Cocoa Responder Chain for Cmd+C / Cmd+V / Cmd+A / Cmd+Z in WKWebView)
    NSMenuItem *editMenuItem = [[NSMenuItem alloc] initWithTitle:@"Edit" action:nil keyEquivalent:@""];
    NSMenu *editMenu = [[NSMenu alloc] initWithTitle:@"Edit"];
    [editMenu addItemWithTitle:@"Undo" action:NSSelectorFromString(@"undo:") keyEquivalent:@"z"];
    [editMenu addItemWithTitle:@"Redo" action:NSSelectorFromString(@"redo:") keyEquivalent:@"Z"];
    [editMenu addItem:[NSMenuItem separatorItem]];
    [editMenu addItemWithTitle:@"Cut" action:@selector(cut:) keyEquivalent:@"x"];
    [editMenu addItemWithTitle:@"Copy" action:@selector(copy:) keyEquivalent:@"c"];
    [editMenu addItemWithTitle:@"Paste" action:@selector(paste:) keyEquivalent:@"v"];
    [editMenu addItemWithTitle:@"Select All" action:@selector(selectAll:) keyEquivalent:@"a"];
    [editMenuItem setSubmenu:editMenu];
    [mainMenu addItem:editMenuItem];

    // 4. View Menu
    NSMenuItem *viewMenuItem = [[NSMenuItem alloc] initWithTitle:@"View" action:nil keyEquivalent:@""];
    NSMenu *viewMenu = [[NSMenu alloc] initWithTitle:@"View"];
    [viewMenu addItemWithTitle:@"The Desk" action:@selector(viewDeskAction:) keyEquivalent:@"1"];
    [viewMenu addItemWithTitle:@"Skeleton" action:@selector(viewTableAction:) keyEquivalent:@"2"];
    [viewMenu addItemWithTitle:@"Notes & History" action:@selector(viewNotesAction:) keyEquivalent:@"3"];
    [viewMenu addItemWithTitle:@"Cut & Seed Drawer" action:@selector(viewDrawerAction:) keyEquivalent:@"4"];
    [viewMenu addItem:[NSMenuItem separatorItem]];
    [viewMenu addItemWithTitle:@"Put on the Table" action:@selector(putOnTableAction:) keyEquivalent:@"\r"];
    [viewMenu addItem:[NSMenuItem separatorItem]];
    [viewMenu addItemWithTitle:@"Toggle Obsidian / Daylight" action:@selector(toggleSurfaceAction:) keyEquivalent:@"D"];
    [viewMenu addItemWithTitle:@"Cycle Precious Metal" action:@selector(cycleMetalAction:) keyEquivalent:@"M"];
    [viewMenu addItem:[NSMenuItem separatorItem]];
    NSMenuItem *fullScreenItem = [viewMenu addItemWithTitle:@"Enter Full Screen" action:@selector(toggleFullScreen:) keyEquivalent:@"f"];
    [fullScreenItem setKeyEquivalentModifierMask:(NSEventModifierFlagCommand | NSEventModifierFlagControl)];
    [viewMenuItem setSubmenu:viewMenu];
    [mainMenu addItem:viewMenuItem];

    // 5. Window Menu
    NSMenuItem *windowMenuItem = [[NSMenuItem alloc] initWithTitle:@"Window" action:nil keyEquivalent:@""];
    NSMenu *windowMenu = [[NSMenu alloc] initWithTitle:@"Window"];
    [windowMenu addItemWithTitle:@"Minimize" action:@selector(performMiniaturize:) keyEquivalent:@"m"];
    [windowMenu addItemWithTitle:@"Zoom" action:@selector(performZoom:) keyEquivalent:@""];
    [windowMenuItem setSubmenu:windowMenu];
    [mainMenu addItem:windowMenuItem];

    [NSApp setMainMenu:mainMenu];
    [NSApp setWindowsMenu:windowMenu];
}

// WKNavigationDelegate: Strictly confine WKWebView to the local studio origin.
// Any external https:// link opens in the user's system browser; all other schemes are blocked.
- (void)webView:(WKWebView *)webView
decidePolicyForNavigationAction:(WKNavigationAction *)navigationAction
decisionHandler:(void (^)(WKNavigationActionPolicy))decisionHandler {
    NSURL *reqURL = navigationAction.request.URL;
    NSURL *allowedURL = [NSURL URLWithString:self.targetURL ?: @"http://127.0.0.1:8765"];
    NSString *scheme = reqURL.scheme.lowercaseString;
    NSString *host = reqURL.host.lowercaseString;
    NSNumber *port = reqURL.port;
    NSNumber *allowedPort = allowedURL.port;

    BOOL isLocalStudio = [scheme isEqualToString:@"http"]
        && ([host isEqualToString:@"127.0.0.1"] || [host isEqualToString:@"localhost"])
        && ((port == nil && allowedPort == nil) || (port != nil && allowedPort != nil && [port isEqualToNumber:allowedPort]));

    if (isLocalStudio || [scheme isEqualToString:@"blob"] || [scheme isEqualToString:@"about"]) {
        decisionHandler(WKNavigationActionPolicyAllow);
        return;
    }

    if ([scheme isEqualToString:@"https"] && navigationAction.navigationType == WKNavigationTypeLinkActivated) {
        [[NSWorkspace sharedWorkspace] openURL:reqURL];
    }
    decisionHandler(WKNavigationActionPolicyCancel);
}

// WKUIDelegate: Route target="_blank" external https:// links to the system browser safely
- (WKWebView *)webView:(WKWebView *)webView
createWebViewWithConfiguration:(WKWebViewConfiguration *)configuration
   forNavigationAction:(WKNavigationAction *)navigationAction
        windowFeatures:(WKWindowFeatures *)windowFeatures {
    NSURL *reqURL = navigationAction.request.URL;
    if (reqURL && [reqURL.scheme.lowercaseString isEqualToString:@"https"]) {
        [[NSWorkspace sharedWorkspace] openURL:reqURL];
    }
    return nil;
}

// WKUIDelegate: Handle JS alert() and confirm() with native macOS sheets
- (void)webView:(WKWebView *)webView
runJavaScriptAlertPanelWithMessage:(NSString *)message
initiatedByFrame:(WKFrameInfo *)frame
completionHandler:(void (^)(void))completionHandler {
    NSAlert *alert = [[NSAlert alloc] init];
    [alert setMessageText:message ?: @""];
    [alert addButtonWithTitle:@"OK"];
    [alert runModal];
    completionHandler();
}

- (void)webView:(WKWebView *)webView
runJavaScriptConfirmPanelWithMessage:(NSString *)message
initiatedByFrame:(WKFrameInfo *)frame
completionHandler:(void (^)(BOOL))completionHandler {
    NSAlert *alert = [[NSAlert alloc] init];
    [alert setMessageText:message ?: @""];
    [alert addButtonWithTitle:@"OK"];
    [alert addButtonWithTitle:@"Cancel"];
    NSModalResponse response = [alert runModal];
    completionHandler(response == NSAlertFirstButtonReturn);
}

@end

int main(int argc, const char * argv[]) {
    @autoreleasepool {
        NSString *url = @"http://127.0.0.1:8765";
        NSString *title = @"untitled studio";
        if (argc > 1 && argv[1] != NULL) {
            url = [NSString stringWithUTF8String:argv[1]];
        }
        if (argc > 2 && argv[2] != NULL) {
            title = [NSString stringWithUTF8String:argv[2]];
        }

        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];

        StudioAppDelegate *delegate = [[StudioAppDelegate alloc] init];
        delegate.targetURL = url;
        delegate.windowTitle = title;
        [app setDelegate:delegate];

        [app run];
    }
    return 0;
}
