# What works in each app

Notes on behavior that an app's UI does not reveal. They cover Cocoa apps in general (live-proven on TextEdit), Lightroom Classic (sliders live-proven, the rest unproven live) and TextEdit. App and macOS updates can change any of it, so read back after every action.

## Cocoa apps, target not frontmost (observed on TextEdit)

| Action | Background | Instead |
|---|---|---|
| See a covered window | works with `screenshot(target='window:<id>')`, and other documents of the app are not painted in | — |
| Plain and Unicode text, `return`, `backspace`, `shift+<letter>` | works, into the window named by `window=` | `type_text(ref=)` or `set_value` on a known field |
| Arrows, `shift`/`alt`/`cmd`+arrows, `ctrl+a`, `ctrl+e` | works (the text view handles them itself) | — |
| `cmd+a`, `cmd+z`, `cmd+b`, `cmd+s`, `cmd+w` | ignored, because they are menu key equivalents, which an inactive app skips | `select_text(0, -1)` for select all, **gated foreground** for the rest |
| Place the caret or select text | works with `select_text` | — |
| Click, double-click, drag | ignored by TextEdit | `press_element`, `select_text`, or **gated foreground** |
| Menu item that needs a document (Select All, Paste, Find) | refused as disabled while the app is inactive | `select_text`, `set_value`, or **gated foreground** |
| Menu item that opens a panel | presses, but the panel stays hidden until the app is active | **gated foreground** |
| Close a window | `press_element` on its close button (`AXCloseButton` from `find_elements`) works without activating. An edited document then shows the save sheet, answered by `press_element` | — |
| AXPress on the zoom button | works and activates the app, and the server gives the user's app back | a shortcut or menu |

When keys are aimed at a document other than the app's main window, the server makes it main for the action and restores the earlier main window afterwards, unless a dialog opened.

## Lightroom Classic (sliders live-proven, the rest unproven live)

- **Develop sliders take `set_value` in the background.** This is the primary route. `menu(app='Lightroom Classic', path='Window > Develop')` opens Develop while Lightroom is inactive. Sliders are untitled. `find_elements(app, text='Exposure')` gives the label (identifier `Exposure2012`), and the slider is the `AXSlider` on the same row (same centre y), from `find_elements(app, role='slider', max_results=80)`, since Develop has more sliders than the default 30. Values are numbers (`0.1` = +0.10 EV), and some (such as Temp) use a different scale from the on-screen label, so read `previous_value`. Check the photo first, because the edit lands on every selected photo.
- **Undo in the background is `revert_value(ref)`.** Edit › Undo is disabled and `cmd+z` is ignored while Lightroom is inactive. `revert_value` with the ref that `set_value` returned puts the original value back and reads it back (`restored: true`). History keeps the extra steps, while the setting ends where it started. It holds for the same photo and only while nobody else has moved the slider. When the slider shows anything other than your last `set_value` (another photo selected, or the user dragged it), it refuses and writes nothing, so read the value and set it explicitly. Removing the History steps takes **gated foreground** `key('cmd+z', app=..., mode='foreground')` once per step, with a read-back after each, and only with the user's agreement. Treat `revert_value` as unproven live.
- **Halation is the Glow section** of the Effects panel, with Style (Streak or Halation), Amount, Range, Spread, Warmth, Direction and Softness. All take `set_value` in the background like the Basic sliders. Try it before any mask recipe.
- **Darken a backdrop with the Color Mixer.** Lowering HSL Luminance for the backdrop's hues (for example Purple, Magenta, Blue for a magenta backdrop) darkens it in the background, with no mask.
- **Re-find refs after panel changes.** Opening or collapsing a panel rebuilds the Develop controls, and long sessions pass the server's limit of 2000 refs, so run `find_elements` for the slider again before reusing an old ref.
- **Stacks hide photos.** A collapsed stack shows one thumbnail with a count badge, and arrows, Sync and Select All skip its hidden members. Read the filmstrip header (the photo and selection counts) before and after batch work, and expand stacks (Photo › Stacking) when a photo is missing.
- **Filters and selection decide the scope.** The filmstrip filter (for example "Flagged") decides what arrows reach, and a multi-selection decides what a rating or edit touches. Read both from the screenshot first.
- **Popups block silently.** Auto features (Select Subject, AI masks) raise boxes such as "No subject detected", and every later key goes into the box. Check `new_dialogs` after each Develop action, including save panels from export.
- **Menus and shortcuts need focus.** While Lightroom is inactive only Apple, File, Edit, Window and Help exist over accessibility, and its shortcuts (ratings, flags, `X` reject, Develop commands) are menu key equivalents. They are **gated foreground** work. A stray single key in a foreground burst rates or rejects a photo, so keep bursts short and read back after each.
- **Develop is custom-drawn.** Controls without an `AXSlider` (curves, the image itself) need **gated foreground** drags.
- **Masks are foreground only.** The Masking panel (Select Background, Range, Brush) is absent from accessibility while Lightroom is in the background. It is **gated foreground** work, done while the user is idle and with their agreement.
- **Panels are separate windows.** Window capture skips hidden ones, and some capture as solid black (the response says which it skipped). Screenshot the main window (`window:Lightroom Classic`) rather than a panel's id, and trust it over `list_windows` counts.

## TextEdit

- Launching it raises an Open panel. AppleScript `make new document` creates a document without activating the app.
- The close sheet's "Don't Save" button is titled **Delete** on a document that was never saved. Press it by identifier with `press_element(app='TextEdit', identifier='DontSaveButton')`, and only for a document you created.
- Auto-capitalisation can rewrite typed text ("monday" → "Monday"), so read back with `read_value`.
- Right after TextEdit activates itself, its accessibility window list can omit windows for a few seconds. Re-read before concluding that a window is gone.
