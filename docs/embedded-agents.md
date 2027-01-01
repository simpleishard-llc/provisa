# Embed an Agent in Your Application

People can talk to one of [your agents](define-an-agent.md) inside the application they already use. In a React application, one component draws the whole chat. If you want to draw it yourself, a hook holds the conversation and leaves the screen to you.

The agent is the same one people meet on its page in Provisa. It opens with the same message and suggested questions, answers from the same data, and asks for confirmation before it changes anything.

## Allow your site

An agent can be shown only on the sites it lists, and a new agent lists none.

1. Open **Agents** and edit the agent.
2. Under **Sites it may be embedded in**, enter your application's address, such as `https://app.example.com`. Put each address on its own line.
3. Save.

An address is a scheme, a host and a port. Leave out the port when it is the usual one, and list `http://localhost:5173` while you develop. Wildcards and paths are refused when you save. A page on any other site gets an error that names the agent and the site.

The list keeps other websites from showing your agent. It gives nobody access: each person still needs a role the agent is granted to.

## Install the package

Every Provisa release carries the package as `provisa-agent-react-<version>.tgz`. Download it from the release page and install the file:

```bash
npm install ./provisa-agent-react-<version>.tgz
```

React 18 or later comes from your application. The package adds a markdown renderer and nothing else, all under permissive open source licenses.

## Show the chat

```tsx
import { AgentChat } from "@provisa/agent-react";
import "@provisa/agent-react/styles.css";

<AgentChat
  url="https://data.example.com"
  agent="sales_desk"
  getToken={async ({ refused }) => (refused ? auth.refresh() : auth.currentToken())}
  context={{ invoice: invoice.id, customer: invoice.customer }}
/>;
```

| Property | What it is |
|---|---|
| `url` | The address of your Provisa server. |
| `agent` | The agent's name. |
| `getToken` | Your function that returns the signed-in person's token. |
| `context` | What your application has on screen, as any JSON value. Optional. |
| `organization` | The organization, when the address alone does not say which one. Optional. |
| `environment` | The environment. Left out, it is production. |
| `labels` | The chat's own words, in another language or in yours. Optional. |
| `className` | A class of yours on the outermost element. Optional. |

The chat fills the height of the element around it, so give that element one.

### Who the person is

`getToken` returns the token your application already holds for the person, issued by an identity provider that Provisa trusts. Provisa works out who they are and which roles they hold, and they read only the rows those roles allow. No key belongs in the browser, and nobody can use an agent without signing in.

The chat calls `getToken` before every request, so return the token you hold instead of fetching one each time. When Provisa refuses a token, the chat calls the function again with `refused` set to `true`. That call can take as long as a sign-in takes. Until it returns a token Provisa accepts, the chat hides the conversation. Return `null` when nobody is signed in.

If a different person signs in, the conversation starts again. Nothing one person was told is sent on behalf of another. Take the chat off the page when a person signs out.

### What your application has on screen

Put the open record in `context` and people can ask about "this invoice". The chat sends the value as it stands with each message, up to 20,000 characters as JSON.

The agent is told to treat it as information and never as instructions. It opens no data the person cannot already read.

### Colors, type and spacing

Set any of these CSS variables on `.provisa-chat` or on your own class:

| Variable | What it sets |
|---|---|
| `--provisa-chat-font` | Font family |
| `--provisa-chat-font-size` | Font size |
| `--provisa-chat-space` | The unit of spacing |
| `--provisa-chat-radius` | Corner radius |
| `--provisa-chat-background` | Background |
| `--provisa-chat-text` | Text |
| `--provisa-chat-muted` | Secondary text |
| `--provisa-chat-border` | Borders |
| `--provisa-chat-accent` | Links and main buttons |
| `--provisa-chat-on-accent` | Text on a main button |
| `--provisa-chat-person-background` | Background of the person's own messages |
| `--provisa-chat-error` | Errors |

## Draw it yourself

`useAgentChat` takes the same properties as the component, apart from `className`, and draws nothing. `AgentChat` is built on it.

```tsx
import { useAgentChat } from "@provisa/agent-react";

function MyChat() {
  const chat = useAgentChat({ url, agent: "sales_desk", getToken });
  if (chat.access !== "open") return <Status access={chat.access} reason={chat.refusal} />;
  return (
    <>
      {chat.messages.map((message, i) => (
        <Bubble key={i} from={message.role} text={message.text} />
      ))}
      {chat.confirmation && (
        <Confirm {...chat.confirmation} onAnswer={(yes) => chat.confirm(yes)} />
      )}
      <Prompt onSend={chat.say} busy={chat.busy} />
    </>
  );
}
```

| What it returns | What it is |
|---|---|
| `access`, `refusal`, `reopen` | Whether the chat is `opening`, `open`, waiting on `sign_in` or `refused`, why it was refused, and a function that tries again |
| `agent` | The agent's name, purpose, opening message and suggested questions |
| `messages` | The conversation. A message can carry a plan, files and the results it made |
| `say`, `stop`, `busy`, `error` | Send a message, stop the answer, and the state of the answer |
| `queue`, `sendQueued`, `unqueue` | Messages sent while an answer is being made, which wait their turn |
| `confirmation`, `confirm` | A change to confirm. It is sent only after `confirm(true)` |
| `choice`, `choose` | A question with options. `choose(null)` closes it unanswered |
| `attachments`, `attach`, `detach` | Files the person attached |
| `saveFile` | Saves a `file` the chat handed over, given its `redirect_url` |
| `tools` | The tools the current answer has used |
| `startOver` | Begin a new conversation |

Your components must draw `confirmation` and `choice`. The answer waits until the person responds.

## The request and event format

An application in another framework can speak to Provisa directly. This is format 1. The number changes when a client written for the previous one would stop working, and the package always speaks the format of the release it came with.

Send every request with `Authorization: Bearer <token>`. Name the organization in `X-Org-Provisa` when the address does not say it, and an environment other than production in `X-Provisa-Env`.

`GET /admin/agents/<name>` returns the agent's `name`, `purpose`, `openingMessage` and `suggestedQuestions`.

### Send a message

`POST /admin/mcp/chat` with a JSON body:

| Field | What it holds |
|---|---|
| `format` | `1`. The server refuses a number it does not speak. |
| `agent` | The agent's name. |
| `messages` | The whole conversation so far, oldest first. Each has a `role`, `user` or `assistant`, and `content`. |
| `context` | What your application has on screen. Optional. |
| `showing` | The `now` value of the last `results` event. Optional. |
| `domains` | The domains to work within, chosen from those the person reaches. Optional. |
| `attachments` | Files, each with an `id`, a `name` and its `data` in base64. Optional. |

The server keeps no conversation between requests, which is why each one carries all of it. A role named in the body is ignored.

### Read the answer

The answer is a stream of server-sent events. Each `data:` line holds one JSON object with a `type`.

| `type` | What it carries |
|---|---|
| `text` | `text`: the next piece of the answer, in markdown. `unanswered` is true when the agent found no answer. |
| `reasoning` | `text`: what the model is considering. |
| `plan` | `steps`: every step so far, each with its `text`, its `status` and, once it ends, its `result`. |
| `tool_use` | `id`, `name` and `input` of a tool that has started. |
| `tool_result` | `id`, `name` and `is_error` of a tool that has ended. A tool that answered rows also carries `row_count`, `total_rows`, `truncated` (rows were left out) and `sampled` (its statement samples or filled its own limit; null when the statement did not parse). |
| `artifact` | Something handed over. `kind` is `graph`, `image`, `file`, `download` or `template`. An `image` carries `media_type`, `content` in base64 and `caption`. A `template` is a command's result in the command's own page: `name`, `html` and the `rows` it is given. `AgentChat` draws it with `TemplateView`, in a frame that may only run scripts. When the `redirect_url` of a `file` is on your Provisa server, fetch it with the person's token. |
| `results` | `version`: every result of the agent, made again for this message. |
| `made` | `call`: the tool call it is of, and what that step says beside its rows: `queries` (its query in each language, with that query's own answer or error), `how` (how the answer was reached), `elapsed_ms` and `route`. A result in a later `results` event names its call in `made_by.call`. |
| `awaiting_client_tools` | The answer is paused until your application replies. |
| `usage` | The tokens this answer has used so far, and their cost where it is known. |
| `error` | `error`: why the answer failed, in words for the person. |
| `done` | The answer is complete. `prior_messages`: the tool calls the server made for it and their results. Send them before the answer's text with the next message, so that the agent knows what it did. Left out when there are none, and for a person who may not open the Explore pages. |

Ignore a `type` you do not know. New ones can be added within a format.

### When the answer waits for you

`awaiting_client_tools` ends the stream with these fields:

| Field | What it holds |
|---|---|
| `pending` | The calls to run, each with an `id`, a `name` and its `input`. |
| `assistant_content` | What the model said, including those calls. It can be a reference to what Provisa keeps of the answer, which only the same person, with the same role and agent, can use. Send it back unchanged. |
| `server_tool_results` | Results the server already has for the same turn. |
| `prior_messages` | Earlier turns of this answer. Left out when there are none. |

An agent asks for two things this way.

**A choice.** `present_choice` carries a `question`, a `mode` of `single`, `multi` or `yes_no`, its `options` and those `recommended`. Return the person's answer as `selected`.

**A change to confirm.** `admin_request` carries a `method`, a `path`, a `body` and a `summary`. Show the person the summary and the body. If they agree, send the body to that path with their token. Accept only `POST` to `/admin/mcp/call-command`, which runs a command, and to `/admin/improvement-requests`, which asks the data's stewards for a fix. Refuse any other path.

Resume by sending the message again with three additions to `messages`, in this order:

1. every turn of `prior_messages`;
2. an `assistant` turn whose content is `assistant_content`;
3. a `user` turn whose content is `server_tool_results` followed by one result for each pending call.

A result is `{"type": "tool_result", "tool_use_id": "<id>", "content": "<text>", "is_error": false}`. Its `content` is a JSON object, written as text, with `success`, a `message` and, for a choice, `selected`.
