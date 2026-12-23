# The Philosophy of `without`

What should a Python ecosystem look like
if you could adopt any one piece of it, and replace any other?
This document gives our answer, the vocabulary the answer depends on,
and what both of them ask of new work.

The answer is **thin layers with narrow interfaces between them**.
A **layer** here is a package, or a part of one,
that other code is written against.
You use only the layer you need.
When you need more control, you go down one layer.
You can replace any one layer without rewriting the others.

Every library claims that, so here is a version that can be shown to be wrong:
**every boundary between two layers is a value you can hold.**
Going down one layer therefore costs that layer,
and nothing above or below it changes.
A route, for example, is a value that carries its own path segments.
You can turn it back into a URL with no router present,
move it between applications,
or ship it from a package that doesn't know where it will be mounted.
The claim is false wherever a piece can't be lifted out of the assembly
that produced it, or going down a layer forces edits above and below.
We treat each such case as a defect to fix.

Thin layers also need a shared vocabulary.
Without one, every pair of layers meets through an adapter,
and the interfaces stop being narrow.
Our vocabulary is the **stateful stream processor**.
A web handler, a database replica, a log pipeline, a config reloader,
and a durable workflow all fit that shape, and differ in how long they live.

The vocabulary serves the layering, and is not the point of it.
`without-html` uses none of it and is a full member of the family.
`without-async` sits below it.
A layer earns its place by being replaceable, whether or not it is a stream.

The craft principles the code relies on
(values over places, parse don't validate,
functional core and imperative shell)
are how we make this work in Python.
They have [their own section](#the-tools-we-build-it-with),
and they are not the philosophy.

This is the standard we measure new work against,
and it isn't a tour of what exists.
Each package's guide describes that package.
Where a guide and this document disagree about what the code _does_,
trust the guide.
Some of what follows is ahead of the code, and the text says so where it is.

## Layers you can descend, remix, and replace

Adopting a Python web framework usually means adopting its router,
its serializer, its dependency injection, its test client,
and its opinion about where your state lives.
If you replace any one of them, you leave the supported path.
A smaller framework has the same problem.
We want a stack of thin layers instead:
each one useful on its own, replaceable on its own,
and small enough to describe in a paragraph.

### Progressive disclosure of complexity

The top layer should handle the common case in a line.
The layer beneath it should be a _supported_ interface,
so that reaching for it isn't an escape hatch with a penalty.
Going down should cost only the layer you replaced.

Four packages show what this looks like in practice:

- `without-asgi`, which adapts ASGI, ships no router.
  `without-web` is a separate package,
  and its dispatch function has the type `without-asgi` already accepts.
  You can bring your own router, or use none.
- `without-dag` ships the scheduling,
  and leaves the definition of the graph to a typed builder.
  A different builder could use the same scheduler,
  and neither would have to know about the other.
- `without-durability` ships the store interfaces,
  and each store is its own package.
- `without-logging` ships the record and the composition.
  Its renderers are _optional_,
  so no formatter sits on the path every record takes.

To test an interface, ask whether the layer above could be replaced
without the layer below noticing.
If it couldn't, the interface is in the wrong place,
or there is only one layer and it has two names.

### Components travel, because they are self-contained values

You can only remix pieces
that you can lift out of the assembly that produced them.
So we have no registry to register into, no singleton to reach for,
and no ambient application object.
You hold the thing itself, and the value is its own identity.

Compare a route that is a name in a registry.
It can't be reversed, moved, or shipped on its own,
because the registry has to come along.

### A layer must not decide for the layer above

A layer should produce the typed value,
and leave its encoding to whoever owns the next boundary.
That rules out a mandatory serializer, an assumed content type,
a registry that maps exceptions to statuses,
and a formatter on the common path.
Hand the decision to the caller,
or take it as an argument with a sensible default.

To test a proposed helper,
ask whether it makes a decision the application should own.
If it does, the application has to work around it whenever their answers differ,
which is when the decision matters most.
A good shape is one value with two renderings,
where the caller picks the rendering.

Overflow, backpressure, and degradation are decisions of this kind too.
A bounded queue whose caller chose the capacity, and whose drops are counted,
makes the policy visible.
An unbounded queue that a library chose silently takes the decision away.

### A dependency is a choice, so take only the ones that aren't

A dependency in a library's metadata is a decision
imposed on everyone who installs that library.
So we ask how few _choices_ we can make on the user's behalf,
which is a different question from how few dependencies we can have.
A library that confuses the two reimplements a protocol badly
to keep a number low.

The criterion is whether a real choice exists.

**Take the dependency when it makes no choice for anyone.**
Some capabilities have one obvious implementation,
and no live alternative with different tradeoffs.
Nobody was going to pick differently.
Declining the dependency would mean shipping a worse copy,
or making every user assemble the pieces.
Brotli is that case: the standard library has no brotli,
and Google's bindings are the implementation.
So are [`aiohappyeyeballs`](https://github.com/aio-libs/aiohappyeyeballs)
for ordering dual-stack connection attempts,
and [`h11`](https://h11.readthedocs.io/),
[`h2`](https://python-hyper.org/projects/h2/),
and [`wsproto`](https://python-hyper.org/projects/wsproto/)
for protocol state machines that do no I/O.
Each belongs in the layer that needs it.
That is why `br` is in the server's default coding table
and works with no setup.

**Make it an argument when it does.**
Where the alternatives are real, the choice is the user's.
JSON encoding is the clearest example.
The standard library, [`orjson`](https://github.com/ijl/orjson),
and [`msgspec`](https://github.com/msgspec/msgspec)
trade speed, type coverage, and strictness against each other,
and the right trade depends on the application.
So `json_content` takes a `dumps` argument.
It defaults to the standard library, because a default must add no dependency,
and a faster encoder is one argument away.
A coding table, a serializer, a resolver, and a schema generator
all follow the same pattern.

### Each layer describes itself, and the whole is a merge

Whichever layer parses or produces a value is the only source of truth
for that value's schema.
An API document, a diagram, or a dependency graph is then _derived_
from the layers' own descriptions.
A description maintained by hand beside the thing it describes
will drift from it.
A derived one can't.

This asks something of the design:
each layer has to keep enough structure around
for the derivation to be possible.

### Narrow interfaces need restraint

Layers stay swappable only while the interfaces between them stay small.
So we add to an interface on evidence,
meaning a need that a shipped package has rather than one we can imagine.
Duplication is cheaper than the wrong abstraction,
and we find the places to cut by looking at code that exists.

Two habits keep the interfaces thin:

- **Prefer a new _composition_ of the existing vocabulary to a new mechanism.**
  Exception handling is ordinary middleware.
  Mounting is a function over route values,
  so the router doesn't have to know about it.
- **Weigh what an addition carries.**
  A builder that introduces no machinery is nearly free.
  One that brings a queue and a background task is where the complexity lives.

Some coupling is _essential_, and we have to recognize it.
Decompose until only the inseparable parts remain together,
then say why they are inseparable.
A log file's size threshold depends on the bytes written,
so it has to live in the write path.
Once size is there,
a decision that combines size and time has to be there too.
Everything else that a monolithic log handler fuses together
can be composed instead.

Restraint has a cost.
A real need waits,
and someone writes by hand what a connector would have given them.
We accept that trade.

One gap exists today.
A stream can fan out to several terminal branches,
but nothing merges a _changing_ set of sources into one stream.
More than one package has wanted that.

### A package is named for its contents, never for its position

A package's name says what is _in_ it.
A name that says where the package sits (`core`, `base`, `common`, `utils`)
is a sign that nobody chose the contents.
Nothing can be excluded from a package whose name admits anything,
so it collects whatever has no other home.

The rule works in both directions:

- **No package is called `core`,** because no layer here is privileged.
  `without-html` depends on none of the others.
- **The contents have to match the name.**
  No stream appears in any signature of the asyncio primitives,
  so they are `without-async` rather than part of `without-streams`.
  That separation also lets `without-durability-sqlite` use a millisecond count
  without depending on the stream interfaces to get it.

What keeps a package from becoming a grab bag is a membership rule
specific enough to argue a symbol _out_.
`without-async` takes a symbol when its signature mentions
only standard library types,
which a reviewer can decide by reading one line.
"Utilities" gives a reviewer nothing to point at,
so the pressure to add one more thing always wins.

The rule has two limits:

- **Reviewers hold it, and no check does.**
  Nothing fails when it stops being true.
- **It doesn't guarantee a perfect name.**
  `Seconds` and `Milliseconds` satisfy the rule and are not asyncio.
  They stay in `without-async` because the alternative was a ninety-line package,
  and because every duration they carry is one that something waits out,
  which is also what `timeout` is about.
  A name that stretches once, for a stated reason,
  is a different failure from a name that admits anything.

## The vocabulary: a stateful stream processor

Layers that share no vocabulary meet through adapters,
and adapters are where coupling hides.
So we name one shape precisely enough to write it down as types,
and every layer that has to compose with another uses it.

### Why its emptiness is the point

ASGI apps, Click commands, Kafka consumers, asyncio protocols, task queues,
and DAG operators have similar shapes, and they don't compose.
None of them names the layer they share.
We are betting that if you name that layer precisely enough,
pieces written independently will fit together.
The shared layer is then
a [**narrow waist**](https://en.wikipedia.org/wiki/Hourglass_model),
in the sense that IP is one for the internet:
a thin universal interface
that everything above and below is written against.

The shape is a processor that consumes a stream of inputs,
carries state across them, and produces a stream of outputs.
As a claim about the world that is nearly vacuous,
in the way that "everything is a file" is vacuous.
The emptiness is what makes it work.
A universal model doesn't have to describe any one system especially well.
It has to describe _all_ of them the same way,
so that two systems written by people who never met
can be connected without an adapter.

So we judge the vocabulary by composition, and not by how much it can express.
Can a configuration source and a network connection, written independently,
be plugged together?
If they can, the vocabulary is doing its job.
Everything else is a plugin.
Plugins also test the interface:
an interface with a single implementation hasn't been shown to be one.

A package that uses the shape where it has nothing to compose with
has paid for an interface it doesn't need.

### Lifespan is a variable, not a category

An HTTP request handler and a long-lived database replica are the _same_ shape.
One holds its state for milliseconds and the other for weeks.
At this level, nothing else about them differs.

Frameworks usually treat those as separate kinds of thing
with separate vocabularies,
so moving logic from one to the other means rewriting it.
When the shared shape has a name, the lifespan becomes a parameter.

One practical result is that lifecycle bookkeeping disappears.
A connection's lifecycle is its stream's lifecycle.
The end of the stream is the end of the connection,
so no separate "is this finished yet" state has to exist.

### The model nests, and you choose how far

The shape holds at every zoom level:

- A server is a stream of connections, a connection is a stream of requests,
  and a request is a stream of events.
  That is the same shape three times, with three lifetimes.
- Inside a single step, one input can drive a whole concurrent graph
  of sub-computations that recombine into one output.
  That fan-out is over a _value_, and happens within a processor.
  Splitting the stream itself is a different operation.
- One pass of a durable workflow is a stream of completed steps
  folded into a checkpoint.
  That is why adding durability took a store and a queue, and no engine.

The shape is available at every level, and required at none.
You use it to make two things fit together,
so it earns its place at the boundaries you have to compose across.
Below those, write ordinary code.
Decomposing further because the model permits it buys nothing.

One problem can therefore have several good zoom levels.
A workflow can be a set of services exchanging messages over queues,
which puts a processor boundary at every step.
It can also be straight-line code with a stream of runs behind it,
which puts one boundary around the whole workflow
and leaves its interior as plain Python.
People build both, and we want to help with either.
For a new problem, ask which zoom level pays.

### The model has two halves: events and behaviors

A stream alone can't express state that is held,
unless a mutable place is smuggled in.
So the model has a second half, borrowed from Conal Elliott's
[functional reactive programming](http://conal.net/papers/icfp97/):

- **Events** are for when every occurrence matters.
  A consumer sees all of them.
- **Behaviors** are for when only the latest value matters.
  A reader samples it without blocking.

This is why long-lived state isn't a special kind of object.
Config, a connection pool, and a sampling rate are each
some other processor's output, which a reader samples instead of consuming.
The question "is this state, or is it a process?" stops mattering,
because "behavior" describes how a reader connects to something,
and not what that thing is.

The same pair appears wherever a layer offers both kinds of read.
A graph executor yields each result as it lands,
_and_ offers a single-value read that keeps only the output.
A new interface should be able to say which half it offers.
If it is secretly both, split it.

### State threads through; it does not sit somewhere

The scope of a piece of state decides where it lives:

- **Thread it _down_ when it belongs to one level.**
  A per-connection counter belongs to that connection.
- **Funnel it _up_ to a single serial owner when it is shared.**
  A serial consumer takes its next event
  only after it has fully handled the current one.
  Its read-modify-write is therefore serialized with no lock,
  even across suspension points.

This removes what looks like a forced choice between one serialized owner
and many concurrent workers over shared mutable state.
Requests can run concurrently
_and_ send their changes to one serial owner, which holds the shared state.

The [actor model](https://en.wikipedia.org/wiki/Actor_model) looks similar,
because it also serializes mutation through a queue.
The difference is that an actor is a place you address,
and a serial owner here is a value you compose.
Borrow the mailbox, and leave the identity.

### There is no privileged executor

Something has to supply the impure source streams and run the loops.
That code is a thin interpreter of the wiring.
You don't model anything with it,
so it gets no type of its own
beside the stream, the processor, and the context.

We want every node to have the same _interface_,
and we don't want every node to have the same implementation.
If every node were free to do I/O,
we would lose the testability that makes the model worth having.

## The tools we build it with

None of the practices below is this project's idea.
They make the layering work in Python, and each is here because it supports it.
We list them so a contributor knows which ones matter here and why.

**[Values over places](https://www.infoq.com/presentations/Value-Values/)**
(Rich Hickey) is what makes a boundary something you can hold.
An immutable value can leave the assembly that produced it,
and every branch of a fan-out can read it with no lock and no defensive copy.
That is why a route reverses with no router present,
why splitting a stream needs no copying, why a checkpoint is a mapping,
and why a serial owner's state is safe across suspension points.
Two habits follow.
When something arrives as a place, turn it into a value at the edge,
while it is still live.
And watch for values that are secretly places,
since a frozen container can hold a mutable interior.

**[Functional core, imperative shell](https://www.destroyallsoftware.com/screencasts/catalog/functional-core-imperative-shell)**
(Gary Bernhardt) is what makes a layer swappable.
A core that doesn't know which shell runs it can be run by a second one.
You can check that property:
if swapping the shell forces an edit to the core, the split was nominal.
I/O is decoupled rather than forbidden.
A step may await it, as long as the effect completes within the step.
Where purity is impossible, name the edge and contain it.
A foreign system met this way is a source, strictly upstream,
and never something that calls back in.

**[Parse, don't validate](https://lexi-lambda.github.io/blog/2019/11/05/parse-don-t-validate/)**
(Alexis King) is what lets a layer trust its input.
When a layer hands over typed values, the layer above doesn't re-check them.
A rejected input should be an ordinary outcome
that the surrounding code handles,
and not an error that escapes to somewhere with less context.
Defaults follow the type's role.
A type filled from outside input has none, so a forgotten field fails loudly.
A type the application constructs has them, for convenience.

**Types as the guardrail** are what make remixing safe.
Connecting the wrong two layers should be a static error.
A builder API can make a cycle impossible to write.
A type checker can reject a request-body read on a route that has no body.
Prefer, in order: a structure that can't express the mistake,
a static error, a loud failure at the boundary, and then a runtime guard.

**[Simple, not easy](https://github.com/matthiasn/talk-transcripts/blob/773d2992d72d5b7e8c5d06264c498b7a3c8f604e/Hickey_Rich/SimpleMadeEasy.md)**
(Rich Hickey) decides what shape a layer presents.
The trap is mistaking symmetry for simplicity,
and the usual case is who holds the continuation.
Where the library calls your code, you write a node,
and the shape is a processor.
Where you call the library and the code after the call is yours,
you are writing a script, and the right shape is imperative.
A client request is the second kind.
Bending it into a node would make the library look uniform
and make every caller's code worse.

**Strictness follows authorship** settles how to react to an unexpected value.
Ask who wrote it:

- **The application author wrote it.**
  An unexpected value is a bug in code they own.
  Fail loudly, where they can see it and fix it.
- **A remote peer wrote it.**
  Nobody here controls it,
  and failing hard would let any peer take the system down.
  Log enough for an operator, and degrade.
- **A peer added an optional field or a new event kind.**
  A consumer that never asked for it must not break.
  Ignore it, as a deliberate choice.

**Dependencies are arguments.**
Injection turns "replace a layer" into a change at the call site.
It also lets the whole stack be tested without mocks,
because a test passes a different value.

## What is open

We inherit the hard problems of dataflow,
and would rather face them than discover them.
Backpressure is handled where it arises.
Where a path deliberately has none, its documentation says so.
Glitches on diamond dependencies, feedback cycles,
and teardown ordering are unsolved here, and tracked as open.

The vocabulary has one gap, described above:
merging a changing set of sources.
The craft has two smaller ones.
A derived-name convention is documented and not enforced,
and nothing checks the rule that workflow authors have to follow.

Packages have to be as open about their limits.
A guide should end with what is deliberately absent, and why.
Silence about a limit reads as a claim that there is none.
The same holds at runtime.
A system that sheds load or serves something degraded has to make that visible,
because a silent drop looks the same as having handled everything.
