default:
    just --list

# Bump the CLI version and push a release commit and tag to origin.
release part="patch":
    python3 scripts/release.py {{quote(part)}}

# Request a Homebrew formula update PR after the GitHub Release is published.
update-homebrew:
    gh workflow run update-bootleg.yml --repo bootlegcode/homebrew-tools --ref main
