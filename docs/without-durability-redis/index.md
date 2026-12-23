# without-durability-redis

This package implements the two interfaces of
[`without-durability`](../without-durability/index.md) on Redis.
One hash holds a workflow's completed steps, and a second hash holds its claim.
A queue holds the workflows that can run now.

```python
from redis.asyncio import Redis
from without_durability import SplitDurable
from without_durability_redis import RedisCheckpointer, RedisStreamScheduler

redis = Redis(host=..., decode_responses=True)  # this client owns both ends of every key
durable = SplitDurable(RedisCheckpointer(redis=redis), RedisStreamScheduler(redis=redis))
```

The client MUST be built with `decode_responses=True`,
because every store here reads text.

## Each guarantee is one script

Every guarantee here comes from a small
[Lua script](https://redis.io/docs/latest/develop/programmability/eval-intro/),
which Redis runs without interleaving any other command.
Each one pairs a check with an action,
and the pair is only correct as one step.
Between them, the scripts do three such things:

- They check whether a workflow is free, and take it.
- They check a
  [fencing token](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html),
  and apply the write that the token guards.
- They test whether a key is recorded, and read back the value that won.

If any of these took two round trips,
another process could act between them and break the guarantee.

## An effect is Lua, on the workflow's slot

If a step's effect is itself a Redis write, `transact` can commit that write
in the same script as the step's record, so the step happens once.
You write the effect as a `LuaEffect`.

It is often said that exactly-once needs Postgres.
What it needs is for both writes to be in one datastore,
and a Lua script makes both with no other command in between.

On a Redis Cluster, "one datastore" means one slot.
A workflow's two keys carry the same
[hash tag](https://redis.io/docs/latest/operate/oss_and_stack/reference/cluster-spec/#hash-tags)
(`workflow:{id}`), so a script may touch both.
An effect's keys must carry that tag too, and the cluster enforces it:

- If the declared keys span slots, Redis refuses the script before running it.
- If the script reaches an undeclared key that another node owns,
  Redis stops the script at that command.

Redis doesn't undo what a script wrote before it failed.
An effect that writes one key and then fails leaves that write in place
with no record of the step, so a later pass runs the effect again.
Do everything in an effect that can fail before its first write.

## What Redis holds, and for how long

With `RedisStreamScheduler`, a deployment has four kinds of key,
and each one ends in a different way:

| Key | Type | Written by | Grows | Ends |
|---|---|---|---|---|
| `workflow:{id}` | HASH | `supply` and `append` from outside a pass, `record` and `transact` from a pass | one field per completed step or message | TTL, re-armed on every write |
| `workflow:{id}:pass` | HASH, 4 fields | every claim, extension, renewal, recorded step, release, and discard | never (fixed shape) | the same TTL, re-armed on every write except a release |
| `{ns}:ready` | STREAM + group | `make_ready`, and the timer | one entry per wakeup | `trimming`, behind what every group acknowledged |
| `{ns}:sleeping` | ZSET | `wake_at`, drained by `wake_due` | one member per sleeping workflow | removed when it comes due |

The braces are part of each key's name: they are the cluster's hash tag.
They put a workflow's two keys on one slot.
They also put the queue's two keys on one slot,
because `wake_due` is a script that moves a workflow from one to the other.
Every workflow shares the queue's keys,
so those are tagged with the queue's namespace rather than a workflow's id.

### What a workflow id may contain

`RedisCheckpointer` builds key names by interpolating the workflow id,
so an id has two constraints:

- It MUST NOT contain braces, which would change what the hash tag covers.
- It SHOULD be short, because Redis holds every key name in memory.

`RedisCheckpointer` documents these constraints and doesn't check them.
A UUID already satisfies both,
and validating every call would cost every caller to catch a rare one.
Neither constraint applies to the queue,
which holds an id as a stream field or a sorted-set member.

### One order, end to end

This diagram follows a payout that captures two items,
sleeps through a settlement window, and then waits for a person to approve it.
Each column is one key, and `▪` is a value arriving.
`T₁`, `T₂`, and `T₃` are fencing tokens, each higher than the one before.

```text
                       workflow:{id}      workflow:{id}:pass   {ns}:ready      {ns}:sleeping
                       HASH: checkpoint   HASH: claim + fence  STREAM: wakeups   ZSET: deadlines
POST /orders
  supply("order")   ─▶ ▪ order
  make_ready        ─────────────────────────────────────────▶ ▪ 1-0
worker pulls
  XREADGROUP        ───────────────────────────────────────── ▫ 1-0 pending
  claim             ────────────────────▶ ▪ token=T₁ until=B₁ alive=A₁
  step "items"      ─▶ ▪ items              (a write is itself a sign of life)
  step "captured:*" ─▶ ▪ captured:piano
                    ─▶ ▪ captured:stool
  renew, on a tick  ────────────────────▶ ▪ alive=A₁′  (never past until)
  sleep "settling"  ─▶ ▪ settling=D            (the deadline, not the duration)
  release           ────────────────────▶ ▪ token=T₁ until=0 alive=0
  wake_at(D) (Lua)  ─────────────────────────────────────────────────────────▶ ▪ score=D
                    ───────────────────────────────────────── ▫ 1-0 acked, still in the stream
timer, once D passes
  wake_due (Lua)    ─────────────────────────────────────────▶ ▪ 2-0        ◀── ▪ removed
worker pulls again
  claim             ────────────────────▶ ▪ token=T₂ until=B₂ alive=A₂  (the fence advances)
  step "held-for-approval" ▪ held-for-approval
  awaiting          ─  suspends: "approved-by" is not there
  Blocked           ── nothing scheduled: only the world can answer this
  release, XACK     ────────────────────▶ until=0 alive=0     ▫ 2-0 acked
POST /confirmation
  supply("approved-by") ▪ approved-by
  make_ready        ─────────────────────────────────────────▶ ▪ 3-0
worker pulls again
  claim             ────────────────────▶ ▪ token=T₃ until=B₃ alive=A₃
  step "paid"       ─▶ ▪ paid
  release, XACK     ────────────────────▶ until=0 alive=0     ▫ 3-0 acked
                       ▲                  ▲                    ▲               ▲
                    8 fields, TTL       4 fields; token      3 entries,      empty
                    re-armed each write   forgotten only      acked and       again
                                          when it expires     trimmable
```

Two of the structures grow, for different reasons.

The checkpoint grows because no write replaces a field that is already there.
If you read it with `redis-cli`, you see everything the workflow completed,
although it isn't an event log.

The stream grows because `XACK` removes an entry from the group's pending list
and leaves it in the stream.
All three entries are still there when the workflow is done,
and they stay until `trimming` removes them.

### Each structure's life

#### The checkpoint

The first write creates the checkpoint.
That write is usually the API's `supply("order")` rather than a step.
The checkpoint gains one field per completed step and loses none.
Every write to it re-arms its TTL,
so a workflow that keeps recording steps stays alive
and one that stops recording expires.
Renewing the claim doesn't re-arm it.

You choose the field names, apart from the `inbox:` keys that `append` assigns.
Nothing else in the hash belongs to the store,
so `GET /orders/{id}` can return all of it without filtering.

Each field's value starts with two numbers from the store:
`<position>:<written at>:<encoding>`.
`load` sorts by the position, and `history` returns the time.
A hash can't supply either one.
Redis keeps fields in order only while the hash is small enough
to be listpack-encoded, and a field has no timestamp.
Keeping both numbers in the field avoids a second key
that would have to expire at the same moment.

Both numbers come from the server,
because the clocks of two writers might disagree.
The scripts add the prefix on the way in and strip it on the way out.
`load` returns bare values, and a `LuaEffect` never sees the prefix,
but you will see it if you read the fields with `redis-cli`.

`append` builds an inbox key from the same position.
One script reads `HLEN` once and uses it for both the key and the prefix,
so the two can't disagree, and the store needs no second counter.

`discard` is the only operation that removes fields.
It deletes the whole key, because `HLEN` is the position counter:
deleting fields from a hash that survived would make later writes
reuse positions that are already taken.
`discard` keeps the claim's hash and raises its token,
so a pass that still holds the old token is refused at its next write.
The four fields left behind expire on the same TTL
that collects a finished workflow.

#### The claim

The first `claim` creates this hash, and it always has four fields:

- `token` is the fencing token, and it only rises.
- `until` is the budget: the latest moment the claim can last.
  A claim or an `extend` moves it forward, and a release sets it to zero.
- `alive` is when the claim lapses if the store hears nothing more.
  This is the field that `claim` tests to see whether a workflow is free.
- `for` is how long one sign of life lasts.
  It lives in the hash because recording a step is a sign of life,
  and the script that records one is given no window of its own.

Every script that renews `alive` caps it at `until`.
A sign of life therefore can't carry a pass past its budget,
and it can't take a workflow back after a release has set `until` to zero.

The claim has the same `ttl` as the checkpoint.
A workflow that is quiet for longer than that is forgotten, token included.
That would be a hazard if the token were a plain counter.
A reused id would start again at 1,
while a pass that stalled before the expiry might still hold token 3
and outrank the live one.

So the token is `max(now_ms, previous + 1)`, using the server's clock,
in the manner of a
[hybrid logical clock](https://cse.buffalo.edu/tech-reports/2014-04.pdf).
A claim made after an expiry gets a later millisecond than any claim before it.
`previous + 1` keeps the token rising
if the clock steps backwards while the key still exists.

#### The queue

Every `make_ready` and every `wake_due` appends to the stream,
and only `trimming` removes entries that have been worked.
Run `trimming` beside the worker.
It removes what every consumer group has acknowledged (`XTRIM ... ACKED`).
A cap on the stream's length would be wrong here,
because it would drop the oldest entries,
which are the ones no worker has run yet.

#### The sleepers

The sorted set is an index.
The deadline itself is in the checkpoint, where `run.sleep` recorded it.
If you lose this set, its workflows stay asleep until something wakes them,
and you can rebuild it by scanning the checkpoints.

It has no TTL, so a deadline can outlive the checkpoint it was recorded in.
[Gaps](#gaps) describes what happens then.

### The same thing as one sorted set

`RedisSetScheduler` replaces both the stream and the sleeping set
with one sorted set, scored by when each workflow becomes visible.
A queued workflow has a score in the past.
A sleeping workflow has a score in the future.
A workflow that a worker is running has a score one lease ahead.

You can swap it in without other changes:
the integration suite runs the same API and worker over both.

```text
                       ns:schedule (ZSET, score = visible at)
  make_ready        ─▶ ▪ score = now
  next_ready        ─▶ ▪ score = now + lease      ◀── the score is also the receipt
  wake_at(D)        ─▶ ▪ score = D, but only if the score is still the receipt
  done(receipt)     ─▶ remove, but only if the score is still the receipt
```

This removes the timer, the consumer group, the pending list,
`XAUTOCLAIM`, and the trimmer.
A due workflow is already a ready one, so nothing has to move it.
The set holds each workflow once however many wakeups arrive,
so nothing has to be trimmed.
`wake_due`, `reclaim`, and `prepare` do nothing here.

Holding each workflow once creates one problem.
A wakeup that arrives while a pass is running overwrites that pass's entry.
If the pass then removed the entry, the wakeup would be lost.
The score that a pass took is therefore its receipt,
and `done` and `wake_at` act only if the score hasn't changed.
Anything that asks for another pass writes a different score,
so its wakeup survives.

The cost is latency.
A sorted set has no blocking read, so `RedisSetScheduler` polls,
and a workflow can wait up to one poll interval before it starts.

### Choosing between them

| | `RedisStreamScheduler` | `RedisSetScheduler` |
|---|---|---|
| Waiting for work | `XREADGROUP BLOCK` waits inside Redis, so an idle worker costs nothing and a submission is picked up as it lands | polls, so a submission waits up to one interval (50ms by default) |
| Growth | one entry per wakeup, bounded by running `trimming` beside the worker | one entry per workflow however many wakeups arrive |
| Redis version | `trim` needs 8.2, for `XTRIM ... ACKED` | nothing to trim, so 8.2 isn't needed |
| Moving parts | a consumer group, a pending list, `XAUTOCLAIM`, a sorted set of deadlines, a timer, a script to move between them, and a trimmer | one sorted set and its scripts |
| A wakeup during a pass | kept, because every `make_ready` appends a new entry | kept, because it changes the score that `done` compares |
| Taking over from a dead worker | `reclaim`, from the pending list | nothing to do: the lease elapses and the workflow becomes visible |
| Cancelling a workflow's wakeups | reads the whole stream to find its entries | one `ZREM` |

Choose by whether the poll interval matters to you.
If a workflow's steps are network calls, you won't notice one interval.
If a user is watching for the first pass to start,
the interval might be most of what they wait for, and the stream avoids it.
In exchange, the stream has more parts to run.

Cancelling costs more on the stream because Redis addresses an entry by its id,
and the id says when the entry was appended rather than which workflow it names.
`RedisStreamScheduler.cancel` therefore reads the stream in batches of `scan`.
It does this from the client,
because a script would block the server for the whole read.
If you run `trimming`, `cancel` reads the current backlog.
If you don't, it reads every entry ever appended.

The `Scheduler` protocol has `wake_due` and `reclaim`
only because a queue with acknowledgements needs them.
The sorted set and both SQL queues implement them as no-ops.
The protocol keeps the methods so that a queue like the stream can exist.

## Gaps

These are in addition to
[the gaps every store has](../without-durability/index.md#gaps).
The first two can make a deployment wrong, not only limited.

- **Redis might lose a write that it accepted.**
  `run_durably` relies on a recorded step surviving once `record` returns.
  Redis with default persistence and asynchronous replication
  doesn't promise that: a failover can roll back acknowledged writes,
  and nothing here uses
  [`WAIT`](https://redis.io/docs/latest/commands/wait/).
  The test suite doesn't exercise this,
  because `compose.yaml` turns persistence off.
  Both SQL stores here commit to disk before `record` returns,
  as do Temporal on Cassandra or Postgres, and DBOS on Postgres.
- **The checkpoint's TTL can lose a healthy workflow.**
  `RedisCheckpointer.ttl` defaults to one day,
  and only a write to the checkpoint re-arms it.
  A workflow that is suspended for longer writes nothing while it waits,
  so its checkpoint expires.
  Its entry in the sleeping set has no TTL, so the wakeup still fires.
  The worker then loads an empty checkpoint and runs the workflow from the top.
  It repeats any effect it reaches,
  and it blocks forever at the first `awaiting` whose value has expired.
  Set `ttl` longer than the longest sleep or approval any workflow can wait for.
  The SQL stores don't expire rows, and need a sweep instead.
- **`trim` needs Redis 8.2.**
  That version added `ACKED`, which lets the server decide
  which entries every group has finished with.
  On an older server `RedisStreamScheduler` works, but its stream keeps growing.
  `RedisSetScheduler` has nothing to trim on any version.
