# without-durability-sqlite

This package implements the two interfaces of
[`without-durability`](../without-durability/index.md) in one SQLite file.
It needs no server and no third-party driver,
because Python's standard library includes `sqlite3`.

```python
from without_durability_sqlite import SqliteCheckpointer, SqliteDurable, SqliteScheduler, connect, migrate

database = connect("workflows.db")
await migrate(database)
durable = SqliteDurable(SqliteCheckpointer(database), SqliteScheduler(database))
...
await database.aclose()
```

Use it when every process that runs your workflows is on one machine.
It meets every requirement that the interfaces state,
so a durable workflow doesn't need a cluster or a database server.

Close the database with `aclose`, and never with `connection.close()`.
If a thread is still running a statement,
`connection.close()` frees the connection under it.
That crashes the process with a segmentation fault instead of raising.
A cancelled caller leaves such a thread behind
(see [An effect is synchronous here](#an-effect-is-synchronous-here)),
and `aclose` waits for it to finish.

## What settles itself here

Two questions that the other stores have to answer don't arise.

**There is one writer at a time.**
[`BEGIN IMMEDIATE`](https://www.sqlite.org/lang_transaction.html)
takes the write lock for the whole transaction,
so no other write can come between the fence check and the write it guards.
Redis needs a Lua script for that.
Postgres needs a row lock on the claim,
because it runs readers and writers concurrently
and a statement's snapshot can be stale.
Here `transact` is a sequence of ordinary statements in one transaction.

**There is nothing to co-locate.**
The datastore is one file, so `transact`, `arrive`, and `deliver`
can commit to any table that your application keeps in it.
On Redis Cluster an effect's keys need the workflow's hash tag,
and on sharded Postgres the tables need a shared distribution column.
A step's own business write therefore commits with its checkpoint,
which is the guarantee that DBOS gets from its SQL database.

The clock matters less here too.
Redis and Postgres use the server's clock,
because the claimant is on a different machine whose clock might disagree.
SQLite runs on the caller's machine, so there is only one clock.
The statements still read the time in SQL, with `unixepoch('now', 'subsec')`,
so that the three stores read alike.

`written_at`, the column that `history` reads,
takes its default from the same expression.
The default applies when the row is inserted, and no conflict update changes it.
A write that loses a race therefore leaves the value, the position,
and the time as they were.

## The statements

The statements have the same shapes as the Postgres store's,
without the parts that a single writer makes unnecessary:

| | Postgres | SQLite |
|---|---|---|
| Claim the workflow | upsert whose `DO UPDATE` carries a `WHERE` | the same |
| Record under the fence | an `UPDATE ... RETURNING` CTE on the claim row feeding an upsert | the upsert and the sign of life as two statements under `BEGIN IMMEDIATE` |
| Take the next ready workflow | `FOR UPDATE SKIP LOCKED` | a plain `UPDATE ... RETURNING`, because there is no concurrent writer to skip |
| Step and checkpoint together | `BEGIN` ... `COMMIT` | `BEGIN IMMEDIATE` ... `COMMIT` |

The transactions use `IMMEDIATE` rather than SQLite's default, `DEFERRED`.
A deferred transaction takes the write lock at its first write.
The fence is read before that,
so another process could take the workflow between the read and the write.

## An effect is synchronous here

`SqliteEffect` is `Callable[[sqlite3.Cursor], object]`, not a coroutine.
This differs from the Postgres store's `SqlEffect`.
`transact` runs its whole transaction on one worker thread,
so an effect is ordinary blocking code and has nothing to await.

Keep effects short, because the transaction holds the write lock:

- Nothing else in the process can use the store until the effect returns.
  That includes the worker's renewal of its delivery,
  so an effect that runs for longer than a `lease` causes a second delivery.
  The worker that receives it finds the workflow still claimed.
- Another process can read but not write.
  Its write waits for `busy_timeout`, five seconds by default,
  and then raises `sqlite3.OperationalError`.

### Why there is one lock

`sqlite3` is a blocking API,
so every call runs on another thread through `asyncio.to_thread`.
Without a lock, twenty passes would be twenty threads
using one connection at the same time.
One `asyncio.Lock` makes them take turns.

The lock doesn't protect the connection from corruption,
because SQLite does that itself.
The library is normally built in
[serialized mode](https://www.sqlite.org/threadsafe.html)
(`sqlite3.threadsafety == 3`),
where the effect of concurrent calls "is the same as if the API calls had all
been made in the same order from a single thread".

That orders the calls and doesn't isolate the callers,
because a transaction belongs to the connection.
Suppose one caller is inside `BEGIN IMMEDIATE` when a second caller writes.
The second write joins the first caller's transaction.
It succeeds, and the caller can read it back,
and then it disappears if the first caller rolls back.
No threading mode prevents that, and the lock does.

The lock is held until the worker thread finishes,
rather than until the calling coroutine returns.
Cancelling a coroutine doesn't stop its thread.
If a cancelled caller released the lock at once,
the next caller would enter the connection in the middle of a statement.

## Durability is the point, so it is not tuned away

`connect` sets three pragmas:

- **`journal_mode=WAL`** lets another connection read
  while this one is writing.
- **`synchronous=FULL`** writes every commit to disk before it returns.
  The usual advice under
  [WAL](https://www.sqlite.org/wal.html) is `NORMAL`,
  which can lose a commit if the power fails or the operating system crashes.
  `run_durably` relies on every commit surviving,
  so this store pays for the `fsync`.
- **`busy_timeout`** makes a process wait when another one has the write lock,
  instead of failing.
  Two processes sharing the file will meet this in ordinary use.
  SQLite takes the timeout in whole milliseconds,
  so `connect` takes its `timeout` as a count of
  [`Milliseconds`](../without-async/index.md#durations-that-cross-an-integer-boundary-without_asyncdurations).
  A finer duration would be truncated.

## Gaps

These are in addition to
[the gaps every store has](../without-durability/index.md#gaps).

- **It runs on one machine.**
  Every process that shares this store shares a filesystem,
  so the exclusion holds between processes on one machine and not across a fleet.
  That suits a CLI that resumes, a desktop app, an agent on a laptop,
  or a single node that would rather not run Postgres.
  Use another store when you add a second machine.
- **There is no blocking read.**
  `SqliteScheduler` polls, as `RedisSetScheduler` does,
  so a workflow can wait up to one poll interval before it starts.
  SQLite has no equivalent of Postgres's `LISTEN` and `NOTIFY`.
  An `asyncio.Event` would work within one process,
  and a filesystem watch would work between processes on one machine.
  This package has neither.
- **Reads wait for writes.**
  WAL lets one writer run beside many readers, but only on separate connections.
  This store uses one connection,
  so `load` and `next_ready` wait for any commit in progress,
  including its `fsync`.
  Avoiding that would take more connections to the same file
  (a pool of readers, or one per thread) rather than a different lock.
- **You have to write the sweep.**
  Rows stay until something deletes them,
  so a long-running deployment needs a scheduled job
  that calls `delete` for finished workflows.
  `written_at` is the column that tells the job how old they are.
  `delete` keeps the workflow's claim row,
  because that row is what refuses a pass still in flight,
  so the job also has to remove old claim rows.
- **`migrate` is not a migration tool.**
  It creates each table if it doesn't exist.
  Several processes can run it at once, because SQLite admits one writer
  and the others wait or find the tables already there.
  It can't change the shape of the tables later.
  SQLite's `user_version` pragma is the place to record a schema version
  if you need one.
- **It needs SQLite 3.42 or newer, and nothing checks at startup.**
  Every statement reads the clock with `unixepoch('now', 'subsec')`,
  and [3.42 added `subsec`](https://www.sqlite.org/changes.html).
  An older SQLite returns `NULL` for that expression,
  so the first claim or recorded value raises `sqlite3.IntegrityError`
  for a failed `NOT NULL` constraint.
  `requires-python` can't express this requirement.
  Python bundles a recent SQLite on Windows and macOS,
  and on Linux it links whichever `libsqlite3` the distribution ships.
  Check `sqlite3.sqlite_version` on the machine that will run your workflows.
