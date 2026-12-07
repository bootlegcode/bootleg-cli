# Repository sync

Run `bootleg login` and `bootleg config` in the repository, then run `bootleg sync` after editing. `--project-id` overrides the configured project. `--json` reports each container and its outcome.

The CLI discovers connected, repository-sync-capable Smugglers in the project. It compares each clean reported build commit with one capture of your current working tree: committed changes, staged and unstaged edits as they appear on disk, and unignored new files. If any target has no usable clean build commit, or its commit isn't an ancestor of HEAD, nothing is uploaded; fetch missing history or redeploy a clean build. No files or hashes need to be supplied manually.

Smuggler checks the build-file hashes and tracks the applied overlay in memory for its process lifetime. Subsequent syncs update that overlay; reverting local changes restores the original remote files and removes previously added files. Start a fresh container if its workspace is externally modified or its previous apply partially failed. Use a dedicated development project: this command replaces the target's previous overlay with yours; there is no user lock or multi-container rollback.

Use a compatible CLI, web relay and Linux Smuggler with `BOOTLEG_SYNC_ENABLED=true`, `BOOTLEG_BUILD_COMMIT` set to the full image build commit, and `BOOTLEG_BUILD_DIRTY=false` for a genuinely clean build. The agent and app must use the same seeded, writable, dedicated tmpfs. Use a single web replica and an active development project with end-to-end encryption disabled. Use HTTPS and review unignored files for secrets: the relay sees the contents. The CLI excludes its repository config and refuses known sensitive paths and unsupported source entries.

Changes are limited to regular UTF-8 files, with at most 64 changes and a 12 KiB encoded upload per target. Parent directories must already exist. This transport does not support binary replacement, executable files, whole-tree atomic swaps, or automatic build/reload/restart. Use an app that reads files on demand or reloads itself. The CLI preflights all targets locally, then submits one session-fenced request per target; results can differ across targets. It does not retry.

## Raw diagnostic upload

`bootleg sync-upload --container-id container_<id> --changes changes.json` is the old one-target transport diagnostic. `--session-id` requires a particular session and `--changes -` reads stdin. Do not mix raw and repository sync on the same workspace.

```json
[
  {"op":"put","path":"app/hello.txt","expected_sha256":null,"text":"Hello\n"},
  {"op":"delete","path":"app/old.txt","expected_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
]
```

A `put` with a null or omitted digest creates a file only if absent. Replacement and deletion require a lowercase SHA-256 of the **current remote bytes**. The example digest is a placeholder. Parent directories must already exist. `bootleg diff` remains read-only and cannot tell you whether these preconditions hold. No patches, file modes, directory operations, or restart are sent. One manifest has 1–64 changes; the manifest and encoded HTTP payload (including the session envelope) are each capped at 12 KiB. It is never split or retried automatically.

For either command, exit 0 means all selected agents reported `applied`; it does not mean the app is ready. `rejected`, `not_dispatched`, and `unknown` receipts exit 1, as do request errors. If the outcome is `unknown` or the HTTP response is lost, remote changes may have taken effect. Inspect the target and reconcile before submitting again.

## Executable smoke test

From the checkout containing all Bootleg repositories, build `bootleg` with `cargo build --manifest-path bootleg-cli/Cargo.toml --locked` and the Linux agent with `docker build -f bootleg-smuggler/Dockerfile -t bootleg-sync-demo .`. Run:

```sh
uv run bootleg-cli/scripts/acceptance_sync.py \
  --cli bootleg-cli/target/debug/bootleg --image bootleg-sync-demo
```

The smoke test uses both executables, an isolated relay fixture, and a disposable Docker tmpfs. Run the separate web integration suite with `cd bootleg-web && bash scripts/test-integration.sh --presence` to test the real relay.
