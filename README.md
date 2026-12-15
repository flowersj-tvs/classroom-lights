# Classroom Lights

A simple browser-based lighting controller for a six-fixture **Blizzard LB-Par Quad RGBW** rig driven through an **ENTTEC DMX USB Pro**. No Eos or other lighting console needed.

The app runs locally on a Mac, serves a control page at `http://localhost:8765`, and talks to the lights over DMX.

## Requirements

- macOS
- Python 3
- ENTTEC DMX USB Pro
- Six Blizzard LB-Par Quad RGBW fixtures

## Rig setup

1. Plug the ENTTEC into the Mac with its USB cable.
2. Connect the **DMX OUT** port (not DMX IN), using the 5-pin to 3-pin turnaround, then daisy-chain the fixtures with standard 3-pin DMX cable.
3. Position and address the lights:

   | Light | Address | Position | Aim |
   |---|---|---|---|
   | 1 | 10 | House Right | crosses to Stage Right |
   | 2 | 20 | House Right | Center |
   | 3 | 30 | House Right | its own side, Stage Left |
   | 4 | 40 | House Left | its own side, Stage Right |
   | 5 | 50 | House Left | Center |
   | 6 | 60 | House Left | crosses to Stage Left |

   Areas: **Stage Right = 1 & 4**, **Center = 2 & 5**, **Stage Left = 3 & 6**.
4. Put each fixture in 9-channel mode (`CH-2` on its display) and set the addresses above.

## Starting the app

Double-click **Classroom Lights** in this folder. Your browser opens to http://localhost:8765 and the app appears in the Dock while running.

- Keep the app in this folder. Dragging it to the Dock creates a shortcut; the app itself stays here.
- If the browser doesn't open automatically, visit http://localhost:8765 or click the Dock icon.
- Some managed Macs block `Terminal`, which prevents `.command` files from running. `Start Lights.command` is included for Macs that allow it, but the app doesn't need Terminal.

### Stopping

Click the Dock icon, then **Classroom Lights → Quit** (or press `Command-Q`). It asks for confirmation before fading the lights to dark.

Closing the browser tab does **not** stop the lights.

## Using the controls

- **Looks** — one-tap presets: Warm Wash, Cool Wash, Complementary Cross (House Right warm / House Left cool, blending toward white where beams overlap), Complementary Cross (flipped), Full White, and Blackout. Enable **Fade looks** to glide over 1.5 seconds.
- **Stage areas** — Stage Right / Center / Stage Left sliders adapt each area by scaling the two fixtures aimed there. Slider positions persist when you pick a look, so check them if an area looks dark.
- **Save your own look** — set the lights, type a name, and tap **Save current as look**. Saved looks appear as purple buttons; tap the X to delete one.
- **Grand master** — scales all fixtures together.
- **Blackout** — top-right button; tap again to restore.
- **All lights** — adjust one color or dimmer value across all six fixtures.
- **Light 1–6 cards** — grouped by House Right and House Left for fine-tuning individual fixtures. The dimmer must be up to see color.

## Running a show

The **Show (cue list)** section sits at the top of the page. **GO** and **Back** stay visible in the top bar.

### Building a cue list

1. Set the lights how you want them.
2. Optionally enter a cue name and tap **+ Add cue**. The adjacent menu lets you record what's on stage now, copy a saved look, or create a sound-only cue. New cues go at the end or right after the live cue.
3. In the cue editor, set the fade time (new cues default to 3 seconds; `0` = snap), notes, and optional sound.
4. Use ▲ ▼ to reorder, ✎ Edit to reopen, and ✕ to delete.

Notes:

- A cue stores all six light levels **and** the Stage area sliders, so GO reproduces exactly what you recorded.
- Grand master and Blackout are live controls and are **not** saved in cues. GO clears Blackout unless the cue is sound-only.
- To change a cue's lights, set the stage, open the cue editor, and choose **Change the lights to… → What's on stage now**. **Show on stage** loads a cue's lighting state so you can adjust it.

### During the show

- **GO** (or `Space`) runs the cue marked **NEXT** (yellow). The cue currently on stage is **LIVE** (green).
- Tap any cue to make it NEXT, then press GO. **Back to top** stands by Cue 1.
- **Back** steps back one cue using lights only, a 1-second fade, and no sound.
- `Space` is ignored while typing in a text box.
- Choose a show from the **Show:** menu. The app remembers the last show used, and opening a show starts at Cue 1.

## Show folders

Each show is a folder inside `shows/`:

```text
shows/
  my-school-show/
    show.json        # cue list (written by the app)
    show.json.bak    # previous version
    sound/  sfx/     # sound files used directly from here
  Archive/           # deleted shows
```

- **New show** creates a folder with a `sound/` subfolder.
- **Drop-in** — add any folder to `shows/` and it appears in the Show menu within a few seconds.
- **Rename** changes the display name; the folder name stays the same.
- **Delete show** moves the folder to `shows/Archive/` without erasing anything. Drag it back to restore.
- **Backup / share** a show by copying or zipping its folder. Put it in `shows/` on another Mac running Classroom Lights and it works with its sounds.
- Each show records the fixture addresses it was built for (6 fixtures at 10–60). If the rig is readdressed, the app warns you.
- Saved Looks are shared across shows; each cue keeps its own copy of light levels, so changing a look never changes existing cues.

## Sound cues

- The cue editor's Sound menu lists audio files inside the current show's folder and subfolders. **Add a sound file…** copies a file into the show's `sound/` folder (MP3, M4A, and WAV work best).
- Each cue supports volume, looping (useful for rain or crowd noise), and fading out sounds that are already playing. The fade uses the cue's fade time.
- **▶ Test** previews a sound without running the cue.
- Playing sounds appear at the top of the page; tap one to fade it out. Press `Esc` to fade out all sound.
- Audio plays from the Mac through the browser, so keep the Classroom Lights tab open and check the system volume. If two tabs are open, sound plays only in the tab where you pressed GO.

## Troubleshooting

### "ENTTEC not found"

- Check the USB cable and try another port or adapter. The page retries every 2 seconds.
- Unplug the ENTTEC, wait 5 seconds, and reconnect it.
- Close Eos or any other lighting app — only one program can use the ENTTEC at a time.

### Connected, but lights don't respond

- Confirm the cable is in **DMX OUT** with the turnaround, not DMX IN.
- On each fixture, use `MENU` → `CHNL` → `ENTER`; it should read `CH-2`.
- Check addresses: 10, 20, 30, 40, 50, 60.
- Verify the Dimmer, Grand master, and Stage area sliders are up and Blackout is off.
- Try another DMX cable between the ENTTEC and the first fixture.

### Python 3 / Command Line Tools prompt

Click **Install** in the popup and restart the app once installation finishes. On a managed Mac, IT may need to install it.

### "Classroom Lights couldn't start" or it stops unexpectedly

The message shows the last lines of `lights.log` in this folder. Quit and double-click the app again.

### Practicing without lights

Start the app with the ENTTEC unplugged. The page still works and reports "ENTTEC not found", so you can build and run a show with sound.

### A sound cue doesn't play

- Check that the Mac isn't muted and that the file plays with **▶ Test**.
- `(missing!)` means the file is no longer in the show folder or was renamed/moved. Restore it or choose another file.
- If a file won't play at all, convert it to MP3.

### A show is missing or `show.json` shows a warning

- The warning names the folder. A damaged `show.json` (usually from hand-editing) is left untouched by the app. Replace it with `show.json.bak` from the same folder to recover the show.

## Local-only data

Show folders, saved looks, runtime settings, and backups are intentionally excluded from version control. The public repository contains only the application and documentation.

- `shows/` — show cue lists, scripts, cue sheets, and audio
- `settings.json` — last show used
- `looks.json` — saved looks
- `Backups/` — local snapshots and old versions
