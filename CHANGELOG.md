# Changelog

All notable changes to Auren are listed here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Auren uses semantic versions.

## [Unreleased]

### Added
- A tray icon with Show, Speak task, Pause, Stop task, Emergency stop and Quit.
- Global hotkeys `Ctrl + Alt + Space` (show Auren and focus the task box) and `Ctrl + Alt + V`
  (start voice input from any app).
- First-start setup dialog (welcome, what is sent to Gemini, API key, first example task)
  shown when no Gemini key is configured.
- Built-in quick commands that work with no AI model and no API key: `open notepad`,
  `open calculator`, `open settings`, `open paint`, `scroll down`, `scroll up`, `press enter`,
  `press escape`, `mute`, `volume up` and `volume down`. They still pass the safety gate.
- Plan only mode: a checkbox on Home makes Auren show the plan and run no actions.
- The approval card shows a live countdown (seconds left) and hides itself when the approval expires.
- The live view panel shows a pending approval with Approve and Deny buttons, and the top bar
  shows the approval title and seconds left.

### Changed
- Approval cards no longer show the fixed "Expires in about 180s" text.

### Fixed
- Web pages open in the Windows default browser instead of Chrome when the default browser is not
  Chromium-based (for example Firefox). Public page text and search results are read with Crawl4AI.
- WhatsApp messages use the local WhatsApp Desktop app first, including Microsoft Store installs.
  Auren starts the app if needed, waits until the chats finish loading, then searches and sends.
  WhatsApp Web is only a fallback when the desktop app is not available.
- Auren waits for pages and new app windows to finish loading before the next action.

## [v1.1.1] - 2026-12-26

### Added
- Auren detects the Windows default browser and installed Chromium-based browsers.
  Browser actions use the default browser when it can be automated, then another
  installed Chromium browser (before Chrome and Edge), then bundled Chromium.
  `AUREN_BROWSER_EXE` forces a browser path. `open_app` accepts target "Default browser".

### Changed
- Prompts tell the AI not to open Chrome, Edge or Firefox by name unless the user names that browser.

### Fixed
- The AI no longer adds details the user did not say. For example, a search for best online courses
  no longer becomes "best selling online courses 2024". Search queries use only the user's words.

## [v1.1.0] - 2026-12-26

### Added
- Code workspace actions: `search_code` and `read_code_file` (GREEN, no approval),
  `write_code_file` (YELLOW, approval card shows a unified diff) and `run_command`
  (RED, always needs approval; system, disk and elevation commands are blocked locally).
- Step timing log lines in `auren.log` for interpret, plan and each step.
- Home page safety promise line and a coding example task.
- `tests/test_code_workspace.py` with 4 tests for the new actions.
- README "Get the code" step, build prerequisites and code workspace feature note.

### Changed
- Prompts tell the AI to use `run_command` for shell commands, not to type commands
  into a terminal window.
- `write_code_file` results are verified by the local verifier.

### Security
- `run_command` is always RED and needs single-use approval bound to the exact command.
- No change to the permanent payment blocker, approval binding or emergency stop.

## [v1.0.0] - 2026-12-26

### Added
- First public release of Auren, a Windows desktop AI computer operator.
- Gemini-first task loop: interpret, plan, observe, act, verify, recover.
- Real Windows automation: apps, keyboard and mouse, UI Automation, files and
  documents, browser (Playwright), read-only web crawling (Crawl4AI), WhatsApp and email.
- Local safety engine: permanent payment blocker, GREEN / YELLOW / RED risk tiers,
  single-use approvals bound to the exact action, emergency stop hotkey
  `Ctrl + Alt + Shift + S`, private windows never captured, screenshot consent.
- Desktop app (PySide6) with Home, Assistant, Computer, History, Safety and Settings pages.
- Loop guard, speed modes, takeover pause, live view overlay, voice input,
  teach mode and local history in SQLite.
- MIT license.
