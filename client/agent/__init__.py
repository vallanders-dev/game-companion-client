"""Level-3 agent tools that run on the player's PC (docs/agentic/BUILD_ARCHITECTURE.md, workstream W3).

  pc_base       what works for any game, and PcPack: what one game adds
  packs         which games have a pack; minecraft_pack is the first (pc_read, changes, launch_check are its tools)
  pc_read       read tools: game_info, installed_list, crash_summary, pc_specs (pure reads, scrubbed)
  journal       the undo journal: every change is recorded before it happens, undo() restores byte-for-byte
  changes       change tools, only after the player's yes: install, set_aside, set_option, set_launcher_ram
  launch_check  verify: open the game to the main menu, detect a crash, close it (announced first)
  dispatch      one server `agent_pc_call` in, one `agent_pc_result` body out (W1's argument shapes)

Every path comes from the caller at call time; nothing here binds a folder at import.
"""
