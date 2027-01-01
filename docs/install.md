# Installing Pro ATC

Download the file for your system from the [latest release](https://github.com/gustavorubim/proatc/releases/latest). The app is not code-signed (a certificate costs money this free project does not have), so each system warns you the first time.

On every system, the first start downloads Python, the speech libraries and the speech models: several minutes and about 3 GB of disk. The window says how much is being downloaded.

Click "Add OpenRouter key" and paste a key from [openrouter.ai/keys](https://openrouter.ai/keys). The key is tested with OpenRouter when it is saved, and one it does not know is refused. Without a key the calls to click, standard calls and exact readbacks work, and other spoken and typed calls are not understood; the window says so.

### Without a key: the built-in model

Under Settings, Language model, choose "Built-in model". Nothing is downloaded until "Download and use" is pressed on one of the three. The app then fetches the model and the program that runs it ([llama.cpp](https://github.com/ggml-org/llama.cpp)), checks both against their published checksums, and starts to use the model when it is ready. It runs on four processor cores, or on the graphics card if you switch that on. Nothing you say leaves the computer. "Remove" deletes it again.

![Settings, Language model: the three built-in models, each with its download size](built-in-model.png)

| Model | Download | Memory | A call, four cores | Understood, of 60 in unusual wording | Asked again | Taken for something else |
|---|---|---|---|---|---|---|
| Gemma 4 E2B (recommended) | 3.1 GB | 3.1 GB | 0.3 s | 44 | 7 | 9 |
| Nanbeige 4.3 3B | 2.8 GB | 6.0 GB | 1.4 s | 35 | 10 | 15 |
| Qwen 3.5 2B | 1.3 GB | 2.3 GB | 0.3 s | 32 | 22 | 6 |

Standard calls, exact readbacks and the calls to click need no model, so they work the same with all three. A model from OpenRouter still understands free wording best.

With a server of your own (Ollama, LM Studio), the app gives the model twelve ordinary calls when it is chosen, and says so under the address when it understood too few of them.

## Windows 10 or 11

1. Run `ProATC-<version>-windows-x64-setup.exe`.
2. SmartScreen says "Windows protected your PC": choose "More info", then "Run anyway".

The app updates itself: "Restart to update" appears in the header when a new version is ready. The first time the new version runs, a window shows what is new in it; **Settings > What's new** opens it again.

![The window with what is new, after an update from 0.62.1](whats-new.png)

With an NVIDIA graphics card, speech recognition runs on it and takes about 0.3 seconds a call.

### Check that it works

1. With X-Plane closed, or the aircraft parked on the ground, open Settings and click **Sound check**. It plays a controller, then two radios at once, then each voice, and asks after each whether you heard it. Last comes the microphone: click **Record**, say a few words while it counts down four seconds, and record again if it did not hear you. The verdict is shown in the window and kept.
2. Under **This computer** at the bottom of Settings, every line should have a tick.
3. Something wrong? Click **Report a problem** in the header. It writes one file and opens its folder; attach it to an [issue](https://github.com/gustavorubim/proatc/issues/new).

## macOS (Apple Silicon: M1 or newer, macOS 12 or newer)

1. Open `ProATC-<version>-mac-arm64.dmg` and drag Pro ATC to Applications.
2. The first time, macOS refuses to open it because the developer is not identified. Open System Settings, Privacy & Security, scroll down, and click "Open Anyway" next to Pro ATC. On older versions of macOS, right-click the app and choose Open.
3. Allow the microphone when asked.
4. For the push-to-talk key to work while X-Plane has the focus, allow Pro ATC under System Settings, Privacy & Security, Input Monitoring (and Accessibility if asked). Without it, use the on-screen button or a joystick button.

Updates are not installed automatically on a Mac: when a new version is out, the header shows "Get v…", which opens the download page.

Speech recognition runs on the processor: expect a second or two a call. Intel Macs are not supported yet.

### Check that it works

1. Open Settings and look at **This computer** at the bottom. "Push-to-talk key" says whether macOS lets Pro ATC hear the key while X-Plane has the focus; if not, it says where to allow it (Input Monitoring). After allowing it, quit and reopen Pro ATC.
2. With X-Plane closed, or the aircraft parked on the ground, click **Sound check** in Settings and answer its questions. The microphone step shows the level it recorded: if it stays silent while you speak, macOS is not letting Pro ATC hear the microphone (System Settings, Privacy & Security, Microphone).
3. Click **Report a problem** in the header and attach the file it writes to an [issue](https://github.com/gustavorubim/proatc/issues/new), even when everything worked: few people have flown the Mac version so far, and the sound check's result says how it went.

## Linux (x64)

1. Install PortAudio, which the app needs for the microphone and speakers: `sudo apt install libportaudio2` on Debian and Ubuntu, `sudo dnf install portaudio` on Fedora.
2. Make the download executable and run it: `chmod +x ProATC-<version>-linux-x86_64.AppImage`, then `./ProATC-<version>-linux-x86_64.AppImage`. An AppImage needs FUSE (`libfuse2`) on some distributions.
3. The keyboard push-to-talk key works under X11. Under Wayland a program cannot see keys pressed in another window: use the on-screen button or a joystick button, or run an X11 session.

The AppImage updates itself. Speech recognition runs on the processor.

### Check that it works

1. Open Settings and look at **This computer** at the bottom. It says whether the sound library (PortAudio) loaded, whether there are speakers and a microphone, and whether the push-to-talk key can work in this session (it cannot under Wayland).
2. With X-Plane closed, or the aircraft parked on the ground, click **Sound check** in Settings and answer its questions.
3. Click **Report a problem** in the header and attach the file it writes to an [issue](https://github.com/gustavorubim/proatc/issues/new), even when everything worked: few people have flown the Linux version so far.

## All systems

The sound check never starts by itself, and refuses to run while the aircraft is moving or a controller is talking: it would talk over your flight. Its result goes into the app's journal and into the next problem report. From a source checkout the same tools are `uv run proatc sound-check` and `uv run proatc report` (add `--hide` to mask the callsign and positions).

In X-Plane, Settings > Network must allow incoming traffic: the app reads the sim through X-Plane's Web API on port 8086. If X-Plane was not installed with its installer, the app asks for its folder at the first start and keeps it.
