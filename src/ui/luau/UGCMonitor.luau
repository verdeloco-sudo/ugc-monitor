--[[
	UGCMonitor — builder for the Roblox Free-UGC Event Monitor (Option C bridge).

	Builds the REAL Stud UI Clean Roblox window (1050x620, blue stud header,
	overflowing tilted gift icon, dark glass body) with Live Feed / New /
	Almost Gone / Watchlist / Sold Out tabs, a Refresh button, a next-poll
	pill, the product-card list and a Settings panel. Data filling is done
	at runtime by UGCMonitorController.client.luau (Motion wiring + HTTP).

	Run once in Edit mode (command bar or MCP execute_luau) to generate the
	UI into StarterGui, exactly like the kit examples:

		local build = require(game.ServerStorage.UGCUI.UGCMonitor)
		build(require(game.ReplicatedStorage.StudUI),
		      require(game.ReplicatedStorage.CheckUIIcons),
		      game.StarterGui)

	Prerequisites in the place: StudUI, StudMotion, CheckUIIcons ModuleScripts
	in ReplicatedStorage (clone https://github.com/TemporaryLooker22/Stud-UI-Clean-Roblox
	or Rojo-map its src/ folder), plus this file, the controller LocalScript
	inside the generated ScreenGui, and UGCMonitorServer.server.luau as a
	Script in ServerScriptService (HttpService is server-only in Roblox;
	see README "Roblox Studio setup").
]]
return function(UI, Icons, parent)
	local gui = UI.ScreenGui("UGCMonitor", 11, { Parent = parent })

	-- Main window: UI.Window(gui, { Size = 1050x620, Header = "blue", ... })
	local win = UI.Window(gui, {
		Size = Vector2.new(1050, 620),
		Title = "UGC Monitor",
		Header = "blue",
		Icon = Icons.Get("Item/Gift/Green Gift 1st Outline"),
		Visible = true,
	})
	local Corps = win.Corps

	-- Next-poll pill straddling the header/body seam.
	local pollPill = UI.Pill(Corps, 'Next poll in <font color="#FFD23F">--:--</font>', {
		Name = "MinuteurPoll",
		Width = 300,
		Height = 30,
		Position = UDim2.fromOffset(525, 0),
		AnchorPoint = Vector2.new(0.5, 0.5),
		ZIndex = 20,
	})

	-- Feedback banner (shown by Motion.ShowBanner); hidden until used.
	local banner = UI.Pill(Corps, "", {
		Name = "Bandeau",
		Width = 560,
		Height = 36,
		Position = UDim2.fromOffset(525, 44),
		AnchorPoint = Vector2.new(0.5, 0.5),
		ZIndex = 50,
	})
	banner.Visible = false

	-- Filter tabs: Chunky blue buttons, icon on top (IconLayout = "Top").
	-- 7 tabs at 118px + 6px gap end at x=876, clear of Refresh (x=886).
	-- (Audit fix: the previous 6x146px layout overlapped the Refresh button.)
	local tabDefs = {
		{ Name = "Onglet_LiveFeed", Tab = "feed", Text = "Live Feed", Icon = "Item/Gift/Green Gift 1st Outline", Theme = "blue" },
		{ Name = "Onglet_New", Tab = "new", Text = "New", Icon = "Main/Star/Golden Star 1st Outline", Theme = "blue" },
		{ Name = "Onglet_Watchlist", Tab = "watchlist", Text = "Watchlist", Icon = "Item/Shield/Shield 1st Outline", Theme = "blue" },
		{ Name = "Onglet_Unverified", Tab = "unverified", Text = "Unverified", Icon = "Main/Magnifying Glass/Magnifying Glass 1st Outline", Theme = "blue" },
		{ Name = "Onglet_AlmostGone", Tab = "almost_gone", Text = "Almost Gone", Icon = "Item/Clock/Clock 1st Outline", Theme = "blue" },
		{ Name = "Onglet_SoldOut", Tab = "sold_out", Text = "Sold Out", Icon = "Item/Lock/Lock 1st Outline", Theme = "gray" },
		{ Name = "Onglet_Settings", Tab = "settings", Text = "Settings", Icon = "Main/Settings/Settings 1 1st Outline", Theme = "yellow" },
	}
	local tabs = {}
	for i, def in ipairs(tabDefs) do
		local b = UI.Button(Corps, {
			Name = def.Name,
			Style = "Chunky",
			Theme = def.Theme,
			Size = Vector2.new(118, 64),
			Position = UDim2.fromOffset(14 + (i - 1) * 124, 12),
			AnchorPoint = Vector2.new(0, 0),
			Text = def.Text,
			FixedTextSize = 16,
			Icon = Icons.Get(def.Icon),
			IconLayout = "Top",
			ZIndex = 6,
		})
		b:SetAttribute("Tab", def.Tab)
		table.insert(tabs, b)
	end

	-- Refresh: chunky green = confirm/money semantics (header right side).
	local refresh = UI.Button(Corps, {
		Name = "Rafraichir",
		Style = "Chunky",
		Theme = "green",
		Size = Vector2.new(150, 64),
		Position = UDim2.fromOffset(1050 - 164, 12),
		AnchorPoint = Vector2.new(0, 0),
		Text = "Refresh",
		FixedTextSize = 26,
		ZIndex = 6,
	})
	refresh:SetAttribute("Tab", "refresh")

	-- Creator filter chips row (purple, like the Robux/skip semantics);
	-- the controller creates one UI.Button per watchlist creator here.
	local chips = Instance.new("Frame")
	chips.Name = "ChipsCreateurs"
	chips.BackgroundTransparency = 1
	chips.Size = UDim2.fromOffset(1022, 42)
	chips.Position = UDim2.fromOffset(14, 84)
	chips.ZIndex = 5
	chips.Parent = Corps
	local chipsLayout = Instance.new("UIListLayout")
	chipsLayout.FillDirection = Enum.FillDirection.Horizontal
	chipsLayout.SortOrder = Enum.SortOrder.LayoutOrder
	chipsLayout.Padding = UDim.new(0, 8)
	chipsLayout.Parent = chips

	-- Product-card list (the controller fills it with UI.ProductCard calls).
	local list = UI.ScrollList(Corps, {
		Name = "ListeProduits",
		Size = UDim2.fromOffset(1022, 392),
		Position = UDim2.fromOffset(14, 134),
		Padding = 9,
		PadTop = 4,
		PadLeft = 11,
		PadRight = 11,
	})

	-- Settings panel (hidden until the Settings tab is picked).
	-- The web UI owns text inputs; here the interval is adjusted with
	-- -/+ chunky buttons and the watchlist is listed read-only.
	local settings = UI.InsetBox(Corps, {
		Name = "Parametres",
		Size = UDim2.fromOffset(1022, 392),
		Position = UDim2.fromOffset(14, 134),
		Transparency = 0.1,
		ZIndex = 8,
	})
	settings.Visible = false
	UI.ShadowText(settings, "Polling", {
		Name = "TitrePoll",
		Size = UDim2.fromOffset(400, 34),
		Position = UDim2.fromOffset(18, 10),
		AnchorPoint = Vector2.new(0, 0),
		AlignX = Enum.TextXAlignment.Left,
		TextSize = 28,
	})
	local intervalLabel = UI.ShadowText(settings, "Every 5 min", {
		Name = "IntervalleValeur",
		Size = UDim2.fromOffset(320, 40),
		Position = UDim2.fromOffset(18, 56),
		AnchorPoint = Vector2.new(0, 0),
		AlignX = Enum.TextXAlignment.Left,
		TextSize = 26,
	})
	local minus = UI.Button(settings, {
		Name = "IntervalleMoins",
		Style = "Chunky",
		Theme = "gray",
		Size = Vector2.new(64, 48),
		Position = UDim2.fromOffset(350, 52),
		AnchorPoint = Vector2.new(0, 0),
		Text = "-",
		FixedTextSize = 30,
		ZIndex = 9,
	})
	local plus = UI.Button(settings, {
		Name = "IntervallePlus",
		Style = "Chunky",
		Theme = "blue",
		Size = Vector2.new(64, 48),
		Position = UDim2.fromOffset(424, 52),
		AnchorPoint = Vector2.new(0, 0),
		Text = "+",
		FixedTextSize = 30,
		ZIndex = 9,
	})
	UI.ShadowText(settings, "Applied instantly. Full watchlist editor + Discord webhook: web UI (Settings).", {
		Name = "NoteWeb",
		Size = UDim2.fromOffset(760, 30),
		Position = UDim2.fromOffset(18, 112),
		AnchorPoint = Vector2.new(0, 0),
		AlignX = Enum.TextXAlignment.Left,
		TextSize = 19,
		Font = "Bold",
	})
	UI.ShadowText(settings, "Watchlist creators", {
		Name = "TitreWatchlist",
		Size = UDim2.fromOffset(400, 34),
		Position = UDim2.fromOffset(18, 156),
		AnchorPoint = Vector2.new(0, 0),
		AlignX = Enum.TextXAlignment.Left,
		TextSize = 28,
	})
	local watchlistText = UI.Text(settings, "", {
		Name = "WatchlistTexte",
		Size = UDim2.fromOffset(980, 180),
		Position = UDim2.fromOffset(18, 196),
		AnchorPoint = Vector2.new(0, 0),
		AlignX = Enum.TextXAlignment.Left,
		AlignY = Enum.TextYAlignment.Top,
		TextSize = 20,
		Font = "Bold",
	})
	watchlistText.TextWrapped = true -- kit UI.Text does not wrap by default

	return gui, win, {
		Tabs = tabs,
		Refresh = refresh,
		List = list,
		Chips = chips,
		Settings = settings,
		Banner = banner,
		PollPill = pollPill,
		IntervalLabel = intervalLabel,
		IntervalMinus = minus,
		IntervalPlus = plus,
		WatchlistText = watchlistText,
	}
end
