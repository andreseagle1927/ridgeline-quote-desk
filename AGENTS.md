# Assistant session logging

At the beginning of each session working in this project, read `.chat-history/log.md` for prior context. If it does not exist, create the `.chat-history` directory and the log file.

After every assistant response, append one entry to `.chat-history/log.md`. Do not overwrite or delete earlier entries. Use this exact format:

---
- timestamp: "<ISO 8601 timestamp if available, otherwise estimate based on conversation order>"
- user_prompt: "<the user's original prompt>"
- assistant_response_summary: "<concise, specific summary of the response, including relevant functions, endpoints, or key decisions>"
- files_affected: "<comma-separated files explicitly created or modified in that response, or none>"

Create the directory and file as needed. Keep `files_affected` limited to files explicitly created or modified in the response being logged. Before writing, redact secrets such as API keys, tokens, passwords, and `.env` values as `***` in every field, including `user_prompt`. Escape quotes and line breaks as needed to preserve the format. Perform this logging without asking for confirmation.
