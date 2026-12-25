# Studio QA checklist — native Stud UI (Luau) variant

> **Honest status:** the three Luau files compile with the official Luau
> compiler (0.751) and were statically audited against the kit's
> `references/checklist.md`, `examples/06_MenuController.client.luau` and the
> kit sources. **They have NOT been run inside Roblox Studio from this
> environment** — this page is the exact script for your first in-Studio run.
> Nothing here claims runtime verification that did not happen.

## Static audit summary (done 2026-12-25, against kit master)

| Call we make | Kit source of truth | Verdict |
|---|---|---|
| `UI.ScreenGui(name, 11, {Parent=…})` | `StudUI.luau` `UI.ScreenGui` (creates `Sons` + `Basculer`) | ✅ |
| `UI.Window(gui, {Size=1050×620, Title, Header="blue", Icon, Visible=true})` | `UI.Window` returns `{Fenetre, Entete, Corps, Fermer, WindowScale, HeaderHeight…}`; forces `Visible=false` at runtime | ✅ (controller calls `menu.Open()`) |
| `UI.Button(…, {Style="Chunky", Theme, Size, Position, AnchorPoint, Text, FixedTextSize, Icon, IconLayout="Top", ZIndex})` | `UI.Button`: `IconLayout ("Left" default \| "Top" \| "Big")`, AnchorPoint honored | ✅ |
| `UI.Pill(parent, text, {Name, Width, Height, Position, AnchorPoint, TextSize, ZIndex})` | `UI.Pill`; text label child named `Texte` | ✅ |
| `UI.ScrollList(…, {Name, Size, Position, Padding, PadTop, PadLeft, PadRight})` | `UI.ScrollList` | ✅ |
| `UI.InsetBox(…, {Name, Size, Position, Transparency})` | `UI.InsetBox` reads `p.Name` | ✅ |
| `UI.Text / UI.ShadowText(…, {Font="Bold", AlignX, AlignY, TextSize})` | `UI.Text` maps `Font` string → `UI.Fonts[…]`; ShadowText returns the main TextLabel | ✅ (wrap fixed: kit Text doesn't wrap by default) |
| `UI.ProductCard(list, {Name, LayoutOrder, Width=1000, Height=158, Title, Rarity, Description, Stock, Price="FREE", Icon, Product})` | `UI.ProductCard` reads `p.Width/p.Height`; price button child named `AchatArgent` | ✅ |
| `UI.ProgressBar(card, {Size, Position, Progress, Text, Max=17, ZIndex})` | `UI.ProgressBar` (`p.Max` → constraint) | ✅ |
| `UI.SetDisabled(btn, bool)` | `UI.SetDisabled` (StudUI.luau:562) | ✅ |
| `Icons.Get("Item/Gift/Green Gift 1st Outline")` etc. | Flat keys verified in `CheckUIIcons.luau` (`Item/Gift/…`, `Main/Star/…`, `Item/Clock/…`, `Item/Shield/…`, `Item/Lock/…`, `Main/Settings/Settings 1 1st Outline`, `Main/Magnifying Glass/…`) | ✅ |
| `Motion.Window(gui, fenetre)` → `{Open, Close, Toggle}` | `StudMotion.M.Window` returns `menu`; **auto-connects `Basculer`→`Toggle` and the X button internally** | ⚠️ fixed: controller no longer connects Basculer itself (double-toggle bug) |
| `Motion.BindResponsive(fenetre.WindowScale)` | `M.BindResponsive(uiScale, size?, anim?)`; `M.ScreenScale()` is the 1050×620 clamp 0.52–1.18 | ✅ |
| `Motion.BindButton(btn, 1.05, sounds)` | `M.BindButton(button, hover?, sounds?, onActivated?)` | ✅ |
| `Motion.CreateSounds(gui.Sons)` / `Motion.Play(sounds, "Achat", 1)` | `M.CreateSounds`; `M.Play = play` alias | ✅ |
| `Motion.SelectTab(tabs, active, 6, basePositions)` | `M.SelectTab(tabs, active, slide?, basePositions)` | ✅ |
| `Motion.Float(obj, text, color)` / `Motion.Shake(obj)` | `M.Float` / `M.Shake` | ✅ |
| `Motion.ShowBanner(banner, 3, sounds)` | `M.ShowBanner(banner, duration?, sounds?)` — expects a GuiObject whose `Texte` child it scales | ✅ |
| `Motion.Abbreviate(n)` / `Motion.Duration(s)` | `M.Abbreviate` / `M.Duration` | ✅ |
| `Motion.SpinSunbursts(fenetre, 20)` | spins descendants named `Soleil` — kit `ProductCard` has **no** Soleil child (that's `ItemSlot`/shop panels) | ✅ harmless no-op on cards; first-run visual check: rarity panel is static by kit design |

Bugs found & fixed during audit: (1) double `Basculer` connection in the
controller; (2) builder tabs (6×146px) overlapped the Refresh button — now
7 tabs × 118px ending at x=876, Refresh at x=886; (3) missing `Unverified`
tab in the builder + allowlist in the server script; (4) watchlist label
needed `TextWrapped = true`.

## First in-Studio run — step by step

Prerequisites: the kit's three ModuleScripts, this repo's backend running,
and Allow HTTP Requests (step 6). Keep the Output window open throughout.

1. **Start the backend** on the same machine as Studio:
   `python run.py`, then confirm <http://localhost:8000/api/health> answers
   in a browser and the Live Feed has items (press Refresh in the web UI if
   the DB is empty).
2. **Install the kit** in an (empty or your) place: `StudUI`, `StudMotion`,
   `CheckUIIcons` as **ModuleScripts directly in `ReplicatedStorage`**
   (clone <https://github.com/TemporaryLooker22/Stud-UI-Clean-Roblox> or
   Rojo-map its `src/`).
3. **Run the builder once in Edit mode.** Put `UGCMonitor.luau` in
   `ServerStorage.UGCUI`, then in the command bar:
   ```lua
   local build = require(game.ServerStorage.UGCUI.UGCMonitor)
   build(require(game.ReplicatedStorage.StudUI),
         require(game.ReplicatedStorage.CheckUIIcons),
         game.StarterGui)
   ```
   Expected: `StarterGui.UGCMonitor` ScreenGui appears with `Fenetre`
   (1050×620) inside; the window is **invisible in Edit mode** — this is
   correct (`Motion.Window` hides it and the controller opens it at runtime).
4. **Add the controller:** insert a **LocalScript as a child of the
   `UGCMonitor` ScreenGui** and paste `UGCMonitorController.client.luau`.
   (It must be *inside* the ScreenGui — it asserts `script.Parent` is one.)
5. **Add the server bridge:** insert a plain **Script** (not LocalScript,
   not ModuleScript) in `ServerScriptService` with
   `UGCMonitorServer.server.luau`. Set `BACKEND_URL` at its top:
   `http://localhost:8000` for same-machine Studio testing; an HTTPS URL
   for a published experience (game servers cannot reach your localhost).
6. **Game Settings → Security → Allow HTTP Requests = ON.** Restart the
   Studio session after changing it.
7. **Press Play (F5).** Expected sequence: Output prints
   `[UGC Monitor] server bridge ready`; the window bounces open (Back-Out
   0.86→1, world blur 18, FOV +8); blue stud header with the tilted gift
   icon overflowing top-left; tab row (Live Feed/New/Watchlist/Unverified/
   Almost Gone/Sold Out/Settings) + green Refresh; first cards render with
   thumbnail (or fallback gift), rarity line, claim description, stock
   text, progress bar, status sticker pill, FREE button. Data arrives via
   RemoteEvent within a couple of seconds.
8. **Interact:** click tabs (slide + tint + click sound), Refresh (floating
   "Updated!"), FREE (floats "FREE!" and opens the catalog page —
   `GuiService:OpenBrowserWindow` may be restricted in Studio Play; in a
   published client it opens the browser), Play game when the card shows a
   `via …` badge (gray disabled button otherwise), creator chips filter
   the list, X or Escape closes (blur/FOV restore), reopening works via
   the gui's `Basculer` event from any HUD button you wire yourself.
9. **Settings tab:** list swaps to the inset panel; `−`/`+` adjust the poll
   interval and POST it to the backend — verify the web UI's Settings page
   shows the new interval; watchlist text lists current creators
   (read-only here; editing lives in the web UI / API by design).

## If X is broken, check Y

| Symptom | Check |
|---|---|
| `StudUI is not a valid member of ReplicatedStorage "…"` / infinite yield on `WaitForChild("StudUI")` | Kit ModuleScripts must sit **directly** in `ReplicatedStorage` with exact names `StudUI`, `StudMotion`, `CheckUIIcons` (not nested in a folder, not renamed). |
| Server Output: backend fetch failed / `HttpService: … is not allowed` | **Allow HTTP Requests** is OFF (step 6), or `BACKEND_URL` host unreachable from the game server. Test the URL in a browser on the same machine; in a published place use HTTPS, never localhost. |
| Controller asserts `RemoteEvents missing` after 20 s | Server Script isn't running: it must be a **Script in ServerScriptService** creating `UGCData`/`UGCPeticion` in ReplicatedStorage. A LocalScript/ModuleScript copy won't create them. Look for the `[UGC Monitor] server bridge ready` print. |
| Nothing renders / assert `must live inside the UGCMonitor ScreenGui` | Controller LocalScript is not a **child of the generated ScreenGui** (step 4), or the builder was run into a different parent than StarterGui and you pasted the controller elsewhere. |
| Window is tiny/huge or blurry; `WindowScale` errors | `BindResponsive` needs the `WindowScale` UIScale that `UI.Window` creates **inside Fenetre**. If you hand-built or renamed Fenetre, re-run the builder. Expected scaling: `clamp(min(vw/1050, vy/620), 0.52, 1.18)` — small screens legitimately shrink to 0.52. |
| Window opens but list stays empty; Refresh shakes + banner "No answer from server bridge" | Backend down or DB empty: `curl localhost:8000/api/health`, then `POST /api/poll` or press Refresh in the web UI. Server-script Output shows the same health failures every 60 s. |
| Tabs look squashed / Refresh overlaps Settings | You ran an older cached builder: re-run step 3 from the current `UGCMonitor.luau` (7×118px layout). Delete the old StarterGui ScreenGui first so nothing duplicates. |

## Reporting back

After your first run, note in this repo (issue or commit): Studio version,
whether step 7 matched the expected visual, and any Output errors with the
step number you were on. The web UI remains fully functional regardless —
the Luau variant is a bridge, not a dependency.
