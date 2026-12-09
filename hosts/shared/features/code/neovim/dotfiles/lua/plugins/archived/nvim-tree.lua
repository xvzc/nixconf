-- <leader>E while fyler.nvim (plugins/fyler.lua) is tried on <leader>e.
vim.keymap.set("n", "<leader>E", function()
  if vim.bo.filetype == "oil" then
    require("oil").close()
    return
  end

  require("nvim-tree.api").tree.toggle()
end, { silent = true, noremap = true })

require("nvim-tree").setup({
  filters = {
    exclude = {
      ".config/pi/agent/pkgs",
      ".config/pi/agent/local"
    },
  },
  view = {
    -- width = 38,
    float = {
      enable = true,
      quit_on_focus_loss = true,
      open_win_config = function()
        local shared = require("shared")
        local info = shared.get_dynamic_float_size(0.7, 0.8, 70, 35)
        return {
          border = shared.double_square_borders(),
          relative = "editor",
          row = info.row,
          col = info.col,
          width = info.width,
          height = info.height,
        }
      end,
    },
  },
  git = {
    show_on_dirs = true,
  },
  renderer = {
    highlight_git = "name",
    icons = {
      git_placement = "right_align",
      glyphs = {
        git = {
          unstaged = "*",
          staged = "✓",
          unmerged = "",
          renamed = "➜",
          untracked = "?",
          deleted = "-",
          ignored = "◌",
        },
      },
    },
  },
  on_attach = function(bufnr)
    local api = require("nvim-tree.api")

    local function opts(desc)
      return {
        desc = "nvim-tree: " .. desc,
        buffer = bufnr,
        noremap = true,
        silent = true,
        nowait = true,
      }
    end

    -- untracked files highlight
    vim.api.nvim_set_hl(0, "NvimTreeGitNewIcon", { fg = "#c7a8fc" })
    vim.api.nvim_set_hl(0, "NvimTreeGitStagedIcon", { fg = "#9fe09d" })

    vim.keymap.set("n", "q", api.tree.close, opts("close"))
    -- Open a file, or expand/collapse a directory.
    vim.keymap.set("n", "<CR>", api.node.open.edit, opts("open_or_edit"))
    vim.keymap.set("n", "o", api.node.open.edit, opts("open_or_edit"))
    -- Open a file, or enter a directory and make it the root.
    vim.keymap.set("n", "l", function()
      local node = api.tree.get_node_under_cursor()
      if node and node.type == "directory" then
        api.tree.change_root_to_node(node)
      else
        api.node.open.edit()
      end
    end, opts("open_or_cd"))
    vim.keymap.set("n", "r", api.tree.reload, opts("reload"))
    vim.keymap.set("n", "H", api.tree.toggle_hidden_filter, opts("toggle_hidden"))

    vim.keymap.set("n", "<BS>", api.tree.change_root_to_parent, opts("navigate_up"))
    vim.keymap.set("n", "h", api.tree.change_root_to_parent, opts("navigate_up"))
    vim.keymap.set(
      "n",
      ".",
      api.tree.change_root_to_node,
      opts("change_root_to_node")
    )
    vim.keymap.set("n", "?", api.tree.toggle_help, opts("Help"))
  end,
})
