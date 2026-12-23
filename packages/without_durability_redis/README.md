# without-durability-redis

This package implements the two interfaces of
[`without-durability`](https://pypi.org/project/without-durability/) on Redis.
One hash holds a workflow's completed steps, and a second hash holds its claim.
A queue holds the workflows that can run now.

```python
from redis.asyncio import Redis
from without_durability import SplitDurable
from without_durability_redis import RedisCheckpointer, RedisStreamScheduler

redis = Redis(host=..., decode_responses=True)  # this client owns both ends of every key
durable = SplitDurable(RedisCheckpointer(redis=redis), RedisStreamScheduler(redis=redis))
```

Every guarantee comes from a small Lua script,
because each one needs a check and a write with nothing in between.

If a step's effect is itself a Redis write, write it as a `LuaEffect`.
The effect and the step's record then commit in one script,
so the step happens once.
On a Redis Cluster, the effect's keys must carry the workflow's hash tag.

There are two queues:

- `RedisStreamScheduler` waits inside Redis,
  so an idle worker costs nothing and new work starts as it lands.
- `RedisSetScheduler` has fewer parts to run.
  It polls, so new work waits up to one poll interval.

Check two settings before you deploy.
Redis's default persistence can lose a write that it accepted.
The checkpoint's `ttl` must be longer than the longest time
that any workflow stays suspended.

See the
[`without-durability-redis` guide](https://without.help/without-durability-redis/)
for what each key holds and for how long, how to choose a queue,
and the known gaps.
The [API reference](https://without.help/without-durability-redis/reference/)
has every signature.
