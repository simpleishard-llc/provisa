# Connect an MCP Client to an Agent

Every agent has its own address for MCP clients such as Claude Desktop. A client connected there works as that agent. It gets the agent's instructions and skills, and it reads only the agent's domains.

The client brings its own AI model. Your organization needs none configured for this, and you do not need the right to chat in Provisa.

## Find the address

Open **Agents**. Each agent you may use shows its MCP address with a copy button, and so does the agent's own page. Whoever defines the agent also finds it in the agent's form on the **Commands** page.

The address is the MCP server's address followed by the agent's name:

```text
https://data.example.com:8101/mcp/agents/sales_desk
```

No address is shown while the MCP server is off. An administrator turns it on by setting `PROVISA_MCP_PORT` and restarting Provisa.

## Connect the client

A client that speaks MCP over HTTP needs the address and a token. Send the token as `Authorization: Bearer <token>`. A personal access token from your profile works, and so does a token from your identity provider. When the address does not say which organization you mean, name it in the `X-Org-Provisa` header.

Claude Desktop starts a local program, so it reaches Provisa through a bridge called `mcp-proxy`. Install the bridge on the same machine with `pip install mcp-proxy`. Then open **Settings**, **Developer**, **Edit Config** and add an entry:

```json
{
  "mcpServers": {
    "sales_desk": {
      "command": "mcp-proxy",
      "args": [
        "--transport", "streamablehttp",
        "--headers", "Authorization", "Bearer <token>",
        "https://data.example.com:8101/mcp/agents/sales_desk"
      ]
    }
  }
}
```

Restart Claude Desktop after you save. To use several agents side by side, give each an entry of its own, named after the agent.

On a local install that asks for no sign-in, leave the `--headers` line out. The **Connect Claude Desktop** panel in Explore shows the exact command for your install. Add `/agents/` and the agent's name to the address it gives.

## Who can connect

You need an entitlement to the agent. Provisa checks it on every request, so access that is taken away ends at the next one.

An agent you are not entitled to gets the same answer as one that does not exist: a 404 that repeats the name you asked for. Check the spelling first, then ask the owner of the agent's domain for access.

An agent gives you no data of its own. Through it you read what your roles already allow, within the domains the agent works in.

## The tool list is always the short one

At an agent's address the client is offered the short tool list, whatever your deployment offers elsewhere. An agent with skills adds one tool, `get_skill`, which returns a skill by name.

`?tools=full` is refused there with a 400. Remove it from the address, or use `?tools=sip`, which asks for the short list by name. For the full list, connect to the MCP server's own address, the part before `/agents/`.

## Featured commands lie in the agent's domains

A call at the agent's address stays within the agent's domains. A featured command must therefore belong to the agent's own domain or to one listed under **Other domains**.

Provisa checks this when you save the agent. If a command is outside, the save is refused with a message that names the command and its domain:

```text
Not saved: the command write_off is in the domain finance, which is not one
of the agent's domains. Add finance under Other domains, or remove the command.
```

Commands that ship with Provisa can be featured by any agent.

A command can move to another domain after the agent was saved. From then on the agent's address no longer offers it, and the next save of the agent names it.
