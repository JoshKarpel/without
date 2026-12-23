# without-durability-sqlite

This package implements the two interfaces of
[`without-durability`](https://pypi.org/project/without-durability/)
in one SQLite file.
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

Use it when every process that runs your workflows is on one machine:
a CLI that resumes, a desktop app, an agent on a laptop,
or a single node that would rather not run Postgres.
Every process that shares this store shares a filesystem,
so use another store when you add a second machine.

SQLite admits one writer at a time,
so a transaction is all the exclusion that a guarantee needs.
The datastore is one file,
so a step can commit its record together with a write to any table in that file.
DBOS gets the same guarantee from its SQL database.

It needs SQLite 3.42 or newer.
Close the database with `aclose`, never with `connection.close()`,
which can crash the process while a statement is still running.

See the
[`without-durability-sqlite` guide](https://without.help/without-durability-sqlite/)
for the statements, why an effect is a synchronous callback,
what `connect` configures, and the known gaps.
The [API reference](https://without.help/without-durability-sqlite/reference/)
has every signature.
