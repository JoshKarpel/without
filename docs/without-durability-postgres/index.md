# without-durability-postgres

This package implements the two interfaces of
[`without-durability`](../without-durability/index.md) on one Postgres database.
It uses three tables and a sequence.

```python
from psycopg_pool import AsyncConnectionPool
from without_durability_postgres import PostgresCheckpointer, PostgresDurable, PostgresScheduler, migrate

pool = AsyncConnectionPool(dsn, open=False)
await pool.open(wait=True)
await migrate(pool)
durable = PostgresDurable(PostgresCheckpointer(pool=pool), PostgresScheduler(pool=pool))
```

`PostgresDurable` raises a `ValueError` if its two stores don't share a pool,
because `arrive`, `deliver`, and `delete` each write to both in one transaction.

## The same two interfaces over one Postgres

```text
workflow_checkpoint   one row per (workflow, step), the value as jsonb,
                      a `seq` column for the order they were recorded in,
                      a `written_at` column for when each one landed
workflow_claim        one row per workflow: whose pass it is, and until when it lapses
workflow_queue        one row per (namespace, workflow), scored by when it is visible
workflow_seq          the sequence behind `seq`, which `append` also names its keys from
```

`history` reads `written_at`, and `load` sorts by `seq`.
Both columns take a default when the row is inserted,
and no conflict update changes them.
A write that loses a race therefore leaves the value, the position,
and the time as they were.

`written_at` uses the server's clock,
so you can compare the times of two records written by different machines.
Its default is `clock_timestamp()` rather than `now()`,
because `now()` is when the transaction started.
`transact` runs its effect inside the transaction,
so with `now()` a step that waited ten seconds for a gateway
would be stamped ten seconds before it landed.

### Each guarantee is one statement, or one transaction

Redis needs a Lua script to check a value and then write another
with nothing in between.
Postgres does the same with one statement or one transaction:

| | Redis | Postgres |
|---|---|---|
| Claim the workflow | the `CLAIM` script: read the lease, compare, write, expire | one upsert whose `DO UPDATE` carries a `WHERE` |
| Record under the fence | the `RECORD` script: read the token, refuse or `HSETNX`, read back | one statement: an `UPDATE ... RETURNING` CTE on the claim row feeding an upsert |
| Supply from outside a pass | the `SUPPLY` script: `HSETNX`, read back | the same upsert without the CTE |
| Append under a key the store names | the `APPEND` script: `HLEN`, then `HSET` under it | one insert naming its key from `nextval` |
| Step and checkpoint together | the `TRANSACT` script, a wrapper the effect is spliced into | `BEGIN` ... `COMMIT`, with the effect's own SQL in the middle |
| Take the next ready workflow | the `TAKE` script, serialized against itself | `FOR UPDATE SKIP LOCKED` |

### Claiming a workflow

```sql
INSERT INTO workflow_claim AS held (workflow, token, held_until, alive_until, alive_for)
VALUES (
    %(workflow)s, 1,
    now() + %(budget)s, LEAST(now() + %(alive)s, now() + %(budget)s), %(alive)s
)
ON CONFLICT (workflow) DO UPDATE
    SET token = held.token + 1,
        held_until = now() + %(budget)s,
        alive_until = LEAST(now() + %(alive)s, now() + %(budget)s),
        alive_for = %(alive)s
    WHERE held.alive_until <= now()
RETURNING token
```

The `WHERE` on `DO UPDATE` checks whether the workflow is free.
If another pass holds a live claim, the row fails that check.
Postgres then updates nothing and returns no row,
which is how the caller learns that it lost.

If nobody has ever claimed the workflow, the insert runs instead.
Postgres serializes two such inserts on the primary key.
The second one waits, and then takes the `DO UPDATE` path.

A claim lapses at the earlier of two deadlines, so the row has three columns:

- `held_until` is the budget: the latest moment the claim can last.
- `alive_until` is when the claim lapses if the store hears nothing more.
- `alive_for` is how long one sign of life lasts.
  Recording a step is a sign of life,
  and the statement that records one is given no window of its own.
  With one setting for the whole store,
  a workflow claimed with a short window would renew on a long one.

Every statement that writes `alive_until` keeps it at or below `held_until`.
A renewal therefore can't carry a pass past its budget,
and it can't take a workflow back after a release has moved the budget to now.

The deadlines use the server's clock.
A lease compared against the claimant's own clock
is only as good as the agreement between the two,
and that agreement fails when a machine is unhealthy enough to stall mid-pass.

### Recording a step under the fence

`record` updates the claim row and inserts the step in one statement.
The update does three jobs:

- **It locks the claim row.**
  Without the lock, the statement would read the fencing token
  from its snapshot, and miss a claim that committed a moment later.
  A superseded pass's write could then land.
  With the lock, the statement waits for any claim in flight
  and reads the token again from the committed row.
- **It checks the token.**
  The token is in the update's `WHERE`, so a refused write renews nothing.
  Otherwise a superseded pass's stray writes would keep the winner's claim alive
  after the winner had died.
- **It renews the claim.**
  A workflow of ordinary short steps renews itself at no extra cost.
  The worker's timer matters only for a step
  that takes longer than a whole lease.

`SELECT ... FOR UPDATE` would read the token again in the same way,
but it wouldn't renew the claim.

### Committing an effect with its step

`transact` reads the fence twice, once on each side of the effect:

1. Before the effect, a plain read refuses a superseded pass.
   It takes no lock, so the claim row stays free while the effect runs.
2. After the effect, the statement that records the step also locks the claim row
   and checks the token again.
   If another pass took the workflow meanwhile,
   that check fails and the effect rolls back with the transaction.

Holding the lock across the effect would block the worker's own renewal,
which runs on another connection.
A long effect would then look silent,
and another worker would take the workflow as soon as the transaction committed.

This second statement renews the claim with `clock_timestamp()`.
It is the only claim statement that needs to.
For a slow effect, a deadline counted from `now()`
could already have passed when the transaction commits.

### Naming an inbox key

Redis and SQLite name an inbox key by counting what is already there.
They can do that because each runs a script or a write alone.
Postgres admits concurrent writers,
so two callers could read the same maximum and choose the same key.
The first write would win, and the other message would vanish without an error.

`append` therefore takes a number from a sequence.
`nextval` is atomic and never repeats.
Every workflow shares the sequence, and a rollback skips a number,
so one workflow's keys can have gaps.
The interface asks only that they sort in order within a workflow.

The same number becomes the row's `seq`.
If the key and the position came from two counters,
two concurrent callers could take them in opposite orders,
and `load` would return messages in a different order from their keys.
The statement takes one number and uses it for both.
This is why `seq` is a column with a `DEFAULT`.
A `GENERATED ALWAYS` identity column would refuse the supplied number.

### What the move takes away

Four questions that matter on Redis don't arise here.

- **A workflow id has no constraints.**
  `RedisCheckpointer`
  [asks for an id](../without-durability-redis/index.md#what-redis-holds-and-for-how-long)
  that is short and has no braces, because it builds key names from the id.
  Here the id is a query parameter,
  so one full of braces, quotes, and semicolons works.
- **Nothing expires.**
  A workflow can stay suspended for any length of time
  without losing its checkpoint, which on Redis depends on the TTL.
  The fencing token can also be a plain counter.
  It could only go backwards if its claim row disappeared,
  and that happens only if you delete the row.
- **Comparing two encodings ignores formatting.**
  `record` reports whether the stored value is this pass's own.
  Redis and SQLite compare strings.
  Postgres compares `jsonb` values,
  so two documents that differ only in key order or whitespace are equal.
  Nothing depends on the difference,
  because `CheckpointCodec` requires a deterministic `encode`
  and one store has one codec.
- **A recorded step is on disk.**
  A default Postgres has `synchronous_commit` on,
  so a step survives a server crash once `record` returns.
  Redis doesn't promise that by default.
  The test service in `compose.yaml` keeps `fsync` on for this reason:
  turning it off would remove the property that the suite is checking.

### One database, not two

The queue is a table in the same database as the checkpoint,
so you need no second system.
`PostgresDurable.arrive` records a value and queues the workflow
in one transaction, so a crash can't separate the two.
`deliver` does the same for a message.

It matters more for a message.
If an `arrive` wakeup is lost, the caller can send the value again
under the same key.
Sending a message again appends a second message.
Redis can't offer this commit,
because its checkpoint and its queue are in different slots.

A transaction is local only while one node holds the data.
If you shard Postgres, distribute all three tables by the workflow id
and co-locate them, or these transactions become distributed ones.
[One datastore is a question, not a product](../without-durability/guarantees.md#one-datastore-is-a-question-not-a-product)
covers what that costs.

[`FOR UPDATE SKIP LOCKED`](https://www.postgresql.org/docs/current/sql-select.html#SQL-FOR-UPDATE-SHARE)
gives each worker a different workflow.
When one worker is taking a row, the next worker skips it
and takes the row behind it, rather than waiting.
`RedisSetScheduler` reaches the same result
by running its scan in a script, which blocks every other script.

## Gaps

These are in addition to
[the gaps every store has](../without-durability/index.md#gaps).

- **You have to write the sweep.**
  Redis's TTL removes finished workflows, and nothing here does.
  Their rows stay until something deletes them,
  so a long-running deployment needs a scheduled job
  that calls `delete` for workflows past some age.
  `written_at` is the column that tells the job how old they are.
  `delete` keeps the workflow's claim row,
  because that row is what refuses a pass still in flight,
  so the job also has to remove old claim rows.
  Don't remove a claim row while its workflow's records survive.
  The token would start again at 1,
  and a stalled pass holding a higher one would outrank the live pass.
- **There is no blocking read.**
  `PostgresScheduler` polls, as `RedisSetScheduler` does,
  so a workflow can wait up to one poll interval before it starts.
  Postgres could avoid this with
  [`LISTEN` and `NOTIFY`](https://www.postgresql.org/docs/current/sql-listen.html)
  on a dedicated connection, and this package doesn't.
- **The column narrows the codec.**
  Redis and SQLite hold text, so any `CheckpointCodec[str]` works there.
  A `jsonb` column accepts only JSON, so a codec here MUST render JSON text.
  That rules out msgpack in base64, for example.
  You can still choose the JSON library
  and how Python values map to JSON.
  A `text` column would accept every encoding,
  and would give up indexing and the `jsonb` operators.
- **The column can change a value.**
  [`jsonb`](https://www.postgresql.org/docs/current/datatype-json.html)
  stores a parsed document rather than the text it was given,
  so a step's result has to survive `jsonb` as well as the codec.
  A large float such as `1e16` comes back as an integer.
  A mapping comes back with its keys in another order.
  A string containing `NUL` or a lone surrogate is refused.
- **`migrate` is not a migration tool.**
  It creates the sequence, the tables, and an index if they don't exist,
  under an advisory lock.
  The lock lets a fleet of workers start at once,
  because concurrent `CREATE TABLE IF NOT EXISTS` statements
  can fail with a duplicate-key error on the system catalog.
  It can't change the shape of the tables later.
  Use Alembic, sqitch, or numbered SQL files for that.
