# Usage source inventory

Probed locally on 2026-11-25. `pi` 1.6.1, `claude` 2.1.331, `codex` 0.172.0, and `agy` 1.5.16 are on PATH. No standalone `gemini`, `vibe`, `mistral`, `openrouter`, or `openai` CLI was found on PATH. No model prompts were sent during discovery.

| Product | Best integration | What was verified |
| --- | --- | --- |
| OpenAI / Codex (ChatGPT sign-in) | Start `codex app-server --stdio` and call JSON-RPC `account/rateLimits/read` | Live response returned a 10,080-minute window with usage percentage and reset timestamp, plus credit balance and reset-credit fields. Don't assume the same windows on all plans. |
| OpenRouter | `GET /api/v1/key` for key usage/budgets; `GET /api/v1/credits` for account balance | Both endpoints worked using the bearer from `pi auth print-bearer-token --provider openrouter` without a separate management key. The current key has no configured spend cap. |
| Google / Antigravity | Capture `quota` from the `agy` custom status-line JSON | A one-run `--settings` override captured Gemini and third-party 5-hour and weekly buckets with remaining fractions and reset timestamps at TUI startup, without sending a prompt. |
| Claude Code | Run the built-in `/usage` and read Claude Code's local cache | Live refresh using the existing Pro login returned 5-hour and weekly utilization and reset timestamps without a model prompt. |
| Mistral / Vibe Code | `GET /v1/billing/budget` | The existing Mistral key in Pi returned both monthly API and Vibe budgets and resets, with no extra dashboard context needed for this account. Vibe is not installed here. |
| Grok | Grok Build billing proxy with Pi's `xai` OAuth bearer | After signing back into Pi, the billing proxy returned a prepaid balance but no included-usage percentage. OpenCode's `xai` key passed inference-key inspection but got HTTP 401 from the developer prepaid balance endpoint. It cannot replace either the Grok subscription login or an xAI management key. |
| Ollama Cloud | `GET https://ollama.com/api/balance` | The active key retrieved via `opencode auth export ollama-cloud` returned included and purchased balances. No Ollama Cloud key was found in the active Pi profile. |

## Integration notes

- **Codex:** Send `initialize` with `clientInfo`, then the `initialized` notification, then `account/rateLimits/read`. Prefer `rateLimitsByLimitId` when available, with `rateLimits` as a fallback. Windows and credits can be absent. ChatGPT Codex allotments are separate from OpenAI API billing.
- **OpenRouter:** Use `OPENROUTER_API_KEY` or the credential from Pi. Pi reports this login as OAuth; `print-api-key` did not resolve it. Although the docs list a management key as required for `/credits`, the existing Pi bearer returned `total_credits` and `total_usage` in a live check. Use `OPENROUTER_MANAGEMENT_KEY` as an optional override where the existing credential is denied. `total_usage` gives lifetime account credit spend, not a key breakdown or a monthly account total. The Pi bearer was denied access to `/keys` and `/activity`. The balance has no periodic reset and is separate from key or workspace caps.
- **Pi:** `pi auth check --provider openrouter --json --no-refresh` is a readiness check, not a quota check. Pi RPC `get_session_stats` reports session token usage and cost, not account quota or remaining credits.
- **Antigravity:** Interactive `/usage` (alias `/quota`) shows model quota; `/credits` shows a separate AI Premium credit balance. The status-line probe verified model quota, not that paid-credit balance. `agy models` only lists models. No documented headless quota flag was found. Gemini API / AI Studio project quotas are separate from Antigravity subscription limits.
- **Claude:** Interactive `/usage` writes `cachedUsageUtilization` in `.claude.json` with a fetch time and account UUID. Slopfetch only uses a cache that matches the current account, and never approves a workspace trust dialog. The documented `rate_limits` status-line JSON remains a fallback. There is no documented headless quota flag in the installed CLI.
- **Mistral:** The beta billing endpoint requires `see_org_inference_usage`; some accounts may need dashboard context. The separate Enterprise Admin API is not needed for this flow. `initial_budget` minus the consumed share is remaining included budget, not a prepaid credit balance.

## References

- [Codex app-server protocol](https://learn.chatgpt.com/docs/app-server)
- [OpenRouter key limits and budgets](https://openrouter.ai/docs/api/reference/limits) · [Account credits](https://openrouter.ai/docs/api/api-reference/credits/get-credits)
- [Claude Code status line](https://code.claude.com/docs/en/statusline) · [Slash commands](https://code.claude.com/docs/en/commands)
- [Antigravity status-line JSON](https://antigravity.google/docs/cli/statusline/) · [Model quota](https://antigravity.google/docs/cli/commands/usage/) · [AI credits](https://antigravity.google/docs/cli/commands/credits/)
- [Mistral beta billing API](https://docs.mistral.ai/llms/api/endpoint/beta/billing/llms.txt) · [Vibe CLI guide](https://docs.mistral.ai/llms/vibe/code/cli/work-with-cli/llms.txt) · [Enterprise Admin metrics](https://docs.mistral.ai/llms/admin/admin-api/usage-metrics/llms.txt)
- [Grok prepaid credit](https://docs.x.ai/x-subscription/prepaid-balance) · [Grok Build usage command](https://docs.x.ai/build/modes-and-commands) · [Ollama Cloud balance API](https://docs.ollama.com/api/balance)
