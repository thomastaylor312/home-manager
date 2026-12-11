-- Rex settings for the work profile only. profiles/work.nix installs this as
-- ~/.config/rex/work.lua, and init.lua loads it from there, passing its
-- run_beside function (nil when it can't start scripts).
local run_beside = ...

-- gh-monitor reports how to start it again, but no built-in rule trusts it,
-- so a restart would bring its pane back as an idle shell.
rex.set("resume.trust.gh_monitor", {
  command = { "gh-monitor" },
  flags   = { ["--config"] = { "keep", values = 1 } },
})

-- Resume the wrapper script, not the claude it runs. A restart then starts a
-- fresh command-and-control conversation instead of resuming the old one, and
-- the wrapper accepts the development-channels warning again. claude's own
-- report stays untrusted, because the built-in claude rule doesn't list the
-- channel flags, so Rex picks the wrapper, which it detects running as the
-- pane's foreground process.
rex.set("resume.trust.command_and_control", { command = { "command-and-control" }, detect = true })

if run_beside ~= nil then
  run_beside("command_and_control_tab")
end
