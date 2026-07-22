# ProxySeek

Unofficial Python client and local HTTP server bridge for DeepSeek web chat, featuring automated Cloudflare-challenge bypass and seamless integration with **OpenAI Codex / VS Code extension**.

---

## Highlights

- **Codex & VS Code Extension Support**: Built-in OpenAI Responses API bridge (`/v1/responses`, `/v1/models`) supporting model catalog profiles (**DeepSeek Chat (Local)** and **DeepSeek Expert (Local)**).
- **All-in-One Launcher (`main.py`)**: ANSI-colored interactive manager that automatically handles virtual environment detection, setup, and profile configuration.
- **Cloudflare Bypass**: Automated browser-driven solver for `cf_clearance` challenges mid-session.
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
3. **Codex Responses API** (auto-installs profile & models into Codex app / VS Code extension)
4. **Login / Token Capture** (launches browser to save credentials & Cloudflare clearance)

---

## Features & Usage

### Codex & VS Code Extension Integration

ProxySeek includes an OpenAI Responses API compatibility server (`proxyseek.server.openai_compat.app`) that integrates directly with Codex CLI and official VS Code extensions.

#### Auto-Installing Codex Profile
Select **Option 3** in `main.py` or run:

```bash
python main.py --codex-profile safe
```

This configures `~/.codex/config.toml` and writes a custom catalog to `~/.codex/deepseek-local.models.json`.

- **DeepSeek Chat (Local)** (`gpt-5.5`): Fast instant chat mode.
- **DeepSeek Expert (Local)** (`gpt-5.6-sol`): DeepSeek reasoning mode.

---

### Configuration & Limit Profiles

Configuration options live in `proxyseek.config.Settings` and can be set in `.env` or environment variables:

| Variable | Default | Description |
|---|---|---|
| `DEEPSEEK_AUTH_TOKEN` | *(empty)* | Account bearer token for DeepSeek chat |
| `DEEPSEEK_DATA_DIR` | `data` | Directory where `cookies.json` is stored |
| `FASTAPI_SERVER_PORT` | `8018` | Native HTTP API server port |
| `CODEX_COMPAT_PORT` | `8000` | OpenAI Responses API bridge port |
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
│   ├── session_manager.py     # In-memory session manager
│   ├── openai_compat/         # OpenAI Responses API server for Codex (port 8000)
│   │   ├── app.py             # FastAPI app for /v1/responses & /v1/models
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
