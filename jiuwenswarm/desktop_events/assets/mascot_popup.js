// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
//
// Shows the bee mascot popup: a borderless, transparent, always-on-top panel in the
// bottom-right corner of the main screen, holding a WKWebView that renders the page built
// from assets/mascot_popup.html. Run with JavaScript for Automation:
//
//   osascript -l JavaScript assets/mascot_popup.js <page.html> <width> <height> <max-seconds> \
//       <python> [<target> ...]
//
// The page reports back through its document.title: "action:<n>" runs the n-th <target>
// (one per button), "action:<n>:<values>" does so for a form's submit button with the
// ticked values, "done" closes the panel. A target is:
//   - an app bundle path, or a URL such as x-apple.systempreferences:...: opened;
//   - event:<name>[:<argument>]: fires that desktop event (its hooks and its JiuwenSwarm
//     prompt) with `<python> -m jiuwenswarm.desktop_events fire <name> <argument>`, the
//     ticked values appended to <argument> after a space;
//   - run:<command>[:<argument>]: runs `<python> -m jiuwenswarm.desktop_events <command>
//     <argument>` right away, for a command in RUNNABLE_COMMANDS only (opening a form,
//     analysing or opening the trading app for an alert's stocks, the run error alert's 要 / 不用).
// <max-seconds> is a hard
// stop in case the page never says "done". The page file is deleted as soon as it has
// loaded, so a popup that is killed early leaves nothing behind.

ObjC.import('Cocoa');
ObjC.import('WebKit');

const STYLE_NONACTIVATING_PANEL = 1 << 7;  // NSWindowStyleMaskNonactivatingPanel, borderless otherwise
const STATUS_WINDOW_LEVEL = 25;            // NSStatusWindowLevel: above normal and floating windows
const ALL_SPACES_STATIONARY_FULLSCREEN = 1 | 16 | 256;
const ANY_EVENT = 0xFFFFFFFF;              // every NSEventType mask bit in use
const MARGIN = 12;

function pumpEvents(app, seconds) {
  const until = $.NSDate.dateWithTimeIntervalSinceNow(seconds);
  let event = app.nextEventMatchingMaskUntilDateInModeDequeue(ANY_EVENT, until, $.NSDefaultRunLoopMode, true);
  while (event && !event.isNil()) {
    app.sendEvent(event);
    event = app.nextEventMatchingMaskUntilDateInModeDequeue(
      ANY_EVENT, $.NSDate.distantPast, $.NSDefaultRunLoopMode, true);
  }
}

const RUNNABLE_COMMANDS = [
  'optimise', 'stock-details', 'stock-recheck', 'stock-analyse', 'stock-trade', 'code-analyse', 'code-ignore', 'code-copy',
];

function splitTarget(target, scheme) {
  const [name, ...rest] = target.slice(scheme.length).split(':');
  return [name, rest.join(':')];
}

function runTarget(target, python, values) {
  if (!target) return;
  if (target.startsWith('event:')) {
    if (!python) return;
    const [name, argument] = splitTarget(target, 'event:');
    const args = ['-m', 'jiuwenswarm.desktop_events', 'fire', name];
    const full = [argument, values].filter((part) => part).join(' ');
    if (full) args.push(full);
    $.NSTask.launchedTaskWithLaunchPathArguments(python, $(args));
    return;
  }
  if (target.startsWith('run:')) {
    const [command, argument] = splitTarget(target, 'run:');
    if (!python || !RUNNABLE_COMMANDS.includes(command)) return;
    const args = ['-m', 'jiuwenswarm.desktop_events', command];
    if (argument) args.push(argument);
    $.NSTask.launchedTaskWithLaunchPathArguments(python, $(args));
    return;
  }
  const url = target.startsWith('/') ? $.NSURL.fileURLWithPath(target) : $.NSURL.URLWithString(target);
  $.NSWorkspace.sharedWorkspace.openURL(url);
}

function run(argv) {
  const pagePath = argv[0];
  const width = Number(argv[1]);
  const height = Number(argv[2]);
  const maxSeconds = Number(argv[3]);
  const python = argv[4] || '';
  const targets = argv.slice(5);

  const app = $.NSApplication.sharedApplication;
  app.setActivationPolicy($.NSApplicationActivationPolicyAccessory);
  app.finishLaunching;

  const visible = $.NSScreen.mainScreen.visibleFrame;
  const frame = $.NSMakeRect(
    visible.origin.x + visible.size.width - width - MARGIN, visible.origin.y + MARGIN, width, height);

  const panel = $.NSPanel.alloc.initWithContentRectStyleMaskBackingDefer(
    frame, STYLE_NONACTIVATING_PANEL, $.NSBackingStoreBuffered, false);
  panel.setOpaque(false);
  panel.setBackgroundColor($.NSColor.clearColor);
  panel.setHasShadow(false);
  panel.setFloatingPanel(true);  // before setLevel: it resets the level to NSFloatingWindowLevel
  panel.setLevel(STATUS_WINDOW_LEVEL);
  panel.setCollectionBehavior(ALL_SPACES_STATIONARY_FULLSCREEN);
  panel.setHidesOnDeactivate(false);

  const webView = $.WKWebView.alloc.initWithFrameConfiguration(
    $.NSMakeRect(0, 0, width, height), $.WKWebViewConfiguration.alloc.init);
  webView.setValueForKey($.NSNumber.numberWithBool(false), 'drawsBackground');
  const pageUrl = $.NSURL.fileURLWithPath(pagePath);
  webView.loadFileURLAllowingReadAccessToURL(pageUrl, pageUrl.URLByDeletingLastPathComponent);

  panel.setContentView(webView);
  panel.orderFrontRegardless;

  const deadline = Date.now() + maxSeconds * 1000;
  let acted = false;
  let pageRemoved = false;
  const removePage = () => {
    if (!pageRemoved) $.NSFileManager.defaultManager.removeItemAtPathError(pagePath, null);
    pageRemoved = true;
  };
  try {
    while (Date.now() < deadline) {
      pumpEvents(app, 0.05);
      if (!pageRemoved && !webView.loading && webView.estimatedProgress >= 1) removePage();
      const title = ObjC.unwrap(webView.title) || '';
      if (title.startsWith('action:') && !acted) {
        acted = true;
        const [index, ...values] = title.slice('action:'.length).split(':');
        runTarget(targets[Number(index)] || '', python, values.join(':'));
      }
      if (title === 'done') break;
    }
  } finally {
    panel.orderOut(null);
    removePage();
  }
}
