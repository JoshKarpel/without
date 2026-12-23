# without-durability

A **durable workflow** is a function that survives the process running it.
If the process crashes halfway through charging a card, waiting three days,
and paying a supplier, another process can pick the workflow up
without charging the card again.
`without-durability` runs such workflows over a store you supply,
and includes a queue worker that turns them into a running service.

The package tests one idea.
Suppose a workflow's state is a **checkpoint**:
a mapping from step names to results that any process can read.
How much of a workflow engine is still needed?
What remains is a dict lookup, a queue, and the atomicity the store already has:
small Lua scripts on Redis, and ordinary transactions on Postgres or SQLite.

That is a claim about mechanism.
It doesn't make this package a substitute for Temporal, DBOS, or LangGraph,
and [Gaps](#gaps) lists what is missing.
[Where the guarantee lives](guarantees.md) explains
what the package requires of a store and why.

Each store is a separate package, so this one installs no database driver:

- [`without-durability-redis`](../without-durability-redis/index.md)
  implements each guarantee as a small Lua script.
- [`without-durability-postgres`](../without-durability-postgres/index.md)
  implements each as an ordinary transaction.
- [`without-durability-sqlite`](../without-durability-sqlite/index.md)
  does the same over one file, with no server and no driver to install.

What a workflow _does_ belongs to the application,
so the worked example is in the repository's `integration` package.
It has an order-fulfilment graph, a payout workflow,
and an HTTP API in front of the worker,
and its tests run the workflows against every store.

## Two mechanisms, one checkpoint

You can write a workflow as a `without-dag` graph
or as an ordinary async function.
Both keep their results in the same checkpoint,
which they reach through a `Checkpointer`.

A few terms recur on this page:

- A **pass** is one attempt at a workflow, starting from the top.
  A workflow that crashes or waits takes several passes to finish.
- A **claim** is the right to run a pass.
  A store grants at most one live claim per workflow.
- A **fencing token** is the number that comes with a claim,
  [so that the store can refuse a write](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html)
  from a pass whose claim somebody else has since taken over.
  The store raises `Fenced` when it refuses one.

A pass claims a workflow, loads its checkpoint, records each result,
and releases the claim.
Processes that aren't running a pass can also write to a checkpoint:
`supply` records a value under a key the caller names,
and `append` records one under a key the store names.
A `Scheduler` holds the other half of a workflow's state,
which is whether it may run now.
A `Durable` is the two stores together,
plus the operations that have to change both.

### Run a graph with `run_durably`

`run_durably` loads the checkpoint and streams a `CompiledGraph`.
It records each `(key, result)` before it pulls the next one,
and returns the graph's output.
Running a finished workflow again performs no effects.

The worked example is `integration.durable.core`.
It charges a card and reserves stock concurrently, ships the order,
and renders a receipt.
Every effect is injected, and every node is named in the source,
so a key still means the same thing after a crash.

### Run an ordinary function with `resume`

If a graph doesn't suit the workflow, write an async function
that takes a `Run` and names its effects:

```python
charge = await run.step("charged", lambda: gateway.charge(order), as_text)
```

To resume the workflow, `resume` calls the function again from the top.
Each step it reaches returns what the checkpoint already holds,
and the first unrecorded step runs its effect.

The code _between_ the steps runs again on every pass,
so it has to be pure, and every effect has to be in a step.
Temporal and DBOS state the same rule as workflow determinism.
Nothing here enforces it (see [Gaps](#gaps)).

An ordinary function can do two things that a fixed graph cannot.
`integration.durable.payout` uses both.

- **The fan-out can depend on data.**
  The payout captures one payment per line item, and a step returned the items.
  Each capture is keyed by its sku, so a crash resumes item by item.
- **A step that can't finish yet can stop the pass.**
  `run.sleep` records a _deadline_, so a crash on day two of a wait
  doesn't restart the clock, and the pass ends as `Sleeping`.
  `run.awaiting` waits for a value that another process writes,
  such as a human approval, and the pass ends as `Blocked`.
  The wait outlives the process that was waiting.

In exchange, the graph checks its structure before it runs anything,
because it knows every key in advance, and you can draw it as a diagram.

### Sagas are not a feature here

When a later step fails, you might need to undo the earlier ones,
such as by refunding a charge.
A workflow that compensates this way is called
a [saga](https://microservices.io/patterns/data/saga.html).

A rollback is another workflow:
a second graph, run through `run_durably` under a second id.
Its progress is checkpointed like any other workflow's,
so a crash partway through a rollback resumes it
rather than refunding twice:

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

`except Exception` catches the right failures without a list of types.
Cancellation and every `Interruption` descend from `BaseException`,
and unwinding would be wrong for each of them.
If a `Fenced` pass compensated,
it would refund a charge that the winning pass is still building on.

Deciding what to give back is a pure function of the checkpoint,
because the checkpoint _is_ a mapping of results.
`Reached.of` parses that mapping into the value the rollback takes.

The application owns two things in this pattern:

- **Which step compensates which.**
  You write this by hand, as in every engine that formalizes sagas.
- **The rollback's id.**
  The `:rollback` suffix is arbitrary,
  and the `integration` suite uses `:unwind`.
  If the library reserved a suffix,
  every place that creates a workflow id would have to know it and refuse it.
  Otherwise one workflow could address another's compensation.

Nothing in the forward checkpoint says that its steps were given back.
A retry under the same id would therefore resume it
and ship against a refunded charge.
The saga in the `integration` suite prevents that
by recording a marker under the forward id after the rollback,
and refusing to run a workflow that carries it.

### An inbox, for input the workflow cannot name in advance

`run.awaiting` waits on one key that the workflow named in advance,
which suits an approval or a webhook.
It doesn't suit a _stream_ of messages.
The workflow would need a new key per message,
and senders would have to find a free one by trying.

The inbox is a set of keys that the store assigns instead.
`deliver` appends a message and makes the workflow ready in one call.
`receive` returns the entries past a cursor.
If there are none, the pass ends as `Blocked`:

```python
async def console(run: Run) -> Never:
    cursor: StepKey | None = None
    for turn in count():
        heard = await run.receive(f"heard:{turn}", after=cursor)
        cursor = heard[-1].key
        await run.step(f"answer:{turn}", lambda: reply(heard), as_text)
```

`receive` never returns an empty tuple, so `heard[-1]` is always safe.
The caller holds the cursor, rather than the `Run`,
so two independent readers can work inside one workflow.

- **`limit`** caps how many entries a call takes.
  Use it when the first new message starts a unit of work
  and the messages behind it belong to that unit.
- **`pending`** is the same read without the wait.
  It returns whatever is there, possibly nothing, and the pass carries on.

Each read is itself a step, because two passes that read a growing log
would otherwise get different answers.
The step records the key of the last entry taken rather than a copy.
That reference stays valid because entries are immutable.

A read makes no store round trip.
An entry is an ordinary record,
so it is already in the checkpoint that the pass loaded at the top.
It follows that a pass doesn't see entries appended while it runs.
The append made the workflow ready, so the next pass sees them.

The cost is that a workflow's inbox stays in its checkpoint forever,
and every pass loads all of it.
A stepwise workflow that never completes has the same cost without an inbox.
This limits what a workflow should be used for,
and [Gaps](#gaps) says more about it.

### Deleting a workflow, and the pass that was running when you did

`durable.delete(workflow)` cancels the workflow's wakeups,
removes its records, and returns how many it removed.
`PostgresDurable` and `SqliteDurable` do that in one commit.
`SplitDurable` cancels first and then discards.
If you hold the stores separately,
the two halves are `Scheduler.cancel` and `Checkpointer.discard`.

`SplitDurable` uses that order because of what a crash between the two leaves:

- Records with no wakeup are harmless, and calling `delete` again removes them.
- A wakeup with no records would run the workflow from the top,
  and perform every effect a second time.

A pass might be running when you delete its workflow.
The stores close the two ways it could bring the workflow back:

- **The pass writes its next record.**
  `discard` raises the workflow's fencing token and keeps the claim,
  so the store refuses that write.
  If `discard` removed the claim, a store that counts its tokens
  would give the next claim token 1.
  A running pass that holds token 7 would outrank it,
  and would refill the deleted workflow one step at a time, with no error.
- **The worker schedules the workflow's next pass.**
  A worker acknowledges its delivery _after_ the pass,
  so the deadline the pass chose arrives just behind the delete.
  `Scheduler.wake_at` ignores a deadline whose delivery has been cancelled.
  Otherwise the next worker would run the workflow from nothing.

One claim, holding a number, remains for each deleted workflow.
Redis expires it after the checkpointer's `ttl`.
The SQL stores keep it until you sweep it.

Deleting doesn't compensate.
Whatever a half-run workflow already did in the outside world stays done.
If its steps need undoing, run the rollback first
(see [Sagas](#sagas-are-not-a-feature-here)), and then delete.

## The service

Something has to notice that a suspended workflow can continue.
The API in `integration.durable.api` and the worker in
`without_durability.worker` do that as two processes, deployed separately,
which share only a `Durable`.
Neither names Redis or Postgres, so the same two processes run over either.

The API never runs a workflow.
Submitting an order and confirming a payout are the same call, `arrive`,
because the workflow is waiting on both values with `Run.awaiting`.
The API therefore holds no state,
and you can restart it or scale it at any time.

The workflow id is the request's `Idempotency-Key`,
so a resubmitted order addresses the same workflow
rather than starting a second one.
`GET /orders/{id}` renders the checkpoint as a progress view.
It covers one workflow by id,
and there is no index to list or search across workflows.

The worker is a `Sink` over a `Stream` of deliveries, plus a timer:

```text
deliveries ──▶ pool of N passes ──▶ Sleeping  ──▶ wake_at (a clock)
      ▲                         │  Blocked   ──▶ nothing to do
      │                         │  Completed ──▶ nothing to do
      │                         └─▶ done (this wakeup is answered for)
reclaim one, else read one
timer ──▶ wake_due (one move, in the store)
```

`resume` returns what the pass came to, and the worker matches on it:

| Outcome | What it means | What the worker does |
|---|---|---|
| `Completed` | the workflow returned | acknowledges the delivery |
| `Sleeping` | the workflow chose a deadline | schedules a wakeup for that deadline |
| `Blocked` | the workflow waits for something outside it | acknowledges the delivery, since only a write from outside can continue it |

The union is sealed and the `match` ends in `assert_never`.
Adding an outcome is a type error in the worker
until the worker handles it.
Nothing polls a workflow to ask whether it can proceed.

If the workflow's code or the store raises, the worker logs the error
and leaves the delivery unacknowledged.
The queue hands the workflow out again once the delivery's `lease` runs out.

### What a blocked pass reports

A pass can stop on several things at once,
because a fan-out suspends in every branch that can't finish.
`Blocked` reports all of them, in two sets:

```python
Blocked(waiting=frozenset({"approved-by"}), listening=frozenset({"heard"}))
```

- **`waiting`** holds the keys from `run.awaiting`.
  Each is an address: a client responds with `arrive(workflow, key, value)`.
- **`listening`** holds the names of the read steps from `run.receive`.
  Nobody writes to those keys.
  A client responds with `deliver(workflow, value)`, addressed to the workflow.

One type with two fields fits better than two other designs.
With a type per kind, a pass blocked on both an approval and an inbox
could report only one of them.
With a single set, a key would sometimes be an address
and sometimes only a diagnostic.

The worker only needs to know whether there is a deadline.
A status view needs the full set, because it shows what would advance the workflow.
Reporting one representative key would also be unstable:
the branch that raised first would decide which key it was.

If a pass has both a deadline and other waits, `resume` returns `Sleeping`,
with the earliest deadline.
The worker has to act on a deadline,
and reporting only the other waits would leave it unscheduled.
The other waits go unreported until the wakeup's pass reaches them again.

A workflow can't wait on _either_ of two things.
Both branches suspend, so the pass stops.
If one could win a race, a replay might take the branch
that lost the first time, which is the nondeterminism the model forbids.

### A suspension may be named, but not handled

Inside a pass, a suspension is an exception
(`ScheduledWakeup`, `InputNeeded`, or `MessageNeeded`),
because only an exception can stop straight-line code in the middle.
`resume` turns it into a value.

Three ordinary situations lose that exception on the way out:

- A task group cancels its other branches as soon as one raises,
  so a `sleep` can be cancelled after it writes its deadline
  and before it raises.
- `asyncio.gather` propagates only the _first_ exception,
  so the fan-out's other suspensions never reach `resume`.
- `asyncio.wait` and `gather(return_exceptions=True)` return exceptions
  as values and propagate none.

Each wait therefore notes itself on the `Run` before it raises,
and `resume` builds the outcome from those notes.
A `gather` of two `awaiting` calls reports both keys,
exactly as a `TaskGroup` does.

In the third situation, the workflow's own code has caught a suspension,
and the function can return normally.
Reporting `Completed` would mark the workflow finished
while it still waits on something.
Nothing wakes a finished workflow,
and no record would show that a wait was never satisfied.
`resume` raises `Swallowed` instead, and names the keys.

A workflow therefore can't catch a suspension and carry on.
Descending from `BaseException` protects a suspension from `except Exception`,
but not from a combinator that captures exceptions by design.
The cost is that you can't write "carry on if it isn't there yet"
around a wait, and `awaiting` has no variant that returns a default.
For the inbox, use `run.pending`.

### How many passes run at once

A worker runs up to `limit` passes at once (`POOL`, 20, by default)
through `limit_concurrency`,
which advances its source only when a slot is free.
Each pull takes one delivery:
an abandoned one if there is one, and otherwise a new one.
A worker therefore holds only the deliveries it is working on.
At capacity it stops reading,
and the rest of the work stays in the queue for other workers.

### Deploy the API and the worker

The two processes are two entrypoints over the same stores:

```python
redis = Redis(host=..., decode_responses=True)
durable = SplitDurable(RedisCheckpointer(redis=redis), RedisStreamScheduler(redis=redis))

# the API process
async with serving(payments_app(Payments(durable=durable))):
    await asyncio.Event().wait()

# the worker process, however many of them
await work(durable, submitted)
```

To use Postgres for both stores, change only how `durable` is built:

```python
pool = AsyncConnectionPool(dsn, open=False)
await pool.open(wait=True)
await migrate(pool)  # three CREATE TABLE IF NOT EXISTS, under an advisory lock
durable = PostgresDurable(PostgresCheckpointer(pool=pool), PostgresScheduler(pool=pool))
```

### How the timings relate

A claim carries two deadlines,
because "is the holder still alive?" and "has it run for too long?"
are different questions.

**`lease`** says how long one sign of life is good for.
A pass renews its claim for as long as it runs,
so the lease sets how soon another worker takes over from a _dead_ one.
It has nothing to do with how long the work takes.
You set it on the scheduler,
as in `PostgresScheduler(pool=pool, lease=timedelta(seconds=30))`,
because the queue needs the same number for its deliveries.
`work` reads it from there and renews the claim and the delivery together.
If the two could differ, they would fail quietly:
a worker could receive a workflow that it can't write to yet.

**`budget`** says how long a pass may hold a workflow however alive it looks.
Renewal can't extend it, so it ends a pass that is stuck.
A step that never returns doesn't stop the worker from renewing,
so without a budget it would hold its workflow forever.
Once the budget is spent, the store refuses the renewal,
and the worker cancels the pass and requeues the workflow.
It is an argument to `work`, because the queue doesn't use it.

The default budget has to cover the steps that don't say how long they take.
A step that knows better can say so with `within`:

```python
await run.step("transcode", lambda: transcode(source), as_path, within=timedelta(hours=2))
```

`Run` extends the claim before the effect runs, so the budget covers the step.
If the worker dies during the step,
another worker still takes over within a `lease`.
You can annotate cheap steps too.
`Run` skips the store call when the budget already covers the step
with a `lease` to spare,
and a short window never shortens the budget that later steps rely on.

The budget covers the whole pass, not each step.
If several unannotated steps add up to more than the budget,
the worker cancels the pass during one of them.
The next pass resumes from the records and repeats whatever was in flight.

If you call `resume` yourself, there is no worker to renew the claim.
A `within` window then counts as a sign of life for the whole step.
The steps you _don't_ annotate get no renewal,
and the claim lapses one `lease` after the last write.

#### What each duration depends on

| Duration | Where you set it | What it depends on |
|---|---|---|
| `lease` | the scheduler | how fast a dead worker should be noticed; nothing about the workflow |
| `budget` | `work` | how long the steps that name no window can take in one pass |
| `within` | `Run.step` and `Run.transact` | how long _that_ step can take, which only its own code knows |
| `poll` | a scheduler that polls | nothing; above `work`'s `within` it stops having an effect |
| `within` | `work` | nothing; it caps how long one pull blocks, which bounds shutdown |
| `tick` | `work` | nothing; it is how precisely a sleeping workflow wakes |
| `contended` | `work` | nothing; it is how soon to look again at a workflow somebody else holds |
| `ttl` | `RedisCheckpointer` | the longest a workflow may _wait_, which is a property of the workflow |

`within` appears twice.
A step's `within` is how long the step may take,
and `work`'s is how long a pull may block.
They belong to different calls and never interact.

Two pairs look as if they need a rule, and don't:

- **`poll` and `work`'s `within`.**
  `next_ready` sleeps for `min(poll, remaining)`,
  so a poll interval longer than the read costs one extra attempt.
- **`ttl` and `lease`.**
  A checkpoint that expired under a live claim
  would take its fencing token with it.
  Redis stamps each token `max(now_ms, previous + 1)`,
  a [hybrid logical clock](https://cse.buffalo.edu/tech-reports/2014-04.pdf),
  so a claim created after an expiry still outranks
  a pass that stalled before it.

Two relations do matter, and no check can enforce them:

- `budget` has to exceed the longest unannotated step,
  or the worker cancels that step on every pass.
- A Redis `ttl` has to exceed the longest sleep or approval
  that any workflow waits through.

Both depend on the workflow's code, so whoever deploys it has to estimate them.
`within` moves part of the first estimate into the code that knows the answer.

Every duration in the table has to be positive.
None of them has a meaningful zero, and an unset setting can arrive as one.
The stores check theirs when you construct them,
`work` checks its own when you call it, and a step's `within` is checked per call.

## Gaps

These gaps hold for every store.
Each store's page lists its own as well:
[Redis](../without-durability-redis/index.md#gaps),
[Postgres](../without-durability-postgres/index.md#gaps), and
[SQLite](../without-durability-sqlite/index.md#gaps).
[Against the alternatives](alternatives.md) compares the package
with Temporal, DBOS, LangGraph, and Restate.

### Effects and records

- **An effect outside the store is at-least-once.**
  If a pass crashes after the gateway charges a card
  and before the store records it, the next pass charges again.
  The claim and the fencing token don't cover that window.
  `transact` closes it for effects that the store itself can perform,
  which excludes a payment gateway.
  For everything else, make the effect idempotent under the workflow id.
- **A split store's `arrive` and `deliver` have a crash window.**
  `SplitDurable` records and then queues.
  A process that dies in between leaves a workflow
  that holds its value with nothing scheduled to run it.
  No sweep looks for workflows in that state.
  For `arrive`, a client that retries under the same key
  supplies the missing wakeup.
  For `deliver`, a retry appends a _second_ entry,
  because a message has no key to repeat.
  `PostgresDurable` and `SqliteDurable` don't have this gap.
- **Deleting is not compensating.**
  `delete` removes the record of what a workflow did, and undoes none of it.
  A half-run workflow leaves its charges made and its stock reserved.
  Run a [rollback](#sagas-are-not-a-feature-here) first;
  nothing here sequences the two.
- **Determinism is documented, not enforced.**
  Nothing stops a workflow from calling the network between two steps.
  `Run` takes its clock as an argument, which covers the most common case.
  Steps are keyed by name, so a workflow that takes a different branch on replay
  runs different steps and leaves the old records unread.
  It raises no error, and nothing detects it.
- **The default codec restricts what a step can return.**
  `JsonCodec` is the stdlib's `json`, so a result has to be JSON-_native_.
  JSON-serializable is not enough: a tuple comes back as a list,
  which breaks the round trip that `CheckpointCodec` requires.
  You can pass a codec that knows your types,
  as in `RedisCheckpointer(redis=..., codec=...)`, but none ships here.
  `PostgresCheckpointer` narrows the choice,
  because its `jsonb` column takes only JSON text.
  Nothing limits a payload's size.

### Time and retries

- **The budget is an estimate, not a bound.**
  If it is too short for a step,
  the worker cancels that step after it may have performed its effect,
  and the next pass performs the effect again.
  This happens on a healthy system.
  Use `within` on any step whose worst case you know.
- **A hung step holds its workflow for its whole budget.**
  Renewal can't tell a slow step from one that will never return.
  Nothing times out an effect on its own,
  so a `within` sized for the worst case
  is also how long a stuck pass blocks its workflow.
- **There is no retry policy, backoff, or timeout.**
  A workflow that raises is retried once per `lease`
  for as long as it keeps failing.
  Nothing slows the retries, limits them,
  or moves the workflow to a dead-letter queue.

### Reading and finding workflows

- **The history holds only when each record landed.**
  `history` returns the time the store wrote each record.
  You can work out how long passed between two steps,
  and when a workflow last moved.
  It has no attempt counts and no failures,
  so a failed workflow and a suspended one look the same in the store.
- **Every pass reads the whole checkpoint, so an inbox has no bound.**
  A workflow that takes a handful of messages doesn't notice.
  One used as a streaming sink reads its whole history
  to take each new entry.
  Reading only the keys under a prefix would bound that,
  and no store offers it.
  Temporal has the same cost in replay,
  and handles it with batching and Continue-As-New.
  The equivalent here is to fork the workflow onto a new id
  with a prefix of its records, which works and is entirely manual.
  See [the inbox against Temporal and DBOS](alternatives.md#the-inbox-and-why-two-engines-get-it-for-free).
- **You can't list or search workflows.**
  No call lists them, filters them, or finds the suspended ones.
  The cost of adding one differs by store.
  Redis has no index over checkpoints, so listing means `SCAN`.
  A SQL store could use an ordinary query over a column it already has.
- **Cancelling a wakeup on `RedisStreamScheduler` costs a scan.**
  A stream is addressed by entry id,
  so `cancel` reads the stream to find a workflow's entries.
  Call `trim` to keep that short:
  it removes what every consumer group has acknowledged.
  Without it, a delete reads every entry ever appended.
  The other stores' queues hold one entry per workflow,
  so they cancel with one `ZREM` or one `DELETE`.

## Tests

Your tests can run against dicts, with no server.
`Checkpointer` and `Scheduler` are injected,
and `MemoryCheckpointer` and `MemoryScheduler` implement both.
The worker runs over them too.

The packages split their own tests the same way the code is split:

- Each store's package tests what that store _is_:
  its scripts or statements, its exclusion under real concurrency,
  and its failure modes.
  Those tests use a real Redis or Postgres server, or a real SQLite file.
- The `integration` package tests what a workflow gets.
  One fixture builds a `Durable` per store, and the same saga, suspension,
  and API-plus-worker tests run against all of them.
  That is the evidence that a workflow can't tell which store it has.

### Driving one method (`without_durability.testing`)

To test a single `Run` method, such as a store's `transact`,
use `passing` rather than writing a whole workflow.
It takes the `Pass` and the `Checkpointer` under test,
plus any records the run should start from,
and builds the `Run` the way `resume` does:

```python
from without_durability.testing import passing

first = await passing(holder, checkpointer).transact("reserved", reserve, as_count)
```

If you are testing how a pass is assembled, build your own `Run` instead.

`without-durability` includes this module
but doesn't re-export it from the top level,
so a production import doesn't load it.
