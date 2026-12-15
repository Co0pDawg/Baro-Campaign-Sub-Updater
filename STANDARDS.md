<!-- orc standards: stacks=python; imports=; sha256=0bb629b2ee9389329dfe176e686138d7148f8f903ab20ad913db459433f10144 -->
# Coding standards

Builders follow the sections for the stacks they touch. Refuters check each diff against the Review checklist of every section whose stack the diff touches. The team may edit this file, but a re-apply (`tools/orc.mjs standards apply` in the setup checkout) then needs `--force`, which keeps a backup.

Contents:

- Python (`python`)

## Python

Style follows PEP 8 and PEP 257. Ruff (lint and format) enforces the mechanical parts, mypy checks types, and unittest (standard library) runs the tests: the project spec allows no third-party dependencies.

### Tooling and formatting
- Keep tool settings in `pyproject.toml` (or `ruff.toml`); the closest config file to a source file wins. [3]
- Format with `ruff format` and lint with `ruff check`; `ruff format --check` verifies formatting without rewriting files. [3][4]
- Sort imports with `ruff check --select I --fix` before formatting, because the formatter does not sort them. [4]
- Use the formatter's line length (88 for Ruff) unless the repo's config says otherwise; PEP 8 itself says 79 for code and 72 for comments and docstrings. [1][3]
- Indent with 4 spaces, never mix tabs and spaces, and leave no trailing whitespace. [1]
- Put imports at the top of the file in three groups (standard library, third party, local) separated by blank lines. [1]
- Import each module on its own line and never use `from x import *`. [1]
- Declare project metadata in `[project]` (`name`, `version`, `requires-python`, `dependencies`) and name the build backend under `[build-system]`. [7]
- Declare development-only dependencies (testing, linting) in `[dependency-groups]`; keep `optional-dependencies` for extras that add a feature to the package. [7]
- Keep the virtual environment out of version control, and recreate it from the requirements instead of copying it. [8]

### Naming
- Use `snake_case` for functions, methods and variables, `CapWords` for classes, and `UPPER_SNAKE_CASE` for constants. [1]
- Keep acronyms fully capitalised inside CapWords names (`HTTPServerError`). [1]
- End exception class names with `Error` when they signal an error. [1]
- Never use `l`, `O` or `I` as a single-character name. [1]
- Name the first parameter `self` for instance methods and `cls` for class methods. [1]
- Prefix non-public names with one underscore; append an underscore to dodge a keyword (`class_`). [1]

### Language and API usage
- Run mypy with `--strict` (or at least `--disallow-untyped-defs`) so function definitions without annotations are reported. [5]
- Write `X | None` instead of `Optional[X]`, and `list[int]` / `dict[str, int]` instead of `typing.List` / `typing.Dict`. [6]
- Do not give a parameter `Optional` just because it has a default; use `arg: int = 0`. [6]
- Annotate parameters with abstract collection types (`Sequence`, `Mapping`, `Iterable` from `collections.abc`) rather than `list` or `dict`. [6]
- Annotate a value that may be of any type with `object`, which stays type-safe, and keep `Any` for values you deliberately leave dynamically typed. [6]
- Model dicts with fixed keys as a `TypedDict` rather than an untyped `dict`. [6]
- Remove `# type: ignore` comments that are no longer needed; `--strict` includes `--warn-unused-ignores`, which reports them. [5]
- Compare to `None` with `is` / `is not`, and never compare booleans with `== True`. [1]
- Use `isinstance()` for type checks, and test empty sequences by truthiness rather than `len()`. [1]
- Use `startswith()` / `endswith()` instead of slicing to test prefixes and suffixes. [1]
- If any `return` yields a value, make every `return` (and a reachable function end) return explicitly, using `return None` where needed. [1]
- Open files, locks and other resources with `with`, which runs the cleanup even when the block raises. [1][16]
- Join paths with the `/` operator of `pathlib.Path`, which does what `os.path.join()` does; pass `encoding=` to `read_text()` and create directories with `mkdir(parents=True, exist_ok=True)`. [9]
- Give every module and public class, function and method a docstring in triple double quotes. [1][2]
- Start a docstring with a one-line imperative summary ending in a period; in multi-line docstrings put a blank line after it and the closing quotes on their own line. [2]
- Document arguments, return value, side effects and raised exceptions in function docstrings, using the exact parameter names. [2]
- Use inline comments with two spaces before `#` and one after, and wrap long lines in parentheses rather than backslashes. [1]

### Errors, logging and nulls
- Never write a bare `except:`; name the specific exceptions you handle, and write `except Exception:` when you must catch every program error. [1]
- Keep each `try` body to the minimum code that can raise the handled error. [1]
- Chain with `raise NewError(...) from err` when translating an exception. [1]
- Derive custom exceptions from `Exception`, not `BaseException`. [1]
- Avoid `return`, `break` or `continue` inside `finally`, since they discard an active exception. [1][16]
- Get a logger with `logging.getLogger(__name__)` in each module instead of logging through the root logger. [10]
- Pass log arguments lazily (`logger.info("loaded %s", name)`), not pre-built f-strings. [10]
- Log caught errors with `logger.exception(...)` and only inside an `except` block. [10]
- Libraries attach only a `NullHandler`; handler and level configuration belongs to the application entry point. [10]

### Testing
- Write tests with `unittest` (standard library) as `unittest.TestCase` methods using its `assert*` methods, which show the compared values when one fails; run them with `python -m unittest discover -s tests`. [11]
- Assert exceptions with `with self.assertRaises(X)` or `self.assertRaisesRegex(X, pattern)`, and note both also accept subclasses of `X`. [11]
- Compare floats with `assertAlmostEqual` rather than hand-written tolerances. [11]
- Name test files `test_*.py` or `*_test.py`, functions `test_*`, and classes `Test*` without an `__init__`. [12]
- Prefer a `src/` layout, which lets tests run against an installed copy of the package; tests may live in a `tests/` directory outside the application code. [12]
- Run tests inside the project's virtual environment against an editable or installed copy of the package. [12]

### Security
- Do not load pickled data from an untrusted origin: crafted input can run arbitrary code while it is being loaded. A format such as `json` does not carry that risk. [14]
- Run external commands with `subprocess.run([...])` and an argument list, adding `check=True` to raise on failure and `timeout=` to bound the wait; leave `shell=True` off to avoid shell injection. [13]
- If `shell=True` is unavoidable, quote every interpolated value yourself; `shlex.quote()` can do this on the platforms it supports. [13]
- Bind SQL values with placeholders (`?` or `:name`), never with f-strings, `%` or `.format()`. [15]
- Remember a `sqlite3` connection used in `with` commits or rolls back but does not close; close it or wrap it in `contextlib.closing`. [15]

### Review checklist
- [ ] `ruff check` and `ruff format --check` pass with the repo's config, and imports are sorted. [3][4]
- [ ] mypy passes under `--strict` or `--disallow-untyped-defs`, with no unneeded `# type: ignore`. [5]
- [ ] No bare `except:`, no swallowed exceptions, and translated exceptions use `raise ... from`. [1]
- [ ] Files and locks are opened with `with`. [16]
- [ ] Paths are joined with `pathlib.Path` and `/`, and `read_text()` calls pass `encoding`. [9]
- [ ] Logging uses a module logger with lazy arguments rather than the root logger. [10]
- [ ] No `pickle` on untrusted data, no `shell=True` with interpolated input, and SQL uses placeholders. [13][14][15]
- [ ] Public names have docstrings, and `None` is compared with `is`. [1][2]
- [ ] New behavior has unittest tests, and exception paths use `assertRaises` or `assertRaisesRegex`. [11]
- [ ] Development-only dependencies land in `[dependency-groups]`, and no virtual environment is committed. [7][8]

### Sources

1. https://peps.python.org/pep-0008/
2. https://peps.python.org/pep-0257/
3. https://docs.astral.sh/ruff/configuration/
4. https://docs.astral.sh/ruff/formatter/
5. https://mypy.readthedocs.io/en/stable/command_line.html
6. https://docs.python.org/3/library/typing.html
7. https://packaging.python.org/en/latest/guides/writing-pyproject-toml/
8. https://docs.python.org/3/library/venv.html
9. https://docs.python.org/3/library/pathlib.html
10. https://docs.python.org/3/howto/logging.html
11. https://docs.python.org/3/library/unittest.html
12. https://docs.pytest.org/en/stable/explanation/goodpractices.html
13. https://docs.python.org/3/library/subprocess.html
14. https://docs.python.org/3/library/pickle.html
15. https://docs.python.org/3/library/sqlite3.html
16. https://docs.python.org/3/reference/compound_stmts.html

Reviewed 2026-11-18.
