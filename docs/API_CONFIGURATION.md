# API CONFIGURATION GUIDE – Google Gemini, OpenAI & Web Search

This guide explains how to generate API keys, store them securely in `.env`, test connectivity, manage rate limits, and control API costs when scaling toward 200,000 records.

> **Security Rule:** Never hardcode API keys in Python scripts, PowerShell scripts, Streamlit code, or documentation. Always keep keys inside `.env` (which is excluded from version control).

---

## 1. Google Gemini API Key Generation

1. Go to **Google AI Studio**: https://aistudio.google.com/
2. Sign in with your Google account.
3. Click **Get API key** → **Create API key**.
4. Select or create a Google Cloud project and copy the generated key.
5. Recommended default model in this project: `gemini-2.5-flash` (fast, cost-effective, supports `application/json` structured output via the `google-genai` SDK).

---

## 2. OpenAI API Key Generation

1. Go to **OpenAI Platform**: https://platform.openai.com/
2. Click your profile / **Dashboard** → **API keys** → **Create new secret key**.
3. Name the key (e.g., `business-matrix-local`), copy it immediately, and add billing credits under **Settings → Billing** if needed.
4. Recommended default model in this project: `gpt-4o-mini` (fast, economical, supports `response_format={"type": "json_object"}`).

---

## 3. Optional Web Search API Keys (Tavily / Serper)

`research\web_research.py` grounds AI research in real Indian government and banking portals (`.gov.in`, `.nic.in`, `rbi.org.in`, `sidbi.in`, `msme.gov.in`, `midcindia.org`, etc.):
- **If `TAVILY_API_KEY` is set:** Uses Tavily Search API (`https://api.tavily.com/search`).
- **Else if `SERPER_API_KEY` is set:** Uses Serper Google Search API (`https://google.serper.dev/search`, `gl=in`).
- **If neither is set:** Automatically falls back to DuckDuckGo HTML search (zero key required, though dedicated search APIs are more reliable for high-volume 200k runs).

---

## 4. `.env` File Creation & Environment Variables

In `C:\Users\gaikw\Desktop\Excel Automation\business_matrix_automation\`:

```powershell
Copy-Item .env.example .env
notepad .env
```

Example `.env` structure (placeholders only):
```dotenv
DEFAULT_AI_PROVIDER=gemini

GEMINI_API_KEY=<paste_your_gemini_api_key_here>
GEMINI_MODEL=gemini-2.5-flash

OPENAI_API_KEY=<paste_your_openai_api_key_here>
OPENAI_MODEL=gpt-4o-mini

TAVILY_API_KEY=
SERPER_API_KEY=

MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=<paste_your_mysql_password_here>
MYSQL_DATABASE=business_matrix

API_RATE_LIMIT_RPM=30
BATCH_SIZE=25
MAX_RETRIES=3
RETRY_BASE_DELAY=2.0
```

In the Streamlit UI (**9. API Settings**), keys are displayed strictly via `mask_secret()` (e.g., `AIza****abcd` or `Not Configured`).

---

## 5. Testing API Configuration

### Verify Settings Are Loaded (Without Printing Secrets)
```powershell
python -c "from config.settings import get_settings, mask_secret; s=get_settings(); print('Provider:', s.default_ai_provider); print('Gemini:', mask_secret(s.gemini_api_key)); print('OpenAI:', mask_secret(s.openai_api_key))"
```

### Live Single-Row Dry Test (Without Modifying Excel)
```powershell
python -c "from research.ai_research import AIBusinessResearcher; r=AIBusinessResearcher(provider='gemini'); out=r.research_business('3', 'Defence Manufacturing & Military Supplies', 'Military Armoured Vehicles Rural & Frugal Solutions'); print('Status:', out.verification_status, 'AI:', out.data['ai_implementation'], 'Robots:', out.data['robots_used'], 'Sources:', len(out.source_records))"
```
*(Replace `provider='gemini'` with `provider='openai'` to test OpenAI.)*

---

## 6. Error Handling & Rate Limits

- **Rate Limiter (`RateLimiter` in `research\ai_research.py`):** Enforces spacing between API requests based on `API_RATE_LIMIT_RPM` (default `30` requests/minute).
- **Automatic Retry (`RetryManager` in `automation\retry_manager.py`):**
  - Transient errors (HTTP `429` rate limits, timeouts, network blips, temporary JSON parse errors) are retried up to `MAX_RETRIES` times (default `3`) with exponential backoff + random jitter (`RETRY_BASE_DELAY=2.0`s).
  - Non-retryable configuration errors (`GEMINI_API_KEY is not configured`, `OPENAI_API_KEY is not configured`, authentication failures) fail fast without wasting retries, and are logged to `research_logs` and `processing_status`.

---

## 7. API Cost Management for ~200,000 Records

1. **Test on Small Batches First:** Run `Max Pending Rows = 5` or `25` in the dashboard (`--max-records 5` in CLI) to verify prompt quality and token usage before large runs.
2. **Use Flash / Mini Models:** Keep `gemini-2.5-flash` or `gpt-4o-mini` for bulk processing; reserve heavier models only for complex re-checks.
3. **Never Re-Process Completed Rows:** `BatchProcessor` checks both Excel cell completeness and SHA-256 `record_hash` in `processing_status` + `logs\checkpoint.json` so completed rows are skipped automatically.
4. **Tune `API_RATE_LIMIT_RPM` and `BATCH_SIZE`:**
   - Free/Starter tier: `API_RATE_LIMIT_RPM=10`–`15`, `BATCH_SIZE=25`.
   - Paid tier: `API_RATE_LIMIT_RPM=60`+, `BATCH_SIZE=50`–`100`.
5. **Use Provider Spending Caps:** Set monthly hard spend limits inside Google Cloud Billing and OpenAI Platform Billing before launching multi-thousand-row runs.
