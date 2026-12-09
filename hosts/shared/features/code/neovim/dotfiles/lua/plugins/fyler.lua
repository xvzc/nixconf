-- fyler.nvim: a file tree edited like a buffer, set up to look like
-- nvim-tree, which it replaces along with oil.nvim (their configs: ./archived).
local fyler = require("fyler")
local shared = require("shared")

-- The same floating size as nvim-tree, computed at each open so that it
-- follows the editor size.
local function float_opts()
  local info = shared.get_dynamic_float_size(0.7, 0.8, 70, 35)
  return {
    kind = "floating",
    width = info.width,
    -- fyler subtracts the border from the height.
    height = info.height + 2,
  }
end

-- Open a file and close the finder, or expand/collapse a directory.
local open_or_toggle = { action = "select", args = { close = true, pick = false } }

fyler.setup({
  kind = "floating",
  kind_presets = {
    floating = {
      border = shared.double_square_borders(),
      col = "center",
      row = "center",
      mappings = { n = { ["<CR>"] = open_or_toggle } },
    },
  },
  integrations = {
    icon = "nvim_web_devicons",
  },
  extensions = {
    git = {
      enabled = true,
      -- Not inline puts it in a column after the tree, which the patch in
      -- ../../../default.nix moves to the sign column, left of the icons.
      inline = false,
      -- nvim-tree's glyphs.
      icons = {
        [" M"] = { icon = "*", hl = "FylerGitModified" },
        ["M "] = { icon = "✓", hl = "FylerGitStaged" },
        ["MM"] = { icon = "✓", hl = "FylerGitStaged" },
        ["A "] = { icon = "✓", hl = "FylerGitStaged" },
        ["??"] = { icon = "?", hl = "FylerGitUntracked" },
        -- Intent to add (`git add -N`), which nvim-tree shows as untracked.
        [" A"] = { icon = "?", hl = "FylerGitUntracked" },
        [" D"] = { icon = "-", hl = "FylerGitDeleted" },
        ["D "] = { icon = "-", hl = "FylerGitStaged" },
        ["R "] = { icon = "➜", hl = "FylerGitRenamed" },
        ["UU"] = { icon = "", hl = "FylerGitConflict" },
        ["!!"] = { icon = "◌", hl = "FylerGitIgnored" },
      },
    },
  },
  hooks = {
    -- nvim-tree's untracked and staged colors.
    on_highlight = function(hl)
      hl.FylerGitUntracked = { fg = "#c7a8fc" }
      hl.FylerGitStaged = { fg = "#9fe09d" }
    end,
  },
  win_opts = {
    -- fyler turns it off on open; nvim-tree shows it.
    cursorline = true,
  },
  ui = {
    hidden_items = {
      -- Dotfiles are shown, as in nvim-tree; g. hides them.
      switches = {},
      always_hidden = {
        "%.config/pi/agent/pkgs$",
        "%.config/pi/agent/local$",
      },
    },
  },
  -- Only keys that Vim's motions and edits do not need, since the tree is a
  -- buffer that is edited to change files (o, i, r, h, j, k, l stay Vim's).
  mappings = {
    n = {
      ["q"] = { action = "close" },
      ["<CR>"] = open_or_toggle,
      -- Terminals send <C-i> as <Tab>, so this also replaces <C-i> here.
      ["<Tab>"] = open_or_toggle,
      -- Enter the directory under the cursor and make it the root.
      ["."] = { action = "visit", args = { cursor = true } },
      -- Make the root's parent the root.
      ["-"] = { action = "visit", args = { parent = true } },
      ["<BS>"] = { action = "visit", args = { parent = true } },
      -- Hide or show dotfiles. The default action flips only the switches
      -- listed in ui.hidden_items, and none is listed so that they start shown.
      ["g."] = {
        action = function(self)
          local switches = self.cache.ui.hidden_items.switches
          switches.dotfiles = not switches.dotfiles
          self:refresh()
        end,
      },
      ["="] = { disabled = true },
    },
  },
})

vim.keymap.set("n", "<leader>e", function() fyler.toggle(float_opts()) end, { silent = true, noremap = true })
