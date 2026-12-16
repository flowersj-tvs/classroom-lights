# Classroom Lights

A simple browser-based lighting controller for a six-fixture **Blizzard LB-Par Quad RGBW** rig driven through an **ENTTEC DMX USB Pro**. No Eos or other lighting console needed.

The app runs locally on a Mac, serves a control page at `http://localhost:8765`, and talks to the lights over DMX.

## A first look

[Design](#design) a look, [Program](#program) the moment it changes, then [Run Show](#run-show) from the cue list. These screenshots come from the running app in practice mode, using a fictional show called *The Attic*.

![Run Show with cue 04, A letter, live and cue 05, Storm rolls in, standing by. The operator presses GO on “Did you hear that?”](docs/screenshots/run-show.png)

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

Double-click **Classroom Lights.app** in this folder. It starts the local server, waits for the console to respond, then opens [http://localhost:8765/](http://localhost:8765/) in your Mac’s default browser. You don’t need to start Terminal or type the address.

**Closed the tab?** Click the Classroom Lights icon in the Dock to reopen the console. This doesn’t restart the server or reset the show.

- Keep the app in this folder. Dragging it to the Dock creates a shortcut; the app itself stays here.
- If the browser doesn’t appear, check for a new tab in your default browser. Try [opening the console directly](http://localhost:8765/). If that fails too, check `lights.log` beside the app.
- Some managed Macs block `Terminal`, which prevents `.command` files from running. `Start Lights.command` is included for Macs that allow it, but the app doesn't need Terminal.

### Stopping

Click the Dock icon, then **Classroom Lights → Quit** (or press `Command-Q`). It asks for confirmation before fading the lights to dark.

Closing the browser tab does **not** stop the lights.

## Using the console

Keep `console.html` beside `lights.py`. The app serves it locally; no build or internet connection is required. Quit and reopen the app between sessions after installing an update, then refresh the browser. Quitting fades the lights to black.

### Design

![Complementary Cross: a blue beam and a warm beam meet in each of three acting areas.](docs/screenshots/design.png)

Try **Complementary Cross**, then lower Light 1. Watch the warm beam fade on Stage Right while Light 4 stays blue.

- The stage is drawn from the audience: Stage Right (lights 1 and 4), Center (2 and 5), Stage Left (3 and 6). Each beam shows its instrument’s color. Floor pools approximate overlap, not measured light levels.
- Tap a look, such as **Complementary Cross**, to send it to the stage. **Fade looks** uses 1.5 seconds. Area levels scale both instruments and stay put across looks. **Save look** stores the six instruments, not the area controls. Use × to remove a saved look.
- Click an instrument’s colored dot. Pick a named color or adjust the hue and shade. **Use color** applies RGB, sets the white channel to zero and leaves the dimmer alone. Cancel or Escape discards the preview. Expand **Mix RGBW** for individual channels, or **All lights** to change one channel across the rig. Sliders change output immediately.
- **Master** scales the stage. **Blackout** toggles off and back on. The **All lights out** look instead sets the instruments to zero; recall another look to bring them back.
- **Manage shows** on Design and Program lets you select, create, rename or archive a show.

#### Picking a color

![Light 1’s color picker previewing Purple, with red at 58%, green at 0%, blue at 100% and white at 0%.](docs/screenshots/color-picker.png)

Choose **Purple**, then look at the percentages. What would happen if you raised red? Choose **Use color** and expand **Mix RGBW** to try it.

### Program

![Editing cue 05, Storm rolls in. The stored look is blue, while the stage still shows complementary cross-lighting.](docs/screenshots/program.png)

The left preview shows what the cue remembers. The right preview shows what’s on stage. **Preview on stage** sends the left look to the stage; **Record into** saves the right look in the cue.

1. Use **Record new cue** in Design or **From stage** in Program. **More cue options** can copy a look, make a sound-only cue, or insert after the live cue.
2. Select a cue to edit it without firing it. Enter a name, trigger line, fade time (3 seconds by default, 0 for snap), and optional sound. Click **Save details**.
3. **Preview on stage** sends the stored lights to the real rig without playing sound. Change the lights and choose **Record into** to replace the cue’s lighting. Saving details and recording lights are separate. A recorded cue stores all six instruments and area levels, not Master or Blackout.
4. Use Up/Down to reorder. The trashcan asks for confirmation. **Undo** restores recent cue edits, not stage output. The undo history is shared across tabs and clears on a show change, show management operation or app restart.

### Run Show

[See the Run Show screen](#a-first-look). Read the yellow card before pressing GO: it shows the upcoming look, the trigger line or action, and the fade time.

- **GO** or Space fires **NEXT** (yellow). **LIVE** is green. Space only fires cues in Run Show. Lighting cues release blackout; sound-only cues leave the lights unchanged.
- Click a row to set NEXT without firing. **Stand by cue 1** resets playback position without changing stage output. The cue list follows NEXT.
- **Back** steps back one cue with a one-second lighting fade and no sound. Escape fades out playing audio.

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

- The cue editor's Sound menu lists audio files inside the current show's folder and subfolders. The file picker under **Sound controls** copies a file into the show's `sound/` folder (MP3, M4A, and WAV work best).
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