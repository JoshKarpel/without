# without-durability

Durable workflows built on `without-dag` and `without`,
with a queue worker that makes them a running service.

It exists to answer one question about the substrate:
once workflow state is a checkpoint any process can read,
how much of a workflow engine is left?
The answer this arrives at is a dict lookup, a queue,
and whatever atomicity the store already has - a handful of small Lua scripts
on Redis, ordinary transactions on Postgres or SQLite.
That is a claim about *mechanism*, and it holds.
It is not a claim that this is a substitute for Temporal, DBOS, or LangGraph,
and [Gaps](#gaps) is the specific list of why not.

Where that atomicity comes from is the interesting part,
and it has its own page: [Where the guarantee lives](guarantees.md).

```text
interfaces.py  the three interfaces: Checkpointer, Scheduler, Durable
graph.py     run_durably over a without-dag CompiledGraph
stepwise.py  the same durability for an ordinary async function
codec.py     what a step's result becomes in a store, and how it comes back
worker.py    the queue worker and its timer
memory.py      both interfaces over dicts, so a test injects a store rather than a container
```

Stores live in their own packages,
so this one depends on nothing but `without` and `without-dag`:

- [`without-durability-redis`](../without-durability-redis/index.md),
  where each guarantee is a small Lua script
- [`without-durability-postgres`](../without-durability-postgres/index.md),
  where each is an ordinary transaction
- [`without-durability-sqlite`](../without-durability-sqlite/index.md),
  the same over one file, with no server and no driver

The worked example that drives all of them (an order-fulfilment graph,
a payout workflow, and an HTTP API in front of the worker)
lives in the repository's `integration` package rather than shipping here,
because what a pass actually *does* is the application's.

## Two mechanisms, one checkpoint

`Checkpointer` (in `interfaces.py`)
is the only interface either mechanism talks through:
`claim` takes the right to run a pass,
`load` returns what a workflow has recorded in the order it was first recorded,
`history` returns the same records with the moment the store wrote each one,
`record` adds to it under that claim,
`supply` adds to it from outside one under a key the caller names,
`append` does the same under a key the store names, `discard` forgets the lot,
and `release` hands it back.
A Redis hash or a Postgres table in production, a plain dict in a test.
`Scheduler` beside it holds the other half of a workflow's state,
its right to run,
and `Durable` is the pair plus the moves that have to cross both at once.

`run_durably` is the graph mechanism, and the whole of it.
It loads the checkpoint, streams a `CompiledGraph`,
records each `(key, result)` before pulling the next, and returns the output,
so re-running a finished workflow performs no effects.
`integration.durable.core` is the worked example:
fulfilling an order charges the card and reserves the stock concurrently,
ships, and renders a receipt,
with every effect injected and every node named in the source,
so a result is stored under a key that means the same thing after a crash.

### Sagas are not a feature here

A compensating transaction needs no mechanism,
because a rollback is another workflow:
a second graph, run through `run_durably` under a second id.
That makes it checkpointed on exactly the same terms as the forward run,
so a crash partway through a rollback resumes it rather than refunding twice.
Written out, it is this:

```python
try:
    return await run_durably(forward, checkpointer, holder, order)
except Exception:
    undoing = await claimed(checkpointer, f"{holder.workflow}:rollback")
    try:
        reached = Reached.of(await checkpointer.load(holder.workflow))
        await run_durably(unwind, checkpointer, undoing, reached)
    finally:
        await checkpointer.release(undoing)
    raise
```

Two of its properties fall out of shapes that are already there
rather than being arranged.
`except Exception` is the right net without a list of types to keep correct,
because cancellation and every `Interruption` descend from `BaseException`,
and each of those stops for a reason that makes unwinding actively wrong:
a `Fenced` loser
that compensated would refund a charge the winner is still building on.
And deciding what to give back is a pure function of a value,
since the checkpoint _is_ a mapping of results,
so `Reached.of` parses it into the question the rollback asks rather
than interrogating a replay log or a running engine.

What is left is which step compensates which,
which is domain knowledge written by hand,
as it is in every engine that formalizes sagas.
So there is nothing for a library function to hold except the rollback's id,
and that is a name in the _application's_ namespace:
reserving a suffix for it would oblige every place
that mints an id to know the reservation and refuse it,
on pain of one workflow addressing another's compensation.

So the suffix above is `:rollback` for no reason at all,
and `integration`'s suite (which runs this same shape against every store)
uses `:unwind` for no reason either.
Neither is a convention, and nothing below this line knows which one you picked.

`stepwise` is the same durability without the graph,
and the two sit together deliberately: one checkpoint, two ways to spend it.
A workflow is an ordinary async function whose effects are named
(`await run.step("charged", charge, as_text)`), resuming means calling it again,
and each step it reaches hands back what is already recorded instead of running.
What it asks in return is the rule the rest of this repo already keeps,
since the code *between* the steps re-runs:
effects live in steps, the code around them is pure.
Temporal and DBOS state that same rule as workflow determinism.
Nothing here enforces it (see [Gaps](#gaps)).

Two things fall out that a fixed graph cannot express,
both in `integration.durable.payout`.
The fan-out is data-dependent at run time
(one capture step per line item a *step* returned, keyed by sku,
so a crash resumes item by item),
and a step that cannot finish now stops the pass instead of blocking.
That last one is what buys a settlement window waited out across crashes
(`run.sleep` comes back as a `Sleeping` carrying the *deadline* it recorded,
so a crash on day two does not restart the clock) and a human approval
(`run.awaiting` comes back as a `Blocked`
until another process writes one field into the workflow's checkpoint,
which is a signal without a mailbox:
the wait outlives the process that was waiting).
What the graph keeps in exchange is the eager check, since it knows every key
before it runs anything, and a structure you can diagram.

### An inbox, for input the workflow cannot name in advance

`run.awaiting` waits on one key, written once,
that the workflow named before anyone supplied it.
That is the shape of an approval or a webhook
and the wrong shape for a _stream_:
a workflow reading a sequence of messages would have to invent a key per message
and allocate out of that space by trying,
which is a queue hand-rolled over a key-value store.

The inbox is that key space, owned by the store instead.
`deliver` appends a message and makes the workflow ready in one call,
`receive` reads past a cursor and suspends when there is nothing new,
and a workflow that waits on one comes back `Blocked` on it:

```python
async def console(run: Run) -> Never:
    cursor: StepKey | None = None
    for turn in count():
        heard = await run.receive(f"heard:{turn}", after=cursor)
        cursor = heard[-1].key
        await run.step(f"answer:{turn}", lambda: reply(heard), as_text)
```

`receive` never returns empty, since with nothing new it suspends instead,
so `heard[-1]` is total and threading the cursor needs no branch.
The cursor is the caller's to carry rather than hidden state on the `Run`,
which is what lets two independent readers work inside one workflow
without a rule about it.
`limit` bounds the take, for a consumer that treats the first new message
as opening a unit of work and everything behind it as belonging to that unit.
`pending` is the same read for a caller that would
rather fold in whatever is there and carry on.

Reading is a **step**, for the reason everything else here is one: a live read
of a log somebody is still writing to gives two passes different answers.
What is recorded is the key of the last entry taken, which is a _reference_
rather than a copy, and that is sound because entries are immutable.
It costs no store round trip either, since an entry is an ordinary record and
so is already in the checkpoint the pass loaded at the top.
An entry appended mid-pass is therefore invisible to that pass,
which is right rather than a limitation:
the append made the workflow ready, so the next pass sees it.

What this costs is that a workflow's inbox is part of its checkpoint forever,
so a long-lived one loads its whole history on every pass.
That is the same bill a never-completing stepwise workflow already runs up,
and it is the price of this execution model rather
than something the inbox introduces.
It is a real bound on what a workflow should be used for,
and it has its own [gap](#gaps).

### Deleting a workflow, and the pass that was running when you did

`durable.delete(workflow)` cancels the workflow's wakeups
and forgets its records, returning how many went.
`Checkpointer.discard` and `Scheduler.cancel` are the two halves,
for a deployment holding the stores separately;
`PostgresDurable` and `SqliteDurable` do the whole thing in one commit,
and `SplitDurable` cancels before it discards.

The order is the reverse of `arrive`'s, for `arrive`'s reason:
the survivable failure goes in the crash window.
Records left with nothing to wake them are finished by asking again,
where a wakeup left for a workflow with nothing recorded runs it from the top
and performs every effect a second time.

The hard part is not removing the records.
It is that a pass may be running, holding a `Pass` and about to write,
and there are two doors it comes back through:

- `discard` takes the fencing token _up_ and keeps the claim row rather
  than deleting it, so that pass is refused at its next write.
  Deleting the row hands the next claim token 1 on the stores
  whose tokens are a counter, and a pass holding 7 outranks it:
  the deleted workflow fills back up one step at a time,
  with nothing to show that it happened.
- `Scheduler.wake_at` declines to reschedule a workflow
  whose delivery has been cancelled underneath it.
  A worker answers for its delivery _after_ the pass,
  so the deadline that pass chose arrives a moment behind the delete;
  written unconditionally it queues the workflow whose records have just gone,
  and the next worker runs it from nothing.

What that leaves behind is one claim row per deleted workflow,
carrying a number.
Redis expires it on the checkpoint's own `ttl`; the SQL stores keep it
until something sweeps them, which is the homework they already have.

There is no compensation in any of this.
Deleting a half-run workflow abandons whatever it had already done
in the outside world,
so a workflow whose steps need undoing wants the rollback run first
(see [Sagas](#sagas-are-not-a-feature-here)) and the delete afterwards.

## The service

`integration.durable.api` and `without_durability.worker` are the piece
that notices a suspension and comes back.
They are an API server and a queue worker, deployed separately,
sharing only one `Durable`.
Neither mentions Redis or Postgres,
which is what lets the same two processes run over either.

The API never runs a workflow.
Submitting an order and confirming a payout are the same one-line move,
`arrive`, because both are values the workflow is waiting on
and `Run.awaiting` cannot tell which is which.
That is what stands in for a client library talking to a workflow server,
and it is why the API holds nothing and can be restarted or scaled at will.
The workflow id is the request's `Idempotency-Key`,
so a resubmitted order addresses the same workflow rather
than starting a second one, and `GET /orders/{id}` renders the checkpoint
as the progress view, since the durable state *is* the state.
That view answers questions about one workflow by id and nothing else;
there is no index to list or search across them.

The worker is a `Sink` over a `Stream` plus a timer,
which is `without`'s own vocabulary doing the work:

```text
deliveries ──▶ pool of N passes ──▶ Sleeping  ──▶ wake_at (a clock)
      ▲                         │  Blocked   ──▶ nothing to do
      │                         │  Completed ──▶ nothing to do
      │                         └─▶ done (this wakeup is answered for)
reclaim one, else read one
timer ──▶ wake_due (one move, in the store)
```

`resume` returns what the pass came to rather than raising the suspensions,
so the worker is a `match` over a sealed union closed with `assert_never`:
a further outcome would be a type error there rather than a workflow
that quietly stops being woken.
A `Sleeping` carries the deadline the workflow chose,
so the worker schedules it; a `Blocked` carries nothing to schedule,
because only a write from outside can queue it.
Nothing polls a workflow to ask whether it can proceed.

### What a blocked pass reports

A pass can stop on several things at once,
since a fan-out suspends in every branch that cannot finish.
`Blocked` reports all of them, in two sets:

```python
Blocked(waiting=frozenset({"approved-by"}), listening=frozenset({"heard"}))
```

`waiting` holds _addresses_, from `run.awaiting`,
which a client answers with `arrive(workflow, key, value)`.
`listening` names the read steps that stopped, from `run.receive`,
which nobody writes to and which are answered by `deliver(workflow,
value)` addressed to the workflow.
Two fields rather than two types,
because a driver's response to both is identical
and a pass can be stopped on both at once:
a type per kind forced a pass blocked on an approval _and_ an inbox
to report one and discard the other, and a single set would have left a key
that is sometimes somewhere to write and sometimes a diagnostic.

Reporting all of them is what makes the outcome usable by the second consumer.
The driver only ever asks "is there a deadline";
a status view asks "what would advance this workflow",
and a representative answered that both incompletely and _unstably_,
since the branch that reached its raise first decided which key was named.

`Sleeping` is still separate, and still wins when a pass has both,
because it alone carries something this driver must act on: reporting the writes
instead would leave a branch that asked for a clock with nothing scheduled.
That is the one place the outcome still drops information.
It is bounded, since the pass the wakeup produces reaches those branches again
and reports them then.

Waiting on _either_ of two things is deliberately not expressible.
Both branches suspend, so the pass stops;
and a race would let a replay take the branch that lost the first time,
which is exactly the nondeterminism the model forbids.

### A suspension may be named, but not handled

What a pass reports is what it _reached_, not what propagated out of it,
and the difference is not academic.
Three ordinary things lose a suspension on the way out:

- a task group cancels its other branches the instant one raises,
  so a `sleep` can be cancelled between writing its deadline and raising it;
- `asyncio.gather` propagates only the _first_ exception,
  so a fan-out's other suspensions never reach `resume`;
- `asyncio.wait` and `gather(return_exceptions=True)` capture exceptions
  as values and propagate none at all.

So each wait writes itself onto the `Run` before raising,
and the outcome is built from that.
A `gather` of two `awaiting` calls reports both keys,
exactly as a `TaskGroup` does: which combinator the workflow used is
not something a client should be able to detect.

The third case gets a check rather than a repair,
because there is nothing to repair.
A body that returns normally having reached a suspension has had one caught
by the workflow's own code,
and reporting `Completed` would mark a workflow finished
while it is still waiting on the world,
which is unrecoverable in the quietest possible way:
nothing wakes a finished workflow, and no record says a wait went unanswered.
`resume` raises `Swallowed` instead, naming the keys.

That makes `Suspended` un-catchable,
which is narrower than "don't catch it by accident".
`BaseException` already stopped an `except Exception` from absorbing one;
it cannot stop a combinator that captures exceptions by design.
The cost is that there is no way to write "carry on if it is
not there yet" around a wait, and no `awaiting` that returns a default.
For the inbox that shape is `run.pending`.
Inside a pass a suspension is still an exception (`ScheduledWakeup`,
`InputNeeded`), because unwinding straight-line code needs one;
`resume` is the boundary where it becomes a value.

Concurrency falls out of the same pull-driven shape.
A worker runs up to `POOL` passes at once
through `without`'s `limit_concurrency`, which advances a lazy source only
when a slot frees, and every pull takes exactly one delivery:
a reclaimed one if some workflow was abandoned, otherwise a fresh read.
So "pull one at a time" and "run twenty at a time" are the same sentence,
and a worker holds precisely as many deliveries as it is working on.
At capacity it simply stops reading,
and the work stays in the queue where another worker can take it,
which is backpressure without a mechanism for it.

Deploying the pair is two entrypoints over the same two stores:

```python
redis = Redis(host=..., decode_responses=True)
durable = SplitDurable(RedisCheckpointer(redis=redis), RedisStreamScheduler(redis=redis))

# the API process
async with serving(payments_app(Payments(durable=durable))):
    await asyncio.Event().wait()

# the worker process, however many of them
await work(durable, submitted)
```

Or over one Postgres, where both stores are tables in the same database
and the first three lines are the only difference:

```python
pool = AsyncConnectionPool(dsn, open=False)
await pool.open(wait=True)
await migrate(pool)  # three CREATE TABLE IF NOT EXISTS, under an advisory lock
durable = PostgresDurable(PostgresCheckpointer(pool=pool), PostgresScheduler(pool=pool))
```

### How the timings relate

A claim carries two deadlines,
and separating them is what makes either one answerable.

`lease` is how long one sign of life is good for.
A pass renews inside it for as long as it runs, so what it measures
is how quickly a *dead* worker's workflow is picked up by somebody else,
and it has nothing to do with how long the work takes.
It lives on the scheduler
(`PostgresScheduler(pool=pool, lease=timedelta(seconds=30))`)
because the queue is where half of it is already written:
a visibility-scored store puts it in the row it takes, `work` reads it back,
and the worker renews claim and delivery together on one tick.
The two halves disagreeing is a quiet failure rather than a loud one,
which is why they come from one place.

`budget` is how long a single pass may hold a workflow however alive it looks,
and it is a `work` argument rather than the scheduler's
because the queue has no opinion about it.
It is the deadline renewal cannot lift,
which is what stops a pass wedged on a step
that will never return from holding its workflow for ever:
a hung pass goes on asking for the renewal perfectly well,
since its loop is free and it is simply not going to finish,
and once the budget is spent the store refuses it,
which is what ends the pass and hands its workflow back to the queue.
The default has to cover the steps nobody annotated,
and a step that knows better says so:

```python
await run.step("transcode", lambda: transcode(source), as_path, within=timedelta(hours=2))
```

That claim is stretched before the effect runs,
so a two-hour step is never fenced,
and a worker that dies inside one still loses the workflow within a `lease`.
Annotating cheap steps costs nothing:
the extension is skipped whenever the outstanding budget already covers what the
step asked for, so the store is only asked when the answer changes,
and a window shorter than what is left never shortens the budget,
so the steps behind it keep what the pass was claimed for.

A caller driving `resume` itself, with no worker and so no tick,
is covered the same way by a different route:
the window it buys counts as its sign of life for the whole of the step,
since nothing will speak for that pass again before the write that ends it.
What that caller does not get is a renewal for the steps it did *not* annotate,
which lapse one `lease` after the last write as they would under a dead worker.

There are eight durations across the stores, the worker, and a step,
and the natural worry is that they form a hierarchy nobody has written down.
They mostly do not,
and where one relation would have had teeth it was designed out
rather than documented:

| Duration | Where it is set | What it depends on |
|---|---|---|
| `lease` | the scheduler | how fast a dead worker should be noticed; nothing about the workflow |
| `budget` | `work` | how long a step can honestly take, for the steps that name no window of their own |
| `within` | `Run.step` and `Run.transact` | how long *that* step can honestly take, which only its own code knows |
| `poll` | the scheduler | nothing; above `work`'s `within` it merely stops having an effect |
| `within` | `work` | nothing; it is a shutdown bound, not a rate |
| `tick` | `work` | nothing; it is the granularity a slept-out workflow wakes at |
| `contended` | `work` | nothing; a preference about how eagerly to re-look |
| `ttl` | `RedisCheckpointer` | the longest a workflow may *wait*, which is again the workflow's property |

One word does duty for two of those: a step's `within` is how long
that step may take, and `work`'s is how long a pull may block.
They sit on different calls and never meet, but the table lists both,
so what follows says which it means.

Two pairs are worth spelling out.
`poll` and `work`'s `within` interact but cannot conflict,
because `next_ready` sleeps for `min(poll, remaining)`:
a poll interval longer than the read budget costs one extra attempt
and nothing else, so the pair needs no rule.
And `ttl` looks like it must exceed `lease`, since a checkpoint
that expires under a live claim would take the fencing token with it,
but it does not:
the Redis `CLAIM` script stamps each token `max(now_ms, previous + 1)`,
a hybrid logical clock, precisely so that a claim key recreated
after an expiry still outranks a pass stalled since before it.
The dependency was removed rather than left for an operator to respect,
which is the shape to prefer whenever it is available.

What that leaves is one relation with real teeth,
and it is the one no check can reach:
a `budget` has to exceed the longest a step takes,
and a Redis `ttl` has to exceed the longest sleep
or approval a workflow can sit in.
Both right-hand sides are facts about the workflow body rather
than about any configured value,
so they are stated as requirements and guessed at by whoever deploys.
What shrank it is `within`, which moves the guess
from one number covering every workflow a worker runs to a statement by the code
that knows; what is left is a default for the steps nobody annotated.
What *is* enforced is the floor: every one of these is refused
unless it is a positive duration, since none of them has a meaningful zero
and a duration read from an unset setting is how one arrives.
For the seven that are configured that check happens at construction;
a step's `within` arrives per call, so it is checked there,
which is also the only place it could be.

## Gaps

These hold whatever store is underneath.
Each store carries its own on top, and those are on its page:
[Redis](../without-durability-redis/index.md#gaps),
[Postgres](../without-durability-postgres/index.md#gaps),
[SQLite](../without-durability-sqlite/index.md#gaps).
They are ordinary missing features, expected in something this size:

- **An effect outside the store is still at-least-once.**
  The claim stops a second pass from starting,
  and the fence stops a superseded one from writing,
  but neither reaches the gap between an effect happening
  and its record landing.
  A pass that crashes in that window leaves the gateway charged
  and the checkpoint silent, and the next pass charges again.
  `transact` closes that, but only for effects the store can perform itself,
  which a payment gateway is not.
  For everything that crosses a boundary the answer is the ordinary one:
  make the effect idempotent, which is what the workflow id is for.
- **A split store's `arrive` and `deliver` still have a window.**
  `SplitDurable` records and then queues,
  so a process that dies between them leaves a workflow holding its value
  with nothing scheduled to run it.
  It is the recoverable half by design, and for the API an ordinary client retry
  under the same idempotency key supplies the missing wakeup,
  but nothing here retries on the caller's behalf
  and no sweep looks for workflows in that state.
  A lost `deliver` wakeup is the worse of the two,
  since an appended message has no key a retry can address:
  sending it again appends a *second* entry rather than landing on the first.
  `PostgresDurable` and `SqliteDurable` do not have this gap.
- **The budget is a guess, not a bound.**
  It has to exceed the longest a step can honestly take,
  and nothing can work that out for you.
  Set it too short and a slow pass is fenced mid-flight,
  which is not merely a re-run:
  the step it was in the middle of has already performed its effect,
  so the pass that takes over performs it again, on a perfectly healthy system.
  A step that knows its own worst case says so with `within`,
  which leaves the default covering only the steps nobody annotated,
  and the renewal means an undersized guess is the only way to reach
  that failure.
  What is *not* left to a guess is the two windows agreeing,
  since the worker takes both from the scheduler's `lease`.
- **A hung step holds its workflow for its whole budget.**
  Renewal cannot tell a step that is slow from one that will never return,
  so the budget is the only thing that ends it:
  the tick after it is spent is refused, the worker cancels the pass,
  and the workflow is handed back to be looked at again.
  Nothing here times an effect out on its own,
  so a `within` sized for the worst case is also how long a wedged pass sits
  on a workflow before anything else may touch it.
- **No retries, backoff, or timeouts.**
  A step that raises is logged and acknowledged,
  and the workflow stops until something else wakes it.
  There is no dead-letter, and nothing bounds how long an effect may run:
  the worker's heartbeat says a pass is still *there*,
  which is not the same as saying it is getting anywhere,
  and the budget is a deadline on the claim rather than on the work.
- **No history beyond when each record landed.**
  `history` carries the moment the store wrote each record,
  which is enough to say how long a workflow spent between two steps
  and when it last moved.
  What it is not is a log: the checkpoint is still latest-state only,
  with no attempt counts and no record of a failure,
  so from the store a failed workflow
  and a suspended one remain indistinguishable.
- **A checkpoint is read whole, so an inbox has no bound.**
  `load` returns everything a workflow has recorded, on every pass,
  and entries are never consumed.
  A workflow taking a handful of messages does not notice;
  one used as a streaming sink pays a read proportional to its whole history
  to take the next entry, forever.
  The bound would be a read scoped to a key prefix,
  so a pass could take the tail of an inbox without the rest of the checkpoint,
  and nothing here has one.
  Temporal pays the same cost by a different route,
  since there signal volume is replay cost rather than read cost,
  and answers it with batching and Continue-As-New;
  the equivalent here is to fork a workflow onto a new id with a prefix
  of its records, which works and is entirely manual.
  See
  [the inbox against Temporal and DBOS](alternatives.md#the-inbox-and-why-two-engines-get-it-for-free).
- **No enumeration or search.**
  `delete` terminates a workflow and forgets it,
  and nothing else asks a question *across* workflows:
  there is no list, no filter, and no "which of these are suspended".
  How hard that would be to add differs in kind between the stores,
  which is why it is not here yet:
  Redis checkpoints are keyed with no index over them, so listing means `SCAN`,
  where a table answers with an ordinary query over a column it already has.
  That is the clearest thing a SQL store offers that this does not yet spend.
- **Deleting is not compensating.**
  `delete` removes a workflow's record of what it did;
  it does not undo any of it.
  A half-run workflow abandoned this way leaves its charges made
  and its stock reserved, so a rollback
  (which is [another workflow](#sagas-are-not-a-feature-here)) has to run first,
  and nothing here sequences the two.
- **Cancelling a queued wakeup costs a scan on `RedisStreamScheduler`.**
  A stream is addressed by entry id,
  and an id says when an entry was appended rather than what is in it,
  so `cancel` reads the stream to find a workflow's entries.
  What bounds that is the trimmer rather than the design,
  since `trim` removes everything every group has acknowledged;
  on a deployment that never trims, a delete reads every entry ever appended.
  Every other queue here answers the same call with one `ZREM` or one `DELETE`,
  because it holds one entry per workflow.
- **Determinism is documented, not enforced.**
  Nothing stops a workflow calling out to the network between two steps.
  `Run` does take its clock as an argument, which covers the most common case.
  The failure mode is milder than Temporal's,
  since keying by name means a workflow
  that takes a different branch on replay runs different steps
  and leaves the old records unread rather than erroring,
  but that also means it goes undetected.
- **The default codec restricts what a step can return,**
  and nothing bounds a payload's size.
  `JsonCodec` is the stdlib's `json`, so a step result must be JSON-*native*
  rather than merely JSON-serializable: a tuple encodes and comes back a list,
  which breaks the round trip `CheckpointCodec` requires.
  Swapping in a codec
  that knows the application's types is a constructor argument
  (`RedisCheckpointer(redis=..., codec=...)`) rather than a change to any store,
  which is what the interface buys;
  what it does not buy is a shipped alternative, and there is none here.
  `PostgresCheckpointer` also narrows the choice,
  since a `jsonb` column will only take JSON text.

Where this sits next to Temporal, DBOS, LangGraph,
and Restate is [its own page](alternatives.md).

## Tests

Two layers, split along the line the packages are split along.

Each store's own package tests what that store *is*: its scripts
or its statements, its exclusion under real concurrency, its failure modes.
Those drive a real server (Redis, Postgres) or a real file
(SQLite) rather than a fake.

The repository's `integration` package tests what a workflow gets, once,
against *every* store at the same time.
One fixture builds a `Durable` per backend and one suite runs the same saga,
the same suspension, and the same API-plus-worker flow across all of them,
so "a workflow cannot tell which store it got" is a claim the suite makes rather
than one this page asserts.

Everything here runs against dicts by default, because `Checkpointer`
and `Scheduler` are injected and `memory.py` ships an implementation of both.
That is also why the worker can be driven without a server at all.

### Driving one method (`without_durability.testing`)

`passing` builds a `Run` wired as `resume` wires one, for a test
that drives a single method (a `transact`, a `record`) rather than a whole body.
It takes the `Pass` and the `Checkpointer` under test,
plus the records the run should start from, and fills in the rest of the wiring:

```python
from without_durability.testing import passing

first = await passing(holder, checkpointer).transact("reserved", reserve, as_count)
```

The wiring lives here rather than in each store's suite so
that a test says what it is about (this holder, this checkpointer,
these records) instead of restating how a pass is assembled,
and so that a store's own suite and this package's say it the same way.
Anything testing the assembly itself builds its own `Run`.

The module ships inside `without-durability` but is
not re-exported from its top level, so it is imported explicitly
and adds nothing to what a production import pulls in.
