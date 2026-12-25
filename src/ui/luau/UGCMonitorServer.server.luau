--[[
	UGCMonitorServer — server Script (place in ServerScriptService).

	Why a server script at all: HttpService network calls (GetAsync /
	RequestAsync) are SERVER-side only in Roblox. A LocalScript cannot
	fetch URLs. So the data path for the in-experience GUI is:

	    Python backend (polls Roblox catalog every 5 min, SQLite)
	        ^  plain HTTP GET/POST on the local network
	    This Script (HttpService)
	        ^  RemoteEvent "UGCPeticion" (client -> server: tab name / interval)
	        v  RemoteEvent "UGCData"     (server -> client: JSON strings)
	    UGCMonitorController (LocalScript, renders Stud UI cards)

	Protocol:
	  client -> UGCPeticion:FireServer(tab: string)          e.g. "feed"
	  client -> UGCPeticion:FireServer("set_interval", mins)  settings bump
	  server -> UGCData:FireClient(player, tab, itemsJson)    /api/items body
	  server -> UGCData:FireClient(player, "meta", metaJson)  {stats, watchlist}

	Setup: Game Settings -> Security -> "Allow HTTP Requests" must be ON.
	BACKEND_URL: reachable from the game server. In Studio on the same
	machine as ``python run.py`` that is http://localhost:8000. For a
	published experience, host the same FastAPI app behind HTTPS and put
	that URL here (Roblox servers cannot reach a player's localhost).
]]

local HttpService = game:GetService("HttpService")
local ReplicatedStorage = game:GetService("ReplicatedStorage")

local BACKEND_URL = "http://localhost:8000"
local REFRESH_SECONDS = 60

-- RemoteEvents live in ReplicatedStorage so both sides can find them.
local function ensureEvent(name)
	local existing = ReplicatedStorage:FindFirstChild(name)
	if existing and existing:IsA("RemoteEvent") then
		return existing
	end
	local event = Instance.new("RemoteEvent")
	event.Name = name
	event.Parent = ReplicatedStorage
	return event
end

local dataEvent = ensureEvent("UGCData")
local requestEvent = ensureEvent("UGCPeticion")

local function getJson(path)
	local body = HttpService:GetAsync(BACKEND_URL .. path)
	return HttpService:JSONDecode(body)
end

local function fetchItems(tab)
	return getJson("/api/items?tab=" .. HttpService:UrlEncode(tab) .. "&limit=250")
end

local function fetchMeta()
	local meta = {}
	local okStats, stats = pcall(getJson, "/api/stats")
	if okStats then
		meta.stats = stats
	end
	local okWatch, watch = pcall(getJson, "/api/watchlist")
	if okWatch then
		meta.watchlist = watch
	end
	return meta
end

local function validTab(tab)
	return tab == "feed"
		or tab == "new"
		or tab == "watchlist"
		or tab == "unverified"
		or tab == "almost_gone"
		or tab == "sold_out"
		or tab == "all"
end

local function sendTo(player, tab)
	if not validTab(tab) then
		return
	end
	local ok, payload = pcall(fetchItems, tab)
	if ok and type(payload) == "table" and type(payload.items) == "table" then
		dataEvent:FireClient(player, tab, HttpService:JSONEncode(payload))
	else
		warn("[UGC Monitor] backend items fetch failed for tab " .. tostring(tab))
	end
	local okMeta, meta = pcall(fetchMeta)
	if okMeta then
		dataEvent:FireClient(player, "meta", HttpService:JSONEncode(meta))
	end
end

requestEvent.OnServerEvent:Connect(function(player, action, value)
	if action == "set_interval" and type(value) == "number" then
		local minutes = math.clamp(math.floor(value), 1, 1440)
		local ok = pcall(function()
			return HttpService:RequestAsync({
				Url = BACKEND_URL .. "/api/settings",
				Method = "POST",
				Headers = { ["Content-Type"] = "application/json" },
				Body = HttpService:JSONEncode({ poll_interval_minutes = minutes }),
			})
		end)
		if not ok then
			warn("[UGC Monitor] failed to save poll interval")
		end
		sendTo(player, "feed")
	elseif type(action) == "string" then
		sendTo(player, action)
	end
end)

-- Periodic re-read: the Python backend does the real Roblox polling every
-- 5 minutes; game servers just mirror its latest stored results to any
-- player who currently has the monitor open is complex, so instead we
-- answer the client's own periodic re-requests (see controller, 60 s).
-- This loop only keeps the ReplicatedStorage events warm and logs health.
task.spawn(function()
	while true do
		task.wait(REFRESH_SECONDS)
		local ok = pcall(getJson, "/api/health")
		if not ok then
			warn("[UGC Monitor] backend health check failed (is `python run.py` running?)")
		end
	end
end)

print("[UGC Monitor] server bridge ready -> " .. BACKEND_URL)
