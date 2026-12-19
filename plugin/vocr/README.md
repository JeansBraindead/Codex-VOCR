# VOCR plugin (Codex app / CLI, Claude Code)

This plugin brings the VOCR skill and the VOCR MCP server (`vocr serve-mcp`)
to the Codex app, the Codex CLI and Claude Code.

**Requirement:** the `vocr` CLI must be installed and on the `PATH`. The
one-shot installer takes care of that (see the main README).

## Recommended: installer + `vocr hosts install`

The most robust way is the installer. At the end it runs `vocr hosts install`,
which registers the MCP server with the **absolute** path of the `vocr`
executable in Codex, Claude Code and Claude Desktop and copies the skill. This
also works when the host app sees a different `PATH` than your shell.

```sh
vocr hosts install               # user-wide
vocr hosts install --project .   # only for this project
vocr hosts status
```

## Alternative: install as a plugin

This repo is also a plugin marketplace:

- Codex: `.agents/plugins/marketplace.json` (plugin source `./plugin/vocr`).
  Add the repo as a marketplace and install the "VOCR" plugin.
- Claude Code:
  ```
  /plugin marketplace add JeansBraindead/Codex-VOCR
  /plugin install vocr@vocr
  ```

The plugin starts `vocr serve-mcp` via the `PATH`. If the host app cannot find
`vocr`, use the route above (`vocr hosts install`). Use either the plugin or
`vocr hosts install`, not both, or the app will show two VOCR servers.
