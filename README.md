# Paperless MCP

A lightweight, **read-only** Streamable HTTP server for Paperless-ngx 3.6.2,
built with the official Python MCP SDK. The server forwards each client's
personal `Authorization: Bearer ...` token to Paperless as
`Authorization: Token ...` and uses API version 10. Paperless enforces access
permissions. The server does not use a shared admin token or maintain its own
search index.

| Tool | Result |
| --- | --- |
| `search_documents` | Full-text search and filters for correspondent, document type, tags, and creation date. Results include IDs, links, and snippets when available. Without a query, results are sorted by creation date, newest first. |
| `get_document` | Metadata and a slice of the OCR text. Pass `next_offset` to read the next slice (`null` at the end). Offsets count Unicode characters, not bytes. |
| `ask_documents` | A Paperless chat answer with source links. Optionally restrict the question to one document ID. The source list may be empty if no documents match. |
| `list_taxonomy` | Tags, correspondents, and document types with IDs and counts of visible documents. Use `kind` to page through one category. |

Lists return up to 25 items per page and category. `next_page: null` marks the
last page. All tools declare `readOnlyHint: true`. Write access is not supported.

## Run and test locally

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
PAPERLESS_URL=http://127.0.0.1:8000 \
PAPERLESS_PUBLIC_URL=http://127.0.0.1:8000 \
.venv/bin/python server.py
```

This example binds to loopback. `PAPERLESS_URL` is the internal Paperless
address. `PAPERLESS_PUBLIC_URL` is the browser-accessible Paperless address
without a path, used to build document links. `/mcp` on port `3001` requires a
Bearer header on **every** request. MCP initialization only checks the header
format; Paperless validates the token when a tool is called. `/healthz` does not
require a token and checks whether the MCP process responds, not whether it can
reach Paperless.

## VS Code and Hermes

- **VS Code, editor-managed configuration:** Copy [`mcp.json`](./mcp.json)
  to `.vscode/mcp.json` or merge it into your existing configuration.
  Enter the full MCP URL (including `/mcp`) and your personal Paperless token
  when VS Code prompts you. The token field is masked.
- **Native GitHub Copilot harness:** The
  [native Copilot configuration](https://code.visualstudio.com/docs/agents/reference/mcp-configuration)
  uses `mcpServers` instead of `servers` and does not support `inputs`. Set
  `type` to `"http"`, `url` to `"${PAPERLESS_MCP_URL}"`, and the
  `Authorization` header to `"Bearer ${PAPERLESS_MCP_TOKEN}"`. Set both variables
  in the environment that runs the Copilot harness. Do not put the token in a
  configuration file.
- **Nous Hermes Agent:** Add the following entry to
  [`config.yaml`](https://hermes-agent.nousresearch.com/docs/reference/mcp-config-reference).
  Provide `PAPERLESS_MCP_TOKEN` through the agent instance's secret management.

  ```yaml
  mcp_servers:
    paperless:
      url: "https://mcp.example.test/mcp"
      headers:
        Authorization: "Bearer ${PAPERLESS_MCP_TOKEN}"
      timeout: 90
  ```

Replace the example URL with your own endpoint. The environment running the
client must be able to reach the endpoint on your LAN. A Microsoft 365 Copilot
Enterprise license does not by itself determine MCP availability or which
model backend VS Code or Hermes uses.

## Deploy on the Docker host

Place the checkout at `container-scripts/docker-build/paperless-mcp/`. Run the
[deployment script](./createDockerContainer-paperless-mcp.sh) from the checkout,
or place it in `container-scripts/`. It requires Docker Engine 28 or later
for multiple `--network` options and `gw-priority`. Before deployment, verify
the IPv4 address, MAC address, DNS and DHCP reservation, and reachability
**from another device on the LAN**. With macvlan, a failed ping from the Docker
host does not prove the address is available.

Before creating or replacing the container, set `MCP_LAN_IP`, `MCP_LAN_MAC`,
`MCP_LAN_HOSTNAME`, and `PAPERLESS_PUBLIC_URL` in the environment. For example,
set `PAPERLESS_PUBLIC_URL` to `https://paperless.example.test`, replacing it
with the URL you use to open Paperless in your browser. Then run:

```sh
bash createDockerContainer-paperless-mcp.sh
docker inspect --format '{{.State.Health.Status}}' paperless-mcp
```

The script can build the image locally (with an optional `git pull --ff-only`)
or reuse an existing image. It creates the container with `docker create` and
prompts separately before starting it. It uses the `dockerIoTnet` and
`paperless-net` Docker networks and does not publish a port on the Docker
host. `PAPERLESS_URL` defaults to `http://paperless:8000`. If a reverse proxy
forwards a different `Host` header, add it to `MCP_EXTRA_ALLOWED_HOSTS` as a
comma-separated list of exact hostnames, with ports where applicable. Wildcards
are not allowed.

Running the script again without arguments leaves an existing container
unchanged or offers to start it if stopped. For an update or a network
configuration change, use `bash createDockerContainer-paperless-mcp.sh --recreate`.
The script only stops and removes the old container after the image is ready and
you explicitly confirm replacement.

## Security and data handling

- `/mcp` checks the `Host` header against an allowlist and rejects browser
  origins. The request body is limited to 64 KiB and must arrive within
  5 seconds. Tool calls to Paperless have an overall deadline of 15 seconds
  (75 seconds for chat) and response size limits. Paperless returns the full
  OCR text; the MCP server slices it for the client. The server does not
  follow redirects.
- The MCP server does not log tokens, search terms, or document contents.
  Tool logs contain only the tool name, duration, and status. Use TLS at a
  LAN reverse proxy when working with real tokens: plain HTTP sends Bearer
  tokens and documents unencrypted. Keep access on the LAN and do not allow
  routing or port forwarding from untrusted networks. The internal connection
  to Paperless also uses plain HTTP by default.
- The server labels tool output as untrusted data, adds a warning to the
  request sent to Paperless AI, and exposes no write tools. This does **not**
  guarantee protection against prompt injection. Check sensitive answers
  against the original document and avoid automatically approving other
  agent tool calls.
- `ask_documents` uses the AI backend already configured in Paperless,
  such as Azure Foundry. The MCP server does not call a model API directly.
  Results can also enter the model context in VS Code or Hermes. If you require
  that your data not be used for training, verify the policy for **every backend
  you actually use**, including the GitHub Copilot or Hermes model provider.
  See
  [Azure Foundry](https://learn.microsoft.com/en-us/azure/foundry/responsible-ai/openai/data-privacy)
  and [Microsoft Copilot Enterprise Data Protection](https://learn.microsoft.com/en-us/copilot/plan/enterprise-data-protection).

## Verify a live deployment

1. Confirm that Docker reports the container as `healthy`. Rerun the
   deployment script without arguments and check that it leaves the running
   container unchanged. In VS Code or MCP Inspector, connect via Streamable
   HTTP with your own Bearer header and check that four tools are listed.
2. Try questions such as "What was the total on the purchase order?",
   "Which insurance documents do I have from 2026?", and "Summarize the loan
   agreement." Verify the links and key claims against the original documents
   in Paperless.
3. Reconnect with a restricted user's personal token. Verify that a shared
   document can be found and that a known unshared document does not appear
   in `search_documents` or chat references. Both `get_document` and
   `ask_documents` scoped to that document must deny access. Keep tokens and
   document contents out of test logs.

## License

Paperless MCP is licensed under the [MIT License](./LICENSE).
