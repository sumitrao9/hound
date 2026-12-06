# Quick Start Guide

## Requirements
- Python 3.10+
- Playwright browsers

## Installation

### Option 1: pip install from GitHub (recommended)
```bash
# Create virtual environment (recommended)
python3 -m venv .venv
source .venv/bin/activate  # Linux/Mac
# .venv\Scripts\activate   # Windows

# Install hound
pip install git+https://github.com/sumitrao9/hound

# Install Playwright browsers
playwright install chromium
```

### Option 2: Local development
```bash
git clone https://github.com/sumitrao9/hound
cd hound
python3 -m venv .venv
source .venv/bin/activate
pip install -e .[server]
playwright install chromium
```

## Usage

### As MCP Server (stdio)
```bash
hound-mcp
```
Configure in your MCP client:
```json
{
  "mcpServers": {
    "hound": {
      "command": "hound-mcp",
      "env": {
        "HOUND_DEFAULT_BUDGET": "1200",
        "HOUND_HEADLESS": "1"
      }
    }
  }
}
```

### As HTTP MCP Server (24/7 hosted)
```bash
export HOUND_API_KEY="your-secret-key"
export HOUND_HOST=0.0.0.0
export HOUND_PORT=8000
hound-mcp-http
```
MCP endpoint: `http://localhost:8000/mcp` (also mounted at `/`)
Health check: `http://localhost:8000/health`

Auth: Send `Authorization: Bearer <HOUND_API_KEY>` header.

### Docker
```bash
docker build -t hound-mcp .
docker run -p 8000:8000 -e HOUND_API_KEY=secret hound-mcp hound-mcp-http
```

## Environment Variables
| Variable | Default | Description |
|----------|---------|-------------|
| `HOUND_DEFAULT_BUDGET` | `1200` | Token budget per response |
| `HOUND_MAX_BUDGET` | `20000` | Maximum budget |
| `HOUND_HEADLESS` | `1` | Run headless |
| `HOUND_DB` | `hound-selectors.db` | Selector memory database |
| `HOUND_API_KEY` / `HOUND_API_KEYS` | unset | Bearer auth (comma-separated) |
| `HOUND_HOST` / `HOUND_PORT` | `0.0.0.0` / `8000` | HTTP bind |
| `HOUND_JSON_RESPONSE` | `0` | JSON vs SSE |
| `HOUND_STATELESS` | `0` | Stateless sessions |

## Tools (13)
- `browser_open` - Navigate and get budgeted snapshot
- `browser_snapshot` - Re-read page (delta by default)
- `browser_act` - Click/fill/press/select/hover
- `browser_find` - Find by accessible text
- `browser_extract` - Extract with fields map
- `browser_heal` - Repair selectors
- `browser_content` - Budgeted text extraction
- `browser_eval` - Run JS in page context
- `browser_wait` - Wait for selector/text/state
- `browser_scroll` - Scroll page/element
- `browser_screenshot` - JPEG screenshot (budget-aware)
- `browser_pdf` - PDF export (Chromium)
- `browser_budget_report` - Session token spend

