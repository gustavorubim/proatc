# Contributing to Pro ATC

Thanks for helping improve this project. Keep changes reviewable: open a focused issue or pull request, describe the problem and expected result, and include evidence for the change.

## Development

Start with [AGENTS.md](AGENTS.md), which is for people too: the first steps, the rules and what is settled. Use [the development guide](docs/development.md) for the Electron/TypeScript frontend and Python engine. Install the documented dependencies and run from a fresh branch.

## Before submitting a pull request

Follow [the testing guide](docs/testing.md). For docs-only changes, inspect the rendered pages and links. For engine or packaging changes, the documented checks are required; do not skip platform or simulator verification without explaining the limitation.

- Keep implementation changes separate from formatting or documentation cleanup. Avoid checking in caches, credentials, or unrelated generated artifacts.
- Describe what you tested and any limitations or skipped checks. Preserve attribution, fixture provenance and reproducibility information.
- For documentation, check relative links, images and diagrams in GitHub's rendered preview.
- Do not use this project for real-world flight operations; examples and results concern simulation or research only.
- Remove identifying details from reports, and do not post your OpenRouter key or private simulator logs.
