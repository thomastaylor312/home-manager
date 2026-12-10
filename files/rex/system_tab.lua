-- Keeps a tab with btop on the left and yazi on the right, both in the home
-- directory, in the primary session: the first one in the server's session
-- list, which is the oldest unless sessions were reordered. Other sessions
-- are left alone.
--
-- Event handlers only run in a script, not in init.lua, so init.lua starts
-- this as: rex do system_tab.lua --all
--
-- A restart restores the tab along with the rest of the session, and the
-- resume rules for btop and yazi in init.lua start them again. So this only
-- adds the tab when the primary session doesn't have one: the server came up
-- with no sessions, or the tab was closed and the config reloaded.

local shell = "com.superlogical.terminal.shell"
local home = os.getenv("HOME")

-- The tab is recognized by these block labels. Labels don't follow the
-- terminal's title, so they stay put whatever runs in the pane.
local btop_label = "btop"
local yazi_label = "yazi"

-- Type the program into an interactive shell rather than passing it as
-- `command`: the command shell doesn't load .zshrc, so nix-installed
-- programs aren't on its PATH. This also leaves a shell behind if the
-- program exits.
local function term(label, input)
  return rex.layout.block{
    flavor  = shell,
    label   = label,
    options = { initial_input = input, cwd = home },
  }
end

local function primary_session()
  local list = rex.call("session.list")
  local first = list and list.sessions and list.sessions[1]
  return first and first.session_id
end

local function has_system_tab(view)
  for _, w in ipairs(view.windows or {}) do
    for _, l in ipairs(w.layers or {}) do
      for _, b in ipairs(l.blocks or {}) do
        if b.label == btop_label or b.label == yazi_label then return true end
      end
    end
  end
  return false
end

local function ensure_system_tab(session_id)
  if session_id == nil or session_id ~= primary_session() then return end
  local view, err = rex.session.view{ session_id = session_id }
  if view == nil then error(err, 0) end
  if has_system_tab(view) then return end

  local first = view.windows and view.windows[1]
  local active = view.active_window_id

  local w, err2 = rex.session.new_window{
    session_id = session_id,
    focus      = false,
    layout     = rex.layout.horizontal(0.5,
      term(btop_label, "btop\n"), term(yazi_label, "yazi\n")),
  }
  if err2 ~= nil then error(err2, 0) end

  if first ~= nil then
    rex.session.move_window{
      session_id       = session_id,
      window_id        = w.window_id,
      before_window_id = first.window_id,
    }
  end

  -- A new window focuses its first block, btop, but yazi is the one to type
  -- into. Focusing a block also makes its window the active one, so hand
  -- that back to the tab that was active before.
  rex.session.focus_block{ session_id = session_id, block_id = w.block_ids[2] }
  if active ~= nil then
    rex.session.focus_window{ session_id = session_id, window_id = active }
  end
end

-- A failure here would otherwise end the script, and with it the check for
-- a primary session created later.
local function try_ensure(session_id)
  local ok, err = pcall(ensure_system_tab, session_id)
  if not ok then print("system_tab: " .. tostring(err)) end
end

-- Covers a server that starts with no sessions: the first one created
-- becomes the primary session.
rex.on("session_created", function(_, ev)
  try_ensure(ev.session and ev.session.session_id)
end)

-- Session calls fail until --all has attached the script to every session,
-- which happens only after the top level returns, so wait for a timer.
rex.after(0, function() try_ensure(primary_session()) end)
