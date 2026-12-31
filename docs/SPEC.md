# Unstapled v0.1 spec

## Goal

Replace the prototype in `legacy/` with a real desktop app that does everything the prototype does, plus shows page thumbnails as they are scanned.

v0.1 is done when a user can do both of these without touching a terminal:

1. **A receipt:** pick the Receipts folder, press the scanner's button, and get one PDF in that folder, with nothing else left behind.
2. **A manual:** scan several loads into one document, watch the pages appear in the right order, and keep the raw images next to the PDF.

### Words used here

- **Document:** one finished scan, such as a receipt or a manual. Usually one PDF.
- **Folder:** where documents are filed, such as Receipts or Manuals. A plain folder on disk.
- **Load:** one stack run through the feeder.
- **Raw images:** the untouched page images from the scanner.

### In scope

- Find the scanner in the background at startup
- All the prototype's scan settings
- Start a load from the scanner's button or an on-screen button
- File documents into folders, and create folders in the app
- One document per stack, per load or per sheet
- Live thumbnails in reading order
- Save as PDF, PNG or JPG
- Keep raw images, as an option
- Each folder remembers its own settings
- Reopen a document whose raw images were kept, and save it again

### Out of scope for v0.1

Don't build these, but don't design them out either:

- v0.2: rotate, delete, drag to reorder, rescan one page, move a saved document to another folder
- v0.3: booklet splitter (see the end of this file)
- v0.4: packaging as a `.deb` or Flatpak, desktop menu entry
- Later: OCR, suggesting a folder from what a page says, other scanner models

## Layout

```
unstapled/
├── CLAUDE.md
├── LICENSE
├── pyproject.toml
├── docs/SPEC.md
├── legacy/
├── src/unstapled/
│   ├── settings.py    ScanSettings dataclass and validation
│   ├── scanner.py     find, read the button, run a load
│   ├── document.py    pages, order, rotation, document.json
│   ├── library.py     folders, naming, where files go, working folders
│   ├── convert.py     TIFF from the scanner to PNG, in the background
│   ├── export.py      PDF, PNG, JPG
│   ├── blank.py       spot pages that look blank
│   ├── session.py     one document from first load to saved
│   ├── cli.py         command line for trying the engine
│   ├── _guard.py      stops scanimage if the app dies
│   └── ui/            the only code that imports PySide6
└── tests/
    └── fake_bin/scanimage
```

## Settings

| Setting | Values | Default |
|---|---|---|
| Color | color, gray, black and white | color |
| Sides | both, one | both |
| Page size | exact width x length, auto-length, or auto-crop | exact, 8.5 x 11 in |
| Longest sheet (automatic sizes only) | 355, 460 or 860 mm (14, 18 or 34 in) | 355 |
| Resolution | 150, 300, 600 dpi | 300 |
| Loading | face up, face down | face up |
| Rotate | 0, 90, 180, 270 clockwise | 0 |
| Turn backs the opposite way | on, off | on |
| Save as | PDF, PNG, JPG | PDF |
| New document for each | stack, load, sheet | stack |
| Keep raw images | on, off | off |

Auto-crop isn't the default because it can trim white paper short (see Scanner facts). Say so where it's chosen. With an exact size, anything longer than the size is cut off, so say that too.

Exact size: width comes first, as fed. Width 2 to 8.7 in, length 2 to 34 in.

**New document for each** decides how scans are split up:

- **Stack:** every load goes into one document until the user clicks Finish. For manuals and long papers.
- **Load:** each press of the button makes its own document and saves it. For one receipt after another.
- **Sheet:** each sheet in the feeder becomes its own document. For a pile of receipts fed all at once.

In Load and Sheet modes, saving is automatic when the load went cleanly. After a stall, a jam, a cancelled load or an odd number of sides, the document stays open and nothing is saved or deleted until the user clicks Finish. More loads can be added to it first.

A face-up load arrives backwards, so in Sheet mode wait for the load to end before numbering documents, and number them in stack order from the top.

**Each folder remembers its settings.** Picking Receipts brings back whatever was last used there, such as one document per load and no raw images. A new folder starts from the defaults. Store this in the app's config, not in the user's folders.

Scan to TIFF in every mode, then repack each page as PNG on other threads while the feeder runs. Both are lossless. `scanimage`'s own PNG output slows the feeder and crashes with `--ald`. Delete a TIFF only after its PNG is checked pixel by pixel and listed in `document.json`. If converting fails, keep the TIFF and carry on.

## Scanner facts

These come from testing the prototype and from other iX500 users. `legacy/scanbook.sh` implements all of them.

**Finding it**
- `scanimage -L` also lists webcams and network printers, and can print unrelated junk such as a printer's HTML status page. Match only `fujitsu:` devices.
- The full search is slow. Try first with `SANE_CONFIG_DIR` set to a temporary folder holding a `dll.conf` that contains only `fujitsu`, plus a copy of `/etc/sane.d/fujitsu.conf`. Fall back to the full search if that finds nothing.
- Always pass `-d DEVICE`. Without it, `scanimage` may pick a webcam.
- Opening the scanner's lid powers it on.

**One user at a time**
- If two processes use the scanner, opening it fails with `open of device ... failed: Invalid argument`. This is a busy error, not a bad setting.
- Hold a lock file for the whole time a document is open for scanning, and don't let child processes inherit it.
- Never read the button while a load is running.
- Retry a failed open up to 5 times, 2 seconds apart, before reporting it.
- If the app dies, nothing may be left running that holds the scanner. This happened with the prototype.

**Running a load**
- Both sides needs `--source "ADF Duplex"` **and** `--batch`. Without `--batch` you get one side.
- Judge success by whether pages arrived, not by exit status. An empty feeder can look like an error.
- Files still being written end in `.part`. Ignore them, and remove them after a failed load.
- Auto-crop (`--swcrop=yes`) has been reported to hang at 100% CPU. If no new side arrives for 60 seconds, stop `scanimage`, keep the finished pages, and tell the user which sheet to check.
- With both sides on, an odd number of sides means a sheet was probably cut short. Warn.

**Page size**
- Auto-crop trims white paper unpredictably. In two loads of white letter sheets, 11 of 12 images came out short, one at 4.15 in long, cut right at the ink. The likely cause, not confirmed, is white paper against a white background.
- `--bgcolor Black` is listed but ignored: the area past the paper stays light gray, and auto-crop still trims.
- Auto-length: `--page-height LONGEST -y LONGEST --ald=yes`, no `--swcrop`. It ran without trouble on the scanner, but the lengths it gives haven't been checked. It doesn't sense width.
- `scanimage` 1.4.0 aborts with `--ald` and `--format=png` together. It writes the pixels without passing them through the PNG library. TIFF works.
- Exact: `--page-width W --page-height H -x W -y H`, no `--swcrop`.
- Auto: `--page-height LONGEST -y LONGEST --swcrop=yes`.
- Longer than 355 mm: add `--buffermode=On`, and for auto-crop also `--ald=yes`.

**Color**
- SANE's names are `Color`, `Gray` and `Lineart`. Lineart is 1 bit per pixel, which JPG can't store, so export black and white as PNG or PDF only.

**Order**
- The feeder takes the bottom sheet first and scans its underside first.
- Face up, page 1 on top: each load arrives exactly backwards. Reverse that load only, not the whole document.
- Face down, page 1 at the bottom of the stack: sides arrive in reading order.
- One side, face up: use `ADF Back`. One side, face down: use `ADF Front`.

**Rotation**
- A sheet fed sideways has its front and back turned in opposite directions, because the same edge goes in first. So backs turn `360 - degrees` when "turn backs the opposite way" is on.
- With both sides on, record front or back for each page when it is scanned. Don't work it out later from odd and even positions, which break if a page is deleted.
- Pillow's `ROTATE_90` is counterclockwise.

**The button**
- Read it with `scanimage -d DEVICE -A` and look for `--scan[=(yes|no)] [yes]`. `--page-loaded` in the same output says whether paper is in the feeder.
- Poll about every 0.3 seconds. If several reads in a row fail, tell the user the scanner can't be reached.

**Tested so far:** two-sided scans of 17 x 6.3 inch sheets on a real iX500. With the new engine: finding the scanner, and page order for one two-sided load face up and one face down. **Not confirmed on hardware:** the button (though `-A` lists it as expected), auto-crop hangs, black and white, one-sided source choice, and the prototype's built-in rotation.

## Where files go

Program files are installed elsewhere. Scans go in the library, which defaults to `Unstapled/library` in the user's Documents folder. Find Documents through Qt, since it can be moved or have a translated name. The library location can be changed in the app.

```
Documents/Unstapled/library/
├── Receipts/
│   ├── 2026-01-15 001.pdf
│   └── 2026-01-15 002.pdf
└── Manuals/
    ├── Truck.pdf
    └── raw/                    only if "Keep raw images" is on
        └── Truck/
            ├── document.json
            └── 0001.png, 0002.png ...
```

**Folders**
- A folder is just a directory. Folders made in the file manager show up in the app, and there is no database to get out of step.
- Don't list `raw` as a folder, and don't let the user create one with that name.
- One level of folders in the app for v0.1. Leave deeper ones alone.
- With no folder chosen, save to the top of the library.
- The folder can be changed any time before the document is saved.

**Names**
- The name is optional. Left blank, use the date and the next free number: `2026-01-15 001`.
- With a name, use it as is. If it's taken, or one name covers several documents, add a number: `Hardware store 002`.
- Never overwrite an existing document. Names can't contain `/` or start with a dot.

**Images instead of PDF**
- One page: `Name.png`. Several pages: a `Name` folder holding `001.png`, `002.png` and so on.

**Raw images**
- While scanning, pages always go to a working folder in the user's cache directory, never straight into the library.
- **Off (default):** after saving, reopen the finished file and check its page count, then delete the working folder. The library gets only the finished file.
- **On:** move the working folder to `raw/Name/` beside the document.
- If saving fails, keep the working folder and say where it is.
- If the app finds an unsaved working folder at startup, offer to recover it.
- Only documents with raw images can be reopened. For others, open the file in the system's viewer.

**`document.json`** holds a format version, the scan settings, and the pages in reading order. Each page has its raw file name, load number, sheet number, front or back, rotation in degrees, and whether the user kept or removed it as a blank. Save it after every page. Write it to a temporary file and then rename it, so a crash can't corrupt it.

## Blank pages

Before saving, look for pages that seem blank. If there are any, wait and show them, each with Keep or Remove, plus Remove all. Never remove one without asking.

- Measure how much of the page differs from the color of the paper. Lean toward flagging too many, since the user decides.
- The cutoff needs numbers from real blank and faint pages. `--measure` prints them.
- Removing leaves the page out of the finished file. With raw images on, its raw image is still kept.
- The answer is stored with the page in `document.json`, so recovery doesn't ask again.

## Saving

- **PDF:** `img2pdf`, so images aren't recompressed. Page size comes from the image's dpi. Rotate through the PDF page setting where possible.
- **PNG and JPG:** rotation applied and dpi kept. JPG quality 95.
- **Size:** color PNG makes large PDFs, which matters for receipts when nothing else is kept. For color and gray PDFs, offer "Smaller file" (JPG pages inside the PDF, quality 90) or "Lossless". Default to Smaller file when raw images are off, and Lossless when they're on. Black and white stays 1-bit.
- `img2pdf` refuses images with an alpha channel. Raw scans don't have one, but handle it with a clear message.
- Saving runs on a worker thread with progress. Write to a temporary name in the same folder, check it, then rename it.

## The window

One main window, native KDE look, no custom theme.

- **Left:** folder picker with New folder, document name, then settings. Folder comes first because it sets everything below it.
- **Center:** a grid of thumbnails in reading order, filling in as pages arrive. Double-click opens the page larger.
- **Top:** Scan, Finish, Open.
- **Finish** saves the document in the chosen folder. There is no separate export step.
- **Bottom:** scanner status, page count, and a link to the last saved document.

Behavior:

- Searching for the scanner starts at launch and doesn't block anything. If none is found, say to check the lid and USB cable, and offer Search again.
- There is no "new document" step. With the app open and a folder picked, pressing the scanner's button starts scanning.
- Scan settings lock once a document has its first page. Folder, name, Rotate, Save as and Keep raw images stay open until it's saved.
- With face-up loading, each new page is inserted at the start of its load, so the grid is always in reading order.
- Errors say what happened and what to do next. Keep the raw `scanimage` output in a log the user can open.
- Closing the window during a load asks first. Ctrl+C in the terminal closes the app cleanly.

## Tests

`tests/fake_bin/scanimage` stands in for the real program. Tests put it first on `PATH`. It must be able to: list devices including a webcam and junk output, find nothing, report the button pressed or not, produce numbered pages, stop on an empty feeder with a nonzero exit, fail to open N times and then work, and hang partway through a load.

Cover at least:

- Exact `scanimage` arguments for each combination of settings
- Order after two face-up loads and two face-down loads
- Front and back rotation, checked by the position of a marker in the image, not just by the angle stored
- The hang, busy, empty and odd-page cases
- `document.json` survives being closed and reopened
- Stack, Load and Sheet modes produce the right documents, face up and face down
- With raw images off, only the finished file is left, and nothing is deleted if saving or the page-count check fails
- With raw images on, they land in `raw/Name/`
- Automatic numbering, and never overwriting
- Recovering an unsaved document
- Nothing is left running after the app is killed during a load
- The engine imports without PySide6 installed

UI tests can run with `QT_QPA_PLATFORM=offscreen`.

## Milestones

Stop after each one, summarize the design choices, and give exact steps for trying it on the real scanner.

1. **Engine, no window.** `settings.py`, `scanner.py`, `document.py`, the fake scanner and tests. Include `python -m unstapled.scanner --list` and a minimal command-line scan, so it can be tried on hardware early.
2. **Filing and saving.** `library.py` and `export.py`: folders, names, the three document modes, raw images on or off, recovery.
3. **Window.** Folder picker, settings, status, Scan and Finish, with a live page count.
4. **Thumbnails.** The live grid and the larger page view.
5. **Finish.** Settings remembered per folder, reopening documents, recovery prompt.

The README comes later. Don't write one yet.

## Credits, for the README later

No code was copied from these projects, but their findings made this one possible:

- allardvdb, [ix500-linux](https://github.com/allardvdb/ix500-linux): one-button scanning on Linux
- alexpach, [fujitsu-scansnap-aiex-edition](https://github.com/alexpach/fujitsu-scansnap-aiex-edition): button handling and the auto-crop hang
- Rida Ayed, [Setup a Fujitsu ix500 scanner on Linux](https://ridaayed.com/posts/setup_fujitsu_ix500_scanner_linux/): settings for long pages
- m. allan noah and the [SANE project](http://www.sane-project.org/): the scanner driver

ScanSnap is a trademark of its owner. The README should say this project isn't affiliated with it.

## Later: the booklet splitter (v0.3)

In a stapled booklet, each unfolded sheet carries two pages per side that aren't neighbors. With `S` sheets, there are `N = 4 * S` pages. Counting sheets from the outermost as `s = 0`:

| Side | Left half | Right half |
|---|---|---|
| Front (outside) | `N - 2s` | `2s + 1` |
| Back (inside) | `2s + 2` | `N - 2s - 1` |

For 48 pages, the outer sheet is 48 and 1 on the front, 2 and 47 on the back.

This is why `document.json` should let one raw image supply more than one page: leave room for an optional crop rectangle on each page.
