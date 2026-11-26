## RedGreen

**What it does:** When an agent claims a bug is fixed, RedGreen does not trust the transcript. It re-runs the test command on the current worktree, reconstructs the pre-change tree (including uncommitted work via a throwaway index commit), overlays only new/changed test files, and runs the same command again. Only **red before + green after** counts as proof. Anything else is a precise veto (`UNPROVEN`, `FABRICATED`, `TAMPERED`, etc.). If the model ignores the veto, `transform_llm_output` stamps the delivered message **UNPROVEN**.

**Hermes surfaces used:** `pre_tool_call` / `post_tool_call` (mutation + test-run capture), `pre_verify` (completion gate), `transform_llm_output` (stamp), `on_session_end`, five tools, `/redgreen` command, bundled `redgreen:negative-control` skill, `hermes redgreen` CLI.

**Disclosure (rule 13):**
- **Git:** reads repo state; creates temporary `git worktree`s under the system temp directory; may write loose objects via a temporary index for dirty snapshots (never touches real index/stash). Git plumbing uses a minimal environment and disables repo hooks and fsmonitor.
- **Test runs:** re-runs the agent's test command through Hermes' `terminal` tool via `ctx.dispatch_tool`, so normal approval and the configured sandbox apply. The engine fallback is argv-only with `shell=False`; minimal env (PATH, locale, toolchain vars; provider keys stripped). Never parses a command from the reply text.
- **Local storage:** `~/.hermes/plugin-data/redgreen/` for verdict JSON and self-contained HTML certificates.
- **Network:** none. No telemetry. No API keys required.
- **Credentials:** does not read `.env`, `auth.json`, or external credential stores.

**Validation:** 42 unit tests and `python3 demo.py` pass at the pinned `ea0ac48222989cc670a0d810ca8ea984082f369b` (see PR CI). Approval-denied and timed-out re-runs are classified as `BLOCKED` / `INCONCLUSIVE`.

**Demo:** https://x.com/KrisKumarS26166/status/2120597112388047027 (~88s). Offline repro: `python3 demo.py`.
