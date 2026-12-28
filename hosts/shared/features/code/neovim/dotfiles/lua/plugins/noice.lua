local shared = require("shared")

require("noice").setup({
  routes = {
    {
      filter = {
        event = "msg_show",
        kind = "",
        find = "^/",
      },
      opts = { skip = true },
    },
  },
  messages = {
    -- NOTE: If you enable messages, then the cmdline is enabled automatically.
    -- This is a current Neovim limitation.
    enabled = false, -- enables the Noice messages UI
    view = "mini", -- default view for messages
    view_error = "mini", -- view for errors
    view_warn = "mini", -- view for warnings
    view_history = "mini", -- view for :messages
    view_search = "virtualtext", -- view for search count messages. Set to `false` to disable
  },
  views = {
    cmdline_popup = {
      border = {
        style = "none",
        padding = { 2, 3 },
      },
      position = {
        row = 15,
        col = "50%",
      },
      size = {
        width = 60,
        height = "auto",
      },
      filter_options = {},
      win_options = {
        winhighlight = "NormalFloat:NormalFloat,FloatBorder:FloatBorder",
      },
    },
    mini = {
      position = {
        row = -2,
      },
      win_options = {
        winhighlight = "NormalFloat:NormalFloat,FloatBorder:FloatBorder",
      },
    },
    split = {
      height = 30,
    },
    -- LSP hover and signature help.
    hover = {
      border = {
        style = shared.single_square_borders(),
        padding = { 0, 0 },
      },
      position = { row = 2, col = 2 },
    },
  },
  lsp = {
    progress = {
      enabled = true,
      format_done = false,
      view = "mini",
    },
  },
  commands = {
    errors = {
      -- options for the message history that you get with `:Noice`
      view = "split",
      opts = { enter = true, format = "details" },
      filter = { error = true },
      height = 50,
      filter_opts = { reverse = true },
    },
    all = {
      -- options for the message history that you get with `:Noice`
      view = "split",
      opts = { enter = true, format = "details" },
      filter_opts = { reverse = true },
    },
  },
})
