# AI Hub Telegram bot on Render

Render configuration: runtime Python; build command `pip install -r aihub_requirements.txt`; start command `uvicorn aihub_web:app --host 0.0.0.0 --port $PORT`; branch `ai-hub-render`.

Set environment variables in Render: `BOT_TOKEN` (a newly rotated Telegram token), `AI_API_KEY` (a newly rotated AI STAR key), `OWNER_ID=6319356231`, `AI_BASE_URL=https://ai.starimg.ru/v1`. Render provides `RENDER_EXTERNAL_URL` automatically; if it is absent set `PUBLIC_URL=https://YOUR-SERVICE.onrender.com`.

Do not put secrets in Git. Webhook registration occurs on startup when `BOT_TOKEN` and public URL are configured. Only the owner can issue AI prompts. Models are the exact IDs supplied by the user; availability has not been verified. In-memory history is reset on instance restart. Free Render services may spin down after inactivity.
