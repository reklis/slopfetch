from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import slopfetch as app

NOW = 1_800_000_000
LAUNCHER = Path(__file__).resolve().parents[1] / "slopfetch"


class ReportTests(unittest.TestCase):
    def test_logo_keeps_report_aligned_even_after_art_ends(self):
        lines = ["slopfetch", "─────────", "", "OpenAI / Codex"] + ["  quota"] * len(app.BUTTHOLE)
        gutter = max(map(len, app.BUTTHOLE)) + 3
        for color in (False, True):
            with self.subTest(color=color):
                output = list(app.with_logo(lines, color=color))
                visible = [app.ANSI.sub("", line) for line in output]
                self.assertEqual([line[gutter:] for line in visible], lines)
                self.assertEqual(visible[0][:gutter].rstrip(), app.BUTTHOLE[0])
                self.assertEqual(visible[-1][:gutter], " " * gutter)
                self.assertEqual("\033[35m" in output[0], color)

    def test_logo_wraps_long_details_and_leaves_narrow_terminals_text_only(self):
        gutter = max(map(len, app.BUTTHOLE)) + 3
        line = "  Weekly              [████████░░]  80.0% left · resets in 1h (Jan 15 04:00 EST)"
        output = list(app.with_logo([line], columns=80))
        self.assertLessEqual(max(map(len, output)), 80)
        self.assertTrue(output[1][gutter:].startswith("    "))
        self.assertEqual(" ".join(" ".join(row[gutter:] for row in output).split()), " ".join(line.split()))
        self.assertEqual(list(app.with_logo([line], columns=60)), [line])

    def test_no_art_uses_original_report_layout(self):
        stdout = StringIO()
        with patch.object(app.sys, "argv", ["slopfetch", "--no-art"]), redirect_stdout(stdout), \
                patch.object(app, "fetch", return_value=[("Weekly", "80.0% left")]):
            self.assertEqual(app.main(), 0)
        self.assertTrue(stdout.getvalue().startswith("slopfetch\n─────────\n\nOpenAI / Codex\n  Weekly"))
        self.assertNotIn(app.BUTTHOLE[0], stdout.getvalue())

    def test_codex_uses_named_windows_without_duplicating_credits(self):
        limits = {"primary": {"usedPercent": 23, "windowDurationMins": 10080, "resetsAt": NOW + 3600},
                  "credits": {"balance": "0", "unlimited": False}}
        data = {"rateLimits": limits, "rateLimitsByLimitId": {"codex": limits},
                "rateLimitResetCredits": {"availableCount": 0}}
        rows = app.codex_rows(data, NOW)
        self.assertEqual([label for label, _ in rows], ["Weekly", "Credit balance", "Reset credits"])
        self.assertIn("77.0% left · resets in 1h", rows[0][1])
        self.assertEqual(rows[1][1], "0.00 credits")
        self.assertEqual(rows[2][1], "0 available")

    def test_openrouter_reuses_existing_credential_and_only_reports_balance(self):
        data = {"data": {"total_credits": 30, "total_usage": 10}}
        with patch.dict(os.environ, {}, clear=True), patch.object(app, "openrouter_key", return_value="existing") as key, \
                patch.object(app, "get_json", return_value=data) as get:
            self.assertEqual(app.openrouter_rows(NOW), [("Account balance", "$20.00")])
        key.assert_called_once_with()
        get.assert_called_once()
        self.assertEqual(get.call_args.args[:2], ("https://openrouter.ai/api/v1/credits",
                                                 {"Authorization": "Bearer existing"}))

    def test_openrouter_optional_management_key_overrides_existing_credential(self):
        data = {"data": {"total_credits": 10, "total_usage": 10}}
        with patch.dict(os.environ, {"OPENROUTER_MANAGEMENT_KEY": "management"}), \
                patch.object(app, "openrouter_key") as key, patch.object(app, "get_json", return_value=data) as get:
            self.assertEqual(app.openrouter_rows(NOW), [("Account balance", "$0.00")])
        key.assert_not_called()
        self.assertEqual(get.call_args.args[1], {"Authorization": "Bearer management"})

    def test_grok_uses_pi_oauth_and_converts_prepaid_cents(self):
        payload = {"config": {"prepaidBalance": {"val": "1250"}, "creditUsagePercent": 25,
                              "currentPeriod": {"end": NOW + 3600}}}
        with patch.object(app, "pi_credential", return_value="grok-token") as pi, \
                patch.object(app, "get_json", return_value=payload) as get:
            rows = app.grok_rows(NOW)
            payload["config"]["prepaidBalance"] = {}
            self.assertEqual(app.grok_rows(NOW)[1], ("Prepaid credits", "$0.00"))
        self.assertEqual(pi.call_args.args, ("xai", "print-bearer-token"))
        self.assertEqual(get.call_args.args[:2], ("https://cli-chat-proxy.grok.com/v1/billing?format=credits",
                                                 {"Authorization": "Bearer grok-token", "X-XAI-Token-Auth": "xai-grok-cli"}))
        self.assertIn("75.0% left · resets in 1h", rows[0][1])
        self.assertEqual(rows[1], ("Prepaid credits", "$12.50"))

    def test_ollama_uses_only_active_opencode_cloud_key_when_pi_key_absent(self):
        entries = [
            {"integrationID": "ollama-cloud", "active": False, "value": {"type": "key", "key": "inactive"}},
            {"integrationID": "other", "active": True, "value": {"type": "key", "key": "wrong"}},
            {"integrationID": "ollama-cloud", "active": True, "value": {"type": "key", "key": "cloud"}},
        ]
        reply = subprocess.CompletedProcess([], 0, stdout=json.dumps(entries))
        payload = {"included": {"balance_usd": 72.5, "allowance_usd": 100, "period": {"until": NOW + 3600}},
                   "purchased": {"balance_usd": 25}}
        with patch.dict(os.environ, {}, clear=True), patch.object(app.shutil, "which", return_value="opencode"), \
                patch.object(app, "pi_credential", return_value=None), patch.object(app, "quiet_run", return_value=reply) as cli, \
                patch.object(app, "get_json", return_value=payload) as get:
            rows = app.ollama_cloud_rows(NOW)
        cli.assert_called_once_with(["opencode", "auth", "export", "ollama-cloud"])
        self.assertEqual(get.call_args.args[:2], ("https://ollama.com/api/balance", {"Authorization": "Bearer cloud"}))
        self.assertIn("$72.50 left of $100.00 · resets in 1h", rows[0][1])
        self.assertEqual(rows[1], ("Purchased credits", "$25.00"))

    def test_ollama_prefers_pi_cloud_key_and_handles_legacy_quotas(self):
        payload = {"included": {"session": {"remaining_percent": 0, "resets_at": NOW + 3600}}}
        with patch.dict(os.environ, {}, clear=True), patch.object(app, "pi_credential", return_value="from-pi") as pi, \
                patch.object(app, "opencode_ollama_key") as opencode, patch.object(app, "get_json", return_value=payload):
            rows = app.ollama_cloud_rows(NOW)
        pi.assert_called_once_with("ollama-cloud", "print-api-key")
        opencode.assert_not_called()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "Session quota")
        self.assertIn("0.0% left · resets in 1h", rows[0][1])

    def test_agy_reset_uses_capture_time_and_disabled_buckets_are_excluded(self):
        data = {"captured_at": NOW - 60, "quota": {
            "gemini-5h": {"remaining_fraction": 0.5, "reset_in_seconds": 180},
            "3p-weekly": {"remaining_fraction": 0.99, "disabled": True},
        }}
        rows = app.agy_rows(data, NOW)
        self.assertEqual([label for label, _ in rows], ["Gemini 5-hour", "AI credits"])
        self.assertIn("50.0% left · resets in 2m", rows[0][1])

    def test_claude_collector_keeps_only_quota_and_marks_old_data_stale(self):
        payload = {"transcript_path": "private.jsonl", "rate_limits": {
            "five_hour": {"used_percentage": 0, "resets_at": NOW - 60},
            "seven_day": {"used_percentage": None},
        }}
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"XDG_CACHE_HOME": temp}):
            result = subprocess.run([LAUNCHER, "--capture-claude"], input=json.dumps(payload),
                                    text=True, capture_output=True, check=True, timeout=5)
            self.assertEqual(result.stdout, "")
            snapshot = app.read_snapshot(app.claude_cache_path())
            self.assertEqual(set(snapshot), {"captured_at", "rate_limits"})
            self.assertEqual(set(snapshot["rate_limits"]), {"five_hour"})
            rows = app.claude_snapshot_rows(snapshot, NOW)
            self.assertIn("100.0% left · reset time passed · stale", rows[0][1])

    def test_claude_native_cache_requires_current_account_and_keeps_exact_reset(self):
        config = {
            "oauthAccount": {"accountUuid": "current-account"},
            "cachedUsageUtilization": {
                "fetchedAtMs": 1_799_999_990_000,
                "accountUuid": "current-account",
                "utilization": {
                    "five_hour": {"utilization": 32, "resets_at": "2027-01-15T09:00:00Z"},
                    "seven_day_sonnet": {"utilization": 13},
                },
            },
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ".claude.json"
            path.write_text(json.dumps(config))
            snapshot = app.claude_native_snapshot(path)
            self.assertEqual(snapshot["captured_at"], NOW - 10)
            rows = app.claude_snapshot_rows(snapshot, NOW)
            self.assertIn("68.0% left · resets in", rows[0][1])
            self.assertEqual(rows[1][0], "Sonnet weekly")
            config["oauthAccount"]["accountUuid"] = "new-account"
            path.write_text(json.dumps(config))
            self.assertEqual(app.claude_native_snapshot(path), {})

    def test_mistral_budget_does_not_treat_null_or_zero_budget_as_full(self):
        data = {"vibe_budget": {"initial_budget": "300", "currency": "EUR",
                                "usage_percentage": "42.5", "reset_at": NOW + 3600},
                "api_budget": {"initial_budget": "0", "usage_percentage": "0"}}
        rows = app.mistral_rows(data, NOW)
        self.assertEqual(rows[0][0], "Vibe monthly")
        self.assertIn("57.5% left (172.50 EUR) · resets in 1h", rows[0][1])
        self.assertEqual(rows[1], ("API monthly", "No included budget reported"))
        self.assertEqual(app.mistral_rows({}, NOW)[1], rows[1])

    def test_mistral_can_use_pi_key_for_read_only_billing(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(app, "pi_credential", return_value="fake-key") as pi, \
                patch.object(app, "get_json", return_value={}) as get:
            self.assertEqual(app.mistral_snapshot(), {})
        pi.assert_called_once_with("mistral", "print-api-key")
        self.assertEqual(get.call_args.args[:3], ("https://api.mistral.ai/v1/billing/budget",
                                                 {"Authorization": "Bearer fake-key"}, "Mistral billing"))

    def test_malformed_provider_response_does_not_break_report(self):
        def bad_provider(now):
            raise ValueError("secret provider payload")

        self.assertEqual(app.fetch(bad_provider, NOW, "Account balance"),
                         [("Account balance", "Unable to read provider data")])


if __name__ == "__main__":
    unittest.main()
