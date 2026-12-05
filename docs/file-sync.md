# Experimental development file sync

Use a single web replica and a development project with end-to-end encryption disabled. The relay sees the file contents in transit; use HTTPS and do not include secrets. Smuggler must opt in, and its working directory (or `BOOTLEG_SYNC_ROOT` override) must be a supported writable root. Presence alone does not advertise that capability.

```sh
bootleg --json instances list
bootleg --json sync --container-id container_<id> --changes changes.json
```

The selected repository project is used unless `--project-id` is given. The CLI discovers the current session for the named container and sends one request to that session. Use `--session-id smuggler_session_<id>` to require an exact match to a session you already selected. `--changes -` reads the same JSON array from stdin.

```json
[
  {"op":"put","path":"app/hello.txt","expected_sha256":null,"text":"Hello\n"},
  {"op":"delete","path":"app/old.txt","expected_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
]
```

A `put` with a null or omitted digest creates a file only if absent. Replacement and deletion require a lowercase SHA-256 of the **current remote bytes**. The example digest is a placeholder. Parent directories must already exist. `bootleg diff` remains read-only and cannot tell you whether these preconditions hold. No patches, file modes, directory operations, or restart are sent. One manifest has 1–64 changes; the manifest and encoded HTTP payload (including the session envelope) are each capped at 12 KiB. It is never split or retried automatically.

Exit 0 means the agent reported `applied`; it does not mean the app is ready. `rejected`, `not_dispatched`, and `unknown` receipts exit 1, as do request errors. If the outcome is `unknown` or the HTTP response is lost, remote changes may have taken effect. Inspect the target and reconcile before submitting again.

## Executable smoke test

From the checkout containing all Bootleg repositories, build `bootleg` with `cargo build --manifest-path bootleg-cli/Cargo.toml --locked` and the Linux agent with `docker build -f bootleg-smuggler/Dockerfile -t bootleg-sync-demo .`. Run:

```sh
uv run bootleg-cli/scripts/acceptance_sync.py \
  --cli bootleg-cli/target/debug/bootleg --image bootleg-sync-demo
```

The smoke test uses both executables, an isolated relay fixture, and a disposable Docker tmpfs. Run the separate web integration suite with `cd bootleg-web && bash scripts/test-integration.sh --presence` to test the real relay.
