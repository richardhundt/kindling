# Iteration 1: a task goes from assigned to done, and a person watches and reviews

**Status, 2026-12-03:** proposed by Claude. Richard has not read it.

A walking skeleton: every layer is there, each as thin as it can be. No language model, no shell, no forge.

## The story

1. Olga signs in at the page, as the lead of a project.
2. She adds a task to the project: a title and what is to be done. It may depend on other tasks.
3. She assigns a task that is ready. A task is ready when it is open and no open task blocks it.
4. The worker reports a patch. In this iteration the worker is a **function**: it stands where an agent with a shell will stand, and answers at once with a summary.
5. Rita signs in at the page, as the reviewer. The task is waiting for her. She takes the patch, or sends it back with what to fix.
6. Sent back, the worker reports again. After three passes with no take, the task ends as not done.
7. Both pages follow all of this as it happens, with no reload.

## What is in

| Part | What |
|---|---|
| The ontology | A project, a task, and the two relationships: a task is of a project, a task depends on a task |
| One protocol | The work on one task: assigned, patched, reviewed, at most three passes, and one outcome that every ending gives |
| The roles | The lead and the reviewer are people, at the page. The worker is a function. |
| The facts | What each message says about a task is in the knowledge base, written from the log |
| The deployment | One file, started with one command, which serves the HTTP surface |
| The page | Sign in and out. A board of a project's tasks with their state. A task's page: what happened, in order, and what its reader may do now, as the protocol says. Live. |
| For an operator | A page with the turns that are parked and how far each consumer of the log has come |
| Tests | The story above, over HTTP, against the deployment; and whatever Kindling's own plugins decide |

## What is out, and comes later

- An agent or a decision model at any role.
- A shell, a sandbox, git, a forge.
- More than one protocol: no integration, no reconciling of branches, no registry of projects.
- The projects' own structure and reference material in the knowledge base.
- A design system for the page beyond what makes it clear.

## Done means

- [ ] `python -m tinderbox.kernel run apps/kindling/tinderbox.yml` starts the deployment from an empty directory, after a documented step that makes the principals.
- [ ] The story runs in a browser at the page, with two people signed in in two windows.
- [ ] The story runs as a test over HTTP, with no browser.
- [ ] The tests of Kindling pass, and pyright finds nothing in `apps/kindling`.
- [ ] Each finding has its note in `docs/friction/`, and each detour in the source names its note.
- [ ] `README.md` says how to run it, in the commands that were run.
