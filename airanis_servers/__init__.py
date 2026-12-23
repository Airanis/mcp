"""Airanis MCP servers: small, general tools for the Airanis harness (or any MCP client).

Each module is a server: `python -m airanis_servers.<name>`. Settings come from the environment (see each module and
McpService: <NAME>_MCP_HOST, _PORT, _TRANSPORT, _TOKEN). AIRANIS_LANG ("en", "fr") sets the language of the few words
a server writes itself (days, months, weather); the model rephrases the rest.
"""
