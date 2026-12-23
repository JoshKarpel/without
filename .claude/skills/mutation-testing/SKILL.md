---
name: mutation-testing
description: "Run and act on mutation testing (mutmut) for the without packages: drive a package's surviving mutants to zero, tell a real test hole from an equivalent mutant, and write tests that kill mutants. Use when asked to mutation-test a package, kill survivors, improve a suite's mutation score, or understand why some mutants can't be killed here. Points to docs/contributing/mutation-testing.md as the source of truth on known gaps."
---

# Mutation testing the `without` packages

A _survivor_ is an edit to the source that the tests still pass against.
It is either a hole in the tests or an _equivalent mutant_, which no test can catch.
The goal for each package is zero survivors that aren't equivalent,
with the equivalents documented.

Read [`docs/contributing/mutation-testing.md`](../../../docs/contributing/mutation-testing.md) first.
It explains how mutmut is configured here,
and lists the equivalent survivors that are expected to remain.
Recognize those and move on.

## Run it

```console
$ just mutate <package>            # e.g. just mutate without-dag, to run every mutant
$ just mutate <package> results    # list survivors from the last run
$ just mutate <package> show <id>  # show one mutant's diff (needs a warm ./mutants cache)
```

A full run takes many minutes on a big package (`without-http`, `without-web`)
and seconds on a small one, so run a big one in the background.

## Method for driving a package to zero

1. **Run** `just mutate <pkg>` and read the survivor count.
2. **Group the survivors by function**, to see where the holes cluster.
   Take `just mutate <pkg> results`, strip the `__mutmut_N` suffix,
   and pipe it through `sort | uniq -c`.
3. **Save each survivor's diff** (`just mutate <pkg> show <id>`)
   into one file per module, while the `./mutants` cache is warm.
   This is slow for a large set, so run it in the background.
4. **Triage each survivor.**
   Either it is killable, or you can say exactly why no observable behavior changes.
   The categories in the guide show what a good reason looks like.
   When you aren't sure, probe it:
   does h2 lower-case that header, or does `aclose()` run the `finally`?
5. **Write the tests**, delete `packages/<pkg>/mutants`, and run again.
   The new run decides whether the mutant is dead.
   A passing test doesn't.
6. **Document each new equivalent** in the guide.

For a large set, one subagent per source module can do steps 4 and 5.
Give each its own test file so they don't collide.
Then confirm with one mutmut run of your own.

## Writing tests that kill mutants

The guide's
[section on writing tests](../../../docs/contributing/mutation-testing.md#writing-tests-that-kill-mutants)
has the patterns.

One caution is specific to mutmut.
A test that races teardown can pass under `-n auto`
and fail in mutmut's single process (`-n0`).
Wait on a real signal rather than a `sleep`.

## Traps

- **`# pragma: no mutate` works only where a statement starts.**
  Put it at the end of a line that holds a whole simple statement,
  or on a `case` line to keep that arm from being dropped.
  On a line inside a multi-line literal it does nothing,
  so move the value to a named local first.
  Keep the line within 120 characters,
  or `ruff format` wraps it and detaches the comment.
- **mutmut renumbers mutants when the source changes.**
  Don't compare `__mutmut_N` ids across runs.
  Extract them again.
- **Save the diffs before you delete `packages/<pkg>/mutants`.**
  `mutmut show` reads that directory.
- **Delete the whole `mutants` directory after you add tests.**
  Deleting only `mutants/mutmut-stats.json` isn't enough, because there are two caches:
  - `mutmut-stats.json` maps each function to the tests that reach it.
    While it is stale, a test for a function that nothing reached before never runs.
  - `<source path>.meta` holds each mutant's result, keyed on the source.
    mutmut skips a mutant whose source hasn't changed.

  The symptom is a run at 0.00 mutations per second with the same survivors.
- **Run one mutmut job at a time,**
  and don't run it beside subagents that run pytest.
  Contention for the CPU can push a server test past its timeout.
- **mutmut's own first run is stricter than `just test`.**
  It runs the suite unmutated in a single process.
  If a test fails there because of the trampoline (the guide explains it),
  mark it `@pytest.mark.no_mutation`.
  Otherwise fix the race.

## Configuring what mutmut skips

A real killing test is always better than skipping. There are three ways to skip:

- Add a regex to `do_not_mutate_patterns` in the `mutate` recipe,
  for a line shape that no test can ever reach, such as `assert_never`.
- Add `# pragma: no mutate` to one statement.
- Mark a test `@pytest.mark.no_mutation`,
  if mutmut's trampoline makes it fail before any mutation.
