# Third-party notices

Direct dependencies and models, with their licences. Update this file in the same
commit that adds a dependency (`uv add`). Transitive packages are pinned in `uv.lock`.

## Python packages (runtime)

| Package | Licence | Used for |
|---|---|---|
| [pydantic-ai-slim](https://pypi.org/project/pydantic-ai-slim/) with the `openai` extra | MIT | Agent framework; `OllamaModel` |
| [openai](https://pypi.org/project/openai/) (via the extra) | Apache-2.0 | Client for Ollama's OpenAI-compatible API |
| [pydantic-ai-slim](https://pypi.org/project/pydantic-ai-slim/) `mcp` extra, via [fastmcp-slim](https://pypi.org/project/fastmcp-slim/) and [mcp](https://pypi.org/project/mcp/) | Apache-2.0 / MIT | MCP client (`MCPToolset`) |
| [fastmcp](https://pypi.org/project/fastmcp/) | Apache-2.0 | First-party MCP servers |
| [pydantic-settings](https://pypi.org/project/pydantic-settings/) | MIT | `PA_*` settings |
| [httpx](https://pypi.org/project/httpx/) | BSD-3-Clause | Ollama native API (`pa doctor`, `pa probe`) |
| [tzdata](https://pypi.org/project/tzdata/) | Apache-2.0 | IANA time zones on Windows |
| [keyring](https://pypi.org/project/keyring/) | MIT | Secrets in the Windows Credential Manager (`WinVaultKeyring`); no plaintext fallback |

## Python packages (development only, not distributed)

| Package | Licence |
|---|---|
| pytest | MIT |
| ruff | MIT |
| pyright | MIT |
| pre-commit | MIT |
| detect-secrets (pre-commit hook) | Apache-2.0 |

## Models and runtimes (not distributed in this repository)

| Item | Licence | Notes |
|---|---|---|
| Qwen3.5-4B via Ollama `qwen3.5:4b` (digest `d8b0f5e9760c`) | Apache-2.0 | Base of `pa-qwen3.5-4b:8k`; licence text from `ollama show qwen3.5:4b --license` |
| [Ollama](https://github.com/ollama/ollama) | MIT | Local model server, installed separately |
