# Deploying Business Matrix on Coolify

This repository is ready for **Coolify** using either a **Dockerfile** deployment (recommended with a Coolify-managed MySQL 8.x database) or **Docker Compose**.

## Option A: Dockerfile + Coolify Managed MySQL (Recommended)

1. **Create a MySQL 8.x Database in Coolify**
   - In your Coolify project, add a **MySQL** resource (version 8.0 or 8.4).
   - Note the internal host, port (`3306`), database name, username, and password.

2. **Create the Application in Coolify**
   - Add a new **Application** pointing to this Git repository.
   - Set **Build Pack** to `Dockerfile`.
   - Set **Dockerfile Location** to `/Dockerfile` (repo root).
   - Set **Ports Exposes** to `8000`.
   - Set **Health Check Path** to `/api/health`.

3. **Configure Environment Variables in Coolify**
   Set these required variables in the Coolify **Environment Variables** tab:
   - `HOST=0.0.0.0`
   - `PORT=8000`
   - `DB_HOST=<your-coolify-mysql-host>`
   - `DB_PORT=3306`
   - `DB_NAME=business_matrix` (or your Coolify DB name)
   - `DB_USER=<your-mysql-user>`
   - `DB_PASSWORD=<your-mysql-password>`
   - `AUTO_CREATE_MYSQL_DB=false` (recommended for non-root managed MySQL users)
   - `RUN_DB_INIT_ON_START=true`
   - `AUTH_REQUIRED=true`
   - `AUTH_SECRET_KEY=<generate-64-char-hex-secret>` (e.g. `openssl rand -hex 32`)
   - `SESSION_COOKIE_SECURE=true` (when served over HTTPS)
   - `CORS_ALLOWED_ORIGINS=https://your-domain.com`
   - `GEMINI_API_KEY=...` / `OPENAI_API_KEY=...`

4. **Optional: Bootstrap Initial Super Admin**
   Set these on first boot (and remove/clear `INITIAL_SUPER_ADMIN_PASSWORD` afterward if desired):
   - `INITIAL_SUPER_ADMIN_EMAIL=admin@your-domain.com`
   - `INITIAL_SUPER_ADMIN_PASSWORD=<strong-password>`

5. **Persistent Volumes (Recommended)**
   Mount persistent volumes in Coolify for:
   - `/app/business_matrix_automation/logs`
   - `/app/business_matrix_automation/backup`
   - `/app/business_matrix_automation/output`
   - `/app/business_matrix_automation/input`

6. **Production CAPTCHA, SMTP, and Google OAuth**
   - Replace localhost reCAPTCHA test keys with your production domain keys (`RECAPTCHA_SITE_KEY`, `RECAPTCHA_SECRET_KEY`) or Cloudflare Turnstile keys (`CAPTCHA_PROVIDER=turnstile`).
   - Configure `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`, and `EMAIL_DELIVERY_MODE=smtp` for live Email OTP delivery.
   - For Google OAuth, add `https://your-domain.com` as an Authorized JavaScript origin and `https://your-domain.com/api/auth/google/callback` as an Authorized redirect URI in Google Cloud Console.

## Option B: Docker Compose in Coolify

1. Add a **Docker Compose** resource in Coolify pointing to `/docker-compose.yml`.
2. Fill in the required environment variables in Coolify (`AUTH_SECRET_KEY`, `MYSQL_ROOT_PASSWORD`, `MYSQL_PASSWORD`, `GEMINI_API_KEY`, `CORS_ALLOWED_ORIGINS`, etc.).
3. Expose port `8000` on the `api` service and attach your domain with HTTPS enabled.
