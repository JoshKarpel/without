# without-durability

This package makes an async workflow durable:
if the process running it dies,
another process can continue from where it stopped.
Each step's result is saved in a **checkpoint**, a record that any process can read.
To resume a workflow, you call the function again.
A step that is already recorded returns its saved result instead of running.

```python
from without_durability import Blocked, Completed, MemoryCheckpointer, Run, Sleeping, claimed, resume


def as_text(recorded: object) -> str:
    if not isinstance(recorded, str):
        raise TypeError(f"{recorded!r} is not the reference this step recorded")
    return recorded


async def fulfil(run: Run) -> str:
    charge = await run.step("charged", lambda: gateway.charge(order), as_text)
    await run.sleep("settling", timedelta(days=3))  # survives a crash on day two
    approver = await run.awaiting("approved-by", as_text)  # another process writes this
    return await run.step("paid", lambda: gateway.pay(charge, approver), as_text)


checkpointer = MemoryCheckpointer()
match await resume(await claimed(checkpointer, "order-42"), checkpointer, fulfil):
    case Completed(value=reference):
        ...  # the workflow finished
    case Sleeping(due=due):
        ...  # schedule a wakeup for `due`
    case Blocked(waiting=keys, listening=inboxes):
        ...  # nothing to schedule; `arrive` at any of `keys`, or `deliver` a message
```

Each call to `resume` is one pass over the workflow,
and returns one of those three values.
A type checker can then tell you when your `match` misses a case.
`Blocked` lists every branch that is waiting,
because a write to any one of them lets the workflow advance.

`run.awaiting` waits for one named value, which is written once.
For a sequence of messages that the workflow can't name in advance, use its inbox:
`deliver` appends a message,
and `run.receive` reads the messages that arrived after the last one it took.
The workflow holds that position, and passes it to each call.

Each read takes a parser, such as `as_text`,
because a step returns what the store holds and not what its effect returned.
With the default codec, for example, a tuple comes back as a list.

## Choose a store

Two processes must not run the same workflow at once,
and a process that has been replaced must not write.
Temporal enforces that with a server, and DBOS with a SQL database.
Here, the `Checkpointer` interface states the requirements,
and you pick a store that meets them:

- [`without-durability-redis`](https://pypi.org/project/without-durability-redis/)
  uses Lua scripts.
- [`without-durability-postgres`](https://pypi.org/project/without-durability-postgres/)
  uses transactions.
- [`without-durability-sqlite`](https://pypi.org/project/without-durability-sqlite/)
  uses transactions on one file, with no server and no third-party driver.

This package installs no database driver.
It includes `MemoryCheckpointer` and `MemoryScheduler`,
so a test needs no container.

## Run a graph, or a service

`run_durably` runs a [`without-dag`](https://pypi.org/project/without-dag/) graph
against the same interface, and records each node's result as it finishes.
A saga's rollback is another graph, run with the same call.

`work(durable, body)` runs either kind of workflow as a service.
It claims workflows as they become ready, wakes sleeping ones when they are due,
and takes on new work only when it has a free slot.

See the [`without-durability` guide](https://without.help/without-durability/)
for both kinds of workflow, the worker,
steps that run exactly once with `Run.transact`,
and the gaps that keep this package from replacing Temporal or DBOS.
The [API reference](https://without.help/without-durability/reference/)
has every signature.
