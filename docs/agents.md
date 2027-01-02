# Agents that act under your approval

An agent can act for you when you are not there to answer, if you approve that in advance. The approval is an instruction in your own words, such as "reorder stock when it is short, up to $100 an order". You give it in a chat with the agent or on the agent's page, and you can edit or withdraw it at any time.

The agent judges whether an action is covered by your words. It asks when it is unsure or when the change is hard to undo. Text it reads in data, a document or a reply never approves anything.

## What limits it

The agent acts as you, in the roles you chose when you gave the approval. It reads and writes what those roles allow you to read and write, as far as you still hold them, and nothing more. To give it a tighter limit, choose a narrower role.

Each action is recorded in the audit log as yours, with the agent named as its source. The agent's actions are also listed for you, each with the words of your approval it said covered it.

Before an update or a delete, the agent reads the rows the statement would touch and keeps them with the action. The change then runs held to the keys of those rows, so it cannot reach a row that was not read first. A statement whose rows cannot be told from it does not run. That covers a MERGE, a TRUNCATE, a write inside another statement and a write on a table with no registered key.

## Runs started by a trigger

A trigger on a table can start the agent when the table changes or an event fires on it. The agent is told which table and which event. It is never handed the changed rows: it reads them itself through your role, so a row rule or a mask on that table applies to what it sees.

You can save an agent trigger only on a table your role reads. The same check runs again each time the trigger fires. A trigger written by a config file, or saved before your role lost the table, is refused before the agent starts, and its run record says it was refused. The agent learns nothing about that table's changes.

A trigger on a schedule has no table, and only your approval and your roles limit it.

## When a row rule takes effect

A row rule or a mask applies to every read made after it changes.

Each turn of a conversation reads under the rules in force when it reads, and so does each run a trigger starts. Before its first read Provisa records how your role reads each table. It checks again when the agent's words or actions are kept. If a rule, a mask, your entitlement lists or one of your attributes changed in between, what was kept is withheld from you. It is withheld even if the change was undone before the agent finished: a rebuild of the model, or a save of your lists or attributes, in between is enough.

A run that a trigger starts also reads your attributes again before each step. If one changed, the run ends there, as it does when a role is taken from you, and its later reads and closing words do not happen.

Rows that an earlier turn already showed you, while you were allowed to read them, stay in that conversation. A later turn can quote them and act on them. A tightened rule is not applied back over a conversation's history, except where an answer in it paused (see [What ends a paused answer](#what-ends-a-paused-answer)).

## What ends a paused answer

An agent's answer pauses when it asks you to choose something or to confirm a change in your browser. If you may not open the Explore pages, Provisa keeps what the answer had read on the server until you reply. The conversation then depends on what was kept, and it ends in these cases:

- The way your role reads a table that answer read has changed. A new row rule, a mask, a change to your entitlement lists, a removed table, or a column added to that table each count.
- The conversation has gone unused for 7 days.
- You continue it as another person, in another role or with another agent.

A change to a table the answer did not read leaves the conversation going. The tables it read include those a row rule looks up and those behind a view. The names and descriptions of tables and columns the agent looked up stay in a kept answer, even if your role can no longer see them.

Provisa cannot tell which tables some steps read, such as a command, a metric, statistics, a drawn graph, an entity lookup, a text search, or a question the agent turned into a query. After such a step, a change to any table your role reads ends the conversation.

When a conversation ends this way, the chat says so and asks you to start a new one.

To apply a tightened rule to everything, start a new conversation.
