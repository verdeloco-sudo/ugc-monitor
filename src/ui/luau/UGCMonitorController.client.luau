--[[
	UGCMonitorController — LocalScript placed INSIDE the generated
	"UGCMonitor" ScreenGui (StarterGui).

	Runtime wiring, following kit example 06:
	  * Motion.Window open/close/toggle (blur 18, FOV +8, other GUIs hidden)
	  * Motion.BindResponsive on the WindowScale (1050x620 reference)
	  * Motion.CreateSounds + BindButton on every 3D button (hover/press)
	  * Motion.SpinSunbursts, Motion.SelectTab, Float/Shake/ShowBanner feedback
	  * Data: this client CANNOT call HttpService:GetAsync (server-only API),
	    so it talks to UGCMonitorServer.server.luau over RemoteEvents:
	        FireServer(tab)            -> request a tab
	        "UGCData" OnClientEvent(tab, json)  -> server response
	    Rendering builds UI.ProductCard (Price = "FREE") + stock ProgressBar
	    + status Pill badge + Play game / catalog buttons per item.
]]
local HttpService = game:GetService("HttpService") -- JSONDecode/Encode only (pure, client-safe)
local ReplicatedStorage = game:GetService("ReplicatedStorage")
local GuiService = game:GetService("GuiService")

local UI = require(ReplicatedStorage:WaitForChild("StudUI"))
local Icons = require(ReplicatedStorage:WaitForChild("CheckUIIcons"))
local Motion = require(ReplicatedStorage:WaitForChild("StudMotion"))

local gui = script.Parent
assert(gui:IsA("ScreenGui"), "UGCMonitorController must live inside the UGCMonitor ScreenGui")
local fenetre = gui:WaitForChild("Fenetre")
local corps = fenetre:WaitForChild("Corps")
local list = corps:WaitForChild("ListeProduits")
local chipsFrame = corps:WaitForChild("ChipsCreateurs")
local settingsPanel = corps:WaitForChild("Parametres")
local banner = corps:WaitForChild("Bandeau")
local pollPill = corps:FindFirstChild("MinuteurPoll", true)
local refreshBtn = corps:WaitForChild("Rafraichir")

-- RemoteEvents are created by UGCMonitorServer in ReplicatedStorage.
local dataEvent = ReplicatedStorage:WaitForChild("UGCData", 20)
local requestEvent = ReplicatedStorage:WaitForChild("UGCPeticion", 20)
assert(dataEvent and requestEvent, "UGCMonitorServer Script must be running (RemoteEvents missing)")

local MAX_CARDS = 40

local sounds = Motion.CreateSounds(gui:WaitForChild("Sons"))
local menu = Motion.Window(gui, fenetre)
Motion.BindResponsive(fenetre:WaitForChild("WindowScale"))

-- declared before every closure that reads/writes them (Lua scoping!)
local currentTab = "feed"
local currentItems = {}
local currentCreator = nil
local intervalMinutes = nil -- learned from server meta; +/- buttons adjust from it

-- NOTE (studio audit): Motion.Window ALREADY connects gui.Basculer to
-- menu.Toggle internally (StudMotion.luau, end of M.Window). Do not connect
-- Basculer again here or every toggle would fire twice (open+close flicker).
-- menu.Open() is called explicitly after the first data request below.

-- ---------------------------------------------------------------------------
-- helpers
-- ---------------------------------------------------------------------------
local function rarityFor(item)
	if item.status == "sold_out" or item.status == "ended" then
		return "Common", "Sold out"
	elseif item.status == "almost_gone" then
		return "Mythic", "Almost gone"
	elseif item.brand then
		return "Legendary", "Brand drop"
	elseif item.status == "new" then
		return "Rare", "New drop"
	end
	return "Uncommon", "Live"
end

local function truncate(text, maxLen)
	if #text <= maxLen then
		return text
	end
	return text:sub(1, maxLen - 1) .. "…"
end

local function openUrl(url)
	local ok = pcall(function()
		GuiService:OpenBrowserWindow(url)
	end)
	if not ok then
		banner.Texte.Text = "Open: " .. url
		Motion.ShowBanner(banner, 3, sounds)
	end
end

local function bindAllButtons(root)
	for _, d in root:GetDescendants() do
		if d:IsA("ImageButton") and d:FindFirstChild("ButtonScale") and not d:GetAttribute("Bound") then
			d:SetAttribute("Bound", true)
			Motion.BindButton(d, if d:FindFirstChild("Face") then 1.05 else 1.06, sounds)
		end
	end
end

local function clearCards()
	for _, child in list:GetChildren() do
		if child:IsA("Frame") then
			child:Destroy()
		end
	end
end

local function filterByCreator(items)
	if not currentCreator then
		return items
	end
	local out = {}
	for _, item in items do
		if item.creator_name == currentCreator then
			table.insert(out, item)
		end
	end
	return out
end

local function addCardExtras(card, item, stockFraction)
	local total = item.total_quantity
	local remaining = item.units_remaining

	-- Stock progress bar (between rarity line and stock text).
	UI.ProgressBar(card, {
		Name = "StockBar",
		Size = Vector2.new(330, 18),
		Position = UDim2.fromOffset(176, 98),
		Progress = stockFraction or 0,
		Text = string.format(
			"%s / %s",
			Motion.Abbreviate(remaining or 0),
			Motion.Abbreviate(total or 0)
		),
		Max = 17,
		ZIndex = 6,
	})

	-- Status sticker pill, tilted like the kit's stickers.
	local label = nil
	if item.status == "sold_out" or item.status == "ended" then
		label = "SOLD OUT"
	elseif item.status == "almost_gone" then
		label = "LOW STOCK"
	elseif item.status == "new" then
		label = "NEW"
	elseif item.brand then
		label = "BRAND"
	end
	if label then
		local badge = UI.Pill(card, label, {
			Name = "StatutBadge",
			Width = 140,
			Height = 28,
			Position = UDim2.fromOffset(1000 - 84, 16),
			AnchorPoint = Vector2.new(0.5, 0.5),
			TextSize = 17,
			ZIndex = 12,
		})
		badge.Rotation = -8
	end

	-- Play game (blue = primary navigation). Disabled gray when the
	-- catalog payload carried no rootPlaceId for this item.
	local playBtn = UI.Button(card, {
		Name = "Jouer",
		Style = "Chunky",
		Theme = if item.game_url then "blue" else "gray",
		Size = Vector2.new(142, 49),
		Position = UDim2.fromOffset(1000 - 239, 158 - 34),
		Text = if item.game_url then "Play game" else "No game link",
		FixedTextSize = 24,
		ZIndex = 7,
	})
	if item.game_url then
		playBtn.Activated:Connect(function()
			Motion.Float(playBtn, "Joining…", UI.Colors.Highlight)
			openUrl(item.game_url)
		end)
	else
		UI.SetDisabled(playBtn, true)
		-- deliberately no Float here: this runs per-card at render time
	end

	-- The FREE cash button (built by ProductCard as "AchatArgent") opens
	-- the catalog page and celebrates with floating feedback.
	local freeBtn = card:FindFirstChild("AchatArgent")
	if freeBtn then
		freeBtn.Activated:Connect(function()
			Motion.Float(freeBtn, "FREE!", UI.Colors.FloatSuccess)
			openUrl(item.catalog_url)
		end)
		if item.status == "sold_out" or item.status == "ended" then
			UI.SetDisabled(freeBtn, true)
		end
	end
end

local function renderItems(items)
	clearCards()
	local count = math.min(#items, MAX_CARDS)
	for i = 1, count do
		local item = items[i]
		local rarity = rarityFor(item)
		local remaining = item.units_remaining
		local total = item.total_quantity
		local frac = nil
		if total and remaining then
			frac = math.clamp(remaining / total, 0, 1)
		end
		local icon = item.thumbnail_url
		if not icon or icon == "" then
			icon = Icons.Get("Item/Gift/Green Gift 1st Outline")
		end
		local card = UI.ProductCard(list, {
			Name = "Carte_" .. tostring(item.id),
			LayoutOrder = i,
			Width = 1000,
			Height = 158,
			Title = item.name or ("Item " .. tostring(item.id)),
			Rarity = rarity,
			Description = truncate(item.claim_method or "", 110),
			Stock = "Stock x" .. Motion.Abbreviate(remaining or 0),
			Price = "FREE",
			Icon = icon,
			Product = tostring(item.id),
		})
		addCardExtras(card, item, frac)
	end
	bindAllButtons(list)
	Motion.SpinSunbursts(fenetre, 20)
end

local function renderChips(watchlist)
	for _, child in chipsFrame:GetChildren() do
		if child:IsA("GuiButton") then
			child:Destroy()
		end
	end
	for i, w in ipairs(watchlist) do
		local name = w.creator_name or ""
		local width = math.clamp(40 + #name * 11, 120, 260)
		local chip = UI.Button(chipsFrame, {
			Name = "Chip_" .. i,
			Style = "Chunky",
			Theme = "purple",
			Size = Vector2.new(width, 40),
			Text = truncate(name, 22),
			FixedTextSize = 18,
			LayoutOrder = i,
			ZIndex = 6,
		})
		chip.Activated:Connect(function()
			currentCreator = if currentCreator == name then nil else name
			Motion.Float(chip, currentCreator or "All creators", UI.Colors.Highlight)
			renderItems(filterByCreator(currentItems))
		end)
	end
	bindAllButtons(chipsFrame)
end

-- ---------------------------------------------------------------------------
-- server responses ("meta" carries {stats=..., watchlist=...})
-- ---------------------------------------------------------------------------
local pendingAnnounce = false

local function applyMeta(meta)
	if type(meta) ~= "table" then
		return
	end
	local stats = meta.stats
	if type(stats) == "table" and stats.poll_interval_minutes then
		intervalMinutes = stats.poll_interval_minutes
	end
	if type(stats) == "table" and pollPill then
		local texte = pollPill:FindFirstChild("Texte", true)
		if texte then
			texte.Text = string.format(
				'Poll every <font color="#FFD23F">%s</font>',
				Motion.Duration((stats.poll_interval_minutes or 5) * 60)
			)
		end
		local intervalTexte = settingsPanel:FindFirstChild("IntervalleValeur", true)
		if intervalTexte and intervalTexte:IsA("TextLabel") then
			intervalTexte.Text = "Every " .. math.floor(stats.poll_interval_minutes or 5) .. " min"
		end
	end
	local watch = meta.watchlist
	if type(watch) == "table" and type(watch.items) == "table" then
		local lines = {}
		for _, w in watch.items do
			table.insert(
				lines,
				"• " .. (w.creator_name or "?") .. "  (" .. (w.reason or "manual") .. ")"
			)
		end
		local wl = settingsPanel:FindFirstChild("WatchlistTexte")
		if wl then
			wl.Text = table.concat(lines, "\n")
		end
		renderChips(watch.items)
	end
end

local function requestTab(tab)
	currentTab = tab
	requestEvent:FireServer(tab)
end

dataEvent.OnClientEvent:Connect(function(tab, jsonString)
	if type(jsonString) ~= "string" then
		return
	end
	local ok, payload = pcall(function()
		return HttpService:JSONDecode(jsonString)
	end)
	if not ok or type(payload) ~= "table" then
		return
	end
	if tab == "meta" then
		applyMeta(payload)
		return
	end
	if tab ~= currentTab then
		return -- stale response for a tab the user already left
	end
	if type(payload.items) ~= "table" then
		return
	end
	currentItems = payload.items
	renderItems(filterByCreator(currentItems))
	if pendingAnnounce then
		pendingAnnounce = false
		Motion.Float(refreshBtn, "Updated!", UI.Colors.FloatSuccess)
		Motion.Play(sounds, "Achat", 1)
	end
end)

-- No response within 8s = backend/server bridge unreachable: say so.
task.spawn(function()
	while gui.Parent do
		task.wait(8)
		if pendingAnnounce then
			pendingAnnounce = false
			Motion.Shake(refreshBtn)
			banner.Texte.Text = "No answer from server bridge — run: python run.py"
			Motion.ShowBanner(banner, 3, sounds)
		end
	end
end)

-- ---------------------------------------------------------------------------
-- tabs + refresh + settings wiring
-- ---------------------------------------------------------------------------
local tabs = {}
for _, child in corps:GetChildren() do
	if child:IsA("ImageButton") and child:GetAttribute("Tab") and child:GetAttribute("Tab") ~= "refresh" then
		table.insert(tabs, child)
	end
end
table.sort(tabs, function(a, b)
	return a.Position.X.Offset < b.Position.X.Offset
end)
local tabBase = {}
for i, tabBtn in ipairs(tabs) do
	tabBase[i] = tabBtn.Position
end

for _, tabBtn in ipairs(tabs) do
	tabBtn.Activated:Connect(function()
		local tab = tabBtn:GetAttribute("Tab")
		Motion.SelectTab(tabs, tabBtn, 6, tabBase)
		if tab == "settings" then
			list.Visible = false
			chipsFrame.Visible = false
			settingsPanel.Visible = true
			requestEvent:FireServer("feed") -- meta refresh rides along
		else
			settingsPanel.Visible = false
			list.Visible = true
			chipsFrame.Visible = true
			requestTab(tab)
		end
	end)
end

refreshBtn.Activated:Connect(function()
	pendingAnnounce = true
	requestTab(currentTab == "settings" and "feed" or currentTab)
end)

local function bumpInterval(delta)
	local base = intervalMinutes or 5
	local next = math.clamp(math.floor(base + delta), 1, 1440)
	intervalMinutes = next
	requestEvent:FireServer("set_interval", next)
end
settingsPanel:WaitForChild("IntervallePlus").Activated:Connect(function()
	bumpInterval(1)
end)
settingsPanel:WaitForChild("IntervalleMoins").Activated:Connect(function()
	bumpInterval(-1)
end)

bindAllButtons(fenetre)
Motion.SpinSunbursts(fenetre, 20)

-- first paint, then re-request the current tab every 60 s (the Python
-- backend polls Roblox itself every 5 minutes; this only re-reads results)
requestTab("feed")
menu.Open()
task.spawn(function()
	while gui.Parent do
		task.wait(60)
		requestTab(currentTab == "settings" and "feed" or currentTab)
	end
end)
