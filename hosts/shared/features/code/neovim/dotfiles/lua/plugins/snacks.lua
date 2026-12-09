-- snacks.nvim: the picker, reference highlighting (words), and big file handling.
local snacks = require("snacks")

-- The picker's toggles, in normal mode as in fyler (g.), replacing its <a-*>
-- keys, which the OS takes. Its other <a-*> keys are turned off.
local picker_keys = {
  ["g."] = { "toggle_hidden", mode = "n" },
  ["gi"] = { "toggle_ignored", mode = "n" },
  ["gf"] = { "toggle_follow", mode = "n" },
  ["gr"] = { "toggle_regex", mode = "n" },
  ["gp"] = { "toggle_preview", mode = "n" },
  ["<a-d>"] = false,
  ["<a-f>"] = false,
  ["<a-h>"] = false,
  ["<a-i>"] = false,
  ["<a-r>"] = false,
  ["<a-m>"] = false,
  ["<a-p>"] = false,
  ["<a-w>"] = false,
}

snacks.setup({
  -- Turn off treesitter, LSP and the like in files over 1.5MB or with very long lines.
  bigfile = { enabled = true },
  -- Highlight the LSP references of the word under the cursor once it has
  -- stayed still for 0.8s, in normal mode only; ]] and [[ jump between them.
  words = { enabled = true, debounce = 800, modes = { "n" } },
  picker = {
    enabled = true,
    -- Show hidden files, but not .git, nor what .gitignore lists.
    sources = { files = { hidden = true }, grep = { hidden = true } },
    win = { input = { keys = picker_keys }, list = { keys = picker_keys }, preview = { keys = picker_keys } },
  },
})

-- Every picker is reached from this list: files, grep, buffers, recent, help,
-- resume, and the others. <Esc> closes this one at once, without going to
-- normal mode first.
vim.keymap.set("n", "<C-x>f", function()
  Snacks.picker.pickers({ win = { input = { keys = { ["<Esc>"] = { "close", mode = { "n", "i" } } } } } })
end, { silent = true, desc = "Pickers" })

-- Clear the references as soon as the cursor leaves them, as words keeps them
-- until its next update. Moving within one, or jumping along them with ]] and
-- [[, keeps them. This uses words' own test of being within one, so that it
-- updates exactly where they are cleared.
vim.api.nvim_create_autocmd("CursorMoved", {
  group = vim.api.nvim_create_augroup("user_snacks_words", { clear = true }),
  callback = function()
    if not select(2, Snacks.words.get()) then
      vim.lsp.buf.clear_references()
    end
  end,
})

vim.keymap.set({ "n", "x" }, "]]", function() Snacks.words.jump(vim.v.count1) end, { desc = "Next reference" })
vim.keymap.set({ "n", "x" }, "[[", function() Snacks.words.jump(-vim.v.count1) end, { desc = "Previous reference" })
