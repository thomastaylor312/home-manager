-- Keeps a tab in the primary session with gh-monitor on the left and the
-- Discord command-and-control claude (the command-and-control script) in a
-- sidebar on the right, both in ~/Documents/code. The primary session is the
-- first one in the server's session list, as in system_tab.lua.
--
-- Event handlers only run in a script, not in init.lua, so work.lua starts
-- this as: rex do command_and_control_tab.lua --all
--
-- A restart restores the tab along with the rest of the session, and the
-- resume rules in work.lua start both programs again. So this only adds the
-- tab when the primary session doesn't have one.

local shell = "com.superlogical.terminal.shell"
local code_dir = os.getenv("HOME") .. "/Documents/code"

-- The tab is recognized by the gh-monitor pane's label. The claude pane keeps
-- the "claude" label that init.lua's claude_sidebar looks for, so cmd+l in
-- this tab focuses it rather than opening a second claude. That label can't
-- identify the tab, since every sidebar has it.
local gh_monitor_label = "gh-monitor"
local claude_label = "claude"

-- Same share of the width as init.lua's claude sidebar.
local sidebar_ratio = 0.67

-- Type the program into an interactive shell rather than passing it as
-- `command`: the command shell doesn't load .zshrc, so programs from
-- home-manager and cargo aren't on its PATH. This also leaves a shell behind
-- if the program exits.
local function term(label, input)
  return rex.layout.block{
    flavor  = shell,
    label   = label,
    options = { initial_input = input, cwd = code_dir },
  }
end

local function primary_session()
  local list = rex.call("session.list")
  local first = list and list.sessions and list.sessions[1]
  return first and first.session_id
end

local function window_with_label(view, label)
  for _, w in ipairs(view.windows or {}) do
    for _, l in ipairs(w.layers or {}) do
      for _, b in ipairs(l.blocks or {}) do
        if b.label == label then return w end
      end
    end
  end
end

local function ensure_tab(session_id)
  if session_id == nil or session_id ~= primary_session() then return end
  local view, err = rex.session.view{ session_id = session_id }
  if view == nil then error(err, 0) end
  if window_with_label(view, gh_monitor_label) ~= nil then return end

  local active = view.active_window_id

  local w, err2 = rex.session.new_window{
    session_id = session_id,
    focus      = false,
    layout     = rex.layout.horizontal(sidebar_ratio,
      term(gh_monitor_label, "gh-monitor\n"),
      term(claude_label, "command-and-control\n")),
  }
  if err2 ~= nil then error(err2, 0) end

  -- Go right after system_tab.lua's btop/yazi tab. When that tab doesn't
  -- exist yet, go first: system_tab.lua puts its tab in front of the first
  -- one when it adds it, which still leaves this one second.
  local windows = view.windows or {}
  local system = window_with_label(view, "btop") or window_with_label(view, "yazi")
  local before = windows[1]
  if system ~= nil then
    before = nil
    for i, win in ipairs(windows) do
      if win.window_id == system.window_id then before = windows[i + 1] end
    end
  end
  if before ~= nil then
    rex.session.move_window{
      session_id       = session_id,
      window_id        = w.window_id,
      before_window_id = before.window_id,
    }
  end

  -- A new window focuses its first block, gh-monitor, but claude is the one
  -- to type into. Focusing a block also makes its window the active one, so
  -- hand that back to the tab that was active before.
  rex.session.focus_block{ session_id = session_id, block_id = w.block_ids[2] }
  if active ~= nil then
    rex.session.focus_window{ session_id = session_id, window_id = active }
  end
end

-- A failure here would otherwise end the script, and with it the check for
-- a primary session created later.
local function try_ensure(session_id)
  local ok, err = pcall(ensure_tab, session_id)
  if not ok then print("command_and_control_tab: " .. tostring(err)) end
end

rex.on("session_created", function(_, ev)
  try_ensure(ev.session and ev.session.session_id)
end)

-- Session calls fail until --all has attached the script to every session,
-- which happens only after the top level returns, so wait for a timer.
rex.after(0, function() try_ensure(primary_session()) end)
