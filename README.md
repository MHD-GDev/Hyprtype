# Hyprtype

**Minimal, local voice dictation for Arch Linux and Hyprland.**

Hyprtype turns your speech into text and types the transcription into the currently focused application. It uses [Whisper.cpp](https://github.com/ggml-org/whisper.cpp) for on-device speech recognition and displays a compact recording indicator on your desktop.

- **Local speech recognition** — transcription runs on your machine.
- **Toggle shortcut** — press a configurable shortcut once to start recording and again to stop; review the transcript and press Enter to send it.
- **Types where you work** — inserts the result into the focused application.
- **Two interfaces** — choose the GTK interface or the optional Qt interface.
- **Native Hyprland integration** — configure and manage your shortcut from the command line.

> **Platform support:** Hyprtype is currently designed for Arch Linux, Wayland, and Hyprland. Other desktop environments and compositors are not supported.

## Requirements

The GTK interface requires:

- Arch Linux with Hyprland
- Python 3.10 or newer
- PipeWire and WirePlumber
- GTK 3 and GTK Layer Shell
- `wtype` and `libnotify`
- Git, CMake, a C/C++ toolchain, and `curl`

The optional Qt interface additionally requires PySide6, Qt 6, and Layer Shell support for Qt.

## Installation

### 1. Install system dependencies

On Arch Linux:

```bash
sudo pacman -S --needed git base-devel cmake curl python gtk3 gtk-layer-shell \
  python-gobject pipewire wireplumber libnotify wtype
```

For the optional Qt interface:

```bash
sudo pacman -S --needed pyside6 layer-shell-qt
```

### 2. Clone Hyprtype

Clone the repository with its Whisper.cpp submodule:

```bash
git clone --recurse-submodules https://github.com/MHD-GDev/Hyprtype.git
cd Hyprtype
```

If you already cloned the repository without its submodule, initialize it with:

```bash
git submodule update --init --recursive
```

### 3. Add the commands to your PATH

From the project directory:

```bash
mkdir -p ~/.local/bin
ln -sfn "$(realpath ./hyprtype)" ~/.local/bin/hyprtype
ln -sfn "$(realpath ./hyprtype-setup)" ~/.local/bin/hyprtype-setup
```

Make sure `~/.local/bin` is in your `PATH`.

### 4. Run the setup wizard

```bash
hyprtype-setup
```

The wizard asks you to choose the interface first (**Normal (GTK)** or **Qt**), then configure your recording shortcut. Right Alt is the default. After setup, run `hyprtype-setup --calibrate-mic` for a quick microphone health check. Speak normally for three seconds; Hyprtype reports whether the microphone is working, muted/unavailable, or may have a recording or hardware problem. The check never changes microphone settings.

During setup, Hyprtype initializes the Whisper.cpp submodule if needed, builds the speech recognition engine, downloads the English `base.en` model, and verifies its SHA-1 checksum. This initial setup requires an internet connection and may take a few minutes. If required build tools are missing, the setup process offers to install them through `pacman`.

The Whisper.cpp executable and model are kept in `~/.local/share/hyprtype/`, outside the project checkout. Existing valid builds and models from older checkouts are migrated automatically.

### Optional Vulkan GPU acceleration

The default CPU runtime works without Vulkan. Users with a working Vulkan driver can install the optional GPU-enabled runtime with:

```bash
hyprtype-setup --mode vulkan
```

This builds a separate Whisper.cpp runtime under `~/.local/share/hyprtype/whisper-vulkan/`; it does not add build files to the project checkout or download another speech model. Once built, Vulkan is selected automatically. Switch between runtimes at any time:

```bash
hyprtype-setup --mode vulkan  # build if needed, then select GPU
hyprtype-setup --mode cpu     # select CPU
```

The selection persists across launches. On Arch Linux, the Vulkan build may require:

```bash
sudo pacman -S --needed vulkan-headers vulkan-icd-loader shaderc spirv-tools spirv-headers cmake base-devel
```

A compatible Vulkan driver/ICD for the user's GPU is also required. Vulkan acceleration is optional and availability/performance depends on the GPU and driver.

When setup is complete, launch Hyprtype:

```bash
hyprtype
```

## Usage

1. Focus the application or text field where you want to enter text.
2. Press your configured shortcut once to start recording.
3. Speak naturally.
4. While you speak, Hyprtype shows a softly pulsing recording orb and a provisional live transcript above it, highlighting the newest recognized word.
5. Press the same shortcut again. Hyprtype stops recording, transcribes the complete audio, and shows the final text in its overlay, with long text wrapping onto additional lines.
6. Review the transcript and press **Enter** to type it into the application that was focused when dictation began. The yellow Send orb is an indicator; clicking it does nothing. Nothing is typed before Enter is pressed. The orb animates while text is being inserted.

Releasing the shortcut does not stop recording; only the next press does. The live preview is provisional: it uses short overlapping audio windows, so words may appear with a slight delay or be corrected by the final transcription. It is displayed in Hyprtype's non-focusable overlay, not inside the target application's text field. The preview uses the Vulkan runtime when Vulkan is selected and stays off when the CPU runtime is selected. Set `LIVE_PREVIEW=0` in `config/settings.env` to disable it. Press **Escape** to discard a ready or retry preview. Pressing the configured shortcut again after recording has stopped does not discard the preview; use **Escape** to discard it. Text already inserted during a cancelled typing operation is left in place. If transcription or text input fails, the orb shows **RETRY**: press **Enter** to retry without recording again, or **Escape** to discard.

## Shortcut management

Use `hyprtype-setup` to open the interactive setup wizard.

| Command | Action |
| --- | --- |
| `hyprtype-setup --status` | Show the current integration status |
| `hyprtype-setup --dependencies` | Install or repair Whisper.cpp and its model |
| `hyprtype-setup --mode vulkan` | Build if needed and select Vulkan GPU speech runtime |
| `hyprtype-setup --mode cpu` | Select the CPU speech runtime |
| `hyprtype-setup --calibrate-mic` | Check the current default microphone |
| `hyprtype-setup --set "SUPER + SPACE"` | Set the recording shortcut |
| `hyprtype-setup --repair` | Reapply the saved shortcut |
| `hyprtype-setup --remove` | Remove Hyprtype's managed Hyprland integration |

Hyprtype supports both `~/.config/hypr/hyprland.lua` and `~/.config/hypr/hyprland.conf`. It backs up the Hyprland configuration before modifying it and only manages its own marked section.

If a selected shortcut conflicts with an existing binding, Hyprtype does not overwrite that binding. Instead, its own shortcut is disabled so the existing configuration remains intact.

## Configuration

The default settings are stored in `config/settings.env`:

```ini
WHISPER_THREADS=2
WHISPER_LANGUAGE=en
RECORD_RATE=16000
RECORD_CHANNELS=1
LIVE_PREVIEW=1
```

| Setting | Description |
| --- | --- |
| `WHISPER_THREADS` | Number of CPU threads used for transcription |
| `WHISPER_LANGUAGE` | Language code passed to Whisper |
| `RECORD_RATE` | Recording sample rate |
| `RECORD_CHANNELS` | Number of recording channels |
| `LIVE_PREVIEW` | Set to `0` to disable provisional live transcription |

Microphone checks use the current PipeWire default input. They first check whether the input is available or muted, then capture a short speech sample to confirm that audio is reaching Hyprtype. A silent sample is reported as no audio detected rather than automatically declaring the hardware broken. The check never changes input volume or saves a calibration profile.

## Runtime files

Hyprtype keeps its speech-recognition engine and model under `$XDG_DATA_HOME/hyprtype/` (default: `~/.local/share/hyprtype/`). Temporary recordings and runtime state are stored in `$XDG_RUNTIME_DIR/hyprtype-dictation/`. If `XDG_RUNTIME_DIR` is unset, Hyprtype uses a private per-user directory under `/tmp`. Runtime directories are checked for ownership and restrictive permissions before use.

## Troubleshooting

- **No transcription:** Run `hyprtype-setup --dependencies` to verify or repair the local Whisper.cpp engine and model.
- **Recording does not start:** Check that PipeWire and WirePlumber are running and that your microphone is available.
- **Microphone check reports no audio:** Make sure you spoke during the test, then check the selected input, mute switch, connection, and system audio settings.
- **Microphone check reports a possible hardware/driver problem:** Verify that PipeWire and WirePlumber are running and that the microphone works in another recording application.
- **Text is not inserted:** Verify that `wtype` is installed and that the target application accepts Wayland virtual-keyboard input.
- **Shortcut does not work:** Run `hyprtype-setup --repair`, then check `hyprtype-setup --status`. Modifier-only shortcuts are generated with their XKB keysym spelling (for example, `Alt_R`). If the key is reserved by your desktop or keyboard layout, choose another shortcut with the setup wizard or `--set`.
- **Qt interface does not launch:** Install the optional Qt dependencies. The GTK interface does not require them.

## Acknowledgements

- [Whisper.cpp](https://github.com/ggml-org/whisper.cpp) — local speech recognition.
- [Hyprland](https://hypr.land/) — the Wayland compositor Hyprtype is built for.

---

Hyprtype is an open-source project distributed under the [MIT License](LICENSE).
