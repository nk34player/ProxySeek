# 🚀 ProxySeek

**Unofficial Python client + local HTTP server bridge** for authorized DeepSeek web-chat accounts. OpenAI-compatible APIs for Codex, VS Code, and OpenCode.

## ✨ Features

- 🔌 **OpenAI-compatible** – `/v1/responses` + `/v1/chat/completions` + `/v1/models`
- 👥 **Multi-account routing** – round-robin, sticky conversations
- 🧹 **Cloudflare clearance refresh** – browser-assisted daemon
- 🚀 **All-in-one launcher** – `python main.py` handles setup, menu, and auto-config for Codex/OpenCode

## ⚡ Quick Start

```bash
python main.py
```

Follow the interactive menu to chat, start the HTTP API, or configure your client.

## 📦 Manual Install

```bash
pip install -e .
```

## 📄 License

MIT
