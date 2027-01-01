# Define an agent

An agent answers questions about one subject, using the domains and commands you give it. You define one on the **Commands** page: choose **Command** to add one and pick **Agent** as the type. **Agent** on the Agents page opens the same form. The form needs a name, a domain and at least one role. The other tabs can wait, and nothing exists until you save.

To start from an agent you already have, open it and choose **Duplicate**.

## Start from the one Provisa ships

**Ask your data** is on the Agents page of every installation. It answers a question with a short summary and a chart or table. Below them you can see the query in each language and how the agent got there.

You can't change it, but **Copy** starts a new agent from it. That is often quicker than starting empty, because the copy already has a working page and instructions.

## Name, domain and roles

The name is part of the agent's address, so it cannot be changed later. Begin with a lowercase letter. After it you can use digits and underscores too.

Each agent belongs to one domain. Anyone with the right to define agents in that domain can change or delete it.

Roles decide who may use the agent, and a role that inherits from one you choose may use it too. Opening the chat page also takes the right to chat. Using an agent never gives anyone more data: it reads as the person asking, under the same row rules and masks.

## Other domains and commands

An agent reads its own domain and the ones you list under **Other domains**. Everything else is out of its reach, even for a person whose roles allow more.

**Featured commands** are the only commands the agent may call. List functions and webhooks here, or other agents. The agent is told to try them first. It writes a query of its own when none of them fits the question.

If a role may use this agent but not another agent it calls, the form warns you. A person in that role is refused at the point where the other agent is called.

## Purpose and opening

The **purpose** is one sentence saying what the agent is for. People read it when they choose an agent, and the agent is told it as well. Where the agent is called as a command, the purpose is its description.

With **Chat page** on, people open the agent from the Agents page. Turn it off for an agent that only programs use, through its MCP address or as a command.

The **opening message** appears at the start of a conversation. You can write it in Markdown. **Suggested questions** are buttons, one for each line you write, and pressing one asks that question at once.

To show the chat inside another application, list that application's address under **Sites it may be embedded in**. See [Embed an Agent in Your Application](embedded-agents.md).

## Hints

Hints tell people and programs how a command behaves. Every type of command has them, and you can leave any of them not declared.

| Hint | Yes means |
|---|---|
| Deterministic | The same input gives the same answer. An agent's form does not ask this. |
| Idempotent | Calling it twice does no more than calling it once. |
| Reversible | What it changes can be undone. |
| Reaches outside | It calls a service Provisa does not run. |

A hint grants no right and lifts no approval. Leave it as not declared when you are unsure.

## Steps

A step is one thing the agent does to answer. The **Steps** tab shows each one's type and what it is given, along with the result.

A new agent has a single step, **Infer a result**, and the AI model does it. The model gets the agent's instructions and tools, and works out for itself how to answer.

You can choose the provider and model for that step. A provider is an AI service your organization has set up. Leave it empty to use the organization's own model. Some providers do not list their models, and then you type the model's name.

### Set the steps yourself

You can write the steps instead, so that the agent does the same thing on every call and uses no model. Remove the **Infer a result** step, then choose **Add a step** and pick its type:

| Step | What it does |
|---|---|
| Run a query | Runs a SQL statement that reads. Write `$1`, `$2` and so on where a value goes. |
| Execute a command | Calls one of the agent's featured commands with the arguments you give it. |
| Write text | Fills a text result. Write `${region}` for a value asked with the question, and `{{sales.0.total}}` for the column `total` in the first row of the result `sales`. |

Type each value in, or take it from what is asked with the question, from a setting, or from the rows of an earlier step. Under **Result**, choose which of the agent's results the step fills in.

The arrows move a step up or down. Renaming a step also renames it in the later steps that take values from it.

Saving is refused, with the reason, when the steps cannot run. For example, a step may take a value only from a step before it, and every result needs a step that gives it. For now, a step done by the model must be the only step.

You can also get the steps from a conversation that went well. Send it to `POST /admin/agent-definitions/<name>/plan`, and the reply holds its steps. Read them, change what you need, and save them as the agent's.

## Instructions and skills

Instructions tell the agent how to work, such as which definitions to use and how to word an answer. They come after Provisa's own rules and cannot remove them. An MCP client that connects to the agent's address receives the same instructions and decides for itself how to use them.

A skill holds instructions for one kind of task, such as closing the month. The agent sees each skill's name and description, and reads the rest only when a task needs it. Name a skill with lowercase letters and digits joined by single hyphens. Its `SKILL.md` must begin with that same name and a description:

```markdown
---
name: month-end
description: How to close a month. Use when asked for final monthly figures.
---

Leave out orders that were returned after the last day of the month.
```

You can add more files to a skill and refer to them from `SKILL.md`.

## Results

Results are the named answers an agent returns and keeps up to date. An agent with none declared answers in one text.

| Type | Holds |
|---|---|
| Rows | A table of data |
| Estimates | Numbers with their units, and a range and basis where the agent gives them |
| Text | Prose |
| Image | A picture |

**What it holds and what changes it** is written for the agent. It reads these words to decide what to put in the result and which messages should change it.

An image comes from one of two places. Provisa can draw a bar chart from a result that holds rows, using the column that names each bar and the column with the number. Otherwise, one of the agent's featured commands returns the picture.

On the **Instructions** tab, **When to update the results** says which requests should change them. The agent goes by meaning, so other words that ask for the same thing count too. A question about the results leaves them as they are.

You can also make a result from a conversation. Under an answer that ran a query, choose to add it to the page as a table or a chart. The answer becomes a result of the agent, named after the table it reads. It opens with the rows of that query, and later messages change it along with the other results. Anything that calls the agent gets it too. This needs the right to change the agent.

## Values asked with the question

An agent can ask for typed values beside the question, such as a region or a date. People fill them in on the page. Programs pass them as arguments when they call the agent.

A value marked **Required** must be given each time. Any other value falls back to its default, if it has one.

## Settings

A setting changes how the agent works without a change to the agent itself. Every setting has a default, except one of type **Domains**, which starts as all the domains the agent may read.

**Set by** says who may change it:

- **Whoever defines the agent:** the default in this form applies to everyone.
- **Each person, for themselves:** a person's choice affects only their own use. A program can pass a value when it calls the agent.

An agent that answers questions about data can have the setting **Answers may use**. It takes [one of three choices](features.md#natural-language-query-strict-mode): **API**, **SQL / Cypher**, or **SQL / Cypher, any join**. The last is offered only to people whose role may bypass approved relationships. Anyone else using an agent set to it gets **SQL / Cypher**.

## Page layout

The **Page** tab lays out the agent's page beside a live view with sample results. The live view starts once the agent has a name, a domain and a role.

**Views** chooses what the page offers and what it opens in. Results shows what the agent keeps up to date. Chat shows the whole conversation. With **Automatic**, the page offers both when the agent has results or its layout shows data, and Chat alone otherwise. A person who comes back finds the view they used last.

In Results, open an earlier update to make its results current again. A side question leaves the results alone.

Once a conversation has started, Results has one place to type: the box under the conversation. The question box stays only to hold the values and choices set beside a question, if there are any.

An agent with no layout gets a plain page. Choose **Lay the page out** to start from that page and change it.

## Blocks

A page is made of blocks. Each has a type and a width, and appears in the order you put it in.

A block that shows data, such as a table or a chart, can draw a result of the agent's answer, which changes with the conversation. It can also draw a metric or a view, or run a query you write. That data is read when the page opens, with the rights of the person reading it, and the conversation doesn't change it.

A **Filter** block sets a named page value. Other blocks use that value:

- A query takes it as `$1`, `$2` and so on, in the order you choose the values. Give each of those filters a default.
- A view or metric is narrowed to the rows where a column you name equals it.
- An entity record or graph uses it as the key of the record to show.

The agent is told the current page values with each question.

A **Button** block sends a question, runs a command or opens a page in Provisa. Its last field holds what that needs. To open a page, for example, write the page's address.

If you may edit the agent, you can add an answer from the conversation to its page as a chart or a table. The page then reads the query behind that answer each time it opens.

## Call one from a query or program

An agent is also a [command](commands.md), so SQL, Cypher, SPARQL, GraphQL, REST, gRPC and MCP can call it with no further setup. The question comes first, then the values it asks for:

```sql
SELECT * FROM sales_desk('Which regions missed their target last month?');
```

```cypher
CALL sales_desk('Which regions missed their target last month?', 'summary')
YIELD text
RETURN text
```

A call returns one result as rows. The last argument, `result`, says which. Leave it out and you get the first declared result.

The caller must be entitled to the agent, as on its page. A call has nobody present to confirm a change, so it only reads. Work that no person started, such as a scheduled refresh, can't call an agent.

An agent that calls another runs it as the person who started the first, inside the same time limit and budget. An agent that would end up calling itself is refused, and the message shows the circle.

To give an AI client the agent's own address, see [Connect an MCP Client to an Agent](agents-mcp.md).
