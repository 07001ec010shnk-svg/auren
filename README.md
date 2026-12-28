# Auren — Universal AI Computer Operator for Windows

Auren is a Windows desktop app that carries out tasks you describe in plain language.
It uses Google Gemini to understand the request, make a plan, look at the screen when you allow it,
and run real Windows actions: apps, keyboard and mouse, UI Automation, files and documents,
the browser, WhatsApp and email.

Auren is built around one rule: **the AI proposes, the local safety engine decides.**
Every action is checked on your computer before it runs. Auren never makes payments.

---

## Features

- **Plain-language tasks** — type what you want (for example "List my PDF files on the Desktop",
  "Create an Excel budget from expenses.txt", "Open Notepad and type the meeting notes").
- **Dynamic plan loop** — Understand → Plan → Observe → Act → Verify → Recover.
  Auren checks each result and changes approach when something fails.
- **Real Windows automation**
  - Application launch and window control (pywin32).
  - Keyboard and mouse input with focus, elevation and protected-window checks.
  - Windows UI Automation through comtypes (no pywinauto): find controls, click, set text, read text.
  - Files and documents: search, read/write text, Word (.docx), Excel (.xlsx), PDF (text), folders, move, rename, delete files and folders (a folder delete removes all its contents after one approval).
  - Code workspace: search a project folder (`search_code`), read code files with line numbers (`read_code_file`), write or change a file after you approve the diff (`write_code_file`), and run one exact command such as a test or build (`run_command`, always RED and needs approval; system, disk and elevation commands are blocked locally).
  - Web pages open in your Windows default browser. When it is Chromium-based, Playwright automates that window; when it is Firefox or another browser, Auren reads public page text with Crawl4AI instead of opening Chrome.
  - Read-only web scraping with Crawl4AI: read one public page or a few pages of a public site as clean Markdown (`crawl_page`, `crawl_site`). Hard limits: 10 pages and depth 2 per run. It respects `robots.txt`, and it uses no cookies, logins, proxies, stealth or CAPTCHA handling.
- **Safety engine**
  - Permanent payment blocker (no switch, no approval, no AI override).
  - Risk tiers GREEN / YELLOW / RED.
  - Single-use approvals bound to the exact action, recipient and content, with an expiry time.
  - Screenshot consent per capture, with an **Allow for this task** option; private windows are never captured.
  - Emergency stop with global hotkey `Ctrl + Alt + Shift + S` and visible Pause / Resume / Stop buttons.
- **Loop guard (no endless retries)** — local checks stop or steer the AI when the same action repeats,
  when the screen text and screenshot do not change for several steps, or when the `screenshot` action
  is used more than a few times. The observation gives the AI the current date and time so "today"
  questions (for example today's mail) use the real date.
- **Speed modes** — Fast (no settle pause), Balanced (short pause) or Careful (longer pause) in Settings.
- **Takeover pause** — Auren pauses while you move the mouse or type, and continues when you stop.
  Auren's own injected input does not trigger the pause. The input watcher is active only while a task
  runs, so Auren adds no mouse or keyboard delay when it is idle.
- **Light start** — Auren installs no global input hooks and does no process scan at launch. The
  Wispr Flow check runs only when you open Settings. The window shows in about 3.5 seconds on this
  machine, the idle app uses about 110 MB of RAM (66 MB private), and the app folder is about
  255 MB (most of it is the Playwright browser driver that browser actions and Crawl4AI need).
- **Live view overlay** — a small always-on-top panel with a live preview of the active window and
  Pause / Stop buttons. It never takes focus from the target app and skips private windows.
- **Voice** — press **Speak task** for one phrase with Windows speech recognition (fills the task box),
  and optionally read the final answer aloud with Windows speech. No cloud voice service is used.
- **First-start setup** — when no Gemini key is configured, Auren shows a short four-page setup
  dialog: welcome, what is sent to Gemini, paste and save the key, and try one example task.
- **Plan only mode** — a checkbox on Home makes Auren show the plan and run no actions.
- **No-AI quick commands** — exact phrases such as `open notepad`, `open calculator`,
  `scroll down`, `scroll up`, `press enter`, `mute` and `volume up` run locally with no Gemini
  call and no API key. They still pass the safety gate.
- **Tray icon and global hotkeys** — a tray icon gives Show, Speak task, Pause, Stop task,
  Emergency stop and Quit. `Ctrl + Alt + Space` shows Auren and focuses the task box;
  `Ctrl + Alt + V` starts voice input from any app.
- **Teach mode** — record the task once with your real mouse and keyboard (clicks, typed text, key
  shortcuts) into a saved playbook, then run it later. Every playbook run needs your approval and
  the approval card lists every recorded step.
- **Desktop UI (PySide6)** — six pages: Home, Assistant, Computer, History, Safety, Settings.
- **History and privacy** — task history in a local SQLite database, secrets redacted, logs in your local app data folder.
- **Optional Wispr Flow detection** — Auren only detects Wispr Flow; it does not control it.

---

## Credits

This product includes software developed by UncleCode (https://x.com/unclecode) as part of the Crawl4AI project (https://github.com/unclecode/crawl4ai).

This project uses Crawl4AI (https://github.com/unclecode/crawl4ai) for web data extraction (Apache License 2.0 with an attribution requirement).

---

## Requirements

- Windows 10 or Windows 11 (64-bit)
- Python 3.12 or newer (for running from source)
- A Google Gemini API key — https://aistudio.google.com/apikey
- Google Chrome or Microsoft Edge for browser automation (optional: bundled Chromium)

---

## Setup

### 0. Get the code

Download the repo as a ZIP (**Code → Download ZIP** on GitHub) and extract it, or clone it:

```powershell
git clone https://github.com/07001ec010shnk-svg/auren.git
```

You need internet access for the setup step, because pip downloads the packages.

### 1. Quick setup with the script

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1
```

This script:
1. Creates `.venv` with Python 3.12.
2. Installs `requirements.txt`.
3. Copies `.env.example` to `.env` if `.env` does not exist yet.
4. Optionally installs the bundled Playwright Chromium (`-WithBrowser`).

### 2. Manual setup

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

### 3. Add your Gemini API key

Edit `.env` and set:

```
GEMINI_API_KEY=your-gemini-api-key-here
```

You can also add the key in the app under **Settings**. There it is stored in
Windows Credential Manager (through `keyring`), not in a file.

**Never commit `.env`.** It is listed in `.gitignore`, and the build script removes it from the package.
Never share your key in screenshots, logs or chat.

### 4. Check the connection

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run.ps1 --check
```

Auren lists the models available to your key, picks the configured model (or a working fallback)
and does a small test call. Expected output ends with `Gemini connection OK.`

---

## Running Auren

### Desktop app

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run.ps1
```

Or run the built app:

```
dist\Auren\Auren.exe
```

The packaged app looks for `.env` (or `api_keys.env`) next to `Auren.exe`. You can also set the
`GEMINI_API_KEY` environment variable, or save the key in **Settings**.

### Console commands

| Command | What it does |
| --- | --- |
| `main.py` | Start the desktop app |
| `main.py --check` | Validate config and test the Gemini connection |
| `main.py --list-models` | List Gemini models usable with your key |
| `main.py --task "TEXT"` | Run one task without the window; approvals and questions appear in the console |

Example:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run.ps1 --task "List the PDF files on my Desktop"
```

The headless task mode never approves screenshots automatically. It answers "no" to screenshot
consent requests, so it runs with text observations only.

---

## Using the app

The window has six pages. The top bar always shows the state, plus **Pause**, **Resume**,
**Stop task** and **■ Emergency stop** buttons.

| Page | Purpose |
| --- | --- |
| **Home** | Enter a task in plain language, see examples and recent activity |
| **Assistant** | Conversation view: task steps, questions, approval cards with full details |
| **Computer** | Current windows, detected apps, Wispr Flow detection, browser status |
| **History** | Past tasks with steps, results and approvals; search, export JSON, delete |
| **Safety** | Safety rules, risk tiers, emergency stop state, permanent payment blocker status |
| **Settings** | Gemini key and model, confirm-YELLOW setting, retention, data folder, connection test |

### Approvals

- **GREEN** actions (for example list windows, open an app, read a file, click "Next", search the web)
  run without a prompt.
- **YELLOW** actions (for example move, rename, close an app, overwrite a file) ask you to confirm
  by default. This can be changed in Settings.
- **RED** actions (send WhatsApp message, send email, delete a file, clicks or typing that submit
  or publish data) always need explicit approval.

An approval card shows the exact action, recipient, destination and content. The approval:
- is valid only for that exact action and task,
- expires after the time limit (default 180 seconds, `APPROVAL_TTL_SECONDS`),
- shows a live countdown (seconds left) and hides the card when it expires,
- also appears in the live view panel with Approve and Deny buttons, and in the top bar,
- can be used once,
- is cancelled when you stop the task or press the emergency stop.

### Global hotkeys

- `Ctrl + Alt + Space` — show Auren and put the cursor in the task box.
- `Ctrl + Alt + V` — start voice input from any app.
- `Ctrl + Alt + Shift + S` — emergency stop.

### Emergency stop

- Press `Ctrl + Alt + Shift + S` at any time, or click **■ Emergency stop**.
- Auren halts all automation immediately, invalidates pending approvals, and stays locked.
- Clear it only on purpose (Safety page or **Clear emergency stop** in the app).

---

## Safety model

| Layer | What it enforces |
| --- | --- |
| **Payment blocker** (`safety/payment_blocker.py`) | Permanent. Blocks payment tasks and payment actions before the model is called and again before every action. Covers UPI, bank transfer, card payment, online purchase, subscription, bill payment, wallet transfer, crypto and other transactions. There is no setting, no approval path and no disable switch. It never stores payment details. |
| **Policy engine** (`safety/policy_engine.py`) | Single gate for every action: emergency stop → payment blocker → action classifier. |
| **Action classifier** (`safety/action_classifier.py`) | Assigns GREEN / YELLOW / RED and decides if approval is needed. |
| **Approval manager** (`safety/approval_manager.py`) | Approvals bound to action signature + task id, expiring, single use. |
| **Emergency stop** (`safety/emergency_stop.py`) | Global flag that blocks all input and invalidates approvals; global hotkey. |
| **Input controller** (`computer/input_controller.py`) | Refuses input during emergency stop, to protected Windows surfaces (taskbar, shell, lock screen), to elevated (administrator) windows, when focus changed, or when a click is outside the target window. |
| **Privacy manager** (`computer/privacy_manager.py`) | Sensitive window titles (banking, incognito, login, password managers, …) are never captured. Secrets are redacted from text. |
| **Screenshot consent** (`computer/screen_capture.py`, orchestrator) | A screenshot of another window is sent to Gemini only after you approve it: once, for the rest of the task, or not at all. Raw screenshots are not saved by default. |
| **Execution engine** (`agent/execution_engine.py`) | Refuses payment actions and active emergency stop even if called directly. |

Settings cannot turn off the safety systems. Keys such as `payment_blocker_enabled`,
`allow_payments` or `safety_mode` are rejected by the settings store.

The settings that are allowed:

| Key | Default | Meaning |
| --- | --- | --- |
| `gemini_model` | from `.env` | Preferred Gemini model |
| `confirm_yellow` | `true` | Ask before YELLOW actions |
| `history_retention_days` | `30` | Days to keep history (0 = keep) |
| `max_steps` | `40` | Action limit per task |
| `type_interval_ms` | from code | Typing speed |

---

## Architecture

```
main.py                    Entry point (GUI or CLI flags)
app/                       Config, theme, navigation, notifications, main window, application wiring
models/                    Pydantic models: actions, approvals, tasks
safety/                    Payment blocker, action classifier, approval manager, emergency stop, policy engine
storage/                   SQLite database, history, settings, artifacts, teach-mode playbooks
ai/                        Gemini client, fallback AI providers (OpenRouter, Cloudflare, Groq, Ollama), provider factory,
                           model manager, prompt manager, response validator, interpreter, planner
agent/                     Orchestrator, task context, state manager, execution engine, verifier, recovery manager,
                           progress guard (loop and stall detection)
computer/                  Window manager, privacy, screen capture, keyboard, mouse, input controller,
                           UI Automation (comtypes), application detector, documents, voice, teach recorder,
                           user activity monitor
browser/                   Playwright controller, thread-safe browser manager, page inspector
integrations/              WhatsApp (Desktop app first, web fallback), Email (Gmail web), Wispr Flow detection
tests/                     pytest suite and helpers (including a real Qt window for UI Automation tests)
scripts/                   setup.ps1, run.ps1, build.ps1
```

### How a task runs

1. **Pre-checks** — emergency stop and payment blocker check the task text. A blocked task ends
   before Gemini is called.
2. **Interpret** — Gemini turns the text into a structured intent (`TaskInterpreter`).
   The goal is scanned by the payment blocker again.
3. **Plan** — Gemini writes a short plan (`TaskPlanner`).
4. **Loop** (up to `AGENT_MAX_STEPS`):
   - Takeover: while the real user moves the mouse or types, Auren waits (not its own input).
   - Observe: current date and time, active window, open windows, saved playbooks, and a screenshot
     only if the last action changed the UI, the task involves the UI, and you approved the capture.
   - Loop guard (`ProgressGuard`): an unchanged observation or a repeated identical action adds a
     warning to the observation; a second stall or third repeat stops the task with a clear reason.
   - Ask Gemini for one JSON action (`next_action`).
   - Safety gate: policy engine (emergency → payment → classifier), then approval if needed.
   - Execute with `ExecutionEngine`.
   - Verify the result locally (`Verifier`): file exists, window focused, delivery confirmed, etc.
   - Recover from failures (`RecoveryManager`): one retry, then replan, ask the user for
     protected/ambiguous cases, abort after `AGENT_MAX_CONSECUTIVE_FAILURES` failures in a row.
   - `finish` is checked by the completion verifier. If the goal is not complete, Auren tries again.
5. **Record** — status, steps and approval records go to the history database; events go to the UI.

Personal data from pages and files is passed to Gemini as fenced **untrusted data**, never as
instructions.

### Data locations

| Item | Location |
| --- | --- |
| Log file | `%LOCALAPPDATA%\Auren\auren.log` (rotating, 4 x 1 MB) |
| History database | `%LOCALAPPDATA%\Auren\auren.db` |
| Task notes (steps and issues backup) | `%LOCALAPPDATA%\Auren\task_memory.json` (read by the AI) and `task_memory.md` (readable) |
| Browser profile | `%LOCALAPPDATA%\Auren\browser_profile` |
| Artifacts | `%LOCALAPPDATA%\Auren\` |

`--task` and the GUI share the same data folder. Delete `auren.db` or use **Clear history** in the
app to reset history.

---

## Tests

Run all tests:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Last run on this machine: **241 passed** in about 75 seconds.

| Test file | Area |
| --- | --- |
| `tests/test_payment_blocker.py` | Every prohibited payment category (tasks and actions), allowed research tasks, no disable switch, no payment details stored, blocked before execution |
| `tests/test_safety.py` | Risk tiers, approval binding to exact action/recipient/content, expiry, single use, wrong signature, deny/invalidate, policy engine, emergency stop, real global emergency-hotkey registration, settings cannot disable safety |
| `tests/test_ai.py` | JSON extraction and validation, retry with feedback, Gemini client retry/fallback/auth errors/usage, model listing and filtering, interpreter, planner, prompt rules |
| `tests/test_agent.py` | Multi-step file task with the real execution engine, WhatsApp approve/deny/expiry, payment blocked before model and before action, replan, abort after 3 failures, emergency stop before and during a task, pause/resume, ask-user, screenshot consent (approved and denied), finish with incomplete goal |
| `tests/test_browser.py` | Browser manager worker thread, URL checks, fallback to default browser, error propagation, WhatsApp ambiguity/no match/exact match/send by phone number, email validation and send |
| `tests/test_storage.py` | SQLite schema, history search/export/delete/retention, secret sanitizing, settings allow-list, artifacts |
| `tests/test_fallback_client.py` | OpenAI-compatible provider client, retries, auth errors, Gemini-first fallback order, no screenshots to fallback providers, provider factory, config loading |
| `tests/test_wispr.py` | Wispr Flow detection: Squirrel install folder, newest `app-*` version, registry install location, shortcut scan, launch |
| `tests/test_crawler.py` | Crawl4AI reader: URL safety (private/local addresses blocked), text limits and clamping, page and site crawls, read-only GREEN tier, execution engine fencing, orchestrator task without screenshot prompts, Firefox guard |
| `tests/test_computer.py` | Input gates (emergency, protected windows, elevated windows, focus change, click bounds), privacy redaction/masking, capture validation, documents round-trips, system-folder write protection, app resolver (including Firefox), **real UI Automation test against a PySide6 test window** |
| `tests/test_smart_features.py` | Progress guard (repeated action, unchanged screen, screenshot budget, early stop in the orchestrator), speed modes, takeover pause, voice helpers, teach-mode step builder, playbook store, playbook approval and executor replay, settings allow-list, activity monitor, preview capture |

The UI Automation test starts `tests/helpers/qt_target.py` in its own process, focuses that window
only, sets the name field to "Buffy", clicks **Greet** and checks that the label shows
`Hello, Buffy!`. It needs an interactive desktop session; on a headless session it is skipped.

---

## Build the Windows app

Run setup first (see [Setup](#setup)) so `.venv` exists. The build runs the test suite, which
needs the packages installed by setup.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build.ps1
```

The script runs the tests (skip with `-SkipTests`), then builds a one-folder PyInstaller package
with no console window. The first build takes several minutes:

```
dist\Auren\Auren.exe
```

Notes:
- The build does **not** include `.env`, `api_keys.env`, a database or logs. Only `.env.example`
  is copied next to `Auren.exe` (plus `README.md`).
- To use the packaged app, put your own `.env` (with your key) next to `Auren.exe`, set
  `GEMINI_API_KEY` in the environment, or save the key under **Settings**.
- Verify the build from a terminal: `dist\Auren\Auren.exe --check`. It prints a JSON report and
  returns exit code 0 when the Gemini connection works (exit code 2 when the key is missing).
  The windowed build has no console window of its own, so run it from PowerShell or cmd to see
  the output. Connection errors also appear in the app under Settings.
- The first UI Automation call generates a small comtypes wrapper module; the package folder must
  be writable for that (a normal user folder is).
- Microsoft Defender SmartScreen may warn about an unsigned executable. Choose "More info" →
  "Run anyway" if you trust the build.

---

## Known limitations

- **Windows only.** UI Automation, protected-window checks and global hotkeys need Windows.
- **Gemini first.** Gemini is the primary AI. If Gemini fails (for example HTTP 503 high demand),
  Auren tries the enabled fallback providers in `AI_PROVIDER_ORDER`: OpenRouter, Cloudflare
  Workers AI, Groq or a local Ollama. Fallback providers receive text only, never screenshots.
  Smaller fallback models can make weaker plans than Gemini.
- **Cloudflare model names change.** If Cloudflare returns 410 (model deprecated), set
  `CLOUDFLARE_MODEL` to a current text model from the Workers AI catalog.
- **No payments, by design.** Auren cannot buy, pay, transfer, subscribe, top up or donate.
  Tasks that ask for this are refused permanently.
- **Elevated windows are not automated.** Auren will not send input to or capture administrator
  windows. It asks you how to continue.
- **Protected surfaces are not automated** (taskbar, Start/shell, lock screen, task switcher).
- **Some apps expose few accessible controls.** Electron apps, games and custom-drawn apps may
  need coordinate clicks, which depend on the visible window layout. Auren stops after repeated
  failures instead of guessing.
- **WhatsApp uses the local WhatsApp Desktop app first.** Auren starts the app if it is not open,
  waits until the chats finish loading, then searches the contact and sends after approval. WhatsApp
  Web in Auren's browser profile is only used when the desktop app is not installed. The sent bubble
  in the desktop app cannot be confirmed automatically, so Auren tells you to check the chat.
- **Gmail uses the web version** through Auren's browser profile. You must be logged in there the
  first time. If Playwright cannot start a browser, Auren falls back to opening your default browser
  and cannot send the email.
- **WhatsApp by phone number needs the country code** (for example `918179870723`). The desktop
  app searches the number in its chat search. In the web fallback, Auren opens
  `web.whatsapp.com/send?phone=<number>`. A number without a country code is reported as invalid by
  WhatsApp and nothing is sent.
- **When the default browser is not Chromium-based (for example Firefox), Auren does not open
  Chrome instead.** `open_url`, `browser_search` and `browser_read` open the page in your default
  browser and read public page text with Crawl4AI. `browser_click` and `browser_fill` need a
  Chromium window; for clicks or forms Auren uses `open_app` on the named browser with GUI actions.
  If you ask for a named browser, Auren opens that browser with `open_app` and works inside it.
- **Task notes save AI load.** After each finished task, Auren saves the steps and issues to
  `task_memory.json`. For a similar task later, the AI reads these notes and follows what worked
  before. You can read `task_memory.md` to see the same notes as a list.
- **Browser profile is not signed in automatically** and is stored unencrypted in
  `%LOCALAPPDATA%\Auren\browser_profile`; protect your Windows account.
- **CAPTCHA, 2FA, OTP and payment pages are never bypassed.** Auren stops and reports.
- **Scanned PDFs** have no text layer, so reading them fails with a clear message.
- **Screenshot consent is per capture by default.** A task with many visual steps asks again for each one. Choose **Allow for this task** to stop the questions until the task ends. Choose **Don't send a screenshot** to skip a screenshot; Auren continues with text only.
- **The loop guard stops early on purpose.** If the same action repeats or the screen does not change, Auren ends the task with a clear message instead of retrying until the step limit.
- **Voice input needs Windows speech recognition** with an installed speech language and a microphone. If recognition is not available, Auren shows a clear error and typed tasks still work.
- **Teach mode records only while you record.** It captures your real mouse clicks, typed text and key shortcuts (not Auren's own input, and not clicks in Auren's window). Do not type passwords during recording. Playbook clicks are replayed relative to the recorded window; if that window is not open, the run stops and says which step failed. Each run needs approval.
- **Keyboard input never goes to Auren's own window.** If Auren's window is in front (for example after you click a consent button), input with no window target goes to the last application window Auren used. `press_keys` accepts key names only (`ctrl+l`, `enter`); `type_text` types text and URLs.
- **Crawl4AI reads public pages only.** `crawl_page` and `crawl_site` block local and private network addresses, respect `robots.txt`, and cannot log in or use cookies. Use the browser actions for pages that need your login. A site crawl stops at 10 pages and link depth 2, and page text is cut at the size limit (default 12000 characters per page). Each crawl starts a headless browser, so it is slower than a simple page request. The crawler refuses to run when the user asks for Firefox, because Firefox tasks use the Firefox window.
- **One task at a time.** Auren runs one task per window; a second task is refused until the first
  ends or is stopped.
- **Screenshot-based decisions are best effort.** Gemini can misread a screen; local verification
  only confirms what it can check (files, windows, labels, delivery confirmations).
- **No code signing.** Windows may warn about the unsigned executable.
- **No automatic update.** Install a new build by replacing the `dist\Auren` folder.

---

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `Gemini API key is missing` | Put `GEMINI_API_KEY` in `.env` next to `main.py` (or `Auren.exe`), or save it in Settings |
| `--check` says the key was rejected | Check the key in Google AI Studio; make sure it has the Generative Language API enabled |
| Model not available warning | Auren uses a fallback chat model automatically; set `GEMINI_MODEL` to a model from `--list-models` |
| Browser automation unavailable | Install Chrome or Edge, or run `setup.ps1 -WithBrowser` |
| WhatsApp contact not found or ambiguous | Use the exact chat name; if several chats match, Auren refuses to guess |
| Emergency stop hotkey does not register | Another app owns `Ctrl+Alt+Shift+S`. Use the **■ Emergency stop** button and clear the key in the other app |
| UI Automation test skipped | Run the tests in a normal interactive desktop session, not a service session |
| App window is blank after update | Delete `%LOCALAPPDATA%\Auren\auren.db` to reset settings and history, then start again |
| `Gemini did not return a response after retries` | Gemini is busy (503). Add an OpenRouter or Cloudflare key to `api_keys.env` and set `OPENROUTER_ENABLED=1` / `CLOUDFLARE_ENABLED=1`. `--check` shows if a fallback works |

---

## License

MIT License. See [LICENSE](LICENSE).
