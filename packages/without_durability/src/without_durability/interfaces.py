# The interfaces, and nothing else. Every runner here talks through them and every store
# implements them, and all three live in one file because the third exists to say how
# the first two compose: a reader deciding what a store owes should not have to visit
# three files to find out.
#
# What they own is the guarantee, which is the one thing a caller cannot supply for
# itself. A protocol of `load` and `record` alone has no way to say "only if nobody else
# is running this" or "only if I am still the one who may write", so two passes at one
# workflow both see a step unrecorded and both perform its effect. `Pass` and the
# requirements on `Checkpointer` are where that is repaired; why it is repaired *here*
# rather than in a server or a required database is
# docs/without-durability/guarantees.md.

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from typing import Never
from typing import Protocol

# How long one sign of life is good for: how long a delivery stays its taker's, and how far
# past a pass's last word the store goes on honouring its claim. A pass renews inside this
# window for as long as it runs, so what it bounds is how long a *dead* worker's workflow
# waits before somebody else may take it, rather than how long a live pass may take. That
# is the number a deployment can actually answer, which is the whole point of splitting it
# from `BUDGET`.
#
# One number for both, defined once here and read by every store and the worker, because
# the two are not independent: a delivery that becomes reclaimable before its holder's
# claim does is handed to a worker that cannot yet write, which spends a pass to discover
# it. A store that wants a different window sets `Scheduler.lease`, and `work` follows it.
LEASE = timedelta(minutes=1)

# How long a pass may hold a workflow however alive it looks, and what a step spends when
# it names no `within` of its own.
#
# The cap renewal cannot lift, and the reason it has to exist: a pass wedged on a step that
# will never return goes on answering the renewal perfectly well, since its loop is free
# and it is simply never going to finish. Without a second deadline that renewal cannot
# touch, the claim it holds would never lapse and nothing would ever take the workflow
# over. Temporal's pairing of a start-to-close timeout with a heartbeat timeout is the same
# two numbers for the same reason.
#
# It is the one number here that is a guess: it has to exceed the longest a step can
# honestly take. A step that knows better says so (`Run.step(..., within=...)`), so the
# default only has to cover the steps nobody annotated rather than the slowest step in the
# deployment.
BUDGET = timedelta(minutes=5)

# The key space `append` assigns out of, and the one piece of the inbox that every layer
# has to agree on: the stores mint these keys, `Run.receive` picks them out of a
# checkpoint by this prefix, and `Run.claim` refuses a step that would collide with one.
#
# Declared here and spliced into each store's own language (a SQL expression, a Lua
# `string.format`) rather than restated in four dialects, because a width that disagrees
# between two stores is a key space that sorts correctly in one of them.
#
# Fixed-width and zero-padded so the keys sort lexically, which is what lets a consumer
# order an inbox by key alone and lets `receive` compare a cursor with `<`. Twenty digits
# is past what a signed 64-bit counter can reach, so the silent failure a narrower width
# would have (`inbox:10` sorting before `inbox:7`) is not reachable rather than merely
# unlikely.
INBOX = "inbox:"
INBOX_DIGITS = 20


def inbox_key(position: int) -> str:
    """The key an entry at `position` in a workflow's inbox is stored under."""
    return f"{INBOX}{position:0{INBOX_DIGITS}d}"


@dataclass(frozen=True, slots=True)
class Entry:
    """
    One value delivered to a workflow's inbox, and the key the store filed it under.

    Both halves, because the key is the part the caller could not have known: it is the
    store that assigns it, and it is what a workflow records to say how far it has read.
    A pass carries the key rather than a copy of the value for the same reason the entry
    is never consumed: entries are immutable and first-writer-wins, so "I took entries 7
    and 8" replays to the same two values, where a copy would be a second thing to keep
    in step with the first.
    """

    key: str
    value: object


def check_duration(name: str, duration: timedelta) -> None:
    """
    Refuse a duration that is not positive, where the value enters.

    Every timing here is an amount of time to let pass, and not one of them has a
    meaningful zero: a lease already expired when granted excludes nobody, a `poll` or a
    `tick` of zero spins, and a blocking read bounded by zero turns the worker's pull
    into a busy loop. At the boundary rather than at the point of use, because a duration
    assembled from an unset setting (`timedelta(seconds=settings.lease_seconds)`) is
    exactly how a zero arrives.

    Two durations are deliberately *not* run through this, because they are thresholds
    rather than intervals and their zero means something: `reclaim`'s `idle` (take over
    anything outstanding, however recently it was delivered) and SQLite's `busy_timeout`
    (do not wait for the write lock at all).

    What no check reaches is the bound that decides correctness, that a budget exceed the
    longest a step can honestly take. Only the deployment knows that, and only for the
    steps that named no `within` of their own, so this rules out the values that are
    nonsense rather than certifying the ones that are not.
    """
    if duration <= timedelta():
        raise ValueError(f"{name} must be a positive duration, but got {duration}")


@dataclass(frozen=True, slots=True)
class Pass:
    """
    The right to run one pass at a workflow, and the proof of it.

    `token` is a *fencing* token, not an identifier: it rises with every claim on this
    workflow, so comparing two of them says which pass is the newer one. That is what
    makes the exclusion survive a stalled process, which a lease alone cannot. A holder
    that pauses past its lease keeps its `Pass` and believes it still owns the workflow;
    the store is what knows better, because the next claim raised the number and every
    write carries one. See `Checkpointer.record`.
    """

    workflow: str
    token: int


@dataclass(frozen=True, slots=True)
class Written:
    """
    One record as `history` reads it back: what the store holds, and when it landed there.

    `at` is the store's own clock read at the write, which is the same clock every lease
    here is measured by and for the same reason: the writer is a different machine, and a
    moment stamped by whichever process happened to record it is only as good as the
    agreement between the two. So the times across one workflow's records are comparable
    with each other, which is what a duration between two steps is read off, and are
    *not* comparable with a `datetime.now()` taken here.

    It is the moment of the *winning* write, since first-writer-wins decides what a key
    holds and where it sits, and a time that moved under a losing write would say a step
    ran when it was merely replayed.
    """

    value: object
    at: datetime


@dataclass(frozen=True, slots=True)
class Recorded:
    """
    What a store holds under a step's key after a write, and whether this pass put it there.

    `value` is what the store holds, *decoded*: the caller's when it won and the winner's
    when it did not. It is read back through the codec either way rather than handed back
    as it came, so a value that does not survive the round trip shows that on the first
    pass rather than surprising the second.

    `first` is the part a caller cannot work out for itself, and the reason `record`
    returns a value rather than a bare `object`. Equality between what a pass handed in
    and what came back answers a different question, since a result crosses a
    `CheckpointCodec` both ways: a step returning a tuple gets a list back from a JSON
    codec *having won outright*, and a runner comparing the two would report a race that
    never happened. Only the store sees both encodings, so only the store can say. It is
    true when the encoding stored is this pass's own, which counts a tie as a win for
    both: two passes that ran the same effect have nothing to disagree about.

    Separating the two is what makes the equality worth testing rather than something to
    avoid. Once `first` answers "did I win", comparing `value` against what went in
    answers "did this value survive its own store", which is the check `run_durably`
    makes.
    """

    value: object
    first: bool


class Interruption(BaseException):
    """
    A control-flow signal from the durable machinery, not a failure of the work.

    It descends from `BaseException` for the reason `asyncio.CancelledError` does: an
    `except Exception` written to handle a workflow's *own* errors (a gateway declined, a
    row was missing) must not silently absorb a signal about whether this pass may run at
    all.

    `Fenced` and `Contended` may be caught by name, by a driver deciding what to do about
    losing a workflow. `Suspended` may not be caught at all, by anyone: a pass that
    handles one and carries on is claiming a wait was answered when it was not, and
    `resume` refuses it (see `Swallowed`).
    """


class Contended(Interruption):
    """Another pass holds this workflow, so this caller does not get to run one."""


class Fenced(Interruption):
    """
    A write from a pass that has been superseded, refused rather than applied.

    Raised when a `Pass` outlives its claim and someone else has since taken the
    workflow. It means this pass has lost, not that the workflow has: whoever holds the
    newer claim carries on, and the right response is to stop, since every subsequent
    write would be refused too. Which is exactly why it is an `Interruption`, since
    compensating a saga or logging a failure are responses to the *workflow* going wrong
    and both are wrong here.
    """


class Checkpointer[Effect = Never](Protocol):
    """
    Where a workflow's completed work is kept, and who is currently allowed to add to it.

    The narrow interface a durable runner talks through, so the store is injected rather than
    reached for: a Redis hash, a Postgres table, or a SQLite file in production, a plain
    dict in a test. Its keys are plain names rather than `without_dag`'s `NodeKey`,
    because the store is the piece the two mechanisms share: a graph records under its
    node names (`run_durably`) and an ordinary function under its step names
    (`stepwise`), and the store cannot tell, nor should it.

    The requirements are the whole reason this protocol is not just a mapping. A runner
    cannot construct exclusion out of an interface with no way to express it, so a store that
    cannot meet them cannot make a workflow safe to run.

    - `load` MUST return the values recorded for that workflow so far, and an empty
      mapping for one that has never run.
    - `load` MUST return them in the order they were first recorded. A workflow's records
      have two independent writers, the pass through `record` and anything outside it
      through `supply`, and neither can order itself against the other: a counter either
      side keeps is read from a stale snapshot or observed and then raced, so both reach
      for the same next number and the tie has to be invented. The store is the only thing
      that sees every write, which makes it the only thing that can say. First-writer-wins
      already decides what a key holds; this says the same writer decides where it sits, so
      a losing write moves neither the value nor the position. The order is the guarantee
      and the number behind it is not: it is a `dict`, which preserves insertion order, so
      a caller reads the order by iterating and no implementation owes a sequence anyone
      can see.
    - `claim` MUST grant at most one live `Pass` per workflow, and MUST issue tokens that
      strictly increase per workflow, so that a later claim always outranks an earlier
      one. It returns `None` when someone else holds the workflow. A claim lapses at the
      *earlier* of one `alive` past its holder's last sign of life and its `budget`
      running out, so a holder that stops renewing frees the workflow within `alive`, and
      one that renews forever frees it at the budget regardless.
    - `extend` MUST grant `budget` from now and count as a sign of life, and MUST NOT
      bring a budget already granted forward: what it sets is the later of the two, so a
      step asking for less than what is left costs nothing and takes nothing away. A
      claim that has lapsed without being taken is still its holder's to stretch, since
      nobody else has raised the fence.
    - `renew` MUST count as a sign of life without touching the budget, and MUST report
      `False` once the budget has run out whatever the token says: a pass past its budget
      holds nothing however alive it looks, and that report is what ends a hung pass
      rather than leaving it to renew a claim anybody may take.
    - Both MUST refuse a holder below the fence, exactly as `record` does, and both MUST
      report whether it still holds the workflow rather than raising `Fenced`: the caller
      is deciding what to do about having lost it, where `Fenced` is the answer to a
      write it will not get to make.
    - A sign of life MUST NOT carry a claim past its budget or past a `release`. Holding
      the liveness deadline at or below the budget is the direct way to get both, since
      `release` brings the budget down to now and a write still in flight then renews
      nothing rather than taking the workflow back.
    - `record` and `transact` MUST renew the liveness deadline of the pass that wins, and
      of no other pass: a write refused at the fence MUST leave the holder's deadline
      where it was, or a superseded pass's stray writes would keep a dead holder's claim
      alive past the silence that should have freed it. A write is the plainest sign of
      life there is, so this makes a workflow of ordinary short steps renew itself for
      free, and leaves the worker's own renewal with the case it is actually needed for,
      a single step long enough that no write falls inside one `LEASE`.
    - `record` MUST refuse a write whose token is below the highest claimed for that
      workflow, raising `Fenced`, and MUST NOT overwrite a key that is already recorded.
      It returns a `Recorded`: the value stored *after* the call, so two passes that both
      ran an effect at least agree on its result rather than diverging, and whether that
      value is this pass's own.
    - `record` and `supply` MUST make the value durable before returning.
    - `history` MUST return the records `load` returns, in the same order, each carried
      with the moment the store wrote it. That moment is the store's own clock read at the
      *winning* write, so a losing write moves the value, the position, and the time
      equally not at all.
    - `discard` MUST remove every record a workflow has, and MUST raise its fence rather
      than lowering it: a `Pass` outstanding when it runs MUST find its writes `Fenced`.
      It returns how many records it removed.
    - `append` MUST file `value` under a key it assigns out of the `INBOX` space, MUST
      assign a distinct key to every concurrent append to one workflow without losing
      either value, and MUST assign keys that sort into append order *within* that
      workflow. They need not be contiguous and need not order across workflows, which is
      why a shared counter with gaps is a sound implementation and usually the easiest one
      to make atomic. The entry it writes is an ordinary record: it MUST appear in `load`
      like any other, since a consumer renders a workflow from `load` and forks one by
      copying what `load` returns, and an entry invisible there neither renders nor forks.
    - Every value MUST cross the store's `CheckpointCodec` in both directions, so that
      what `load` and `record` hand back is what a later pass will read rather than what
      this one happened to pass in. A store that skips the round trip on the way out is a
      store whose tests pass and whose resumed workflows see something else.
    - `transact` MUST return the recorded value without running the effect
      when the step is already recorded, and otherwise MUST run the effect
      and write its record in one commit, so that a crash leaves both or neither.
      An effect that *raises* is a separate case, and the store decides it:
      `transact` MUST leave the step unrecorded, so a later pass runs the effect again,
      and it SHOULD undo what the effect had written. A store that can't undo it
      MUST say so on its `Effect` type, because its authors then have to do everything
      that can fail before the first write.

    `transact` is the one that changes the guarantee rather than protecting it. `record`
    is a second round trip after an effect already happened, so a crash in between leaves
    the effect done and unrecorded: at-least-once, the bound every durable engine lands
    on. Performing the work and writing the record in one commit closes that, for the
    effects a store can perform itself. What bounds *that* is neither this interface nor a
    store's feature list but the fact that you can only transact within one datastore
    (see docs/without-durability/guarantees.md).

    `Effect` is how a store expresses such a piece of work, and it is a type parameter
    because there is no shared answer: a Lua script over keys in the same Redis, a
    callback handed a cursor inside an open SQL transaction, a function over an in-memory
    store's own dict. A store with nothing to offer here uses `Never`, which makes
    `transact` uncallable rather than absent, since a caller cannot produce a value of
    that type. That is also the default, so bare `Checkpointer` reads as "any store,
    never mind what it can co-commit": an effect only ever goes *in*, so the parameter is
    contravariant and `Checkpointer[Never]` is the supertype every concrete store
    satisfies.

    Only `record` reports who won, and the asymmetry is deliberate. It is the one write
    whose caller has a decision to make, since `run_durably` has already handed a node's
    result to that node's dependents by the time it writes. `supply` is called from
    outside any pass by a client that wants the stored value and nothing else, and
    `transact` commits at most once by construction, so neither has a race to report.

    `append` is `supply`'s sibling, and the only difference between them is who picks the
    key. `supply` is a value from outside a pass under a key *the caller* names, which is
    the shape of an approval or a webhook: one named answer, written once, read by the
    `Run.awaiting` that named it in advance. `append` is a value under a key *the store*
    names, which is the shape of a stream: a caller with a message and no place to put it
    is told where it went. Neither is gated on a claim, for the same reason, since input
    must not fail because a worker happens to be mid-pass.

    What that buys is a workflow that takes input it did not name in advance, without
    inventing a key space and allocating out of it by trying. The store already sees every
    write and already decides where each one sits (`load`'s ordering), so it is the only
    party that can hand out a name nobody else is about to take.

    `history` is `load`'s other reading, and it is a second method rather than a richer
    return because the two have different readers. Every pass calls `load` at its top and
    wants what a step recorded; nothing inside a pass has any use for when a step
    recorded it, and a mapping of wrappers on that path would cost a construction per key
    per pass to carry a field the runners would immediately drop. What wants the times is
    a status view, an operator asking how long a settlement actually took, a sweep
    deciding which workflows are old enough to forget: all outside a pass, all reading one
    workflow at a time. So the write path stamps every record and the read path splits.

    `discard` and the fence are the reason deletion is a store method rather than a
    caller's loop over `load`'s keys. Removing a workflow's records is easy; removing them
    *safely* is not, because a pass in flight holds a `Pass` and is about to write. Doing
    it as a caller can (delete the records, delete the claim) hands the next claim token 1
    on the stores whose tokens are a counter, so the pass still holding token 7 outranks
    it and writes its remaining steps back into a workflow that has been deleted, one row
    at a time and with nothing to show that it happened.

    So a `discard` raises the token and keeps the claim row rather than removing it, which
    fences that pass on its next write and leaves the workflow claimable by anything new.
    What is left behind is one number per deleted workflow: a Redis pass hash carries a
    `ttl` and expires on its own, and a SQL claim row stays until something sweeps it,
    which is the same homework those stores already have (see
    docs/without-durability/index.md).

    A claim carries *two* deadlines because one number was being asked two questions it
    cannot answer at once. A single lease has to exceed the longest a pass can honestly
    take, or a slow-but-healthy pass is fenced mid-flight and the step it was in the middle
    of runs twice; and it has to be short, or a dead worker's workflow waits that long
    before anyone else may touch it. Those pull in opposite directions, and a deployment
    that sizes for the first gets a takeover latency it never chose.

    Splitting them lets each be answerable. `alive` is how long a sign of life is good for,
    so it measures how fast a death is noticed and has nothing to do with how long the work
    takes; the pass renews inside it for as long as it is running. `budget` is how long
    this pass may hold the workflow at all, so it measures the work and is what a step
    declares when it knows better than the default. Renewal cannot lift `budget`, which is
    what keeps a pass that is hung rather than slow from holding a workflow forever: it
    goes on renewing happily until the budget runs out, at which point `renew` says so
    and the worker ends the pass, and the workflow is free either way.
    """

    async def load(self, workflow: str) -> dict[str, object]: ...

    async def history(self, workflow: str) -> dict[str, Written]: ...

    async def claim(self, workflow: str, budget: timedelta, alive: timedelta) -> Pass | None: ...

    async def extend(self, holder: Pass, budget: timedelta, alive: timedelta) -> bool: ...

    async def renew(self, holder: Pass, alive: timedelta) -> bool: ...

    async def record(self, holder: Pass, key: str, value: object) -> Recorded: ...

    async def transact(self, holder: Pass, key: str, effect: Effect) -> object: ...

    async def supply(self, workflow: str, key: str, value: object) -> object: ...

    async def append(self, workflow: str, value: object) -> Entry: ...

    async def discard(self, workflow: str) -> int: ...

    async def release(self, holder: Pass) -> None: ...


@dataclass(frozen=True, slots=True)
class Delivery:
    """
    One wakeup, taken by a worker and not yet acknowledged.

    The `receipt` is what makes the queue crash-safe: it names the entry the store is
    still holding on this worker's behalf, so acknowledging is a separate act from
    receiving and a worker that dies between them leaves the wakeup to be taken over
    rather than losing it.
    """

    workflow: str
    receipt: str


class Scheduler(Protocol):
    """
    Where a workflow's *right to run* is kept, apart from what it has done.

    The interface the API and the worker share: the API makes a workflow ready, a worker
    takes the next ready one and says when it is `done` with it. Injected like the
    checkpoint store, so the worker is drivable from a dict in a test.

    The requirements are about *not losing a wakeup*, since a lost one is a workflow that
    never runs again, and they are stated as properties rather than as mechanics because
    the implementations reach them by different routes. One is a Redis stream beside a
    sorted set; the rest are a single structure scored by when a workflow becomes
    visible, where `wake_due`, `reclaim`, and `prepare` all have little or nothing to do.
    An implementation MUST guarantee that:

    - a workflow passed to `make_ready` is eventually yielded by some `next_ready`, even
      if the worker holding it dies mid-pass, and even if the wakeup arrives *while* a
      pass on that workflow is running;
    - `wake_due` moves each workflow it reports in one durable step, since one that
      removes a deadline and then queues the workflow loses it whenever it dies in
      between (an implementation with nothing to move satisfies this trivially);
    - `wake_at` answers for its delivery and sets the workflow's next pass in one step,
      and MUST NOT overwrite a wakeup that arrived since that delivery was taken;
    - `cancel` removes every wakeup the store holds for a workflow, so nothing it has
      cancelled reaches a later `next_ready` or `reclaim` until something makes the
      workflow ready again;
    - `wake_at` MUST NOT reinstate a workflow whose wakeups have been cancelled since its
      delivery was taken;
    - `extend` keeps a delivery its taker's for another `within` from now, and returns the
      delivery to use from then on. It MUST be silent about one the store no longer holds,
      returning it unchanged, since a delivery taken over or cancelled underneath a worker
      is not that worker's to renew and not an error to have tried.

    The last two are one requirement seen from both ends, and the second half is what
    makes the first half worth anything. A worker holding a delivery answers for it
    *after* the pass, so a `cancel` that swept the queue clean is undone a moment later by
    the `wake_at` that pass reaches: the workflow whose records have just been discarded
    is queued again, wakes with nothing recorded, and runs from the top. Which is the
    resurrection deleting a workflow is supposed to rule out, arriving through the one
    door a queue sweep cannot close. So it is closed at the other end, where the store
    still holds the receipt and can tell a live delivery from a cancelled one.

    The overwrite clause is why `wake_at` takes a `Delivery` rather than a workflow id, and it
    is the same move `wake_due` and `Durable.arrive` make. Scheduling and acknowledging
    were two calls with a rule about their order, which a protocol cannot enforce and a
    caller can get wrong; worse, on a store that holds one entry per workflow they are a
    read-modify-write over a value somebody else may have just written, so a confirmation
    that landed while the pass was ending was overwritten by the deadline the pass chose
    and waited days for a clock instead of running at once. Naming the transition instead
    means the store compares the receipt it handed out, which is the one thing that can
    tell the two apart.

    What is deliberately *not* required is that a workflow reach only one worker at a
    time. The stream will happily hand two deliveries for one workflow to two consumers,
    and that is safe because exclusion belongs to `Checkpointer.claim` rather than here:
    this interface answers "who owes a pass", the checkpoint store answers "who may write".

    `lease` is how long a delivery stays its taker's, and it is on the store rather than
    an argument to every call because the same number has to bound the *checkpoint*
    claim. The implementations reach it by different routes (an idle threshold `reclaim`
    measures against, or the invisibility a visibility-scored queue writes when it takes
    one) and it is the answer to the same question either way, so `work` reads it here
    and gives the workflow's claim exactly as long to live. Taking the two from different
    places fails quietly: a delivery reclaimed while its holder can still write is a pass
    spent finding out that somebody else owns the workflow.

    It is the *liveness* window that has to match, not the pass's budget, and the pairing
    is what `extend` exists for. Both answer the one question a second worker asks, whether
    the holder is still there, so the worker renewing its claim renews its delivery on the
    same tick and the two lapse together. A budget is the other question, how long this
    pass may run, which only the checkpoint store is asked: a two-hour step that keeps
    renewing holds its delivery two hours by renewing it, not by having said two hours up
    front, so a worker that dies inside one still loses both within a `lease`.

    That `extend` hands back a delivery rather than nothing is a fact about these queues
    rather than ceremony. Three of the four here make the visibility a delivery is taken
    under *be* its receipt, which is what lets `wake_at` tell its own delivery from a wakeup
    that arrived since; moving the visibility therefore renames the delivery, and a worker
    still holding the old name would find its `done` silently declined and the workflow
    redelivered for nothing. So the store says what the delivery is called now, the same
    way `record` says who won: it is the party that knows.

    A `wake_at` deadline is the *caller's* clock, where a lease is measured by the
    store's, because a workflow chooses its own deadline (`Run.sleep` records one) and
    nothing else can say what it meant. So a wakeup lands early or late by whatever the
    two clocks disagree by, which bounds how promptly a sleep ends rather than
    correctness: a pass that wakes too early finds its deadline unreached and suspends
    again.
    """

    @property
    def lease(self) -> timedelta: ...

    async def prepare(self) -> None: ...

    async def make_ready(self, workflow: str) -> None: ...

    async def wake_at(self, delivery: Delivery, when: datetime) -> None: ...

    async def wake_due(self, now: datetime) -> tuple[str, ...]: ...

    async def next_ready(self, within: timedelta) -> Delivery | None: ...

    async def reclaim(self, idle: timedelta) -> Delivery | None: ...

    async def extend(self, delivery: Delivery, within: timedelta) -> Delivery: ...

    async def cancel(self, workflow: str) -> None: ...

    async def done(self, delivery: Delivery) -> None: ...


class Durable[Effect = Never](Protocol):
    """
    Both stores a workflow needs, and the transitions that have to be atomic across them.

    This exists because holding a `Checkpointer` and a `Scheduler` side by side is not
    simpler to use *correctly*. Making a workflow runnable is two writes to two places,
    and a caller that does them in the wrong order, or does the first and dies, leaves a
    workflow that is recorded and unreachable. `Scheduler.wake_due` already answers that
    shape of problem by naming the *transition* rather than exposing its halves, so that
    a caller cannot hold a claimed-but-unqueued id at all; `arrive` is the same move one
    level up.

    The two stores stay separate underneath, because they genuinely can be separate: a
    Postgres checkpoint beside an SQS queue is an ordinary deployment, and forbidding it
    would be bundling a mechanism to fix an interface. What this interface changes is who
    carries the coupling. Callers get one call with no ordering to get right, and what
    varies between implementations is not whether `arrive` exists but what it
    *guarantees*.

    - `arrive` MUST record `value` under `key` with first-writer-wins, exactly as
      `Checkpointer.supply` does, and MUST make the workflow ready. It returns the value
      stored after the call, the caller's if it won and the existing one if it did not.
    - `arrive` SHOULD be a single commit where the two stores are one datastore, which is
      what a store built on one database or one file can offer.
    - Where they are not, it MUST record before it queues (`SplitDurable`). The two
      failures are not symmetric: recorded-and-unqueued is a workflow waiting for a
      wakeup that a resubmission supplies, and queued-with-nothing-recorded is a pass
      that wakes, finds nothing to do, and drops the value on the floor.
    - `deliver` MUST append `value` to the workflow's inbox exactly as
      `Checkpointer.append` does, and MUST make the workflow ready, under all three of the
      clauses above. It returns the `Entry` the append wrote.
    - `delete` MUST cancel the workflow's wakeups and discard its records, exactly as
      `Scheduler.cancel` and `Checkpointer.discard` do, returning the count `discard`
      reports. It SHOULD be a single commit where the two stores are one datastore, and
      where they are not it MUST cancel before it discards.

    `deliver` is to `append` what `arrive` is to `supply`, and it exists for the same
    reason rather than for symmetry's sake: a caller that appends and then separately
    schedules can die between the two and leave a message nobody will ever wake for. One
    call with no ordering to get right is the whole of what this interface adds.

    `delete` is the third of those, and its ordering is the reverse of `arrive`'s for the
    reason `arrive`'s is what it is: the two halves fail asymmetrically, and the order
    puts the survivable failure in the window. Cancelled-but-not-discarded is a workflow
    holding records nothing will wake, which asking again finishes. Discarded-but-not-
    cancelled is a wakeup for a workflow with nothing recorded, which a worker answers by
    running the body from the top: the deleted workflow starts over, performing every
    effect again. So the wakeup goes first, and a crash in the window costs a second call
    rather than a second run.

    What no ordering reaches is a pass that is *already* in flight, and that is the
    `Checkpointer`'s half rather than this one's: `discard` raises the fence, so the pass
    is refused at its next write, and `Scheduler.wake_at` declines to queue a workflow
    whose delivery was cancelled underneath it. Both are stated as requirements there.

    `Effect` is `Checkpointer`'s, threaded through so that a caller holding a `Durable`
    can still reach a store's `transact`, and defaulting to `Never` for the same reason.
    """

    @property
    def checkpointer(self) -> Checkpointer[Effect]: ...

    @property
    def scheduler(self) -> Scheduler: ...

    async def arrive(self, workflow: str, key: str, value: object) -> object: ...

    async def deliver(self, workflow: str, value: object) -> Entry: ...

    async def delete(self, workflow: str) -> int: ...


@dataclass(frozen=True, slots=True)
class SplitDurable[Effect = Never]:
    """
    A `Durable` over two stores that are not one datastore, so `arrive` is two writes.

    The general composition, and the one that admits it cannot co-commit. It is what a
    Redis deployment uses (the checkpoint hash and the queue live in one Redis, but on a
    cluster they are deliberately in different slots, which is the same thing as being in
    different stores), and what any pairing of unrelated products uses.

    The order is the whole of what it can offer, and it is not arbitrary: the record goes
    first, so a crash in the window leaves a workflow that has the value and lacks the
    wakeup, which anything asking again supplies. The reverse would queue a pass that
    wakes to find nothing recorded and answers for the delivery, losing the value
    outright.

    That repair is weaker for `deliver` than for `arrive`, and the difference is the key.
    A resubmitted `arrive` names the key it named before, so first-writer-wins makes it
    the same write and the retry costs nothing; a resent message has no key to name, so
    it appends a *second* entry beside the first and the workflow reads both. A caller
    that cannot tolerate that wants a store whose `deliver` is one commit.

    `delete` runs the other way round, and the reversal is the same reasoning rather than
    an exception to it: the order puts the recoverable failure in the crash window. Here
    that is a workflow left with records nothing will wake, which asking again finishes,
    against a wakeup for a workflow with nothing recorded, which runs it from the top.
    """

    checkpointer: Checkpointer[Effect]
    scheduler: Scheduler

    async def arrive(self, workflow: str, key: str, value: object) -> object:
        stored = await self.checkpointer.supply(workflow, key, value)
        await self.scheduler.make_ready(workflow)
        return stored

    async def deliver(self, workflow: str, value: object) -> Entry:
        entry = await self.checkpointer.append(workflow, value)
        await self.scheduler.make_ready(workflow)
        return entry

    async def delete(self, workflow: str) -> int:
        await self.scheduler.cancel(workflow)
        return await self.checkpointer.discard(workflow)


async def claimed(
    checkpointer: Checkpointer,
    workflow: str,
    budget: timedelta = BUDGET,
    alive: timedelta = LEASE,
) -> Pass:
    """
    Claim `workflow`, or raise because someone else has it.

    The form for a caller that expects to win: a test, or a runner driving a workflow it
    owns outright. A worker taking deliveries off a queue wants `claim` itself, because
    losing the race is ordinary there and the answer is to come back later rather than to
    fail.
    """
    check_duration("a budget", budget)
    check_duration("a liveness window", alive)
    holder = await checkpointer.claim(workflow, budget, alive)
    if holder is None:
        raise Contended(f"another pass holds {workflow!r}")
    return holder
