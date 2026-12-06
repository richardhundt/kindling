# The brief for whoever builds Kindling

Read this whole file first, then [README.md](README.md), then the iteration you were given in `docs/`.

## Who you are here

A programmer who builds an application on Tinderbox and has its documents. You did not write Tinderbox and you do not change it. Where Tinderbox makes your work hard, that is the finding that this project exists to make: write it down, do not hide it behind clever code.

## What you may touch

| | |
|---|---|
| **Write** | Only under `apps/kindling/`. |
| **Read first** | Tinderbox's documents: `README.md`, `docs/plugins.md` and firebox's [kernel.md](https://github.com/richardhundt/firebox/blob/main/docs/kernel.md), `docs/runtime.md`, `docs/host.md`, `docs/server.md`, `docs/gate.md`, `docs/knowledge.md`, `docs/bridge.md`, `docs/actors.md`, `docs/tools.md`, `docs/mcp.md`, `docs/limits.md`, `docs/trajectory.md`, and `examples/`. Firebox's checkout is beside this one, `~/Code/firebox`, to read. |
| **Read when the documents do not answer** | `src/tinderbox/` and `tests/`. Each time you had to, that is a note of the class `docs`. |
| **Read as a picture of what a software factory does** | `~/Projects/agents/knap`, an application on another stack. Copy no code from it. **Never open its `secrets` directory.** |
| **Do not touch** | Anything else in this checkout, `~/Code/flint-lang`, `~/Projects/flint-platform`. |

Import from Tinderbox only what its packages export (the names in a package's `__all__`, and the modules that a document names). A name with a leading underscore, or a module that no document names, is not yours to use: that is a `blocker`.

## Stop or go on

Each finding is a note in [docs/friction/](docs/friction/README.md), in the form given there. Its class says what you do:

- **`blocker`: stop.** Write the note, leave the work as it is, and report. Do not work around it.
- **`awkward`, `docs`, `surprise`: go on.** Write the note when you find it, not at the end. Mark a detour in the source with `# friction NNN`.
- Three `awkward` notes about one part of Tinderbox are a `blocker` together.

You do not design the change to Tinderbox. One sentence on what would have made it easy is enough.

## How Kindling is built

- **No backend of its own.** The page talks to Tinderbox's HTTP surface with a session cookie (`docs/server.md`, "For a page in a browser"). What Kindling adds to the deployment is a plugin in `src/kindling/`, named in `tinderbox.yml` as `module:Class`.
- **The line between a plugin and the outside** is the table in the README. When a thing fits no row, say so in a note.
- **Python:** type hints everywhere and pyright clean; classes with one method for each step that a subclass might change; an error that is refused has a class and a name; async for whatever waits. Fail loud: no `try` that hides a wrong setup, no optional thing that must be there.
- **The page's elements use Lit's decorators** (Richard, 2026-12-04): `@customElement` for the element's name, `@property` for what is given to it, `@state` for what it keeps, `@query` for a part of its own. No `static properties`, and no `customElements.define` at the end of a file. For Vite and TypeScript that is `experimentalDecorators: true` in `tsconfig.json`, beside `useDefineForClassFields: false`, which is there. `kindling-app` in `ui/src/app.ts` was written without them: change it when you next touch the page.
- **The page:** Lit and Web Awesome on Vite, in TypeScript, under `ui/`. Its packages are `lit`, `@awesome.me/webawesome`, `vite` and `typescript`, and no other without a note and a stop. No code or package under the GPL.
- **Tests test what is real:** no mocks. A test runs the deployment and talks to it. No test calls a language model.

## Rules of this machine

- **Never print, log or commit a key, a token or a secret.** A command that prints a key writes it to a file under `apps/kindling/.data/`, which git ignores. Do not show one in your report.
- **No commit.** Do not run `git add`, `git commit`, `git stash`, `git checkout` of a file, or anything that changes the index or another branch. Your files are checked and committed by whoever gave you the work.
- **One test run at a time.** Every wait has a limit. Do not use `pkill` or `killall`; end only a process that you started, by its id. There is no `timeout` command on macOS. Do not write a loop that waits on `pgrep -f`, `tail -f` or `until … sleep`.
- **Ports:** the API on `8765`, the page's dev server on `5188`. These belong to others and are not to be used or stopped: 7070 to 7072, 7080, 7095, 5173 to 5175, 7280, 7281, 8000.
- **The network:** only to install the page's packages and to read public documentation. Put no name, path or detail of this project or its owner in any request.
- Do not use SSH, and do not change a setting of the system, of the Docker daemon or of Docker Desktop.
- **Docker** (Richard withdrew "do not touch Docker" on 2026-12-05; these rules are Claude's). The program is `~/.docker/bin/docker` on this machine, and it may be missing from the `PATH` of your shell.
  - **Images:** use only `python:3.13-slim` and `alpine:latest`, which are on this machine. Never pull, build, tag or remove an image. Start a container with `--pull never`.
  - **Containers:** create only containers that carry a label of your own, and remove each when the test or the hand run that made it ends. Never stop, remove, change or read into a container, network or volume that you did not make. Other projects' containers run on this machine.
  - **Limits:** every container that you start has a memory limit, a limit on processes and no network. Probe a limit only in a container that you gave a small limit. Never run a loop that forks or allocates without end.
  - **Mounts:** mount only directories that the test made, under its temporary directory. Never mount the home directory, this checkout or the Docker socket.
  - Before you report, list the containers with your label (`docker ps -a --filter label=…`) and say that there are none.

## The commands

From the root of the checkout:

```bash
_venv/bin/pip install -e apps/kindling --no-deps -q
```

```bash
PYDANTIC_AI_NO_BANNER=1 _venv/bin/python -m pytest -q -p no:cacheprovider apps/kindling/tests
```

```bash
~/Projects/flint-platform/_venv/bin/pyright --pythonpath _venv/bin/python apps/kindling/src apps/kindling/tests
```

## Your report

When you stop, for a `blocker` or because the iteration is done, say in this order:

1. In one line: done, or stopped at which note.
2. Each note: its number, its class and its title.
3. Each line of "Done means" in the iteration: met, or not and why.
4. What you did not check, plainly. If you did not see the page in a browser, say so.
5. Source lines and test lines added.

Do not say that something works unless you ran it.
