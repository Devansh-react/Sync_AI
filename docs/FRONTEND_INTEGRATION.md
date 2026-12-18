# Frontend integration boundary

No frontend is implemented in this repository. A browser client may call the documented API only when `CORS_ALLOWED_ORIGINS` contains its exact origin. Authentication is an explicit `Authorization: Bearer <API key>` header; the API does not use cookies and CORS credentials are disabled.

Do not expose feed, reader, or platform-admin API keys in a public browser bundle. Put a trusted backend or a short-lived, narrowly scoped proxy in front of this service if a browser integration is required. See [DEPLOYMENT.md](DEPLOYMENT.md) for runtime configuration and [OPERATIONS.md](OPERATIONS.md) for evidence handling.
