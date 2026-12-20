# Development notes

1. Keep the four loops independent; avoid adding synchronous inference or OS automation to the screen/audio callbacks.
2. Keep API keys in `backend/.env`; never commit `.env` or credentials.
3. Add tests for parsers, command validation, frame staleness, and interruption behavior before optimizing speed.
4. Preserve manual approval as the default when adding action types.
5. Record benchmark conditions and failure cases. Do not report only best-case latency.
