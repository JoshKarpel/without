# Where the guarantee lives

Suppose a store can only load a workflow's results and record new ones.
Two workers pick up the same workflow, both see that the card
hasn't been charged, and both charge it.
No amount of care in the worker prevents that,
because the interface can't express "only if nobody else is running this"
or "only if I am still the one who may write".

This page covers what `Checkpointer` requires of a store to close that gap,
what `Durable` requires of a pair of stores, and what both cost.
The [guide](index.md) covers how to write and run a workflow.

## Temporal, DBOS, and a third position

Something has to enforce that only one writer touches a workflow at a time.
Temporal, DBOS, and this package each give that job to a different component:

- **Temporal gives it to a server.**
  A workflow execution belongs to a shard, one host owns the shard,
  and that ownership orders the writes to the execution's history.
  Because the server supplies the ordering,
  the database only has to do conditional single-partition updates,
  so Cassandra qualifies.
  Portable persistence is a _consequence_ of having the server.
- **DBOS gives it to the database.**
  It has no server, so the database has to supply the semantics.
  DBOS recommends Postgres for production,
  and its Python library
  [also accepts SQLite](https://docs.dbos.dev/python/reference/configuration).
  In return, a step's business write and its checkpoint
  can commit in one transaction.
  That makes the step exactly-once rather than at-least-once,
  which no care in user code can reproduce.
- **This package gives it to an interface.**
  `Checkpointer` states the guarantees as requirements,
  and each store implements them with what its database offers.

The Redis, Postgres, and SQLite stores meet every requirement:

| Capability | Redis | SQL (Postgres, SQLite) | What it buys |
|---|---|---|---|
| `record` a value durably | yes | yes | resuming at all |
| Record only if absent, and return the winner and which pass it was | `HSETNX` and an encoding comparison, in a script | an upsert whose `DO UPDATE` returns the row already there | two passes that both ran an effect agree on its result, and a graph run knows to stop |
| Exclusive pass with a fencing token | a token and its deadlines in one hash, set by a script | an upsert whose `DO UPDATE` carries a `WHERE` | one pass at a time, even when a process stalls past its lease |
| Step and checkpoint in one commit | a Lua script, for effects in _this_ Redis | a transaction, for effects in _this_ database | exactly-once for that step |

The cost is that the stores are still not _interchangeable_,
because of the last row.
Redis doesn't lack what Postgres has there.
Redis runs no other command while a Lua script runs,
so a step whose effect is a Redis write can record itself in the same script,
as DBOS records a step in the same transaction.
The constraint is that you can transact only within a single datastore.
Postgres wins the row only for effects that live in that Postgres.
If your application's data is there, that is a real advantage,
and it comes from where the data is rather than from the database.

## `transact`, and what an effect has to be

`Run.step` performs an effect and then writes the record.
If the process crashes in between, the next pass repeats the effect.
`Run.transact` closes that window.
You give the store an effect that it can perform itself,
and it does the work and writes the record in one commit:

```python
await run.transact(
    "reserved",
    LuaEffect(
        source="return cjson.encode(redis.call('HINCRBY', KEYS[1], ARGV[1], tonumber(ARGV[2])))",
        keys=(f"{checkpointer.hash_key(workflow)}:ledger",),
        args=("piano", 1),
    ),
    as_count,
)
```

That step is exactly-once on Redis.
If you run the workflow ten times, the ledger moves once,
with no idempotency key and no code to tolerate repetition.
With `PostgresCheckpointer`, the effect is an ordinary application write:

```python
async def reserve(cursor: AsyncCursor[TupleRow]) -> object:
    await cursor.execute(
        "UPDATE stock SET reserved = reserved + 1 WHERE sku = %s RETURNING reserved",
        ("piano",),
    )
    return (await cursor.fetchone())[0]


await run.transact("reserved", reserve, as_count)
```

The cost is that the effect has to live in the store.
Nobody can put a call to a payment gateway or a carrier
in that commit, so it belongs in `step`, behind an idempotency key.
An effect on Redis also has to do anything that can fail
before its first write.
A script runs with nothing interleaved, but Redis doesn't roll it back.
If the script raises after a write, the write stays and no record is made.
The SQL stores roll the transaction back.

On a Redis Cluster, "in the store" means "in the same slot":
the effect's keys have to carry the workflow's own `{id}` tag.
Sharded Postgres has the same constraint
(see [One datastore is a question](#one-datastore-is-a-question-not-a-product)).

Each store commits a different kind of effect,
so `Checkpointer[Effect]` is generic over it:

| Store | Effect |
|---|---|
| Redis | a Lua script |
| Postgres | an async callback that takes a cursor in the open transaction |
| SQLite | the same callback without the `async` |
| `MemoryCheckpointer` | a function over the store's own dict |

`Effect` defaults to `Never`.
A store that can't commit an effect says so in its type,
and `transact` on it is uncallable rather than missing.
Code that never transacts can use the bare `Checkpointer`,
which accepts every store.

## What only the store can decide

A signature can't show why `Checkpointer` requires what it does.
In each case below, the store is the only component that sees every write,
so a runner or a caller would have to guess.

### Which pass may still write

A lease alone doesn't exclude a second writer.
A process that stalls past its lease still believes it holds the workflow.
The store therefore issues a rising token with each claim,
and every write carries the token it was claimed with.
The store refuses any write whose token is below the highest it has issued,
and raises `Fenced`.
A `Pass` carries a number rather than a name for this reason,
and the store issues that number rather than the claimant.

A write from outside a pass doesn't need the claim.
If `supply` needed it, an approval would fail
whenever a worker happened to be mid-pass,
for a value that nothing is racing to write.
`supply` still keeps the first value written,
so a resubmitted order is harmless.

### How long a claim lasts

One deadline would have to satisfy two opposite needs.
It has to exceed the longest a pass can honestly take,
or a slow but healthy pass is fenced
and repeats the step it was in the middle of.
It also has to be short,
or a dead worker's workflow waits that long before anyone may take it.

A claim therefore carries two deadlines:

- A liveness window, which the holder renews for as long as it runs.
  It sets how fast a death is noticed.
- A budget, which renewal can't extend.
  It sets how long the work may take.

Temporal pairs
[a start-to-close timeout with a heartbeat timeout](https://docs.temporal.io/encyclopedia/detecting-activity-failures)
for the same reason.
DBOS ties ownership to an executor's identity instead,
and leaves liveness to a separate control plane.
[How the timings relate](index.md#how-the-timings-relate)
covers how to choose the values.

### What has to happen in one step

Three operations are correct only if nothing can happen partway through:

- check whether a workflow is free, and take it
- check a token, and apply the write it guards
- check whether a key is recorded, and read back the winner

If a store split any of them into two round trips,
another process could act in between.
On Redis each one is a script.
On the SQL stores each one is a statement or a transaction.

### Which value won

`record` returns a `Recorded`, which holds the stored value
_and_ whether this pass put it there.

A caller can't infer the second from the first.
A result crosses the codec both ways,
so a pass that won can get back something unequal to what it sent.
Under `JsonCodec`, for example, a tuple comes back as a list.
If `run_durably` treated that as a lost race,
it would fail a run in which nothing raced.
The store holds both encodings, so it can compare them.

### What order the records came in

`load` MUST return records in the order they were first recorded.
A workflow's records have two independent writers,
a pass and anything that calls `supply`, and neither can order itself
against the other.
If each kept a counter, the pass could write response N
while a request handler loads the checkpoint and takes N+1.
The pass's next write would then be N+1 too.

The first writer of a key already decides its value.
It also decides its position, so a losing write changes neither.

The order is the guarantee, and the number behind it is _not_.
`load` returns a `dict`, which preserves insertion order,
so you read the order by iterating.
The cost is that the signature doesn't show the requirement.
Only the conformance tests in `integration` hold a store to it,
and a third-party store could satisfy the type and break the contract.

Each store keeps the order in a different way:

- **SQLite** uses the `rowid` it already assigns,
  declared as `seq INTEGER PRIMARY KEY`.
  The declaration matters, because `VACUUM`
  [may renumber the rowids](https://www.sqlite.org/lang_vacuum.html)
  of a table without an explicit `INTEGER PRIMARY KEY`.
  It is also why the checkpoint table, unlike the other two,
  isn't `WITHOUT ROWID`.
- **Postgres** adds a `seq` column drawn from a sequence.
  A heap scan looks like insertion order
  until a conflicting `record` rewrites a row and moves it.
- **Redis** writes the position into the hash field,
  in front of the encoded value.
  A hash keeps insertion order only while it is listpack-encoded,
  and loses it when it converts to a hashtable.
  Keeping the position in the field also avoids a second key
  that would have to expire in step with the first.

### What an inbox message is called

`append` is `supply` under a key that the store picks.
A caller can't meet the three requirements on it:

- Two concurrent appends to one workflow MUST get distinct keys,
  and neither value may be lost.
- The keys MUST sort into append order _within_ that workflow.
- The entry MUST be an ordinary record, which `load` returns in place.

The keys may have gaps, and they needn't order across workflows.
A shared counter therefore satisfies the contract,
and is easier to make atomic than numbering per workflow:

| Store | Where the number comes from | Why that is safe |
|---|---|---|
| Postgres | `nextval` on a sequence | reading a maximum inside the insert is a race that two callers can both win, and the loser's message would vanish with no error |
| SQLite | the highest `seq`, plus one, in one statement | SQLite admits one writer at a time |
| Redis, `MemoryCheckpointer` | the count of the workflow's records | a script, or code with no `await`, runs as one step |

In every store, the number in the key is also the record's position.
With two counters, concurrent appends could sort one way by key
and the other way in `load`.
Postgres has to arrange this:
one `nextval` in a CTE supplies both the key and the row's `seq`.
That column therefore has a `DEFAULT` rather than being an identity,
because a statement can't supply an identity's value.

Reading an entry doesn't consume it.
A destructive read would move the value into the workflow's own records,
and leave two copies to keep in step.
Here the entry _is_ the record, and a pass records a reference to it.
The reference replays correctly because an entry never changes.
Forking a workflow needs no special rule either,
since copying a prefix of `load` copies the entries like anything else.

A destructive queue would allow competing consumers.
A workflow has no use for them, because `claim` allows one pass at a time.

### When each record landed

`history` returns what `load` returns, in the same order,
with the time each record was written.
The time is the _store's_ clock, read at the winning write,
which is the clock that measures every lease.
A time from whichever process recorded the value
would be only as good as the agreement between the two machines.

A losing write doesn't change the time either.
Otherwise, a replayed step would appear to have run when it was replayed.

`history` is separate from `load` because it has different readers.
A pass calls `load` at its top and doesn't need the times.
A status view or an operator does, for one workflow at a time.

### What a deleted workflow leaves behind

`discard` removes every record,
and _raises_ the fencing token rather than removing it.
A running pass still holds a `Pass` and is about to write.
If `discard` deleted the claim, a store that counts its tokens
would give the next claim token 1.
A pass that holds token 7 would outrank it, and would refill
the deleted workflow one step at a time.
Raising the token refuses that pass at its next write.
The id is claimable again at once,
because the store keeps the ordering and not the claim.

The queue has the same race.
A worker acknowledges its delivery _after_ the pass,
so the deadline that the pass chose could undo a `Scheduler.cancel`.
`wake_at` therefore MUST NOT reinstate a workflow
whose delivery was cancelled after the worker took it.
On a queue that scores each workflow by when it becomes visible,
the receipt is that score, and a removed entry has none.
The Redis stream checks whether its entry still exists.

## Every step names its parser, and the graph names none

A step returns what the _store_ holds,
which might not be what its effect returned.
A step whose effect returns a tuple gets a list back under `JsonCodec`,
even on the pass that ran it.
If `run.step("charged", charge)` claimed to return the effect's own type,
the type checker would accept something false.

`step`, `transact`, and `awaiting` therefore take
a `parse: Callable[[object], T]`.
A function that ran has established the return type,
where a `cast` would only assert it.
The effect's own type isn't tied to the parser's.
`Run.sleep` shows why: it records an ISO string and reads back a `datetime`.

`run_durably` needs no parser, because it holds both values when it records:
what the node returned, and what the store now has.
It compares them, and fails the run if they differ, naming the node.
A graph needs that check because it passes a node's result
straight to the node's dependents.
Without it, they would see a `tuple` on the pass that computed the result
and a `list` on the pass that restored it.

Verifying works when you still hold what you sent.
`Run.awaiting` reads a value that another process wrote,
so it has nothing to compare against, and only a parser can check it.

## The codec is an interface too

What a result looks like in the store is the application's decision.
It depends on what your steps return, what an operator needs to read,
and what a service in another language has to parse.
Every store therefore takes a `CheckpointCodec`,
which defaults to `JsonCodec` over the stdlib.

A codec is one object rather than two functions,
because both requirements are about the pair:

- `decode(encode(x))` MUST equal `x`.
  Otherwise, a resumed pass silently sees something
  that the first pass didn't.
- `encode` MUST be deterministic,
  because `record` decides who won a race by comparing encodings.

Only the encoded type is a parameter.
It varies by store: every store here holds text, and another might hold bytes.
The decoded type can't vary, because one codec carries
a workflow's strings, mappings, and deadlines alike.
A codec can still be precise internally.
A pydantic `TypeAdapter`, for example, can check exact types
while the codec presents `object`, as `without_dag.Node` does.

`MemoryCheckpointer` applies the codec too, although a dict could hold
the values directly.
Without the codec, a result would come back unchanged in tests
and through a round trip in production.
A workflow that depends on the difference would pass its tests
and fail when deployed.
To read one of its checkpoints, call `load` rather than reading its dict.

## Losing the workflow is not the workflow failing

`Fenced`, `Contended`, and `Suspended` descend from `BaseException`,
for the same reason that `asyncio.CancelledError` does.
Each says whether _this pass_ may continue, and nothing about the work.
An `except Exception` that handles a declined gateway must not absorb one.

The case that needs this is a saga: an `except Exception`
around a forward run, which starts a rollback.
A `Fenced` forward run hasn't failed.
Another pass holds the workflow and is advancing it,
so compensating would refund a charge that the winner is building on.
The `except` is in application code, so the exception's own type
is a better safeguard than a list of types
that every `except` has to keep correct
(see [Sagas are not a feature here](index.md#sagas-are-not-a-feature-here)).

A driver never sees `Suspended`,
because `resume` catches it and returns a `Sleeping` or a `Blocked`.
It descends from `BaseException` to get through the workflow's own code,
past whatever the author wrapped the steps in.

`BaseException` isn't enough on its own.
`asyncio.wait` and `gather(return_exceptions=True)`
return exceptions as values,
so they can capture a suspension with no `except` in sight.
`asyncio.gather` propagates only the first exception,
so it would report one key of several.
Each wait therefore notes itself on the `Run` before it raises.
If a workflow returns after it reached a wait,
`resume` raises `Swallowed` rather than reporting it finished
(see [A suspension may be named, but not handled](index.md#a-suspension-may-be-named-but-not-handled)).

## One interface or two

A workflow's durable state is two things:
what it has done, and whether it may run now.
They are two protocols, `Checkpointer` and `Scheduler`,
because they can be two stores.
A Postgres checkpoint beside an SQS queue is an ordinary architecture.

A caller shouldn't have to combine them, though.
Recording a value that a workflow waits on and making the workflow ready
are durable only together.
A caller that does the first and then crashes strands the workflow.

`Durable` therefore owns both stores
and names each operation that changes the two:

```python
await payments.durable.arrive(workflow, "order", order.items)  # one call, no order to get right
```

`Checkpointer` and `Scheduler` stay separate underneath,
and are what a store implements.
One combined implementation would rule out the split deployment
in order to fix an interface.

### What each `Durable` guarantees

Every implementation has `arrive`.
What it guarantees depends on the stores:

- **`PostgresDurable` and `SqliteDurable`** make one commit.
  They require their two stores to share a pool or a connection,
  and check that at construction.
- **`SplitDurable`** composes any two stores and makes two writes.
  It records first and then queues.

The order in `SplitDurable` matters.
If it crashes after recording, the workflow holds its value
and waits for a wakeup, which a retry supplies.
In the reverse order, a pass could wake, find nothing recorded,
and acknowledge the delivery, which loses the value for good.

This design costs a third concept.
It also puts a weaker guarantee behind an identical signature,
so a reader of `arrive` can assume the stronger one.
Check which `Durable` you have before you rely on the single commit.

### Why `wake_at` takes a `Delivery`

`Scheduler` avoids the same trap inside its own interface.
Suppose scheduling a deadline and acknowledging a delivery were two calls.
On a store with one entry per workflow,
an approval could arrive while the pass was ending.
The deadline the pass chose would then overwrite it,
and a workflow that should run at once would wait out its settlement window.

`wake_at` does both in one call.
It takes the `Delivery`, and the receipt inside lets the store
tell that delivery from a wakeup that arrived since.
`wake_due` is one operation for a similar reason:
it moves a workflow from sleeping to ready in the store,
so no caller can hold one that is neither.

The `Scheduler` interface still shows the influence of one implementation.
`wake_due` and `reclaim` do nothing on the sorted-set and SQL queues,
where a sleeping or abandoned workflow becomes visible on its own.
They exist because the Redis stream needs them.

## One datastore is a question, not a product

It is easy to read "both things live in one datastore"
as "both things are in Postgres".
The real question is whether the two writes land in one _local_ commit.
Every store has that constraint,
and each responds differently when you break it.

**Redis Cluster refuses.**
The keys a script declares have to hash to one slot.
Otherwise the server rejects the call before it runs anything:
`CROSSSLOT Keys in request don't hash to the same slot`.
A script that reaches an undeclared key on another node stops partway:
`ERR Script attempted to access a non local key in a cluster node script`.
Redis keeps whatever the script wrote before that point.
The same script succeeds on a single node, which owns every slot,
so a single-node test can't find the problem.
Redis Cluster has no atomic write across nodes at any price.

**Sharded Postgres escalates.**
On one unsharded node, a transaction is always one local commit.
[Citus](https://www.citusdata.com/blog/2017/11/22/how-citus-executes-distributed-transactions/)
turns a transaction that touches shards on several nodes
into a distributed one.
The coordinator runs `PREPARE TRANSACTION` and then `COMMIT PREPARED`,
a distributed deadlock detector runs alongside,
and you have to size `max_prepared_transactions` on every worker.
The transaction still commits atomically, which Redis doesn't offer.
It has different failure modes and an operational cost,
and nothing announces the change.

**SQLite has nothing to co-locate.**
The datastore is one file and doesn't shard,
so the smallest store always gives the strongest form of the guarantee.

On Redis Cluster and sharded Postgres, the solution is the same:
put everything for one workflow on one node.

- On Redis, give the effect's keys the workflow's hash tag.
  `LuaEffect.keys` makes you declare them,
  and a cluster refuses the call if they are wrong.
- On Postgres, distribute `workflow_checkpoint`, `workflow_claim`,
  and `workflow_queue` by the workflow id, and co-locate them.
  `PostgresDurable` checks that its two stores share a pool,
  which is necessary but not sufficient.
  On a sharded deployment, you have to arrange the co-location yourself.

Redis therefore makes you settle this during development,
if you develop against a cluster.
Postgres lets you leave it until you shard,
which is convenient and easy to forget.
