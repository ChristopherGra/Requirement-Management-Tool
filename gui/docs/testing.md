# Testing RM-SPRINT

A crash course, then the reasoning behind how this suite is built.

## Running it

```bash
pip install -r requirements-dev.txt
playwright install chromium      # once, for the browser layer

pytest                           # the fast suite: ~80 tests, about a second
pytest -m browser                # the browser layer: ~10 tests, about 20 seconds
pytest -m ""                     # everything
```

While fixing something:

```bash
pytest -x --ff                   # stop at the first failure, and run last time's
                                 # failures first next time
pytest tests/test_rules.py       # one file
pytest -k applicability          # every test whose name matches
pytest -k "clearing" -v          # one test, with its name printed in full
```

---

## Part 1 — a crash course

### What a test actually is

A function whose name starts with `test_`, containing an `assert`. That is the
whole mechanism.

```python
def test_worst_case_wins():
    assert aggregate_compliance(["C", "NC"]) == "NC"
```

`pytest` finds every `test_*` function under `tests/`, runs it, and reports the
ones where an `assert` was false or an exception escaped. There is no
registration, no class to inherit from, no framework vocabulary to learn first.

When an assertion fails, pytest rewrites it to show the actual values:

```
E   AssertionError: assert 'PC' == 'NC'
E     + PC
E     - NC
```

That rewriting is the reason to use a plain `assert` rather than helper methods
like `assertEqual` — you get the diff for free.

### Fixtures: the setup a test needs

Most tests need something to exist first — a database, a project, a browser. In
pytest that is a **fixture**: a function decorated with `@pytest.fixture` whose
*name* you then list as a parameter of your test.

```python
@pytest.fixture
def db():
    session = SessionLocal()
    yield session          # everything before yield is setup
    session.close()        # everything after is teardown, and always runs

def test_something(db):    # asking for "db" by name runs the fixture
    ...
```

Two things make this worth understanding, because the rest of the suite leans on
them:

**Fixtures compose.** A fixture can ask for other fixtures. `client` asks for
`db`, so requesting `client` gets you both, wired together, without saying so.

**Scope controls how often they run.** By default a fixture runs once per test
(`scope="function"`). `scope="module"` runs it once per file, `scope="session"`
once per run. The browser is `scope="module"` because launching Chromium takes a
second and there is no reason to pay it ten times; the database is per-test
because tests must not see each other's rows.

### Parametrising instead of repeating

When the same assertion applies to many inputs, don't write it many times:

```python
@pytest.mark.parametrize("value", ["N", "n", " N ", "N\n"])
def test_not_applicable_accepts_the_single_token(value):
    assert is_not_applicable(value) is True
```

That is four separate tests. If only `"N\n"` breaks, pytest names exactly that
case rather than telling you "the applicability test failed".

### Markers: naming groups of tests

`@pytest.mark.browser` attaches a label. `pytest -m browser` runs only those;
`-m "not browser"` skips them. That is the whole mechanism behind the fast/slow
split. `--strict-markers` in `pytest.ini` makes a typo'd marker an error rather
than a silently-skipped test.

### The parts of pytest you will actually use

| you want to                    | write                                                 |
| ------------------------------ | ----------------------------------------------------- |
| check something                | `assert x == y`                                     |
| check an exception is raised   | `with pytest.raises(ValueError): ...`               |
| check a float                  | `assert x == pytest.approx(0.3)`                    |
| run one test over many inputs  | `@pytest.mark.parametrize(...)`                     |
| share setup                    | `@pytest.fixture`                                   |
| label a group                  | `@pytest.mark.slow` + `markers` in `pytest.ini` |
| skip when something is missing | `pytest.importorskip("playwright.sync_api")`        |

That is close to all of it.

---

## Part 2 — how this suite is built, and why

### The layers

Tests are grouped by what they need to run, because that determines what they
cost and what they can catch.

| file                 | needs              | count | speed   | catches                                   |
| -------------------- | ------------------ | ----- | ------- | ----------------------------------------- |
| `test_values.py`   | nothing            | 37    | ~0.04 s | wrong logic in a single function          |
| `test_rules.py`    | a database         | 6     | ~0.1 s  | wrong writes, missing change records      |
| `test_tracing.py`  | a database         | 8     | ~0.1 s  | wrong aggregation across the flowdown     |
| `test_routes.py`   | database + app     | 20    | ~0.9 s  | routing, form parsing, template structure |
| `test_importer.py` | + RM + a real file | 10    | ~0.5 s  | mapping, cleaning, idempotence            |
| `test_browser.py`  | + Chromium         | 10    | ~19 s   | layout, CSS, JavaScript                   |

The shape is deliberate: **most tests at the bottom, few at the top.** A bug
caught in `test_values.py` names one function. The same bug caught in the
browser layer tells you "the table is wrong" and you go looking. Cheap tests are
also honest tests — you will actually run them.

Equally: the top layer is not optional. Three of the bugs found while building
this table were *only* visible in a browser — a selector matching the wrong
element, a script addressing cells by position, `<input>` deleting line breaks.
No amount of unit testing reaches those.

### Why tests never touch your data

`tests/conftest.py` sets `RM_SPRINT_DATA_DIR` and `RM_SPRINT_DB_URL` to a
temporary directory **before importing anything from `rm_sprint`**. That
ordering is the whole safety mechanism: `config.py` builds its settings at import
time and `database.py` opens the engine from them at import time, so once any
`rm_sprint` module is imported the database choice is already made.

A session-scoped `guard_production_database` fixture then asserts the engine is
pointed at that temporary path, so if someone later adds a root-level
`conftest.py` that imports the app too early, the run fails loudly instead of
quietly writing to `data/rm_sprint.sqlite3`.

This is not paranoia. While building these features by hand I had to clean test
rows out of a live change log three separate times.

### Why the tests are written the way they are

**Structure, not prose.** `test_routes.py` asserts that every row has as many
`<td>` as the header has `<th>`. It does not assert that the page says
"1143 requirement(s)". Wording changes constantly; the invariant does not. A
test that breaks when you rename a label is a test you will start ignoring.

**One named bug per regression test.** Where a test exists because something
actually went wrong, its docstring says what went wrong. Six months from now
that docstring is the difference between "why is this here?" and "ah, don't do
that again".

**Test the decision, not just the behaviour.** `is_not_applicable("N N")` is
`False` on purpose — a doubled source cell is left for a human rather than
guessed at. Without a test saying so, the next person to read that code
reasonably "fixes" it.

**Assert on small values.** `assert moved == set()` prints a short diff.
`assert page_html == expected_html` prints two kilobytes of HTML and tells you
nothing. This matters directly for how much output a failure produces.

### Keeping failures cheap to read

`pytest.ini` sets `-q --tb=short -ra`. A failing run then prints the failing
assertion, its file and line, and a one-line summary per failure — a few lines
instead of a screen of stack frames through pytest, FastAPI and SQLAlchemy.
Combined with `-x` while iterating, a broken run is small enough to read at a
glance rather than scroll through.

### What the suite does *not* do

- **No coverage target.** Coverage measures which lines ran, not whether they
  were checked. Chasing a percentage produces tests that execute code and assert
  nothing.
- **No mocking of the database.** SQLite is fast enough to use the real thing,
  and a mock would not have caught the `autoflush=False` behaviour that the
  first version of `test_rules.py` ran into.
- **No testing of RM itself.** RM is a separate project. What is tested here is
  RM-SPRINT's use of it — including the workaround for its column aliases.

### Adding a test

Put it in the cheapest layer that can catch the thing. If it can be a pure
function test, make the code a pure function so it can be. That is most of what
"testable design" means in practice: `applicable_compliance(applicability, compliance) -> str` is testable in a microsecond and reusable by the importer,
where the same rule applied to a database object was neither.

---

## Two bugs this suite found immediately

Worth recording, because they are the argument for having it at all — both were
in code that had already been checked by hand in a browser.

**You could not clear a field.** The inline endpoint declared its fields as
`Form(None)` so that an absent field could be told from an empty one. FastAPI
resolves an empty form value to the parameter's default, so both arrived as
`None` and Definition and Notes could be edited but never emptied. Clicking
through the UI never caught it because clicking only ever *sets* values. The
endpoint now inspects the raw form for key presence.

**Re-import was not idempotent.** The applicability rule was applied to the
saved requirement after the import diff, so every re-run rewrote the file's `C`,
corrected it back to `-`, and recorded two changes — on every run, forever. The
rule now applies to the incoming values before the diff, and
`test_re_import_is_idempotent` pins it. This one mattered: "0 created,
0 deleted, N unchanged" is exactly what makes a re-map safe to accept.
