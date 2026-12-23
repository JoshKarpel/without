# without-durability-postgres

This package implements the two interfaces of
[`without-durability`](https://pypi.org/project/without-durability/)
on one Postgres database.
It uses three tables and a sequence.

```python
from psycopg_pool import AsyncConnectionPool
from without_durability_postgres import PostgresCheckpointer, PostgresDurable, PostgresScheduler, migrate

pool = AsyncConnectionPool(dsn, open=False)
await pool.open(wait=True)
await migrate(pool)
durable = PostgresDurable(PostgresCheckpointer(pool=pool), PostgresScheduler(pool=pool))
```

Every guarantee comes from one statement or one transaction.
The queue takes work with `FOR UPDATE SKIP LOCKED`,
so several workers can poll one table without waiting for each other.

If a step's effect writes to the same database, write it as a `SqlEffect`:
a callback that receives a cursor inside the open transaction.
The effect and the step's record then commit together, so the step happens once.

`PostgresDurable` also records a value and queues its workflow in one commit,
so you need no second system.
If you shard Postgres, these transactions stay local
only when the tables are co-located by workflow id.

Three concerns of the Redis store don't arise here:

- A workflow id is a query parameter, so it can contain anything.
- Nothing expires, so a workflow can stay suspended for any length of time.
- A default Postgres commits to disk before `record` returns.

In exchange, you have to schedule a job that deletes finished workflows,
and use a migration tool if the tables ever change.

See the
[`without-durability-postgres` guide](https://without.help/without-durability-postgres/)
for the schema, the statements, and the known gaps.
The [API reference](https://without.help/without-durability-postgres/reference/)
has every signature.
