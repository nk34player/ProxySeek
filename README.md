# ProxySeek

**IMPORTANT LEGAL NOTICE:** This project is strictly for educational and research purposes. It is designed to illustrate technical concepts related to API integration, browser automation, and local server bridging. Users assume full responsibility for ensuring their usage complies with all relevant terms of service, local laws, and regulations. The authors and contributors provide this software "as is" and expressly disclaim any liability for direct, indirect, incidental, or consequential damages, including but not limited to account suspension, data loss, or any other adverse outcomes resulting from its use. By using this software, you acknowledge that you are solely responsible for your actions and agree to hold the authors harmless.

**Unofficial Python client and local HTTP server bridge** for authorized DeepSeek web-chat accounts, featuring automated Cloudflare clearance refresh, multi-account session routing, and OpenAI-compatible APIs for **Codex, VS Code, and OpenCode**.

---

## Highlights

- **Codex, VS Code & OpenCode Support**: One local server exposes OpenAI Responses (`/v1/responses`) and Chat Completions (`/v1/chat/completions`) plus `/v1/models`.
- **All-in-One Launcher (`main.py`)**: ANSI-colored interactive manager that automatically handles virtual environment detection, setup, and profile configuration.
- **Authorized Multi-Account Routing**: Round-robins new sessions across manually authenticated accounts while keeping each conversation sticky to one account.
- **Local Clearance Refresh**: Browser-assisted refresh of `cf_clearance` for accounts you control.
- **Python Client & API**: Pure Python client (`DeepSeekAPI`) and FastAPI native server for chat, file uploads, and streaming completions.

---

## Requirements

- Python 3.10+
- Google Chrome (for automated Cloudflare bypass)

---

## Quick Start

Just run `main.py` using any Python installation — it automatically handles initial setup, virtual environment management, dependency checks, and opens the interactive menu:

```bash
python main.py
```

`main.py` will guide you through:
1. **Interactive Chat** (terminal CLI chat interface)
2. **Native HTTP API** (FastAPI endpoint on port 8018)
3. **OpenAI Compatible Response Server** (choose Codex or OpenCode, then auto-install that client's local provider configuration)
4. **Login / Token Capture** (launches browser to save credentials & Cloudflare clearance)

---

## Features & Usage

### Authorized Multi-Account Setup

Each account must be authenticated manually in the visible browser. ProxySeek does not create accounts, store passwords, bypass signup CAPTCHAs, or replay a rate-limited request through another account.

```bash
python main.py --run login --account personal
python main.py --run login --account work
```

Credentials are stored in gitignored files under `data/accounts/<label>/cookies.json`. When the native or OpenAI-compatible server starts, it discovers valid account files automatically. New chat sessions are assigned round-robin; an existing conversation remains on its original account. Errors and rate limits are returned to the caller rather than retried on another account.

The older `data/cookies.json` and `DEEPSEEK_AUTH_TOKEN` configurations remain supported as a `default` account.

### Clearance Refresh Daemon

The daemon is a short-lived local helper. The refresher starts it, requests clearance for `https://chat.deepseek.com`, and then stops it. The daemon launches Chromium, waits for the Cloudflare interstitial to clear, and returns the browser's cookies and user agent.

- `cf_clearance` proves that the browser passed a Cloudflare challenge; it is not the DeepSeek account login.
- `userToken` is the account authentication credential captured only by the visible manual-login flow.
- Automated clearance refresh preserves the existing `userToken` when the temporary browser does not return one.
- The daemon binds only to `127.0.0.1`, accepts only the DeepSeek HTTPS origin, and does not expose the former HTML/cookie-header endpoint.

Use this only with accounts and services you are authorized to access, and do not expose the daemon port to a network.

### Codex, VS Code Extension & OpenCode Integration

ProxySeek includes one OpenAI-compatible server (`proxyseek.server.openai_compat.app`) for both client protocols:

- **Codex / VS Code** use the Responses API at `/v1/responses`.
- **OpenCode** uses streaming Chat Completions at `/v1/chat/completions`.
- Both clients use `/v1/models` and the same local model aliases.
- OpenCode receives DeepSeek thinking in the standard `reasoning_content` field, including streaming responses, so its reasoning/details panel can display it separately from the final answer.
- Stable client session IDs keep each Codex task or OpenCode conversation attached to the same DeepSeek chat, including after ProxySeek restarts. OpenCode Desktop's `X-Session-Id` and `x-session-affinity` headers are recognized automatically; ProxySeek hashes the identity before saving the persistent mapping, so the raw OpenCode session ID is never written to the state file.

#### Auto-Installing Codex Profile
Select **Option 3**, choose **Codex**, and select a limits profile, or run:

```bash
python main.py --run openai --client codex --codex-profile safe
```

This configures `~/.codex/config.toml` and writes a custom catalog to `~/.codex/deepseek-local.models.json`.

- **DeepSeek Chat (Local)** (`gpt-5.5`): Fast instant chat mode.
- **DeepSeek Expert (Local)** (`gpt-5.6-sol`): DeepSeek reasoning mode.

#### Auto-Installing OpenCode Provider
Select **Option 3** and choose **OpenCode**, or run:

```bash
python main.py --run openai --client opencode
```

This safely upserts only the `proxyseek` provider and default model in `$XDG_CONFIG_HOME/opencode/opencode.json` (or `~/.config/opencode/opencode.json`). Existing plugins, agents, commands, and unrelated providers are preserved, and an existing file is backed up before it changes.

---

### Configuration & Limit Profiles

Configuration options live in `proxyseek.config.Settings` and can be set in `.env` or environment variables:

| Variable | Default | Description |
|---|---|---|
| `DEEPSEEK_AUTH_TOKEN` | *(empty)* | Account bearer token for DeepSeek chat |
| `DEEPSEEK_DATA_DIR` | `data` | Directory where `cookies.json` is stored |
| `DEEPSEEK_ACCOUNTS_DIR` | `data/accounts` | Directory containing authorized account subdirectories |
| `FASTAPI_SERVER_PORT` | `8018` | Native HTTP API server port |
| `CODEX_COMPAT_PORT` | `8000` | OpenAI-compatible Responses and Chat Completions server port |
| `SERVER_PORT` | `8000` | Cloudflare bypass daemon port |

#### Token Limit Profiles
- **Safe Profile**: 100,000 context window / 60,000 auto-compaction threshold / 8,000 tool output limit.
- **Extreme Profile**: 256,000 context window / 140,000 auto-compaction threshold / 20,000 tool output limit.

---

### Python Library Usage

```python
from proxyseek import DeepSeekAPI

api = DeepSeekAPI(auth_token="your_bearer_token")
session_id = api.create_chat_session()

for chunk in api.chat_completion(session_id, "Explain quantum computing in simple terms"):
    if chunk["type"] == "text":
        print(chunk["content"], end="", flush=True)
```

---

### Manual Package Installation (Optional)

If you prefer to install the package into your environment manually:

```bash
pip install -e .
```

To include development dependencies (`pytest`, `ruff`, `mypy`):

```bash
pip install -e ".[dev]"
```

---

### Testing & Verification

Run the unit test suite (cached results are automatically disabled and cleared):

```bash
pytest
```

---

## Project Layout

```
src/proxyseek/
├── accounts.py               # Authorized discovery and sticky routing
├── config.py                 # Pydantic Settings & environment defaults
├── exceptions.py             # Shared DeepSeek error hierarchy
├── pow/solver.py             # WASM proof-of-work challenge solver
├── client/
│   ├── transport.py          # curl_cffi HTTP transport & cookie handler
│   ├── sse.py                # DeepSeek SSE stream parser
│   └── api.py                # DeepSeekAPI client wrapper
├── cloudflare/
│   ├── bypasser.py           # DrissionPage Cloudflare challenge bypasser
│   ├── bypass_server.py      # Standalone bypass HTTP daemon
│   └── cookie_refresher.py   # Cookie refresh & login capture
├── server/
│   ├── app.py                 # Native FastAPI HTTP server (port 8018)
│   ├── session_manager.py     # Persistent client-to-DeepSeek conversation mapping
│   ├── openai_compat/         # OpenAI-compatible Codex/OpenCode server (port 8000)
│   │   ├── app.py             # FastAPI app for Responses, Chat Completions & models
│   │   └── protocol.py        # Protocol translator and model mappings
│   └── routes/                # API routes (health, sessions, files, messages)
└── cli/chat.py                # Terminal REPL chat interface
```

---

## Credits & Acknowledgments

ProxySeek is inspired by and incorporates code architecture from [deepseek-for-free](https://github.com/redeflesq/deepseek-for-free) by [redeflesq](https://github.com/redeflesq). For full details and open-source attributions, see [CREDITS.md](CREDITS.md).

---

## License

MIT License.
