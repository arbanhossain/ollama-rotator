# ollama-proxy

A reverse proxy that forwards requests to Ollama Cloud and automatically rotates API keys when a rate limit (HTTP 429) is hit.

## How it works

```
Your app → localhost:11435 → ollama.com (key 1)
                              ↓ 429? rotate
                           ollama.com (key 2)
                              ↓ 429? rotate
                           ollama.com (key 3) → response streamed back
```

Your local Ollama server (for local models) stays untouched on `localhost:11434`.

## Requirements

- Python 3.6+ (no external packages needed)
- One or more Ollama Cloud accounts with API keys

## Setup

**1. Get your API keys**

For each Ollama Cloud account, go to [ollama.com](https://ollama.com) → Settings → API Keys and generate a key.

**2. Edit `config.json`**

```json
{
  "listen_host": "127.0.0.1",
  "listen_port": 11435,
  "upstream_host": "ollama.com",
  "upstream_port": 443,
  "cooldown_seconds": 60,
  "keys": [
    { "name": "account-1", "api_key": "olk_aaaa..." },
    { "name": "account-2", "api_key": "olk_bbbb..." },
    { "name": "account-3", "api_key": "olk_cccc..." }
  ]
}
```

You can add as many keys as you have accounts.

**3. Run it**

```bash
python3 ollama_proxy.py
```

## Usage

Point your apps at `http://localhost:11435` instead of `localhost:11434`.

```bash
# curl
curl http://localhost:11435/api/chat \
  -d '{"model": "llama3.3:70b", "messages": [{"role": "user", "content": "Hello"}]}'

# ollama CLI
OLLAMA_HOST=http://localhost:11435 ollama run llama3.3:70b

# environment variable (set once in your shell profile)
export OLLAMA_HOST=http://localhost:11435
```

Apps that support an "Ollama URL" setting (Open WebUI, Msty, etc.) can be pointed at `http://localhost:11435` directly.

## Running as a service

Run the install script — it creates the systemd service file, enables linger, and starts the service:

```bash
bash install-service.sh
```

This automatically detects your Python path and project directory, so no manual editing is needed.

### Managing the service

```bash
# Check status
systemctl --user status ollama-proxy

# Follow logs
journalctl --user -u ollama-proxy -f

# Restart after editing config.json
systemctl --user restart ollama-proxy

# Stop
systemctl --user stop ollama-proxy
```

The service starts automatically on boot, even without logging in.

## Config options

| Field | Default | Description |
|---|---|---|
| `listen_host` | `127.0.0.1` | Interface to listen on. Use `0.0.0.0` to expose on your network. |
| `listen_port` | `11435` | Port your apps connect to. |
| `upstream_host` | `ollama.com` | Ollama Cloud hostname. |
| `upstream_port` | `443` | Ollama Cloud port. |
| `cooldown_seconds` | `60` | How long a rate-limited key is skipped before being retried. |
| `keys` | — | List of `{ "name", "api_key" }` objects. Rotated round-robin. |

## CLI options

```
python3 ollama_proxy.py --help

  -c, --config PATH   Path to config file (default: config.json)
  -p, --port PORT     Override listen port
  -v, --verbose       Enable debug logging
```

The `OLLAMA_PROXY_CONFIG` environment variable can also set the config path.
