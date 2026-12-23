# Against the alternatives

If you are choosing a durable workflow engine, compare features first.
Temporal, DBOS, LangGraph, and Restate all have features
that `without-durability` lacks, and [Gaps](index.md#gaps) lists the main ones.

This page compares the designs instead.
Each system has to decide what its durable state _is_,
what identifies a step across a replay,
and what guarantees that only one writer runs at a time.

| | Closest piece here | What it has that this does not |
|---|---|---|
| **[Temporal](https://docs.temporal.io/workflows)** | `stepwise` | An event history replayed in order, a versioning API for changing in-flight code, retries and timeouts, visibility and search, a determinism sandbox |
| **[DBOS](https://github.com/dbos-inc/dbos-transact-py)** | `stepwise` over `PostgresCheckpointer`: a library plus a database, with no server of its own | Recovery of pending workflows at startup, queues with concurrency and rate limits, workflow and step status tables, decorators that make all of it invisible, a real migration story |
| **[LangGraph](https://docs.langchain.com/oss/python/langgraph/persistence)** | `stepwise` | Per-superstep state snapshots over a statically declared graph that may be traversed cyclically, plus time travel and a platform for scheduling |
| **[Restate](https://docs.restate.dev/foundations/services)** | the API-plus-worker pair | Exclusion built into keyed virtual objects rather than leased; like this package, it needs no cluster, and runs as a single binary |

`stepwise` is the module behind `resume` and `Run`,
which make an ordinary async function durable.

## Why LangGraph is closer to `stepwise` than to the graph

"Graph plus checkpointer" sounds like `run_durably` over `without-dag`,
but the two kinds of graph differ.
Both are declared up front.
A LangGraph graph may have conditional edges and loops,
so a node can run again on the next turn of a cycle.
`without-dag` is acyclic by construction.
That is what lets it sort a plan once and run each node exactly once.

`stepwise` can express a LangGraph-shaped workflow,
because its control flow is ordinary Python and may loop.
In exchange, it gives up the check over a structure known before the run.

## What Restate gets from a log and a leader per key

Restate starts from the same position:
a durable workflow shouldn't need a cluster.
It still concludes that it needs a log, and a leader for each key.

In return, its exclusion doesn't expire.
Here, a claim has a budget, and somebody has to estimate it.
The budget says how long a step can honestly take.
Splitting off the liveness window, which the worker renews,
narrows that estimate and doesn't remove it.
Temporal makes a similar split between
[a start-to-close timeout and a heartbeat timeout](https://docs.temporal.io/encyclopedia/detecting-activity-failures).

## Credit, and how this sits next to DBOS

[DBOS Transact](https://github.com/dbos-inc/dbos-transact-py)
directly inspired the SQL stores.
Two of its ideas are the basis for them:

- A library plus a database is enough.
  The exclusion that a durable workflow needs doesn't require a server.
- A step's own business write and its checkpoint can commit together.
  That moves the step from at-least-once to exactly-once,
  which no care in user code can reproduce.
  `transact` exists for this reason.

Only the ideas are borrowed.
The tables here were designed for this package's own two protocols,
and don't resemble the DBOS schema.

The designs differ in three ways:

- **The guarantee is in the interface, not in the database.**
  DBOS supplies the semantics by requiring a SQL database:
  [SQLite by default, with Postgres recommended for production](https://docs.dbos.dev/python/reference/configuration).
  It can then assume those semantics everywhere.
  Here, `Checkpointer` states the requirements,
  and Postgres, Redis, and SQLite each meet them.
  A deployment can use whichever it already runs.
- **You name a step where you call it, not in a decorator.**
  `await run.step("charged", ..., as_text)` shows what is durable,
  under what key, and how it comes back.
  A decorator is shorter in the ordinary case and moves the key off the call.
  DBOS's version is far nicer to use.
- **This package tests an idea, and DBOS is a product.**
  DBOS is built to run production workflows.
  This package exists to find out what the rest of `without` makes cheap.
  It has no recovery of pending workflows at startup, no status tables,
  no queues with concurrency or rate limits,
  no retry policy, and no observability.

## Two choices that differ from all of them

### Steps are keyed by name, not by position

Temporal replays a workflow against an ordered history,
so changing the code while executions are in flight
needs an explicit versioning API.
Keyed by name, steps can be inserted and reordered freely,
and a nondeterministic workflow degrades rather than raising an error.

The cost is detection.
Nothing notices that a workflow's code changed,
or that the shape of a recorded value did.
`Run.claim` rejects two steps that share a name within one pass,
which is the worst version of the problem, and it checks only within a pass.

### A timer and an external signal are the same thing

`Sleeping` and `Blocked` differ only in whether anyone schedules a wakeup.
An entry in the checkpoint ends either wait.
For the same reason, the API starts a workflow
and signals one with the same call.
Temporal and DBOS have separate machinery for each.

This gives you fewer concepts to learn.
The cost is that the store can't tell an awaited value from a recorded result.
If somebody writes an approval for a workflow that never asked for one,
it stays there unread.

A _stream_ of signals needed one addition.
A key holds one value forever, so a workflow that reads a sequence
needs keys that it didn't name in advance.
Only the store can hand those out without two callers racing for one.
`Blocked.listening` reports a wait on that stream,
as `Blocked.waiting` reports a wait on a named key.
[The inbox](#the-inbox-and-why-two-engines-get-it-for-free)
is the section on it.

Temporal also offers `Workflow.await` over a condition,
and more generally a race between two waits.
Here, both branches suspend, so the pass stops on both.
`Blocked` names them all, and any one write starts another pass,
but the workflow can't proceed on whichever arrives first.
The restriction is deliberate:
with a race, a replay could take the branch that lost the first time.

## The inbox, and why two engines get it for free

A workflow sometimes has to read a sequence of messages
that it couldn't name in advance.
Temporal and DBOS both support this, in opposite ways.

[Temporal's Signals](https://docs.temporal.io/sending-messages)
are the same concept as the inbox here.
A signal is appended to the workflow's
[Event History](https://docs.temporal.io/encyclopedia/event-history),
"a complete and durable log of everything
that has happened in the lifecycle of a Workflow Execution".
Reading a signal doesn't remove it.
Signals are ordered, can be inspected, and are replayed in order.
They can also survive a
[reset](https://docs.temporal.io/workflow-execution/event):
the history up to the reset point is copied,
and later signals
[can be reapplied](https://docs.temporal.io/cli/command-reference/workflow).
The inbox's semantics follow this existing design.

[DBOS](https://docs.dbos.dev/python/tutorials/workflow-communication)
stores messages durably too, with an optional topic,
but each `recv` waits for and _consumes_ the next one.
It [takes the oldest first](https://github.com/dbos-inc/dbos-transact-py/blob/92efdb3172cfb81fc9c83e313e062642dda1b11a/dbos/_sys_db.py#L4929-L4986).
Consuming a message avoids a growing log that has to be read again.
In exchange, the queue doesn't show everything that the workflow was sent.

### The durable record explains the difference

| The record is | Engines | Input as a stream |
|---|---|---|
| An append-only **event history** | Temporal, Cadence | Free: a signal is one more event |
| A **memo table** keyed by step | DBOS (by position), `without-durability` (by name) | Absent: one key holds one value, and an input has no step to be keyed by |

This package keys its records by step name rather than keeping an event log.
That is the simpler design, and it makes a replay a dict lookup
rather than a check of a command sequence.
A missing input stream is what that choice costs.
DBOS adds a queue to its memo table, and this package adds a log.

The result differs from both, because **nothing here replays from the log**.
A pass looks steps up by key in a mapping that it loaded once.
An entry that is never read again costs a row and some load bandwidth,
and takes no part in replay, as every Temporal history event does.
You can inspect the input as in Temporal,
while a replay stays a lookup as in DBOS.

### What the inbox costs

The checkpoint grows without bound, and `load` reads all of it on every pass.
Temporal pays for signal volume too, but in replay.
A Temporal workflow used as a streaming sink is therefore advised to batch,
and to [Continue-As-New](https://docs.temporal.io/workflow-execution/continue-as-new).

Here, the bound would be a read limited to a key prefix,
so that a pass could take the end of an inbox without the rest.
No store has one.
Until one does, a long-lived workflow pays for the full read on every pass.
Weigh that [gap](index.md#gaps) before you use a workflow as a sink.
