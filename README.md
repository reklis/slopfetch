# slopfetch

A neofetch-style terminal report for AI subscriptions. Run it once to see usage, remaining quota, and reset times, then it exits. No prompts or model requests are sent.

```sh
./slopfetch
```

The report shows a Goatse-inspired ASCII logo on the left and usage on the right. Narrow terminals fall back to the text-only layout; use `./slopfetch --no-art` to get that layout at any width.

Requires Python 3.10+ on Unix. No Python packages to install. To run `slopfetch` from anywhere, symlink the launcher from a directory on your PATH:

```sh
mkdir -p ~/.local/bin
ln -s "$(pwd)/slopfetch" ~/.local/bin/slopfetch
```

## Where the numbers come from

| Provider | Source |
| --- | --- |
| OpenAI / Codex | Existing ChatGPT login in the `codex` CLI. Shows subscription windows and credit fields when reported, not OpenAI API billing. |
| OpenRouter | Account credit balance only. Uses `OPENROUTER_API_KEY` or the OpenRouter login in `pi`; set `OPENROUTER_MANAGEMENT_KEY` if the existing credential lacks balance access or to override it. |
| Google / Antigravity | Starts `agy` briefly with temporary status-line settings to read model quotas without a prompt. Paid AI credits are separate and are available in `agy` under `/credits`. |
| Claude Code | Uses your existing Claude Code login. Refreshes `/usage` when needed and reads Claude's local snapshot for quota and resets. |
| Mistral / Vibe | Reads monthly API and Vibe budgets and resets from the billing API. Uses `MISTRAL_BILLING_API_KEY`, then `MISTRAL_API_KEY`, then Pi's Mistral key. No Vibe CLI needed. |
| Grok | Uses Pi's `xai` subscription login to read included quota and prepaid credits. If the login expired, run `pi auth login xai`. An xAI inference API key is not a Grok subscription login. |
| Ollama Cloud | Reads included credits and their reset, plus purchased credits. Uses `OLLAMA_API_KEY`, a Pi Cloud provider (`ollama-cloud` or `ollamacloud`), or the active `ollama-cloud` credential in OpenCode. Set `SLOPFETCH_OLLAMA_PI_PROVIDER` if your Pi Cloud provider has a different name. |

### Claude Code

Slopfetch starts Claude in safe mode in the slopfetch checkout, never accepts a trust dialog, and only submits `/usage` after Claude recognizes it as a built-in command. If the checkout isn't trusted, set `SLOPFETCH_CLAUDE_CWD` to a directory you've already trusted in Claude Code. You can also run `/usage` yourself; slopfetch can read the resulting cached quotas.

If refresh fails, the report keeps the last available snapshot. It shows the capture age and marks windows as stale when the snapshot is older than 15 minutes or their reset time has passed.

### Optional Claude status-line fallback

For Claude versions that don't expose the local `/usage` cache, `--capture-claude` accepts Claude Code's status-line JSON. Merge this into `~/.claude/settings.json` using the absolute path to the launcher. If you already have a custom status line, pipe a copy of its stdin to the collector instead of replacing it.

```json
{
  "statusLine": {
    "type": "command",
    "command": "/absolute/path/to/slopfetch --capture-claude"
  }
}
```

The collector stores only timestamps and quota metrics in `${XDG_CACHE_HOME:-$HOME/.cache}/slopfetch/claude.json`. Claude provides those metrics after an API response in a normal session.

### Mistral billing permissions

The selected key must be allowed to see the organization's inference usage. If your organization requires dashboard context, you can supply it explicitly via `MISTRAL_DASHBOARD_CONTEXT_AUTH`. Slopfetch shows the remaining **included budget**, not the prepaid credit balance. If your key lacks access, check the [Mistral billing dashboard](https://admin.mistral.ai/organization/billing).

See [DISCOVERY.md](DISCOVERY.md) for the CLI and API inventory.

```sh
python3 -m unittest discover -s tests
```

## License

Slopfetch is licensed under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`).
